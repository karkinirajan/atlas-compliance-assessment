"""Parse a source's HTML into structured items.

Only structure is read here. Nothing in this module decides whether an item is a rule;
that is classify.py's job, and activation is a human's job.

Both fictional sites share a layout: one rate card (an <aside class="rate-card">) and a list
of <article class="notice"> elements. If either anchor disappears, parsing fails loudly
with ParseError so a site redesign shows up as a monitoring alert, not as "no changes".
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime

from bs4 import BeautifulSoup, Tag

from atlas.money import MoneyError, parse_amount

DATE_RE = re.compile(r"([A-Z][a-z]+ \d{1,2}, \d{4})")


class ParseError(RuntimeError):
    """The page no longer has the structure the parser depends on."""


@dataclass(frozen=True)
class Item:
    """One thing a source published: its rate card, or one notice."""

    key: str
    kind: str  # RATE_CARD | NOTICE
    source_id: str
    fields: dict[str, str]
    text: str  # visible text of the element, whitespace-normalised: the evidence
    foreign: dict[str, str] = field(default_factory=dict)  # values about other jurisdictions

    @property
    def content_hash(self) -> str:
        payload = json.dumps({"fields": self.fields, "text": self.text}, sort_keys=True)
        return hashlib.sha256(payload.encode()).hexdigest()

    def to_json(self) -> dict[str, object]:
        return asdict(self) | {"content_hash": self.content_hash}


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def parse_date(text: str) -> date:
    match = DATE_RE.search(text)
    if not match:
        raise ParseError(f"no date in {text!r}")
    try:
        return datetime.strptime(match.group(1), "%B %d, %Y").date()
    except ValueError as exc:
        raise ParseError(f"unreadable date {match.group(1)!r}") from exc


def _definition_list(dl: Tag | None) -> dict[str, str]:
    if dl is None:
        return {}
    out: dict[str, str] = {}
    for dt in dl.find_all("dt"):
        dd = dt.find_next_sibling("dd")
        if dd is not None:
            out[clean(dt.get_text(" "))] = clean(dd.get_text(" "))
    return out


def _rate_card(soup: BeautifulSoup, source_id: str) -> Item:
    card = soup.select_one("aside.rate-card")
    if card is None:
        raise ParseError("rate card (aside.rate-card) not found")
    rate_el = card.select_one(".rate")
    if rate_el is None:
        raise ParseError("rate value (.rate) not found in rate card")
    try:
        amount = parse_amount(clean(rate_el.get_text()))
    except MoneyError as exc:
        raise ParseError(f"rate value unreadable: {exc}") from exc
    if amount is None:
        raise ParseError("rate value is empty")

    details = _definition_list(card.find("dl"))
    effective_raw = details.get("Effective")
    if not effective_raw:
        raise ParseError("rate card has no Effective date")
    effective = parse_date(effective_raw)
    rule_id = details.get("Rule ID", "")
    text = clean(card.get_text(" "))
    unit_ok = "AST per hour" in text or "AST/hr" in text

    foreign: dict[str, str] = {}
    if "State rate" in details:  # a federal page quoting a state value
        foreign["state_rate"] = details["State rate"]
    comparison = card.select_one(".comparison")
    if comparison is not None:  # a state page quoting the federal value
        for div in comparison.find_all("div"):
            label = div.find("span")
            value = div.find("strong")
            if label and value and "federal" in label.get_text().lower():
                foreign["federal_rate"] = clean(value.get_text(" "))

    fields = {
        "amount": str(amount),
        "currency": "AST" if unit_ok else "",
        "unit": "hour" if unit_ok else "",
        "effective_from": effective.isoformat(),
        "rule_id": rule_id,
        "source_version": details.get("Source version", ""),
        "applies_to": details.get("Applies to") or details.get("Coverage", ""),
    }
    key = f"{source_id}:ratecard:{rule_id or 'unknown'}:{effective.isoformat()}"
    return Item(key=key, kind="RATE_CARD", source_id=source_id, fields=fields, text=text,
                foreign=foreign)


def _notices(soup: BeautifulSoup, source_id: str) -> list[Item]:
    items: list[Item] = []
    for art in soup.select("article.notice"):
        meta_el = art.find(lambda t: isinstance(t, Tag) and any(
            "meta" in c for c in (t.get("class") or [])))
        spans = [clean(s.get_text(" ")) for s in meta_el.find_all("span")] if meta_el else []
        if len(spans) < 3:
            raise ParseError("notice metadata (kind, date, id) not found")
        kind_label, published_raw, notice_id = spans[0], spans[1], spans[2]
        title_el = art.find("h3")
        body_el = art.find("p")
        details = _definition_list(art.find("dl"))
        status_el = art.find(lambda t: isinstance(t, Tag) and any(
            "foot" in c for c in (t.get("class") or [])))
        status = clean(status_el.find("span").get_text(" ")) if status_el and status_el.find(
            "span") else ""
        fields = {
            "notice_id": notice_id,
            "kind_label": kind_label,
            "published_on": parse_date(published_raw).isoformat(),
            "title": clean(title_el.get_text(" ")) if title_el else "",
            "body": clean(body_el.get_text(" ")) if body_el else "",
            "status": status,
            "jurisdiction_label": details.get("Jurisdiction", ""),
            "publication_status": details.get("Publication status", ""),
            "source_version": details.get("Source version", ""),
        }
        items.append(Item(
            key=f"{source_id}:notice:{notice_id}",
            kind="NOTICE",
            source_id=source_id,
            fields=fields,
            text=clean(art.get_text(" ")),
        ))
    return items


def parse_page(html: str, source_id: str) -> list[Item]:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "template"]):
        tag.decompose()
    raw = [_rate_card(soup, source_id), *_notices(soup, source_id)]
    # The same notice can be published twice on one page. An identical repeat is dropped;
    # a repeat with different content is kept under a distinct key and marked as a conflict
    # so it is sent to review instead of silently replacing the first copy.
    items: list[Item] = []
    seen: dict[str, str] = {}
    for item in raw:
        if item.key not in seen:
            seen[item.key] = item.content_hash
            items.append(item)
        elif seen[item.key] != item.content_hash:
            n = sum(1 for i in items if i.key.startswith(item.key))
            items.append(Item(
                key=f"{item.key}#conflict{n}", kind=item.kind, source_id=item.source_id,
                fields=item.fields | {"conflict_with": item.key}, text=item.text,
                foreign=item.foreign,
            ))
    return items
