"""Employee import with data minimisation.

The supplied system-of-record file carries national IDs, bank tokens, dates of birth,
home addresses and similar fields that a minimum-wage check does not need. Only the
fields below are stored; everything else is dropped at the door.
"""

from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from pathlib import Path

from atlas.db import audit, transaction, utcnow

EXCEL_EPOCH = date(1899, 12, 30)

KEPT_COLUMNS = {
    "employee_id": "employee_id",
    "work_state": "work_state",
    "pay_basis": "pay_basis",
    "hourly_rate_ast": "hourly_rate",
    "annual_salary_ast": "annual_salary",
    "scheduled_hours_per_week": "hours_per_week",
    "currency": "currency",
    "employment_status": "employment_status",
    "minimum_wage_coverage": "coverage",
    "start_date": "start_date",
    "home_state": "home_state",
}


@dataclass(frozen=True)
class Employee:
    employee_id: str
    work_state: str
    pay_basis: str
    hourly_rate: str
    annual_salary: str
    hours_per_week: str
    currency: str
    employment_status: str
    coverage: str
    start_date: str
    home_state: str


def normalise_date(raw: str) -> str:
    """Accept ISO dates or spreadsheet serial numbers (the supplied file uses serials)."""
    raw = (raw or "").strip()
    if not raw:
        return ""
    if raw.isdigit():
        return (EXCEL_EPOCH + timedelta(days=int(raw))).isoformat()
    return date.fromisoformat(raw).isoformat()


def read_csv(path: Path) -> list[Employee]:
    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        missing = [c for c in KEPT_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"employee file is missing columns: {missing}")
        out = []
        for row in reader:
            values = {dst: (row.get(src) or "").strip() for src, dst in KEPT_COLUMNS.items()}
            values["start_date"] = normalise_date(values["start_date"])
            out.append(Employee(**values))
    ids = [e.employee_id for e in out]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate employee_id in employee file")
    return out


def input_hash(e: Employee) -> str:
    return hashlib.sha256(json.dumps(asdict(e), sort_keys=True).encode()).hexdigest()


def import_employees(conn: sqlite3.Connection, path: Path, actor: str = "import") -> dict:
    employees = read_csv(path)
    added = changed = same = 0
    with transaction(conn):
        for e in employees:
            h = input_hash(e)
            row = conn.execute("SELECT input_hash FROM employees WHERE employee_id=?",
                               (e.employee_id,)).fetchone()
            if row and row["input_hash"] == h:
                same += 1
                continue
            conn.execute(
                "INSERT OR REPLACE INTO employees (employee_id, work_state, pay_basis,"
                " hourly_rate, annual_salary, hours_per_week, currency, employment_status,"
                " coverage, start_date, home_state, input_hash, imported_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (*asdict(e).values(), h, utcnow()))
            added, changed = (added + 1, changed) if row is None else (added, changed + 1)
        audit(conn, actor, "EMPLOYEES_IMPORTED", "file", path.name, added=added,
              changed=changed, unchanged=same, dropped_columns="all personal fields not "
              "needed for the wage check")
    return {"added": added, "changed": changed, "unchanged": same}


def load(conn: sqlite3.Connection) -> list[Employee]:
    rows = conn.execute("SELECT * FROM employees ORDER BY employee_id").fetchall()
    return [Employee(**{k: r[k] for k in Employee.__dataclass_fields__}) for r in rows]
