from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import version
import json
from pathlib import Path
import re
import subprocess
import threading

import pytest

from conftest import HTML
from parapro_aeo_studio import mcp_bridge, server


def test_catalogue_and_live_dispatch(client, bridge, monkeypatch):
    assert len(bridge.tools) == 32
    status, data, _ = client.request("/api/tools")
    assert status == 200 and len(data["tools"]) == 30
    allowed = {t["name"] for t in data["tools"]}
    assert allowed == {t["name"] for t in bridge.tools if t["annotations"]["openWorldHint"] is False}
    readme = Path(__file__).resolve().parents[2] / "geo-seo-mcp" / "README.md"
    examples = dict(re.findall(r"### `(aeo_\w+)`.*?```json\n(.*?)\n```", readme.read_text("utf-8"), re.S))
    for name in allowed:
        code, result, _ = client.request("/api/tool", {"name": name, "arguments": json.loads(examples[name])})
        assert code == 200 and result["isError"] is False, (name, result)
    missing = [
        {"name": "aeo_lint_html"},
        {"name": "aeo_mine_gsc_queries", "annotations": {"openWorldHint": 0}},
    ]
    forged = [
        {"name": n, "annotations": {"openWorldHint": False}} for n in (*mcp_bridge.DENIED, "unreviewed")
    ]
    monkeypatch.setattr(bridge, "allowed", mcp_bridge.offline_tools(missing + forged))
    monkeypatch.setattr(bridge, "call_tool", lambda *_: pytest.fail("Disallowed call was dispatched"))
    for name in (
        "aeo_lint_url",
        "aeo_check_source_freshness",
        "aeo_lint_html",
        "aeo_mine_gsc_queries",
        "unknown",
        "unreviewed",
    ):
        code, result, _ = client.request("/api/tool", {"name": name})
        assert code == 403 and result["error"] == "tool_not_allowed_offline"


def test_validation(client):
    for ttl in (None, False, True, "300", 4.99, -1, 3601, 1e8):
        code, _, headers = client.run(proposal_ttl_seconds=ttl)
        assert code == 400 and headers.get_content_type() == "application/json"
    for ttl in (5, 3600):
        assert client.run(proposal_ttl_seconds=ttl)[0] == 200
    for state in ({}, {"html": ""}, {"html": 1}, {"html": "  "}):
        assert client.request("/ag-ui", dict(threadId="t", runId="r", state=state))[0] == 400
    assert client.run(html="<title>Simple</title>")[1][-1]["result"]["status"] == "COMPLETED"


@pytest.mark.parametrize(
    "reply",
    [
        {"isError": True, "data": {"issues": []}},
        {"data": {}},
        {"isError": False, "data": {"issues": 0}},
        None,
    ],
)
def test_stream_errors(client, bridge, monkeypatch, reply):
    def broken(*args):
        if reply is None:
            raise TimeoutError
        return reply

    monkeypatch.setattr(bridge, "call_tool", broken)
    code, events, _ = client.run()
    assert code == 200 and events[-1]["type"] == "RUN_ERROR"
    assert all(e["type"] != "RUN_FINISHED" for e in events)
    assert not client.server.proposals and not client.server.retained_bytes


def test_bindings_and_tombstones(client):
    srv = client.server
    first = client.proposal()
    assert client.resume(first, thread="other")[0] == 404
    assert client.resume(first, run_id="wrong")[0] == 409
    second = client.proposal()
    assert client.resume(first)[0] == 409 and first not in srv.proposals
    assert srv.tombstones[first][0] == "superseded"
    result = client.resume(second, "reject")[1][-1]["result"]
    assert result["status"] == "REJECTED" and result["patch"] is None
    assert client.resume(second)[0] == 409
    third = client.proposal()
    with srv.checkpoint_lock:
        srv.proposals[third]["expires_at"] = 0
    assert client.resume(third)[0] == client.resume(third)[0] == 410
    assert client.resume("missing")[0] == 404
    assert not srv.proposals and srv.retained_bytes == 0
    assert len(srv.tombstones) == 3


def test_late_patch_build_cannot_displace_newer_run(client, monkeypatch):
    first = client.proposal()
    entered, release = threading.Event(), threading.Event()
    original = server._build_unified_patch

    def pause(html, **kwargs):
        if kwargs["filename"] == "slow.html":
            entered.set()
            assert release.wait(10)
        return original(html, **kwargs)

    monkeypatch.setattr(server, "_build_unified_patch", pause)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(client.run, filename="slow.html")
        try:
            assert entered.wait(5)
            assert client.resume(first)[0] == 409
            latest = client.proposal()
        finally:
            release.set()
        assert future.result(timeout=5)[0] == 409
    assert client.resume(latest)[0] == 200
    assert client.server.retained_bytes == 0


@pytest.mark.parametrize("outcome", ["new", "expiry", "race"])
def test_verification_race(client, monkeypatch, outcome):
    srv = client.server
    pid = client.proposal()
    entered, release = threading.Event(), threading.Event()
    original = server.verify_patch

    def pause(*args):
        entered.set()
        assert release.wait(10)
        return original(*args)

    monkeypatch.setattr(server, "verify_patch", pause)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(client.resume, pid)
        try:
            assert entered.wait(5)
            assert srv.proposals[pid]["status"] == "verifying"
            assert client.resume(pid, "reject")[0] == 409
            assert client.resume(pid)[0] == 409
            if outcome == "new":
                newer = client.proposal()
            if outcome == "expiry":
                with srv.checkpoint_lock:
                    srv.proposals[pid]["expires_at"] = 0
        finally:
            release.set()
        code, _, _ = future.result(timeout=10)
    assert code == {"new": 409, "expiry": 410, "race": 200}[outcome]
    assert pid not in srv.proposals
    assert client.resume(pid)[0] == (410 if outcome == "expiry" else 409)
    if outcome == "new":
        assert client.resume(newer)[0] == 200
    assert srv.retained_bytes == 0


def test_limits(client, monkeypatch):
    srv = client.server
    monkeypatch.setattr(server, "MAX_ACTIVE_PROPOSALS", 1)
    monkeypatch.setattr(server, "MAX_THREAD_CHECKPOINTS", 2)
    monkeypatch.setattr(server, "MAX_TOMBSTONES", 2)
    pid = client.proposal()
    assert client.run("another")[0] == 503
    assert client.resume(pid, "reject")[0] == 200
    for thread in ("a", "b", "c"):
        assert client.resume(client.proposal(thread), "reject", thread)[0] == 200
    assert len(srv.thread_checkpoints) == len(srv.tombstones) == 2
    assert client.resume(pid)[0] == 404
    monkeypatch.setattr(server, "MAX_RETAINED_BYTES", 1)
    assert client.run()[0] == 503
    monkeypatch.setattr(server, "MAX_RETAINED_BYTES", len(HTML) + 16)
    assert client.run()[0] == 503
    assert srv.retained_bytes == 0


def test_connections(client, monkeypatch):
    srv = client.server
    observed = []
    handler = srv.finish_request

    def inspect_socket(request, addr):
        observed.append(request.gettimeout())
        handler(request, addr)

    monkeypatch.setattr(srv, "finish_request", inspect_socket)
    assert client.request()[0] == 200 and observed == [15.0]
    for _ in range(32):
        assert srv.slots.acquire(timeout=1)
    try:
        for _ in range(32):
            code, data, headers = client.request()
            assert code == 503 and data["error"] == "busy" and headers["Cache-Control"] == "no-store"
    finally:
        for _ in range(32):
            srv.slots.release()


def test_dual_sdk_286_frames(client):
    from ag_ui.core import Event
    from pydantic import TypeAdapter

    assert version("ag-ui-protocol") == "1.0.0"
    adapter = TypeAdapter(Event)
    frames = []
    for i in range(18):
        _, events, _ = client.run(
            html=HTML.replace("noindex", ("none", "noindex", "noindex, nofollow")[i % 3])
        )
        frames.extend(events)
        if i < 10:
            pid = events[-1]["result"]["proposal_id"]
            frames.extend(client.resume(pid, "approve" if i % 2 else "reject")[1])
    assert len(frames) == 286
    parsed = [adapter.validate_python(event) for event in frames]
    outcomes = [ev.outcome.type for ev in parsed if ev.type.value == "RUN_FINISHED"]
    assert outcomes.count("interrupt") == 18 and outcomes.count("success") == 10
    script = """
    const core = require('@ag-ui/core');
    const path = require('node:path');
    const pkg = require(path.join(path.dirname(require.resolve('@ag-ui/core')), '..', 'package.json'));
    const frames = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
    console.log(JSON.stringify([pkg.version, frames.map(e => core.EventSchemas.parse(e).type)]));
    """
    node = subprocess.run(
        ["node", "-e", script], input=json.dumps(frames), text=True, capture_output=True, timeout=30
    )
    assert node.returncode == 0, node.stderr
    assert json.loads(node.stdout) == ["0.0.47", [ev.type.value for ev in parsed]]
