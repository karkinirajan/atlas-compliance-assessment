"""Source monitor: fetch -> snapshot -> diff -> classify -> proposal.

Idempotent by construction:
- an identical page (same sha256) records a source check and nothing else;
- an item whose content was already proposed (same idempotency key) is skipped;
- re-running on the same snapshot creates no new rows except the check record.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import logging
import sqlite3
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlparse

import httpx

from atlas import config
from atlas.classify import Classification, classify
from atlas.db import audit, transaction, utcnow
from atlas.parse import Item, ParseError, parse_page

log = logging.getLogger(__name__)


class FetchError(RuntimeError):
    """The source could not be retrieved as an authoritative HTML page."""


@dataclass
class MonitorResult:
    source_id: str
    outcome: str
    snapshot_id: int | None = None
    changes: int = 0
    proposals_created: int = 0
    detail: str = ""


def fetch(source: config.Source, client: httpx.Client | None = None) -> str:
    """Fetch with bounded retries and exponential backoff. Fails loudly, never partially."""
    own = client is None
    client = client or httpx.Client(timeout=config.FETCH_TIMEOUT_S, follow_redirects=True,
                                    headers={"User-Agent": "atlas-compliance-monitor/0.1"})
    last_error: Exception | None = None
    try:
        for attempt in range(1, config.FETCH_RETRIES + 1):
            try:
                resp = client.get(source.url)
                final_host = urlparse(str(resp.url)).hostname
                if final_host != source.host:
                    raise FetchError(f"redirected off the authoritative host to {final_host}")
                if resp.status_code != 200:
                    raise FetchError(f"HTTP {resp.status_code}")
                if "text/html" not in resp.headers.get("content-type", ""):
                    raise FetchError(f"unexpected content type {resp.headers.get('content-type')}")
                if len(resp.text) < 500:
                    raise FetchError(f"page too small to be the publication ({len(resp.text)} b)")
                return resp.text
            except (httpx.HTTPError, FetchError) as exc:
                last_error = exc
                log.warning("fetch %s attempt %d failed: %s", source.source_id, attempt, exc)
                if isinstance(exc, FetchError) and "redirected" in str(exc):
                    break  # never retry towards a non-authoritative host
                if attempt < config.FETCH_RETRIES:
                    time.sleep(2 ** (attempt - 1))
        raise FetchError(f"{source.source_id}: {last_error}")
    finally:
        if own:
            client.close()


def _store_html(source_id: str, sha: str, html: str) -> Path:
    folder = config.SNAPSHOT_DIR / source_id
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{sha}.html"
    if not path.exists():
        path.write_text(html, encoding="utf-8")
    return path


def _diff(old: dict | None, new: dict | None) -> str:
    a = json.dumps(old, indent=1, sort_keys=True).splitlines() if old else []
    b = json.dumps(new, indent=1, sort_keys=True).splitlines() if new else []
    return "\n".join(difflib.unified_diff(a, b, "previous", "current", lineterm=""))


def _active_rule(conn: sqlite3.Connection, jurisdiction: str, effective_from: str):
    return conn.execute(
        "SELECT * FROM rule_versions WHERE jurisdiction=? AND effective_from=? "
        "AND status='ACTIVE'", (jurisdiction, effective_from)).fetchone()


OUTLIER_RATIO = Decimal("0.25")


def _plausibility(conn: sqlite3.Connection, c: Classification, item: Item) -> None:
    """Compare a candidate with the latest known rate for its jurisdiction. Large jumps and
    wording that contradicts the number ('increase' to a lower rate) go to review flagged."""
    ref = conn.execute(
        "SELECT amount, effective_from FROM rule_versions WHERE jurisdiction=? AND "
        "status='ACTIVE' AND effective_from<=? ORDER BY effective_from DESC, version DESC "
        "LIMIT 1", (c.jurisdiction, c.effective_from)).fetchone() or conn.execute(
        "SELECT amount, effective_from FROM proposals WHERE jurisdiction=? AND "
        "item_kind='RATE_CARD' AND amount IS NOT NULL AND effective_from<=? "
        "ORDER BY effective_from DESC, id DESC LIMIT 1",
        (c.jurisdiction, c.effective_from)).fetchone()
    if ref is None:
        return
    new, old = Decimal(c.amount), Decimal(ref["amount"])
    if old > 0 and abs(new - old) / old > OUTLIER_RATIO:
        c.warnings.append(f"OUTLIER: {new} differs from the latest known rate {old} "
                          f"(from {ref['effective_from']}) by more than {OUTLIER_RATIO:.0%}")
    text = item.text.lower()
    if "increase" in text and new < old:
        c.warnings.append(f"DIRECTION_MISMATCH: text says 'increase' but {new} is below the "
                          f"latest known rate {old} (from {ref['effective_from']})")
    if "decrease" in text and new > old:
        c.warnings.append(f"DIRECTION_MISMATCH: text says 'decrease' but {new} is above the "
                          f"latest known rate {old}")


def _relate_to_existing(conn: sqlite3.Connection, c: Classification, item: Item) -> None:
    """Spot duplicates of earlier proposals and corrections of approved rules."""
    if not (c.amount and c.effective_from and c.jurisdiction):
        return
    _plausibility(conn, c, item)
    active = _active_rule(conn, c.jurisdiction, c.effective_from)
    if active is not None:
        if active["amount"] == c.amount:
            c.classification = "DUPLICATE_OF_ACTIVE_RULE"
            c.status = "NO_ACTION"
            c.reasons.append(
                f"Same amount and effective date as active rule version {active['id']}")
            return
        c.classification = "CORRECTION_OF_ACTIVE_RULE"
        c.status = "REVIEW_REQUIRED"
        c.warnings.append(
            f"SUPERSEDES: active rule version {active['id']} says {active['amount']} for "
            f"{c.effective_from}; approving this creates a new version and re-evaluates")
        return
    same = conn.execute(
        "SELECT id, item_key, status FROM proposals WHERE jurisdiction=? AND amount=? AND "
        "effective_from=? AND item_key<>? AND status IN ('REVIEW_REQUIRED','DISCOVERED') "
        "ORDER BY id LIMIT 1",
        (c.jurisdiction, c.amount, c.effective_from, item.key)).fetchone()
    if same is not None:
        c.classification = "DUPLICATE_PUBLICATION"
        c.status = "NO_ACTION"
        c.reasons.append(
            f"Same jurisdiction, amount and effective date as pending proposal {same['id']} "
            f"({same['item_key']}); review that one")


def _cross_check(conn: sqlite3.Connection, items: list[Item], source: config.Source) -> list[str]:
    """Values a page states about another jurisdiction are not authoritative. They are only
    compared with what the authoritative source published, to catch a stale or broken page."""
    notes: list[str] = []
    for item in items:
        for key, raw in item.foreign.items():
            other = config.BW if key == "state_rate" else config.FED
            value = raw.split()[0] if raw else ""
            latest = conn.execute(
                "SELECT amount FROM proposals WHERE jurisdiction=? AND item_key LIKE "
                "'%:ratecard:%' AND effective_from=? ORDER BY id DESC LIMIT 1",
                (other, item.fields.get("effective_from"))).fetchone()
            if latest and latest["amount"] != value:
                notes.append(f"{source.source_id} quotes {other} rate {value} but the "
                             f"authoritative source published {latest['amount']}")
    return notes


def run_source(
    conn: sqlite3.Connection,
    source: config.Source,
    html: str | None = None,
    origin: str = "live",
    actor: str = "monitor",
) -> MonitorResult:
    """Process one fetch of one source. Pass html to replay a saved snapshot."""
    checked_at = utcnow()
    if html is None:
        try:
            html = fetch(source)
        except FetchError as exc:
            with transaction(conn):
                conn.execute(
                    "INSERT INTO source_checks (source_id, checked_at, outcome, detail) "
                    "VALUES (?, ?, 'FETCH_FAILED', ?)", (source.source_id, checked_at, str(exc)))
                audit(conn, actor, "FETCH_FAILED", "source", source.source_id, error=str(exc))
            return MonitorResult(source.source_id, "FETCH_FAILED", detail=str(exc))

    sha = hashlib.sha256(html.encode("utf-8")).hexdigest()
    existing = conn.execute("SELECT id FROM snapshots WHERE source_id=? AND sha256=?",
                            (source.source_id, sha)).fetchone()
    if existing is not None:
        with transaction(conn):
            conn.execute(
                "INSERT INTO source_checks (source_id, checked_at, outcome, snapshot_id) "
                "VALUES (?, ?, 'UNCHANGED', ?)", (source.source_id, checked_at, existing["id"]))
        return MonitorResult(source.source_id, "UNCHANGED", snapshot_id=existing["id"])

    path = _store_html(source.source_id, sha, html)
    try:
        items = parse_page(html, source.source_id)
        parse_error = None
    except ParseError as exc:
        items, parse_error = [], str(exc)

    with transaction(conn):
        cur = conn.execute(
            "INSERT INTO snapshots (source_id, url, fetched_at, origin, sha256, path, parse_ok,"
            " parse_error, items_json) VALUES (?,?,?,?,?,?,?,?,?)",
            (source.source_id, source.url, checked_at, origin, sha, str(path),
             0 if parse_error else 1, parse_error,
             json.dumps([i.to_json() for i in items]) if items else None))
        snap_id = cur.lastrowid
        if parse_error:
            conn.execute(
                "INSERT INTO source_checks (source_id, checked_at, outcome, snapshot_id, detail)"
                " VALUES (?, ?, 'PARSE_FAILED', ?, ?)",
                (source.source_id, checked_at, snap_id, parse_error))
            audit(conn, actor, "PARSE_FAILED", "snapshot", snap_id, error=parse_error,
                  hint="page structure changed; no proposals were created from this snapshot")
            return MonitorResult(source.source_id, "PARSE_FAILED", snap_id, detail=parse_error)

        prev = conn.execute(
            "SELECT id, items_json FROM snapshots WHERE source_id=? AND parse_ok=1 AND id<? "
            "ORDER BY id DESC LIMIT 1", (source.source_id, snap_id)).fetchone()
        old = {i["key"]: i for i in json.loads(prev["items_json"])} if prev else {}
        new = {i.key: i for i in items}
        changes = 0
        created = 0
        for key in sorted(set(old) | set(new), key=lambda k: (":ratecard:" not in k, k)):
            before = old.get(key)
            after = new[key].to_json() if key in new else None
            if before and after and before["content_hash"] == after["content_hash"]:
                continue
            change = "ADDED" if before is None else "REMOVED" if after is None else "CHANGED"
            changes += 1
            conn.execute(
                "INSERT INTO item_changes (snapshot_id, prev_snapshot_id, item_key, change, diff)"
                " VALUES (?,?,?,?,?)",
                (snap_id, prev["id"] if prev else None, key, change, _diff(before, after)))
            if change == "REMOVED":
                audit(conn, actor, "ITEM_REMOVED", "snapshot", snap_id, item_key=key,
                      note="removal never revokes an approved rule; review manually")
                continue
            item = new[key]
            idem = hashlib.sha256(
                f"{source.source_id}|{key}|{item.content_hash}".encode()).hexdigest()
            if conn.execute("SELECT 1 FROM proposals WHERE idem_key=?", (idem,)).fetchone():
                continue
            c = classify(item, source.jurisdiction)
            _relate_to_existing(conn, c, item)
            evidence = item.text
            cur = conn.execute(
                "INSERT INTO proposals (idem_key, source_id, snapshot_id, item_key, item_kind,"
                " classification, status, jurisdiction, amount, currency, unit, effective_from,"
                " published_on, source_url, evidence, reasons_json, warnings_json, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (idem, source.source_id, snap_id, key, item.kind, c.classification, "DISCOVERED",
                 c.jurisdiction, c.amount, c.currency, c.unit, c.effective_from, c.published_on,
                 source.url + ("#" + item.fields["notice_id"] if "notice_id" in item.fields
                               else ""),
                 evidence, json.dumps(c.reasons), json.dumps(c.warnings), checked_at))
            pid = cur.lastrowid
            audit(conn, actor, "PROPOSAL_DISCOVERED", "proposal", pid, item_key=key,
                  change=change)
            conn.execute("UPDATE proposals SET status=? WHERE id=?", (c.status, pid))
            audit(conn, "classifier", "PROPOSAL_CLASSIFIED", "proposal", pid,
                  classification=c.classification, status=c.status, warnings=c.warnings)
            created += 1

        notes = _cross_check(conn, items, source)
        for note in notes:
            audit(conn, actor, "CROSS_SOURCE_MISMATCH", "snapshot", snap_id, note=note)
        conn.execute(
            "INSERT INTO source_checks (source_id, checked_at, outcome, snapshot_id, detail) "
            "VALUES (?, ?, 'NEW_SNAPSHOT', ?, ?)",
            (source.source_id, checked_at, snap_id,
             f"{changes} item changes, {created} proposals" + (
                 "; " + "; ".join(notes) if notes else "")))
        audit(conn, actor, "SNAPSHOT_CAPTURED", "snapshot", snap_id, sha256=sha, origin=origin,
              changes=changes, proposals=created)
    return MonitorResult(source.source_id, "NEW_SNAPSHOT", snap_id, changes, created,
                         "; ".join(notes))


def source_health(conn: sqlite3.Connection, now: datetime | None = None) -> list[dict]:
    """Per source: last check, last successful snapshot, and whether it is stale."""
    now = now or datetime.now(UTC)
    out = []
    for sid, src in config.SOURCES.items():
        last = conn.execute("SELECT * FROM source_checks WHERE source_id=? ORDER BY id DESC "
                            "LIMIT 1", (sid,)).fetchone()
        ok = conn.execute("SELECT checked_at FROM source_checks WHERE source_id=? AND outcome IN"
                          " ('NEW_SNAPSHOT','UNCHANGED') ORDER BY id DESC LIMIT 1",
                          (sid,)).fetchone()
        stale = True
        if ok is not None:
            stale = now - datetime.fromisoformat(ok["checked_at"]) > timedelta(
                hours=config.STALE_AFTER_HOURS)
        out.append({
            "source_id": sid, "name": src.name, "url": src.url,
            "last_outcome": last["outcome"] if last else "NEVER_CHECKED",
            "last_checked_at": last["checked_at"] if last else None,
            "last_success_at": ok["checked_at"] if ok else None,
            "stale": stale, "detail": last["detail"] if last else None,
        })
    return out
