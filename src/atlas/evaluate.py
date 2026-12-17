"""Run evaluations, keep history, and maintain one open flag per underpayment.

Every run is stored. Flags are de-duplicated: the same employee underpaid under the same
rule version keeps one OPEN flag (its last_eval_id moves forward). A new controlling rule
closes the old flag as SUPERSEDED and opens a new one; a compliant result closes it as
RESOLVED. Nothing is deleted, so the full decision history stays reproducible.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import date

from atlas import config
from atlas.db import audit, transaction, utcnow
from atlas.employees import Employee, load
from atlas.engine import NON_COMPLIANT, Pending, evaluate
from atlas.registry import Rule, applicable_rule, pending_for


def affected_employees(employees: list[Employee], jurisdiction: str) -> list[Employee]:
    """A federal rule touches everyone; a state rule touches employees working there."""
    return [e for e in employees
            if jurisdiction in config.WORK_STATE_TO_JURISDICTIONS.get(e.work_state, ())
            or e.work_state not in config.WORK_STATE_TO_JURISDICTIONS]


def run(
    conn: sqlite3.Connection,
    on: date,
    trigger: str,
    only: list[Employee] | None = None,
    actor: str = "evaluator",
) -> dict:
    employees = only if only is not None else load(conn)
    rules: dict[str, Rule | None] = {j: applicable_rule(conn, j, on)
                                    for j in config.JURISDICTION_NAMES}
    pending = [Pending(r["id"], j, r["amount"], r["effective_from"])
               for j in config.JURISDICTION_NAMES for r in pending_for(conn, j, on)]
    ruleset_hash = hashlib.sha256(json.dumps(
        {j: (r.id if r else None) for j, r in sorted(rules.items())}).encode()).hexdigest()
    now = utcnow()
    counts: dict[str, int] = {}
    with transaction(conn):
        run_id = conn.execute(
            "INSERT INTO evaluation_runs (eval_date, trigger, created_at, ruleset_hash) "
            "VALUES (?,?,?,?)", (on.isoformat(), trigger, now, ruleset_hash)).lastrowid
        for e in employees:
            res = evaluate(e, on, rules, pending, now)
            res["run_id"] = run_id
            body = json.dumps(res, sort_keys=True)
            stable = {k: v for k, v in res.items() if k not in ("evaluated_at", "run_id")}
            eval_id = conn.execute(
                "INSERT INTO evaluations (run_id, employee_id, eval_date, decision,"
                " controlling_rule_version_id, result_json, result_hash) VALUES (?,?,?,?,?,?,?)",
                (run_id, e.employee_id, on.isoformat(), res["decision"],
                 res["controlling_rule_version_id"], body,
                 hashlib.sha256(json.dumps(stable, sort_keys=True).encode()).hexdigest()),
            ).lastrowid
            counts[res["decision"]] = counts.get(res["decision"], 0) + 1
            _update_flags(conn, e.employee_id, res, eval_id, now, actor)
        audit(conn, actor, "EVALUATION_RUN", "evaluation_run", run_id, eval_date=on.isoformat(),
              trigger=trigger, employees=len(employees), decisions=counts,
              ruleset_hash=ruleset_hash)
    return {"run_id": run_id, "eval_date": on.isoformat(), "decisions": counts}


def _update_flags(conn, employee_id: str, res: dict, eval_id: int, now: str, actor: str) -> None:
    """One OPEN flag per employee per underpayment episode.

    The flag follows the newest evaluation date. A re-run of an older date (for example
    after a retroactive correction) is stored as history but does not move the flag, so
    re-evaluating the past can neither duplicate nor close today's flag. A change of
    controlling rule or shortfall updates the open flag and is written to the audit log.
    """
    flag = conn.execute(
        "SELECT f.*, e.eval_date AS last_date FROM underpayment_flags f JOIN evaluations e"
        " ON e.id=f.last_eval_id WHERE f.employee_id=? AND f.status='OPEN'",
        (employee_id,)).fetchone()
    if flag is not None and res["evaluation_date"] < flag["last_date"]:
        return
    rule_id = res["controlling_rule_version_id"]
    if res["decision"] == NON_COMPLIANT:
        if flag is None:
            fid = conn.execute(
                "INSERT INTO underpayment_flags (employee_id, rule_version_id, status,"
                " first_eval_id, last_eval_id, hourly_shortfall, opened_at)"
                " VALUES (?,?,'OPEN',?,?,?,?)",
                (employee_id, rule_id, eval_id, eval_id, res["hourly_shortfall"], now)).lastrowid
            audit(conn, actor, "FLAG_OPENED", "flag", fid, employee_id=employee_id,
                  rule_version_id=rule_id, hourly_shortfall=res["hourly_shortfall"],
                  eval_date=res["evaluation_date"])
            return
        changed = (flag["rule_version_id"] != rule_id
                   or flag["hourly_shortfall"] != res["hourly_shortfall"])
        conn.execute("UPDATE underpayment_flags SET last_eval_id=?, rule_version_id=?,"
                     " hourly_shortfall=? WHERE id=?",
                     (eval_id, rule_id, res["hourly_shortfall"], flag["id"]))
        if changed:
            audit(conn, actor, "FLAG_UPDATED", "flag", flag["id"], employee_id=employee_id,
                  from_rule=flag["rule_version_id"], to_rule=rule_id,
                  from_shortfall=flag["hourly_shortfall"], to_shortfall=res["hourly_shortfall"],
                  eval_date=res["evaluation_date"])
    elif res["decision"] == "COMPLIANT" and flag is not None:
        conn.execute("UPDATE underpayment_flags SET status='RESOLVED', closed_at=?,"
                     " close_reason=?, last_eval_id=? WHERE id=?",
                     (now, f"compliant on {res['evaluation_date']} (evaluation {eval_id})",
                      eval_id, flag["id"]))
        audit(conn, actor, "FLAG_RESOLVED", "flag", flag["id"], employee_id=employee_id)
    # INSUFFICIENT_DATA / REVIEW_REQUIRED / NOT_APPLICABLE leave an open flag untouched:
    # an abstention is not evidence that an underpayment was fixed.


def process_due(conn: sqlite3.Connection, as_of: date, actor: str = "scheduler") -> list[dict]:
    """Re-evaluate employees affected by approved rules that are now in force.

    A rule effective in the future waits here until its date. A rule effective in the
    past (a retroactive correction) also re-evaluates every earlier evaluation date on or
    after its effective date, so history shows what the corrected rule means.
    """
    due = conn.execute(
        "SELECT p.id, p.rule_version_id, p.due_date, r.jurisdiction FROM pending_reevaluations"
        " p JOIN rule_versions r ON r.id=p.rule_version_id WHERE p.status='PENDING' AND"
        " p.due_date<=? ORDER BY p.due_date, p.id", (as_of.isoformat(),)).fetchall()
    results = []
    everyone = load(conn)
    for d in due:
        superseded = conn.execute("SELECT status FROM rule_versions WHERE id=?",
                                  (d["rule_version_id"],)).fetchone()["status"] == "SUPERSEDED"
        if superseded:  # its correction carries its own re-evaluation
            with transaction(conn):
                conn.execute("UPDATE pending_reevaluations SET status='DONE', done_at=? "
                             "WHERE id=?", (utcnow(), d["id"]))
                audit(conn, actor, "REEVALUATION_SKIPPED", "rule_version",
                      d["rule_version_id"], reason="rule superseded before it took effect")
            continue
        targets = affected_employees(everyone, d["jurisdiction"])
        past_dates = [r[0] for r in conn.execute(
            "SELECT DISTINCT eval_date FROM evaluation_runs WHERE eval_date>=? AND eval_date<?",
            (d["due_date"], as_of.isoformat())).fetchall()]
        for day in [*sorted(past_dates), as_of.isoformat()]:
            results.append(run(conn, date.fromisoformat(day),
                               f"rule_version:{d['rule_version_id']}", targets, actor))
        with transaction(conn):
            conn.execute("UPDATE pending_reevaluations SET status='DONE', done_at=? WHERE id=?",
                         (utcnow(), d["id"]))
            audit(conn, actor, "REEVALUATION_DONE", "rule_version", d["rule_version_id"],
                  employees=len(targets), dates=[*past_dates, as_of.isoformat()])
    return results


def latest_results(conn: sqlite3.Connection, on: date) -> list[dict]:
    """Most recent result per employee for one evaluation date."""
    rows = conn.execute(
        "SELECT e.result_json FROM evaluations e WHERE e.id IN (SELECT MAX(id) FROM evaluations"
        " WHERE eval_date=? GROUP BY employee_id) ORDER BY e.employee_id",
        (on.isoformat(),)).fetchall()
    return [json.loads(r[0]) for r in rows]
