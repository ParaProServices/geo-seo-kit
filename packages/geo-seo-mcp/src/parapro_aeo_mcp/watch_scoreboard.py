"""Standalone offline post-publish watch and multi-week SEO/AI scoreboard for geo-seo-mcp."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from html.parser import HTMLParser
import json
import math
import re
from urllib.parse import urlsplit

from .audits import _compile_safe_custom_regex

AI_DATA_START = "2026-05-18"
_AI_DATA_START_DATE = date(2026, 5, 18)
ALLOWED_SEARCH_TYPES = ("web", "webMultimodal", "image", "video", "news", "discover", "googleNews")
ALLOWED_BRANDED_CLASSIFICATIONS = ("BRANDED", "NON_BRANDED")
_MAX_SAFE_INT = 1_000_000_000_000_000
_MAX_SAFE_POSITION = 10_000.0
_MAX_SCOREBOARD_QUERY_LEN = 500
_MAX_SCOREBOARD_URL_LEN = 2048
_MAX_WATCH_ITEM_HTML_LEN = 250_000
_MAX_WATCH_BATCH_HTML_LEN = 1_000_000
_MAX_UNCLOSED_MARKUP_TOKENS = 64
_STRIKING_POS_MIN = 4.0
_STRIKING_POS_MAX = 15.0
DEFAULT_MIN_BASELINE_CLICKS = 10
DEFAULT_MIN_BASELINE_IMPRESSIONS = 100

DEFAULT_T1_REGEX = (
    r"^/(alternatives(/|$)|vs(/|$)|solutions(/|$)|"
    r"blog/[^/]*(-vs-|alternative|compared)[^/]*$)"
)
_DEFAULT_T1_RE = re.compile(DEFAULT_T1_REGEX, re.IGNORECASE)
_CDATA_OPEN_RE = re.compile(r"<!\[cdata\[", re.IGNORECASE)

_FORBIDDEN_AI_POSITION_KEYS = frozenset(
    {
        "position",
        "position_before",
        "position_after",
        "position_delta",
        "avg_position",
        "average_position",
        "averageposition",
        "avgposition",
        "pos",
        "pos_before",
        "pos_after",
        "avg_position_before",
        "avg_position_after",
        "average_position_before",
        "average_position_after",
    }
)
_DIMENSION_KEYS = frozenset({"page", "url", "query"})
_WATCH_ITEM_ALLOWED_KEYS = frozenset(
    {
        "url",
        "shipped_at",
        "published_at",
        "published_date",
        "expected_title",
        "expected_title_substring",
        "expected_canonical",
        "html",
        "status_code",
        "window_days",
        "gsc_lag_days",
        "window_complete",
        "baseline_clicks_7d",
        "current_clicks_7d",
        "baseline_impr_7d",
        "current_impr_7d",
        "baseline_impressions_7d",
        "current_impressions_7d",
        "gsc_error",
        "baseline_ai_clicks_7d",
        "current_ai_clicks_7d",
        "baseline_ai_impr_7d",
        "current_ai_impr_7d",
        "baseline_ai_impressions_7d",
        "current_ai_impressions_7d",
        "ai_gsc_error",
    }
)

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_DATETIME_PREFIX_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$"
)


def _reject_json_constant(token):
    raise ValueError(f"Non-standard JSON constant {token!r} is disallowed")


def _clean_ws(text):
    return " ".join(str(text).split())


def _parse_nonneg_int(val, label):
    if isinstance(val, bool) or val is None:
        raise ValueError(f"{label} must be a non-negative integer")
    if isinstance(val, int):
        if val < 0:
            raise ValueError(f"{label} must be >= 0")
        if val > _MAX_SAFE_INT:
            raise ValueError(f"{label} exceeds maximum safe integer ({_MAX_SAFE_INT})")
        return val
    if isinstance(val, float):
        if not math.isfinite(val) or val < 0.0 or not val.is_integer():
            raise ValueError(f"{label} must be a finite non-negative integer")
        if val > _MAX_SAFE_INT:
            raise ValueError(f"{label} exceeds maximum safe integer ({_MAX_SAFE_INT})")
        return int(val)
    raise ValueError(f"{label} must be a non-negative integer")


def _parse_finite_float(val, label, *, min_val=None, max_val=None, exclusive_min=None):
    if isinstance(val, bool) or val is None or not isinstance(val, (int, float)):
        raise ValueError(f"{label} must be a finite number")
    try:
        fval = float(val)
    except OverflowError as exc:
        raise ValueError(f"{label} number overflow") from exc
    if not math.isfinite(fval):
        raise ValueError(f"{label} must be a finite number")
    if min_val is not None and fval < min_val:
        raise ValueError(f"{label} must be >= {min_val}")
    if exclusive_min is not None and fval <= exclusive_min:
        raise ValueError(f"{label} must be > {exclusive_min}")
    if max_val is not None and fval > max_val:
        raise ValueError(f"{label} must be <= {max_val}")
    return fval


def _parse_iso_date(val, label, *, allow_datetime=False):
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    if not isinstance(val, str):
        raise ValueError(f"{label} must be a YYYY-MM-DD date string")
    text = val.strip()
    if allow_datetime:
        m = _ISO_DATETIME_PREFIX_RE.fullmatch(text)
        if not m:
            raise ValueError(f"{label} must be an ISO YYYY-MM-DD date or timestamp")
        date_str = m.group(1)
    else:
        if not _ISO_DATE_RE.fullmatch(text):
            raise ValueError(f"{label} must be YYYY-MM-DD")
        date_str = text
    try:
        return date.fromisoformat(date_str)
    except ValueError as exc:
        raise ValueError(f"Invalid calendar date for {label}: {text!r}") from exc


def _pct_change(before, after):
    if before is None or after is None or before <= 0:
        return None
    try:
        val = float((Decimal(after) - Decimal(before)) * Decimal(100) / Decimal(before))
    except OverflowError as exc:
        raise ValueError("Metric overflow during percentage calculation") from exc
    if not math.isfinite(val):
        raise ValueError("Non-finite percentage calculation")
    return round(val, 1)


def _pct_drop(before, after):
    if before is None or after is None or before <= 0:
        return None
    try:
        val = float((Decimal(before) - Decimal(after)) * Decimal(100) / Decimal(before))
    except OverflowError as exc:
        raise ValueError("Metric overflow during drop percentage calculation") from exc
    if not math.isfinite(val):
        raise ValueError("Non-finite drop percentage calculation")
    return round(val, 1)


def _normalize_fetch_error(val, label):
    if val is None or val is False:
        return None
    if val is True:
        return "GSC fetch failed"
    if isinstance(val, str):
        stripped = val.strip()
        return stripped if stripped else None
    raise ValueError(f"{label} must be a string, boolean, or null")


def _resolve_int_alias(item, primary, alias, label):
    has_p = primary in item and item[primary] is not None
    has_a = alias in item and item[alias] is not None
    val_p = _parse_nonneg_int(item[primary], f"{label}.{primary}") if has_p else None
    val_a = _parse_nonneg_int(item[alias], f"{label}.{alias}") if has_a else None
    if val_p is not None and val_a is not None and val_p != val_a:
        raise ValueError(f"{label} has conflicting values for {primary} ({val_p}) and {alias} ({val_a})")
    return val_p if val_p is not None else val_a


def _resolve_date_aliases(obj, keys, label, *, allow_datetime=False):
    parsed = []
    for k in keys:
        if k in obj and obj[k] is not None:
            dt = _parse_iso_date(obj[k], f"{label}.{k}", allow_datetime=allow_datetime)
            parsed.append((k, dt))
    if not parsed:
        return None
    first_key, first_dt = parsed[0]
    for other_key, other_dt in parsed[1:]:
        if other_dt != first_dt:
            raise ValueError(
                f"{label} has conflicting dates for {first_key} ({first_dt.isoformat()}) "
                f"and {other_key} ({other_dt.isoformat()})"
            )
    return first_dt


def _normalize_url_key(url):
    parts = urlsplit(str(url).strip())
    host = (parts.hostname or "").casefold()
    path = parts.path or "/"
    if not path.startswith("/"):
        path = "/" + path
    if path != "/":
        path = path.rstrip("/") or "/"
    return host, path, parts.query


def _host_allowed(url, allowed_hosts):
    if not allowed_hosts:
        return True
    try:
        host = (urlsplit(str(url).strip()).hostname or "").casefold()
    except ValueError:
        return False
    if not host:
        return False
    return any(host == h or host.endswith(f".{h}") for h in allowed_hosts)


def _has_excessive_unclosed(segments, closer, limit=_MAX_UNCLOSED_MARKUP_TOKENS):
    unclosed = 0
    for seg in segments:
        if closer not in seg:
            unclosed += 1
            if unclosed > limit:
                return True
    return False


def _screen_hostile_html(html):
    """Fast O(N) pre-screen rejecting oversized or quadratically malformed HTML markup."""
    if len(html) > _MAX_WATCH_ITEM_HTML_LEN:
        raise ValueError(
            f"html exceeds maximum length ({_MAX_WATCH_ITEM_HTML_LEN} characters)"
        )
    if "<" in html and _has_excessive_unclosed(html.split("<")[1:], ">"):
        raise ValueError("Malformed HTML: excessive unclosed '<' markup tokens")
    if "<!--" in html and _has_excessive_unclosed(html.split("<!--")[1:], "-->"):
        raise ValueError("Malformed HTML: excessive unclosed HTML comments")
    if "<![" in html and _has_excessive_unclosed(_CDATA_OPEN_RE.split(html)[1:], "]]>"):
        raise ValueError("Malformed HTML: excessive unclosed CDATA sections")


class _PublishWatchHtmlParser(HTMLParser):
    """Offline HTML signal extractor ignoring <svg><title> and guarding marked sections."""

    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self._svg_depth = 0
        self._in_title = False
        self._title_buf = []
        self.titles = []
        self.meta_descriptions = []
        self.canonicals = []
        self._in_jsonld = False
        self._jsonld_buf = []
        self.jsonld_raw = []
        try:
            self.feed(html)
            self.close()
        except (AssertionError, RecursionError, ValueError) as exc:
            raise ValueError("Malformed or excessively nested HTML markup") from exc

    def _flush_title(self):
        if self._in_title:
            self._in_title = False
            text = _clean_ws("".join(self._title_buf))
            if text:
                self.titles.append(text)
            self._title_buf = []

    def close(self):
        super().close()
        self._flush_title()

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        attr_map = {k.lower(): (v if v is not None else "") for k, v in attrs if k}
        if t == "svg":
            self._svg_depth += 1
            return
        if t == "title":
            if self._svg_depth == 0:
                self._flush_title()
                self._in_title = True
                self._title_buf = []
            return
        if t == "meta":
            if attr_map.get("name", "").strip().casefold() == "description":
                content = _clean_ws(attr_map.get("content", ""))
                if content:
                    self.meta_descriptions.append(content)
            return
        if t == "link":
            rel_tokens = {tok.casefold() for tok in attr_map.get("rel", "").split()}
            if "canonical" in rel_tokens:
                href = attr_map.get("href", "").strip()
                if href:
                    self.canonicals.append(href)
            return
        if t == "script":
            media_type = attr_map.get("type", "").split(";", 1)[0].strip().casefold()
            if media_type == "application/ld+json":
                self._in_jsonld = True
                self._jsonld_buf = []

    def handle_startendtag(self, tag, attrs):
        t = tag.lower()
        if t == "svg":
            return
        self.handle_starttag(tag, attrs)
        if t == "title":
            self.handle_endtag("title")
        elif t == "script":
            self.handle_endtag("script")

    def handle_endtag(self, tag):
        t = tag.lower()
        if t == "svg":
            if self._svg_depth > 0:
                self._svg_depth -= 1
            return
        if t == "title" and self._in_title:
            self._flush_title()
            return
        if t == "script" and self._in_jsonld:
            self._in_jsonld = False
            self.jsonld_raw.append("".join(self._jsonld_buf))
            self._jsonld_buf = []

    def handle_data(self, data):
        if self._in_title and self._svg_depth == 0:
            self._title_buf.append(data)
        elif self._in_jsonld:
            self._jsonld_buf.append(data)


def _inspect_html_offline(
    html,
    expected_title=None,
    expected_title_substring=None,
    expected_canonical=None,
):
    if not isinstance(html, str):
        raise ValueError("html must be a string")
    if expected_title is not None and not isinstance(expected_title, str):
        raise ValueError("expected_title must be a string")
    if expected_title_substring is not None and not isinstance(expected_title_substring, str):
        raise ValueError("expected_title_substring must be a string")
    if expected_canonical is not None and not isinstance(expected_canonical, str):
        raise ValueError("expected_canonical must be a string")

    _screen_hostile_html(html)
    parser = _PublishWatchHtmlParser(html)
    title = parser.titles[0] if parser.titles else None
    meta_description = parser.meta_descriptions[0] if parser.meta_descriptions else None
    canonical = parser.canonicals[0] if parser.canonicals else None

    jsonld_valid = 0
    jsonld_errors = []
    for idx, raw in enumerate(parser.jsonld_raw, start=1):
        stripped = raw.strip()
        if not stripped:
            jsonld_errors.append(f"JSON-LD block #{idx} is empty")
            continue
        try:
            parsed = json.loads(stripped, parse_constant=_reject_json_constant)
        except (ValueError, RecursionError) as exc:
            jsonld_errors.append(f"JSON-LD block #{idx} invalid JSON: {exc}")
            continue
        if not isinstance(parsed, (dict, list)):
            jsonld_errors.append(f"JSON-LD block #{idx} must be a JSON object or array")
            continue
        jsonld_valid += 1

    issues = []
    if not title:
        issues.append({"code": "missing_title", "severity": "high", "message": "Missing or empty <title> tag."})
    else:
        if expected_title is not None:
            exp_clean = _clean_ws(expected_title)
            if exp_clean and title.casefold() != exp_clean.casefold():
                issues.append(
                    {
                        "code": "title_mismatch",
                        "severity": "medium",
                        "message": f"<title> mismatch: expected {exp_clean!r}, found {title!r}.",
                    }
                )
        if expected_title_substring is not None:
            sub_clean = _clean_ws(expected_title_substring)
            if sub_clean and sub_clean.casefold() not in title.casefold():
                issues.append(
                    {
                        "code": "title_mismatch",
                        "severity": "medium",
                        "message": (
                            f"<title> substring mismatch: expected substring {sub_clean!r} "
                            f"in {title!r}."
                        ),
                    }
                )
    if not meta_description:
        issues.append(
            {
                "code": "missing_meta_description",
                "severity": "medium",
                "message": 'Missing or empty <meta name="description">.',
            }
        )
    if not canonical:
        issues.append(
            {
                "code": "missing_canonical",
                "severity": "high",
                "message": 'Missing or empty <link rel="canonical">.',
            }
        )
    elif expected_canonical is not None:
        exp_can = expected_canonical.strip()
        if exp_can and canonical != exp_can:
            issues.append(
                {
                    "code": "canonical_mismatch",
                    "severity": "high",
                    "message": f"Canonical mismatch: expected {exp_can!r}, found {canonical!r}.",
                }
            )
    if jsonld_errors:
        issues.append(
            {
                "code": "invalid_jsonld",
                "severity": "high",
                "message": "; ".join(jsonld_errors),
            }
        )

    return {
        "ok": not issues,
        "title": title,
        "title_count": len(parser.titles),
        "meta_description": meta_description,
        "canonical": canonical,
        "jsonld_count": len(parser.jsonld_raw),
        "jsonld_valid_count": jsonld_valid,
        "jsonld_errors": jsonld_errors,
        "issues": issues,
    }


def _evaluate_traffic_scope(
    *,
    url,
    baseline_clicks,
    current_clicks,
    baseline_impr,
    current_impr,
    gsc_error,
    window_complete,
    drop_threshold_pct,
    min_baseline_clicks,
    min_baseline_impressions,
    is_ai,
    wait_reason=None,
):
    prefix = "AI " if is_ai else ""
    code_prefix = "ai_" if is_ai else ""
    scope_name = "generativeAi" if is_ai else "overall"

    if gsc_error is not None:
        alert = {
            "url": url,
            "scope": scope_name,
            "code": f"{code_prefix}gsc_data_error",
            "severity": "high",
            "message": f"{prefix}GSC data error: {gsc_error}",
        }
        return (
            {
                "scope": scope_name,
                "status": "data_error",
                "error": gsc_error,
                "baseline_clicks_7d": baseline_clicks,
                "current_clicks_7d": current_clicks,
                "baseline_impr_7d": baseline_impr,
                "current_impr_7d": current_impr,
                "clicks_drop_pct": None,
                "impr_drop_pct": None,
                "rollback_recommended": False,
            },
            [alert],
        )

    if not window_complete:
        waiting = {
            "scope": scope_name,
            "status": "waiting_for_data",
            "baseline_clicks_7d": baseline_clicks,
            "current_clicks_7d": current_clicks,
            "baseline_impr_7d": baseline_impr,
            "current_impr_7d": current_impr,
            "clicks_drop_pct": None,
            "impr_drop_pct": None,
            "rollback_recommended": False,
        }
        if wait_reason:
            waiting["reason"] = wait_reason
        return waiting, []

    metric_fields = (
        ("baseline_ai_clicks_7d", baseline_clicks),
        ("current_ai_clicks_7d", current_clicks),
        ("baseline_ai_impr_7d", baseline_impr),
        ("current_ai_impr_7d", current_impr),
    ) if is_ai else (
        ("baseline_clicks_7d", baseline_clicks),
        ("current_clicks_7d", current_clicks),
        ("baseline_impr_7d", baseline_impr),
        ("current_impr_7d", current_impr),
    )
    missing = [name for name, val in metric_fields if val is None]
    if missing:
        err_msg = f"Missing required {prefix.lower()}traffic metric(s) on complete window: {', '.join(missing)}"
        alert = {
            "url": url,
            "scope": scope_name,
            "code": f"{code_prefix}missing_traffic_metrics",
            "severity": "high",
            "message": f"{prefix}{err_msg}",
        }
        return (
            {
                "scope": scope_name,
                "status": "data_error",
                "error": err_msg,
                "baseline_clicks_7d": baseline_clicks,
                "current_clicks_7d": current_clicks,
                "baseline_impr_7d": baseline_impr,
                "current_impr_7d": current_impr,
                "clicks_drop_pct": None,
                "impr_drop_pct": None,
                "rollback_recommended": False,
            },
            [alert],
        )

    clicks_drop = _pct_drop(baseline_clicks, current_clicks)
    impr_drop = _pct_drop(baseline_impr, current_impr)
    threshold_dec = Decimal(str(drop_threshold_pct))
    alerts = []

    clicks_eligible = baseline_clicks > 0 and baseline_clicks >= min_baseline_clicks
    impr_eligible = baseline_impr > 0 and baseline_impr >= min_baseline_impressions
    has_eligible_baseline = clicks_eligible or impr_eligible
    confirmed_zero = has_eligible_baseline and current_clicks == 0 and current_impr == 0

    rollback_recommended = False
    if confirmed_zero:
        rollback_recommended = True
        alerts.append(
            {
                "url": url,
                "scope": scope_name,
                "code": f"{code_prefix}confirmed_zero_rollback",
                "severity": "critical",
                "message": (
                    f"{prefix}confirmed zero traffic on complete window "
                    f"(baseline clicks={baseline_clicks}, impr={baseline_impr} -> current 0): rollback candidate."
                ),
            }
        )
        status = "rollback_alert"
    else:
        clicks_breached = (
            clicks_eligible
            and (Decimal(baseline_clicks) - Decimal(current_clicks)) * Decimal(100)
            >= threshold_dec * Decimal(baseline_clicks)
        )
        impr_breached = (
            impr_eligible
            and (Decimal(baseline_impr) - Decimal(current_impr)) * Decimal(100)
            >= threshold_dec * Decimal(baseline_impr)
        )
        if clicks_breached:
            alerts.append(
                {
                    "url": url,
                    "scope": scope_name,
                    "code": f"{code_prefix}clicks_drop",
                    "severity": "high",
                    "message": (
                        f"{prefix}clicks dropped {clicks_drop:.1f}% "
                        f"({baseline_clicks} -> {current_clicks}, threshold {drop_threshold_pct:.1f}%)."
                    ),
                }
            )
        if impr_breached:
            alerts.append(
                {
                    "url": url,
                    "scope": scope_name,
                    "code": f"{code_prefix}impressions_drop",
                    "severity": "high",
                    "message": (
                        f"{prefix}impressions dropped {impr_drop:.1f}% "
                        f"({baseline_impr} -> {current_impr}, threshold {drop_threshold_pct:.1f}%)."
                    ),
                }
            )
        status = "alert" if alerts else "ok"

    return (
        {
            "scope": scope_name,
            "status": status,
            "baseline_clicks_7d": baseline_clicks,
            "current_clicks_7d": current_clicks,
            "baseline_impr_7d": baseline_impr,
            "current_impr_7d": current_impr,
            "clicks_drop_pct": clicks_drop,
            "impr_drop_pct": impr_drop,
            "rollback_recommended": rollback_recommended,
        },
        alerts,
    )


def evaluate_publish_watch(
    items,
    drop_threshold_pct=25.0,
    window_days=7,
    gsc_lag_days=3,
    as_of=None,
    min_baseline_clicks=DEFAULT_MIN_BASELINE_CLICKS,
    min_baseline_impressions=DEFAULT_MIN_BASELINE_IMPRESSIONS,
):
    """Evaluate post-publish HTML health and overall + generativeAi traffic regressions offline."""
    if not isinstance(items, list) or not items:
        raise ValueError("items must be a non-empty list")
    threshold = _parse_finite_float(
        drop_threshold_pct, "drop_threshold_pct", exclusive_min=0.0, max_val=100.0
    )
    win_days = _parse_nonneg_int(window_days, "window_days")
    if win_days < 1 or win_days > 365:
        raise ValueError("window_days must be between 1 and 365")
    lag_days = _parse_nonneg_int(gsc_lag_days, "gsc_lag_days")
    if lag_days > 30:
        raise ValueError("gsc_lag_days must be between 0 and 30")
    min_clicks = _parse_nonneg_int(min_baseline_clicks, "min_baseline_clicks")
    min_impr = _parse_nonneg_int(min_baseline_impressions, "min_baseline_impressions")
    eval_date = (
        datetime.now(timezone.utc).date()
        if as_of is None
        else _parse_iso_date(as_of, "as_of")
    )

    evaluated_items = []
    all_alerts = []
    counts = {
        "ok": 0,
        "alert": 0,
        "rollback_alert": 0,
        "waiting_for_data": 0,
        "data_error": 0,
        "html_issues": 0,
        "ai_alerts": 0,
        "ai_data_errors": 0,
    }

    # Validate item types, allowed keys, and per-item / batch HTML length caps upfront
    total_html_chars = 0
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"items[{idx}] must be an object")
        unknown_keys = sorted(k for k in item if k not in _WATCH_ITEM_ALLOWED_KEYS)
        if unknown_keys:
            raise ValueError(f"items[{idx}] has unexpected field(s): {', '.join(unknown_keys)}")
        raw_html = item.get("html")
        if raw_html is not None:
            if not isinstance(raw_html, str):
                raise ValueError(f"items[{idx}].html must be a string")
            if len(raw_html) > _MAX_WATCH_ITEM_HTML_LEN:
                raise ValueError(
                    f"items[{idx}].html exceeds maximum length ({_MAX_WATCH_ITEM_HTML_LEN} characters)"
                )
            total_html_chars += len(raw_html)
            if total_html_chars > _MAX_WATCH_BATCH_HTML_LEN:
                raise ValueError(
                    f"Total html across items exceeds batch maximum ({_MAX_WATCH_BATCH_HTML_LEN} characters)"
                )

    for idx, item in enumerate(items):
        raw_url = item.get("url")
        if not isinstance(raw_url, str) or not raw_url.strip():
            raise ValueError(f"items[{idx}].url must be a non-empty string")
        url = raw_url.strip()

        item_win = (
            _parse_nonneg_int(item["window_days"], f"items[{idx}].window_days")
            if item.get("window_days") is not None
            else win_days
        )
        if item_win < 1 or item_win > 365:
            raise ValueError(f"items[{idx}].window_days must be between 1 and 365")
        item_lag = (
            _parse_nonneg_int(item["gsc_lag_days"], f"items[{idx}].gsc_lag_days")
            if item.get("gsc_lag_days") is not None
            else lag_days
        )
        if item_lag > 30:
            raise ValueError(f"items[{idx}].gsc_lag_days must be between 0 and 30")

        wc_override = item.get("window_complete")
        if wc_override is not None and not isinstance(wc_override, bool):
            raise ValueError(f"items[{idx}].window_complete must be a boolean")

        pub_date = _resolve_date_aliases(
            item,
            ("shipped_at", "published_at", "published_date"),
            f"items[{idx}]",
            allow_datetime=True,
        )

        wait_reason = None
        if pub_date is not None:
            days_since_publish = (eval_date - pub_date).days
            settled_days = days_since_publish - item_lag
            try:
                ready_date = (pub_date + timedelta(days=item_win + item_lag)).isoformat()
            except OverflowError as exc:
                raise ValueError(
                    f"items[{idx}].published_at date arithmetic overflow computing ready_date"
                ) from exc
            window_complete = (settled_days >= item_win) and (wc_override is not False)
            if not window_complete:
                if wc_override is False:
                    wait_reason = (
                        "window_complete is explicitly false; waiting for settled post-publish window."
                    )
                else:
                    wait_reason = (
                        f"Post-publish window incomplete (settled_days={settled_days} < window_days={item_win} "
                        f"with {item_lag}-day GSC lag; ready_date={ready_date})."
                    )
        else:
            days_since_publish = None
            settled_days = None
            ready_date = None
            # Fail closed when no publish date is provided unless window_complete=True is passed explicitly.
            window_complete = wc_override is True
            if not window_complete:
                if wc_override is False:
                    wait_reason = (
                        "window_complete is explicitly false; waiting for settled post-publish window."
                    )
                else:
                    wait_reason = (
                        "Missing publish date (published_at / shipped_at / published_date); "
                        "pass a publish date or explicit window_complete=true to evaluate traffic regressions."
                    )

        item_alerts = []

        # Optional HTTP status code check
        status_code = item.get("status_code")
        if status_code is not None:
            sc = _parse_nonneg_int(status_code, f"items[{idx}].status_code")
            if sc > 599:
                raise ValueError(f"items[{idx}].status_code must be <= 599")
            if sc >= 400:
                item_alerts.append(
                    {
                        "url": url,
                        "scope": "http",
                        "code": "http_status_error",
                        "severity": "critical",
                        "message": f"HTTP status regression: {sc}.",
                    }
                )
            status_code = sc

        # Optional offline HTML check
        html_check = None
        if item.get("html") is not None:
            html_check = _inspect_html_offline(
                item["html"],
                expected_title=item.get("expected_title"),
                expected_title_substring=item.get("expected_title_substring"),
                expected_canonical=item.get("expected_canonical"),
            )
            if html_check["issues"]:
                counts["html_issues"] += len(html_check["issues"])
                for iss in html_check["issues"]:
                    item_alerts.append(
                        {
                            "url": url,
                            "scope": "html",
                            "code": iss["code"],
                            "severity": iss["severity"],
                            "message": iss["message"],
                        }
                    )

        # Parse overall traffic metrics (normalize aliases before detection)
        b_clicks = (
            _parse_nonneg_int(item["baseline_clicks_7d"], f"items[{idx}].baseline_clicks_7d")
            if item.get("baseline_clicks_7d") is not None
            else None
        )
        c_clicks = (
            _parse_nonneg_int(item["current_clicks_7d"], f"items[{idx}].current_clicks_7d")
            if item.get("current_clicks_7d") is not None
            else None
        )
        b_impr = _resolve_int_alias(
            item, "baseline_impr_7d", "baseline_impressions_7d", f"items[{idx}]"
        )
        c_impr = _resolve_int_alias(
            item, "current_impr_7d", "current_impressions_7d", f"items[{idx}]"
        )
        gsc_error = _normalize_fetch_error(item.get("gsc_error"), f"items[{idx}].gsc_error")

        overall_supplied = any(
            v is not None for v in (b_clicks, c_clicks, b_impr, c_impr, gsc_error)
        )
        should_eval_overall = (
            overall_supplied
            or wc_override is False
            or (pub_date is not None and (not window_complete or wc_override is True))
        )
        if should_eval_overall:
            traffic, t_alerts = _evaluate_traffic_scope(
                url=url,
                baseline_clicks=b_clicks,
                current_clicks=c_clicks,
                baseline_impr=b_impr,
                current_impr=c_impr,
                gsc_error=gsc_error,
                window_complete=window_complete,
                drop_threshold_pct=threshold,
                min_baseline_clicks=min_clicks,
                min_baseline_impressions=min_impr,
                is_ai=False,
                wait_reason=wait_reason,
            )
            item_alerts.extend(t_alerts)
        else:
            traffic = {
                "scope": "overall",
                "status": "not_provided",
                "baseline_clicks_7d": None,
                "current_clicks_7d": None,
                "baseline_impr_7d": None,
                "current_impr_7d": None,
                "clicks_drop_pct": None,
                "impr_drop_pct": None,
                "rollback_recommended": False,
            }

        # Parse generativeAi traffic metrics (normalize aliases before detection)
        b_ai_clicks = (
            _parse_nonneg_int(item["baseline_ai_clicks_7d"], f"items[{idx}].baseline_ai_clicks_7d")
            if item.get("baseline_ai_clicks_7d") is not None
            else None
        )
        c_ai_clicks = (
            _parse_nonneg_int(item["current_ai_clicks_7d"], f"items[{idx}].current_ai_clicks_7d")
            if item.get("current_ai_clicks_7d") is not None
            else None
        )
        b_ai_impr = _resolve_int_alias(
            item, "baseline_ai_impr_7d", "baseline_ai_impressions_7d", f"items[{idx}]"
        )
        c_ai_impr = _resolve_int_alias(
            item, "current_ai_impr_7d", "current_ai_impressions_7d", f"items[{idx}]"
        )
        ai_gsc_error = _normalize_fetch_error(
            item.get("ai_gsc_error"), f"items[{idx}].ai_gsc_error"
        )

        ai_supplied = any(
            v is not None for v in (b_ai_clicks, c_ai_clicks, b_ai_impr, c_ai_impr, ai_gsc_error)
        )
        ai_traffic = None
        if ai_supplied:
            ai_traffic, ai_alerts = _evaluate_traffic_scope(
                url=url,
                baseline_clicks=b_ai_clicks,
                current_clicks=c_ai_clicks,
                baseline_impr=b_ai_impr,
                current_impr=c_ai_impr,
                gsc_error=ai_gsc_error,
                window_complete=window_complete,
                drop_threshold_pct=threshold,
                min_baseline_clicks=min_clicks,
                min_baseline_impressions=min_impr,
                is_ai=True,
                wait_reason=wait_reason,
            )
            item_alerts.extend(ai_alerts)
            if ai_traffic["status"] == "data_error":
                counts["ai_data_errors"] += 1
            elif ai_alerts:
                counts["ai_alerts"] += len(ai_alerts)

        # Roll up item status
        if traffic["status"] == "rollback_alert" or (
            ai_traffic and ai_traffic["status"] == "rollback_alert"
        ):
            item_status = "rollback_alert"
            counts["rollback_alert"] += 1
        elif traffic["status"] == "data_error" or (
            ai_traffic and ai_traffic["status"] == "data_error"
        ):
            item_status = "data_error"
            counts["data_error"] += 1
        elif item_alerts:
            item_status = "alert"
            counts["alert"] += 1
        elif traffic["status"] == "waiting_for_data" or (
            ai_traffic and ai_traffic["status"] == "waiting_for_data"
        ):
            item_status = "waiting_for_data"
            counts["waiting_for_data"] += 1
        else:
            item_status = "ok"
            counts["ok"] += 1

        all_alerts.extend(item_alerts)
        evaluated_items.append(
            {
                "url": url,
                "status": item_status,
                "published_at": pub_date.isoformat() if pub_date else None,
                "days_since_publish": days_since_publish,
                "settled_days": settled_days,
                "window_complete": window_complete,
                "ready_date": ready_date,
                "wait_reason": wait_reason if item_status == "waiting_for_data" else None,
                "status_code": status_code,
                "html_check": html_check,
                "traffic": traffic,
                "ai_traffic": ai_traffic,
                "alerts": item_alerts,
            }
        )

    return {
        "ok": len(all_alerts) == 0 and counts["data_error"] == 0 and counts["ai_data_errors"] == 0,
        "mode": "offline",
        "as_of": eval_date.isoformat(),
        "drop_threshold_pct": threshold,
        "window_days": win_days,
        "gsc_lag_days": lag_days,
        "min_baseline_clicks": min_clicks,
        "min_baseline_impressions": min_impr,
        "summary": {
            "total_items": len(evaluated_items),
            "ok_count": counts["ok"],
            "alert_count": counts["alert"],
            "rollback_alert_count": counts["rollback_alert"],
            "waiting_for_data_count": counts["waiting_for_data"],
            "data_error_count": counts["data_error"],
            "html_issue_count": counts["html_issues"],
            "ai_alert_count": counts["ai_alerts"],
            "ai_data_error_count": counts["ai_data_errors"],
            "total_alerts": len(all_alerts),
        },
        "alerts": all_alerts,
        "items": evaluated_items,
    }


def _linear_regression(points):
    """Fit ordinary least squares over [(x_weeks, y), ...] pairs."""
    n = len(points)
    if n < 2:
        return {
            "slope_per_week": None,
            "intercept": float(points[0][1]) if n == 1 else None,
            "r_squared": None,
            "direction": "insufficient_data",
        }
    xs = [float(p[0]) for p in points]
    ys = [float(p[1]) for p in points]
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    ss_xx = sum((x - mean_x) ** 2 for x in xs)
    if ss_xx <= 0.0:
        return {
            "slope_per_week": None,
            "intercept": None,
            "r_squared": None,
            "direction": "insufficient_data",
        }
    ss_xy = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    slope = ss_xy / ss_xx
    intercept = mean_y - slope * mean_x
    ss_tot = sum((y - mean_y) ** 2 for y in ys)
    if ss_tot == 0.0:
        r_squared = 1.0
    else:
        ss_res = sum((y - (slope * x + intercept)) ** 2 for x, y in zip(xs, ys))
        r_squared = max(0.0, min(1.0, 1.0 - (ss_res / ss_tot)))
    if not (math.isfinite(slope) and math.isfinite(intercept) and math.isfinite(r_squared)):
        raise ValueError("Non-finite linear regression result")
    if abs(slope) < 1e-6:
        direction = "flat"
    elif slope > 0:
        direction = "growing"
    else:
        direction = "declining"
    return {
        "slope_per_week": round(slope, 3),
        "intercept": round(intercept, 3),
        "r_squared": round(r_squared, 4),
        "direction": direction,
    }


def _validate_scoreboard_row_strings(row, label, *, default_key_limit):
    """Enforce query (500) and url/page (2048) length caps before any regex or aggregation runs."""
    raw_q = row.get("query")
    if isinstance(raw_q, str) and len(raw_q) > _MAX_SCOREBOARD_QUERY_LEN:
        raise ValueError(
            f"{label}.query exceeds maximum length ({_MAX_SCOREBOARD_QUERY_LEN} characters)"
        )
    for field in ("url", "page"):
        raw_u = row.get(field)
        if isinstance(raw_u, str) and len(raw_u) > _MAX_SCOREBOARD_URL_LEN:
            raise ValueError(
                f"{label}.{field} exceeds maximum length ({_MAX_SCOREBOARD_URL_LEN} characters)"
            )
    raw_keys = row.get("keys")
    if isinstance(raw_keys, list):
        for k_idx, key_val in enumerate(raw_keys):
            if isinstance(key_val, str):
                limit = default_key_limit if k_idx == 0 else _MAX_SCOREBOARD_URL_LEN
                if len(key_val) > limit:
                    raise ValueError(
                        f"{label}.keys[{k_idx}] exceeds maximum length ({limit} characters)"
                    )


def _extract_query_text(row, label):
    if not isinstance(row, dict):
        raise ValueError(f"{label} must be an object")
    _validate_scoreboard_row_strings(row, label, default_key_limit=_MAX_SCOREBOARD_QUERY_LEN)
    q = row.get("query")
    if q is None and isinstance(row.get("keys"), list) and row["keys"]:
        q = row["keys"][0]
    if not isinstance(q, str) or not q.strip():
        raise ValueError(f"{label} missing non-empty query")
    return q.strip()


def _extract_page_url(row, label):
    if not isinstance(row, dict):
        raise ValueError(f"{label} must be an object")
    _validate_scoreboard_row_strings(row, label, default_key_limit=_MAX_SCOREBOARD_URL_LEN)
    url = row.get("url") or row.get("page")
    if url is None and isinstance(row.get("keys"), list) and row["keys"]:
        url = row["keys"][0]
    if not isinstance(url, str) or not url.strip():
        raise ValueError(f"{label} missing non-empty url")
    return url.strip()


def _is_forbidden_ai_position_key(key):
    if not isinstance(key, str):
        return False
    norm = re.sub(r"[\s\-]+", "_", key.strip().casefold())
    return norm in _FORBIDDEN_AI_POSITION_KEYS


def _has_position_leak(obj):
    if not isinstance(obj, dict):
        return False
    return any(_is_forbidden_ai_position_key(key) for key in obj)


def _check_envelope_error(payload, label):
    if not isinstance(payload, dict):
        return None
    if payload.get("ok") is False:
        err = payload.get("error") or payload.get("message")
        if isinstance(err, str) and err.strip():
            return err.strip()
        return f"{label} returned ok=False"
    raw_err = payload.get("error")
    if raw_err is not None and raw_err is not False:
        if raw_err is True:
            return f"{label} returned error=True"
        if isinstance(raw_err, str):
            if raw_err.strip():
                return raw_err.strip()
        else:
            return str(raw_err)
    return None


def _has_dimension_keys(obj):
    if not isinstance(obj, dict):
        return False
    if "keys" in obj and obj["keys"] is not None:
        raw_keys = obj["keys"]
        if not isinstance(raw_keys, list) or len(raw_keys) > 0:
            return True
    for key in obj:
        if isinstance(key, str) and key.strip().casefold() in _DIMENSION_KEYS:
            return True
    return False


def _parse_totals_block(block, label, *, reject_position=False):
    """Parse dimensionless property totals. Returns (totals_dict | None, (err_code, err_msg) | None)."""
    if not isinstance(block, dict):
        return None, ("malformed_totals", f"{label} must be an object")
    env_err = _check_envelope_error(block, label)
    if env_err is not None:
        return None, ("gsc_api_error", env_err)
    if reject_position and _has_position_leak(block):
        return None, (
            "position_leak",
            f"generativeAi {label} contains forbidden position field "
            "(scope=generativeAi does not report position; possible web-scope leak).",
        )
    if _has_dimension_keys(block):
        return None, (
            "dimensioned_totals",
            f"{label} must be dimensionless property totals (keys/page/url/query are disallowed).",
        )

    if "rows" in block:
        rows = block["rows"]
        if not isinstance(rows, list):
            return None, ("malformed_totals", f"{label}.rows must be a list")
        if len(rows) == 0:
            return {"clicks": 0, "impressions": 0}, None
        if len(rows) > 1:
            return None, (
                "dimensioned_totals",
                f"{label} must be dimensionless (at most 1 property-level row), got {len(rows)} rows.",
            )
        row = rows[0]
        if not isinstance(row, dict):
            return None, ("malformed_totals", f"{label}.rows[0] must be an object")
        if reject_position and _has_position_leak(row):
            return None, (
                "position_leak",
                f"generativeAi {label}.rows[0] contains forbidden position field "
                "(scope=generativeAi does not report position; possible web-scope leak).",
            )
        if _has_dimension_keys(row):
            return None, (
                "dimensioned_totals",
                f"{label}.rows[0] must be dimensionless property totals (keys/page/url/query are disallowed).",
            )
        if "clicks" not in row or "impressions" not in row:
            return None, ("malformed_totals", f"{label}.rows[0] must include both clicks and impressions")
        try:
            clicks = _parse_nonneg_int(row["clicks"], f"{label}.rows[0].clicks")
            impr = _parse_nonneg_int(row["impressions"], f"{label}.rows[0].impressions")
        except ValueError as exc:
            return None, ("malformed_totals", str(exc))
        return {"clicks": clicks, "impressions": impr}, None

    if "responseAggregationType" in block and "clicks" not in block and "impressions" not in block:
        agg = block.get("responseAggregationType")
        if not isinstance(agg, str) or not agg.strip():
            return None, ("malformed_totals", f"{label}.responseAggregationType must be a non-empty string")
        return {"clicks": 0, "impressions": 0}, None

    if "clicks" not in block or "impressions" not in block:
        return None, (
            "malformed_totals",
            f"{label} is malformed or empty: expected GSC rows/responseAggregationType or {{clicks, impressions}}.",
        )
    try:
        clicks = _parse_nonneg_int(block["clicks"], f"{label}.clicks")
        impr = _parse_nonneg_int(block["impressions"], f"{label}.impressions")
    except ValueError as exc:
        return None, ("malformed_totals", str(exc))
    return {"clicks": clicks, "impressions": impr}, None


def _normalize_t2_paths(t2_paths):
    if t2_paths is None:
        return []
    if not isinstance(t2_paths, list):
        raise ValueError("t2_paths must be a list of path strings")
    out = []
    seen = set()
    for idx, p in enumerate(t2_paths):
        if not isinstance(p, str) or not p.strip():
            raise ValueError(f"t2_paths[{idx}] must be a non-empty string")
        if len(p) > _MAX_SCOREBOARD_URL_LEN:
            raise ValueError(
                f"t2_paths[{idx}] exceeds maximum length ({_MAX_SCOREBOARD_URL_LEN} characters)"
            )
        cleaned = p.strip()
        if cleaned.startswith(("http://", "https://")):
            cleaned = urlsplit(cleaned).path or "/"
        if not cleaned.startswith("/"):
            cleaned = "/" + cleaned
        if cleaned != "/":
            cleaned = cleaned.rstrip("/") or "/"
        if cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def _aggregate_page_rows(rows, label, norm_hosts, *, include_position):
    """Aggregate duplicate page rows by normalized (host, path, query) with impression-weighted position."""
    agg = {}
    excluded = 0
    for p_idx, row in enumerate(rows):
        url = _extract_page_url(row, f"{label}[{p_idx}]")
        if not _host_allowed(url, norm_hosts):
            excluded += 1
            continue
        clicks = _parse_nonneg_int(row.get("clicks"), f"{label}[{p_idx}].clicks")
        impr = _parse_nonneg_int(row.get("impressions"), f"{label}[{p_idx}].impressions")
        pos = None
        if include_position and row.get("position") is not None:
            pos = _parse_finite_float(
                row["position"],
                f"{label}[{p_idx}].position",
                min_val=0.0,
                max_val=_MAX_SAFE_POSITION,
            )
        host, path, query = _normalize_url_key(url)
        key = (host, path, query)
        existing = agg.get(key)
        if existing is None:
            existing = {
                "key": key,
                "url": url,
                "host": host,
                "path": path,
                "query": query,
                "clicks": 0,
                "impressions": 0,
                "pos_weighted_sum": 0.0,
                "pos_weight": 0,
                "pos_unweighted_sum": 0.0,
                "pos_unweighted_count": 0,
            }
            agg[key] = existing
        else:
            if url < existing["url"]:
                existing["url"] = url
        existing["clicks"] += clicks
        existing["impressions"] += impr
        if include_position and pos is not None and pos > 0.0:
            if impr > 0:
                term = pos * impr
                if not math.isfinite(term) or not math.isfinite(existing["pos_weighted_sum"] + term):
                    raise ValueError(f"{label}[{p_idx}].position weighted sum overflow")
                existing["pos_weighted_sum"] += term
                existing["pos_weight"] += impr
            existing["pos_unweighted_sum"] += pos
            existing["pos_unweighted_count"] += 1

    out = []
    for entry in agg.values():
        item = {
            "url": entry["url"],
            "host": entry["host"],
            "path": entry["path"],
            "query": entry["query"],
            "clicks": entry["clicks"],
            "impressions": entry["impressions"],
        }
        if include_position:
            if entry["pos_weight"] > 0:
                avg_pos = entry["pos_weighted_sum"] / entry["pos_weight"]
                if not math.isfinite(avg_pos):
                    raise ValueError(f"{label} non-finite aggregated position")
                item["position"] = round(avg_pos, 2)
            elif entry["pos_unweighted_count"] > 0:
                avg_pos = entry["pos_unweighted_sum"] / entry["pos_unweighted_count"]
                if not math.isfinite(avg_pos):
                    raise ValueError(f"{label} non-finite aggregated position")
                item["position"] = round(avg_pos, 2)
            else:
                item["position"] = None
        out.append(item)
    out.sort(key=lambda r: (-r["impressions"], -r["clicks"], r["url"]))
    return out, excluded


def _summarize_track_pages(rows, *, include_position=True):
    clicks = sum(r["clicks"] for r in rows)
    impressions = sum(r["impressions"] for r in rows)
    top_rows = sorted(
        rows,
        key=lambda r: (-r["impressions"], -r["clicks"], r["url"]),
    )[:20]
    clean_top = [
        {k: v for k, v in r.items() if k not in ("host", "query")}
        for r in top_rows
    ]
    out = {
        "page_count": len(rows),
        "pages_count": len(rows),
        "clicks": clicks,
        "impressions": impressions,
        "top_pages": clean_top,
    }
    if include_position:
        pos_rows = [r for r in rows if r.get("position") is not None and r["position"] > 0]
        if pos_rows:
            weighted_impr = sum(r["impressions"] for r in pos_rows)
            if weighted_impr > 0:
                weighted_sum = sum(r["position"] * r["impressions"] for r in pos_rows)
                avg_pos = weighted_sum / weighted_impr
            else:
                avg_pos = sum(r["position"] for r in pos_rows) / len(pos_rows)
            if not math.isfinite(avg_pos):
                raise ValueError("Non-finite track avg_position")
            out["avg_position"] = round(avg_pos, 2)
        else:
            out["avg_position"] = None
    return out


def _unpack_page_collection(payload, label, *, reject_position=False):
    """Unpack list or GSC envelope for pages / ai_pages. Returns (rows, err_code, err_msg)."""
    if isinstance(payload, dict):
        env_err = _check_envelope_error(payload, label)
        if env_err is not None:
            return None, "gsc_api_error", env_err
        if reject_position and _has_position_leak(payload):
            return (
                None,
                "position_leak",
                f"{label} envelope contains forbidden position field "
                "(scope=generativeAi does not report position; join overall pages for Track 4).",
            )
        if "rows" in payload:
            rows = payload["rows"]
            if not isinstance(rows, list):
                return None, "malformed_gsc_response", f"{label}.rows must be a list"
        else:
            agg = payload.get("responseAggregationType")
            if isinstance(agg, str) and agg.strip():
                rows = []
            else:
                return (
                    None,
                    "malformed_gsc_response",
                    f"{label} missing both 'rows' and 'responseAggregationType'",
                )
    elif isinstance(payload, list):
        rows = payload
    else:
        raise ValueError(f"{label} must be a list or GSC response object")

    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"{label}[{idx}] must be an object")
        _validate_scoreboard_row_strings(row, f"{label}[{idx}]", default_key_limit=_MAX_SCOREBOARD_URL_LEN)
        if reject_position and _has_position_leak(row):
            return (
                None,
                "position_leak",
                f"{label}[{idx}] contains forbidden position field "
                "(scope=generativeAi does not report position; join overall pages for Track 4).",
            )
    return rows, None, None


def _norm_branded_classification(val, label="branded_classification"):
    if val is None:
        return None
    if not isinstance(val, str):
        raise ValueError(f"{label} must be one of {ALLOWED_BRANDED_CLASSIFICATIONS}")
    cleaned = re.sub(r"[\s-]+", "_", val.strip().upper())
    if not cleaned:
        return None
    if cleaned not in ALLOWED_BRANDED_CLASSIFICATIONS:
        raise ValueError(f"{label} must be one of {ALLOWED_BRANDED_CLASSIFICATIONS}")
    return cleaned


def _resolve_branded_classification(mapping, label=""):
    has_snake = "branded_classification" in mapping and mapping["branded_classification"] is not None
    has_camel = "brandedClassification" in mapping and mapping["brandedClassification"] is not None
    prefix = f"{label}." if label else ""
    v_snake = (
        _norm_branded_classification(mapping["branded_classification"], f"{prefix}branded_classification")
        if has_snake
        else None
    )
    v_camel = (
        _norm_branded_classification(mapping["brandedClassification"], f"{prefix}brandedClassification")
        if has_camel
        else None
    )
    if v_snake is not None and v_camel is not None and v_snake != v_camel:
        raise ValueError(
            f"{prefix}branded_classification ({v_snake}) conflicts with {prefix}brandedClassification ({v_camel})"
        )
    return v_snake if v_snake is not None else v_camel


def _norm_search_type(val, label="search_type"):
    if val is None:
        return None
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"{label} must be one of {ALLOWED_SEARCH_TYPES}")
    cleaned = val.strip()
    if cleaned not in ALLOWED_SEARCH_TYPES:
        raise ValueError(f"Unsupported {label} {val!r}; expected one of {ALLOWED_SEARCH_TYPES}")
    return cleaned


def _resolve_search_type(mapping, label=""):
    has_snake = "search_type" in mapping and mapping["search_type"] is not None
    has_camel = "searchType" in mapping and mapping["searchType"] is not None
    prefix = f"{label}." if label else ""
    v_snake = _norm_search_type(mapping["search_type"], f"{prefix}search_type") if has_snake else None
    v_camel = _norm_search_type(mapping["searchType"], f"{prefix}searchType") if has_camel else None
    if v_snake is not None and v_camel is not None and v_snake != v_camel:
        raise ValueError(f"{prefix}search_type ({v_snake}) conflicts with {prefix}searchType ({v_camel})")
    return v_snake if v_snake is not None else v_camel


def _weeks_have_explicit_branded_classification(weeks):
    saw_query_row = False
    for week in weeks:
        if not isinstance(week, dict):
            return False
        raw = week.get("queries") if week.get("queries") is not None else week.get("rows")
        if raw is None:
            continue
        if isinstance(raw, dict):
            q_rows = raw.get("rows")
            if not isinstance(q_rows, list):
                continue
        elif isinstance(raw, list):
            q_rows = raw
        else:
            return False
        for row in q_rows:
            if not isinstance(row, dict):
                return False
            saw_query_row = True
            has_snake = "branded_classification" in row and row["branded_classification"] is not None and str(row["branded_classification"]).strip() != ""
            has_camel = "brandedClassification" in row and row["brandedClassification"] is not None and str(row["brandedClassification"]).strip() != ""
            if not (has_snake or has_camel):
                return False
    return saw_query_row


def compute_seo_scoreboard(
    weeks,
    brand_regex=None,
    pages=None,
    ai_pages=None,
    t1_regex=None,
    t2_paths=None,
    allowed_hosts=None,
    search_type=None,
    branded_classification=None,
    brandedClassification=None,
):
    """Compute offline multi-week non-brand linear curve, generativeAi scoreboard, and unified 4-track views."""
    if not isinstance(weeks, list) or not weeks:
        raise ValueError("weeks must be a non-empty list")
    norm_search_type = _norm_search_type(search_type, "search_type")
    top_bc = _resolve_branded_classification(
        {
            "branded_classification": branded_classification,
            "brandedClassification": brandedClassification,
        }
    )
    if brand_regex is None:
        if not _weeks_have_explicit_branded_classification(weeks):
            raise ValueError("brand_regex must be a non-empty regex string")
        brand_re = None
    else:
        if not isinstance(brand_regex, str) or not brand_regex.strip():
            raise ValueError("brand_regex must be a non-empty regex string")
        brand_re = _compile_safe_custom_regex(brand_regex)
    if t1_regex is None or t1_regex == DEFAULT_T1_REGEX:
        t1_re = _DEFAULT_T1_RE
        effective_t1_pattern = DEFAULT_T1_REGEX
    else:
        t1_re = _compile_safe_custom_regex(t1_regex)
        effective_t1_pattern = t1_regex
    norm_t2 = _normalize_t2_paths(t2_paths)
    norm_t2_set = set(norm_t2)

    norm_hosts = []
    if allowed_hosts is not None:
        if not isinstance(allowed_hosts, list):
            raise ValueError("allowed_hosts must be a list of hostnames")
        for idx, h in enumerate(allowed_hosts):
            if not isinstance(h, str) or not h.strip():
                raise ValueError(f"allowed_hosts[{idx}] must be a non-empty string")
            norm_hosts.append(h.strip().casefold().lstrip("."))

    parsed_weeks = []
    position_leak_detected = False
    nb_data_error_weeks = 0
    ai_data_error_weeks = 0

    for idx, week in enumerate(weeks):
        if not isinstance(week, dict):
            raise ValueError(f"weeks[{idx}] must be an object")
        w_start = _resolve_date_aliases(
            week, ("week_start", "start_date", "start"), f"weeks[{idx}]"
        )
        if w_start is None:
            raise ValueError(f"weeks[{idx}] missing required week_start / start_date")
        w_end = _resolve_date_aliases(
            week, ("week_end", "end_date", "end"), f"weeks[{idx}]"
        )
        if w_end is None:
            try:
                w_end = w_start + timedelta(days=6)
            except OverflowError as exc:
                raise ValueError(
                    f"weeks[{idx}].week_start date arithmetic overflow inferring week_end"
                ) from exc
        if w_end < w_start:
            raise ValueError(f"weeks[{idx}].week_end must be >= week_start")

        short_week = ((w_end - w_start).days + 1) < 7
        straddles_ai_start = w_start < _AI_DATA_START_DATE <= w_end
        pre_ai_data = w_end < _AI_DATA_START_DATE
        partial_flag = week.get("partial_window")
        if partial_flag is not None and not isinstance(partial_flag, bool):
            raise ValueError(f"weeks[{idx}].partial_window must be a boolean")
        overall_partial = bool(partial_flag) or short_week
        ai_partial = bool(partial_flag) or short_week or straddles_ai_start

        week_bc = _resolve_branded_classification(week, f"weeks[{idx}]")
        week_st = _resolve_search_type(week, f"weeks[{idx}]")
        eff_week_bc = week_bc if week_bc is not None else top_bc
        branded_cls_used = False

        # Overall queries -> brand vs non-brand split (never fabricate zeros for absent week measurements)
        has_queries = week.get("queries") is not None
        has_rows = week.get("rows") is not None
        if has_queries and has_rows:
            raise ValueError(f"weeks[{idx}] must not provide both queries and rows")

        raw_queries_input = week.get("queries") if has_queries else week.get("rows")
        week_status = "ok"
        week_error = None
        brand_clicks = None
        brand_impr = None
        brand_count = None
        nb_clicks = None
        nb_impr = None
        nb_count = None

        if raw_queries_input is not None:
            q_rows = None
            if isinstance(raw_queries_input, dict):
                q_env_err = _check_envelope_error(raw_queries_input, f"weeks[{idx}].queries")
                if q_env_err is not None:
                    week_status = "data_error"
                    week_error = q_env_err
                    nb_data_error_weeks += 1
                elif "rows" in raw_queries_input:
                    if not isinstance(raw_queries_input["rows"], list):
                        week_status = "data_error"
                        week_error = f"weeks[{idx}].queries.rows must be a list"
                        nb_data_error_weeks += 1
                    else:
                        q_rows = raw_queries_input["rows"]
                else:
                    agg = raw_queries_input.get("responseAggregationType")
                    if isinstance(agg, str) and agg.strip():
                        q_rows = []
                    else:
                        week_status = "data_error"
                        week_error = (
                            f"weeks[{idx}].queries missing both 'rows' and 'responseAggregationType'"
                        )
                        nb_data_error_weeks += 1
            elif isinstance(raw_queries_input, list):
                q_rows = raw_queries_input
            else:
                raise ValueError(f"weeks[{idx}].queries must be a list or GSC response object")

            if q_rows is not None:
                brand_clicks = 0
                brand_impr = 0
                brand_count = 0
                nb_clicks = 0
                nb_impr = 0
                nb_count = 0
                for q_idx, row in enumerate(q_rows):
                    q_text = _extract_query_text(row, f"weeks[{idx}].queries[{q_idx}]")
                    c = _parse_nonneg_int(row.get("clicks"), f"weeks[{idx}].queries[{q_idx}].clicks")
                    imp = _parse_nonneg_int(
                        row.get("impressions"), f"weeks[{idx}].queries[{q_idx}].impressions"
                    )
                    if row.get("position") is not None:
                        _parse_finite_float(
                            row["position"],
                            f"weeks[{idx}].queries[{q_idx}].position",
                            min_val=0.0,
                            max_val=_MAX_SAFE_POSITION,
                        )
                    row_bc = _resolve_branded_classification(row, f"weeks[{idx}].queries[{q_idx}]")
                    if row_bc is not None:
                        branded_cls_used = True
                        is_branded = row_bc == "BRANDED"
                    else:
                        if brand_re is None:
                            raise ValueError("brand_regex must be a non-empty regex string")
                        is_branded = bool(brand_re.search(q_text))
                    if is_branded:
                        brand_clicks += c
                        brand_impr += imp
                        brand_count += 1
                    else:
                        nb_clicks += c
                        nb_impr += imp
                        nb_count += 1
        else:
            raw_nb_c = week.get("non_brand_clicks")
            raw_nb_i = week.get("non_brand_impressions")
            raw_b_c = week.get("brand_clicks")
            raw_b_i = week.get("brand_impressions")
            any_explicit = any(v is not None for v in (raw_nb_c, raw_nb_i, raw_b_c, raw_b_i))
            if raw_nb_c is not None and raw_nb_i is not None:
                nb_clicks = _parse_nonneg_int(raw_nb_c, f"weeks[{idx}].non_brand_clicks")
                nb_impr = _parse_nonneg_int(raw_nb_i, f"weeks[{idx}].non_brand_impressions")
                brand_clicks = (
                    _parse_nonneg_int(raw_b_c, f"weeks[{idx}].brand_clicks")
                    if raw_b_c is not None
                    else 0
                )
                brand_impr = (
                    _parse_nonneg_int(raw_b_i, f"weeks[{idx}].brand_impressions")
                    if raw_b_i is not None
                    else 0
                )
            elif any_explicit:
                week_status = "data_error"
                week_error = (
                    f"weeks[{idx}] has incomplete explicit non-brand metrics "
                    "(provide queries or both non_brand_clicks and non_brand_impressions)"
                )
                nb_data_error_weeks += 1
            else:
                week_status = "not_provided"

        if week_status == "ok":
            total_clicks = brand_clicks + nb_clicks
            total_impr = brand_impr + nb_impr
            nb_impr_share = round(100.0 * nb_impr / total_impr, 1) if total_impr > 0 else None
            nb_clicks_share = round(100.0 * nb_clicks / total_clicks, 1) if total_clicks > 0 else None
        else:
            total_clicks = None
            total_impr = None
            nb_impr_share = None
            nb_clicks_share = None

        # AI Search (scope=generativeAi) per week
        ai_err_raw = (
            week.get("ai_error") if week.get("ai_error") is not None else week.get("ai_gsc_error")
        )
        ai_err_norm = _normalize_fetch_error(ai_err_raw, f"weeks[{idx}].ai_error")
        ai_response = week.get("ai_response")
        has_ai_queries = week.get("ai_queries") is not None
        has_ai_rows = week.get("ai_rows") is not None
        ai_queries_raw = week.get("ai_queries") if has_ai_queries else week.get("ai_rows")
        ai_totals_raw = week.get("ai_totals")
        site_totals_raw = week.get("site_totals")

        site_totals_parsed = None
        site_totals_err = None
        if site_totals_raw is not None:
            site_totals_parsed, site_totals_err = _parse_totals_block(
                site_totals_raw, f"weeks[{idx}].site_totals", reject_position=False
            )

        ai_any_input = any(
            v is not None
            for v in (ai_err_norm, ai_response, ai_queries_raw, ai_totals_raw, site_totals_err)
        )

        ai_block = {
            "ai_data_start": AI_DATA_START,
            "includes_brand_searches": eff_week_bc != "NON_BRANDED",
            **({"branded_classification": eff_week_bc} if eff_week_bc is not None else {}),
            "partial_window": ai_partial,
            "status": "not_provided",
            "totals_basis": None,
            "error_code": None,
            "error": None,
            "response_aggregation_type": None,
            "empty_rows": False,
            "ai_query_clicks": None,
            "ai_query_impressions": None,
            "ai_query_count": None,
            "ai_totals": None,
            "site_totals": site_totals_parsed,
            "ai_share_of_site_impressions_pct": None,
            "ai_share_of_site_clicks_pct": None,
        }

        if ai_err_norm is not None:
            ai_block["status"] = "data_error"
            ai_block["error_code"] = "ai_fetch_error"
            ai_block["error"] = ai_err_norm
            ai_data_error_weeks += 1
        elif site_totals_err is not None:
            ai_block["status"] = "data_error"
            ai_block["error_code"] = site_totals_err[0]
            ai_block["error"] = site_totals_err[1]
            ai_data_error_weeks += 1
        elif not ai_any_input:
            ai_block["status"] = "pre_ai_data" if pre_ai_data else "not_provided"
        else:
            leak_found = False
            error_msg = None
            error_code = None
            rows_to_scan = []

            if has_ai_queries and has_ai_rows:
                error_code = "conflicting_ai_inputs"
                error_msg = "Provide either ai_queries or ai_rows, not both."
            elif ai_response is not None and ai_queries_raw is not None:
                error_code = "conflicting_ai_inputs"
                error_msg = "Provide either ai_response or ai_queries/ai_rows, not both."

            if error_code is None and ai_response is not None:
                if not isinstance(ai_response, dict):
                    error_code = "malformed_gsc_response"
                    error_msg = "ai_response must be a JSON object"
                else:
                    env_err = _check_envelope_error(ai_response, f"weeks[{idx}].ai_response")
                    if env_err is not None:
                        error_code = "gsc_api_error"
                        error_msg = env_err
                    elif _has_position_leak(ai_response):
                        leak_found = True
                        error_code = "position_leak"
                        error_msg = (
                            "generativeAi ai_response envelope contains forbidden position field "
                            "(scope=generativeAi does not report position; possible web-scope leak)."
                        )
                    else:
                        agg_type = ai_response.get("responseAggregationType")
                        if agg_type is not None:
                            if not isinstance(agg_type, str) or not agg_type.strip():
                                error_code = "malformed_gsc_response"
                                error_msg = "Invalid responseAggregationType in ai_response"
                            else:
                                ai_block["response_aggregation_type"] = agg_type.strip()
                        if error_code is None:
                            if "rows" in ai_response:
                                if not isinstance(ai_response["rows"], list):
                                    error_code = "malformed_gsc_response"
                                    error_msg = "ai_response.rows must be a list"
                                else:
                                    rows_to_scan = list(ai_response["rows"])
                                    if len(rows_to_scan) == 0:
                                        ai_block["empty_rows"] = True
                            elif ai_block["response_aggregation_type"] is not None:
                                ai_block["empty_rows"] = True
                            else:
                                error_code = "malformed_gsc_response"
                                error_msg = (
                                    "ai_response missing both 'rows' and 'responseAggregationType'"
                                )

            if error_code is None and ai_queries_raw is not None:
                if not isinstance(ai_queries_raw, list):
                    error_code = "malformed_gsc_response"
                    error_msg = f"weeks[{idx}].ai_queries must be a list"
                else:
                    rows_to_scan = list(ai_queries_raw)
                    if len(rows_to_scan) == 0:
                        ai_block["empty_rows"] = True

            # Strict presence-based position-leak guard and string-length caps on generativeAi rows
            if error_code is None:
                for r_idx, r in enumerate(rows_to_scan):
                    if not isinstance(r, dict):
                        error_code = "malformed_gsc_response"
                        error_msg = f"weeks[{idx}].ai_queries[{r_idx}] must be an object"
                        break
                    _validate_scoreboard_row_strings(
                        r,
                        f"weeks[{idx}].ai_queries[{r_idx}]",
                        default_key_limit=_MAX_SCOREBOARD_QUERY_LEN,
                    )
                    if _has_position_leak(r):
                        leak_found = True
                        error_code = "position_leak"
                        error_msg = (
                            f"generativeAi row {r_idx} contains forbidden position field "
                            "(scope=generativeAi does not report position; possible web-scope leak)."
                        )
                        break

            ai_totals_parsed = None
            if error_code is None and ai_totals_raw is not None:
                ai_totals_parsed, t_err = _parse_totals_block(
                    ai_totals_raw, f"weeks[{idx}].ai_totals", reject_position=True
                )
                if t_err is not None:
                    error_code, error_msg = t_err
                    if error_code == "position_leak":
                        leak_found = True

            # Validate AI shares against site_totals (ai cannot exceed site!)
            share_impr = None
            share_clicks = None
            if error_code is None and ai_totals_parsed is not None and site_totals_parsed is not None:
                if ai_totals_parsed["impressions"] > site_totals_parsed["impressions"]:
                    error_code = "impossible_ai_share"
                    error_msg = (
                        f"ai_totals.impressions ({ai_totals_parsed['impressions']}) exceeds "
                        f"site_totals.impressions ({site_totals_parsed['impressions']})."
                    )
                elif ai_totals_parsed["clicks"] > site_totals_parsed["clicks"]:
                    error_code = "impossible_ai_share"
                    error_msg = (
                        f"ai_totals.clicks ({ai_totals_parsed['clicks']}) exceeds "
                        f"site_totals.clicks ({site_totals_parsed['clicks']})."
                    )
                else:
                    if site_totals_parsed["impressions"] > 0:
                        share_impr = round(
                            100.0
                            * ai_totals_parsed["impressions"]
                            / site_totals_parsed["impressions"],
                            2,
                        )
                    if site_totals_parsed["clicks"] > 0:
                        share_clicks = round(
                            100.0 * ai_totals_parsed["clicks"] / site_totals_parsed["clicks"],
                            2,
                        )

            if error_code is None and (ai_response is not None or ai_queries_raw is not None):
                ai_q_clicks = 0
                ai_q_impr = 0
                for r_idx, r in enumerate(rows_to_scan):
                    try:
                        ai_q_clicks += _parse_nonneg_int(
                            r.get("clicks"), f"weeks[{idx}].ai_queries[{r_idx}].clicks"
                        )
                        ai_q_impr += _parse_nonneg_int(
                            r.get("impressions"), f"weeks[{idx}].ai_queries[{r_idx}].impressions"
                        )
                    except ValueError as exc:
                        error_code = "malformed_gsc_response"
                        error_msg = str(exc)
                        break
            else:
                ai_q_clicks = None
                ai_q_impr = None

            if error_code is not None:
                ai_block["status"] = "data_error"
                ai_block["error_code"] = error_code
                ai_block["error"] = error_msg
                ai_data_error_weeks += 1
                if leak_found:
                    position_leak_detected = True
            else:
                has_ai_data = False
                if ai_response is not None or ai_queries_raw is not None:
                    ai_block["ai_query_clicks"] = ai_q_clicks
                    ai_block["ai_query_impressions"] = ai_q_impr
                    ai_block["ai_query_count"] = len(rows_to_scan)
                    ai_block["totals_basis"] = "query_rows"
                    has_ai_data = True
                if ai_totals_parsed is not None:
                    ai_block["ai_totals"] = ai_totals_parsed
                    ai_block["ai_share_of_site_impressions_pct"] = share_impr
                    ai_block["ai_share_of_site_clicks_pct"] = share_clicks
                    ai_block["totals_basis"] = "property_totals"
                    has_ai_data = True
                if not has_ai_data:
                    ai_block["status"] = "pre_ai_data" if pre_ai_data else "not_provided"
                else:
                    ai_block["status"] = "pre_ai_data" if pre_ai_data else "ok"

        parsed_weeks.append(
            {
                "week_start": w_start.isoformat(),
                "week_end": w_end.isoformat(),
                "start_date": w_start.isoformat(),
                "end_date": w_end.isoformat(),
                "_start_date": w_start,
                "_end_date": w_end,
                "status": week_status,
                "error": week_error,
                "partial_window": overall_partial,
                "brand_clicks": brand_clicks,
                "brand_impressions": brand_impr,
                "brand_query_count": brand_count,
                "non_brand_clicks": nb_clicks,
                "non_brand_impressions": nb_impr,
                "non_brand_query_count": nb_count,
                "total_clicks": total_clicks,
                "total_impressions": total_impr,
                "non_brand_impressions_share_pct": nb_impr_share,
                "non_brand_clicks_share_pct": nb_clicks_share,
                "non_brand_clicks_wow_delta": None,
                "non_brand_clicks_wow_pct": None,
                "non_brand_impressions_wow_delta": None,
                "non_brand_impressions_wow_pct": None,
                **({"branded_classification_used": True} if branded_cls_used else {}),
                **({"branded_classification": week_bc} if week_bc is not None else {}),
                **({"search_type": week_st} if week_st is not None else {}),
                "ai_search": ai_block,
            }
        )

    parsed_weeks.sort(key=lambda w: (w["_start_date"], w["_end_date"]))

    # Compute consecutive-week WoW only across adjacent valid full weeks (clear prev after any gap/error)
    prev_nb = None
    for w in parsed_weeks:
        if w["status"] != "ok" or w["partial_window"]:
            prev_nb = None
            continue
        if prev_nb is not None:
            gap_days = (w["_start_date"] - prev_nb["_start_date"]).days
            contiguous = gap_days == 7 or w["_start_date"] == prev_nb["_end_date"] + timedelta(days=1)
            if contiguous:
                w["non_brand_clicks_wow_delta"] = w["non_brand_clicks"] - prev_nb["non_brand_clicks"]
                w["non_brand_clicks_wow_pct"] = _pct_change(
                    prev_nb["non_brand_clicks"], w["non_brand_clicks"]
                )
                w["non_brand_impressions_wow_delta"] = (
                    w["non_brand_impressions"] - prev_nb["non_brand_impressions"]
                )
                w["non_brand_impressions_wow_pct"] = _pct_change(
                    prev_nb["non_brand_impressions"], w["non_brand_impressions"]
                )
        prev_nb = w

    # Non-brand linear regression over eligible (valid, non-partial) weeks using elapsed weeks from dates
    eligible_nb = [
        w for w in parsed_weeks if w["status"] == "ok" and not w["partial_window"]
    ]
    if eligible_nb:
        nb_origin = eligible_nb[0]["_start_date"]
        nb_clicks_pts = [
            ((w["_start_date"] - nb_origin).days / 7.0, w["non_brand_clicks"])
            for w in eligible_nb
        ]
        nb_impr_pts = [
            ((w["_start_date"] - nb_origin).days / 7.0, w["non_brand_impressions"])
            for w in eligible_nb
        ]
        clicks_reg = _linear_regression(nb_clicks_pts)
        impr_reg = _linear_regression(nb_impr_pts)
        start_c = eligible_nb[0]["non_brand_clicks"]
        end_c = eligible_nb[-1]["non_brand_clicks"]
        start_i = eligible_nb[0]["non_brand_impressions"]
        end_i = eligible_nb[-1]["non_brand_impressions"]
        delta_c = (end_c - start_c) if len(eligible_nb) >= 2 else None
        delta_c_pct = _pct_change(start_c, end_c) if len(eligible_nb) >= 2 else None
        delta_i = (end_i - start_i) if len(eligible_nb) >= 2 else None
        delta_i_pct = _pct_change(start_i, end_i) if len(eligible_nb) >= 2 else None
        non_brand_curve = {
            "weeks_count": len(parsed_weeks),
            "eligible_weeks": len(eligible_nb),
            "first_week": eligible_nb[0]["week_start"],
            "last_week": eligible_nb[-1]["week_start"],
            "start_clicks": start_c,
            "end_clicks": end_c,
            "delta_clicks": delta_c,
            "delta_clicks_pct": delta_c_pct,
            "slope_clicks_per_week": clicks_reg["slope_per_week"],
            "intercept_clicks": clicks_reg["intercept"],
            "r_squared_clicks": clicks_reg["r_squared"],
            "clicks_direction": clicks_reg["direction"],
            "start_impressions": start_i,
            "end_impressions": end_i,
            "delta_impressions": delta_i,
            "delta_impressions_pct": delta_i_pct,
            "slope_impressions_per_week": impr_reg["slope_per_week"],
            "intercept_impressions": impr_reg["intercept"],
            "r_squared_impressions": impr_reg["r_squared"],
            "impressions_direction": impr_reg["direction"],
            "total_non_brand_clicks": sum(w["non_brand_clicks"] for w in eligible_nb),
            "total_non_brand_impressions": sum(w["non_brand_impressions"] for w in eligible_nb),
        }
    else:
        non_brand_curve = {
            "weeks_count": len(parsed_weeks),
            "eligible_weeks": 0,
            "first_week": None,
            "last_week": None,
            "start_clicks": None,
            "end_clicks": None,
            "delta_clicks": None,
            "delta_clicks_pct": None,
            "slope_clicks_per_week": None,
            "intercept_clicks": None,
            "r_squared_clicks": None,
            "clicks_direction": "insufficient_data",
            "start_impressions": None,
            "end_impressions": None,
            "delta_impressions": None,
            "delta_impressions_pct": None,
            "slope_impressions_per_week": None,
            "intercept_impressions": None,
            "r_squared_impressions": None,
            "impressions_direction": "insufficient_data",
            "total_non_brand_clicks": 0,
            "total_non_brand_impressions": 0,
        }

    # AI trend summary: strictly full (non-partial), valid ("ok") weeks on a single consistent basis
    ok_ai_weeks = [w for w in parsed_weeks if w["ai_search"]["status"] == "ok"]
    excluded_partial_ai = [
        w["week_start"]
        for w in parsed_weeks
        if w["ai_search"]["partial_window"] and w["ai_search"]["status"] == "ok"
    ]
    eligible_ai_weeks = [
        w for w in ok_ai_weeks if not w["ai_search"]["partial_window"]
    ]
    latest_overall_end = parsed_weeks[-1]["_end_date"]
    ai_trend_partial = len(excluded_partial_ai) > 0

    if eligible_ai_weeks:
        latest_ai_end = eligible_ai_weeks[-1]["_end_date"]
        ai_trend_stale = latest_ai_end < latest_overall_end
        ai_origin = eligible_ai_weeks[0]["_start_date"]

        if all(w["ai_search"]["ai_totals"] is not None for w in eligible_ai_weeks):
            metric_source = "ai_totals"
            totals_basis = "property_totals"
            ai_c_pts = [
                ((w["_start_date"] - ai_origin).days / 7.0, w["ai_search"]["ai_totals"]["clicks"])
                for w in eligible_ai_weeks
            ]
            ai_i_pts = [
                ((w["_start_date"] - ai_origin).days / 7.0, w["ai_search"]["ai_totals"]["impressions"])
                for w in eligible_ai_weeks
            ]
            ai_c_reg = _linear_regression(ai_c_pts)
            ai_i_reg = _linear_regression(ai_i_pts)
        elif all(
            w["ai_search"]["ai_query_clicks"] is not None
            and w["ai_search"]["ai_query_impressions"] is not None
            for w in eligible_ai_weeks
        ):
            metric_source = "ai_queries"
            totals_basis = "query_rows"
            ai_c_pts = [
                ((w["_start_date"] - ai_origin).days / 7.0, w["ai_search"]["ai_query_clicks"])
                for w in eligible_ai_weeks
            ]
            ai_i_pts = [
                ((w["_start_date"] - ai_origin).days / 7.0, w["ai_search"]["ai_query_impressions"])
                for w in eligible_ai_weeks
            ]
            ai_c_reg = _linear_regression(ai_c_pts)
            ai_i_reg = _linear_regression(ai_i_pts)
        else:
            metric_source = "mixed"
            totals_basis = "mixed"
            ai_c_reg = _linear_regression([])
            ai_i_reg = _linear_regression([])

        latest_share_impr = eligible_ai_weeks[-1]["ai_search"]["ai_share_of_site_impressions_pct"]
        latest_share_clicks = eligible_ai_weeks[-1]["ai_search"]["ai_share_of_site_clicks_pct"]
    else:
        metric_source = "none"
        totals_basis = None
        ai_trend_stale = any(w["_end_date"] >= _AI_DATA_START_DATE for w in parsed_weeks)
        ai_c_reg = _linear_regression([])
        ai_i_reg = _linear_regression([])
        latest_share_impr = (
            ok_ai_weeks[-1]["ai_search"]["ai_share_of_site_impressions_pct"]
            if ok_ai_weeks
            else None
        )
        latest_share_clicks = (
            ok_ai_weeks[-1]["ai_search"]["ai_share_of_site_clicks_pct"]
            if ok_ai_weeks
            else None
        )

    ai_trend = {
        "ai_data_start": AI_DATA_START,
        "includes_brand_searches": top_bc != "NON_BRANDED",
        **({"branded_classification": top_bc} if top_bc is not None else {}),
        "valid_weeks": len(eligible_ai_weeks),
        "eligible_weeks": len(eligible_ai_weeks),
        "excluded_partial_weeks": excluded_partial_ai,
        "data_error_weeks": ai_data_error_weeks,
        "position_leak_detected": position_leak_detected,
        "partial_window": ai_trend_partial,
        "stale": ai_trend_stale,
        "metric_source": metric_source,
        "totals_basis": totals_basis,
        "slope_clicks_per_week": ai_c_reg["slope_per_week"],
        "clicks_direction": ai_c_reg["direction"],
        "slope_impressions_per_week": ai_i_reg["slope_per_week"],
        "impressions_direction": ai_i_reg["direction"],
        "latest_ai_share_of_site_impressions_pct": latest_share_impr,
        "latest_ai_share_of_site_clicks_pct": latest_share_clicks,
    }

    # Unified 4-Track overall pages (exclusive T1 -> T2 -> T4 [non-homepage 4..15] -> T3)
    overall_pages_agg = []
    excluded_off_host_pages = 0
    overall_pos_by_key = {}
    pages_error = False
    pages_error_msg = None

    if pages is not None:
        raw_page_rows, p_err_code, p_err_msg = _unpack_page_collection(
            pages, "pages", reject_position=False
        )
        if p_err_code is not None:
            pages_error = True
            pages_error_msg = p_err_msg
        else:
            overall_pages_agg, excluded_off_host_pages = _aggregate_page_rows(
                raw_page_rows, "pages", norm_hosts, include_position=True
            )
            for p in overall_pages_agg:
                if p["position"] is not None and p["position"] > 0.0:
                    overall_pos_by_key[(p["host"], p["path"], p["query"])] = p["position"]

    t1_overall = []
    t2_overall = []
    t3_overall = []
    t4_overall = []
    for p in overall_pages_agg:
        path = p["path"]
        pos = p["position"]
        if t1_re.search(path):
            t1_overall.append(p)
        elif path in norm_t2_set:
            t2_overall.append(p)
        elif (
            path != "/"
            and pos is not None
            and _STRIKING_POS_MIN <= pos <= _STRIKING_POS_MAX
        ):
            t4_overall.append(p)
        else:
            t3_overall.append(p)

    if pages_error:
        tracks = {
            "status": "data_error",
            "error": pages_error_msg,
            "t1_regex": effective_t1_pattern,
            "t2_paths": norm_t2,
            "track_1": None,
            "track_2": None,
            "track_3": None,
            "track_4": None,
            "excluded_off_host_pages": 0,
        }
    else:
        tracks = {
            "status": "ok",
            "t1_regex": effective_t1_pattern,
            "t2_paths": norm_t2,
            "track_1": {
                "label": "category_competitor",
                "pattern": effective_t1_pattern,
                **_summarize_track_pages(t1_overall, include_position=True),
            },
            "track_2": {
                "label": "core_product",
                "paths": norm_t2,
                **_summarize_track_pages(t2_overall, include_position=True),
            },
            "track_3": {
                "label": "other_editorial",
                **_summarize_track_pages(t3_overall, include_position=True),
            },
            "track_4": {
                "label": "striking_distance",
                "position_min": _STRIKING_POS_MIN,
                "position_max": _STRIKING_POS_MAX,
                **_summarize_track_pages(t4_overall, include_position=True),
            },
            "excluded_off_host_pages": excluded_off_host_pages,
        }

    # Tracks AI (exclusive T1 -> T2 -> T4 [non-homepage joined overall pos 4..15] -> T3)
    excluded_off_host_ai_pages = 0
    ai_pages_error = False
    if ai_pages is None:
        tracks_ai = {
            "status": "not_provided",
            "error_code": None,
            "error": None,
            "includes_brand_searches": top_bc != "NON_BRANDED",
            **({"branded_classification": top_bc} if top_bc is not None else {}),
            "track_1": None,
            "track_2": None,
            "track_3": None,
            "track_4": None,
            "excluded_off_host_pages": 0,
        }
    else:
        raw_ai_page_rows, ap_err_code, ap_err_msg = _unpack_page_collection(
            ai_pages, "ai_pages", reject_position=True
        )
        if ap_err_code is not None:
            ai_pages_error = True
            if ap_err_code == "position_leak":
                position_leak_detected = True
                ai_trend["position_leak_detected"] = True
            tracks_ai = {
                "status": "data_error",
                "error_code": ap_err_code,
                "error": ap_err_msg,
                "includes_brand_searches": top_bc != "NON_BRANDED",
                **({"branded_classification": top_bc} if top_bc is not None else {}),
                "track_1": None,
                "track_2": None,
                "track_3": None,
                "track_4": None,
                "excluded_off_host_pages": 0,
            }
        else:
            ai_pages_agg, excluded_off_host_ai_pages = _aggregate_page_rows(
                raw_ai_page_rows, "ai_pages", norm_hosts, include_position=False
            )
            t1_ai = []
            t2_ai = []
            t3_ai = []
            t4_ai = []
            matched_overall = 0
            unmatched_ai = 0
            overall_available = pages is not None and not pages_error

            for p in ai_pages_agg:
                path = p["path"]
                base_row = {
                    "url": p["url"],
                    "path": path,
                    "clicks": p["clicks"],
                    "impressions": p["impressions"],
                }
                if t1_re.search(path):
                    t1_ai.append(base_row)
                elif path in norm_t2_set:
                    t2_ai.append(base_row)
                elif path == "/":
                    t3_ai.append(base_row)
                else:
                    if not overall_available:
                        unmatched_ai += 1
                        t3_ai.append({**base_row, "overall_position": None})
                        continue
                    key = (p["host"], path, p["query"])
                    overall_pos = overall_pos_by_key.get(key)
                    if overall_pos is None:
                        unmatched_ai += 1
                        t3_ai.append({**base_row, "overall_position": None})
                    else:
                        matched_overall += 1
                        enriched = {**base_row, "overall_position": overall_pos}
                        if _STRIKING_POS_MIN <= overall_pos <= _STRIKING_POS_MAX:
                            t4_ai.append(enriched)
                        else:
                            t3_ai.append(enriched)

            if not overall_available:
                t4_status = "unavailable"
            elif unmatched_ai > 0:
                t4_status = "partial"
            else:
                t4_status = "ok"

            tracks_ai = {
                "status": "ok",
                "error_code": None,
                "error": None,
                "includes_brand_searches": top_bc != "NON_BRANDED",
                **({"branded_classification": top_bc} if top_bc is not None else {}),
                "t1_regex": effective_t1_pattern,
                "t2_paths": norm_t2,
                "track_1": {
                    "label": "category_competitor_ai",
                    "pattern": effective_t1_pattern,
                    **_summarize_track_pages(t1_ai, include_position=False),
                },
                "track_2": {
                    "label": "core_product_ai",
                    "paths": norm_t2,
                    **_summarize_track_pages(t2_ai, include_position=False),
                },
                "track_3": {
                    "label": "other_editorial_ai",
                    **_summarize_track_pages(t3_ai, include_position=False),
                },
                "track_4": {
                    "label": "striking_distance_ai_joined_overall_position",
                    "status": t4_status,
                    "position_min": _STRIKING_POS_MIN,
                    "position_max": _STRIKING_POS_MAX,
                    "matched_overall_pages": matched_overall,
                    "unmatched_ai_pages": unmatched_ai,
                    **_summarize_track_pages(t4_ai, include_position=False),
                },
                "excluded_off_host_pages": excluded_off_host_ai_pages,
            }

    clean_weeks = [
        {k: v for k, v in w.items() if not k.startswith("_")}
        for w in parsed_weeks
    ]

    result = {
        "ok": nb_data_error_weeks == 0 and ai_data_error_weeks == 0 and not pages_error and not ai_pages_error,
        "mode": "offline",
        "ai_data_start": AI_DATA_START,
        "brand_regex": brand_regex,
        "allowed_hosts": norm_hosts,
        "non_brand_curve": non_brand_curve,
        "ai_trend": ai_trend,
        "weeks": clean_weeks,
        "tracks": tracks,
        "tracks_ai": tracks_ai,
    }
    if norm_search_type is not None:
        result["search_type"] = norm_search_type
    if top_bc is not None:
        result["branded_classification"] = top_bc
    return result
