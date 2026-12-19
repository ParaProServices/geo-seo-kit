import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

import pytest

from parapro_aeo_studio import mcp_bridge, security, server


def test_startup(bridge):
    token = security.generate_session_token()
    assert len(token) == 43
    for bad in (None, "", "x" * 31, "é" * 32, " " * 32):
        with pytest.raises(ValueError):
            server.AgUiBridgeServer(token=bad, mcp_bridge=bridge)
    for host in ("localhost", "0.0.0.0", "::1"):
        with pytest.raises(ValueError):
            server.AgUiBridgeServer(token=token, host=host, mcp_bridge=bridge)
        assert (
            subprocess.run(
                [sys.executable, "-m", "parapro_aeo_studio", "serve", "--host", host], timeout=10
            ).returncode
            == 2
        )
    with server.AgUiBridgeServer(
        token=token, allowed_origins={"http://localhost:3000"}, mcp_bridge=bridge
    ) as srv:
        assert srv.server_address[0] == "127.0.0.1"
        assert "http://localhost:3000" in srv.allowed_origins
    for bad in (
        "https://localhost:1",
        "http://localhost",
        "http://localhost:0",
        "http://localhost:65536",
        "http://localhost:1/",
        "http://localhost:2#x",
        "http://127.0.0.1:1?a",
        "http://other:3000",
    ):
        with pytest.raises(ValueError):
            security.validate_origin(bad)


@pytest.mark.skipif(os.name != "nt", reason="Windows exclusive bind")
def test_exclusive_loopback_bind(client):
    with socket.socket() as second:
        second.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with pytest.raises(OSError):
            second.bind(("127.0.0.1", client.port))
    assert not client.server.allow_reuse_address
    assert client.server.socket.getsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE)


@pytest.mark.parametrize("phase", ["line", "headers", "body"])
def test_request_deadline(client, monkeypatch, phase):
    monkeypatch.setattr(server, "REQUEST_TIMEOUT_SECONDS", 0.55, raising=False)
    prefix = b"POST /api/tool HTTP/1.1\r\n"
    if phase == "line":
        prefix = b"POST /"
    elif phase == "body":
        prefix += (
            f"Host: 127.0.0.1:{client.port}\r\nAuthorization: Bearer {client.token}\r\n"
            "Content-Length: 200\r\n\r\n"
        ).encode()
    with socket.create_connection(("127.0.0.1", client.port), timeout=2) as sock:
        sock.settimeout(0.1)
        sock.sendall(prefix)
        # Each read makes progress well inside the idle timeout.
        for _ in range(15):
            try:
                reply = sock.recv(1024)
            except TimeoutError:
                try:
                    sock.sendall(b"x")
                except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
                    break
            except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
                break
            else:
                assert not reply or b" 408 " in reply
                break
        else:
            pytest.fail("Partial reads extended the request deadline")
    assert client.request()[0] == 200


def test_lone_surrogate_preserves_child(client, bridge):
    initial = bridge._proc
    rid = bridge._rid
    body = {"name": "aeo_lint_html", "arguments": {"html": "\ud800"}}
    code, data, _ = client.request("/api/tool", json.dumps(body).encode())
    assert code == 400 and data["error"] == "invalid_request"
    assert bridge._proc is initial and initial.poll() is None and bridge._rid == rid
    body["arguments"]["html"] = "valid"
    assert client.request("/api/tool", body)[0] == 200
    assert bridge._proc is initial


def test_documented_safe_launch():
    readme = (Path(__file__).parents[1] / "README.md").read_text("utf-8")
    assert "geo-seo-studio serve" in readme
    assert "python -P -m parapro_aeo_studio serve" in readme
    assert "sys.path" in readme and "__main__.py" in readme


def raw(client, request):
    with socket.create_connection(("127.0.0.1", client.port), timeout=5) as sock:
        sock.sendall(request + b"\r\n\r\n")
        return sock.makefile("rb").read()


def test_auth(client):
    response = raw(
        client,
        f"GET /health HTTP/1.1\r\nHost: 127.0.0.1:{client.port}\r\n".encode() + b"Authorization: Bearer \xff",
    )
    head, body = response.split(b"\r\n\r\n")
    assert b" 401 " in head and json.loads(body)["error"] == "unauthorized"
    for auth in (True, False):
        assert client.request(auth=auth, headers={"X-Geo-Seo-Token": client.token})[0] == 401
    assert client.request()[0] == 200
    for path in (
        "/health",
        "/api/tools",
        "/ag-ui",
        "/api/tool",
        "/x",
        "/?x",
        "//",
        "/static/",
        "/static/app.js?x",
    ):
        assert client.request(path, auth=False)[0] == 401
    assert client.request("/ag-ui", {}, auth=False)[0] == 401
    for path in security.STATIC:
        assert client.request(path, {}, auth=False)[0] == 401
    expected = {client.url, f"http://localhost:{client.port}"}
    assert client.server.allowed_origins == expected
    for origin in expected:
        assert client.request(headers={"Origin": origin})[0] == 200
    for path in ("/health", "/", "/static/app.css", "/static/app.js", "/api/tool", "/ag-ui"):
        assert client.request(path, headers={"Host": "other"})[0] == 403
        for origin in ("null", "http://localhost:3000", "http://127.0.0.1:5173", "http://localhost:3001"):
            assert client.request(path, headers={"Origin": origin})[0] == 403


def test_headers(client):
    assert set(security.STATIC) == {"/", "/static/app.js", "/static/app.css"}
    responses = [client.request(path, auth=False) for path in security.STATIC]
    for code, body, headers in responses:
        assert code == 200 and client.token.encode() not in body
        assert not any(
            x in body
            for x in (
                b"http:",
                b"https:",
                b"innerHTML",
                b"insertAdjacentHTML",
                b"srcdoc",
                b"javascript:",
                b"localStorage",
                b"sessionStorage",
                b"<style",
                b"style=",
                b"<script>",
            )
        )
    for _, _, headers in [*responses, client.request(), client.run(), client.request(auth=False)]:
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Cache-Control"] == "no-store" and headers["Referrer-Policy"] == "no-referrer"
        assert "Set-Cookie" not in headers
        assert headers["Content-Security-Policy"] == (
            "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; "
            "img-src 'none'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
        )


def test_inputs(client):
    prefix = (
        f"POST /ag-ui HTTP/1.1\r\nHost: 127.0.0.1:{client.port}\r\nAuthorization: Bearer {client.token}"
    ).encode()
    assert b" 411 " in raw(client, prefix)
    for length in (b"-1", b"+2", b"NaN", b"2\r\nContent-Length: 3"):
        assert b" 400 " in raw(client, prefix + b"\r\nContent-Length: " + length)
    assert b" 413 " in raw(client, prefix + b"\r\nContent-Length: 4194305")
    for body in (b"{", b"\xff", b"[" * 4000 + b"]" * 4000, b"NaN", b"Infinity", b"-Infinity", b'{"a":1e999}'):
        assert client.request("/ag-ui", body)[0] == 400
    assert client.run(html="😀" * 1_000_000)[1][-1]["type"] == "RUN_FINISHED"


def test_cwd_isolation(tmp_path, monkeypatch):
    marker = tmp_path / "imported"
    (tmp_path / "json.py").write_text(
        f"open({str(marker)!r}, 'w').close()\nraise RuntimeError('cwd imported')", encoding="utf-8"
    )
    source = Path(server.__file__).resolve().parents[1]
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(tmp_path), str(source)]))
    proc = subprocess.run(
        [sys.executable, "-m", "parapro_aeo_studio", "--self-test"], capture_output=True, timeout=40
    )
    assert proc.returncode == 0 and b"OK 27" in proc.stdout, proc.stderr
    with_bridge = mcp_bridge.StdioMcpBridge()
    try:
        with_bridge.start()
        assert not list(Path(with_bridge._cwd.name).iterdir())
        assert with_bridge._proc.args == [sys.executable, "-P", "-m", "parapro_aeo_mcp"]
        assert len(with_bridge.tools) == 29
    finally:
        with_bridge.close()
    assert not marker.exists()


@pytest.mark.parametrize("fault", ["timeout", "desync"])
def test_rpc_recovery(monkeypatch, fault):
    bridge = mcp_bridge.StdioMcpBridge()
    bridge.start()
    initial = bridge._proc
    exchange = mcp_bridge._exchange

    def delayed(proc, message):
        if fault == "timeout":
            time.sleep(0.15)
            return {}
        # Queue an actual reply carrying a different ID before the real call.
        proc.stdin.write(b'{"jsonrpc":"2.0","method":"ping","id":9999}\n')
        proc.stdin.flush()
        return exchange(proc, message)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(mcp_bridge, "_exchange", delayed)
            if fault == "timeout":
                patch.setattr(mcp_bridge, "CALL_TIMEOUT", 0.05)
            with pytest.raises((RuntimeError, TimeoutError)):
                bridge.call_tool("aeo_lint_html", {"html": "first"})
        assert initial.poll() is not None
        assert "issues" in mcp_bridge.lint_html(bridge, "second")
        assert bridge._proc.pid != initial.pid
    finally:
        bridge.close()


def test_git_env(client, monkeypatch, tmp_path):
    pid = client.proposal()
    original = subprocess.run
    seen = []

    def inspected(*args, **kwargs):
        seen.append({k: v for k, v in kwargs["env"].items() if k.upper().startswith("GIT_")})
        return original(*args, **kwargs)

    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "Git_New_Variable", "GIT_CONFIG_COUNT"):
        monkeypatch.setenv(key, str(tmp_path))
    monkeypatch.setattr(subprocess, "run", inspected)
    assert client.resume(pid)[0] == 200
    assert seen == [dict(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")] * 3
    assert not list(tmp_path.iterdir())
