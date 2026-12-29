"""Offline checks for the nightly workflow and its failure paths."""

from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import re

import pytest

from scripts import nightly_smoke as smoke

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"


def test_schedule_permissions_and_action_pins():
    text = (WORKFLOWS / "nightly-smoke.yml").read_text("utf-8")
    ci = (WORKFLOWS / "ci.yml").read_text("utf-8")
    refs = re.findall(r"uses: (\S+)", text)
    assert len(refs) == 2
    assert set(refs) == set(re.findall(r"uses: (\S+)", ci))
    assert all(re.fullmatch(r"actions/(?:checkout|setup-python)@[a-f0-9]{40}", ref) for ref in refs)
    assert 'schedule:\n    - cron: "17 5 * * *"' in text
    assert "workflow_dispatch:" in text
    assert "permissions: { contents: read }" in text
    assert "persist-credentials: false" in text
    assert "secrets." not in text and "id-token:" not in text
    assert "runs-on: ubuntu-latest" in text
    assert "installer: [pip, uvx]" in text and "fail-fast: false" in text
    for command in (
        "stage_codex_skills.py --check",
        "validate_plugin.py --check-codex-skills",
        "validate_skills.py",
        "pip wheel --no-cache-dir",
        "scripts/nightly_smoke.py",
    ):
        assert command in text
    for key in ("PIP_NO_INDEX", "UV_OFFLINE", "UV_NO_CACHE"):
        assert f'{key}: "1"' in text


def test_documented_demo_and_tool_set():
    examples = smoke.check_readmes(ROOT)
    assert "html" in examples["aeo_audit_render"]
    assert "aeo_lint_url" in examples


def test_quickstart_drift_fails_before_install(tmp_path):
    text = (ROOT / "README.md").read_text("utf-8")
    (tmp_path / "README.md").write_text(text.replace("--offline-dir offline", "--wrong-flag"), "utf-8")
    with pytest.raises(ValueError, match="Offline quickstart drift"):
        smoke.check_readmes(tmp_path)


def test_uvx_uses_only_local_wheels_and_plugin_launcher(tmp_path):
    commands = smoke.launchers("uvx", tmp_path, tmp_path)
    for prefix in commands.values():
        assert prefix[0] == "uvx"
        assert {"--isolated", "--no-cache", "--no-index", "--offline"} <= set(prefix)
        assert prefix[prefix.index("--find-links") + 1] == tmp_path
    assert commands["plugin"][-1] == "geo-seo-kit-mcp"
    assert commands["geo-seo"][-3:] == ["--from", "geo-seo-kit", "geo-seo"]


def test_catalogue_detects_drift_without_importing_or_calling_the_server():
    tool = {
        "name": "aeo_sample",
        "description": "Offline sample",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"html": {"type": "string"}},
            "required": ["missing"],
        },
    }
    examples = {"aeo_sample": {"html": "<p>Sample</p>"}}
    with pytest.raises(ValueError, match="closed input object"):
        smoke.check_catalogue([tool], examples)
    for broken in ([], [tool, tool], [dict(tool, name="aeo_unknown")]):
        with pytest.raises(ValueError, match="tools/list catalogue"):
            smoke.check_catalogue(broken, examples)
    tool["annotations"]["openWorldHint"] = True
    with pytest.raises(ValueError, match="network annotation"):
        smoke.check_catalogue([tool], examples)


@pytest.mark.parametrize(
    "reply",
    [
        "",
        "unexpected output\n",
        '{"jsonrpc":"2.0","id":1,"result":{}}\n',
        '{"jsonrpc":"2.0","id":2,"error":{"code":-32600}}\n',
    ],
)
def test_handshake_rejects_empty_invalid_out_of_order_or_error_replies(reply):
    proc = fake_stdio(reply)
    with ThreadPoolExecutor(1) as reader, pytest.raises(ValueError):
        smoke.exchange(proc, reader, "tools/list", 2)


def fake_stdio(reply):
    from types import SimpleNamespace

    return SimpleNamespace(stdin=io.StringIO(), stdout=io.StringIO(reply))


def test_initialized_notification_has_no_id_and_consumes_no_response():
    proc = fake_stdio('{"jsonrpc":"2.0","id":2,"result":{"tools":[]}}\n')
    with ThreadPoolExecutor(1) as reader:
        smoke.exchange(proc, reader, "notifications/initialized")
        assert smoke.exchange(proc, reader, "tools/list", 2) == {"tools": []}
    first, second = map(json.loads, proc.stdin.getvalue().splitlines())
    assert "id" not in first and first["method"] == "notifications/initialized"
    assert second["id"] == 2
