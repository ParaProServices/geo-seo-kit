"""Site verification schema checks."""

import re
from datetime import date, datetime, timedelta, timezone


def _is_schema_context(facade, context):
    if isinstance(context, str):
        return context.rstrip("/") in ("http://schema.org", "https://schema.org")
    if isinstance(context, dict):
        vocab = context.get("@vocab")
        return isinstance(vocab, str) and vocab.rstrip("/") in (
            "http://schema.org",
            "https://schema.org",
        )
    if isinstance(context, list):
        return any(facade._is_schema_context(c) for c in context)
    return False


def schema_types(facade, obj, inherited=False):
    if isinstance(obj, list):
        for part in obj:
            yield from facade.schema_types(part, inherited)
    elif isinstance(obj, dict):
        if "@context" in obj:
            inherited = facade._is_schema_context(obj.get("@context"))
        if inherited:
            types = obj.get("@type", [])
            for item in types if isinstance(types, list) else [types]:
                if isinstance(item, str) and re.fullmatch(
                    r"[A-Za-z][A-Za-z0-9]{0,79}", item
                ):
                    yield item
        for key, value in obj.items():
            if key in ("@context", "@type"):
                continue
            if isinstance(value, (dict, list)):
                yield from facade.schema_types(value, inherited)


def _schema_str_values(raw):
    items = raw if isinstance(raw, list) else [raw]
    out = []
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


def schema_date_records(facade, obj, inherited=None):
    """Yield Schema.org JSON-LD node datePublished/dateModified records.

    Distinguishes unspecified context (None) from an explicitly inherited
    foreign @context/@vocab (False) so nested @graph nodes under a non-Schema.org
    vocabulary are ignored while explicit Schema.org or bare JSON-LD fragments
    are evaluated consistently.
    """
    if isinstance(obj, list):
        for part in obj:
            yield from facade.schema_date_records(part, inherited)
    elif isinstance(obj, dict):
        if "@context" in obj:
            inherited = facade._is_schema_context(obj.get("@context"))
        if inherited is not False:
            published = facade._schema_str_values(obj.get("datePublished"))
            modified = facade._schema_str_values(obj.get("dateModified"))
            if published or modified:
                raw_types = obj.get("@type", [])
                types = [
                    t
                    for t in (raw_types if isinstance(raw_types, list) else [raw_types])
                    if isinstance(t, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,79}", t)
                ]
                yield {
                    "types": types,
                    "datePublished": published,
                    "dateModified": modified,
                }
        for key, value in obj.items():
            if key in ("@context", "@type", "datePublished", "dateModified"):
                continue
            if isinstance(value, (dict, list)):
                yield from facade.schema_date_records(value, inherited)


def valid_date(facade, value):
    if not isinstance(value, str):
        return False
    try:
        if re.fullmatch(r"\d{4}-\d\d-\d\d", value):
            date.fromisoformat(value)
        elif facade._W3C_DT_RE.fullmatch(value):
            datetime.fromisoformat(value.replace("Z", "+00:00"))
        else:
            return False
        return True
    except ValueError:
        return False


def _parse_iso_with_local(facade, value):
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
        if facade._ISO_DT_RE.fullmatch(text):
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


def _parse_iso_calendar_date(facade, value):
    """Parse an ISO-8601 date or datetime string into (calendar_date_utc, dt_or_none)."""
    cal, dt, _ = facade._parse_iso_with_local(value)
    return cal, dt


def _is_date_order_inverted(facade, pub_raw, mod_raw):
    """Return True only when dateModified definitively precedes datePublished.

    Mixed date-only vs timezone-aware timestamps are compared conservatively
    across both local and UTC calendar dates so same-day offsets crossing UTC
    midnight do not produce false-positive inversions.
    """
    pub_utc, pub_dt, pub_local = facade._parse_iso_with_local(pub_raw)
    mod_utc, mod_dt, mod_local = facade._parse_iso_with_local(mod_raw)
    if pub_utc is None or mod_utc is None or pub_local is None or mod_local is None:
        return False
    if pub_dt is not None and mod_dt is not None:
        if (pub_dt.tzinfo is None) == (mod_dt.tzinfo is None):
            return mod_dt < pub_dt
        return mod_local < pub_local and mod_utc < pub_utc
    if pub_dt is None and mod_dt is None:
        return mod_utc < pub_utc
    return mod_local < pub_local and mod_utc < pub_utc


def _today_utc(facade, reference_date=None):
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
        if not text:
            raise ValueError("Invalid reference_date: empty string (expected YYYY-MM-DD)")
        cal, _ = facade._parse_iso_calendar_date(text)
        if cal is None:
            raise ValueError(f"Invalid reference_date: {reference_date!r} (expected YYYY-MM-DD)")
        return cal
    raise ValueError(f"Unsupported reference_date type: {type(reference_date).__name__}")


def _page_freshness_findings(facade,
    page,
    *,
    norm_lastmod_map=None,
    reference_date=None,
    mismatch_threshold_days=30,
):
    """Evaluate QRG Section 9.4 freshness integrity for a single page report."""
    findings = []
    if not isinstance(page, dict):
        return findings
    today_utc = facade._today_utc(reference_date)
    future_cutoff = today_utc + timedelta(days=1)
    page_url = page.get("url") or ""
    schema_dates = page.get("schema_dates") or {}

    raw_published = list(schema_dates.get("datePublished") or [])
    raw_modified = list(schema_dates.get("dateModified") or [])
    pairs = list(schema_dates.get("pairs") or [])
    # Allow direct flat datePublished/dateModified keys when invoked in unit tests or offline inputs.
    if not raw_published and page.get("datePublished"):
        raw_published = facade._schema_str_values(page.get("datePublished"))
    if not raw_modified and page.get("dateModified"):
        raw_modified = facade._schema_str_values(page.get("dateModified"))
    if not pairs and (raw_published or raw_modified):
        pairs = [{"types": [], "datePublished": raw_published, "dateModified": raw_modified}]

    seen_future = set()
    for field_name, values in (
        ("jsonld:datePublished", raw_published),
        ("jsonld:dateModified", raw_modified),
    ):
        for raw_val in values:
            cal, _ = facade._parse_iso_calendar_date(raw_val)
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
                        "guideline": facade.QRG_FRESHNESS_REF,
                        "message": (
                            f"{page_url or 'Page'} JSON-LD {field_name.split(':', 1)[1]}={raw_val} "
                            f"is in the future (> {future_cutoff.isoformat()} UTC; {facade.QRG_FRESHNESS_REF})."
                        ),
                        "fix": "Replace future-dated JSON-LD timestamps with actual past or current publication/modification dates.",
                    }
                )

    seen_order = set()
    for pair in pairs:
        pubs = pair.get("datePublished") or []
        mods = pair.get("dateModified") or []
        for pub_raw in pubs:
            for mod_raw in mods:
                if facade._is_date_order_inverted(pub_raw, mod_raw):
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
                            "guideline": facade.QRG_FRESHNESS_REF,
                            "message": (
                                f"{page_url or 'Page'} JSON-LD dateModified ({mod_raw}) precedes "
                                f"datePublished ({pub_raw}) ({facade.QRG_FRESHNESS_REF})."
                            ),
                            "fix": "Ensure JSON-LD dateModified is on or after datePublished and reflects substantive edits.",
                        }
                    )

    inline_sm_raw = str(page.get("sitemap_lastmod") or "").strip()
    if inline_sm_raw:
        inline_sm_cal, _ = facade._parse_iso_calendar_date(inline_sm_raw)
        if inline_sm_cal is not None and inline_sm_cal > future_cutoff:
            sig = ("sitemap:lastmod", inline_sm_raw)
            if sig not in seen_future:
                seen_future.add(sig)
                findings.append(
                    {
                        "code": "freshness_future_date",
                        "severity": "high",
                        "url": page_url or "/sitemap.xml",
                        "field": "sitemap:lastmod",
                        "value": inline_sm_raw,
                        "parsed_date": inline_sm_cal.isoformat(),
                        "reference_date_utc": today_utc.isoformat(),
                        "guideline": facade.QRG_FRESHNESS_REF,
                        "message": (
                            f"Sitemap <lastmod> {inline_sm_raw} for {page_url or 'sitemap entry'} "
                            f"is in the future (> {future_cutoff.isoformat()} UTC; {facade.QRG_FRESHNESS_REF})."
                        ),
                        "fix": "Correct future-dated <lastmod> timestamps to actual past or current UTC modification dates.",
                    }
                )

    sm_raw = inline_sm_raw or None
    if not sm_raw and norm_lastmod_map and page_url:
        try:
            sm_raw = norm_lastmod_map.get(facade._norm_canonical_url(page_url))
        except ValueError:
            sm_raw = None
    if sm_raw and raw_modified:
        sm_date, _ = facade._parse_iso_calendar_date(sm_raw)
        parsed_mods = []
        for mod_raw in raw_modified:
            mod_date, _ = facade._parse_iso_calendar_date(mod_raw)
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
                        "guideline": facade.QRG_FRESHNESS_REF,
                        "message": (
                            f"{page_url or 'Page'} sitemap <lastmod> ({sm_raw}) and JSON-LD dateModified "
                            f"({latest_mod_raw}) diverge by {drift_days} days (> {mismatch_threshold_days} days; "
                            f"{facade.QRG_FRESHNESS_REF})."
                        ),
                        "fix": "Synchronize sitemap <lastmod> and JSON-LD dateModified to the same substantive edit date.",
                    }
                )
    return findings


def _sitemap_freshness_findings(facade, sitemap_report, *, reference_date=None):
    """Evaluate QRG Section 9.4 freshness integrity for a sitemap report."""
    findings = []
    if not isinstance(sitemap_report, dict):
        return findings
    if sitemap_report.get("error") or sitemap_report.get("status") != 200:
        return findings
    today_utc = facade._today_utc(reference_date)
    future_cutoff = today_utc + timedelta(days=1)
    sm_url = sitemap_report.get("url") or "/sitemap.xml"

    if sitemap_report.get("uniform_lastmod_suspected"):
        matching = sitemap_report.get("uniform_lastmod_matching")
        total = sitemap_report.get("distinct_lastmod_urls") or sitemap_report.get("valid_lastmod")
        share_pct = sitemap_report.get("uniform_lastmod_share_pct")
        top_date = sitemap_report.get("uniform_lastmod_date")
        detail = (
            f"{matching}/{total} ({share_pct}%) sitemap <lastmod> values share the exact calendar date {top_date}"
            if matching and total and top_date
            else "At least 80% of sitemap <lastmod> values share the exact same calendar date"
        )
        findings.append(
            {
                "code": "sitemap_uniform_lastmod",
                "severity": "medium",
                "url": sm_url,
                "date": top_date,
                "share_pct": share_pct,
                "matching_urls": matching,
                "total_lastmod_urls": total,
                "guideline": facade.QRG_FRESHNESS_REF,
                "message": (
                    f"{detail} (possible build-time auto-bump; "
                    f"{facade.QRG_FRESHNESS_REF} warns against misleading freshness timestamps)."
                ),
                "fix": "Emit per-page substantive edit dates in <lastmod> rather than global deploy/build timestamps.",
            }
        )

    for sample in sitemap_report.get("future_lastmod_samples") or []:
        raw_val = sample.get("lastmod")
        cal_str = sample.get("calendar_date")
        if not cal_str and raw_val:
            cal, _ = facade._parse_iso_calendar_date(raw_val)
            cal_str = cal.isoformat() if cal is not None else None
        findings.append(
            {
                "code": "freshness_future_date",
                "severity": "high",
                "url": sample.get("url") or sm_url,
                "field": "sitemap:lastmod",
                "value": raw_val,
                "parsed_date": cal_str,
                "reference_date_utc": today_utc.isoformat(),
                "guideline": facade.QRG_FRESHNESS_REF,
                "message": (
                    f"Sitemap <lastmod> {raw_val} for {sample.get('url') or sm_url} "
                    f"is in the future (> {future_cutoff.isoformat()} UTC; {facade.QRG_FRESHNESS_REF})."
                ),
                "fix": "Correct future-dated <lastmod> timestamps to actual past or current UTC modification dates.",
            }
        )
    return findings


def audit_freshness_integrity(facade,
    *,
    sitemap_report=None,
    sitemap_xml=None,
    pages=None,
    sitemap_lastmod_by_url=None,
    reference_date=None,
    mismatch_threshold_days=30,
):
    """Run QRG Section 9.4 freshness integrity checks across sitemap <lastmod> and JSON-LD dates."""
    today_utc = facade._today_utc(reference_date)
    if sitemap_xml is not None and sitemap_report is None:
        raw_bytes = sitemap_xml.encode("utf-8") if isinstance(sitemap_xml, str) else bytes(sitemap_xml)
        resp = facade.Response("https://sitemap.local/sitemap.xml", 200, raw_bytes, "application/xml")
        sitemap_report = facade.sitemap(resp, reference_date=today_utc)
        if sitemap_lastmod_by_url is None:
            sitemap_lastmod_by_url = facade.sitemap_lastmod_map(resp)

    norm_map = {}
    for k, v in (sitemap_lastmod_by_url or {}).items():
        if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip():
            try:
                norm_map[facade._norm_canonical_url(k.strip())] = v.strip()
            except ValueError:
                norm_map[k.strip()] = v.strip()

    sitemap_valid = None
    sitemap_error = None
    if isinstance(sitemap_report, dict):
        if sitemap_report.get("error") or sitemap_report.get("status") != 200:
            sitemap_valid = False
            sitemap_error = sitemap_report.get("error") or f"HTTP {sitemap_report.get('status')}"
        else:
            sitemap_valid = True

    findings = []
    seen_sigs = set()

    def _finding_sig(item):
        return (
            item.get("code"),
            facade._safe_norm_url(item.get("url") or ""),
            item.get("field"),
            item.get("value"),
            item.get("datePublished"),
            item.get("dateModified"),
        )

    sitemap_findings = facade._sitemap_freshness_findings(sitemap_report, reference_date=today_utc)
    for ff in sitemap_findings:
        sig = _finding_sig(ff)
        if sig not in seen_sigs:
            seen_sigs.add(sig)
            findings.append(ff)

    sitemap_future_emitted = sum(1 for f in findings if f["code"] == "freshness_future_date")
    sitemap_future_reported = (
        max(sitemap_future_emitted, int(sitemap_report.get("future_lastmod_count") or 0))
        if sitemap_valid is True and isinstance(sitemap_report, dict)
        else sitemap_future_emitted
    )
    omitted_sitemap_future = max(0, sitemap_future_reported - sitemap_future_emitted)

    seen_urls = set()
    for page in pages or ():
        if not isinstance(page, dict):
            continue
        final_url = page.get("url") or ""
        if final_url and final_url in seen_urls:
            continue
        if final_url:
            seen_urls.add(final_url)
        page_findings = facade._page_freshness_findings(
            page,
            norm_lastmod_map=norm_map,
            reference_date=today_utc,
            mismatch_threshold_days=mismatch_threshold_days,
        )
        for pf in page_findings:
            sig = _finding_sig(pf)
            if sig in seen_sigs:
                continue
            # If sitemap already counted this exact (url, lastmod) beyond the 20 display samples,
            # avoid double-counting against omitted_sitemap_future.
            if (
                pf.get("code") == "freshness_future_date"
                and pf.get("field") == "sitemap:lastmod"
                and sitemap_valid is True
                and omitted_sitemap_future > 0
                and norm_map.get(facade._safe_norm_url(pf.get("url") or "")) == pf.get("value")
            ):
                omitted_sitemap_future -= 1
            seen_sigs.add(sig)
            findings.append(pf)

    total_future_count = (
        sum(1 for f in findings if f["code"] == "freshness_future_date") + omitted_sitemap_future
    )
    truncated = omitted_sitemap_future > 0 or bool(
        isinstance(sitemap_report, dict) and sitemap_report.get("future_lastmod_truncated")
    )

    return {
        "ok": (not findings) and (sitemap_valid is not False),
        "sitemap_valid": sitemap_valid,
        **({"sitemap_error": sitemap_error} if sitemap_error is not None else {}),
        "truncated": truncated,
        "reference_date_utc": today_utc.isoformat(),
        "guideline": facade.QRG_FRESHNESS_REF,
        "uniform_lastmod_suspected": any(f["code"] == "sitemap_uniform_lastmod" for f in findings),
        "future_date_count": total_future_count,
        "date_order_invalid_count": sum(1 for f in findings if f["code"] == "schema_date_order_invalid"),
        "date_mismatch_count": sum(1 for f in findings if f["code"] == "schema_date_modified_mismatch"),
        "findings": findings,
    }
