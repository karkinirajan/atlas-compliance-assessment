"""Write results, rules, proposals and the audit log to files a reviewer can open."""

from __future__ import annotations

import csv
import json
import sqlite3
from datetime import date
from pathlib import Path

from atlas.evaluate import latest_results

CSV_COLUMNS = [
    "employee_id", "evaluation_date", "work_jurisdiction", "actual_hourly_wage", "currency",
    "controlling_minimum_wage", "controlling_jurisdiction", "controlling_rule_version",
    "decision", "hourly_shortfall", "estimated_weekly_underpayment", "source_url",
    "candidate_rules", "explanation", "evaluated_at",
]


def results_rows(conn: sqlite3.Connection, on: date) -> list[dict]:
    return latest_results(conn, on)


def write_results(conn: sqlite3.Connection, on: date, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = results_rows(conn, on)
    json_path = out_dir / f"results_{on.isoformat()}.json"
    json_path.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    csv_path = out_dir / f"results_{on.isoformat()}.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow({
                **{k: r.get(k) for k in CSV_COLUMNS if k in r},
                "candidate_rules": "; ".join(
                    f"{c['jurisdiction']} {c['amount']} from {c['effective_from']}"
                    for c in r["candidate_rules"]),
                "explanation": " | ".join(r["trace"]),
            })
    return json_path, csv_path


def _dump(conn: sqlite3.Connection, sql: str) -> list[dict]:
    out = []
    for row in conn.execute(sql).fetchall():
        d = dict(row)
        for k in ("reasons_json", "warnings_json", "detail_json", "items_json"):
            if k in d and d[k]:
                d[k.removesuffix("_json")] = json.loads(d.pop(k))
        out.append(d)
    return out


def write_registry_and_audit(conn: sqlite3.Connection, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    files = {
        "rule_registry.json": "SELECT * FROM rule_versions ORDER BY jurisdiction, "
                              "effective_from, version",
        "proposals.json": "SELECT id, source_id, item_key, classification, status, jurisdiction,"
                          " amount, currency, unit, effective_from, published_on, source_url,"
                          " evidence, reasons_json, warnings_json, decided_by, decided_at,"
                          " decision_note, rule_version_id, snapshot_id FROM proposals ORDER BY id",
        "snapshots.json": "SELECT id, source_id, url, fetched_at, origin, sha256, parse_ok,"
                          " parse_error FROM snapshots ORDER BY id",
        "source_checks.json": "SELECT * FROM source_checks ORDER BY id",
        "item_changes.json": "SELECT * FROM item_changes ORDER BY id",
        "underpayment_flags.json": "SELECT * FROM underpayment_flags ORDER BY id",
        "audit_log.json": "SELECT * FROM audit_events ORDER BY id",
    }
    paths = []
    for name, sql in files.items():
        p = out_dir / name
        p.write_text(json.dumps(_dump(conn, sql), indent=2, default=str), encoding="utf-8")
        paths.append(p)
    return paths
