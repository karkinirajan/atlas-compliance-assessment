"""Human review and the versioned rule registry.

Rules are effective-dated and versioned per (jurisdiction, effective_from). Approving a
correction for a date that already has an active rule writes a new version and marks the
old one SUPERSEDED; nothing is overwritten or deleted. Rules for other dates stay ACTIVE,
because they still govern their own periods.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date

from atlas import config
from atlas.db import audit, transaction, utcnow


class ReviewError(RuntimeError):
    """A review action that is not allowed in the proposal's current state."""


@dataclass(frozen=True)
class Rule:
    id: int
    jurisdiction: str
    amount: str
    currency: str
    unit: str
    effective_from: str
    version: int
    source_url: str
    evidence: str
    proposal_id: int

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Rule:
        return cls(row["id"], row["jurisdiction"], row["amount"], row["currency"], row["unit"],
                   row["effective_from"], row["version"], row["source_url"], row["evidence"],
                   row["proposal_id"])


def approve(conn: sqlite3.Connection, proposal_id: int, reviewer: str, note: str = "") -> Rule:
    if not reviewer.strip():
        raise ReviewError("a named reviewer is required to approve a rule")
    with transaction(conn):
        p = conn.execute("SELECT * FROM proposals WHERE id=?", (proposal_id,)).fetchone()
        if p is None:
            raise ReviewError(f"proposal {proposal_id} does not exist")
        if p["status"] != "REVIEW_REQUIRED":
            raise ReviewError(f"proposal {proposal_id} is {p['status']}, not REVIEW_REQUIRED")
        missing = [k for k in ("jurisdiction", "amount", "effective_from", "currency", "unit")
                   if not p[k]]
        if missing:
            raise ReviewError(f"proposal {proposal_id} cannot become a rule; missing {missing}")
        if p["currency"] != config.CURRENCY or p["unit"] != config.UNIT:
            raise ReviewError("only AST per hour rules are supported")

        prior = conn.execute(
            "SELECT * FROM rule_versions WHERE jurisdiction=? AND effective_from=? "
            "AND status='ACTIVE'", (p["jurisdiction"], p["effective_from"])).fetchone()
        version = 1 + (conn.execute(
            "SELECT COALESCE(MAX(version), 0) FROM rule_versions WHERE jurisdiction=? "
            "AND effective_from=?", (p["jurisdiction"], p["effective_from"])).fetchone()[0])
        if prior is not None:
            conn.execute("UPDATE rule_versions SET status='SUPERSEDED' WHERE id=?",
                         (prior["id"],))
            audit(conn, reviewer, "RULE_SUPERSEDED", "rule_version", prior["id"],
                  by_proposal=proposal_id)
        now = utcnow()
        cur = conn.execute(
            "INSERT INTO rule_versions (jurisdiction, amount, currency, unit, effective_from,"
            " published_on, version, status, supersedes_id, proposal_id, source_id, source_url,"
            " evidence, snapshot_id, approved_by, approved_at)"
            " VALUES (?,?,?,?,?,?,?,'ACTIVE',?,?,?,?,?,?,?,?)",
            (p["jurisdiction"], p["amount"], p["currency"], p["unit"], p["effective_from"],
             p["published_on"], version, prior["id"] if prior else None, proposal_id,
             p["source_id"], p["source_url"], p["evidence"], p["snapshot_id"], reviewer, now))
        rule_id = cur.lastrowid
        conn.execute(
            "UPDATE proposals SET status='APPROVED', decided_by=?, decided_at=?, decision_note=?,"
            " rule_version_id=? WHERE id=?", (reviewer, now, note, rule_id, proposal_id))
        audit(conn, reviewer, "PROPOSAL_APPROVED", "proposal", proposal_id, note=note,
              rule_version_id=rule_id)
        audit(conn, reviewer, "RULE_ACTIVATED", "rule_version", rule_id,
              jurisdiction=p["jurisdiction"], amount=p["amount"],
              effective_from=p["effective_from"], version=version)
        conn.execute(
            "INSERT OR IGNORE INTO pending_reevaluations (rule_version_id, due_date, status,"
            " created_at) VALUES (?, ?, 'PENDING', ?)", (rule_id, p["effective_from"], now))
        row = conn.execute("SELECT * FROM rule_versions WHERE id=?", (rule_id,)).fetchone()
    return Rule.from_row(row)


def reject(conn: sqlite3.Connection, proposal_id: int, reviewer: str, note: str) -> None:
    if not reviewer.strip() or not note.strip():
        raise ReviewError("rejecting needs a named reviewer and a reason")
    with transaction(conn):
        p = conn.execute("SELECT status FROM proposals WHERE id=?", (proposal_id,)).fetchone()
        if p is None:
            raise ReviewError(f"proposal {proposal_id} does not exist")
        if p["status"] not in ("REVIEW_REQUIRED", "NO_ACTION"):
            raise ReviewError(f"proposal {proposal_id} is {p['status']}; cannot reject")
        conn.execute("UPDATE proposals SET status='REJECTED', decided_by=?, decided_at=?, "
                     "decision_note=? WHERE id=?", (reviewer, utcnow(), note, proposal_id))
        audit(conn, reviewer, "PROPOSAL_REJECTED", "proposal", proposal_id, note=note)


def reopen(conn: sqlite3.Connection, proposal_id: int, reviewer: str, note: str) -> None:
    """Send an item the classifier set aside (NO_ACTION) back to human review."""
    with transaction(conn):
        p = conn.execute("SELECT status FROM proposals WHERE id=?", (proposal_id,)).fetchone()
        if p is None or p["status"] != "NO_ACTION":
            raise ReviewError("only NO_ACTION proposals can be reopened")
        conn.execute("UPDATE proposals SET status='REVIEW_REQUIRED' WHERE id=?", (proposal_id,))
        audit(conn, reviewer, "PROPOSAL_REOPENED", "proposal", proposal_id, note=note)


def applicable_rule(conn: sqlite3.Connection, jurisdiction: str, on: date) -> Rule | None:
    """The active rule with the latest effective date on or before `on`."""
    row = conn.execute(
        "SELECT * FROM rule_versions WHERE jurisdiction=? AND status='ACTIVE' AND "
        "effective_from<=? ORDER BY effective_from DESC, version DESC LIMIT 1",
        (jurisdiction, on.isoformat())).fetchone()
    return Rule.from_row(row) if row else None


def pending_for(conn: sqlite3.Connection, jurisdiction: str, on: date) -> list[sqlite3.Row]:
    """Proposals awaiting review that would already be in force on `on`."""
    return conn.execute(
        "SELECT id, amount, effective_from FROM proposals WHERE jurisdiction=? AND "
        "status='REVIEW_REQUIRED' AND amount IS NOT NULL AND effective_from<=?",
        (jurisdiction, on.isoformat())).fetchall()
