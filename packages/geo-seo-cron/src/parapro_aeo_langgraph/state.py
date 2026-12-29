"""Validated input boundary and JSON-compatible graph state."""

import math
import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_FLOOR, localcontext
from typing import Any, Literal, TypedDict
from urllib.parse import urlsplit

STAGE_COUNT = 5
AUDIT_SOURCES = ("brand-audit", "schema-audit", "md-parity", "cwv")
_MAX_BUDGET_USD = Decimal("1e12")


class Page(TypedDict):
    url: str
    title: str
    description: str
    text: str
    claims: dict[str, str]


class Share(TypedDict):
    mentions: int
    total_mentions: int
    basis_points: int | None


class Snapshot(TypedDict):
    fingerprints: dict[str, str]
    lint_findings: list[str]
    audit_findings: dict[str, list[str]]
    claim_conflicts: list[str]
    accuracy_findings: list[str]
    sov_summary: Share


Status = Literal["RUNNING", "COMPLETED", "BUDGET_EXHAUSTED", "AWAITING_HUMAN_APPROVAL"]


class AeoAuditState(Snapshot):
    schema_version: int
    monitor_id: str
    run_id: str
    week: str
    target_urls: list[str]
    pages: list[Page]
    source_findings: dict[str, list[str]]
    expected_claims: dict[str, str]
    mentions: int
    total_mentions: int
    previous: Snapshot | None
    freshness_diff: dict[str, list[str]]
    regressions: list[str]
    proposed_actions: list[str]
    pending_approvals: list[str]
    budget_steps_used: int
    max_steps: int
    cost_micros_used: int
    step_cost_micros: int
    max_cost_micros: int
    budget_exhausted: bool
    status: Status


def _label(value: Any, field: str = "value") -> str:
    if not isinstance(value, str) or not value.strip() or not value.isprintable():
        raise ValueError(f"{field}: expected a nonempty single-line string")
    return value


def _number(value: Any, field: str = "value") -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{field}: expected a nonnegative integer")
    return value


def _mapping(value: Any, field: str = "value") -> dict[str, str]:
    if not isinstance(value, dict):
        raise ValueError(f"{field}: expected a string mapping")
    return {
        _label(k, f"{field} key"): _label(v, f"{field}[{k!r}]")
        for k, v in value.items()
    }


def _labels(value: Any, field: str = "value") -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{field}: expected an array of strings")
    return [_label(item, f"{field}[{i}]") for i, item in enumerate(value)]


def _findings(raw: Any, field: str, *, include_lint: bool = False) -> dict[str, list[str]]:
    sources = ("lint", *AUDIT_SOURCES) if include_lint else AUDIT_SOURCES
    if not isinstance(raw, dict) or set(raw).difference(sources):
        raise ValueError(f"{field}: expected a mapping of known report sources to labels")
    return {
        source: sorted(set(_labels(raw[source], f"{field}.{source}")))
        for source in sources if source in raw
    }


def validated_url(value: Any, field: str) -> str:
    url = _label(value, field)
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"{field}: invalid port") from exc
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or port == 0
        or any(c.isspace() for c in url)
    ):
        raise ValueError(
            f"{field}: expected an absolute HTTP(S) URL without credentials"
        )
    return url


def _page(raw: Any, index: int = 0) -> Page:
    prefix = f"pages[{index}]"
    if not isinstance(raw, dict):
        raise ValueError(f"{prefix}: expected an object")
    unknown = sorted(set(raw) - Page.__annotations__.keys())
    if unknown:
        raise ValueError(f"{prefix}: invalid page fields ({', '.join(unknown)})")
    url = validated_url(raw.get("url"), f"{prefix}.url")
    for key in ("text", "title", "description"):
        if not isinstance(raw.get(key, ""), str):
            raise ValueError(f"{prefix}.{key}: page text and metadata must be strings")
    return Page(
        url=url,
        title=raw.get("title", ""),
        description=raw.get("description", ""),
        text=raw.get("text", ""),
        claims=_mapping(raw.get("claims", {}), f"{prefix}.claims"),
    )


def parse_week(week: str) -> tuple[int, int]:
    if not isinstance(week, str) or not re.fullmatch(r"[0-9]{4}-W[0-9]{2}", week):
        raise ValueError("week: must be YYYY-Www")
    year, number = int(week[:4]), int(week[-2:])
    date.fromisocalendar(year, number, 1)
    return year, number


def prior_week(week: str) -> str:
    year, number = parse_week(week)
    monday = date.fromisocalendar(year, number, 1)
    if monday == date.min:
        raise ValueError("week: has no representable predecessor")
    pyear, pnum, _ = (monday - timedelta(days=7)).isocalendar()
    return f"{pyear:04d}-W{pnum:02d}"


def usd_to_micros_floor(max_budget_usd: Decimal | str | int | float) -> int:
    """Convert a USD budget cap to whole micro-dollars using exact decimal floor."""
    if isinstance(max_budget_usd, bool):
        raise ValueError("--max-budget-usd must be a finite number >= 0")
    if isinstance(max_budget_usd, Decimal):
        amount = max_budget_usd
    elif isinstance(max_budget_usd, str):
        raw = max_budget_usd.strip()
        if not raw:
            raise ValueError("--max-budget-usd must be a finite number >= 0")
        try:
            amount = Decimal(raw)
        except InvalidOperation as exc:
            raise ValueError("--max-budget-usd must be a finite number >= 0") from exc
    elif isinstance(max_budget_usd, int):
        amount = Decimal(max_budget_usd)
    elif isinstance(max_budget_usd, float):
        if not math.isfinite(max_budget_usd):
            raise ValueError("--max-budget-usd must be a finite number >= 0")
        amount = Decimal(str(max_budget_usd))
    else:
        raise ValueError("--max-budget-usd must be a finite number >= 0")
    if not amount.is_finite() or amount < 0:
        raise ValueError("--max-budget-usd must be a finite number >= 0")
    if amount > _MAX_BUDGET_USD:
        raise ValueError("--max-budget-usd exceeds supported range")
    prec = max(28, len(amount.as_tuple().digits) + 16)
    with localcontext() as ctx:
        ctx.prec = prec
        ctx.rounding = ROUND_FLOOR
        scaled = (amount * Decimal(1_000_000)).to_integral_value(rounding=ROUND_FLOOR)
    return int(scaled)


def share(mentions: Any, total: Any) -> Share:
    hits, count = _number(mentions, "mentions"), _number(total, "total_mentions")
    if hits > count:
        raise ValueError("mentions exceeds total_mentions")
    return Share(
        mentions=hits,
        total_mentions=count,
        basis_points=hits * 10000 // count if count else None,
    )


def read_baseline(report: Any, monitor_id: str, week: str) -> Snapshot:
    """Accept only a completed analysis for this monitor and the requested week."""
    if not isinstance(report, dict):
        raise ValueError(f"incompatible prior digest {week}: expected a JSON object")
    if report.get("monitor_id") != monitor_id:
        raise ValueError(
            f'incompatible prior digest {week}: belongs to monitor {report.get("monitor_id")!r}; '
            "use a separate --out-dir per monitor"
        )
    if report.get("week") != week:
        raise ValueError(
            f"incompatible prior digest {week}: file week {report.get('week')!r} does not match expected {week!r}"
        )
    if type(report.get("schema_version")) is not int or report.get("schema_version") != 1:
        raise ValueError(
            f"incompatible prior digest {week}: unsupported schema_version {report.get('schema_version')!r}"
        )
    if report.get("budget_exhausted") is not False:
        raise ValueError(
            f"incompatible prior digest {week}: partial/budget-exhausted snapshot cannot serve as a baseline"
        )
    status = report.get("status")
    if status not in ("COMPLETED", "AWAITING_HUMAN_APPROVAL"):
        raise ValueError(
            f"incompatible prior digest {week}: unexpected status {status!r}"
        )
    raw_targets = _labels(report.get("target_urls"), "prior.target_urls")
    if not raw_targets or len(set(raw_targets)) != len(raw_targets):
        raise ValueError("invalid prior target_urls")
    hashes = _mapping(report.get("fingerprints"), "prior.fingerprints")
    if not hashes or not all(re.fullmatch("[0-9a-f]{64}", h) for h in hashes.values()):
        raise ValueError("invalid prior fingerprints")
    if set(hashes) != set(raw_targets):
        raise ValueError(
            f"corrupt prior digest {week}: fingerprints keys do not match target_urls"
        )
    steps_used = _number(report.get("budget_steps_used"), "prior.budget_steps_used")
    max_steps = _number(report.get("max_steps"), "prior.max_steps")
    cost_used = _number(report.get("cost_micros_used"), "prior.cost_micros_used")
    step_cost = _number(report.get("step_cost_micros"), "prior.step_cost_micros")
    max_cost = _number(report.get("max_cost_micros"), "prior.max_cost_micros")
    if steps_used != STAGE_COUNT or max_steps < steps_used:
        raise ValueError(
            f"corrupt prior digest {week}: incomplete stage accounting ({steps_used}/{max_steps})"
        )
    if cost_used != steps_used * step_cost or cost_used > max_cost:
        raise ValueError(
            f"corrupt prior digest {week}: inconsistent cost accounting ({cost_used}/{max_cost})"
        )
    pending_approvals = _labels(
        report.get("pending_approvals"), "prior.pending_approvals"
    )
    if status == "AWAITING_HUMAN_APPROVAL" and not pending_approvals:
        raise ValueError(
            f"corrupt prior digest {week}: AWAITING_HUMAN_APPROVAL requires pending_approvals"
        )
    if status == "COMPLETED" and pending_approvals:
        raise ValueError(
            f"corrupt prior digest {week}: COMPLETED snapshot cannot carry pending_approvals"
        )
    sov = report.get("sov_summary")
    if not isinstance(sov, dict):
        raise ValueError("invalid prior share of voice")
    expected_sov = share(sov.get("mentions"), sov.get("total_mentions"))
    if set(sov) != set(expected_sov) or any(
        type(sov[k]) is not type(value) or sov[k] != value
        for k, value in expected_sov.items()
    ):
        raise ValueError("invalid prior share of voice")
    return Snapshot(
        fingerprints=hashes,
        lint_findings=_labels(report.get("lint_findings"), "prior.lint_findings"),
        audit_findings=_findings(report.get("audit_findings", {}), "prior.audit_findings"),
        claim_conflicts=_labels(report.get("claim_conflicts"), "prior.claim_conflicts"),
        accuracy_findings=_labels(
            report.get("accuracy_findings"), "prior.accuracy_findings"
        ),
        sov_summary=expected_sov,
    )


def initial_state(config: dict[str, Any]) -> AeoAuditState:
    allowed = {
        "monitor_id",
        "week",
        "run_id",
        "pages",
        "source_findings",
        "expected_claims",
        "mentions",
        "total_mentions",
        "max_steps",
        "step_cost_micros",
        "max_cost_micros",
        "proposed_actions",
    }
    if not isinstance(config, dict):
        raise ValueError("invalid or unknown configuration fields: expected a JSON object")
    unknown = sorted(set(config) - allowed)
    if unknown:
        raise ValueError(
            f"invalid or unknown configuration fields: {', '.join(unknown)}"
        )
    week = _label(config.get("week"), "week")
    prior_week(week)
    raw = config.get("pages")
    if not isinstance(raw, list) or not raw:
        raise ValueError("pages: must be a nonempty array")
    pages = sorted(
        (_page(item, idx) for idx, item in enumerate(raw)),
        key=lambda page: page["url"],
    )
    urls = [page["url"] for page in pages]
    if len(set(urls)) != len(urls):
        raise ValueError("pages: duplicate page URL")
    mentions = _number(config.get("mentions", 0), "mentions")
    total = _number(config.get("total_mentions", 0), "total_mentions")
    if mentions > total:
        raise ValueError("mentions exceeds total_mentions")
    return AeoAuditState(
        schema_version=1,
        monitor_id=_label(config.get("monitor_id"), "monitor_id"),
        run_id=_label(config.get("run_id"), "run_id"),
        week=week,
        target_urls=urls,
        pages=pages,
        source_findings=_findings(
            config.get("source_findings", {}), "source_findings", include_lint=True
        ),
        expected_claims=_mapping(config.get("expected_claims", {}), "expected_claims"),
        mentions=mentions,
        total_mentions=total,
        previous=None,
        fingerprints={},
        freshness_diff={},
        lint_findings=[],
        audit_findings={},
        claim_conflicts=[],
        accuracy_findings=[],
        regressions=[],
        sov_summary=share(0, 0),
        proposed_actions=_labels(config.get("proposed_actions", []), "proposed_actions"),
        pending_approvals=[],
        budget_steps_used=0,
        max_steps=_number(config.get("max_steps", 5), "max_steps"),
        cost_micros_used=0,
        step_cost_micros=_number(config.get("step_cost_micros", 0), "step_cost_micros"),
        max_cost_micros=_number(config.get("max_cost_micros", 0), "max_cost_micros"),
        budget_exhausted=False,
        status="RUNNING",
    )
