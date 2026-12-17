"""SQLite storage. Append-only where history matters.

SQLite keeps the prototype runnable with zero setup. Every table that records a decision
(snapshots, proposals, rule versions, evaluations, audit events) is insert-only; state
changes are recorded as new rows or as audited status transitions, never as silent edits.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from atlas import config

DDL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS source_checks (
    id            INTEGER PRIMARY KEY,
    source_id     TEXT NOT NULL,
    checked_at    TEXT NOT NULL,
    outcome       TEXT NOT NULL,   -- NEW_SNAPSHOT | UNCHANGED | FETCH_FAILED | PARSE_FAILED
    snapshot_id   INTEGER REFERENCES snapshots(id),
    detail        TEXT
);

CREATE TABLE IF NOT EXISTS snapshots (
    id            INTEGER PRIMARY KEY,
    source_id     TEXT NOT NULL,
    url           TEXT NOT NULL,
    fetched_at    TEXT NOT NULL,
    origin        TEXT NOT NULL,   -- live | replay
    sha256        TEXT NOT NULL,
    path          TEXT NOT NULL,
    parse_ok      INTEGER NOT NULL,
    parse_error   TEXT,
    items_json    TEXT,
    UNIQUE (source_id, sha256)
);

CREATE TABLE IF NOT EXISTS item_changes (
    id            INTEGER PRIMARY KEY,
    snapshot_id   INTEGER NOT NULL REFERENCES snapshots(id),
    prev_snapshot_id INTEGER REFERENCES snapshots(id),
    item_key      TEXT NOT NULL,
    change        TEXT NOT NULL,   -- ADDED | CHANGED | REMOVED
    diff          TEXT
);

CREATE TABLE IF NOT EXISTS proposals (
    id              INTEGER PRIMARY KEY,
    idem_key        TEXT NOT NULL UNIQUE,
    source_id       TEXT NOT NULL,
    snapshot_id     INTEGER NOT NULL REFERENCES snapshots(id),
    item_key        TEXT NOT NULL,
    item_kind       TEXT NOT NULL,
    classification  TEXT NOT NULL,
    status          TEXT NOT NULL,  -- DISCOVERED | REVIEW_REQUIRED | IGNORED | APPROVED | REJECTED
    jurisdiction    TEXT,
    amount          TEXT,
    currency        TEXT,
    unit            TEXT,
    effective_from  TEXT,
    published_on    TEXT,
    source_url      TEXT NOT NULL,
    evidence        TEXT NOT NULL,
    reasons_json    TEXT NOT NULL,
    warnings_json   TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    decided_by      TEXT,
    decided_at      TEXT,
    decision_note   TEXT,
    rule_version_id INTEGER REFERENCES rule_versions(id)
);

CREATE TABLE IF NOT EXISTS rule_versions (
    id              INTEGER PRIMARY KEY,
    jurisdiction    TEXT NOT NULL,
    amount          TEXT NOT NULL,
    currency        TEXT NOT NULL,
    unit            TEXT NOT NULL,
    effective_from  TEXT NOT NULL,
    published_on    TEXT,
    version         INTEGER NOT NULL,
    status          TEXT NOT NULL,  -- ACTIVE | SUPERSEDED
    supersedes_id   INTEGER REFERENCES rule_versions(id),
    proposal_id     INTEGER NOT NULL REFERENCES proposals(id),
    source_id       TEXT NOT NULL,
    source_url      TEXT NOT NULL,
    evidence        TEXT NOT NULL,
    snapshot_id     INTEGER NOT NULL REFERENCES snapshots(id),
    approved_by     TEXT NOT NULL,
    approved_at     TEXT NOT NULL,
    UNIQUE (jurisdiction, effective_from, version)
);

CREATE TABLE IF NOT EXISTS employees (
    employee_id        TEXT PRIMARY KEY,
    work_state         TEXT,
    pay_basis          TEXT,
    hourly_rate        TEXT,
    annual_salary      TEXT,
    hours_per_week     TEXT,
    currency           TEXT,
    employment_status  TEXT,
    coverage           TEXT,
    start_date         TEXT,
    home_state         TEXT,
    input_hash         TEXT NOT NULL,
    imported_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evaluation_runs (
    id            INTEGER PRIMARY KEY,
    eval_date     TEXT NOT NULL,
    trigger       TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    ruleset_hash  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evaluations (
    id              INTEGER PRIMARY KEY,
    run_id          INTEGER NOT NULL REFERENCES evaluation_runs(id),
    employee_id     TEXT NOT NULL,
    eval_date       TEXT NOT NULL,
    decision        TEXT NOT NULL,
    controlling_rule_version_id INTEGER REFERENCES rule_versions(id),
    result_json     TEXT NOT NULL,
    result_hash     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS underpayment_flags (
    id                  INTEGER PRIMARY KEY,
    employee_id         TEXT NOT NULL,
    rule_version_id     INTEGER NOT NULL REFERENCES rule_versions(id),
    status              TEXT NOT NULL,  -- OPEN | RESOLVED
    first_eval_id       INTEGER NOT NULL REFERENCES evaluations(id),
    last_eval_id        INTEGER NOT NULL REFERENCES evaluations(id),
    hourly_shortfall    TEXT NOT NULL,
    opened_at           TEXT NOT NULL,
    closed_at           TEXT,
    close_reason        TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_flag_per_employee
    ON underpayment_flags (employee_id) WHERE status = 'OPEN';

CREATE TABLE IF NOT EXISTS pending_reevaluations (
    id              INTEGER PRIMARY KEY,
    rule_version_id INTEGER NOT NULL REFERENCES rule_versions(id),
    due_date        TEXT NOT NULL,
    status          TEXT NOT NULL,  -- PENDING | DONE
    created_at      TEXT NOT NULL,
    done_at         TEXT,
    UNIQUE (rule_version_id, due_date)
);

CREATE TABLE IF NOT EXISTS audit_events (
    id          INTEGER PRIMARY KEY,
    at          TEXT NOT NULL,
    actor       TEXT NOT NULL,
    event       TEXT NOT NULL,
    entity      TEXT NOT NULL,
    entity_id   TEXT NOT NULL,
    detail_json TEXT NOT NULL
);
"""


def utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def connect(path: Path | None = None) -> sqlite3.Connection:
    db_path = path or config.DB_PATH
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(DDL)
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Run a block atomically. Any exception rolls the whole block back."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.rollback()
        raise
    conn.commit()


def audit(
    conn: sqlite3.Connection, actor: str, event: str, entity: str, entity_id: object,
    **detail: object,
) -> None:
    conn.execute(
        "INSERT INTO audit_events (at, actor, event, entity, entity_id, detail_json)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (utcnow(), actor, event, entity, str(entity_id), json.dumps(detail, default=str)),
    )
