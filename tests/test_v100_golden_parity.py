"""Replay the independent release fixtures, then corrupt live engine returns."""

import hashlib
from importlib import import_module
import json
from pathlib import Path
import shutil
import tomllib
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests/golden"
RELEASE_SHA = "7a45d4091b1713272ab200bb1d2f7addc54c252747611c251528d12991c72a89"
V110_SHA = "3c392203bb2265bd996c3f788241107360e7cf1493023ec85101ae23037b057a"
SITE = ROOT / "packages/geo-seo-site-verify"


def _load_frozen(manifest_name: str, sha_name: str, expected_sha: str):
    manifest = GOLDEN / manifest_name
    raw = manifest.read_bytes().replace(b"\r\n", b"\n")
    digest = hashlib.sha256(raw).hexdigest()
    assert digest == expected_sha
    assert (
        GOLDEN / sha_name
    ).read_text(encoding="utf-8") == f"{digest}  {manifest.name}\n"
    return json.loads(raw)


def frozen():
    return _load_frozen("v070_as_is_manifest.json", "v070_as_is.sha256", RELEASE_SHA)


def frozen_v110():
    return _load_frozen("v110_contract_manifest.json", "v110_contract.sha256", V110_SHA)


BASE = frozen()
V110 = frozen_v110()


@pytest.fixture(scope="module")
def fixtures(tmp_path_factory):
    # Stage the declared skills package under its installed name for source runs.
    temp = tmp_path_factory.mktemp("site-layout")
    config = tomllib.loads((SITE / "pyproject.toml").read_text("utf-8"))["tool"][
        "setuptools"
    ]
    for package, path in config["package-dir"].items():
        shutil.copytree(SITE / path, temp / package)
    with pytest.MonkeyPatch.context() as mp:
        for path in (
            ROOT,
            SITE,
            temp,
            ROOT / "packages/geo-seo-kit/src",
            ROOT / "packages/geo-seo-mcp/src",
        ):
            mp.syspath_prepend(str(path))
        runner = import_module("scripts.freeze_v070_goldens")
        for module in (runner.parapro_aeo, runner.parapro_aeo_mcp, runner.site_verify):
            assert Path(module.__file__).resolve().is_relative_to(ROOT)
        yield runner


def assert_same(expected, actual):
    # Strict serialized equality catches int/float and bool/int changes too.
    def canonical(data):
        return json.dumps(
            data, sort_keys=True, ensure_ascii=False, allow_nan=False
        ).encode()

    assert canonical(expected) == canonical(actual), "golden mismatch"


def assert_v070_additive_compat(baseline, current, path="mcp"):
    """Verify every v0.7.0 key/value remains intact in v1.1.0 (strictly additive)."""
    assert type(baseline) is type(current), (
        f"type changed at {path}: {type(baseline).__name__} -> {type(current).__name__}"
    )
    if isinstance(baseline, dict):
        for key, old_val in baseline.items():
            assert key in current, f"v0.7.0 key removed at {path}.{key}"
            assert_v070_additive_compat(old_val, current[key], f"{path}.{key}")
    elif isinstance(baseline, list):
        assert len(baseline) == len(current), (
            f"list length changed at {path}: {len(baseline)} -> {len(current)}"
        )
        for idx, (old_item, new_item) in enumerate(zip(baseline, current)):
            assert_v070_additive_compat(old_item, new_item, f"{path}[{idx}]")
    else:
        if path.endswith(".maxItems") and ".inputSchema." in path and isinstance(baseline, int) and current >= baseline:
            return
        assert baseline == current, f"v0.7.0 value changed at {path}: {baseline!r} -> {current!r}"


def test_release_replay(fixtures):
    assert len(BASE["kit"]["engines"]) == 24
    assert len(BASE["mcp"]["tools"]) == 29
    assert len(BASE["mcp"]["over_limit_cases"]) == 4
    assert V110["schema_version"] == "v1.1.0"
    assert V110["baseline_v070_sha256"] == RELEASE_SHA
    assert not (GOLDEN / "v100_reconciled_goldens.json").exists(), (
        "v1.0.0 baseline directory must not be rewritten; use versioned v1.1.0 contract"
    )
    live_kit = fixtures._capture_kit_goldens()
    live_mcp = fixtures._capture_mcp_goldens()
    live_site = fixtures._capture_site_verify_goldens()
    added_commands = {"buyer-panel", "exa-search", "backlink-gap", "render-audit", "bing-ai", "gsc-genai", "template-uniqueness"}
    assert added_commands.issubset(live_kit["subcommands"])
    lg_result = live_kit["engines"]["link_graph"]["result"]
    assert isinstance(lg_result.get("unreachable_clusters"), list)
    assert isinstance(lg_result.get("suggested_hubs"), list)
    live_kit_v110 = {
        **live_kit,
        "engines": {
            **live_kit["engines"],
            "link_graph": {
                **live_kit["engines"]["link_graph"],
                "result": {k: v for k, v in lg_result.items() if k not in ("unreachable_clusters", "suggested_hubs")},
            },
        },
        "subcommands": [s for s in live_kit["subcommands"] if s not in added_commands],
        "subcommand_count": live_kit["subcommand_count"] - len(added_commands),
    }
    assert_same(V110["kit"], live_kit_v110)
    kit_v070 = {
        **live_kit_v110,
        "subcommands": [s for s in live_kit["subcommands"] if s not in added_commands | {"credibility"}],
        "subcommand_count": live_kit["subcommand_count"] - len(added_commands) - 1,
    }
    assert_same(BASE["kit"], kit_v070)
    added_v120 = {"aeo_audit_buyer_panel", "aeo_analyze_backlink_gap", "aeo_audit_render", "aeo_analyze_bing_ai", "aeo_analyze_gsc_genai", "aeo_analyze_template_uniqueness"}
    for added_name in sorted(added_v120):
        assert live_mcp["tools"][added_name]["success"]["raised"] is None
    mcp_v110 = {
        **live_mcp,
        "tools": {k: v for k, v in live_mcp["tools"].items() if k not in added_v120},
        "tool_names": [n for n in live_mcp["tool_names"] if n not in added_v120],
        "tool_count": live_mcp["tool_count"] - len(added_v120),
    }
    assert_same(V110["mcp"], mcp_v110)
    added = "aeo_audit_web_credibility"
    assert live_mcp["tools"][added]["success"]["raised"] is None
    mcp_v070 = {
        **live_mcp,
        "tools": {k: v for k, v in live_mcp["tools"].items() if k not in ({added} | added_v120)},
        "tool_names": [n for n in live_mcp["tool_names"] if n not in ({added} | added_v120)],
        "tool_count": live_mcp["tool_count"] - (1 + len(added_v120)),
    }
    assert_v070_additive_compat(BASE["mcp"], mcp_v070)
    assert_same(BASE["site_verify"], live_site)
    assert_same(V110["site_verify"], live_site)


def _wire(name, arguments):
    from parapro_aeo_mcp.__main__ import Session

    session = Session()
    session.state = "ready"
    response = session.handle(
        dict(
            jsonrpc="2.0",
            id=1,
            method="tools/call",
            params=dict(name=name, arguments=arguments),
        )
    )
    assert "error" not in response
    result = response["result"]
    return result["isError"], json.loads(result["content"][0]["text"])


def test_wire_results(fixtures):
    with patch.object(
        fixtures.mcp_network, "fetch", side_effect=fixtures._mock_network_fetch
    ):
        for name, entry in V110["mcp"]["tools"].items():
            failed, data = _wire(name, entry["success_args"])
            assert failed is False
            assert_same(entry["success"]["result"], fixtures._normalize(data))
            # The freezer validates top_n first. JSON sort_keys reordered the stored object.
            bad = entry["error_args"]
            if "top_n" in bad:
                bad = {"top_n": bad["top_n"], **bad}
            failed, error = _wire(name, bad)
            assert failed is True
            assert "ValueError: " + error["error"] == entry["error"]["raised"]
        for case, spec in fixtures._build_mcp_over_limit_fixtures().items():
            failed, error = _wire(spec["tool"], spec["args"])
            assert failed is True
            assert (
                "ValueError: " + error["error"]
                == V110["mcp"]["over_limit_cases"][case]["raised"]
            )


KIT = {
    "lint_html": "lint.audit",
    "schema_audit_relative_fragment": "schema_audit.audit_schema",
    "bot_logs": "bot_logs.analyze_bot_logs",
    "md_parity": "md_parity.audit_md_parity",
    "semantic_audit": "semantic_audit.run_semantic_audit",
    "ctr_audit": "ctr_audit.audit_serp_ctr_mcp",
    "cro_audit": "cro_audit.audit_conversion_readiness_mcp",
    "cohort_retention": "cohort_retention.analyze_cohort_retention_mcp",
    "link_graph": "link_graph.analyze_link_graph",
    "fanout": "fanout.analyze_fanout",
    "freshness_integrity": "freshness_integrity.audit_freshness_integrity",
    "gsc_delta": "gsc_delta.classify_gsc_delta",
    "gsc_scoreboard": "gsc_scoreboard.compute_seo_scoreboard",
    "watch": "watch.evaluate_watch_batch",
    "claim_trace": "claim_trace.check_ground_truth_facts",
    "dead_cited_urls": "cited_urls.audit_dead_cited_urls",
    "profiles_audit": "profiles_audit.audit_entity_profiles",
    "history": "history.compute_history_trend",
    "join_gsc": "join_gsc.join_gsc_and_ai",
    "prioritize": "prioritize.prioritize_findings",
    "attribution": "attribution.attribute_ai_traffic",
    "claims": "claims.check",
    "brand_audit": "brand_audit.score_brand_audit",
    "gsc_mine": "gsc.mine_gsc_queries",
}
MCP = {
    "analyze_cohort_retention": KIT["cohort_retention"],
    "audit_serp_ctr": KIT["ctr_audit"],
    "audit_conversion_readiness": KIT["cro_audit"],
    "audit_web_credibility": "credibility_audit.audit_web_credibility_mcp",
    "audit_entity_profiles": KIT["profiles_audit"],
    "audit_freshness_integrity": KIT["freshness_integrity"],
    "analyze_fanout": KIT["fanout"],
    "analyze_bot_logs": "bounded.logs.analyze_bot_logs",
    "analyze_link_graph": "bounded.links.analyze_link_graph",
    "attribute_ai_traffic": "bounded.traffic.attribute_ai_traffic",
    "audit_dead_cited_urls": "bounded.citations.audit_dead_cited_urls_mcp",
    "audit_schema": "bounded.markup.audit_schema",
    "audit_semantic_clusters": "bounded.clusters.audit_semantic_clusters",
    "check_md_parity": "bounded.markup.check_md_parity",
    "classify_gsc_delta": "bounded.gsc_delta.classify_gsc_delta",
    "compare_surfaces": "bounded.surfaces.compare_surfaces_mcp",
    "compute_seo_scoreboard": "bounded.monitoring.compute_seo_scoreboard",
    "diff_brand_audits": "bounded.brand.diff_brand_audits",
    "evaluate_publish_watch": "bounded.monitoring.evaluate_publish_watch",
    "join_gsc_ai": "bounded.join.join_gsc_ai",
    "mine_gsc_queries": "bounded.queries.mine_gsc_queries",
    "prioritize_findings": "bounded.priorities.prioritize_findings",
    "score_brand_audit": "bounded.brand.score_brand_audit",
    "summarize_visibility_history": "bounded.history.summarize_visibility_history",
    "trace_wrong_claims": "bounded.claims.trace_wrong_claims_mcp",
    **{
        name: "bounded.content." + name
        for name in (
            "lint_html",
            "lint_url",
            "check_brand_claims",
            "audit_llm_accuracy",
            "check_source_freshness",
        )
    },
}


def mutations():
    assert set(KIT) == set(BASE["kit"]["engines"])
    assert {"aeo_" + n for n in MCP} == set(V110["mcp"]["tools"])
    for adapter, engines in (
        ("kit", KIT),
        ("mcp", MCP),
        ("site", {"verify": "verify_setup"}),
    ):
        for key, target in engines.items():
            if adapter == "kit":
                expected = V110["kit"]["engines"][key]["result"]
            elif adapter == "mcp":
                expected = V110["mcp"]["tools"]["aeo_" + key]["success"]["result"]
            else:
                expected = V110["site_verify"]["verify_setup_offline"]["result"]
            modes = (
                ["dropped_field"] if isinstance(expected, dict) else ["dropped_result"]
            )
            if "ok" in expected:
                modes.append("flipped_ok")
            for field in ("findings", "nodes", "id_graph"):
                if field in expected and expected[field]:
                    modes.append("empty_" + field)
            for mode in modes:
                yield pytest.param(
                    adapter, key, target, expected, mode, id=f"{adapter}-{key}-{mode}"
                )


def _mutate(data, expected, mode):
    if mode == "dropped_result":
        return None  # The claims fixture returns an empty list.
    data = data.copy()
    if mode == "dropped_field":
        del data[next(iter(expected))]
    elif mode == "flipped_ok":
        data["ok"] = not data["ok"]
    else:
        field = mode.removeprefix("empty_")
        data[field] = type(data[field])()
    return data


@pytest.mark.parametrize("adapter,key,target,expected,mode", list(mutations()))
def test_live_mutation(fixtures, monkeypatch, adapter, key, target, expected, mode):
    module, _, name = target.rpartition(".")
    owner = (
        fixtures.site_verify
        if adapter == "site"
        else import_module("parapro_aeo." + module)
    )
    original = getattr(owner, name)
    calls = []

    def corrupted(*args, **kwargs):
        data = original(*args, **kwargs)
        changed = _mutate(data, expected, mode)
        calls.append(changed)
        return changed

    monkeypatch.setattr(owner, name, corrupted)
    if adapter == "mcp":
        tool = "aeo_" + key
        args = V110["mcp"]["tools"][tool]["success_args"]
        with patch.object(
            fixtures.mcp_network, "fetch", side_effect=fixtures._mock_network_fetch
        ):
            failed, report = _wire(tool, args)
        assert failed is False
        actual = fixtures._normalize(report)
    else:
        if adapter == "site":
            record = fixtures._capture_site_verify_goldens()["verify_setup_offline"]
        else:
            record = fixtures._capture_kit_goldens()["engines"][key]
        assert record["raised"] is None
        actual = record["result"]
    assert calls and actual == fixtures._normalize(calls[-1])
    with pytest.raises(AssertionError, match="golden mismatch"):
        assert_same(expected, actual)


def test_engine_limits(fixtures):
    from parapro_aeo import bot_logs, semantic_audit
    from parapro_aeo.bounded import logs, content, clusters
    from parapro_aeo_mcp import semantic_audit as seam

    with pytest.raises(ValueError, match="50000"):
        bot_logs.analyze_bot_logs([""] * 50_001)
    with pytest.raises(ValueError, match="2000"):
        semantic_audit.run_semantic_audit([{}] * 2_001)
    with pytest.raises(ValueError, match="lines"):
        logs.analyze_bot_logs([""] * 5_001)
    with pytest.raises(ValueError, match="500"):
        seam.audit_semantic_clusters([{}] * 501)
    with pytest.raises(ValueError, match="arguments.html"):
        content.lint_html("x" * 1_000_001)
    with patch.object(clusters, "audit_semantic_clusters") as engine:
        fixtures.mcp_tools.call(
            "aeo_audit_semantic_clusters", {"pages": [{"url": "https://example.com"}]}
        )
        assert engine.call_args.kwargs["max_pages"] == 500
        assert engine.call_args.kwargs["max_html_chars"] == 100_000
        assert engine.call_args.kwargs["budget_seconds"] == 4.0
        assert engine.call_args.kwargs["dot_seq"] is seam._dot_seq
    with patch.object(logs, "analyze_bot_logs") as engine:
        fixtures.mcp_tools.call("aeo_analyze_bot_logs", {"lines": ["log"]})
        assert engine.call_args.kwargs["max_lines"] == 5_000
    with patch.object(content, "lint_html") as engine:
        fixtures.mcp_tools.call("aeo_lint_html", {"html": "<p>test</p>"})
        assert engine.call_args.kwargs["max_html_chars"] == 1_000_000


def test_identifier_limit(fixtures):
    spec = fixtures._build_mcp_success_fixtures()["aeo_audit_entity_profiles"]
    spec["canonical_entity"]["identifiers"] = {str(i): str(i) for i in range(65)}
    with pytest.raises(ValueError, match="maximum of 64"):
        fixtures.mcp_tools.call("aeo_audit_entity_profiles", spec)


def test_site_verify_golden_clock_is_frozen(fixtures):
    from datetime import timezone

    assert fixtures._SITE_VERIFY_FREEZE_UTC.date().isoformat() == "2026-12-19"
    assert fixtures._SECURITY_TXT_EXPIRES_UTC == "2027-01-01T00:00:00Z"
    assert (
        fixtures._FrozenDateTime.now(timezone.utc).date().isoformat() == "2026-12-19"
    )
    captured = fixtures._capture_site_verify_goldens()
    assert captured["verify_setup_offline"]["raised"] is None
    assert (
        captured["verify_setup_offline"]["result"]["freshness_integrity"][
            "reference_date_utc"
        ]
        == "2026-12-19"
    )
