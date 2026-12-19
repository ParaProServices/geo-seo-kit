"""Exercise the removal and threshold decisions in the Vulture triage."""

from pathlib import Path
import re

import pytest

ROOT = Path(__file__).resolve().parents[1]
KIT = ROOT / "packages/geo-seo-kit/src"


def test_retired_symbols_stay_removed():
    report = (ROOT / "docs/v100-vulture-triage.md").read_text("utf-8")
    rows = re.findall(r"\| `(packages/[^:]+):\d+` \| `(\w+)` \| delete \|", report)
    assert len(rows) == 14
    for file, symbol in rows:
        assert not re.search(rf"\b{symbol}\b", (ROOT / file).read_text("utf-8")), symbol


@pytest.mark.parametrize("scope", ["main", "text"])
def test_html_character_cap(monkeypatch, scope):
    monkeypatch.syspath_prepend(str(KIT))
    from parapro_aeo import freshness

    assert freshness.MAX_HTML_PARSE_CHARS == freshness.LIMIT == 12 * 1024 * 1024
    monkeypatch.setattr(freshness, "MAX_HTML_PARSE_CHARS", 8)
    with pytest.raises(ValueError, match="exceeds 8 character limit"):
        freshness._extract_canonical_and_snapshot_meta(
            {"scope": scope}, b"<html>hello</html>"
        )


@pytest.mark.parametrize("scope", ["overall", "generativeAi"])
@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_demand_drop_boundary(monkeypatch, scope, offset):
    monkeypatch.syspath_prepend(str(KIT))
    from parapro_aeo import gsc_delta

    assert gsc_delta.DEMAND_DROP_RATIO == -0.20
    assert (gsc_delta._DEMAND_NUM, gsc_delta._DEMAND_DEN) == (-1, 5)
    row = dict(
        url="https://example.org/",
        clicks_before=100,
        clicks_after=50,
        impressions_before=10**15,
        impressions_after=8 * 10**14 + offset,
    )
    if scope == "overall":
        row.update(position_before=2, position_after=2)
    actual = gsc_delta.classify_page_delta(row, scope=scope)
    assert (actual["bucket"] == "DEMAND") == (offset <= 0)
