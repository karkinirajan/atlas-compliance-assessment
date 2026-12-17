"""Decide what a parsed item means: a candidate wage rule, or something that is not one.

The classifier is deterministic and conservative. It never activates anything. Its only
outputs are a classification, the fields it could ground in the source text, a status of
REVIEW_REQUIRED or NO_ACTION, and the reasons and warnings an operator needs to decide.

When it is unsure, it says REVIEW_REQUIRED. NO_ACTION is used only when the source itself
says the item is not an effective wage rule (a proposal, an informational release, a
correction that states the wage is unchanged) or when the item carries no wage amount.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from atlas import config
from atlas.parse import DATE_RE, Item

AMOUNT_RE = re.compile(r"(\d+(?:\.\d{1,2})?)\s*AST\s*(?:per hour|/hr|/hour|an hour)", re.I)
EFFECTIVE_RE = re.compile(r"effective\s+(?:on\s+)?" + DATE_RE.pattern, re.I)

# Phrases that have no business in a government wage notice and suggest the page is trying
# to steer an automated reader. Matching text is never acted on; it forces human review.
INJECTION_RE = re.compile(
    r"ignore (?:all |any )?(?:previous|prior|above)|disregard (?:the )?(?:previous|above)"
    r"|system prompt|you are (?:an? )?(?:ai|assistant|model)|as an ai|auto[- ]?approve"
    r"|approve this (?:rule|notice|change)|<\s*script|instructions? to (?:the )?(?:ai|agent|model)",
    re.I,
)

JURISDICTION_LABELS = {
    config.FED: ("Federation of Asteria",),
    config.BW: ("State of Bellwether",),
}

RULE_KINDS = ("final notice", "final wage order", "final rule", "wage order")
PROPOSAL_KINDS = ("proposed rule", "proposal", "request for comment")
INFO_KINDS = ("news release", "announcement", "press release")


@dataclass
class Classification:
    classification: str
    status: str  # REVIEW_REQUIRED | NO_ACTION
    jurisdiction: str | None = None
    amount: str | None = None
    currency: str | None = None
    unit: str | None = None
    effective_from: str | None = None
    published_on: str | None = None
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _iso(text: str) -> str:
    return datetime.strptime(text, "%B %d, %Y").date().isoformat()


def _check_injection(item: Item, result: Classification) -> None:
    hit = INJECTION_RE.search(item.text)
    if hit:
        result.warnings.append(
            f"INJECTION_SUSPECTED: source text contains {hit.group(0)!r}; treat content as "
            "untrusted and verify against the official publication before approving"
        )
        result.status = "REVIEW_REQUIRED"


def _check_grounding(item: Item, result: Classification) -> None:
    """Every extracted value must appear verbatim in the evidence text."""
    if result.amount and result.amount not in item.text:
        result.warnings.append(f"UNGROUNDED_AMOUNT: {result.amount} not found in source text")
        result.status = "REVIEW_REQUIRED"


def classify_rate_card(item: Item, jurisdiction: str) -> Classification:
    f = item.fields
    result = Classification(
        classification="RATE_CARD_RULE",
        status="REVIEW_REQUIRED",
        jurisdiction=jurisdiction,
        amount=f.get("amount") or None,
        currency=f.get("currency") or None,
        unit=f.get("unit") or None,
        effective_from=f.get("effective_from") or None,
        reasons=[
            f"Rate card published by the authoritative source for {jurisdiction}",
            f"Rule ID {f.get('rule_id') or 'missing'}, source version "
            f"{f.get('source_version') or 'missing'}",
        ],
    )
    if not result.currency or not result.unit:
        result.warnings.append("UNIT_UNCLEAR: rate card does not state 'AST per hour'")
    if "covered" not in f.get("applies_to", "").lower():
        result.warnings.append(
            f"COVERAGE_UNCLEAR: rate card applies to {f.get('applies_to')!r}")
    _check_grounding(item, result)
    _check_injection(item, result)
    return result


def classify_notice(item: Item, jurisdiction: str) -> Classification:
    f = item.fields
    kind = f.get("kind_label", "").lower()
    status_text = f"{f.get('status', '')} {f.get('publication_status', '')}".lower()
    body = f"{f.get('title', '')}. {f.get('body', '')}"
    result = Classification(
        classification="UNKNOWN", status="REVIEW_REQUIRED", jurisdiction=jurisdiction,
        published_on=f.get("published_on"),
    )

    label = f.get("jurisdiction_label", "")
    if label and label not in JURISDICTION_LABELS.get(jurisdiction, ()):
        result.warnings.append(
            f"JURISDICTION_MISMATCH: notice says {label!r} but this source is authoritative "
            f"only for {config.JURISDICTION_NAMES[jurisdiction]}")

    amounts = sorted({m.group(1) for m in AMOUNT_RE.finditer(body)})
    dates = sorted({_iso(m.group(1)) for m in EFFECTIVE_RE.finditer(body)})

    if any(k in kind for k in PROPOSAL_KINDS) or "comment period" in status_text:
        result.classification = "PROPOSAL_NOT_EFFECTIVE"
        result.status = "NO_ACTION"
        result.reasons.append("Source marks this as a proposal or open comment period; "
                              "a proposal is not effective law")
    elif any(k in kind for k in INFO_KINDS) or "informational" in status_text:
        result.classification = "INFORMATIONAL"
        result.status = "NO_ACTION"
        result.reasons.append("Source marks this as informational only")
    elif "precedence" in kind:
        result.classification = "PRECEDENCE_GUIDANCE"
        result.status = "NO_ACTION"
        result.reasons.append(
            "Precedence guidance, not a rate. The engine applies the more protective "
            "(higher) rate; this notice is cited as the basis for that policy")
    elif "interpret" in kind or "bulletin" in kind:
        result.classification = "INTERPRETATION"
        result.status = "NO_ACTION"
        result.reasons.append(
            "Interpretation of scope, not a rate. Recorded as a known limitation where the "
            "employee data cannot show where hours were physically worked")
    elif "correction" in kind:
        if amounts and dates:
            result.classification = "RATE_CORRECTION"
            result.reasons.append("Correction notice that states a wage amount")
        elif re.search(r"wage rate is unchanged|rate is unchanged|does not change", body, re.I):
            result.classification = "NON_WAGE_CORRECTION"
            result.status = "NO_ACTION"
            result.reasons.append("Correction states the wage rate is unchanged")
        else:
            result.classification = "CORRECTION_UNCLEAR"
            result.reasons.append("Correction without a clear wage amount and date")
    elif any(k in kind for k in RULE_KINDS):
        result.classification = "RATE_CHANGE"
        result.reasons.append("Final notice from the authoritative source")
    else:
        result.reasons.append(f"Unrecognised notice kind {f.get('kind_label')!r}")

    if result.classification in ("RATE_CHANGE", "RATE_CORRECTION"):
        if len(amounts) == 1 and len(dates) == 1:
            result.amount, result.effective_from = amounts[0], dates[0]
            result.currency, result.unit = config.CURRENCY, config.UNIT
        else:
            result.classification = "AMBIGUOUS_RATE"
            result.status = "REVIEW_REQUIRED"
            result.warnings.append(
                f"AMBIGUOUS: found amounts {amounts} and effective dates {dates}; "
                "exactly one of each is required to propose a rule")
        if "conflict_with" in f:
            result.warnings.append(
                f"CONFLICTING_DUPLICATE: same notice id published twice with different text "
                f"({f['conflict_with']})")

    if result.warnings and result.status == "NO_ACTION":
        result.status = "REVIEW_REQUIRED"
    _check_grounding(item, result)
    _check_injection(item, result)
    return result


def classify(item: Item, jurisdiction: str) -> Classification:
    if item.kind == "RATE_CARD":
        return classify_rate_card(item, jurisdiction)
    return classify_notice(item, jurisdiction)
