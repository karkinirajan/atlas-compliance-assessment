"""End-to-end replay of the full loop, writing evidence into ./outputs.

Day 1 replays the real pages saved on 2026-12-11. Day 2 replays SIMULATED pages built by
scripts/make_replay_fixtures.py. Approvals are made by a named demo reviewer so the audit
log shows exactly what a human operator would do in the UI.
"""

from __future__ import annotations

import json
import logging
from datetime import date
from pathlib import Path

from atlas import config, db
from atlas.employees import import_employees
from atlas.evaluate import process_due, run
from atlas.export import write_registry_and_audit, write_results
from atlas.monitor import run_source
from atlas.registry import approve, reject

log = logging.getLogger(__name__)
REVIEWER = "demo-reviewer"
FIX = config.FIXTURE_DIR


def _proposal(conn, item_key: str, status: str = "REVIEW_REQUIRED") -> int:
    row = conn.execute("SELECT id FROM proposals WHERE item_key=? AND status=? ORDER BY id DESC",
                       (item_key, status)).fetchone()
    if row is None:
        raise RuntimeError(f"expected a {status} proposal for {item_key}")
    return row["id"]


def run_demo(out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    db_path = config.VAR_DIR / "demo.db"
    if db_path.exists():
        db_path.unlink()
    conn = db.connect(db_path)
    story: list[str] = []

    def say(line: str) -> None:
        story.append(line)
        print(line)

    def replay(source_id: str, path: Path) -> None:
        res = run_source(conn, config.SOURCES[source_id], path.read_text(encoding="utf-8"),
                         origin="replay", actor="monitor")
        say(f"- monitor {source_id} <- {path.name}: {res.outcome}, {res.changes} item changes, "
            f"{res.proposals_created} new proposals" + (f" ({res.detail})" if res.detail else ""))

    def evaluate(on: date, label: str) -> None:
        r = run(conn, on, label)
        say(f"- evaluate {on}: {r['decisions']}")

    def decide(pid: int, note: str, as_of: date) -> None:
        rule = approve(conn, pid, REVIEWER, note)
        say(f"- APPROVED proposal {pid} -> rule {rule.id}: {rule.jurisdiction} {rule.amount} "
            f"from {rule.effective_from} v{rule.version}")
        for res in process_due(conn, as_of):
            say(f"  - re-evaluated {res['eval_date']} ({res['decisions']})")

    say("# Atlas demo run\n")
    say(f"- imported employees: {import_employees(conn, config.EMPLOYEE_CSV)}")

    say("\n## Day 1: real pages saved 2026-12-11")
    d1 = date(2026, 12, 11)
    replay("afwa", FIX / "federal_2026-12-11.html")
    replay("bdl", FIX / "bellwether_2026-12-11.html")
    evaluate(d1, "before_any_approval")
    decide(_proposal(conn, "afwa:ratecard:AFWA-MW-2026.1:2026-12-11"),
           "Rate card matches the federal page; rule id and source version recorded", d1)
    decide(_proposal(conn, "bdl:ratecard:BDL-MW-2026.1:2026-12-11"),
           "Rate card matches the Bellwether page", d1)
    decide(_proposal(conn, "afwa:notice:AFWA-2026-0042"),
           "Final notice, future effective; held until 2027-01-01. Note: says 'increase' but "
           "13.25 is below today's daily rate; flagged for legal follow-up", d1)
    decide(_proposal(conn, "bdl:notice:BDL-2026-0117"), "Final wage order, future effective", d1)
    write_results(conn, d1, out_dir)

    say("\n## Day 2: SIMULATED pages for 2026-12-12")
    d2 = date(2026, 12, 12)
    replay("afwa", FIX / "replay" / "federal_2026-12-12_SIMULATED.html")
    replay("bdl", FIX / "replay" / "bellwether_2026-12-12_SIMULATED.html")
    evaluate(d2, "before_day2_review")
    hostile = _proposal(conn, "afwa:notice:AFWA-2026-0046")
    reject(conn, hostile, REVIEWER, "Injection text and an implausible 5.00 rate; not on any "
           "other channel. Rejected; escalate to source owner")
    say(f"- REJECTED proposal {hostile} (hostile notice)")
    decide(_proposal(conn, "afwa:ratecard:AFWA-MW-2026.1:2026-12-12"), "Daily rate card", d2)
    decide(_proposal(conn, "bdl:ratecard:BDL-MW-2026.1:2026-12-12"), "Daily rate card", d2)
    decide(_proposal(conn, "bdl:notice:BDL-2026-0130"), "Correction of the 2027 rate", d2)
    decide(_proposal(conn, "bdl:notice:BDL-2026-0131"),
           "Retroactive correction of 2026-12-11; re-evaluates that date", d2)

    say("\n## Idempotency and failure handling")
    replay("afwa", FIX / "replay" / "federal_2026-12-12_SIMULATED.html")
    replay("afwa", FIX / "replay" / "federal_BROKEN_LAYOUT_SIMULATED.html")

    say("\n## A future-effective rule comes into force")
    d3 = date(2027, 1, 1)
    for res in process_due(conn, d3):
        say(f"- re-evaluated {res['eval_date']} ({res['decisions']})")

    for d in (d1, d2, d3):
        write_results(conn, d, out_dir)
    write_registry_and_audit(conn, out_dir)
    flags = conn.execute("SELECT status, COUNT(*) c FROM underpayment_flags GROUP BY status")
    say("\n## Flags\n" + json.dumps({r["status"]: r["c"] for r in flags}))
    (out_dir / "demo_log.md").write_text("\n".join(story) + "\n", encoding="utf-8")
