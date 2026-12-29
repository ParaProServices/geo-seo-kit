"""Compare explicit prices and placeholders in saved text and Product/Offer data."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
import re

from .common import DeadlineBudget, decode_json, require
from .schema_audit import _types

_CURRENCIES = {"$": "USD", "£": "GBP", "€": "EUR", "¥": "JPY"}
_UNIT = r"(?:[$£€¥]|(?<![a-z])(?:USD|EUR|GBP|JPY|CAD|AUD|INR|CHF|NZD))"
_AMOUNT = r"(?:[0-9]{1,3}(?:,[0-9]{3}){1,4}|[0-9]{1,15})(?:\.[0-9]{1,6})?"
_MONEY = re.compile(
    rf"(?:({_UNIT})\s*({_AMOUNT})(?![0-9]|\.[0-9])|"
    rf"(?<![0-9.,])({_AMOUNT})\s*({_UNIT})(?![a-z]))"
    r"(?:\s*(?:(?:/|per\b)\s*)?(month(?:ly)?|mo|year(?:ly)?|yr|annually|week(?:ly)?|day|daily)\b)?",
    re.I,
)
_PERIOD_ONLY = re.compile(
    r"^\s*(?:(?:/|per\b)\s*)?(?:month(?:ly)?|mo|year(?:ly)?|yr|annually|week(?:ly)?|day|daily)\s*$",
    re.I,
)
_PLACEHOLDER = re.compile(r"\b(?:coming\s+soon|available\s+soon|to\s+be\s+announced|tbd|tba)\b", re.I)
_PRICING = re.compile(r"\b(?:pric(?:e|es|ing)|plans?|rates?|costs?|tiers?|subscriptions?)\b", re.I)
_FREE = re.compile(r"\W*(?:(?:price|pricing)\W+)?free(?:\s+(?:plan|tier))?\W*", re.I)
_STARTING = re.compile(r"\b(?:from|start(?:ing|s)? at)\s*(?:[$£€¥]|[A-Z]{3}\s*\d)", re.I)
_PERIODS = {
    "month": {"mo", "month", "monthly", "mon", "p1m"},
    "year": {"yr", "year", "yearly", "annually", "ann", "p1y"},
    "week": {"week", "weekly", "wks", "p1w"},
    "day": {"day", "daily", "p1d"},
}


def _period(value):
    key = str(value).strip().lower()
    return next((unit for unit, aliases in _PERIODS.items() if key in aliases), "")


@dataclass
class _Evidence:
    # Use decimal strings so numeric JSON-LD and formatted page prices agree.
    prices: set[tuple[str, str, str]] = field(default_factory=set)
    placeholder: bool = False
    invalid_blocks: int = 0
    offers_seen: bool = False
    starting_price: bool = False

    def add(self, amount, currency, period):
        value = Decimal(str(amount).replace(",", ""))
        if not value.is_finite() or value < 0 or not -6 <= value.adjusted() <= 14:
            return
        code = currency.strip().upper() if isinstance(currency, str) else ""
        code = _CURRENCIES.get(code, code)
        price = format(value.normalize(), "f") if value else "0"
        self.prices.add((price, code if re.fullmatch("[A-Z]{3}", code) else "", _period(period)))
        require(len(self.prices) <= 128, "Too many distinct prices in one pricing source")

    def text(self, line: str, *, price_field=False):
        if _FREE.fullmatch(line):
            self.add(0, "", "")
        if _STARTING.search(line):
            self.starting_price = True
        for match in _MONEY.finditer(line):
            unit, value, trailing_value, trailing_unit, period = match.groups()
            self.add(value or trailing_value, unit or trailing_unit, period)
        placeholder = _PLACEHOLDER.search(line)
        if placeholder and (
            price_field
            or _PRICING.search(line)
            or not re.search(r"\w", line[: placeholder.start()] + line[placeholder.end() :])
        ):
            self.placeholder = True

    def report(self):
        return {
            "prices": [
                {"amount": amount, "currency": currency or None, "period": period or None}
                for amount, currency, period in sorted(self.prices)
            ],
            "placeholder": self.placeholder,
            "invalid_jsonld_blocks": self.invalid_blocks,
        }


def _offer_prices(node, currency, evidence):
    period = node.get("billingDuration") or node.get("unitCode") or node.get("unitText")
    for key in ("price", "lowPrice", "highPrice"):
        value = node.get(key)
        if type(value) in (int, float):
            evidence.add(value, currency, period)
        elif isinstance(value, str):
            if re.fullmatch(_AMOUNT, value.strip()):
                evidence.add(value, currency, period)
            else:
                evidence.text(value, price_field=True)
    for key in ("name", "description"):
        value = node.get(key)
        if isinstance(value, str):
            evidence.text(value)


def _jsonld(raw: str, evidence: _Evidence, budget: DeadlineBudget):
    try:
        document = decode_json(raw.strip().lstrip("\ufeff"))
    except (ValueError, RecursionError):
        evidence.invalid_blocks += 1
        return
    if not isinstance(document, (dict, list)):
        evidence.invalid_blocks += 1
        return
    # Walk arrays and @graph as well as nested offers without dereferencing URLs.
    pending = [(document, False, None)]
    while pending:
        budget.check("Reading pricing JSON-LD")
        node, in_offer, currency = pending.pop()
        if isinstance(node, list):
            pending.extend((child, in_offer, currency) for child in node)
        elif isinstance(node, dict):
            relevant = in_offer or bool({"Product", "Offer", "AggregateOffer"}.intersection(_types(node)))
            if relevant:
                evidence.offers_seen = True
                currency = node.get("priceCurrency", currency)
                _offer_prices(node, currency, evidence)
            for key, child in node.items():
                if isinstance(child, (list, dict)) and key != "@context":
                    nested = relevant and key in {"offers", "priceSpecification"}
                    pending.append((child, nested, currency if nested else None))


def _compatible(left, right):
    # Missing currency or cadence on one surface is unknown, not a contradiction.
    return all(a == b or not a or not b for a, b in zip(left, right))


def _subset(prices, other):
    return all(any(_compatible(price, candidate) for candidate in other) for price in prices)


def _cadence_or_currency_conflict(left, right):
    for price in left:
        same_amount = [other for other in right if other[0] == price[0]]
        if same_amount and not any(_compatible(price, other) for other in same_amount):
            return True
    return False


def _conflict(data, baseline, reference, summaries):
    if not _subset(data.prices, baseline.prices):
        # A pricing page listing precise amounts takes precedence over a summary.
        if reference == "/pricing" and not baseline.starting_price:
            return reference
        if not _subset(baseline.prices, data.prices):
            return reference
    elif any(not currency or not period for _, currency, period in baseline.prices):
        # Bare amounts (missing currency or period) can agree separately with
        # monthly and yearly snapshots. Compare those specific snapshots too.
        for path, prices in summaries.items():
            if _cadence_or_currency_conflict(data.prices, prices) or _cadence_or_currency_conflict(
                prices, data.prices
            ):
                return path
    return None


def _compare(sources, reference):
    findings = []
    summaries = {}
    for source, data in sources.items():
        if data.invalid_blocks:
            findings.append(
                {
                    "code": "invalid_jsonld",
                    "severity": "medium",
                    "source": source,
                    "message": f"Could not read {data.invalid_blocks} JSON-LD block(s).",
                    "fix": "Correct the JSON-LD and repeat the comparison.",
                }
            )
        if not reference:
            continue
        if data.placeholder:
            findings.append(
                {
                    "code": "pricing_placeholder_conflict",
                    "severity": "high",
                    "source": source,
                    "reference": reference,
                    "message": f"A pricing placeholder conflicts with published prices on {reference}.",
                    "fix": "Replace stale launch text with the current pricing or link to the pricing page.",
                }
            )
        if not data.prices or source == reference:
            continue
        conflict = _conflict(data, sources[reference], reference, summaries)
        if conflict:
            findings.append(
                {
                    "code": "pricing_mismatch",
                    "severity": "high",
                    "source": source,
                    "reference": conflict,
                    "message": f"Amounts, currencies or billing periods disagree with {conflict}.",
                    "fix": "Verify equivalent tiers and synchronize the published prices and offers.",
                }
            )
        else:
            summaries[source] = data.prices
    return findings


def compare_pricing(texts: dict[str, str], scripts: dict[str, list[str]], budget: DeadlineBudget):
    """Return evidence per supplied surface and findings against the visible pricing page."""
    sources = {}
    for path, text in texts.items():
        evidence = sources[path] = _Evidence()
        raw_lines = [line.strip() for line in text.splitlines() if line.strip()]
        idx = 0
        while idx < len(raw_lines):
            budget.check("Reading pricing text")
            line = raw_lines[idx]
            if idx + 1 < len(raw_lines) and _PERIOD_ONLY.fullmatch(raw_lines[idx + 1]) and _MONEY.search(line):
                line = f"{line} {raw_lines[idx + 1]}"
                idx += 2
            else:
                idx += 1
            evidence.text(line)
    for path, blocks in scripts.items():
        evidence = _Evidence()
        for raw in blocks:
            _jsonld(raw, evidence, budget)
        if evidence.offers_seen or evidence.invalid_blocks:
            sources[path] = evidence
    priced = [path for path, data in sources.items() if data.prices]
    reference = "/pricing" if "/pricing" in priced else next(iter(priced), None)
    findings = _compare(sources, reference)
    if any(f["severity"] == "high" for f in findings):
        status = "drift"
    elif findings or len(priced) < 2:
        status = "insufficient_evidence"
    else:
        status = "consistent"
    return {
        "status": status,
        "reference": reference,
        "sources": {path: data.report() for path, data in sources.items()},
    }, findings
