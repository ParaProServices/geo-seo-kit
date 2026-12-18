"""14-day post-publish SEO & generativeAi regression watch guardrail.

Stdlib-only post-publish watcher combining:
- Hardened HTML tag & JSON-LD inspection (malformed marked-section safe, SVG-title aware)
- SSRF-safe live page fetches via ``parapro_aeo.network`` (with opt-in ``--allow-private``)
- GSC 3-day reporting lag guard with zero silent-zero coercion
- Separate ``scope=generativeAi`` traffic regression tracking
"""

from __future__ import annotations

import codecs
import gzip
import hashlib
import http.client
import io
import json
import math
import re
import socket
import threading
import time
import zlib
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import quote, urldefrag, urljoin, urlsplit, urlunsplit

from . import __version__, network
from .common import (
    MAX_BYTES,
    decode_json,
    emit,
    md,
    pretty,
    read_json,
    report_options,
    require,
)

Report = dict[str, Any]

DEFAULT_DROP_THRESHOLD_PCT = 25.0
DEFAULT_WINDOW_DAYS = 7
DEFAULT_GSC_LAG_DAYS = 3
DEFAULT_WATCH_HORIZON_DAYS = 14
DEFAULT_MIN_BASELINE_CLICKS = 10
DEFAULT_MIN_BASELINE_IMPRESSIONS = 100
DEFAULT_TIMEOUT = network.DEFAULT_TIMEOUT

_MAX_SAFE_COUNT = 10**15
_MAX_WINDOW_DAYS = 365
_MAX_GSC_LAG_DAYS = 30
_MAX_WATCH_HTML_CHARS = 500_000
_MAX_UNCLOSED_MARKUP_TOKENS = 64

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_INVALID_URL_CHARS_RE = re.compile(r'[\s\x00-\x1f\x7f\\<>"]|%(?![\da-fA-F]{2})')
_CDATA_OPEN_RE = re.compile(r"<!\[cdata\[", re.IGNORECASE)

_PUBLISH_DATE_KEYS = ("shipped_at", "published_at", "published_date")
_ALLOWED_WATCH_ITEM_KEYS = frozenset(
    {
        "url",
        "shipped_at",
        "published_at",
        "published_date",
        "expected_title",
        "expected_title_substring",
        "expected_canonical",
        "expected_json_ld_types",
        "html",
        "status",
        "status_code",
        "window_days",
        "gsc_lag_days",
        "window_complete",
        "current_window_days",
        "ai_window_complete",
        "ai_current_window_days",
        "baseline_clicks_7d",
        "baseline_clicks",
        "current_clicks_7d",
        "current_clicks",
        "baseline_impr_7d",
        "baseline_impressions_7d",
        "baseline_impressions",
        "current_impr_7d",
        "current_impressions_7d",
        "current_impressions",
        "traffic_ok",
        "gsc_ok",
        "gsc_error",
        "traffic_error",
        "baseline_ai_clicks_7d",
        "baseline_ai_clicks",
        "current_ai_clicks_7d",
        "current_ai_clicks",
        "baseline_ai_impr_7d",
        "baseline_ai_impressions_7d",
        "baseline_ai_impressions",
        "current_ai_impr_7d",
        "current_ai_impressions_7d",
        "current_ai_impressions",
        "ai_traffic_ok",
        "ai_gsc_ok",
        "ai_gsc_error",
        "ai_traffic_error",
    }
)
_AI_FIELD_RENAME_MAP = (
    ("baseline_clicks", "baseline_ai_clicks_7d"),
    ("current_clicks", "current_ai_clicks_7d"),
    ("baseline_impressions", "baseline_ai_impr_7d"),
    ("current_impressions", "current_ai_impr_7d"),
)


def _clean_ws(text: str) -> str:
    return " ".join(text.split())


def _require_bool(value: Any, label: str) -> bool:
    require(isinstance(value, bool), f"{label} must be a boolean")
    return value


def _require_int(
    value: Any,
    label: str,
    *,
    minimum: int = 0,
    maximum: int | None = None,
) -> int:
    require(
        isinstance(value, int) and not isinstance(value, bool),
        f"{label} must be an integer",
    )
    require(value >= minimum, f"{label} must be >= {minimum}")
    if maximum is not None:
        require(value <= maximum, f"{label} must be <= {maximum}")
    return value


def _require_optional_int(
    value: Any,
    label: str,
    *,
    minimum: int = 0,
    maximum: int | None = None,
) -> int | None:
    if value is None:
        return None
    return _require_int(value, label, minimum=minimum, maximum=maximum)


def _require_finite_float(
    value: Any,
    label: str,
    *,
    greater_than: float | None = None,
    max_value: float | None = None,
) -> float:
    require(
        isinstance(value, (int, float)) and not isinstance(value, bool),
        f"{label} must be a number",
    )
    try:
        num = float(value)
    except OverflowError as exc:
        raise ValueError(f"{label} must be finite") from exc
    require(math.isfinite(num), f"{label} must be finite")
    if greater_than is not None:
        require(num > greater_than, f"{label} must be > {greater_than}")
    if max_value is not None:
        require(num <= max_value, f"{label} must be <= {max_value}")
    return num


def _parse_iso_date(value: Any, label: str) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        raise ValueError(f"{label} must be an ISO date (YYYY-MM-DD), not datetime")
    if isinstance(value, date):
        return value
    require(isinstance(value, str), f"{label} must be an ISO date string (YYYY-MM-DD)")
    text = value.strip()
    require(bool(_ISO_DATE_RE.fullmatch(text)), f"{label} must be a valid YYYY-MM-DD date")
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{label} is not a valid calendar date: {text!r}") from exc


def _resolve_publish_date_values(pairs: tuple[tuple[str, Any], ...]) -> date | None:
    parsed: list[tuple[str, date]] = []
    for key, val in pairs:
        if val is None:
            continue
        parsed.append((key, _parse_iso_date(val, key)))  # type: ignore[arg-type]
    if not parsed:
        return None
    first_key, first_date = parsed[0]
    for key, dt in parsed[1:]:
        if dt != first_date:
            raise ValueError(
                f"Conflicting publication date fields: {first_key}={first_date.isoformat()} "
                f"vs {key}={dt.isoformat()}"
            )
    return first_date


def _resolve_publish_date(item: dict[str, Any]) -> date | None:
    return _resolve_publish_date_values(
        tuple((key, item.get(key)) for key in _PUBLISH_DATE_KEYS)
    )


def _pick_metric_alias(item: dict[str, Any], *keys: str) -> Any:
    found: list[tuple[str, Any]] = []
    for key in keys:
        if key in item and item[key] is not None:
            found.append((key, item[key]))
    if not found:
        return None
    first_key, first_val = found[0]
    for key, val in found[1:]:
        if type(val) is not type(first_val) or val != first_val:
            raise ValueError(f"Conflicting metric fields: {first_key}={first_val!r} vs {key}={val!r}")
    return first_val


class _WatchHTMLParser(HTMLParser):
    """Lightweight single-pass HTML inspector with SVG-title scoping and JSON-LD capture."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._svg_depth = 0
        self._in_title = False
        self._title_parts: list[str] = []
        self._in_json_ld = False
        self._json_ld_parts: list[str] = []

        self.titles: list[str] = []
        self.meta_descriptions: list[str] = []
        self.canonicals: list[str] = []
        self.json_ld_blocks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        if tag_l == "svg":
            self._svg_depth += 1
            return

        if tag_l == "title" and self._svg_depth == 0:
            if self._in_title:
                cleaned_prev = _clean_ws("".join(self._title_parts))
                if cleaned_prev:
                    self.titles.append(cleaned_prev)
            self._in_title = True
            self._title_parts = []
            return

        attr_map = {k.lower(): (v or "") for k, v in attrs if k}

        if tag_l == "meta":
            if attr_map.get("name", "").strip().lower() == "description":
                content = _clean_ws(attr_map.get("content", ""))
                if content:
                    self.meta_descriptions.append(content)
            return

        if tag_l == "link":
            rel_tokens = attr_map.get("rel", "").lower().split()
            href = attr_map.get("href", "").strip()
            if "canonical" in rel_tokens and href:
                self.canonicals.append(href)
            return

        if tag_l == "script":
            mime = attr_map.get("type", "").partition(";")[0].strip().lower()
            if mime == "application/ld+json":
                self._in_json_ld = True
                self._json_ld_parts = []

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l == "svg":
            if self._svg_depth > 0:
                self._svg_depth -= 1
            return

        if tag_l == "title" and self._in_title:
            cleaned_title = _clean_ws("".join(self._title_parts))
            if cleaned_title:
                self.titles.append(cleaned_title)
            self._in_title = False
            self._title_parts = []
            return

        if tag_l == "script" and self._in_json_ld:
            self.json_ld_blocks.append("".join(self._json_ld_parts))
            self._in_json_ld = False
            self._json_ld_parts = []

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_parts.append(data)
        elif self._in_json_ld:
            self._json_ld_parts.append(data)

    def close(self) -> None:
        super().close()
        if self._in_title:
            cleaned_title = _clean_ws("".join(self._title_parts))
            if cleaned_title:
                self.titles.append(cleaned_title)
            self._in_title = False
            self._title_parts = []
        if self._in_json_ld:
            self.json_ld_blocks.append("".join(self._json_ld_parts))
            self._in_json_ld = False
            self._json_ld_parts = []


def _prescreen_watch_html(html: str) -> None:
    """Reject oversized or pathological unclosed markup in O(N) before HTMLParser."""
    if len(html) > _MAX_WATCH_HTML_CHARS:
        raise ValueError(
            f"HTML exceeds maximum supported length ({_MAX_WATCH_HTML_CHARS} characters)"
        )
    if sum(1 for seg in html.split("<")[1:] if ">" not in seg) > _MAX_UNCLOSED_MARKUP_TOKENS:
        raise ValueError("Malformed HTML: excessive unclosed '<' markup tokens")
    if sum(1 for seg in html.split("<!--")[1:] if "-->" not in seg) > _MAX_UNCLOSED_MARKUP_TOKENS:
        raise ValueError("Malformed HTML: excessive unclosed HTML comments")
    if (
        sum(1 for seg in _CDATA_OPEN_RE.split(html)[1:] if "]]>" not in seg)
        > _MAX_UNCLOSED_MARKUP_TOKENS
    ):
        raise ValueError("Malformed HTML: excessive unclosed CDATA sections")
    if sum(1 for seg in html.split("<![")[1:] if "]>" not in seg) > _MAX_UNCLOSED_MARKUP_TOKENS:
        raise ValueError("Malformed HTML: excessive unclosed marked sections")


def inspect_html(
    html: str,
    expected_title: str | None = None,
    expected_title_substring: str | None = None,
) -> Report:
    """Inspect HTML for title, meta description, canonical link, and JSON-LD validity.

    Guards against Python's stdlib ``HTMLParser`` raising ``AssertionError`` on
    malformed marked sections (e.g. ``<![unknown]>``) or taking quadratic time on
    pathological unclosed markup, raising ``ValueError`` instead.
    """
    require(isinstance(html, str), "html must be a string")
    if expected_title is not None:
        require(
            isinstance(expected_title, str),
            "expected_title must be a string or None",
        )
    if expected_title_substring is not None:
        require(
            isinstance(expected_title_substring, str),
            "expected_title_substring must be a string or None",
        )

    _prescreen_watch_html(html)

    parser = _WatchHTMLParser()
    try:
        parser.feed(html)
        parser.close()
    except (AssertionError, RecursionError) as exc:
        raise ValueError(f"Malformed HTML marked section or markup: {exc}") from exc

    title = parser.titles[0] if parser.titles else ""
    meta_description = parser.meta_descriptions[0] if parser.meta_descriptions else ""
    canonical = parser.canonicals[0] if parser.canonicals else ""

    valid_json_ld = 0
    invalid_json_ld = 0
    for block in parser.json_ld_blocks:
        raw_json = block.strip().lstrip("\ufeff")
        try:
            parsed_ld = decode_json(raw_json, source="json-ld")
            if isinstance(parsed_ld, (dict, list)):
                valid_json_ld += 1
            else:
                invalid_json_ld += 1
        except (ValueError, RecursionError):
            invalid_json_ld += 1

    issues: list[str] = []
    if not title:
        issues.append("Missing or empty <title>")

    expected_title_match: bool | None = None
    expected_exact_clean = _clean_ws(expected_title) if expected_title else ""
    expected_sub_clean = _clean_ws(expected_title_substring) if expected_title_substring else ""
    if expected_exact_clean or expected_sub_clean:
        checks: list[bool] = []
        if expected_exact_clean:
            exact_ok = bool(title) and title.casefold() == expected_exact_clean.casefold()
            checks.append(exact_ok)
            if not exact_ok:
                issues.append(
                    f"Title does not match expected title {expected_exact_clean!r} (got {title!r})"
                )
        if expected_sub_clean:
            sub_ok = bool(title) and expected_sub_clean.casefold() in title.casefold()
            checks.append(sub_ok)
            if not sub_ok:
                issues.append(
                    f"Title does not contain expected substring {expected_sub_clean!r} (got {title!r})"
                )
        expected_title_match = all(checks)

    if not meta_description:
        issues.append("Missing or empty <meta name='description'>")

    if not canonical:
        issues.append("Missing <link rel='canonical'>")

    if invalid_json_ld > 0:
        issues.append(f"Invalid JSON-LD block(s): {invalid_json_ld}")

    return {
        "ok": len(issues) == 0,
        "title": title,
        "has_title": bool(title),
        "expected_title_match": expected_title_match,
        "meta_description": meta_description,
        "has_meta_description": bool(meta_description),
        "canonical": canonical,
        "has_canonical": bool(canonical),
        "json_ld_count": len(parser.json_ld_blocks),
        "valid_json_ld": valid_json_ld,
        "invalid_json_ld": invalid_json_ld,
        "issues": issues,
    }


def _normalize_private_url(value: str) -> str:
    """Validate and normalize an HTTP(S) URL when ``allow_private=True``."""
    require(
        type(value) is str and not _INVALID_URL_CHARS_RE.search(value),
        "invalid URL characters",
    )
    cleaned = urldefrag(value)[0]
    u = urlsplit(cleaned)
    require(
        u.scheme in ("http", "https")
        and bool(u.hostname)
        and "@" not in u.netloc
        and u.username is None
        and not u.netloc.endswith(":")
        and u.port != 0,
        "expected HTTP(S) URL without credentials",
    )
    host = u.hostname
    assert host is not None
    if ":" in host:
        netloc = f"[{host}]"
    else:
        netloc = host.encode("idna").decode()
    if u.port is not None and u.port != (443 if u.scheme == "https" else 80):
        netloc += f":{u.port}"
    return urlunsplit(
        (
            u.scheme,
            netloc,
            quote(u.path or "/", safe="/%:@!$&'()*+,;=-._~"),
            quote(u.query, safe="/?:@!$&'()*+,;=%-._~"),
            "",
        )
    )


def _fetch_allow_private(url: str, *, timeout: float = DEFAULT_TIMEOUT) -> network.Response:
    """Bounded HTTP(S) fetch permitting private/loopback hosts when explicitly opted in."""
    result = network.Response(url)
    visited: set[str] = set()
    deadline = time.monotonic() + timeout
    try:
        for _ in range(network.MAX_REDIRECTS + 1):
            left = network.remaining_time(deadline)
            assert left is not None
            current_url = _normalize_private_url(result.url)
            result.url = current_url
            if current_url in visited:
                raise ValueError("Redirect cycle")
            visited.add(current_url)

            parsed = urlsplit(current_url)
            secure = parsed.scheme == "https"
            port = parsed.port or (443 if secure else 80)
            host = parsed.hostname
            assert host is not None
            path = parsed.path + ("?" + parsed.query if parsed.query else "")

            active_sockets: list[socket.socket] = []
            expired = threading.Event()

            def abort_active() -> None:
                expired.set()
                for sock in list(active_sockets):
                    try:
                        sock.close()
                    except OSError:
                        pass

            timer = threading.Timer(left, abort_active)
            timer.daemon = True
            timer.start()
            conn: http.client.HTTPConnection | None = None
            try:
                effective = min(timeout, left)
                cls = http.client.HTTPSConnection if secure else http.client.HTTPConnection
                conn = cls(host, port, timeout=effective)

                def _connect_tracked(
                    address: tuple[str, int],
                    conn_timeout: float | None = None,
                    source_address: tuple[str, int] | None = None,
                ) -> socket.socket:
                    step_left = network.remaining_time(deadline)
                    step_timeout = min(timeout, step_left) if step_left is not None else conn_timeout
                    sock = socket.create_connection(address, step_timeout, source_address)
                    active_sockets.append(sock)
                    return sock

                conn._create_connection = _connect_tracked  # type: ignore[attr-defined]

                def bounded_response(sock: socket.socket, *args: Any, **kwargs: Any) -> http.client.HTTPResponse:
                    return http.client.HTTPResponse(
                        network._DeadlineSocketView(sock, deadline), *args, **kwargs
                    )

                conn.response_class = bounded_response  # type: ignore[assignment]
                conn.request(
                    "GET",
                    path,
                    headers={
                        "User-Agent": f"parapro-aeo-kit/{__version__}",
                        "Accept-Encoding": "identity",
                    },
                )
                network.remaining_time(deadline)
                with conn.getresponse() as response:
                    network.remaining_time(deadline)
                    headers = response.headers
                    status = response.getcode()
                    location = headers.get("Location")
                    result.hops.append(
                        {
                            "url": current_url,
                            "status": status,
                            "location": location,
                            "content_type": headers.get("Content-Type"),
                        }
                    )
                    if status in (301, 302, 303, 307, 308) and location:
                        target = _normalize_private_url(urljoin(current_url, location.strip()))
                        if current_url.startswith("https:") and not target.startswith("https:"):
                            raise ValueError("Insecure redirect")
                        result.url = target
                        continue
                    if status != 200:
                        return result
                    raw = network.bounded_body(response, MAX_BYTES, deadline=deadline)
                    encoding = headers.get("Content-Encoding", "identity").strip().lower()
                    if encoding == "gzip":
                        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
                            raw = stream.read(MAX_BYTES + 1)
                        if len(raw) > MAX_BYTES:
                            raise ValueError("Expanded response exceeds size limit")
                    elif encoding != "identity":
                        raise ValueError("Unsupported content encoding")
                    result.sha256 = hashlib.sha256(raw).hexdigest()
                    charset = headers.get_content_charset() or "utf-8-sig"
                    if codecs.lookup(charset).name not in network.ALLOWED_CHARSETS:
                        raise ValueError(f"Unsupported response charset: {charset}")
                    result.body = raw.decode(charset, errors="replace").removeprefix("\ufeff")
                    return result
            except OSError as exc:
                if expired.is_set():
                    raise TimeoutError("HTTP request deadline exceeded") from exc
                raise
            finally:
                timer.cancel()
                if conn is not None:
                    conn.close()
                for sock in list(active_sockets):
                    try:
                        sock.close()
                    except OSError:
                        pass
        raise ValueError("Too many redirects")
    except (
        OSError,
        zlib.error,
        http.client.HTTPException,
        ValueError,
        LookupError,
        EOFError,
        OverflowError,
    ) as exc:
        result.error = f"{type(exc).__name__}: {exc}"
        return result


def check_live_url(
    url: str,
    *,
    expected_title: str | None = None,
    expected_title_substring: str | None = None,
    dry_run: bool = False,
    allow_private: bool = False,
    timeout: float = DEFAULT_TIMEOUT,
) -> Report:
    """Fetch a watched URL via SSRF-safe transport and inspect its live HTML."""
    _require_bool(dry_run, "dry_run")
    _require_bool(allow_private, "allow_private")
    timeout_val = _require_finite_float(timeout, "timeout", greater_than=0.0)
    if expected_title is not None:
        require(
            isinstance(expected_title, str),
            "expected_title must be a string or None",
        )
    if expected_title_substring is not None:
        require(
            isinstance(expected_title_substring, str),
            "expected_title_substring must be a string or None",
        )

    if dry_run:
        return {"skipped": True, "reason": "dry-run"}

    if not isinstance(url, str) or not url.strip():
        return {
            "ok": False,
            "url": url,
            "final_url": None,
            "status": None,
            "error": "Missing or invalid URL",
            "issues": ["Missing or invalid URL"],
        }

    resp = (
        _fetch_allow_private(url, timeout=timeout_val)
        if allow_private
        else network.fetch(url, timeout=timeout_val)
    )
    if resp.error:
        return {
            "ok": False,
            "url": url,
            "final_url": resp.url,
            "status": resp.status,
            "error": resp.error,
            "issues": [f"Live fetch failed: {resp.error}"],
        }
    if resp.status != 200:
        return {
            "ok": False,
            "url": url,
            "final_url": resp.url,
            "status": resp.status,
            "error": f"HTTP {resp.status}",
            "issues": [f"Unexpected HTTP status {resp.status}"],
        }

    try:
        html_report = inspect_html(
            resp.body,
            expected_title=expected_title,
            expected_title_substring=expected_title_substring,
        )
    except ValueError as exc:
        return {
            "ok": False,
            "url": url,
            "final_url": resp.url,
            "status": resp.status,
            "sha256": resp.sha256 or None,
            "error": str(exc),
            "issues": [str(exc)],
        }

    return {
        "ok": html_report["ok"],
        "url": url,
        "final_url": resp.url,
        "status": resp.status,
        "sha256": resp.sha256 or None,
        "error": None,
        **html_report,
    }


def evaluate_regression(
    baseline_clicks: int | None,
    current_clicks: int | None,
    baseline_impressions: int | None,
    current_impressions: int | None,
    *,
    drop_threshold_pct: float = DEFAULT_DROP_THRESHOLD_PCT,
    min_baseline_clicks: int = DEFAULT_MIN_BASELINE_CLICKS,
    min_baseline_impressions: int = DEFAULT_MIN_BASELINE_IMPRESSIONS,
    window_complete: bool | None = None,
    current_window_days: int | None = None,
    required_window_days: int = DEFAULT_WINDOW_DAYS,
    shipped_at: str | date | None = None,
    published_at: str | date | None = None,
    published_date: str | date | None = None,
    as_of: str | date | None = None,
    gsc_lag_days: int = DEFAULT_GSC_LAG_DAYS,
) -> Report:
    """Evaluate post-publish traffic regression with 3-day GSC lag and zero silent zeroes."""
    threshold = _require_finite_float(
        drop_threshold_pct, "drop_threshold_pct", greater_than=0.0, max_value=100.0
    )
    min_clicks = _require_int(
        min_baseline_clicks, "min_baseline_clicks", minimum=0, maximum=_MAX_SAFE_COUNT
    )
    min_impr = _require_int(
        min_baseline_impressions, "min_baseline_impressions", minimum=0, maximum=_MAX_SAFE_COUNT
    )
    req_days = _require_int(
        required_window_days, "required_window_days", minimum=1, maximum=_MAX_WINDOW_DAYS
    )
    lag_days = _require_int(
        gsc_lag_days, "gsc_lag_days", minimum=0, maximum=_MAX_GSC_LAG_DAYS
    )

    if window_complete is not None:
        _require_bool(window_complete, "window_complete")
    cur_days = _require_optional_int(
        current_window_days, "current_window_days", minimum=0, maximum=_MAX_WINDOW_DAYS
    )

    shipped_date = _resolve_publish_date_values(
        (
            ("shipped_at", shipped_at),
            ("published_at", published_at),
            ("published_date", published_date),
        )
    )
    as_of_date = _parse_iso_date(as_of, "as_of")
    if shipped_date is not None and as_of_date is None:
        as_of_date = date.today()

    # Always validate non-None counts strictly so invalid inputs never slip past waiting_for_data.
    b_clicks = _require_optional_int(
        baseline_clicks, "baseline_clicks", minimum=0, maximum=_MAX_SAFE_COUNT
    )
    c_clicks = _require_optional_int(
        current_clicks, "current_clicks", minimum=0, maximum=_MAX_SAFE_COUNT
    )
    b_impr = _require_optional_int(
        baseline_impressions, "baseline_impressions", minimum=0, maximum=_MAX_SAFE_COUNT
    )
    c_impr = _require_optional_int(
        current_impressions, "current_impressions", minimum=0, maximum=_MAX_SAFE_COUNT
    )

    finalized_days: int | None = None
    if shipped_date is not None and as_of_date is not None:
        try:
            cutoff_date = as_of_date - timedelta(days=lag_days)
            finalized_days = (cutoff_date - shipped_date).days
        except OverflowError as exc:
            raise ValueError(
                f"Date arithmetic overflow for as_of={as_of_date.isoformat()} and shipped_at={shipped_date.isoformat()}"
            ) from exc

    wait_reasons: list[str] = []
    if window_complete is False:
        wait_reasons.append("window_complete is False")
    if cur_days is not None and cur_days < req_days:
        wait_reasons.append(f"current_window_days ({cur_days}) < required_window_days ({req_days})")
    if finalized_days is not None and finalized_days < req_days:
        wait_reasons.append(
            f"only {max(0, finalized_days)}/{req_days} finalized days after {lag_days}-day GSC lag"
        )
    if shipped_date is None and window_complete is None:
        wait_reasons.append(
            "missing publish date (shipped_at/published_at/published_date) and window_complete is not explicitly True"
        )

    if wait_reasons:
        return {
            "status": "waiting_for_data",
            "anomaly": False,
            "recommendation": "waiting_for_data",
            "alerts": [],
            "reason": "; ".join(wait_reasons),
            "clicks_delta_pct": None,
            "impressions_delta_pct": None,
            "baseline_clicks": b_clicks,
            "current_clicks": c_clicks,
            "baseline_impressions": b_impr,
            "current_impressions": c_impr,
            "window_complete": False,
            "required_window_days": req_days,
            "current_window_days": cur_days,
            "gsc_lag_days": lag_days,
            "finalized_days": finalized_days,
        }

    missing_fields = [
        name
        for name, val in (
            ("baseline_clicks", b_clicks),
            ("current_clicks", c_clicks),
            ("baseline_impressions", b_impr),
            ("current_impressions", c_impr),
        )
        if val is None
    ]
    if missing_fields:
        raise ValueError(
            f"Missing required traffic metric(s) on complete window: {', '.join(missing_fields)}"
        )

    assert b_clicks is not None and c_clicks is not None
    assert b_impr is not None and c_impr is not None

    threshold_dec = Decimal(str(threshold))
    alerts: list[str] = []

    clicks_delta_pct: float | None = None
    if b_clicks > 0:
        try:
            raw_clicks_delta = float(
                (Decimal(c_clicks) - Decimal(b_clicks)) * Decimal(100) / Decimal(b_clicks)
            )
        except (OverflowError, InvalidOperation) as exc:
            raise ValueError("clicks_delta_pct overflowed finite numeric bounds") from exc
        require(math.isfinite(raw_clicks_delta), "clicks_delta_pct must be finite")
        clicks_delta_pct = round(raw_clicks_delta, 1)
        if b_clicks >= min_clicks and (
            (Decimal(c_clicks) - Decimal(b_clicks)) * Decimal(100)
            <= -threshold_dec * Decimal(b_clicks)
        ):
            alerts.append(f"clicks dropped {clicks_delta_pct:.1f}% ({b_clicks} -> {c_clicks})")

    impressions_delta_pct: float | None = None
    if b_impr > 0:
        try:
            raw_impr_delta = float(
                (Decimal(c_impr) - Decimal(b_impr)) * Decimal(100) / Decimal(b_impr)
            )
        except (OverflowError, InvalidOperation) as exc:
            raise ValueError("impressions_delta_pct overflowed finite numeric bounds") from exc
        require(math.isfinite(raw_impr_delta), "impressions_delta_pct must be finite")
        impressions_delta_pct = round(raw_impr_delta, 1)
        if b_impr >= min_impr and (
            (Decimal(c_impr) - Decimal(b_impr)) * Decimal(100)
            <= -threshold_dec * Decimal(b_impr)
        ):
            alerts.append(
                f"impressions dropped {impressions_delta_pct:.1f}% ({b_impr} -> {c_impr})"
            )

    if alerts:
        return {
            "status": "anomaly",
            "anomaly": True,
            "recommendation": "alert_owner_for_rollback",
            "alerts": alerts,
            "clicks_delta_pct": clicks_delta_pct,
            "impressions_delta_pct": impressions_delta_pct,
            "baseline_clicks": b_clicks,
            "current_clicks": c_clicks,
            "baseline_impressions": b_impr,
            "current_impressions": c_impr,
            "window_complete": True,
            "required_window_days": req_days,
            "current_window_days": cur_days,
            "gsc_lag_days": lag_days,
            "finalized_days": finalized_days,
        }

    return {
        "status": "ok",
        "anomaly": False,
        "recommendation": "keep_monitoring",
        "alerts": [],
        "clicks_delta_pct": clicks_delta_pct,
        "impressions_delta_pct": impressions_delta_pct,
        "baseline_clicks": b_clicks,
        "current_clicks": c_clicks,
        "baseline_impressions": b_impr,
        "current_impressions": c_impr,
        "window_complete": True,
        "required_window_days": req_days,
        "current_window_days": cur_days,
        "gsc_lag_days": lag_days,
        "finalized_days": finalized_days,
    }


def _extract_fetch_error(
    item: dict[str, Any],
    *,
    ok_keys: tuple[str, ...],
    error_keys: tuple[str, ...],
) -> str | None:
    for key in error_keys:
        if key in item and item[key] is not None:
            val = item[key]
            if val is False:
                continue
            if val is True:
                return f"{key} is True"
            if not isinstance(val, str):
                return f"{key} must be a string, got {type(val).__name__}"
            if val.strip():
                return val.strip()
    for key in ok_keys:
        if key in item and item[key] is not None:
            val = item[key]
            if not isinstance(val, bool):
                return f"{key} must be a boolean, got {type(val).__name__}"
            if val is False:
                return f"{key} is False"
    return None


def _data_error_result(message: str) -> Report:
    return {
        "status": "data_error",
        "anomaly": False,
        "recommendation": "investigate_data_source",
        "error": message,
        "alerts": [],
    }


def _rewrite_ai_error_message(message: str) -> str:
    rewritten = message
    for src, dst in _AI_FIELD_RENAME_MAP:
        rewritten = rewritten.replace(src, dst)
    return rewritten


def _traffic_check(
    item: dict[str, Any],
    *,
    as_of: date,
    drop_threshold_pct: float,
    window_days: int,
    gsc_lag_days: int,
    min_baseline_clicks: int,
    min_baseline_impressions: int,
) -> Report:
    err = _extract_fetch_error(
        item,
        ok_keys=("traffic_ok", "gsc_ok"),
        error_keys=("gsc_error", "traffic_error"),
    )
    if err is not None:
        return _data_error_result(err)

    try:
        shipped_dt = _resolve_publish_date(item)
        return evaluate_regression(
            baseline_clicks=_pick_metric_alias(item, "baseline_clicks_7d", "baseline_clicks"),
            current_clicks=_pick_metric_alias(item, "current_clicks_7d", "current_clicks"),
            baseline_impressions=_pick_metric_alias(
                item, "baseline_impr_7d", "baseline_impressions_7d", "baseline_impressions"
            ),
            current_impressions=_pick_metric_alias(
                item, "current_impr_7d", "current_impressions_7d", "current_impressions"
            ),
            drop_threshold_pct=drop_threshold_pct,
            min_baseline_clicks=min_baseline_clicks,
            min_baseline_impressions=min_baseline_impressions,
            window_complete=item.get("window_complete"),
            current_window_days=item.get("current_window_days"),
            required_window_days=window_days,
            shipped_at=shipped_dt,
            as_of=as_of,
            gsc_lag_days=gsc_lag_days,
        )
    except ValueError as exc:
        return _data_error_result(str(exc))


def _ai_traffic_check(
    item: dict[str, Any],
    *,
    as_of: date,
    drop_threshold_pct: float,
    window_days: int,
    gsc_lag_days: int,
    min_baseline_clicks: int,
    min_baseline_impressions: int,
) -> Report:
    """Evaluate separate GSC ``scope=generativeAi`` traffic regression for one watch item."""
    err = _extract_fetch_error(
        item,
        ok_keys=("ai_traffic_ok", "ai_gsc_ok"),
        error_keys=("ai_gsc_error", "ai_traffic_error"),
    )
    if err is not None:
        return _data_error_result(err)

    try:
        b_ai_clicks = _pick_metric_alias(item, "baseline_ai_clicks_7d", "baseline_ai_clicks")
        c_ai_clicks = _pick_metric_alias(item, "current_ai_clicks_7d", "current_ai_clicks")
        b_ai_impr = _pick_metric_alias(
            item, "baseline_ai_impr_7d", "baseline_ai_impressions_7d", "baseline_ai_impressions"
        )
        c_ai_impr = _pick_metric_alias(
            item, "current_ai_impr_7d", "current_ai_impressions_7d", "current_ai_impressions"
        )
    except ValueError as exc:
        return _data_error_result(str(exc))

    has_ai_counts = any(
        val is not None for val in (b_ai_clicks, c_ai_clicks, b_ai_impr, c_ai_impr)
    )
    if not has_ai_counts:
        return {"status": "not_tracked"}

    ai_window_complete = (
        item["ai_window_complete"]
        if "ai_window_complete" in item
        else item.get("window_complete")
    )
    ai_current_window_days = (
        item["ai_current_window_days"]
        if "ai_current_window_days" in item
        else item.get("current_window_days")
    )

    try:
        shipped_dt = _resolve_publish_date(item)
        res = evaluate_regression(
            baseline_clicks=b_ai_clicks,
            current_clicks=c_ai_clicks,
            baseline_impressions=b_ai_impr,
            current_impressions=c_ai_impr,
            drop_threshold_pct=drop_threshold_pct,
            min_baseline_clicks=min_baseline_clicks,
            min_baseline_impressions=min_baseline_impressions,
            window_complete=ai_window_complete,
            current_window_days=ai_current_window_days,
            required_window_days=window_days,
            shipped_at=shipped_dt,
            as_of=as_of,
            gsc_lag_days=gsc_lag_days,
        )
    except ValueError as exc:
        return _data_error_result(_rewrite_ai_error_message(str(exc)))

    if res.get("alerts"):
        res["alerts"] = [f"AI {alert}" for alert in res["alerts"]]
    return res


def evaluate_watch_batch(
    items: list[dict[str, Any]],
    *,
    as_of: str | date | None = None,
    drop_threshold_pct: float = DEFAULT_DROP_THRESHOLD_PCT,
    window_days: int = DEFAULT_WINDOW_DAYS,
    gsc_lag_days: int = DEFAULT_GSC_LAG_DAYS,
    min_baseline_clicks: int = DEFAULT_MIN_BASELINE_CLICKS,
    min_baseline_impressions: int = DEFAULT_MIN_BASELINE_IMPRESSIONS,
    dry_run: bool = False,
    allow_private: bool = False,
    timeout: float = DEFAULT_TIMEOUT,
) -> Report:
    """Evaluate a batch of post-publish watch items and aggregate guardrail verdicts."""
    require(isinstance(items, list), "items must be a list of watch objects")
    as_of_date = _parse_iso_date(as_of, "as_of") or date.today()
    threshold = _require_finite_float(
        drop_threshold_pct, "drop_threshold_pct", greater_than=0.0, max_value=100.0
    )
    req_days = _require_int(window_days, "window_days", minimum=1, maximum=_MAX_WINDOW_DAYS)
    lag_days = _require_int(gsc_lag_days, "gsc_lag_days", minimum=0, maximum=_MAX_GSC_LAG_DAYS)
    min_clicks = _require_int(
        min_baseline_clicks, "min_baseline_clicks", minimum=0, maximum=_MAX_SAFE_COUNT
    )
    min_impr = _require_int(
        min_baseline_impressions, "min_baseline_impressions", minimum=0, maximum=_MAX_SAFE_COUNT
    )
    _require_bool(dry_run, "dry_run")
    _require_bool(allow_private, "allow_private")
    timeout_val = _require_finite_float(timeout, "timeout", greater_than=0.0)

    results: list[Report] = []
    ok_count = 0
    waiting_count = 0
    anomaly_count = 0
    data_error_count = 0
    live_issue_count = 0
    ai_anomaly_count = 0
    ai_data_error_count = 0

    # Validate all item shapes and keys upfront before any live network I/O.
    for idx, item in enumerate(items):
        require(isinstance(item, dict), f"watch item at index {idx} must be an object")
        unknown_keys = sorted(
            str(k) for k in item if not isinstance(k, str) or k not in _ALLOWED_WATCH_ITEM_KEYS
        )
        if unknown_keys:
            raise ValueError(
                f"Unexpected watch item field(s) at index {idx}: {', '.join(unknown_keys)}"
            )

    for idx, item in enumerate(items):
        url = item.get("url")
        expected_title = item.get("expected_title")
        if expected_title is not None:
            require(
                isinstance(expected_title, str),
                f"watch item at index {idx} expected_title must be a string",
            )
        expected_title_substring = item.get("expected_title_substring")
        if expected_title_substring is not None:
            require(
                isinstance(expected_title_substring, str),
                f"watch item at index {idx} expected_title_substring must be a string",
            )

        days_since_ship: int | None = None
        within_watch_horizon: bool | None = None
        shipped_at_out: Any = None
        try:
            shipped_dt = _resolve_publish_date(item)
            if shipped_dt is not None:
                shipped_at_out = shipped_dt.isoformat()
                days_since_ship = (as_of_date - shipped_dt).days
                within_watch_horizon = 0 <= days_since_ship <= DEFAULT_WATCH_HORIZON_DAYS
        except (ValueError, OverflowError):
            days_since_ship = None
            within_watch_horizon = None
            shipped_at_out = next(
                (item.get(k) for k in _PUBLISH_DATE_KEYS if item.get(k) is not None),
                None,
            )

        live_check = check_live_url(
            url,
            expected_title=expected_title,
            expected_title_substring=expected_title_substring,
            dry_run=dry_run,
            allow_private=allow_private,
            timeout=timeout_val,
        )
        traffic_check = _traffic_check(
            item,
            as_of=as_of_date,
            drop_threshold_pct=threshold,
            window_days=req_days,
            gsc_lag_days=lag_days,
            min_baseline_clicks=min_clicks,
            min_baseline_impressions=min_impr,
        )
        ai_traffic_check = _ai_traffic_check(
            item,
            as_of=as_of_date,
            drop_threshold_pct=threshold,
            window_days=req_days,
            gsc_lag_days=lag_days,
            min_baseline_clicks=min_clicks,
            min_baseline_impressions=min_impr,
        )

        live_failed = not live_check.get("skipped", False) and not live_check.get("ok", False)
        t_status = traffic_check["status"]
        ai_status = ai_traffic_check["status"]

        has_anomaly = t_status == "anomaly" or ai_status == "anomaly"
        has_data_error = t_status == "data_error" or ai_status == "data_error"
        is_waiting = (
            not live_failed
            and not has_anomaly
            and not has_data_error
            and (t_status == "waiting_for_data" or ai_status == "waiting_for_data")
        )
        item_ok = not live_failed and not has_anomaly and not has_data_error

        if live_failed:
            live_issue_count += 1
        if has_anomaly:
            anomaly_count += 1
        if ai_status == "anomaly":
            ai_anomaly_count += 1
        if has_data_error:
            data_error_count += 1
        if ai_status == "data_error":
            ai_data_error_count += 1

        if has_anomaly:
            item_status = "anomaly"
            recommendation = "alert_owner_for_rollback"
        elif live_failed:
            item_status = "live_issue"
            recommendation = "fix_live_page"
        elif has_data_error:
            item_status = "data_error"
            recommendation = "investigate_data_source"
        elif is_waiting:
            item_status = "waiting_for_data"
            recommendation = "waiting_for_data"
            waiting_count += 1
        else:
            item_status = "ok"
            recommendation = "keep_monitoring"
            ok_count += 1

        combined_alerts = [
            *(traffic_check.get("alerts") or []),
            *(ai_traffic_check.get("alerts") or []),
        ]

        results.append(
            {
                "url": url,
                "shipped_at": shipped_at_out,
                "days_since_ship": days_since_ship,
                "within_watch_horizon": within_watch_horizon,
                "ok": item_ok,
                "status": item_status,
                "recommendation": recommendation,
                "alerts": combined_alerts,
                "live_check": live_check,
                "traffic_check": traffic_check,
                "ai_traffic_check": ai_traffic_check,
            }
        )

    overall_ok = (
        live_issue_count == 0
        and anomaly_count == 0
        and data_error_count == 0
        and ai_anomaly_count == 0
        and ai_data_error_count == 0
    )

    return {
        "ok": overall_ok,
        "as_of": as_of_date.isoformat(),
        "drop_threshold_pct": threshold,
        "window_days": req_days,
        "gsc_lag_days": lag_days,
        "dry_run": dry_run,
        "total": len(results),
        "ok_count": ok_count,
        "waiting_count": waiting_count,
        "anomaly_count": anomaly_count,
        "data_error_count": data_error_count,
        "live_issue_count": live_issue_count,
        "ai_anomaly_count": ai_anomaly_count,
        "ai_data_error_count": ai_data_error_count,
        "items": results,
    }


def render_watch_markdown(report: Report) -> str:
    lines = [
        "# 14-Day Post-Publish Watch Guardrail",
        "",
        f"- Status: **{'PASS' if report['ok'] else 'ALERT'}**",
        f"- As of: `{report['as_of']}` (window: {report['window_days']}d, GSC lag: {report['gsc_lag_days']}d, drop threshold: -{report['drop_threshold_pct']}%)",
        f"- Mode: `{'dry-run' if report['dry_run'] else 'live'}`",
        (
            f"- Summary: total={report['total']} | ok={report['ok_count']} | "
            f"waiting={report['waiting_count']} | anomalies={report['anomaly_count']} "
            f"(AI={report['ai_anomaly_count']}) | data_errors={report['data_error_count']} "
            f"(AI={report['ai_data_error_count']}) | live_issues={report['live_issue_count']}"
        ),
        "",
    ]
    if report["items"]:
        lines.extend(
            [
                "| URL | Status | Live | Traffic | AI Traffic | Recommendation | Notes |",
                "| --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for row in report["items"]:
            live = row["live_check"]
            live_str = "skipped" if live.get("skipped") else ("ok" if live.get("ok") else "issue")
            notes: list[str] = []
            if not live.get("skipped") and live.get("issues"):
                notes.extend(live["issues"])
            notes.extend(row.get("alerts") or [])
            if row["traffic_check"].get("error"):
                notes.append(f"traffic: {row['traffic_check']['error']}")
            if row["ai_traffic_check"].get("error"):
                notes.append(f"ai: {row['ai_traffic_check']['error']}")
            lines.append(
                f"| {md(row.get('url') or '-')} | {md(row['status'])} | {md(live_str)} | "
                f"{md(row['traffic_check']['status'])} | {md(row['ai_traffic_check']['status'])} | "
                f"{md(row['recommendation'])} | {md('; '.join(notes) if notes else '-')} |"
            )
    else:
        lines.append("No watch items configured.")
    return "\n".join(lines) + "\n"


def _load_watch_items(path: Path) -> list[dict[str, Any]]:
    payload = read_json(path)
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("items", "pages", "watch", "urls"):
            if key in payload:
                require(isinstance(payload[key], list), f"baseline {key!r} must be a list")
                return payload[key]
    raise ValueError("Baseline JSON must be a list of watch items or an object containing 'items'")


def configure(parser: Any) -> None:
    parser.add_argument(
        "--baseline",
        type=Path,
        required=True,
        help="Path to JSON baseline file containing watched pages and GSC/AI traffic metrics",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Skip live HTTP fetches and evaluate traffic/AI regression windows offline",
    )
    parser.add_argument(
        "--as-of",
        type=str,
        default=None,
        help="Reference ISO date (YYYY-MM-DD) for 3-day GSC lag calculation (default: today)",
    )
    parser.add_argument(
        "--drop-threshold",
        type=float,
        default=DEFAULT_DROP_THRESHOLD_PCT,
        help=f"Percentage drop threshold triggering rollback alert (default: {DEFAULT_DROP_THRESHOLD_PCT})",
    )
    parser.add_argument(
        "--window-days",
        type=int,
        default=DEFAULT_WINDOW_DAYS,
        help=f"Required finalized post-publish window in days (default: {DEFAULT_WINDOW_DAYS})",
    )
    parser.add_argument(
        "--gsc-lag-days",
        type=int,
        default=DEFAULT_GSC_LAG_DAYS,
        help=f"GSC reporting lag in days before data is finalized (default: {DEFAULT_GSC_LAG_DAYS})",
    )
    parser.add_argument(
        "--min-baseline-clicks",
        type=int,
        default=DEFAULT_MIN_BASELINE_CLICKS,
        help=f"Minimum baseline clicks before click-drop alerts fire (default: {DEFAULT_MIN_BASELINE_CLICKS})",
    )
    parser.add_argument(
        "--min-baseline-impressions",
        type=int,
        default=DEFAULT_MIN_BASELINE_IMPRESSIONS,
        help=f"Minimum baseline impressions before impression-drop alerts fire (default: {DEFAULT_MIN_BASELINE_IMPRESSIONS})",
    )
    parser.add_argument(
        "--allow-private",
        action="store_true",
        help="Allow live fetches to private/loopback addresses (default: blocked for SSRF safety)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help=f"Per-URL live HTTP timeout in seconds (default: {DEFAULT_TIMEOUT})",
    )
    parser.add_argument(
        "--json",
        dest="json_stdout",
        action="store_true",
        help="Print JSON report to stdout",
    )
    report_options(parser)


def add_subparser(subparsers: Any) -> Any:
    """Register the ``watch`` subcommand on an argparse subparsers group."""
    parser = subparsers.add_parser(
        "watch",
        help="Run 14-day post-publish live HTML, GSC, and generativeAi regression watch",
        description="Run 14-day post-publish live HTML, GSC, and generativeAi regression watch.",
    )
    configure(parser)
    parser.set_defaults(handler=cmd_watch, func=cmd_watch)
    return parser


def cmd_watch(args: Any) -> int:
    """Execute the ``geo-seo watch`` subcommand."""
    items = _load_watch_items(args.baseline)
    report = evaluate_watch_batch(
        items,
        as_of=args.as_of,
        drop_threshold_pct=args.drop_threshold,
        window_days=args.window_days,
        gsc_lag_days=args.gsc_lag_days,
        min_baseline_clicks=getattr(args, "min_baseline_clicks", DEFAULT_MIN_BASELINE_CLICKS),
        min_baseline_impressions=getattr(
            args, "min_baseline_impressions", DEFAULT_MIN_BASELINE_IMPRESSIONS
        ),
        dry_run=bool(args.dry_run),
        allow_private=bool(getattr(args, "allow_private", False)),
        timeout=float(getattr(args, "timeout", DEFAULT_TIMEOUT)),
    )
    markdown = render_watch_markdown(report)
    has_file_outputs = bool(getattr(args, "json_out", None) or getattr(args, "md_out", None))
    if has_file_outputs:
        emit(args, report, markdown, inputs=(args.baseline,))
        if getattr(args, "json_stdout", False):
            print(pretty(report), end="")
    elif getattr(args, "json_stdout", False):
        print(json.dumps(report, indent=2, allow_nan=False))
    else:
        print(markdown, end="")
    return 0 if report["ok"] else 1


run = cmd_watch
