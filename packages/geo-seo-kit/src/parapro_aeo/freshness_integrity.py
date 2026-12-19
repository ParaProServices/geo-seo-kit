"""Offline QRG Section 9.4 Freshness Integrity Audit for sitemap <lastmod> and JSON-LD dates."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET

from .common import emit, invalid_constant, md, read_json, read_text, report_options, require

QRG_FRESHNESS_REF = "Google Search Quality Rater Guidelines Section 9.4 (Dec 10, 2026)"


def _norm_url(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    if not parts.scheme or not parts.netloc:
        return raw
    path = parts.path or "/"
    query = "?" + parts.query if parts.query else ""
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}{path}{query}"


_W3C_DT_RE = re.compile(
    r"\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d+)?)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)"
)
_ISO_DT_RE = re.compile(
    r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(:\d\d(\.\d+)?)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)?"
)


def valid_w3c_date(value: str) -> bool:
    if not isinstance(value, str):
        return False
    try:
        if re.fullmatch(r"\d{4}-\d\d-\d\d", value):
            date.fromisoformat(value)
        elif _W3C_DT_RE.fullmatch(value):
            datetime.fromisoformat(value.replace("Z", "+00:00"))
        else:
            return False
        return True
    except ValueError:
        return False


def _parse_iso_with_local(value: Any) -> tuple[date | None, datetime | None, date | None]:
    """Parse an ISO-8601 date or datetime into (utc_calendar_date, dt_or_none, local_calendar_date)."""
    if not isinstance(value, str):
        return None, None, None
    text = value.strip()
    if not text:
        return None, None, None
    try:
        if re.fullmatch(r"\d{4}-\d\d-\d\d", text):
            d = date.fromisoformat(text)
            return d, None, d
        if _ISO_DT_RE.fullmatch(text):
            iso = text[:-1] + "+00:00" if text.endswith("Z") else text
            dt = datetime.fromisoformat(iso)
            local_d = dt.date()
            if dt.tzinfo is not None:
                dt_utc = dt.astimezone(timezone.utc)
                return dt_utc.date(), dt_utc, local_d
            return local_d, dt, local_d
    except ValueError:
        return None, None, None
    return None, None, None


def parse_iso_calendar_date(value: Any) -> tuple[date | None, datetime | None]:
    """Parse an ISO-8601 date or datetime string into (calendar_date_utc, dt_or_none)."""
    cal, dt, _ = _parse_iso_with_local(value)
    return cal, dt


def _is_date_order_inverted(pub_raw: str, mod_raw: str) -> bool:
    """Return True only when dateModified definitively precedes datePublished.

    Convention:
    - Two timezone-aware datetimes are compared as exact UTC instants.
    - Two naive datetimes are compared directly.
    - Two date-only values (YYYY-MM-DD) are compared by calendar date.
    - Mixed precision or mixed timezone-awareness (e.g., date-only vs offset-aware)
      is compared conservatively: flagged only when dateModified precedes
      datePublished in both local and UTC calendar dates so same-day offsets
      crossing UTC midnight do not produce false positives.
    """
    pub_utc, pub_dt, pub_local = _parse_iso_with_local(pub_raw)
    mod_utc, mod_dt, mod_local = _parse_iso_with_local(mod_raw)
    if pub_utc is None or mod_utc is None or pub_local is None or mod_local is None:
        return False
    if pub_dt is not None and mod_dt is not None:
        if (pub_dt.tzinfo is None) == (mod_dt.tzinfo is None):
            return mod_dt < pub_dt
        return mod_local < pub_local and mod_utc < pub_utc
    if pub_dt is None and mod_dt is None:
        return mod_utc < pub_utc
    return mod_local < pub_local and mod_utc < pub_utc


def _resolve_reference_date(reference_date: str | date | datetime | None) -> date:
    if reference_date is None:
        return datetime.now(timezone.utc).date()
    if isinstance(reference_date, datetime):
        return (
            reference_date.astimezone(timezone.utc).date()
            if reference_date.tzinfo is not None
            else reference_date.date()
        )
    if isinstance(reference_date, date):
        return reference_date
    if isinstance(reference_date, str):
        text = reference_date.strip()
        require(bool(text), f"Invalid reference_date: {reference_date!r} (expected YYYY-MM-DD)")
        cal, _ = parse_iso_calendar_date(text)
        require(cal is not None, f"Invalid reference_date: {reference_date!r} (expected YYYY-MM-DD)")
        assert cal is not None
        return cal
    raise ValueError(f"Unsupported reference_date type: {type(reference_date).__name__}")


def _is_schema_context(context: Any) -> bool:
    if isinstance(context, str):
        return context.rstrip("/") in ("http://schema.org", "https://schema.org")
    if isinstance(context, dict):
        vocab = context.get("@vocab")
        return isinstance(vocab, str) and vocab.rstrip("/") in (
            "http://schema.org",
            "https://schema.org",
        )
    if isinstance(context, list):
        return any(_is_schema_context(c) for c in context)
    return False


def _str_values(raw: Any) -> list[str]:
    items = raw if isinstance(raw, list) else [raw]
    out: list[str] = []
    for item in items:
        if isinstance(item, dict) and isinstance(item.get("@value"), str):
            val = item["@value"].strip()
        elif isinstance(item, str):
            val = item.strip()
        else:
            continue
        if val and val not in out:
            out.append(val)
    return out


def _extract_schema_date_records(obj: Any, inherited: bool | None = None) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    if isinstance(obj, list):
        for part in obj:
            records.extend(_extract_schema_date_records(part, inherited))
    elif isinstance(obj, dict):
        if "@context" in obj:
            inherited = _is_schema_context(obj.get("@context"))
        if inherited is not False:
            pub = _str_values(obj.get("datePublished"))
            mod = _str_values(obj.get("dateModified"))
            if pub or mod:
                records.append({"datePublished": pub, "dateModified": mod})
        for key, value in obj.items():
            if key in ("@context", "@type", "datePublished", "dateModified"):
                continue
            if isinstance(value, (dict, list)):
                records.extend(_extract_schema_date_records(value, inherited))
    return records


class _JsonLdScriptParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._buf: list[str] | None = None
        self.blocks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script":
            a = {k: (v or "") for k, v in attrs}
            if a.get("type", "").split(";", 1)[0].strip().lower() == "application/ld+json":
                self._buf = []

    def handle_data(self, data: str) -> None:
        if self._buf is not None:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._buf is not None:
            self.blocks.append("".join(self._buf))
            self._buf = None


def extract_dates_from_html(html: str) -> dict[str, Any]:
    parser = _JsonLdScriptParser()
    try:
        parser.feed(html)
        parser.close()
    except (AssertionError, RecursionError, ValueError) as exc:
        raise ValueError("Malformed or excessively nested markup") from exc
    published: list[str] = []
    modified: list[str] = []
    pairs: list[dict[str, list[str]]] = []
    for raw in parser.blocks:
        text = raw.strip()
        if not text:
            continue
        try:
            obj = json.loads(text, parse_constant=invalid_constant)
        except (ValueError, RecursionError):
            continue
        for rec in _extract_schema_date_records(obj, inherited=None):
            for val in rec["datePublished"]:
                if val not in published:
                    published.append(val)
            for val in rec["dateModified"]:
                if val not in modified:
                    modified.append(val)
            pairs.append(rec)
    return {"datePublished": published, "dateModified": modified, "pairs": pairs}


def parse_sitemap_xml(sitemap_xml: str) -> dict[str, Any]:
    """Parse sitemap XML safely (no DOCTYPE/ENTITY) into entries."""
    require(isinstance(sitemap_xml, str) and sitemap_xml.strip(), "sitemap_xml must be non-empty")
    require(
        not re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", sitemap_xml, re.I) and "\x00" not in sitemap_xml,
        "Refusing XML with DOCTYPE, ENTITY, or NUL bytes",
    )
    try:
        tree = ET.fromstring(sitemap_xml.lstrip("\ufeff"))
    except ET.ParseError as exc:
        raise ValueError(f"Invalid sitemap XML: {exc}") from None
    kind = tree.tag.split("}")[-1]
    tag_name = {"urlset": "url", "sitemapindex": "sitemap"}.get(kind)
    require(tag_name is not None, f"Unsupported sitemap root tag: {kind}")
    assert tag_name is not None
    entries: list[dict[str, str]] = []
    for node in tree.findall("{*}" + tag_name):
        loc = (node.findtext("{*}loc") or "").strip()
        lastmod = (node.findtext("{*}lastmod") or "").strip()
        entries.append({"url": loc, "lastmod": lastmod})
    return {"kind": kind, "entries": entries}


def _uniform_lastmod(
    calendar_dates,
    uniform_share_pct,
    uniform_suspected,
    uniform_date,
    uniform_matching,
    findings,
):
    if len(calendar_dates) >= 5:
        top_date, top_count = Counter(calendar_dates).most_common(1)[0]
        share = top_count / len(calendar_dates)
        uniform_share_pct = round(share * 100.0, 1)
        if share >= 0.8:
            uniform_suspected = True
            uniform_date = top_date
            uniform_matching = top_count
            findings.append(
                {
                    "code": "sitemap_uniform_lastmod",
                    "severity": "medium",
                    "url": "/sitemap.xml",
                    "date": top_date,
                    "share_pct": uniform_share_pct,
                    "matching_urls": top_count,
                    "total_lastmod_urls": len(calendar_dates),
                    "guideline": QRG_FRESHNESS_REF,
                    "message": (
                        f"{top_count}/{len(calendar_dates)} ({uniform_share_pct}%) sitemap <lastmod> values "
                        f"share the exact calendar date {top_date} (possible build-time auto-bump; "
                        f"{QRG_FRESHNESS_REF} warns against misleading freshness timestamps)."
                    ),
                    "fix": "Emit per-page substantive edit dates in <lastmod> rather than global deploy/build timestamps.",
                }
            )
    return uniform_suspected, uniform_date, uniform_share_pct, uniform_matching


def _page_dates(page):
    raw_published: list[str] = []
    raw_modified: list[str] = []
    pairs: list[dict[str, list[str]]] = []

    if isinstance(page.get("html"), str) and page["html"].strip():
        extracted = extract_dates_from_html(page["html"])
        raw_published.extend(extracted["datePublished"])
        raw_modified.extend(extracted["dateModified"])
        pairs.extend(extracted["pairs"])
    if page.get("jsonld") is not None:
        jobj = page["jsonld"]
        if isinstance(jobj, str):
            try:
                jobj = json.loads(jobj, parse_constant=invalid_constant)
            except (ValueError, RecursionError):
                jobj = None
        if jobj is not None:
            for rec in _extract_schema_date_records(jobj, inherited=None):
                for v in rec["datePublished"]:
                    if v not in raw_published:
                        raw_published.append(v)
                for v in rec["dateModified"]:
                    if v not in raw_modified:
                        raw_modified.append(v)
                pairs.append(rec)

    direct_pub = _str_values(page.get("datePublished"))
    direct_mod = _str_values(page.get("dateModified"))
    for v in direct_pub:
        if v not in raw_published:
            raw_published.append(v)
    for v in direct_mod:
        if v not in raw_modified:
            raw_modified.append(v)
    if direct_pub or direct_mod:
        pairs.append({"datePublished": direct_pub, "dateModified": direct_mod})
    return raw_published, raw_modified, pairs


def audit_freshness_integrity(
    *,
    sitemap_xml: str | None = None,
    sitemap_entries: list[dict[str, Any]] | None = None,
    pages: list[dict[str, Any]] | None = None,
    reference_date: str | date | datetime | None = None,
    mismatch_threshold_days: int = 30,
) -> dict[str, Any]:
    """Audit QRG Section 9.4 freshness integrity across sitemap <lastmod> and JSON-LD dates."""
    require(
        sitemap_xml is not None or sitemap_entries is not None or pages is not None,
        "Provide at least one of sitemap_xml, sitemap_entries, or pages",
    )
    require(
        isinstance(mismatch_threshold_days, int) and not isinstance(mismatch_threshold_days, bool) and mismatch_threshold_days >= 0,
        "mismatch_threshold_days must be a non-negative integer",
    )
    today_utc = _resolve_reference_date(reference_date)
    try:
        future_cutoff = today_utc + timedelta(days=1)
    except OverflowError as exc:
        raise ValueError("reference_date is out of supported range") from exc

    sm_entries: list[dict[str, str]] = []
    sitemap_kind: str | None = None
    if sitemap_xml is not None:
        parsed_sm = parse_sitemap_xml(sitemap_xml)
        sitemap_kind = parsed_sm["kind"]
        sm_entries.extend(parsed_sm["entries"])
    if sitemap_entries is not None:
        require(isinstance(sitemap_entries, list), "sitemap_entries must be a list")
        for idx, item in enumerate(sitemap_entries):
            require(isinstance(item, dict), f"sitemap_entries[{idx}] must be an object")
            sm_entries.append(
                {
                    "url": str(item.get("url") or item.get("loc") or "").strip(),
                    "lastmod": str(item.get("lastmod") or "").strip(),
                }
            )
        if sitemap_kind is None:
            sitemap_kind = "urlset"

    findings: list[dict[str, Any]] = []
    lastmod_by_url: dict[str, str] = {}
    url_best_lastmod: dict[str, tuple[date, float, str]] = {}
    anonymous_calendar_dates: list[str] = []
    valid_lastmod_count = 0
    seen_future_global: set[tuple[str, str, str]] = set()

    for entry in sm_entries:
        loc = entry["url"]
        raw_d = entry["lastmod"]
        if not raw_d:
            continue
        if not valid_w3c_date(raw_d):
            continue
        cal, dt = parse_iso_calendar_date(raw_d)
        if cal is None:
            continue
        valid_lastmod_count += 1
        dt_rank = (
            dt.timestamp()
            if dt is not None and dt.tzinfo is not None
            else (dt.replace(tzinfo=timezone.utc).timestamp() if dt is not None else float("-inf"))
        )
        if loc:
            norm_loc = _norm_url(loc)
            prev = url_best_lastmod.get(norm_loc)
            if prev is None or (cal, dt_rank, raw_d) > prev:
                url_best_lastmod[norm_loc] = (cal, dt_rank, raw_d)
                lastmod_by_url[norm_loc] = raw_d
        else:
            anonymous_calendar_dates.append(cal.isoformat())
        if cal > future_cutoff:
            target_url = loc or "/sitemap.xml"
            sig = (_norm_url(target_url) if loc else "/sitemap.xml", "sitemap:lastmod", raw_d)
            if sig not in seen_future_global:
                seen_future_global.add(sig)
                findings.append(
                    {
                        "code": "freshness_future_date",
                        "severity": "high",
                        "url": target_url,
                        "field": "sitemap:lastmod",
                        "value": raw_d,
                        "parsed_date": cal.isoformat(),
                        "reference_date_utc": today_utc.isoformat(),
                        "guideline": QRG_FRESHNESS_REF,
                        "message": (
                            f"Sitemap <lastmod> {raw_d} for {loc or 'sitemap entry'} "
                            f"is in the future (> {future_cutoff.isoformat()} UTC; {QRG_FRESHNESS_REF})."
                        ),
                        "fix": "Correct future-dated <lastmod> timestamps to actual past or current UTC modification dates.",
                    }
                )

    calendar_dates = [item[0].isoformat() for item in url_best_lastmod.values()] + anonymous_calendar_dates
    uniform_suspected = False
    uniform_date: str | None = None
    uniform_share_pct: float | None = None
    uniform_matching = 0
    uniform_suspected, uniform_date, uniform_share_pct, uniform_matching = _uniform_lastmod(
        calendar_dates,
        uniform_share_pct,
        uniform_suspected,
        uniform_date,
        uniform_matching,
        findings,
    )

    pages_checked = 0
    for idx, page in enumerate(pages or ()):
        require(isinstance(page, dict), f"pages[{idx}] must be an object")
        pages_checked += 1
        page_url = str(page.get("url") or "").strip()
        raw_published, raw_modified, pairs = _page_dates(page)

        seen_future: set[tuple[str, str]] = set()
        for field_name, vals in (
            ("jsonld:datePublished", raw_published),
            ("jsonld:dateModified", raw_modified),
        ):
            for raw_val in vals:
                cal, _ = parse_iso_calendar_date(raw_val)
                if cal is not None and cal > future_cutoff:
                    sig = (field_name, raw_val)
                    if sig in seen_future:
                        continue
                    seen_future.add(sig)
                    findings.append(
                        {
                            "code": "freshness_future_date",
                            "severity": "high",
                            "url": page_url,
                            "field": field_name,
                            "value": raw_val,
                            "parsed_date": cal.isoformat(),
                            "reference_date_utc": today_utc.isoformat(),
                            "guideline": QRG_FRESHNESS_REF,
                            "message": (
                                f"{page_url or 'Page'} JSON-LD {field_name.split(':', 1)[1]}={raw_val} "
                                f"is in the future (> {future_cutoff.isoformat()} UTC; {QRG_FRESHNESS_REF})."
                            ),
                            "fix": "Replace future-dated JSON-LD timestamps with actual past or current publication/modification dates.",
                        }
                    )

        seen_order: set[tuple[str, str]] = set()
        for pair in pairs:
            for pub_raw in pair.get("datePublished") or ():
                for mod_raw in pair.get("dateModified") or ():
                    if _is_date_order_inverted(pub_raw, mod_raw):
                        sig = (pub_raw, mod_raw)
                        if sig in seen_order:
                            continue
                        seen_order.add(sig)
                        findings.append(
                            {
                                "code": "schema_date_order_invalid",
                                "severity": "medium",
                                "url": page_url,
                                "datePublished": pub_raw,
                                "dateModified": mod_raw,
                                "guideline": QRG_FRESHNESS_REF,
                                "message": (
                                    f"{page_url or 'Page'} JSON-LD dateModified ({mod_raw}) precedes "
                                    f"datePublished ({pub_raw}) ({QRG_FRESHNESS_REF})."
                                ),
                                "fix": "Ensure JSON-LD dateModified is on or after datePublished and reflects substantive edits.",
                            }
                        )

        inline_sm_raw = str(page.get("sitemap_lastmod") or "").strip()
        if inline_sm_raw:
            inline_sm_cal, _ = parse_iso_calendar_date(inline_sm_raw)
            if inline_sm_cal is not None and inline_sm_cal > future_cutoff:
                target_url = page_url or "/sitemap.xml"
                sig = (_norm_url(target_url) if page_url else "/sitemap.xml", "sitemap:lastmod", inline_sm_raw)
                if sig not in seen_future_global:
                    seen_future_global.add(sig)
                    findings.append(
                        {
                            "code": "freshness_future_date",
                            "severity": "high",
                            "url": target_url,
                            "field": "sitemap:lastmod",
                            "value": inline_sm_raw,
                            "parsed_date": inline_sm_cal.isoformat(),
                            "reference_date_utc": today_utc.isoformat(),
                            "guideline": QRG_FRESHNESS_REF,
                            "message": (
                                f"Sitemap <lastmod> {inline_sm_raw} for {page_url or 'sitemap entry'} "
                                f"is in the future (> {future_cutoff.isoformat()} UTC; {QRG_FRESHNESS_REF})."
                            ),
                            "fix": "Correct future-dated <lastmod> timestamps to actual past or current UTC modification dates.",
                        }
                    )

        sm_raw = inline_sm_raw
        if not sm_raw and page_url:
            sm_raw = lastmod_by_url.get(_norm_url(page_url), "")
        if sm_raw and raw_modified:
            sm_date, _ = parse_iso_calendar_date(sm_raw)
            parsed_mods = []
            for mod_raw in raw_modified:
                mod_date, _ = parse_iso_calendar_date(mod_raw)
                if mod_date is not None:
                    parsed_mods.append((mod_date, mod_raw))
            if sm_date is not None and parsed_mods:
                latest_mod_date, latest_mod_raw = max(parsed_mods, key=lambda item: item[0])
                drift_days = abs((sm_date - latest_mod_date).days)
                if drift_days > mismatch_threshold_days:
                    findings.append(
                        {
                            "code": "schema_date_modified_mismatch",
                            "severity": "low",
                            "url": page_url,
                            "sitemap_lastmod": sm_raw,
                            "schema_date_modified": latest_mod_raw,
                            "drift_days": drift_days,
                            "guideline": QRG_FRESHNESS_REF,
                            "message": (
                                f"{page_url or 'Page'} sitemap <lastmod> ({sm_raw}) and JSON-LD dateModified "
                                f"({latest_mod_raw}) diverge by {drift_days} days (> {mismatch_threshold_days} days; "
                                f"{QRG_FRESHNESS_REF})."
                            ),
                            "fix": "Synchronize sitemap <lastmod> and JSON-LD dateModified to the same substantive edit date.",
                        }
                    )

    return {
        "ok": not findings,
        "reference_date_utc": today_utc.isoformat(),
        "guideline": QRG_FRESHNESS_REF,
        "sitemap": {
            "kind": sitemap_kind,
            "entries": len(sm_entries),
            "valid_lastmod": valid_lastmod_count,
            "distinct_lastmod_urls": len(calendar_dates),
            "uniform_lastmod_suspected": uniform_suspected,
            "uniform_lastmod_date": uniform_date,
            "uniform_lastmod_share_pct": uniform_share_pct,
            "uniform_lastmod_matching": uniform_matching,
        },
        "pages_checked": pages_checked,
        "summary": {
            "total_findings": len(findings),
            "sitemap_uniform_lastmod": sum(1 for f in findings if f["code"] == "sitemap_uniform_lastmod"),
            "freshness_future_date": sum(1 for f in findings if f["code"] == "freshness_future_date"),
            "schema_date_order_invalid": sum(1 for f in findings if f["code"] == "schema_date_order_invalid"),
            "schema_date_modified_mismatch": sum(1 for f in findings if f["code"] == "schema_date_modified_mismatch"),
        },
        "findings": findings,
    }


def _render_md(report: dict[str, Any]) -> str:
    lines = [
        "# QRG Section 9.4 Freshness Integrity Audit",
        "",
        f"- Guideline: {md(report['guideline'])}",
        f"- Reference Date (UTC): `{report['reference_date_utc']}`",
        f"- Status: **{'PASS' if report['ok'] else 'FINDINGS'}**",
        f"- Sitemap entries / valid `<lastmod>`: {report['sitemap']['entries']} / {report['sitemap']['valid_lastmod']}",
        f"- Pages checked: {report['pages_checked']}",
        "",
    ]
    if not report["findings"]:
        lines.append("No freshness integrity findings detected.")
        return "\n".join(lines) + "\n"
    lines.extend(
        [
            "| Severity | Code | Target | Details | Fix |",
            "| --- | --- | --- | --- | --- |",
        ]
    )
    for f in report["findings"]:
        code_clean = str(f.get("code", "")).replace("`", "")
        lines.append(
            f"| {md(str(f.get('severity', '')).upper())} | `{code_clean}` | "
            f"{md(f.get('url') or '-')} | {md(f.get('message', ''))} | {md(f.get('fix', ''))} |"
        )
    return "\n".join(lines) + "\n"


def configure(parser) -> None:
    parser.add_argument("--sitemap", type=Path, help="Local sitemap.xml file to audit")
    parser.add_argument(
        "--pages",
        type=Path,
        help="JSON file of page records [{url, datePublished, dateModified, sitemap_lastmod, html, jsonld}]",
    )
    parser.add_argument("--html-file", type=Path, help="Single local HTML file containing JSON-LD dates")
    parser.add_argument("--url", default="", help="Canonical URL for --html-file (used to match sitemap <lastmod>)")
    parser.add_argument(
        "--reference-date",
        help="UTC reference date YYYY-MM-DD for future-date checks (defaults to today UTC)",
    )
    parser.add_argument(
        "--mismatch-days",
        type=int,
        default=30,
        help="Max allowed day drift between sitemap <lastmod> and JSON-LD dateModified (default: 30)",
    )
    parser.add_argument(
        "--fail-on-error",
        action="store_true",
        help="Exit 1 if any freshness integrity finding is emitted",
    )
    report_options(parser)


def run(args) -> int:
    require(
        any([args.sitemap, args.pages, args.html_file]),
        "Provide at least one input: --sitemap, --pages, or --html-file",
    )
    sitemap_xml = read_text(args.sitemap) if args.sitemap else None
    pages: list[dict[str, Any]] = []
    if args.pages:
        payload = read_json(args.pages)
        raw_pages = payload.get("pages", payload) if isinstance(payload, dict) else payload
        require(isinstance(raw_pages, list), "Expected JSON list of page records")
        pages.extend(raw_pages)
    if args.html_file:
        pages.append({"url": args.url or str(args.html_file), "html": read_text(args.html_file)})

    report = audit_freshness_integrity(
        sitemap_xml=sitemap_xml,
        pages=pages or None,
        reference_date=args.reference_date,
        mismatch_threshold_days=args.mismatch_days,
    )
    emit(
        args,
        report,
        _render_md(report),
        inputs=(args.sitemap, args.pages, args.html_file),
    )
    if args.fail_on_error and not report["ok"]:
        return 1
    return 0
