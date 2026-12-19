"""Compare prompt snapshots across API and app answer surfaces."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from parapro_aeo.bounded.claims import _build_target_subject_terms
from parapro_aeo.bounded.entities import _MAX_SNAPSHOT_ROWS
from parapro_aeo.brand_audit import (
    _normalize_citation_url,
    _normalize_prompt_key,
    _parse_finite_pct,
    extract_entity_signals,
)
from parapro_aeo.common import require as _require


def _extract_snapshot_brand_meta(
    snapshot: Any,
) -> tuple[str, list[str], list[str]]:
    if not isinstance(snapshot, dict):
        return "", [], []
    brand = str(snapshot.get("brand") or "").strip()
    hosts: list[str] = []
    aliases: list[str] = []
    target = snapshot.get("target")
    if isinstance(target, dict):
        if not brand and target.get("brand"):
            brand = str(target["brand"]).strip()
        if target.get("domain"):
            d = str(target["domain"]).strip().casefold()
            if d and d not in hosts:
                hosts.append(d)
        if isinstance(target.get("brand_hosts"), list):
            for h in target["brand_hosts"]:
                hs = str(h).strip().casefold()
                if hs and hs not in hosts:
                    hosts.append(hs)
        if isinstance(target.get("aliases"), list):
            for a in target["aliases"]:
                as_ = str(a).strip()
                if as_ and as_ not in aliases:
                    aliases.append(as_)
    return brand, hosts, aliases


def _surface_votes(
    row,
    snap_brand,
    eff_hosts,
    eff_aliases,
    competitors,
    row_rec_brands,
    target_keys,
    row_brands,
    fanout_top_ranked,
):
    if "link_rate_pct" in row:
        _parse_finite_pct(row["link_rate_pct"], "snapshot.link_rate_pct")

    raw_runs = row.get("runs")
    if raw_runs is not None:
        if isinstance(raw_runs, bool) or not isinstance(raw_runs, int) or raw_runs < 1:
            raise ValueError("snapshot.runs must be a positive integer")
        row_runs = raw_runs
    else:
        row_runs = 1

    has_answer_field = ("answer" in row and row.get("answer") is not None) or (
        "answer_text" in row and row.get("answer_text") is not None
    )
    raw_answer = row.get("answer") if row.get("answer") is not None else row.get("answer_text")

    if has_answer_field and snap_brand:
        sigs = extract_entity_signals(
            str(raw_answer or ""),
            brand=snap_brand,
            brand_hosts=eff_hosts,
            brand_aliases=eff_aliases,
            competitors=competitors,
            strict_single_word_case=True,
        )
        target_sig = sigs[0]
        m_val = bool(row["mentioned"]) if isinstance(row.get("mentioned"), bool) else target_sig["mentioned"]
        if isinstance(row.get("recommended"), bool):
            r_val = row["recommended"]
        elif row_rec_brands and any(tk in row_rec_brands for tk in target_keys):
            r_val = True
        else:
            r_val = target_sig["recommended"]
        for sig in sigs:
            if sig["mentioned"]:
                row_brands.add(sig["name"].casefold())
        m_hits = float(row_runs) if m_val else 0.0
        r_hits = float(row_runs) if r_val else 0.0
    else:
        is_fanout_summary_row = (
            "bucket" in row or "brand_cited_count" in row or "cited_but_not_top_ranked" in row
        )
        if isinstance(row.get("mentioned"), bool):
            m_hits = float(row_runs) if row["mentioned"] else 0.0
        elif isinstance(row.get("brand_mentioned"), bool):
            m_hits = float(row_runs) if row["brand_mentioned"] else 0.0
        elif "mention_hits" in row and not isinstance(row.get("mention_hits"), bool) and isinstance(
            row.get("mention_hits"), (int, float)
        ):
            m_hits = _parse_finite_pct(row["mention_hits"], "snapshot.mention_hits")
        elif "mention_rate_pct" in row:
            pct = _parse_finite_pct(row["mention_rate_pct"], "snapshot.mention_rate_pct")
            m_hits = row_runs * (pct / 100.0)
        elif is_fanout_summary_row:
            cited_cnt = row.get("brand_cited_count")
            fanout_mentioned = (
                (isinstance(cited_cnt, int) and not isinstance(cited_cnt, bool) and cited_cnt > 0)
                or str(row.get("bucket") or "").upper() == "CITED"
            )
            m_hits = float(row_runs) if fanout_mentioned else 0.0
        else:
            m_bool = bool(target_keys and (target_keys & row_brands))
            m_hits = float(row_runs) if m_bool else 0.0

        if isinstance(row.get("recommended"), bool):
            r_hits = float(row_runs) if row["recommended"] else 0.0
        elif isinstance(row.get("brand_recommended"), bool):
            r_hits = float(row_runs) if row["brand_recommended"] else 0.0
        elif "recommended_hits" in row and not isinstance(row.get("recommended_hits"), bool) and isinstance(
            row.get("recommended_hits"), (int, float)
        ):
            r_hits = _parse_finite_pct(row["recommended_hits"], "snapshot.recommended_hits")
        elif "recommended_rate_pct" in row:
            pct = _parse_finite_pct(row["recommended_rate_pct"], "snapshot.recommended_rate_pct")
            r_hits = row_runs * (pct / 100.0)
        elif row_rec_brands:
            r_bool = bool(target_keys and (target_keys & row_rec_brands))
            r_hits = float(row_runs) if r_bool else 0.0
        elif is_fanout_summary_row:
            fanout_rec = (
                m_hits > 0.0
                and row.get("cited_but_not_top_ranked") is False
                and fanout_top_ranked is True
            )
            r_hits = float(row_runs) if fanout_rec else 0.0
        else:
            r_hits = 0.0

        if m_hits > 0.0 and snap_brand:
            row_brands.add(snap_brand.casefold())
    return row_runs, m_hits, r_hits


def _surface_entities(row, citations_set, is_fanout_report, rows_raw, fanout_funnel_citations):
    row_brands: set[str] = set()
    row_rec_brands: set[str] = set()
    row_has_urls = False
    for url_field in ("cited_urls", "citations", "urls", "sources"):
        raw_urls = row.get(url_field)
        if isinstance(raw_urls, list):
            row_has_urls = True
            for u in raw_urls:
                if isinstance(u, str):
                    nu = _normalize_citation_url(u)
                    if nu:
                        citations_set.add(nu)
                elif isinstance(u, dict) and u.get("url"):
                    nu = _normalize_citation_url(str(u["url"]))
                    if nu:
                        citations_set.add(nu)

    if is_fanout_report and not row_has_urls and len(rows_raw) == 1 and fanout_funnel_citations:
        for u in fanout_funnel_citations:
            nu = _normalize_citation_url(u)
            if nu:
                citations_set.add(nu)

    for bfield in ("brands", "mentioned_brands", "recommended_brands", "entities"):
        raw_b = row.get(bfield)
        if isinstance(raw_b, list):
            for b in raw_b:
                if isinstance(b, str) and b.strip():
                    bc = b.strip().casefold()
                    row_brands.add(bc)
                    if bfield == "recommended_brands":
                        row_rec_brands.add(bc)
                elif isinstance(b, dict) and b.get("name"):
                    bc = str(b["name"]).strip().casefold()
                    if b.get("mentioned", True):
                        row_brands.add(bc)
                    if b.get("recommended") is True or bfield == "recommended_brands":
                        row_rec_brands.add(bc)
    return row_brands, row_rec_brands


def _extract_surface_rows(
    snapshot: Any,
    *,
    brand: str | None = None,
    brand_hosts: list[str] | tuple[str, ...] = (),
    brand_aliases: list[str] | tuple[str, ...] = (),
    competitors: list[Any] | tuple[Any, ...] = (),
) -> tuple[str, dict[str, dict[str, Any]]]:
    snap_brand = str(brand or "").strip()
    eff_hosts = list(brand_hosts)
    eff_aliases = list(brand_aliases)
    rows_raw: list[dict[str, Any]] = []
    is_fanout_report = False
    fanout_funnel_citations: list[str] = []
    fanout_top_ranked: bool | None = None

    if isinstance(snapshot, list):
        rows_raw = snapshot
    elif isinstance(snapshot, dict):
        meta_brand, meta_hosts, meta_aliases = _extract_snapshot_brand_meta(snapshot)
        if not snap_brand and meta_brand:
            snap_brand = meta_brand
        for h in meta_hosts:
            if h not in eff_hosts:
                eff_hosts.append(h)
        for a in meta_aliases:
            if a not in eff_aliases:
                eff_aliases.append(a)

        is_fanout_report = isinstance(snapshot.get("funnel"), dict) and isinstance(snapshot.get("traces"), list)
        if is_fanout_report:
            raw_fc = snapshot["funnel"].get("cited_urls")
            if isinstance(raw_fc, list):
                fanout_funnel_citations = [str(u) for u in raw_fc if isinstance(u, str) and u.strip()]
            cls = snapshot.get("classification")
            if isinstance(cls, dict) and isinstance(cls.get("top_ranked_in_answers"), bool):
                fanout_top_ranked = cls["top_ranked_in_answers"]

        if isinstance(snapshot.get("answers"), list):
            rows_raw = snapshot["answers"]
        elif isinstance(snapshot.get("scored_runs"), list):
            rows_raw = snapshot["scored_runs"]
        elif isinstance(snapshot.get("runs"), list):
            rows_raw = snapshot["runs"]
        elif isinstance(snapshot.get("traces"), list):
            rows_raw = snapshot["traces"]
        elif isinstance(snapshot.get("prompts"), list):
            rows_raw = snapshot["prompts"]
        elif isinstance(snapshot.get("prompt_consensus"), list):
            rows_raw = snapshot["prompt_consensus"]
        else:
            raise ValueError(
                "Snapshot must contain 'answers', 'scored_runs', 'runs', 'traces', 'prompts', or 'prompt_consensus' list"
            )
    else:
        raise ValueError("Snapshot must be a JSON object or list of prompt records")

    _require(len(rows_raw) <= _MAX_SNAPSHOT_ROWS, f"snapshot exceeds maximum of {_MAX_SNAPSHOT_ROWS} rows")
    target_keys = {t.casefold() for t in _build_target_subject_terms(snap_brand, hosts=eff_hosts, aliases=eff_aliases)}

    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    display_prompt: dict[str, str] = {}

    for idx, row in enumerate(rows_raw):
        _require(isinstance(row, dict), f"snapshot[{idx}] must be an object")
        prompt_text = str(row.get("prompt") or row.get("query") or "").strip()
        _require(bool(prompt_text), f"snapshot[{idx}] missing prompt/query")
        pkey = _normalize_prompt_key(prompt_text)
        display_prompt.setdefault(pkey, prompt_text)
        grouped[pkey].append(row)

    out: dict[str, dict[str, Any]] = {}
    for pkey, items in grouped.items():
        total_weight = 0
        mention_hits_total = 0.0
        rec_hits_total = 0.0
        brands_set: set[str] = set()
        citations_set: set[str] = set()

        for row in items:
            row_brands, row_rec_brands = _surface_entities(
                row,
                citations_set,
                is_fanout_report,
                rows_raw,
                fanout_funnel_citations,
            )

            row_runs, m_hits, r_hits = _surface_votes(
                row=row,
                snap_brand=snap_brand,
                eff_hosts=eff_hosts,
                eff_aliases=eff_aliases,
                competitors=competitors,
                row_rec_brands=row_rec_brands,
                target_keys=target_keys,
                row_brands=row_brands,
                fanout_top_ranked=fanout_top_ranked,
            )

            total_weight += row_runs
            mention_hits_total += m_hits
            rec_hits_total += r_hits
            brands_set.update(row_brands)

        mentioned_consensus = (mention_hits_total / total_weight) >= (0.5 - 1e-9) if total_weight else False
        recommended_consensus = (rec_hits_total / total_weight) >= (0.5 - 1e-9) if total_weight else False
        out[pkey] = {
            "prompt": display_prompt[pkey],
            "runs": total_weight,
            "mentioned": mentioned_consensus,
            "recommended": recommended_consensus,
            "brands": brands_set,
            "citations": citations_set,
        }

    return snap_brand, out


def compare_surfaces_mcp(
    api_snapshot: dict[str, Any] | list[dict[str, Any]],
    app_snapshot: dict[str, Any] | list[dict[str, Any]],
    brand: str | None = None,
    brand_hosts: list[str] | None = None,
    brand_aliases: list[str] | None = None,
    competitors: list[Any] | None = None,
) -> dict[str, Any]:
    """Compare automated API runs against signed-in consumer-app / fanout snapshots on matching prompts offline."""
    api_meta_brand, api_meta_hosts, api_meta_aliases = _extract_snapshot_brand_meta(api_snapshot)
    app_meta_brand, app_meta_hosts, app_meta_aliases = _extract_snapshot_brand_meta(app_snapshot)

    inferred_brand = str(brand or "").strip() or api_meta_brand or app_meta_brand
    _require(
        bool(inferred_brand),
        "Target brand is required; pass 'brand' or include 'brand' (or 'target.brand') in a snapshot.",
    )

    merged_hosts: list[str] = []
    for h in [*(brand_hosts or ()), *api_meta_hosts, *app_meta_hosts]:
        hc = str(h).strip().casefold()
        if hc and hc not in merged_hosts:
            merged_hosts.append(hc)
    merged_aliases: list[str] = []
    for a in [*(brand_aliases or ()), *api_meta_aliases, *app_meta_aliases]:
        ac = str(a).strip()
        if ac and ac not in merged_aliases:
            merged_aliases.append(ac)

    hosts = tuple(merged_hosts)
    aliases = tuple(merged_aliases)
    comps = tuple(competitors or ())

    api_brand, api_map = _extract_surface_rows(
        api_snapshot,
        brand=inferred_brand,
        brand_hosts=hosts,
        brand_aliases=aliases,
        competitors=comps,
    )
    app_brand, app_map = _extract_surface_rows(
        app_snapshot,
        brand=inferred_brand or api_brand,
        brand_hosts=hosts,
        brand_aliases=aliases,
        competitors=comps,
    )
    resolved_brand = str(inferred_brand or api_brand or app_brand or "").strip()

    matched_keys = sorted(set(api_map) & set(app_map))
    api_only_prompts = [api_map[k]["prompt"] for k in sorted(set(api_map) - set(app_map))]
    app_only_prompts = [app_map[k]["prompt"] for k in sorted(set(app_map) - set(api_map))]

    mention_agreements = 0
    rec_agreements = 0
    brand_jaccards: list[float] = []
    cite_jaccards: list[float] = []
    api_only_wins: list[dict[str, Any]] = []
    app_only_wins: list[dict[str, Any]] = []
    divergent_prompts: list[dict[str, Any]] = []

    for key in matched_keys:
        a = api_map[key]
        b = app_map[key]
        if a["mentioned"] == b["mentioned"]:
            mention_agreements += 1
        if a["recommended"] == b["recommended"]:
            rec_agreements += 1

        b_union = a["brands"] | b["brands"]
        b_inter = a["brands"] & b["brands"]
        b_overlap = round(100.0 * len(b_inter) / len(b_union), 1) if b_union else None
        if b_overlap is not None:
            brand_jaccards.append(b_overlap)

        c_union = a["citations"] | b["citations"]
        c_inter = a["citations"] & b["citations"]
        c_overlap = round(100.0 * len(c_inter) / len(c_union), 1) if c_union else None
        if c_overlap is not None:
            cite_jaccards.append(c_overlap)

        api_win = (a["recommended"] and not b["recommended"]) or (a["mentioned"] and not b["mentioned"])
        app_win = (b["recommended"] and not a["recommended"]) or (b["mentioned"] and not a["mentioned"])

        if api_win:
            api_only_wins.append(
                {
                    "prompt": a["prompt"],
                    "api_mentioned": a["mentioned"],
                    "api_recommended": a["recommended"],
                    "app_mentioned": b["mentioned"],
                    "app_recommended": b["recommended"],
                }
            )
        if app_win:
            app_only_wins.append(
                {
                    "prompt": a["prompt"],
                    "api_mentioned": a["mentioned"],
                    "api_recommended": a["recommended"],
                    "app_mentioned": b["mentioned"],
                    "app_recommended": b["recommended"],
                }
            )

        reasons = []
        if a["mentioned"] != b["mentioned"]:
            reasons.append("mention_mismatch")
        if a["recommended"] != b["recommended"]:
            reasons.append("recommendation_mismatch")
        if b_overlap is not None and b_overlap < 100.0:
            reasons.append("brand_set_divergence")
        if c_overlap is not None and c_overlap < 100.0:
            reasons.append("citation_set_divergence")

        if reasons:
            divergent_prompts.append(
                {
                    "prompt": a["prompt"],
                    "api_mentioned": a["mentioned"],
                    "app_mentioned": b["mentioned"],
                    "api_recommended": a["recommended"],
                    "app_recommended": b["recommended"],
                    "brand_overlap_pct": b_overlap,
                    "citation_overlap_pct": c_overlap,
                    "api_only_brands": sorted(a["brands"] - b["brands"]),
                    "app_only_brands": sorted(b["brands"] - a["brands"]),
                    "api_only_citations": sorted(a["citations"] - b["citations"]),
                    "app_only_citations": sorted(b["citations"] - a["citations"]),
                    "divergence_reasons": reasons,
                }
            )

    n = len(matched_keys)
    return {
        "ok": True,
        "brand": resolved_brand,
        "matched_prompts": n,
        "api_only_prompts": api_only_prompts,
        "app_only_prompts": app_only_prompts,
        "brand_mention_agreement_pct": round(100.0 * mention_agreements / n, 1) if n else 0.0,
        "recommendation_agreement_pct": round(100.0 * rec_agreements / n, 1) if n else 0.0,
        "brand_overlap_pct": round(sum(brand_jaccards) / len(brand_jaccards), 1) if brand_jaccards else 0.0,
        "citation_overlap_pct": round(sum(cite_jaccards) / len(cite_jaccards), 1) if cite_jaccards else 0.0,
        "api_only_wins": api_only_wins,
        "app_only_wins": app_only_wins,
        "divergent_prompts": divergent_prompts,
    }
