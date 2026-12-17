"""The review UI renders untrusted text safely and records named decisions."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from atlas import config, web
from atlas.monitor import run_source


@pytest.fixture
def client(conn, monkeypatch) -> TestClient:
    monkeypatch.setattr(web, "_conn", lambda: conn)
    return TestClient(web.app)


def test_review_flow_and_escaping(client, conn, fed_day1, fed_day2) -> None:
    run_source(conn, config.SOURCES["afwa"], fed_day1, origin="replay")
    run_source(conn, config.SOURCES["afwa"], fed_day2, origin="replay")
    hostile = conn.execute("SELECT id FROM proposals WHERE item_key="
                           "'afwa:notice:AFWA-2026-0046'").fetchone()["id"]
    page = client.get(f"/proposals/{hostile}")
    assert page.status_code == 200 and "INJECTION_SUSPECTED" in page.text

    rejected = client.post(f"/proposals/{hostile}/reject",
                           data={"reviewer": "ops", "note": "hostile"}, follow_redirects=False)
    assert rejected.status_code == 303
    again = client.post(f"/proposals/{hostile}/approve", data={"reviewer": "ops"})
    assert again.status_code == 409  # a rejected proposal cannot be approved

    card = conn.execute("SELECT id FROM proposals WHERE item_key="
                        "'afwa:ratecard:AFWA-MW-2026.1:2026-12-12'").fetchone()["id"]
    ok = client.post(f"/proposals/{card}/approve", data={"reviewer": "ops", "note": "daily"},
                     follow_redirects=False)
    assert ok.status_code == 303
    assert conn.execute("SELECT approved_by FROM rule_versions").fetchone()[0] == "ops"


def test_raw_snapshot_is_served_as_text(client, conn, fed_day1) -> None:
    run_source(conn, config.SOURCES["afwa"], fed_day1, origin="replay")
    r = client.get("/snapshots/1")
    assert r.headers["content-type"].startswith("text/plain")
