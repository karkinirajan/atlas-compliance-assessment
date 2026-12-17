from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from atlas import config, db
from atlas.employees import Employee

FIX = config.FIXTURE_DIR


@pytest.fixture
def conn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> sqlite3.Connection:
    monkeypatch.setattr(config, "SNAPSHOT_DIR", tmp_path / "snapshots")
    return db.connect(tmp_path / "test.db")


@pytest.fixture
def fed_day1() -> str:
    return (FIX / "federal_2026-12-11.html").read_text(encoding="utf-8")


@pytest.fixture
def bw_day1() -> str:
    return (FIX / "bellwether_2026-12-11.html").read_text(encoding="utf-8")


@pytest.fixture
def fed_day2() -> str:
    return (FIX / "replay" / "federal_2026-12-12_SIMULATED.html").read_text(encoding="utf-8")


@pytest.fixture
def bw_day2() -> str:
    return (FIX / "replay" / "bellwether_2026-12-12_SIMULATED.html").read_text(encoding="utf-8")


def make_employee(**overrides: str) -> Employee:
    base = dict(employee_id="T-1", work_state="Federal Territory", pay_basis="Hourly",
                hourly_rate="13.39", annual_salary="", hours_per_week="40", currency="AST",
                employment_status="Active", coverage="Covered", start_date="2023-01-01",
                home_state="Federal Territory")
    base.update(overrides)
    return Employee(**base)


def insert_employee(conn: sqlite3.Connection, e: Employee) -> None:
    from dataclasses import asdict

    from atlas.employees import input_hash

    conn.execute(
        "INSERT INTO employees VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (*asdict(e).values(), input_hash(e), db.utcnow()))
    conn.commit()
