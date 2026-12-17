"""Deterministic decision engine: thresholds, rounding, precedence, abstention."""

from __future__ import annotations

from datetime import date

from atlas import config
from atlas.engine import (
    COMPLIANT,
    INSUFFICIENT_DATA,
    NON_COMPLIANT,
    NOT_APPLICABLE,
    REVIEW_REQUIRED,
    Pending,
    evaluate,
)
from atlas.registry import Rule
from tests.conftest import make_employee

D = date(2026, 12, 11)
NOW = "2026-12-11T00:00:00+00:00"


def rule(jur: str, amount: str, eff: str = "2026-12-11", rid: int = 1) -> Rule:
    return Rule(rid, jur, amount, "AST", "hour", eff, 1, "https://example.invalid", "ev", rid)


FED = rule(config.FED, "13.39", rid=1)
BW = rule(config.BW, "17.20", rid=2)


def test_equal_to_minimum_is_compliant() -> None:
    r = evaluate(make_employee(hourly_rate="13.39"), D, {config.FED: FED}, [], NOW)
    assert r["decision"] == COMPLIANT
    assert r["hourly_shortfall"] is None


def test_one_cent_below_is_non_compliant_with_weekly_amount() -> None:
    r = evaluate(make_employee(hourly_rate="13.38", hours_per_week="37.5"), D,
                 {config.FED: FED}, [], NOW)
    assert r["decision"] == NON_COMPLIANT
    assert r["hourly_shortfall"] == "0.01"
    assert r["estimated_weekly_underpayment"] == "0.38"  # 0.375 rounds up


def test_salary_is_compared_unrounded() -> None:
    # 27850.39 / (40 * 52) = 13.38961..., which would round to 13.39 and wrongly pass.
    e = make_employee(pay_basis="Annual Salary", hourly_rate="", annual_salary="27850.39")
    r = evaluate(e, D, {config.FED: FED}, [], NOW)
    assert r["decision"] == NON_COMPLIANT
    assert r["actual_hourly_wage"] == "13.39"
    assert r["hourly_shortfall"] == "0.01"  # 0.00038 is owed, rounded up


def test_state_rate_controls_when_higher() -> None:
    e = make_employee(work_state="Bellwether", home_state="Bellwether", hourly_rate="15")
    r = evaluate(e, D, {config.FED: FED, config.BW: BW}, [], NOW)
    assert r["decision"] == NON_COMPLIANT
    assert r["controlling_jurisdiction"] == config.BW
    assert r["controlling_minimum_wage"] == "17.20"
    assert {c["jurisdiction"] for c in r["candidate_rules"]} == {config.FED, config.BW}


def test_federal_controls_when_state_is_lower() -> None:
    low_bw = rule(config.BW, "12.00", rid=3)
    e = make_employee(work_state="Bellwether", home_state="Bellwether", hourly_rate="13")
    r = evaluate(e, D, {config.FED: FED, config.BW: low_bw}, [], NOW)
    assert r["controlling_jurisdiction"] == config.FED
    assert r["decision"] == NON_COMPLIANT


def test_missing_state_rule_never_passes_but_still_flags_federal_shortfall() -> None:
    e = make_employee(work_state="Bellwether", home_state="Bellwether", hourly_rate="15")
    assert evaluate(e, D, {config.FED: FED, config.BW: None}, [], NOW)["decision"] == \
        INSUFFICIENT_DATA
    low = make_employee(work_state="Bellwether", home_state="Bellwether", hourly_rate="9")
    assert evaluate(low, D, {config.FED: FED, config.BW: None}, [], NOW)["decision"] == \
        NON_COMPLIANT


def test_missing_wage_or_unknown_jurisdiction_abstains() -> None:
    assert evaluate(make_employee(hourly_rate=""), D, {config.FED: FED}, [], NOW)[
        "decision"] == INSUFFICIENT_DATA
    assert evaluate(make_employee(work_state="Elsewhere"), D, {config.FED: FED}, [], NOW)[
        "decision"] == INSUFFICIENT_DATA
    assert evaluate(make_employee(currency="USD"), D, {config.FED: FED}, [], NOW)[
        "decision"] == INSUFFICIENT_DATA
    assert evaluate(make_employee(), D, {config.FED: None}, [], NOW)["decision"] == \
        INSUFFICIENT_DATA


def test_future_start_date_is_not_applicable() -> None:
    r = evaluate(make_employee(start_date="2026-12-12"), D, {config.FED: FED}, [], NOW)
    assert r["decision"] == NOT_APPLICABLE


def test_pending_higher_rate_withholds_a_pass() -> None:
    p = Pending(9, config.FED, "13.50", "2026-12-11")
    r = evaluate(make_employee(hourly_rate="13.40"), D, {config.FED: FED}, [p], NOW)
    assert r["decision"] == REVIEW_REQUIRED


def test_pending_lower_rate_cannot_clear_an_underpayment() -> None:
    hostile = Pending(9, config.FED, "5.00", "2026-12-11")
    r = evaluate(make_employee(hourly_rate="8"), D, {config.FED: FED}, [hostile], NOW)
    assert r["decision"] == NON_COMPLIANT


def test_same_inputs_same_output() -> None:
    e = make_employee(hourly_rate="10")
    a = evaluate(e, D, {config.FED: FED}, [], NOW)
    b = evaluate(e, D, {config.FED: FED}, [], NOW)
    assert a == b
