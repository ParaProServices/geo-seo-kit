"""Produce compact query segments from supplied Search Console rows."""

import re

from parapro_aeo.gsc import (
    _QUESTION_RE,
    QUESTION_PREFIX_REGEX,
    _compile_safe_custom_regex,
)

LONG_CONVERSATIONAL_REGEX = r"^\S+(?:\s+\S+){6,}$"
_LONG_RE = re.compile(LONG_CONVERSATIONAL_REGEX)


def mine_gsc_queries(rows, custom_regex=None, custom_substring=None):
    custom_re = _compile_safe_custom_regex(custom_regex) if custom_regex else None
    custom_needle = custom_substring.casefold() if custom_substring else None
    has_custom_filter = bool(custom_re or custom_needle)
    long_q, quest_q, custom_q, combined = [], [], [], {}
    for row in rows:
        q = row["query"].strip()
        impressions = int(row.get("impressions", 0))
        clicks = int(row.get("clicks", 0))
        position = float(row.get("position", 0.0))
        is_long = bool(_LONG_RE.search(q))
        is_quest = bool(_QUESTION_RE.search(q))
        is_custom = (bool(custom_re.search(q)) if custom_re else False) or (
            custom_needle in q.casefold() if custom_needle else False
        )
        buckets = [
            name
            for name, flag in (
                ("long_conversational", is_long),
                ("question_prefix", is_quest),
                ("custom", is_custom),
            )
            if flag
        ]
        entry = {
            "query": q,
            "clicks": clicks,
            "impressions": impressions,
            "position": position,
            "word_count": len(q.split()),
            "matched_buckets": buckets,
        }
        if is_long:
            long_q.append(entry)
        if is_quest:
            quest_q.append(entry)
        if is_custom:
            custom_q.append(entry)
        if buckets:
            k = q.casefold()
            if k not in combined or impressions > combined[k]["impressions"]:
                combined[k] = entry

    def _sort_key(r):
        return (-r["impressions"], -r["clicks"], r["position"], r["query"].casefold())

    return {
        "ok": True,
        "total_input_queries": len(rows),
        "regexes": {
            "long_conversational": LONG_CONVERSATIONAL_REGEX,
            "question_prefix": QUESTION_PREFIX_REGEX,
            **({"custom": custom_regex} if custom_regex else {}),
            **({"custom_substring": custom_substring} if custom_substring else {}),
        },
        "counts": {
            "long_conversational": len(long_q),
            "question_prefix": len(quest_q),
            **({"custom": len(custom_q)} if has_custom_filter else {}),
            "unique_matched": len(combined),
        },
        "top_buyer_candidates": sorted(combined.values(), key=_sort_key)[:50],
    }
