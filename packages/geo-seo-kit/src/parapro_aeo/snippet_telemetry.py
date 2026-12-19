"""Generate a consent-gated landing snippet and sanitize incoming telemetry."""

from __future__ import annotations

import argparse
from functools import lru_cache
import json
from pathlib import Path
import re
from typing import Any
import unicodedata
from urllib.parse import unquote, urlsplit

from .common import publish, validate_no_linked_ancestors


TELEMETRY_PAYLOAD_SCHEMA = "geo-seo-kit.passage-telemetry.v1"
ALLOWED_REFERRER_HOSTS: tuple[str, ...] = (
    "chatgpt.com",
    "chat.openai.com",
    "perplexity.ai",
    "claude.ai",
    "gemini.google.com",
    "copilot.microsoft.com",
    "grok.com",
    "x.ai",
    "google.com",
    "bing.com",
    "duckduckgo.com",
)
ALLOWED_AI_ENGINES: tuple[str, ...] = (
    "chatgpt",
    "perplexity",
    "claude",
    "gemini",
    "copilot",
    "grok",
    "meta_ai",
    "deepseek",
    "google_ai",
    "google_search_or_aio",
    "bing_search",
    "duckduckgo_search",
)
ALLOWED_TELEMETRY_KEYS: frozenset[str] = frozenset(
    {
        "schema",
        "telemetry_mode",
        "capture_text_fragment_opt_in",
        "browser_exposed_nav_directive",
        "text_fragment",
        "fallback_used",
        "path",
        "hash_anchor",
        "referrer_host",
        "ai_engine",
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "visible_heading_count",
        "visible_heading_ids",
        "consent_granted",
        "beacon_sent",
        "beacon_blocked_reason",
    }
)
ALLOWED_TELEMETRY_MODES: frozenset[str] = frozenset(
    {
        "fallback_opt_in_disabled",
        "text_fragment_opt_in",
        "fallback_stripped_or_absent",
    }
)
ALLOWED_BEACON_BLOCKED_REASONS: frozenset[str] = frozenset(
    {
        "cross_origin_refused",
        "send_failed",
        "fetch_unavailable",
    }
)


@lru_cache(maxsize=1)
def _decimal_zeroes() -> tuple[int, ...]:
    """Build the JS decimal-digit table only when generating a snippet."""
    return tuple(cp for cp in range(0x0660, 0x110000) if unicodedata.decimal(chr(cp), -1) == 0)


# Multi-pass scrubber patterns (mirrored 1:1 in JS snippet and Python telemetry sanitizer)
_INVISIBLE_RE = re.compile(
    r"[\u00AD\u034F\u061C\u115F\u1160\u17B4\u17B5\u180E\u200B-\u200F\u202A-\u202E\u2060-\u206F\uFEFF\uFFA0]"
)
_UNICODE_DASH_RE = re.compile(r"[\u2010-\u2015\u2212\uFE58\uFE63\uFF0D]")
_EMAIL_STRICT_RE = re.compile(r"(?:mailto:)?[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", re.IGNORECASE)
_EMAIL_LOOSE_RE = re.compile(r"[A-Za-z0-9._%+-]*@[A-Za-z0-9._%+-]*")
_UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
# Universal non-alphanumeric separator rules:
# Kills [], {}, <>, !, ~, and EVERY Unicode punctuation separator permanently!
_SSN_RE = re.compile(r"(?<![0-9])[0-9]{3}[^A-Za-z0-9]+[0-9]{2}[^A-Za-z0-9]+[0-9]{4}(?![0-9])")
_PHONE_PAREN_RE = re.compile(
    r"(?<![0-9])(?:\+?1[^A-Za-z0-9]*)?\([0-9]{3}\)[^A-Za-z0-9]*[0-9]{3}[^A-Za-z0-9]*[0-9]{4}(?![0-9])"
)
_PHONE_NA_RE = re.compile(
    r"(?<![0-9])(?:\+?1[^A-Za-z0-9]+)?[0-9]{3}[^A-Za-z0-9]+[0-9]{3}[^A-Za-z0-9]+[0-9]{4}(?![0-9])"
)
_PHONE_INTL_RE = re.compile(
    r"(?<![0-9])(?:\+?[0-9]{1,3}[^A-Za-z0-9]+)(?:[0-9]{1,4}[^A-Za-z0-9]+){1,4}[0-9]{2,6}(?![0-9])"
)
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)?")
_KV_SECRET_RE = re.compile(r"(?<![A-Za-z0-9])(?:token|key|auth|session|secret|sig)=[^&\s]+", re.IGNORECASE)
_PREFIX_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:sk|pk|rk|ghp|gho|pat|tok|sess|auth|key|token|api|sec|secret)[_-][A-Za-z0-9_-]{6,}",
    re.IGNORECASE,
)
_HEX_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9])(?=[0-9a-fA-F]{16,}(?![A-Za-z0-9]))(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{16,}"
)
_MIXED_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9])(?=[A-Za-z0-9]{16,}(?![A-Za-z0-9]))(?=[A-Za-z0-9]*[A-Za-z])(?=[A-Za-z0-9]*[0-9])[A-Za-z0-9]{16,}"
)
# UNIVERSAL DIGIT-RUN INVARIANT: ANY sequence of >=7 digits separated ONLY by ANY non-alphanumeric chars
_UNIVERSAL_DIGIT_RUN_RE = re.compile(r"[0-9](?:[^A-Za-z0-9]*[0-9]){6,}")
_DATE_DASH_RE = re.compile(r"(?<![0-9])([0-9]{4})-([0-9]{2})-([0-9]{2})(?![0-9@])")
_DATE_SLASH_RE = re.compile(r"(?<![0-9])/([0-9]{4})/([0-9]{2})/([0-9]{2})(?=/|$)")


def _py_strip_invisible_and_normalize_digits(text: str) -> str:
    """Strip invisible/format chars (incl. Unicode Cf), normalize Unicode dashes -> '-', and Unicode Nd digits -> 0-9."""
    if not text:
        return ""
    s = _INVISIBLE_RE.sub("", text)
    if not s.isascii():
        out_chars: list[str] = []
        for ch in s:
            cat = unicodedata.category(ch)
            if cat == "Cf":
                continue
            if cat == "Nd" and not ("0" <= ch <= "9"):
                dec = unicodedata.decimal(ch, None)
                if dec is not None:
                    out_chars.append(str(dec))
                    continue
            out_chars.append(ch)
        s = "".join(out_chars)
    return _UNICODE_DASH_RE.sub("-", s)


def _py_normalize_and_decode(raw: str) -> str:
    """Step 1: Iterative percent-decode (4 passes) + NFKC + invisible/Cf strip + dash & Unicode digit normalization."""
    if not raw or not isinstance(raw, str):
        return ""
    cur = raw
    for _ in range(4):
        cur = unicodedata.normalize("NFKC", cur)
        cur = _py_strip_invisible_and_normalize_digits(cur)
        dec = unquote(cur)
        dec = unicodedata.normalize("NFKC", dec)
        dec = _py_strip_invisible_and_normalize_digits(dec)
        if dec == cur:
            break
        cur = dec
    return cur


def _py_is_valid_calendar_date(year: int, month: int, day: int) -> bool:
    """Leap-year-aware calendar date check (1900 <= Y <= 2100, 1 <= M <= 12, 1 <= D <= days_in_month(Y, M))."""
    if year < 1900 or year > 2100 or month < 1 or month > 12 or day < 1:
        return False
    is_leap = (year % 4 == 0 and year % 100 != 0) or (year % 400 == 0)
    max_days = (0, 31, 29 if is_leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)[month]
    return day <= max_days


def _py_encode_date_sentinel(idx: int) -> str:
    """Encode index as a digit-free, '@'-free, strip-safe sentinel token `[geodatetok-aaa]`."""
    chars: list[str] = []
    n = idx
    for _ in range(3):
        chars.append(chr(ord("a") + (n % 26)))
        n //= 26
    return f"[geodatetok-{''.join(reversed(chars))}]"


def _py_mask_valid_dates(text: str, *, allow_slash_dates: bool = False) -> tuple[str, list[tuple[str, str]]]:
    """Step 2: Swap genuinely valid calendar dates (`YYYY-MM-DD`, and `/YYYY/MM/DD` in path) to digit-free sentinels."""
    date_map: list[tuple[str, str]] = []
    counter = 0

    def _next_sentinel(source_text: str) -> str:
        nonlocal counter
        while True:
            tok = _py_encode_date_sentinel(counter)
            counter += 1
            if tok not in source_text:
                return tok

    cur = text
    if allow_slash_dates:

        def _slash_repl(m: re.Match[str]) -> str:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if not _py_is_valid_calendar_date(y, mo, d):
                return m.group(0)
            tok = _next_sentinel(cur)
            date_map.append((tok, f"{m.group(1)}/{m.group(2)}/{m.group(3)}"))
            return "/" + tok

        cur = _DATE_SLASH_RE.sub(_slash_repl, cur)

    def _dash_repl(m: re.Match[str]) -> str:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if not _py_is_valid_calendar_date(y, mo, d):
            return m.group(0)
        tok = _next_sentinel(cur)
        date_map.append((tok, m.group(0)))
        return tok

    cur = _DATE_DASH_RE.sub(_dash_repl, cur)
    return cur, date_map


def _py_restore_valid_dates(text: str, date_map: list[tuple[str, str]]) -> str:
    """Step 6: Restore validated calendar-date sentinels back to their original validated dates."""
    cur = text
    for tok, orig in date_map:
        cur = cur.replace(tok, orig)
    return cur


def _py_scrub_pii_once(text: str) -> str:
    """Step 3: Single full PII + UNIVERSAL digit-run scrubbing pass (mirrors JS `scrubPiiOnce` 1:1)."""
    if not text:
        return ""
    s = _py_strip_invisible_and_normalize_digits(text)
    # Parenthesized phones before email so '(555)123-4567-user@example.org' never orphans '(555)'
    s = _PHONE_PAREN_RE.sub("[redacted-phone]", s)
    s = _EMAIL_STRICT_RE.sub("[redacted-email]", s)
    s = _EMAIL_LOOSE_RE.sub("[redacted-email]", s)
    s = _UUID_RE.sub("[redacted-uuid]", s)
    s = _SSN_RE.sub("[redacted-ssn]", s)
    s = _PHONE_NA_RE.sub("[redacted-phone]", s)

    def _intl_repl(m: re.Match[str]) -> str:
        digits = re.sub(r"[^0-9]", "", m.group(0))
        return "[redacted-phone]" if len(digits) >= 7 else m.group(0)

    s = _PHONE_INTL_RE.sub(_intl_repl, s)
    s = _JWT_RE.sub("[redacted-token]", s)
    s = _KV_SECRET_RE.sub("[redacted-token]", s)
    s = _PREFIX_TOKEN_RE.sub("[redacted-token]", s)
    s = _HEX_TOKEN_RE.sub("[redacted-token]", s)
    s = _MIXED_TOKEN_RE.sub("[redacted-token]", s)
    # UNIVERSAL DIGIT-RUN INVARIANT: ANY >=7 digits separated ONLY by ANY non-alphanumeric chars
    s = _UNIVERSAL_DIGIT_RUN_RE.sub("[redacted-id]", s)
    return s


def enforce_wire_invariant(value: str, *, allow_slash_dates: bool = False) -> str:
    """Step 7: Wire invariant forbidding `@` or `\\d(?:[^A-Za-z0-9]*\\d){6,}` after masking validated calendar dates."""
    check = _py_strip_invisible_and_normalize_digits(value)
    masked, _ = _py_mask_valid_dates(check, allow_slash_dates=allow_slash_dates)
    if "@" in masked or _UNIVERSAL_DIGIT_RUN_RE.search(masked):
        return "[redacted]"
    return value


def scrub_telemetry_field(
    raw: Any,
    *,
    strip_pattern: str = r"[^A-Za-z0-9\s._:/\[\]-]",
    collapse_spaces: bool = True,
    max_len: int = 200,
    allow_slash_dates: bool = False,
) -> str | None:
    """Full 7-step multi-pass telemetry scrubber (Decode -> Date Mask -> Scrub/Strip fixed-point -> Restore -> Invariant)."""
    if not isinstance(raw, str) or not raw:
        return None
    strip_re = re.compile(strip_pattern)
    cur = _py_normalize_and_decode(raw)
    cur, date_map = _py_mask_valid_dates(cur, allow_slash_dates=allow_slash_dates)
    for _ in range(3):
        scrubbed = _py_scrub_pii_once(cur)
        filtered = strip_re.sub("", scrubbed)
        if collapse_spaces:
            filtered = re.sub(r"\s+", " ", filtered).strip()
        else:
            filtered = filtered.strip()
        rescrubbed = _py_scrub_pii_once(filtered)
        if rescrubbed == cur:
            cur = rescrubbed
            break
        cur = rescrubbed
    cur = _py_restore_valid_dates(cur, date_map)
    if not cur:
        return None
    if len(cur) > max_len:
        cur = cur[:max_len]
    return enforce_wire_invariant(cur, allow_slash_dates=allow_slash_dates)


def _py_sanitize_referrer_host(raw_referrer: Any) -> str | None:
    """Map referrer URL or host through `ALLOWED_REFERRER_HOSTS` with `'other'` fallback (1:1 with JS)."""
    if raw_referrer is None or not isinstance(raw_referrer, str) or not raw_referrer.strip():
        return None
    text = raw_referrer.strip()
    host: str | None
    if "://" in text:
        try:
            host = (urlsplit(text).hostname or "").lower()
        except ValueError:
            return "other"
    else:
        host = text.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0].split(":", 1)[0].strip().lower()
    if not host:
        return None
    for allowed in ALLOWED_REFERRER_HOSTS:
        if host == allowed or host == f"www.{allowed}":
            return allowed
    return "other"


def _py_sanitize_ai_engine(raw_engine: Any) -> str | None:
    """Map `ai_engine` through `ALLOWED_AI_ENGINES` with `'other'` fallback (1:1 with JS)."""
    if raw_engine is None or not isinstance(raw_engine, str) or not raw_engine.strip():
        return None
    norm = raw_engine.strip().lower()
    if norm in ALLOWED_AI_ENGINES:
        return norm
    return "other"


def _py_sanitize_path(raw_path: str) -> str:
    """Sanitize URL pathname preserving validated `/YYYY/MM/DD` and `YYYY-MM-DD` dates while catching cross-segment runs."""
    base = _py_normalize_and_decode(raw_path.split("?")[0].split("#")[0])
    masked_base, date_map = _py_mask_valid_dates(base, allow_slash_dates=True)
    segs: list[str] = []
    for seg in masked_base.split("/"):
        if not seg:
            continue
        sc = scrub_telemetry_field(
            seg, strip_pattern=r"[^A-Za-z0-9._~:\[\]-]", collapse_spaces=False, max_len=200
        )
        if sc:
            segs.append(sc)
    joined = "/" + "/".join(segs)
    joined = _py_scrub_pii_once(joined)
    restored = _py_restore_valid_dates(joined, date_map)
    if len(restored) > 200:
        restored = restored[:200]
    return enforce_wire_invariant(restored, allow_slash_dates=True)


def sanitize_telemetry_payload(raw_payload: dict[str, Any]) -> dict[str, Any]:
    """Server-side Python parser/sanitizer unified 1:1 with JS.

    Enforces:
    - Strict `ALLOWED_TELEMETRY_KEYS` allowlist (drops unknown keys like `visible_headings`, `heading_text`, etc.)
    - `referrer_host` mapped through `ALLOWED_REFERRER_HOSTS` (`"other"` fallback)
    - `ai_engine` mapped through `ALLOWED_AI_ENGINES` (`"other"` fallback)
    - Universal 7-step multi-pass scrubbing + validated calendar-date preservation + wire invariant on every field
    """
    if not isinstance(raw_payload, dict):
        raise ValueError("Telemetry payload must be a JSON object")

    # Enforce strict schema key allowlist (drops visible_headings, heading_text, or any unknown key!)
    clean: dict[str, Any] = {k: raw_payload[k] for k in raw_payload if k in ALLOWED_TELEMETRY_KEYS}

    if "schema" in clean:
        clean["schema"] = TELEMETRY_PAYLOAD_SCHEMA

    if "telemetry_mode" in clean:
        raw_mode = clean["telemetry_mode"]
        clean["telemetry_mode"] = (
            raw_mode if isinstance(raw_mode, str) and raw_mode in ALLOWED_TELEMETRY_MODES else "unknown"
        )

    if "beacon_blocked_reason" in clean and clean["beacon_blocked_reason"] is not None:
        raw_reason = clean["beacon_blocked_reason"]
        clean["beacon_blocked_reason"] = (
            raw_reason
            if isinstance(raw_reason, str) and raw_reason in ALLOWED_BEACON_BLOCKED_REASONS
            else "other"
        )

    for bool_key in (
        "capture_text_fragment_opt_in",
        "browser_exposed_nav_directive",
        "fallback_used",
        "consent_granted",
        "beacon_sent",
    ):
        if bool_key in clean:
            clean[bool_key] = clean[bool_key] is True

    if "visible_heading_count" in clean:
        raw_cnt = clean["visible_heading_count"]
        if isinstance(raw_cnt, bool) or not isinstance(raw_cnt, int) or raw_cnt < 0:
            clean["visible_heading_count"] = 0

    if "referrer_host" in clean:
        clean["referrer_host"] = _py_sanitize_referrer_host(clean["referrer_host"])

    if "ai_engine" in clean:
        clean["ai_engine"] = _py_sanitize_ai_engine(clean["ai_engine"])

    if "path" in clean:
        if isinstance(clean["path"], str):
            clean["path"] = _py_sanitize_path(clean["path"])
        else:
            clean["path"] = "/"

    for key, pat, limit in (
        ("hash_anchor", r"[^A-Za-z0-9._:/\[\]-]", 100),
        ("utm_source", r"[^A-Za-z0-9._:/\[\]\s-]", 100),
        ("utm_medium", r"[^A-Za-z0-9._:/\[\]\s-]", 100),
        ("utm_campaign", r"[^A-Za-z0-9._:/\[\]\s-]", 100),
        ("text_fragment", r"[^A-Za-z0-9\s.,:;!?()'&/|\[\]-]", 500),
    ):
        if clean.get(key) is not None:
            clean[key] = scrub_telemetry_field(
                clean[key],
                strip_pattern=pat,
                collapse_spaces=(key != "hash_anchor"),
                max_len=limit,
            )

    if "visible_heading_ids" in clean:
        if isinstance(clean["visible_heading_ids"], list):
            clean_ids: list[str] = []
            for hid in clean["visible_heading_ids"][:10]:
                sc = scrub_telemetry_field(
                    hid, strip_pattern=r"[^A-Za-z0-9._:/\[\]-]", collapse_spaces=False, max_len=100
                )
                if sc and sc not in clean_ids:
                    clean_ids.append(sc)
            clean["visible_heading_ids"] = clean_ids
        else:
            clean["visible_heading_ids"] = []

    # Final belt-and-suspenders wire invariant sweep across every retained string/list value
    for k, v in list(clean.items()):
        if isinstance(v, str):
            clean[k] = enforce_wire_invariant(v, allow_slash_dates=(k == "path"))
        elif isinstance(v, list):
            clean[k] = [enforce_wire_invariant(x) if isinstance(x, str) else x for x in v]
    return clean


def build_landing_telemetry_js(
    *,
    capture_text_fragment: bool = False,
    max_fragment_chars: int = 200,
    send_beacon_url: str | None = None,
    consent_granted: bool = False,
    endpoint: str | None = None,
) -> str:
    """Build a browser helper that collects only on an explicit collect() call."""
    if not isinstance(capture_text_fragment, bool) or not isinstance(consent_granted, bool):
        raise ValueError("Capture and consent options must be booleans")
    if type(max_fragment_chars) is not int or not 20 <= max_fragment_chars <= 500:
        raise ValueError("max_fragment_chars must be an integer in [20, 500]")
    if endpoint is not None and send_beacon_url is not None:
        raise ValueError("Specify only one telemetry endpoint")
    resolved_beacon_url = send_beacon_url if send_beacon_url is not None else endpoint
    if resolved_beacon_url is not None:
        # The deployment origin is unknown at generation time. Only relative
        # references can be verified here. Keep the browser origin check too.
        if not isinstance(resolved_beacon_url, str):
            raise ValueError("Telemetry endpoint must be a relative URL")
        resolved_beacon_url = resolved_beacon_url.strip()
        if (
            not resolved_beacon_url
            or resolved_beacon_url.startswith("//")
            or "\\" in resolved_beacon_url
            or any(ord(char) < 32 for char in resolved_beacon_url)
            or urlsplit(resolved_beacon_url).scheme
        ):
            raise ValueError("Telemetry endpoint must be a same-origin relative URL")

    cfg_json = json.dumps(
        {
            "captureTextFragment": bool(capture_text_fragment),
            "maxFragmentChars": int(max_fragment_chars),
            "endpoint": resolved_beacon_url,
            "consentGranted": bool(consent_granted),
        }
    )
    cfg_json = cfg_json.replace("<", "\\u003c")
    allowed_ref_json = json.dumps(list(ALLOWED_REFERRER_HOSTS))
    allowed_ai_json = json.dumps(list(ALLOWED_AI_ENGINES))
    nd_zeros_json = json.dumps(_decimal_zeroes())

    return f"""/* geo-seo-kit Landing & Passage Telemetry Helper (v0.6.0)
 * PRIVACY, TRANSPORT & COMPATIBILITY NOTICE (WICG scroll-to-text-fragment #223):
 * 1. Text fragments (`#:~:text=`) reflect the exact passage clicked in a search/AI UI.
 *    Per W3C/WICG spec, browsers strip `:~:text=` from location.href/location.hash for privacy.
 * 2. Reading `performance.getEntriesByType('navigation')[0].name` works ONLY via an acknowledged
 *    Chromium quirk (WICG #223). Firefox and Safari strip it, and Chromium may patch it.
 * 3. `captureTextFragment` is OPT-IN (default: false).
 * 4. Network transmission uses ONLY `fetch(..., {{ method: 'POST', headers: {{ 'Content-Type':
 *    'text/plain;charset=UTF-8' }}, keepalive: true, referrerPolicy: 'no-referrer',
 *    credentials: 'omit', mode: 'same-origin' }})` — never beacon API (which leaks
 *    the unredacted HTTP Referer header). Requires BOTH same-origin `endpoint` AND
 *    `consentGranted: true`. Cross-origin endpoints are unconditionally refused.
 * 5. ZERO free-text heading prose is transmitted: collects ONLY `visible_heading_count` and
 *    up to 10 scrubbed `visible_heading_ids` via `getBoundingClientRect()` on `h1, h2`.
 * 6. EVERY retained field undergoes 7-step multi-pass scrubbing:
 *    (1) 4-pass decode + NFKC + invisible/Cf strip + Unicode dash & Unicode Nd digit normalization;
 *    (2) leap-year-aware validated calendar-date masking (`YYYY-MM-DD`, `/YYYY/MM/DD` in path);
 *    (3) universal `[^A-Za-z0-9]+` SSN/phone + universal `[0-9](?:[^A-Za-z0-9]*[0-9]){{6,}}` digit-run scrub;
 *    (4) field charset strip; (5) post-strip fixed-point re-scrub; (6) restore valid dates;
 *    (7) final wire invariant forbidding `@` or `[0-9](?:[^A-Za-z0-9]*[0-9]){{6,}}`.
 * 7. Tamper-hardened config via `<script data-geo-seo-config='...'>` (`document.currentScript`)
 *    or `createGeoSeoTelemetry(config)` with `Object.freeze()` (never reads mutable window globals).
 */
(function initGeoSeoPassageTelemetry() {{
  "use strict";

  var EMBEDDED_CFG = Object.freeze({cfg_json});
  var ALLOWED_CFG_KEYS = ["captureTextFragment", "maxFragmentChars", "endpoint", "consentGranted"];
  var ALLOWED_REFERRER_HOSTS = Object.freeze({allowed_ref_json});
  var ALLOWED_AI_ENGINES = Object.freeze({allowed_ai_json});
  var ND_ZERO_STARTS = Object.freeze({nd_zeros_json});

  var AI_REFERRER_MAP = [
    ["chatgpt.com", "chatgpt"],
    ["chat.openai.com", "chatgpt"],
    ["perplexity.ai", "perplexity"],
    ["claude.ai", "claude"],
    ["gemini.google.com", "gemini"],
    ["copilot.microsoft.com", "copilot"],
    ["grok.com", "grok"],
    ["x.ai", "grok"],
    ["meta.ai", "meta_ai"],
    ["chat.deepseek.com", "deepseek"],
    ["google.com", "google_search_or_aio"],
    ["bing.com", "bing_search"],
    ["duckduckgo.com", "duckduckgo_search"]
  ];

  var INVISIBLE_RE = /[\\u00AD\\u034F\\u061C\\u115F\\u1160\\u17B4\\u17B5\\u180E\\u200B-\\u200F\\u202A-\\u202E\\u2060-\\u206F\\uFEFF\\uFFA0]/g;
  var FORMAT_CF_RE = null;
  try {{
    FORMAT_CF_RE = new RegExp("\\\\p{{Cf}}", "gu");
  }} catch (_e) {{
    FORMAT_CF_RE = null;
  }}
  var UNICODE_DASH_RE = /[\\u2010-\\u2015\\u2212\\uFE58\\uFE63\\uFF0D]/g;
  var UNIVERSAL_DIGIT_RUN_RE = /[0-9](?:[^A-Za-z0-9]*[0-9]){{6,}}/g;
  var UNIVERSAL_DIGIT_RUN_TEST_RE = /[0-9](?:[^A-Za-z0-9]*[0-9]){{6,}}/;
  var DATE_DASH_RE = /(?<![0-9])([0-9]{{4}})-([0-9]{{2}})-([0-9]{{2}})(?![0-9@])/g;
  var DATE_SLASH_RE = /(?<![0-9])\\/([0-9]{{4}})\\/([0-9]{{2}})\\/([0-9]{{2}})(?=\\/|$)/g;

  function readCurrentScriptConfig() {{
    try {{
      var cs = document.currentScript;
      if (!cs || typeof cs.getAttribute !== "function") return null;
      var raw = cs.getAttribute("data-geo-seo-config");
      if (!raw || !raw.trim()) return null;
      var parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : null;
    }} catch (_e) {{
      return null;
    }}
  }}

  function buildFrozenConfig(overrideCfg) {{
    var next = {{
      captureTextFragment: EMBEDDED_CFG.captureTextFragment === true,
      maxFragmentChars: EMBEDDED_CFG.maxFragmentChars,
      endpoint: EMBEDDED_CFG.endpoint,
      consentGranted: EMBEDDED_CFG.consentGranted === true
    }};
    if (overrideCfg && typeof overrideCfg === "object" && !Array.isArray(overrideCfg)) {{
      for (var i = 0; i < ALLOWED_CFG_KEYS.length; i++) {{
        var k = ALLOWED_CFG_KEYS[i];
        if (Object.prototype.hasOwnProperty.call(overrideCfg, k)) {{
          next[k] = overrideCfg[k];
        }}
      }}
    }}
    var limit = Number(next.maxFragmentChars);
    if (!isFinite(limit) || limit < 20 || limit > 500) {{
      limit = 200;
    }}
    return Object.freeze({{
      captureTextFragment: next.captureTextFragment === true,
      maxFragmentChars: Math.floor(limit),
      endpoint: (typeof next.endpoint === "string" && next.endpoint.trim())
        ? next.endpoint.trim()
        : null,
      consentGranted: next.consentGranted === true
    }});
  }}

  function normalizeUnicodeDigits(s) {{
    if (!s || typeof s !== "string") return "";
    if (!/[^\\x00-\\x7F]/.test(s)) return s;
    var out = "";
    for (var idx = 0; idx < s.length; ) {{
      var cp = s.codePointAt(idx);
      var step = cp > 0xFFFF ? 2 : 1;
      var mapped = null;
      if (cp >= 0x0660) {{
        for (var j = 0; j < ND_ZERO_STARTS.length; j++) {{
          var z = ND_ZERO_STARTS[j];
          if (cp >= z && cp <= z + 9) {{
            mapped = String(cp - z);
            break;
          }}
          if (z > cp) break;
        }}
      }}
      out += mapped !== null ? mapped : s.slice(idx, idx + step);
      idx += step;
    }}
    return out;
  }}

  function stripInvisibleAndNormalizeDigits(s) {{
    if (!s || typeof s !== "string") return "";
    var out = s.replace(INVISIBLE_RE, "");
    if (FORMAT_CF_RE) {{
      out = out.replace(FORMAT_CF_RE, "");
    }}
    out = normalizeUnicodeDigits(out);
    return out.replace(UNICODE_DASH_RE, "-");
  }}

  function normalizeAndDecode(raw) {{
    if (!raw || typeof raw !== "string") return "";
    var cur = raw;
    for (var i = 0; i < 4; i++) {{
      if (typeof cur.normalize === "function") {{
        cur = cur.normalize("NFKC");
      }}
      cur = stripInvisibleAndNormalizeDigits(cur);
      var dec = cur;
      try {{
        dec = decodeURIComponent(cur);
      }} catch (_e) {{
        dec = cur.replace(/(?:%[0-9A-Fa-f]{{2}})+/g, function (seq) {{
          try {{
            return decodeURIComponent(seq);
          }} catch (_e2) {{
            return seq;
          }}
        }});
      }}
      if (typeof dec.normalize === "function") {{
        dec = dec.normalize("NFKC");
      }}
      dec = stripInvisibleAndNormalizeDigits(dec);
      if (dec === cur) break;
      cur = dec;
    }}
    return cur;
  }}

  function isValidCalendarDate(year, month, day) {{
    if (year < 1900 || year > 2100 || month < 1 || month > 12 || day < 1) return false;
    var isLeap = (year % 4 === 0 && year % 100 !== 0) || (year % 400 === 0);
    var days = [0, 31, isLeap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month];
    return day <= days;
  }}

  function encodeDateSentinel(idx) {{
    var n = idx;
    var c2 = String.fromCharCode(97 + (n % 26));
    n = Math.floor(n / 26);
    var c1 = String.fromCharCode(97 + (n % 26));
    n = Math.floor(n / 26);
    var c0 = String.fromCharCode(97 + (n % 26));
    return "[geodatetok-" + c0 + c1 + c2 + "]";
  }}

  function maskValidDates(text, allowSlashDates) {{
    var dateMap = [];
    var counter = 0;
    var cur = text;

    function nextSentinel(src) {{
      while (true) {{
        var tok = encodeDateSentinel(counter);
        counter += 1;
        if (src.indexOf(tok) === -1) return tok;
      }}
    }}

    if (allowSlashDates) {{
      cur = cur.replace(DATE_SLASH_RE, function (match, ys, ms, ds) {{
        var y = parseInt(ys, 10);
        var mo = parseInt(ms, 10);
        var d = parseInt(ds, 10);
        if (!isValidCalendarDate(y, mo, d)) return match;
        var tok = nextSentinel(cur);
        dateMap.push([tok, ys + "/" + ms + "/" + ds]);
        return "/" + tok;
      }});
    }}

    cur = cur.replace(DATE_DASH_RE, function (match, ys, ms, ds) {{
      var y = parseInt(ys, 10);
      var mo = parseInt(ms, 10);
      var d = parseInt(ds, 10);
      if (!isValidCalendarDate(y, mo, d)) return match;
      var tok = nextSentinel(cur);
      dateMap.push([tok, match]);
      return tok;
    }});

    return {{ text: cur, dateMap: dateMap }};
  }}

  function restoreValidDates(text, dateMap) {{
    var cur = text;
    for (var i = 0; i < dateMap.length; i++) {{
      cur = cur.split(dateMap[i][0]).join(dateMap[i][1]);
    }}
    return cur;
  }}

  function scrubPiiOnce(s) {{
    if (!s || typeof s !== "string") return "";
    s = stripInvisibleAndNormalizeDigits(s);
    // 1. Parenthesized phones first so '(555)123-4567-user@example.org' never orphans '(555)'
    s = s.replace(/(?<![0-9])(?:\\+?1[^A-Za-z0-9]*)?\\([0-9]{{3}}\\)[^A-Za-z0-9]*[0-9]{{3}}[^A-Za-z0-9]*[0-9]{{4}}(?![0-9])/g, "[redacted-phone]");
    // 2. Strict emails anywhere + loose '@' token scrub
    s = s.replace(/(?:mailto:)?[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\\.[A-Za-z]{{2,}}/gi, "[redacted-email]");
    s = s.replace(/[A-Za-z0-9._%+-]*@[A-Za-z0-9._%+-]*/g, "[redacted-email]");
    // 3. UUIDs anywhere (boundary-free)
    s = s.replace(/[0-9a-fA-F]{{8}}-[0-9a-fA-F]{{4}}-[0-9a-fA-F]{{4}}-[0-9a-fA-F]{{4}}-[0-9a-fA-F]{{12}}/g, "[redacted-uuid]");
    // 4. Universal non-alphanumeric separator SSNs
    s = s.replace(/(?<![0-9])[0-9]{{3}}[^A-Za-z0-9]+[0-9]{{2}}[^A-Za-z0-9]+[0-9]{{4}}(?![0-9])/g, "[redacted-ssn]");
    // 5. North American phones (universal non-alphanumeric separators)
    s = s.replace(/(?<![0-9])(?:\\+?1[^A-Za-z0-9]+)?[0-9]{{3}}[^A-Za-z0-9]+[0-9]{{3}}[^A-Za-z0-9]+[0-9]{{4}}(?![0-9])/g, "[redacted-phone]");
    // 6. International multi-group phones (universal non-alphanumeric separators) whenever >= 7 digits
    s = s.replace(/(?<![0-9])(?:\\+?[0-9]{{1,3}}[^A-Za-z0-9]+)(?:[0-9]{{1,4}}[^A-Za-z0-9]+){{1,4}}[0-9]{{2,6}}(?![0-9])/g, function (match) {{
      var digitsOnly = match.replace(/[^0-9]/g, "");
      return digitsOnly.length >= 7 ? "[redacted-phone]" : match;
    }});
    // 7. Bearer/JWT/query-secret/prefixed/16+ hex or mixed-alnum tokens
    s = s.replace(/eyJ[A-Za-z0-9_-]+\\.[A-Za-z0-9_-]+(?:\\.[A-Za-z0-9_-]+)?/g, "[redacted-token]");
    s = s.replace(/(?<![A-Za-z0-9])(?:token|key|auth|session|secret|sig)=[^&\\s]+/gi, "[redacted-token]");
    s = s.replace(/(?<![A-Za-z0-9])(?:sk|pk|rk|ghp|gho|pat|tok|sess|auth|key|token|api|sec|secret)[_-][A-Za-z0-9_-]{{6,}}/gi, "[redacted-token]");
    s = s.replace(/(?<![A-Za-z0-9])(?=[0-9a-fA-F]{{16,}}(?![A-Za-z0-9]))(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{{16,}}/g, "[redacted-token]");
    s = s.replace(/(?<![A-Za-z0-9])(?=[A-Za-z0-9]{{16,}}(?![A-Za-z0-9]))(?=[A-Za-z0-9]*[A-Za-z])(?=[A-Za-z0-9]*[0-9])[A-Za-z0-9]{{16,}}/g, "[redacted-token]");
    // 8. UNIVERSAL DIGIT-RUN INVARIANT: ANY >=7 digits separated ONLY by ANY non-alphanumeric chars
    s = s.replace(UNIVERSAL_DIGIT_RUN_RE, "[redacted-id]");
    return s;
  }}

  function enforceWireInvariant(val, allowSlashDates) {{
    if (typeof val !== "string") return val;
    var check = stripInvisibleAndNormalizeDigits(val);
    var masked = maskValidDates(check, Boolean(allowSlashDates)).text;
    if (masked.indexOf("@") !== -1 || UNIVERSAL_DIGIT_RUN_TEST_RE.test(masked)) {{
      return "[redacted]";
    }}
    return val;
  }}

  function enforcePayloadWireInvariants(obj) {{
    var out = {{}};
    var keys = Object.keys(obj);
    for (var i = 0; i < keys.length; i++) {{
      var k = keys[i];
      var v = obj[k];
      if (typeof v === "string") {{
        out[k] = enforceWireInvariant(v, k === "path");
      }} else if (Array.isArray(v)) {{
        var arr = [];
        for (var j = 0; j < v.length; j++) {{
          arr.push(typeof v[j] === "string" ? enforceWireInvariant(v[j], false) : v[j]);
        }}
        out[k] = arr;
      }} else {{
        out[k] = v;
      }}
    }}
    return out;
  }}

  function scrubAndFilter(raw, stripRegex, collapseSpaces, maxLen, allowSlashDates) {{
    if (!raw || typeof raw !== "string") return null;
    var cur = normalizeAndDecode(raw);
    var masked = maskValidDates(cur, Boolean(allowSlashDates));
    cur = masked.text;
    for (var iter = 0; iter < 3; iter++) {{
      var scrubbed = scrubPiiOnce(cur);
      var filtered = scrubbed.replace(stripRegex, "");
      if (collapseSpaces) {{
        filtered = filtered.replace(/\\s+/g, " ").trim();
      }} else {{
        filtered = filtered.trim();
      }}
      var rescrubbed = scrubPiiOnce(filtered);
      if (rescrubbed === cur) {{
        cur = rescrubbed;
        break;
      }}
      cur = rescrubbed;
    }}
    cur = restoreValidDates(cur, masked.dateMap);
    if (!cur) return null;
    if (cur.length > maxLen) {{
      cur = cur.slice(0, maxLen);
    }}
    return enforceWireInvariant(cur, Boolean(allowSlashDates));
  }}

  function sanitizeReferrerHost(rawReferrer) {{
    if (!rawReferrer || typeof rawReferrer !== "string") return null;
    try {{
      var h = new URL(rawReferrer).hostname.toLowerCase();
      if (!h) return null;
      for (var i = 0; i < ALLOWED_REFERRER_HOSTS.length; i++) {{
        var allowed = ALLOWED_REFERRER_HOSTS[i];
        if (h === allowed || h === "www." + allowed) {{
          return allowed;
        }}
      }}
      return "other";
    }} catch (_e) {{
      return "other";
    }}
  }}

  function sanitizeAiEngine(rawEngine) {{
    if (!rawEngine || typeof rawEngine !== "string") return null;
    var norm = rawEngine.trim().toLowerCase();
    if (!norm) return null;
    return ALLOWED_AI_ENGINES.indexOf(norm) !== -1 ? norm : "other";
  }}

  function isSameOriginEndpoint(rawUrl) {{
    if (typeof rawUrl !== "string" || !rawUrl.trim()) return false;
    try {{
      var parsed = new URL(rawUrl.trim(), window.location.href);
      if (parsed.protocol !== "https:" && parsed.protocol !== "http:") return false;
      return parsed.origin.toLowerCase() === window.location.origin.toLowerCase();
    }} catch (_e) {{
      return false;
    }}
  }}

  function sanitizePath(rawPath) {{
    var base = normalizeAndDecode((typeof rawPath === "string" ? rawPath : "/").split("?")[0].split("#")[0]);
    var masked = maskValidDates(base, true);
    var segments = masked.text.split("/");
    var cleanSegs = [];
    for (var i = 0; i < segments.length; i++) {{
      if (!segments[i]) continue;
      var clean = scrubAndFilter(segments[i], /[^A-Za-z0-9._~:\\[\\]-]/g, false, 200, false);
      if (clean) cleanSegs.push(clean);
    }}
    var joined = "/" + cleanSegs.join("/");
    joined = scrubPiiOnce(joined);
    var restored = restoreValidDates(joined, masked.dateMap);
    if (restored.length > 200) restored = restored.slice(0, 200);
    return enforceWireInvariant(restored, true);
  }}

  function sanitizeAnchor(rawHash) {{
    if (!rawHash || typeof rawHash !== "string") return null;
    var stripped = rawHash.replace(/^#/, "").split(":~:text=")[0].split("?")[0];
    if (!stripped) return null;
    return scrubAndFilter(stripped, /[^A-Za-z0-9._:/\\[\\]-]/g, false, 100, false);
  }}

  function sanitizeUtm(rawVal) {{
    if (!rawVal || typeof rawVal !== "string") return null;
    return scrubAndFilter(rawVal, /[^A-Za-z0-9._:/\\[\\]\\s-]/g, true, 100, false);
  }}

  function sanitizeTextFragment(rawText, limit) {{
    if (!rawText || typeof rawText !== "string") return null;
    return scrubAndFilter(rawText, /[^A-Za-z0-9\\s.,:;!?()'&/|\\[\\]-]/g, true, limit, false);
  }}

  function parseTextFragmentFromNavName(navName, limit) {{
    if (!navName || typeof navName !== "string") return null;
    var idx = navName.indexOf(":~:text=");
    if (idx === -1) return null;
    var rawDirective = navName.slice(idx + ":~:text=".length);
    var parts = rawDirective.split("&text=").map(function (seg) {{
      return normalizeAndDecode(seg.split("&")[0]);
    }});
    return sanitizeTextFragment(parts.join(" | "), limit);
  }}

  function classifyAiEngine(refHost, utmSource, googsrc) {{
    var src = (utmSource || "").toLowerCase();
    if (googsrc && googsrc.toLowerCase().indexOf("ai") !== -1) return sanitizeAiEngine("google_ai");
    var candidates = [refHost && refHost !== "other" ? refHost : "", src];
    for (var i = 0; i < candidates.length; i++) {{
      var c = candidates[i].toLowerCase();
      if (!c) continue;
      for (var j = 0; j < AI_REFERRER_MAP.length; j++) {{
        if (c === AI_REFERRER_MAP[j][0] || c.endsWith("." + AI_REFERRER_MAP[j][0]) || c.indexOf(AI_REFERRER_MAP[j][1]) !== -1) {{
          return sanitizeAiEngine(AI_REFERRER_MAP[j][1]);
        }}
      }}
    }}
    return null;
  }}

  function collectVisibleHeadingMeta() {{
    // Strictly getBoundingClientRect() on h1, h2 — ZERO free-text heading prose transmitted!
    var nodes = document.querySelectorAll("h1, h2");
    var vh = window.innerHeight || document.documentElement.clientHeight || 800;
    var count = 0;
    var ids = [];
    for (var i = 0; i < nodes.length; i++) {{
      var rect = nodes[i].getBoundingClientRect();
      if (rect.width > 0 && rect.height > 0 && rect.bottom >= 0 && rect.top <= vh) {{
        count += 1;
        if (ids.length < 10) {{
          var rawId = nodes[i].getAttribute("id") || "";
          if (rawId) {{
            var cleanId = sanitizeAnchor(rawId);
            if (cleanId && ids.indexOf(cleanId) === -1) {{
              ids.push(cleanId);
            }}
          }}
        }}
      }}
    }}
    return {{ count: count, ids: ids }};
  }}

  function createGeoSeoTelemetry(overrideConfig) {{
    var cfg = buildFrozenConfig(overrideConfig);

    function collectPayload() {{
      var params = new URLSearchParams(window.location.search || "");
      var refHost = sanitizeReferrerHost(document.referrer || "");

      var navEntries = (window.performance && typeof window.performance.getEntriesByType === "function")
        ? window.performance.getEntriesByType("navigation")
        : [];
      var navName = (navEntries && navEntries[0] && typeof navEntries[0].name === "string")
        ? navEntries[0].name
        : "";

      var rawNavHasDirective = navName.indexOf(":~:text=") !== -1;
      var textFragment = null;
      var telemetryMode = "fallback_opt_in_disabled";

      if (cfg.captureTextFragment === true) {{
        textFragment = parseTextFragmentFromNavName(navName, cfg.maxFragmentChars);
        telemetryMode = textFragment ? "text_fragment_opt_in" : "fallback_stripped_or_absent";
      }}

      var cleanUtmSource = sanitizeUtm(params.get("utm_source"));
      var cleanUtmMedium = sanitizeUtm(params.get("utm_medium"));
      var cleanUtmCampaign = sanitizeUtm(params.get("utm_campaign"));
      var googsrc = params.get("googsrc");
      var headingMeta = collectVisibleHeadingMeta();

      var payload = enforcePayloadWireInvariants({{
        schema: "{TELEMETRY_PAYLOAD_SCHEMA}",
        telemetry_mode: telemetryMode,
        capture_text_fragment_opt_in: cfg.captureTextFragment === true,
        browser_exposed_nav_directive: rawNavHasDirective,
        text_fragment: textFragment,
        fallback_used: textFragment === null,
        path: sanitizePath(window.location.pathname || "/"),
        hash_anchor: sanitizeAnchor(window.location.hash || ""),
        referrer_host: refHost,
        ai_engine: classifyAiEngine(refHost, cleanUtmSource, googsrc),
        utm_source: cleanUtmSource,
        utm_medium: cleanUtmMedium,
        utm_campaign: cleanUtmCampaign,
        visible_heading_count: headingMeta.count,
        visible_heading_ids: headingMeta.ids,
        consent_granted: cfg.consentGranted === true,
        beacon_sent: false,
        beacon_blocked_reason: null
      }});

      var hasEndpoint = typeof cfg.endpoint === "string" && cfg.endpoint.trim().length > 0;
      if (cfg.consentGranted === true && hasEndpoint) {{
        if (!isSameOriginEndpoint(cfg.endpoint)) {{
          payload.beacon_sent = false;
          payload.beacon_blocked_reason = "cross_origin_refused";
        }} else if (typeof window.fetch === "function") {{
          try {{
            var wirePayload = enforcePayloadWireInvariants(
              Object.assign({{}}, payload, {{ beacon_sent: true, beacon_blocked_reason: null }})
            );
            var serialized = JSON.stringify(wirePayload);
            var targetUrl = new URL(cfg.endpoint.trim(), window.location.href).href;
            var req = window.fetch(targetUrl, {{
              method: "POST",
              body: serialized,
              headers: {{ "Content-Type": "text/plain;charset=UTF-8" }},
              keepalive: true,
              referrerPolicy: "no-referrer",
              credentials: "omit",
              mode: "same-origin"
            }});
            if (req && typeof req.catch === "function") {{
              req.catch(function () {{}});
            }}
            payload.beacon_sent = true;
          }} catch (_e) {{
            payload.beacon_sent = false;
            payload.beacon_blocked_reason = "send_failed";
          }}
        }} else {{
          payload.beacon_sent = false;
          payload.beacon_blocked_reason = "fetch_unavailable";
        }}
      }}
      return payload;
    }}

    return Object.freeze({{
      collect: collectPayload,
      config: cfg
    }});
  }}

  var scriptAttrCfg = readCurrentScriptConfig();
  var defaultInstance = createGeoSeoTelemetry(scriptAttrCfg);
  window.createGeoSeoTelemetry = Object.freeze(createGeoSeoTelemetry);
  window.__geoSeoPassageTelemetry = defaultInstance;
}})();
"""


# Backward-compatible alias
generate_passage_telemetry_snippet = build_landing_telemetry_js


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--capture-text-fragment",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Opt-in to #:~:text= capture via PerformanceNavigationTiming (default: --no-capture-text-fragment)",
    )
    parser.add_argument(
        "--max-fragment-chars", default=200, type=int, help="Max text_fragment length [20..500]"
    )
    parser.add_argument(
        "--endpoint",
        default=None,
        type=str,
        help="Same-origin relative URL for telemetry POST requests, e.g. /collect",
    )
    parser.add_argument(
        "--consent-granted",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Explicit user consent flag required alongside --endpoint (default: --no-consent-granted)",
    )
    parser.add_argument("--out", default=None, type=Path, help="Optional path to write generated .js file")


def run(args: argparse.Namespace) -> int:
    script = build_landing_telemetry_js(
        capture_text_fragment=args.capture_text_fragment,
        max_fragment_chars=args.max_fragment_chars,
        endpoint=args.endpoint,
        consent_granted=args.consent_granted,
    )
    if args.out is None:
        print(script, end="")
    else:
        path = validate_no_linked_ancestors(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        publish({path: script})
    return 0
