"""The compliance decision. Pure, deterministic, no I/O, no LLM.

Given one employee, one evaluation date, the approved rules in force on that date and the
proposals still awaiting review, return a decision with a full trace. The same inputs
always give the same output, which is what makes a result reproducible from the audit log.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from atlas import config
from atlas.employees import Employee
from atlas.money import MoneyError, fmt, hourly_equivalent, parse_amount, round_owed
from atlas.registry import Rule

COMPLIANT = "COMPLIANT"
NON_COMPLIANT = "NON_COMPLIANT"
INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
REVIEW_REQUIRED = "REVIEW_REQUIRED"
NOT_APPLICABLE = "NOT_APPLICABLE"  # not employed or not covered on the evaluation date


@dataclass(frozen=True)
class Pending:
    proposal_id: int
    jurisdiction: str
    amount: str
    effective_from: str


class _Abstain(Exception):
    def __init__(self, decision: str, reason: str) -> None:
        super().__init__(reason)
        self.decision = decision
        self.reason = reason


def _wage(e: Employee, trace: list[str]) -> tuple[Decimal, Decimal | None]:
    try:
        hours = parse_amount(e.hours_per_week)
        basis = e.pay_basis.strip().lower()
        if basis == "hourly":
            rate = parse_amount(e.hourly_rate)
            if rate is None:
                raise _Abstain(INSUFFICIENT_DATA, "hourly employee has no hourly rate")
            trace.append(f"Hourly rate {rate} AST")
            return rate, hours
        if basis == "annual salary":
            salary = parse_amount(e.annual_salary)
            if salary is None or hours is None:
                raise _Abstain(INSUFFICIENT_DATA,
                               "salaried employee needs annual salary and scheduled hours")
            rate = hourly_equivalent(salary, hours)
            trace.append(f"Salary {salary} / ({hours} h x 52 weeks) = {rate:.6f} AST/h "
                         "(compared at full precision)")
            return rate, hours
    except MoneyError as exc:
        raise _Abstain(INSUFFICIENT_DATA, f"unreadable pay data: {exc}") from exc
    raise _Abstain(INSUFFICIENT_DATA, f"unknown pay basis {e.pay_basis!r}")


def _decide(wage: Decimal, minimum: Decimal) -> str:
    return COMPLIANT if wage >= minimum else NON_COMPLIANT


def _controlling(candidates: dict[str, Decimal]) -> tuple[str, Decimal]:
    """Higher rate controls; on a tie the more specific (state) jurisdiction is named."""
    order = sorted(candidates.items(),
                   key=lambda kv: (kv[1], kv[0] != config.FED), reverse=True)
    return order[0]


def evaluate(
    e: Employee,
    on: date,
    rules: dict[str, Rule | None],
    pending: list[Pending],
    evaluated_at: str,
) -> dict:
    trace: list[str] = [f"Evaluation date {on.isoformat()}"]
    result: dict = {
        "employee_id": e.employee_id,
        "evaluation_date": on.isoformat(),
        "work_jurisdiction": e.work_state or None,
        "actual_hourly_wage": None,
        "currency": e.currency or None,
        "candidate_rules": [],
        "controlling_minimum_wage": None,
        "controlling_jurisdiction": None,
        "controlling_rule_version_id": None,
        "controlling_rule_version": None,
        "decision": None,
        "hourly_shortfall": None,
        "estimated_weekly_underpayment": None,
        "source_url": None,
        "evidence": None,
        "trace": trace,
        "evaluated_at": evaluated_at,
    }
    try:
        jurisdictions = config.WORK_STATE_TO_JURISDICTIONS.get(e.work_state)
        if jurisdictions is None:
            raise _Abstain(INSUFFICIENT_DATA, f"unknown work jurisdiction {e.work_state!r}")
        trace.append(f"Work location {e.work_state} -> jurisdictions {list(jurisdictions)}")

        if e.employment_status.strip().lower() != "active":
            raise _Abstain(NOT_APPLICABLE, f"employment status {e.employment_status!r}")
        if not e.coverage:
            raise _Abstain(INSUFFICIENT_DATA, "minimum-wage coverage is missing")
        if e.coverage.strip().lower() != "covered":
            raise _Abstain(NOT_APPLICABLE, f"coverage {e.coverage!r}")
        if e.start_date and date.fromisoformat(e.start_date) > on:
            raise _Abstain(NOT_APPLICABLE, f"starts {e.start_date}, after the evaluation date")
        if e.currency != config.CURRENCY:
            raise _Abstain(INSUFFICIENT_DATA, f"wage currency {e.currency!r} is not AST")

        wage, hours = _wage(e, trace)
        result["actual_hourly_wage"] = fmt(wage)

        candidates: dict[str, Decimal] = {}
        for jur in jurisdictions:
            rule = rules.get(jur)
            if rule is None:
                trace.append(f"No approved rule for {jur} on this date")
                continue
            amount = Decimal(rule.amount)
            candidates[jur] = amount
            result["candidate_rules"].append({
                "jurisdiction": jur, "rule_version_id": rule.id, "version": rule.version,
                "amount": rule.amount, "effective_from": rule.effective_from,
                "source_url": rule.source_url,
            })
            trace.append(f"Candidate {jur}: {rule.amount} AST/h from {rule.effective_from} "
                         f"(rule version {rule.id} v{rule.version})")

        if config.FED not in candidates:
            raise _Abstain(INSUFFICIENT_DATA, "no approved federal rule in force")
        missing = [j for j in jurisdictions if j not in candidates]
        if missing:
            # A missing state rule can only raise the minimum, so a federal shortfall is
            # already certain; a federal pass is not.
            if wage < candidates[config.FED]:
                trace.append(f"No approved rule for {missing}; wage is below the federal "
                             "minimum, so the underpayment holds whatever the state rate is")
            else:
                raise _Abstain(INSUFFICIENT_DATA,
                               f"no approved rule for {missing}; cannot confirm compliance")

        jur, minimum = _controlling(candidates)
        rule = rules[jur]
        assert rule is not None
        trace.append(f"Controlling: {jur} at {minimum} AST/h (higher rate is more protective)")
        decision = _decide(wage, minimum)
        trace.append(f"{fmt(wage)} {'>=' if decision == COMPLIANT else '<'} {minimum} -> "
                     f"{decision}")

        # Would a proposal still awaiting review change the answer? Only a pass is withheld:
        # a pending higher rate could turn COMPLIANT into an underpayment, so that result is
        # held for review. A pending lower rate does not lift a flag until a human approves
        # it, so an unreviewed (possibly hostile) notice can never clear an underpayment.
        for p in pending:
            if p.jurisdiction not in jurisdictions:
                continue
            current = rules.get(p.jurisdiction)
            if current and p.effective_from < current.effective_from:
                continue
            alt = dict(candidates) | {p.jurisdiction: Decimal(p.amount)}
            alt_decision = _decide(wage, _controlling(alt)[1])
            if decision == COMPLIANT and alt_decision == NON_COMPLIANT:
                raise _Abstain(REVIEW_REQUIRED,
                               f"proposal {p.proposal_id} ({p.jurisdiction} {p.amount} from "
                               f"{p.effective_from}) awaits review and would make this an "
                               "underpayment")
            if decision == NON_COMPLIANT and alt_decision == COMPLIANT:
                trace.append(f"Note: unreviewed proposal {p.proposal_id} ({p.amount}) would "
                             "lower the minimum; the flag stands until a human approves it")

        # The state rate follows hours physically worked in Bellwether. The data only has a
        # work location, so a cross-border home location is surfaced when it matters.
        if e.home_state and e.home_state != e.work_state:
            alt_jurs = config.WORK_STATE_TO_JURISDICTIONS.get(e.home_state, ())
            alt = {j: candidates[j] for j in alt_jurs if j in candidates}
            alt_decision = _decide(wage, _controlling(alt)[1]) if alt else decision
            if decision == COMPLIANT and alt_decision == NON_COMPLIANT:
                raise _Abstain(REVIEW_REQUIRED,
                               f"home state {e.home_state} differs from work state; if hours "
                               "were physically worked there, this would be an underpayment")
            if decision == NON_COMPLIANT and alt_decision == COMPLIANT:
                trace.append(f"Note: home state {e.home_state} differs; the flag stands, but "
                             "check where hours were physically worked")

        result.update({
            "controlling_minimum_wage": fmt(minimum),
            "controlling_jurisdiction": jur,
            "controlling_rule_version_id": rule.id,
            "controlling_rule_version": f"{jur}@{rule.effective_from}#v{rule.version}",
            "decision": decision,
            "source_url": rule.source_url,
            "evidence": rule.evidence,
        })
        if decision == NON_COMPLIANT:
            shortfall = minimum - wage
            result["hourly_shortfall"] = f"{round_owed(shortfall):.2f}"
            if hours is not None:
                result["estimated_weekly_underpayment"] = f"{round_owed(shortfall * hours):.2f}"
                trace.append(f"Weekly underpayment {shortfall:.6f} x {hours} h = "
                             f"{result['estimated_weekly_underpayment']} AST")
    except _Abstain as ab:
        result["decision"] = ab.decision
        trace.append(f"{ab.decision}: {ab.reason}")
    return result
