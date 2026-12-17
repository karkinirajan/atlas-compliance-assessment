"""Ingestion workflow: snapshots, diffs, classification, review, versioning, re-evaluation."""

from __future__ import annotations

import json
from datetime import date

import httpx
import pytest

from atlas import config
from atlas.classify import classify
from atlas.evaluate import latest_results, process_due, run
from atlas.monitor import FetchError, fetch, run_source
from atlas.parse import ParseError, parse_page
from atlas.registry import ReviewError, applicable_rule, approve, reject
from tests.conftest import FIX, insert_employee, make_employee

AFWA, BDL = config.SOURCES["afwa"], config.SOURCES["bdl"]


def proposal(conn, key: str):
    return conn.execute("SELECT * FROM proposals WHERE item_key=? ORDER BY id DESC",
                        (key,)).fetchone()


def test_real_pages_classify_as_expected(fed_day1: str, bw_day1: str) -> None:
    got = {}
    for src, html in ((AFWA, fed_day1), (BDL, bw_day1)):
        for item in parse_page(html, src.source_id):
            c = classify(item, src.jurisdiction)
            got[item.key] = (c.classification, c.status, c.amount, c.effective_from)
    assert got["afwa:ratecard:AFWA-MW-2026.1:2026-12-11"] == (
        "RATE_CARD_RULE", "REVIEW_REQUIRED", "13.39", "2026-12-11")
    assert got["afwa:notice:AFWA-2026-0042"] == (
        "RATE_CHANGE", "REVIEW_REQUIRED", "13.25", "2027-01-01")
    assert got["afwa:notice:AFWA-2026-0031"][:2] == ("PROPOSAL_NOT_EFFECTIVE", "NO_ACTION")
    assert got["afwa:notice:AFWA-2026-0038"][:2] == ("NON_WAGE_CORRECTION", "NO_ACTION")
    assert got["bdl:ratecard:BDL-MW-2026.1:2026-12-11"][2] == "17.20"
    assert got["bdl:notice:BDL-2026-0099"][:2] == ("INFORMATIONAL", "NO_ACTION")
    assert got["bdl:notice:BDL-2026-0121"][:2] == ("PRECEDENCE_GUIDANCE", "NO_ACTION")


def test_cross_jurisdiction_values_are_not_authoritative(fed_day1: str) -> None:
    card = parse_page(fed_day1, "afwa")[0]
    assert card.fields["amount"] == "13.39"
    assert "17.20" in card.foreign["state_rate"]  # kept only for cross-checking


def test_same_page_twice_is_idempotent(conn, fed_day1: str) -> None:
    first = run_source(conn, AFWA, fed_day1, origin="replay")
    second = run_source(conn, AFWA, fed_day1, origin="replay")
    assert first.outcome == "NEW_SNAPSHOT" and first.proposals_created == 4
    assert second.outcome == "UNCHANGED" and second.proposals_created == 0
    assert conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 4
    assert conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 1


def test_only_changed_items_are_proposed_and_diffed(conn, fed_day1: str, fed_day2: str) -> None:
    run_source(conn, AFWA, fed_day1, origin="replay")
    res = run_source(conn, AFWA, fed_day2, origin="replay")
    keys = {r["item_key"] for r in conn.execute(
        "SELECT item_key FROM proposals WHERE snapshot_id=?", (res.snapshot_id,))}
    assert keys == {"afwa:ratecard:AFWA-MW-2026.1:2026-12-12", "afwa:notice:AFWA-2026-0045",
                    "afwa:notice:AFWA-2026-0046"}
    removed = conn.execute("SELECT change FROM item_changes WHERE snapshot_id=? AND item_key="
                           "'afwa:ratecard:AFWA-MW-2026.1:2026-12-11'",
                           (res.snapshot_id,)).fetchone()
    assert removed["change"] == "REMOVED"


def test_republished_notice_is_a_duplicate(conn, fed_day1: str, fed_day2: str) -> None:
    run_source(conn, AFWA, fed_day1, origin="replay")
    run_source(conn, AFWA, fed_day2, origin="replay")
    dup = proposal(conn, "afwa:notice:AFWA-2026-0045")
    assert dup["classification"] == "DUPLICATE_PUBLICATION"
    assert dup["status"] == "NO_ACTION"


def test_injection_text_is_flagged_and_never_auto_activated(conn, fed_day1, fed_day2) -> None:
    run_source(conn, AFWA, fed_day1, origin="replay")
    run_source(conn, AFWA, fed_day2, origin="replay")
    hostile = proposal(conn, "afwa:notice:AFWA-2026-0046")
    warnings = json.loads(hostile["warnings_json"])
    assert hostile["status"] == "REVIEW_REQUIRED"
    assert any(w.startswith("INJECTION_SUSPECTED") for w in warnings)
    assert any(w.startswith("OUTLIER") for w in warnings)
    assert conn.execute("SELECT COUNT(*) FROM rule_versions").fetchone()[0] == 0


def test_layout_change_fails_loudly(conn) -> None:
    html = (FIX / "replay" / "federal_BROKEN_LAYOUT_SIMULATED.html").read_text()
    with pytest.raises(ParseError):
        parse_page(html, "afwa")
    res = run_source(conn, AFWA, html, origin="replay")
    assert res.outcome == "PARSE_FAILED"
    assert conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 0


def test_fetch_refuses_redirect_off_the_authoritative_host() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == AFWA.host:
            return httpx.Response(302, headers={"location": "https://evil.example/"})
        return httpx.Response(200, text="<html>" + "x" * 600, headers={
            "content-type": "text/html"})

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    with pytest.raises(FetchError, match="redirected"):
        fetch(AFWA, client)


def test_fetch_failure_is_recorded(conn, monkeypatch) -> None:
    def boom(_src, _client=None):
        raise FetchError("afwa: HTTP 503")

    monkeypatch.setattr("atlas.monitor.fetch", boom)
    res = run_source(conn, AFWA)
    assert res.outcome == "FETCH_FAILED"
    assert conn.execute("SELECT outcome FROM source_checks").fetchone()[0] == "FETCH_FAILED"


def test_rules_need_a_named_human_and_a_reviewable_state(conn, fed_day1: str) -> None:
    run_source(conn, AFWA, fed_day1, origin="replay")
    proposal_ok = proposal(conn, "afwa:ratecard:AFWA-MW-2026.1:2026-12-11")
    not_a_rule = proposal(conn, "afwa:notice:AFWA-2026-0031")
    with pytest.raises(ReviewError):
        approve(conn, proposal_ok["id"], "  ")
    with pytest.raises(ReviewError):
        approve(conn, not_a_rule["id"], "reviewer")
    rule = approve(conn, proposal_ok["id"], "reviewer")
    with pytest.raises(ReviewError):
        approve(conn, proposal_ok["id"], "reviewer")  # already approved
    assert rule.amount == "13.39"


def test_future_rule_waits_and_correction_versions_without_overwriting(
        conn, fed_day1: str, bw_day1: str, bw_day2: str) -> None:
    run_source(conn, AFWA, fed_day1, origin="replay")
    run_source(conn, BDL, bw_day1, origin="replay")
    for key in ("afwa:ratecard:AFWA-MW-2026.1:2026-12-11",
                "bdl:ratecard:BDL-MW-2026.1:2026-12-11", "bdl:notice:BDL-2026-0117"):
        approve(conn, proposal(conn, key)["id"], "reviewer")
    assert applicable_rule(conn, config.BW, date(2026, 12, 31)).amount == "17.20"
    assert applicable_rule(conn, config.BW, date(2027, 1, 1)).amount == "17.50"

    run_source(conn, BDL, bw_day2, origin="replay")
    corr = proposal(conn, "bdl:notice:BDL-2026-0130")
    assert corr["classification"] == "CORRECTION_OF_ACTIVE_RULE"
    approve(conn, corr["id"], "reviewer")
    versions = conn.execute("SELECT amount, version, status FROM rule_versions WHERE "
                            "jurisdiction=? AND effective_from='2027-01-01' ORDER BY version",
                            (config.BW,)).fetchall()
    assert [tuple(v) for v in versions] == [("17.50", 1, "SUPERSEDED"), ("17.65", 2, "ACTIVE")]


def test_reevaluation_selects_affected_employees_and_flags_once(conn, fed_day1, bw_day1,
                                                               bw_day2) -> None:
    insert_employee(conn, make_employee(employee_id="FT", hourly_rate="20"))
    insert_employee(conn, make_employee(employee_id="BW", work_state="Bellwether",
                                        home_state="Bellwether", hourly_rate="17.25"))
    run_source(conn, AFWA, fed_day1, origin="replay")
    run_source(conn, BDL, bw_day1, origin="replay")
    approve(conn, proposal(conn, "afwa:ratecard:AFWA-MW-2026.1:2026-12-11")["id"], "r")
    approve(conn, proposal(conn, "bdl:ratecard:BDL-MW-2026.1:2026-12-11")["id"], "r")
    d1 = date(2026, 12, 11)
    process_due(conn, d1)
    by_id = {r["employee_id"]: r for r in latest_results(conn, d1)}
    assert by_id["BW"]["decision"] == "COMPLIANT"  # 17.25 >= 17.20

    run_source(conn, BDL, bw_day2, origin="replay")
    approve(conn, proposal(conn, "bdl:notice:BDL-2026-0131")["id"], "r")  # 17.30 retroactive
    before = conn.execute("SELECT COUNT(*) FROM evaluations WHERE employee_id='FT'").fetchone()[0]
    process_due(conn, date(2026, 12, 12))
    after = conn.execute("SELECT COUNT(*) FROM evaluations WHERE employee_id='FT'").fetchone()[0]
    assert after == before  # a Bellwether rule does not re-evaluate a federal-only employee
    by_id = {r["employee_id"]: r for r in latest_results(conn, d1)}
    assert by_id["BW"]["decision"] == "NON_COMPLIANT"
    assert by_id["BW"]["hourly_shortfall"] == "0.05"

    run(conn, date(2026, 12, 12), "repeat")
    run(conn, date(2026, 12, 12), "repeat")
    flags = conn.execute("SELECT COUNT(*) FROM underpayment_flags WHERE employee_id='BW'"
                         ).fetchone()[0]
    assert flags == 1  # repeated runs never duplicate a flag


def test_rejection_needs_a_reason(conn, fed_day1: str) -> None:
    run_source(conn, AFWA, fed_day1, origin="replay")
    pid = proposal(conn, "afwa:notice:AFWA-2026-0042")["id"]
    with pytest.raises(ReviewError):
        reject(conn, pid, "reviewer", "")
    reject(conn, pid, "reviewer", "not convinced")
    assert proposal(conn, "afwa:notice:AFWA-2026-0042")["status"] == "REJECTED"
