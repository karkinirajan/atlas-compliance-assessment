"""Money arithmetic. Decimal only, never float.

Policy (also stated in the README and memo):
- Comparisons use full precision. A salaried hourly equivalent is never rounded before it
  is compared with the minimum, so rounding cannot turn an underpayment into a pass.
- Reported wages and minimums are rounded to 0.01 AST with ROUND_HALF_UP.
- Shortfalls (hourly and weekly) are rounded up to the next 0.01 AST, so an underpayment is
  never understated and a NON_COMPLIANT result never shows a 0.00 shortfall.
- Equality at the threshold is compliant: wage >= minimum passes.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, ROUND_UP, Decimal, InvalidOperation

CENT = Decimal("0.01")
WEEKS_PER_YEAR = Decimal(52)


class MoneyError(ValueError):
    """Raised when a value cannot be read as an exact decimal amount."""


def parse_amount(raw: object) -> Decimal | None:
    """Parse an amount from source text or CSV. Empty means missing, never zero."""
    if raw is None:
        return None
    text = str(raw).strip().replace(",", "")
    if text == "":
        return None
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise MoneyError(f"not a decimal amount: {raw!r}") from exc
    if not value.is_finite():
        raise MoneyError(f"not a finite amount: {raw!r}")
    return value


def round_money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def round_owed(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_UP)


def hourly_equivalent(annual_salary: Decimal, hours_per_week: Decimal) -> Decimal:
    """Annual salary spread over 52 weeks of scheduled hours, at full precision."""
    if hours_per_week <= 0:
        raise MoneyError("scheduled hours per week must be positive")
    return annual_salary / (hours_per_week * WEEKS_PER_YEAR)


def fmt(value: Decimal | None) -> str | None:
    return None if value is None else f"{round_money(value):.2f}"
