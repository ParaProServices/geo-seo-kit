"""Join structured query and AI prompt rows by token overlap."""


from parapro_aeo.bounded.brand import _WORD_RE

_STOP = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does", "for",
    "from", "how", "i", "in", "is", "it", "of", "on", "or", "should", "that",
    "the", "to", "what", "when", "where", "which", "who", "why", "with", "you",
}


def _kw(text):
    t = set(_WORD_RE.findall((text or "").casefold()))
    return (t - _STOP) or t


def _token_seq(text):
    return _WORD_RE.findall((text or "").casefold())


def _is_contiguous_subseq(short, long):
    if not short or len(short) > len(long):
        return False
    n = len(short)
    return any(long[i : i + n] == short for i in range(len(long) - n + 1))


def join_gsc_ai(gsc_rows, ai_prompts, min_similarity=0.25):
    """Join GSC query demand with AI prompt consensus offline to surface AI blindspots."""
    matched_p = set()
    aligned, blindspots = [], []
    prompt_info = []
    for idx, p in enumerate(ai_prompts):
        pn = " ".join(p["prompt"].casefold().split())
        prompt_info.append((idx, p, pn, _token_seq(pn), _kw(pn)))
    for row in gsc_rows:
        q = row["query"].strip()
        imp = int(row.get("impressions", 0))
        clicks = int(row.get("clicks", 0))
        pos = float(row.get("position", 0.0))
        best_s = 0.0
        tied = []
        qn = " ".join(q.casefold().split())
        qt = _token_seq(qn)
        qk = _kw(qn)
        for idx, p, pn, pt, pk in prompt_info:
            if qn == pn:
                sim = 1.0
            elif _is_contiguous_subseq(qt, pt) or _is_contiguous_subseq(pt, qt):
                sim = 0.85
            else:
                sim = min(0.84, round(len(qk & pk) / len(qk | pk), 3)) if (qk and pk and (qk & pk)) else 0.0
            if sim > best_s:
                best_s = sim
                tied = [(idx, pn)]
            elif sim == best_s and sim > 0.0:
                tied.append((idx, pn))
        if tied and best_s >= min_similarity:
            winning_pn = min(pn for _, pn in tied)
            winning_indices = [idx for idx, pn in tied if pn == winning_pn]
            matched_p.update(winning_indices)
            matched_rows = [ai_prompts[i] for i in winning_indices]
            matched_prompt = min(
                (r["prompt"] for r in matched_rows),
                key=lambda s: (s.casefold(), s),
            )
            raw_mr = sum(float(r.get("mention_rate_pct", 0.0)) for r in matched_rows) / len(matched_rows)
            raw_lr = sum(float(r.get("link_rate_pct", 0.0)) for r in matched_rows) / len(matched_rows)
            mr = round(raw_mr, 1)
            lr = round(raw_lr, 1)
            entry = {
                "query": q,
                "impressions": imp,
                "clicks": clicks,
                "position": pos,
                "matched_prompt": matched_prompt,
                "similarity": best_s,
                "ai_mention_rate_pct": mr,
                "ai_link_rate_pct": lr,
            }
            if raw_mr > 0.0:
                aligned.append(entry)
            else:
                blindspots.append({**entry, "gap_reason": "matched_prompt_zero_ai_mentions"})
        else:
            blindspots.append(
                {
                    "query": q,
                    "impressions": imp,
                    "clicks": clicks,
                    "position": pos,
                    "matched_prompt": None,
                    "similarity": 0.0,
                    "ai_mention_rate_pct": None,
                    "ai_link_rate_pct": None,
                    "gap_reason": "untracked_in_ai_audit",
                }
            )
    ai_only = [p for i, p in enumerate(ai_prompts) if i not in matched_p]

    def _sort_key(r):
        return (-r["impressions"], -r["clicks"], r["position"], r["query"].casefold())

    return {
        "ok": True,
        "summary": {
            "gsc_queries_total": len(gsc_rows),
            "ai_prompts_total": len(ai_prompts),
            "google_and_ai_aligned": len(aligned),
            "google_visible_ai_blindspots": len(blindspots),
            "ai_only_not_in_gsc": len(ai_only),
            "blindspot_impressions_total": sum(r["impressions"] for r in blindspots),
        },
        "google_visible_ai_blindspots": sorted(blindspots, key=_sort_key)[:50],
        "google_and_ai_aligned": sorted(aligned, key=_sort_key)[:50],
        "ai_only_not_in_gsc": ai_only[:50],
    }
