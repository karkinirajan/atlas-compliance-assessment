"""Command line entry point: `atlas <command>`.

    atlas init && atlas import-employees
    atlas monitor                      # fetch both sources now
    atlas proposals                    # what needs review
    atlas approve 3 --by "A. Reviewer" --note "matches rate card" --as-of 2026-12-11
    atlas evaluate --date 2026-12-11
    atlas tick --date 2027-01-01       # re-evaluations that have become due
    atlas serve                        # review UI on http://127.0.0.1:8000
    atlas demo                         # replay saved snapshots end to end into ./outputs
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date
from pathlib import Path

from atlas import config, db
from atlas.employees import import_employees
from atlas.evaluate import process_due, run
from atlas.export import write_registry_and_audit, write_results
from atlas.monitor import run_source, source_health
from atlas.registry import ReviewError, approve, reject, reopen

log = logging.getLogger("atlas")


def _print(obj: object) -> None:
    print(json.dumps(obj, indent=2, default=str))


def cmd_init(_: argparse.Namespace) -> None:
    db.connect()
    print(f"database ready at {config.DB_PATH}")


def cmd_import(a: argparse.Namespace) -> None:
    _print(import_employees(db.connect(), Path(a.file)))


def cmd_monitor(a: argparse.Namespace) -> None:
    conn = db.connect()
    sources = [config.SOURCES[a.source]] if a.source else list(config.SOURCES.values())
    for src in sources:
        html = Path(a.replay).read_text(encoding="utf-8") if a.replay else None
        _print(run_source(conn, src, html=html, origin="replay" if a.replay else "live").__dict__)


def cmd_proposals(a: argparse.Namespace) -> None:
    where = "" if a.all else "WHERE status IN ('REVIEW_REQUIRED','DISCOVERED')"
    for r in db.connect().execute(
            "SELECT id, item_key, classification, status, jurisdiction, amount, effective_from,"
            f" warnings_json FROM proposals {where} ORDER BY id").fetchall():
        warn = json.loads(r["warnings_json"])
        print(f"#{r['id']:<3} {r['status']:<15} {r['classification']:<26} "
              f"{r['jurisdiction'] or '':<7} {r['amount'] or '':>6} {r['effective_from'] or '':<10}"
              f" {r['item_key']}" + (f"\n      ! {'; '.join(warn)}" if warn else ""))


def cmd_approve(a: argparse.Namespace) -> None:
    conn = db.connect()
    _print(approve(conn, a.proposal_id, a.by, a.note or "").__dict__)
    if a.as_of:
        _print(process_due(conn, date.fromisoformat(a.as_of)))


def cmd_reject(a: argparse.Namespace) -> None:
    reject(db.connect(), a.proposal_id, a.by, a.note)


def cmd_reopen(a: argparse.Namespace) -> None:
    reopen(db.connect(), a.proposal_id, a.by, a.note)


def cmd_rules(_: argparse.Namespace) -> None:
    for r in db.connect().execute(
            "SELECT * FROM rule_versions ORDER BY jurisdiction, effective_from, version"):
        print(f"rule {r['id']:<3} {r['jurisdiction']:<7} {r['amount']:>6} AST/h from "
              f"{r['effective_from']} v{r['version']} {r['status']:<10} approved by "
              f"{r['approved_by']} (proposal {r['proposal_id']})")


def cmd_evaluate(a: argparse.Namespace) -> None:
    conn = db.connect()
    on = date.fromisoformat(a.date)
    _print(run(conn, on, "manual"))
    print("wrote", *write_results(conn, on, Path(a.out)))


def cmd_tick(a: argparse.Namespace) -> None:
    _print(process_due(db.connect(), date.fromisoformat(a.date)))


def cmd_export(a: argparse.Namespace) -> None:
    conn = db.connect()
    if a.date:
        print("wrote", *write_results(conn, date.fromisoformat(a.date), Path(a.out)))
    print("wrote", *write_registry_and_audit(conn, Path(a.out)))


def cmd_health(_: argparse.Namespace) -> None:
    _print(source_health(db.connect()))


def cmd_serve(a: argparse.Namespace) -> None:
    import uvicorn

    uvicorn.run("atlas.web:app", host=a.host, port=a.port)


def cmd_demo(a: argparse.Namespace) -> None:
    from atlas.demo import run_demo

    run_demo(Path(a.out))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="atlas", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init").set_defaults(func=cmd_init)
    s = sub.add_parser("import-employees")
    s.add_argument("--file", default=str(config.EMPLOYEE_CSV))
    s.set_defaults(func=cmd_import)
    s = sub.add_parser("monitor")
    s.add_argument("--source", choices=list(config.SOURCES))
    s.add_argument("--replay", help="saved HTML snapshot to replay (needs --source)")
    s.set_defaults(func=cmd_monitor)
    s = sub.add_parser("proposals")
    s.add_argument("--all", action="store_true")
    s.set_defaults(func=cmd_proposals)
    s = sub.add_parser("approve")
    s.add_argument("proposal_id", type=int)
    s.add_argument("--by", required=True)
    s.add_argument("--note")
    s.add_argument("--as-of", help="also run re-evaluations due on or before this date")
    s.set_defaults(func=cmd_approve)
    for name, fn in (("reject", cmd_reject), ("reopen", cmd_reopen)):
        s = sub.add_parser(name)
        s.add_argument("proposal_id", type=int)
        s.add_argument("--by", required=True)
        s.add_argument("--note", required=True)
        s.set_defaults(func=fn)
    sub.add_parser("rules").set_defaults(func=cmd_rules)
    sub.add_parser("health").set_defaults(func=cmd_health)
    s = sub.add_parser("evaluate")
    s.add_argument("--date", required=True)
    s.add_argument("--out", default=str(config.OUTPUT_DIR))
    s.set_defaults(func=cmd_evaluate)
    s = sub.add_parser("tick")
    s.add_argument("--date", required=True)
    s.set_defaults(func=cmd_tick)
    s = sub.add_parser("export")
    s.add_argument("--date")
    s.add_argument("--out", default=str(config.OUTPUT_DIR))
    s.set_defaults(func=cmd_export)
    s = sub.add_parser("serve")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.set_defaults(func=cmd_serve)
    s = sub.add_parser("demo")
    s.add_argument("--out", default=str(config.OUTPUT_DIR))
    s.set_defaults(func=cmd_demo)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if getattr(args, "replay", None) and not getattr(args, "source", None):
        log.error("--replay needs --source")
        return 2
    try:
        args.func(args)
    except ReviewError as exc:
        log.error("review refused: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
