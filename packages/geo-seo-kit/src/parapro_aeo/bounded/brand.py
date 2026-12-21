"""Score individual answer records and compare supplied prompt summaries."""

import math
import re
from collections import Counter, defaultdict
from urllib.parse import urlparse

from parapro_aeo.bounded.claims import (
    _build_target_subject_terms,
    _extract_competitor_terms,
    _is_negated_context,
    check_ground_truth_facts,
    classify_branded_sentiment,
    find_claim_match,
    is_attributed_to_other_subject,
)
from parapro_aeo.bounded.entities import (
    _PRICE_RE,
    _normalize_apostrophes,
    is_branded_prompt,
)
from parapro_aeo.brand_audit import (
    _build_unbranded_summary,
    _norm_price,
    extract_entity_signals,
)

_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)


def _tokens(text):
    return set(_WORD_RE.findall(str(text).casefold()))


def _host_matches(url, brand_hosts):
    try:
        host = (urlparse(str(url)).hostname or "").casefold()
    except ValueError:
        return False
    if not host:
        return False
    return any(
        host == h.casefold().lstrip(".") or host.endswith(f".{h.casefold().lstrip('.')}")
        for h in brand_hosts
    )


def _mention_pattern(brand):
    """Match the brand as a whole word: no letter, digit or underscore may touch either end."""
    return re.compile(r"(?<!\w)" + re.escape(brand.strip().casefold()) + r"(?!\w)")


def _build_branded_summary(records):
    total = len(records)
    prompt_count = len({r["prompt"] for r in records})
    if total == 0:
        return {
            "excluded_from_unbranded_visibility": True,
            "prompt_count": 0,
            "runs": 0,
            "mention_rate_pct": 0.0,
            "recommended_pct": 0.0,
            "direct_link_pct": 0.0,
            "sentiment_breakdown": {"positive": 0, "neutral": 0, "negative": 0},
            "positive_sentiment_pct": 0.0,
            "fact_accuracy_pct": None,
            "drift_runs": 0,
            "wrong_claim_count": 0,
            "by_engine": [],
        }

    sentiment_counts = {"positive": 0, "neutral": 0, "negative": 0}
    for r in records:
        s = r.get("sentiment") or "neutral"
        sentiment_counts[s] = sentiment_counts.get(s, 0) + 1

    drift_runs = sum(1 for r in records if r["has_drift"])
    wrong_claim_count = sum(int(r.get("wrong_claim_count", 0)) for r in records)
    fact_accuracy_pct = round(100.0 * (total - drift_runs) / total, 1)

    by_eng = defaultdict(list)
    for r in records:
        by_eng[r["engine"]].append(r)

    by_engine = []
    for eng in sorted(by_eng):
        er = by_eng[eng]
        et = len(er)
        e_drift = sum(1 for r in er if r["has_drift"])
        e_pos = sum(1 for r in er if r.get("sentiment") == "positive")
        by_engine.append(
            {
                "engine": eng,
                "runs": et,
                "direct_link_pct": round(100.0 * sum(1 for r in er if r["linked"]) / et, 1),
                "fact_accuracy_pct": round(100.0 * (et - e_drift) / et, 1),
                "drift_runs": e_drift,
                "positive_sentiment_pct": round(100.0 * e_pos / et, 1),
            }
        )

    return {
        "excluded_from_unbranded_visibility": True,
        "prompt_count": prompt_count,
        "runs": total,
        "mention_rate_pct": round(100.0 * sum(1 for r in records if r["mentioned"]) / total, 1),
        "recommended_pct": round(100.0 * sum(1 for r in records if r["recommended"]) / total, 1),
        "direct_link_pct": round(100.0 * sum(1 for r in records if r["linked"]) / total, 1),
        "sentiment_breakdown": sentiment_counts,
        "positive_sentiment_pct": round(100.0 * sentiment_counts["positive"] / total, 1),
        "fact_accuracy_pct": fact_accuracy_pct,
        "drift_runs": drift_runs,
        "wrong_claim_count": wrong_claim_count,
        "by_engine": by_engine,
    }


def _brand_inputs(brand_hosts, brand_aliases, competitors, brand, brand_facts):
    hosts = [h.strip().casefold() for h in (brand_hosts or []) if str(h).strip()]
    aliases = [str(a).strip() for a in (brand_aliases or []) if str(a).strip()]
    comps = list(competitors or [])
    brand_clean = brand.strip()
    if brand_facts:
        if not isinstance(brand_facts, dict):
            raise ValueError("brand_facts must be an object")
        bf_domain = str(brand_facts.get("domain") or "").strip().casefold()
        if bf_domain and bf_domain not in hosts:
            hosts.append(bf_domain)
        raw_bf_hosts = (
            brand_facts.get("brand_hosts") if brand_facts.get("brand_hosts") is not None else brand_facts.get("hosts")
        )
        if raw_bf_hosts is not None:
            if not isinstance(raw_bf_hosts, (list, tuple)) or len(raw_bf_hosts) > 200:
                raise ValueError("brand_facts.hosts must be a list of at most 200 items")
            for h in raw_bf_hosts:
                hc = str(h).strip().casefold()
                if hc and hc not in hosts:
                    hosts.append(hc)
        raw_bf_aliases = brand_facts.get("aliases")
        if raw_bf_aliases is not None:
            if not isinstance(raw_bf_aliases, (list, tuple)) or len(raw_bf_aliases) > 200:
                raise ValueError("brand_facts.aliases must be a list of at most 200 items")
            for a in raw_bf_aliases:
                ac = str(a).strip()
                if ac and ac not in aliases:
                    aliases.append(ac)
        if not comps and brand_facts.get("competitors") is not None:
            raw_bf_comps = brand_facts.get("competitors")
            if not isinstance(raw_bf_comps, (list, tuple)) or len(raw_bf_comps) > 64:
                raise ValueError("brand_facts.competitors must be a list of at most 64 items")
            comps = list(raw_bf_comps)
    return hosts, aliases, comps, brand_clean


def score_brand_audit(
    brand,
    answers,
    brand_hosts=None,
    canonical_boilerplate=None,
    expected_prices=None,
    forbidden_claims=None,
    competitors=None,
    brand_aliases=None,
    brand_facts=None,
):
    hosts, aliases, comps, brand_clean = _brand_inputs(
        brand_hosts,
        brand_aliases,
        competitors,
        brand,
        brand_facts,
    )

    brand_re = _mention_pattern(brand_clean) if brand_clean else None
    exp_prices = {_norm_price(p) for p in (expected_prices or []) if _norm_price(p)}
    forbidden = list(forbidden_claims or [])
    use_strict_mention = bool(comps or aliases or brand_facts)
    target_terms = _build_target_subject_terms(brand_clean, hosts=hosts, aliases=aliases)
    competitor_terms = _extract_competitor_terms(comps)

    gt_report = None
    wrong_claims_by_index = defaultdict(list)
    if brand_facts:
        bf_eff = dict(brand_facts)
        if not str(bf_eff.get("brand") or "").strip():
            bf_eff["brand"] = brand_clean
        gt_report = check_ground_truth_facts(answers, bf_eff)
        for wc in gt_report["wrong_claims"]:
            wrong_claims_by_index[int(wc["index"])].append(wc)

    by_engine = defaultdict(list)
    by_prompt = defaultdict(list)
    all_records = []
    unbranded_records = []
    branded_records = []
    unbranded_by_prompt = defaultdict(list)
    offending = defaultdict(lambda: {"count": 0, "reasons": set()})
    findings = []

    for idx, row in enumerate(answers):
        prompt = row["prompt"].strip()
        engine = row.get("engine", "unknown").strip()
        text = row.get("answer", "")
        cited = row.get("cited_urls", [])

        signals = extract_entity_signals(
            text,
            brand=brand_clean,
            brand_hosts=hosts,
            brand_aliases=aliases,
            competitors=comps,
            strict_single_word_case=True,
        )
        target_signal = signals[0]

        mentioned = (
            target_signal["mentioned"]
            if use_strict_mention
            else (bool(brand_re.search(text.casefold())) if brand_re else False)
        )
        recommended = target_signal["recommended"]
        position = target_signal["position"]
        first_pick = target_signal["first_pick"]
        linked = any(_host_matches(u, hosts) for u in cited) if hosts else False
        branded = is_branded_prompt(
            prompt,
            brand=brand_clean,
            brand_hosts=hosts,
            brand_aliases=aliases,
            explicit_branded=row.get("branded"),
        )
        overlap = None
        if canonical_boilerplate:
            bp = " ".join(canonical_boilerplate.split())
            if bp.casefold() in " ".join(text.split()).casefold():
                overlap = 100.0
            else:
                bt = _tokens(bp)
                overlap = round(100.0 * len(bt & _tokens(text)) / len(bt), 1) if bt else 0.0

        norm_text = _normalize_apostrophes(text)
        found_prices = [
            _norm_price(m.group(0))
            for m in _PRICE_RE.finditer(norm_text)
            if not _is_negated_context(norm_text, m.start(), m.end())
            and not is_attributed_to_other_subject(
                norm_text,
                m.start(),
                m.end(),
                target_terms=target_terms,
                competitor_terms=competitor_terms,
            )
        ]
        bad_prices = sorted({p for p in found_prices if p and p not in exp_prices}) if exp_prices else []
        bad_claims = [
            c
            for c in forbidden
            if find_claim_match(
                text,
                c,
                is_regex=False,
                negation_aware=True,
                target_terms=target_terms,
                competitor_terms=competitor_terms,
            )
            is not None
        ]
        cited_clean = [str(u).strip() for u in cited if isinstance(u, str) and str(u).strip()]
        third_party = [u for u in cited_clean if not _host_matches(u, hosts)]

        issues = []
        if bad_prices:
            issues.append(f"unexpected_prices:{','.join('$' + p for p in bad_prices)}")
        if bad_claims:
            issues.append(f"forbidden_claims:{','.join(bad_claims)}")
        row_wrong_claims = wrong_claims_by_index.get(idx, [])
        if row_wrong_claims:
            gt_rule_ids = sorted({str(wc["rule_id"]) for wc in row_wrong_claims})
            issues.append(f"wrong_claims:{','.join(gt_rule_ids)}")
        if issues:
            findings.append(
                {
                    "index": idx,
                    "engine": engine,
                    "prompt": prompt,
                    "issues": issues,
                    "third_party_cited_urls": third_party,
                }
            )
            for u in third_party:
                offending[u]["count"] += 1
                offending[u]["reasons"].update(issues)

        sentiment = classify_branded_sentiment(text, target_signal) if branded else None
        rec = {
            "engine": engine,
            "prompt": prompt,
            "branded": branded,
            "mentioned": mentioned,
            "strict_mentioned": target_signal["mentioned"],
            "recommended": recommended,
            "position": position,
            "first_pick": first_pick,
            "linked": linked,
            "cited_urls": cited_clean,
            "overlap": overlap,
            "has_drift": bool(issues),
            "wrong_claim_count": len(row_wrong_claims),
            "sentiment": sentiment,
            "entity_signals": signals,
        }
        all_records.append(rec)
        by_engine[engine].append(rec)
        by_prompt[(engine, prompt)].append(rec)
        if branded:
            branded_records.append(rec)
        else:
            unbranded_records.append(rec)
            unbranded_by_prompt[prompt].append(rec)

    engine_summary = []
    for engine in sorted(by_engine):
        items = by_engine[engine]
        total = len(items)
        overlaps = [r["overlap"] for r in items if r["overlap"] is not None]
        positions = [r["position"] for r in items if r["position"] is not None]
        engine_summary.append(
            {
                "engine": engine,
                "runs": total,
                "mention_rate_pct": round(100.0 * sum(r["mentioned"] for r in items) / total, 1),
                "recommended_rate_pct": round(100.0 * sum(r["recommended"] for r in items) / total, 1),
                "first_pick_rate_pct": round(100.0 * sum(r["first_pick"] for r in items) / total, 1),
                "avg_position": round(sum(positions) / len(positions), 2) if positions else None,
                "link_rate_pct": round(100.0 * sum(r["linked"] for r in items) / total, 1),
                "drift_runs": sum(r["has_drift"] for r in items),
                "avg_boilerplate_overlap_pct": (
                    round(sum(overlaps) / len(overlaps), 1) if overlaps else None
                ),
            }
        )

    prompt_consensus = []
    for (engine, prompt) in sorted(by_prompt):
        items = by_prompt[(engine, prompt)]
        total = len(items)
        m_hits = sum(r["mentioned"] for r in items)
        rec_hits = sum(r["recommended"] for r in items)
        fp_hits = sum(r["first_pick"] for r in items)
        l_hits = sum(r["linked"] for r in items)
        positions = [r["position"] for r in items if r["position"] is not None]
        prompt_cited_urls = sorted({u for r in items for u in r["cited_urls"]})[:500]
        prompt_consensus.append(
            {
                "engine": engine,
                "prompt": prompt,
                "branded": items[0]["branded"],
                "runs": total,
                "mention_hits": m_hits,
                "mention_rate_pct": round(100.0 * m_hits / total, 1),
                "recommended_hits": rec_hits,
                "recommended_rate_pct": round(100.0 * rec_hits / total, 1),
                "first_pick_hits": fp_hits,
                "first_pick_rate_pct": round(100.0 * fp_hits / total, 1),
                "avg_position": round(sum(positions) / len(positions), 2) if positions else None,
                "link_hits": l_hits,
                "link_rate_pct": round(100.0 * l_hits / total, 1),
                "consistent_across_runs": m_hits in (0, total),
                "mention_consistent_across_runs": m_hits in (0, total),
                "link_consistent_across_runs": l_hits in (0, total),
                "sample_size": total,
                "low_sample_size": total < 3,
                "cited_urls": prompt_cited_urls,
            }
        )

    open_questions = []
    for prompt in sorted(unbranded_by_prompt):
        items = unbranded_by_prompt[prompt]
        total = len(items)
        engines = sorted({r["engine"] for r in items})
        no_rec_runs = sum(1 for r in items if not any(sig["recommended"] for sig in r["entity_signals"]))
        no_rec_pct = round(100.0 * no_rec_runs / total, 1)

        rec_counts_by_entity = defaultdict(int)
        target_rec_runs = 0
        for r in items:
            for sig in r["entity_signals"]:
                if sig["recommended"]:
                    rec_counts_by_entity[sig["name"]] += 1
                    if sig["is_target"]:
                        target_rec_runs += 1

        if rec_counts_by_entity:
            top_brand, top_count = sorted(
                rec_counts_by_entity.items(), key=lambda kv: (-kv[1], kv[0].casefold())
            )[0]
            top_brand_pct = round(100.0 * top_count / total, 1)
        else:
            top_brand = None
            top_brand_pct = 0.0

        reasons = []
        if no_rec_pct >= 50.0:
            reasons.append("no_brand_recommended_gte_50pct")
        if top_brand_pct < 33.3:
            reasons.append("no_single_brand_gte_33_3pct")
        if reasons:
            open_questions.append(
                {
                    "prompt": prompt,
                    "runs": total,
                    "engines": engines,
                    "no_recommendation_runs": no_rec_runs,
                    "no_recommendation_pct": no_rec_pct,
                    "top_recommended_brand": top_brand,
                    "top_recommended_pct": top_brand_pct,
                    "target_brand_recommended_pct": round(100.0 * target_rec_runs / total, 1),
                    "reasons": reasons,
                }
            )
    open_questions.sort(key=lambda q: (-q["no_recommendation_pct"], q["top_recommended_pct"], q["prompt"]))

    total_runs = len(all_records)
    overall_rec_pct = round(100.0 * sum(1 for r in all_records if r["recommended"]) / total_runs, 1) if total_runs else 0.0
    overall_fp_pct = round(100.0 * sum(1 for r in all_records if r["first_pick"]) / total_runs, 1) if total_runs else 0.0

    scored_runs = [
        {
            "index": idx,
            "engine": r["engine"],
            "prompt": r["prompt"],
            "branded": r["branded"],
            "mentioned": r["mentioned"],
            "recommended": r["recommended"],
            "first_pick": r["first_pick"],
            "position": r["position"],
            "linked": r["linked"],
            "cited_urls": list(r["cited_urls"]),
        }
        for idx, r in enumerate(all_records)
    ]

    result = {
        "ok": not findings,
        "brand": brand,
        "total_runs": total_runs,
        "recommended_pct": overall_rec_pct,
        "first_pick_pct": overall_fp_pct,
        "engine_summary": engine_summary,
        "prompt_consensus": prompt_consensus,
        "scored_runs": scored_runs,
        "unbranded_summary": _build_unbranded_summary(unbranded_records),
        "branded_summary": _build_branded_summary(branded_records),
        "open_questions": open_questions,
        "drift_findings": findings,
        "wrong_claims": gt_report["wrong_claims"] if gt_report else [],
        "correction_targets": [
            {"url": u, "drift_citations": info["count"], "reasons": sorted(info["reasons"])}
            for u, info in sorted(offending.items(), key=lambda kv: (-kv[1]["count"], kv[0]))
        ],
    }
    if gt_report is not None:
        result["ground_truth_check"] = gt_report
    return result


def diff_brand_audits(baseline_prompts, current_prompts, brand="brand", min_delta_pct=10.0):
    """Compare baseline vs current multi-run prompt consensus offline to verify lift vs noise."""
    if isinstance(min_delta_pct, bool):
        raise ValueError("min_delta_pct must be a positive finite number")
    try:
        min_delta = float(min_delta_pct)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("min_delta_pct must be a positive finite number") from exc
    if not math.isfinite(min_delta) or min_delta <= 0.0:
        raise ValueError("min_delta_pct must be a positive finite number")
    base_map = {(r.get("engine", "unknown"), r["prompt"].strip()): r for r in baseline_prompts}
    curr_map = {(r.get("engine", "unknown"), r["prompt"].strip()): r for r in current_prompts}
    prompt_diffs = []
    counts = Counter()
    for k in sorted(set(base_map) & set(curr_map)):
        b, c = base_map[k], curr_map[k]
        def _opt_rate(row, key):
            if key not in row:
                return None
            val = row[key]
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
                raise ValueError(f"{key} must be a finite number")
            return float(val)

        b_m_raw, c_m_raw = _opt_rate(b, "mention_rate_pct"), _opt_rate(c, "mention_rate_pct")
        b_l_raw, c_l_raw = _opt_rate(b, "link_rate_pct"), _opt_rate(c, "link_rate_pct")
        m_delta = round(c_m_raw - b_m_raw, 1) if (b_m_raw is not None and c_m_raw is not None) else None
        l_delta = round(c_l_raw - b_l_raw, 1) if (b_l_raw is not None and c_l_raw is not None) else None
        b_stable = bool(b.get("consistent_across_runs", True))
        c_stable = bool(c.get("consistent_across_runs", True))
        smallest = min(max(1, int(b.get("runs", 1))), max(1, int(c.get("runs", 1))))
        noise_floor = max(min_delta, round(100 / smallest, 1) + 0.2)
        if m_delta is None and l_delta is None:
            status = "INSUFFICIENT_DATA"
        else:
            strong = (
                (m_delta is not None and abs(m_delta) > noise_floor)
                or (l_delta is not None and abs(l_delta) > noise_floor)
                or (b_stable and c_stable)
            )
            lifted_m = m_delta is not None and m_delta >= min_delta
            lifted_l = l_delta is not None and l_delta >= min_delta and (m_delta is None or m_delta >= 0.0)
            regressed_m = m_delta is not None and m_delta <= -min_delta
            regressed_l = l_delta is not None and l_delta <= -min_delta
            if (lifted_m or lifted_l) and (c_stable or strong):
                status = "VERIFIED_LIFT"
            elif (regressed_m or regressed_l) and (c_stable or strong):
                status = "REGRESSED"
            elif not b_stable or not c_stable:
                status = "NOISY"
            else:
                status = "UNCHANGED"
        counts[status] += 1
        prompt_diffs.append(
            {
                "engine": k[0],
                "prompt": k[1],
                "mention_delta_pct": m_delta,
                "link_delta_pct": l_delta,
                "status": status,
            }
        )
    lifted = counts["VERIFIED_LIFT"]
    regressed = counts["REGRESSED"]
    noisy = counts["NOISY"]
    insufficient = counts["INSUFFICIENT_DATA"]
    if not prompt_diffs or insufficient == len(prompt_diffs):
        verdict = "INSUFFICIENT_DATA"
    elif lifted > 0 and regressed == 0:
        verdict = "VERIFIED_LIFT"
    elif regressed > 0 and lifted == 0:
        verdict = "REGRESSED"
    elif lifted > 0 and regressed > 0:
        verdict = "MIXED"
    elif noisy > 0:
        verdict = "NOISY"
    else:
        verdict = "UNCHANGED"
    return {
        "ok": verdict not in ("REGRESSED", "INSUFFICIENT_DATA"),
        "brand": brand,
        "verdict": verdict,
        "summary": {
            "compared_prompts": len(prompt_diffs),
            "verified_lift": lifted,
            "regressed": regressed,
            "noisy": noisy,
            "unchanged": counts["UNCHANGED"],
            "insufficient_data": insufficient,
        },
        "prompt_diffs": prompt_diffs,
    }
