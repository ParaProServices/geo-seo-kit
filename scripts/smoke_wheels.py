"""Install local wheels offline, verifying standalone MCP before Studio."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from importlib import metadata, resources, util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import venv
import zipfile


def request(method, rid=None, **params):
    message = dict(jsonrpc="2.0", method=method, params=params)
    if rid is not None:
        message["id"] = rid
    return message


def smoke(framed):
    def pack(message):
        body = json.dumps(message).encode()
        return f"Content-Length: {len(body)}\r\n\r\n".encode() + body if framed else body + b"\n"

    messages = [
        request("initialize", 1, protocolVersion="2025-11-25", capabilities={},
                clientInfo={"name": "wheel-check", "version": "1"}),
        request("notifications/initialized"),
        request("tools/list", 2),
        request("tools/call", 3, name="aeo_audit_serp_ctr",
                arguments={"rows": [dict(url="https://example.com/", clicks=1, impressions=100, position=1)]}),
        request("tools/call", 4, name="aeo_audit_conversion_readiness",
                arguments={"pages": [dict(url="https://example.com/", html="<main>Guide</main>")]}),
        request("tools/call", 5, name="aeo_analyze_cohort_retention",
                arguments={"events": [dict(user_id_hash="abcdefab00000001", engine="chatgpt",
                                           first_touch_ts="2026-01-01")], "reference_date": "2026-02-01"}),
        request("tools/call", 6, name="aeo_audit_web_credibility",
                arguments={"pages": [dict(url="https://example.com/", html="<main>Guide</main>")]}),
        request("tools/call", 7, name="aeo_audit_render",
                arguments={"html": "<dialog><p>Plan details</p></dialog>", "pricing_html": "$9",
                           "pricing_md": "Coming soon"}),
    ]
    with tempfile.TemporaryDirectory() as tmp:
        proc = subprocess.run(
            [sys.executable, "-I", "-m", "parapro_aeo_mcp"], cwd=tmp, timeout=30,
            input=b"".join(map(pack, messages)), capture_output=True, check=True,
        )
    assert not proc.stderr, proc.stderr
    stream = io.BytesIO(proc.stdout)
    for rid in range(1, 8):
        line = stream.readline()
        if framed:
            assert line.startswith(b"Content-Length: ") and stream.readline() == b"\r\n"
            line = stream.read(int(line.split(b":")[1]))
        else:
            assert line.endswith(b"\n")
        reply = json.loads(line)
        assert reply["id"] == rid and "result" in reply, reply
        result = reply["result"]
        if rid == 1:
            assert result["serverInfo"]["version"] == "1.3.0"
        elif rid == 2:
            tools = result["tools"]
            assert len(tools) == len({t["name"] for t in tools}) == 33
            assert sum(t["annotations"]["openWorldHint"] for t in tools) == 2
        else:
            assert result["isError"] is False, result
            report = json.loads(result["content"][0]["text"])
            kind = ("ctr-audit", "cro-audit", "cohort-retention", "credibility-audit", "render-audit")[rid - 3]
            assert report["schema"] == f"geo-seo-kit.{kind}.v1"
            if kind == "render-audit":
                assert {f["code"] for f in report["findings"]} == {"hidden_primary_answer", "pricing_placeholder_conflict"}
    assert not stream.read()
    print("OK 33 tools and 5 audit calls", "Content-Length" if framed else "newline")


def check_mcp():
    from parapro_aeo import ctr_audit

    assert not util.find_spec("parapro_aeo_studio")
    assert sys.prefix != sys.base_prefix and sys.flags.isolated
    assert metadata.version("geo-seo-kit") == metadata.version("geo-seo-kit-mcp") == "1.3.0"
    assert Path(ctr_audit.__file__).is_relative_to(sys.prefix)
    for filename, loader in (("ctr_curve_default.json", ctr_audit.load_ctr_curve),
                             ("serp_font_widths.json", ctr_audit.load_font_widths)):
        path = resources.files("parapro_aeo") / "data" / filename
        assert loader() == {**json.loads(path.read_text("utf-8")), "_loaded_from": filename}
    print("OK installed CTR resources", sys.version.split()[0])
    for framed in (False, True):
        smoke(framed)


def check_studio():
    assert sys.prefix != sys.base_prefix and sys.flags.isolated
    assert metadata.version("geo-seo-studio") == "1.3.0"
    assert not util.find_spec("ag_ui") and not shutil.which("node")
    executable = Path(sys.executable).with_name("geo-seo-studio" + (".exe" if os.name == "nt" else ""))
    for option, expected in (("--version", "geo-seo-studio 1.3.0"), ("--self-test", "OK 31 offline tools")):
        assert subprocess.check_output([executable, option], text=True, timeout=40).strip() == expected
    proc = subprocess.Popen([executable, "serve", "--port", "0"], stdout=subprocess.PIPE, text=True)
    with ThreadPoolExecutor(max_workers=1) as reader:
        try:
            def line():
                return reader.submit(proc.stdout.readline).result(timeout=40).rstrip()

            token = re.fullmatch(r"GEO-SEO Studio Bearer token: ([A-Za-z0-9_-]{43})", line())[1]
            port = int(re.fullmatch(r"Listening on http://127\.0\.0\.1:(\d+)", line())[1])

            def get(path, status=200, **headers):
                conn = HTTPConnection("127.0.0.1", port, timeout=10)
                try:
                    conn.request("GET", path, headers=headers)
                    response = conn.getresponse()
                    assert response.status == status
                    return response.read()
                finally:
                    conn.close()

            for path, filename in (("/", "index.html"), ("/static/app.css", "app.css"),
                                   ("/static/app.js", "app.js")):
                asset = resources.files("parapro_aeo_studio").joinpath("static", filename)
                assert get(path) == asset.read_bytes() and asset.read_bytes()
            get("/health", 401)
            health = json.loads(get("/health", Authorization="Bearer " + token))
            assert health["ok"] and health["mcp_server"]["version"] == "1.3.0"
            assert health["tools_count"] == 33 and health["offline_tools_count"] == 31
            print("OK installed Studio CLI, assets, session token, MCP and health")
        finally:
            if os.name == "nt" and proc.poll() is None:
                kill = Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"
                subprocess.run([kill, "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=10)
            proc.terminate()
            proc.wait(timeout=10)
            proc.stdout.close()


def _verify_archive_contents(wheelhouse):
    mcp_sdists = sorted(wheelhouse.glob("geo_seo_kit_mcp-*.tar.gz"))
    if mcp_sdists:
        with tarfile.open(mcp_sdists[0], "r:gz") as tf:
            names = set(tf.getnames())
        prefix = mcp_sdists[0].name.removesuffix(".tar.gz")
        for rel in ("server.json", "LICENSE", "README.md", "tests/fixtures/server_schema_contract.json"):
            assert f"{prefix}/{rel}" in names, f"missing {rel} in {mcp_sdists[0].name}"
    if sys.version_info >= (3, 12):
        setup_sdists = sorted(wheelhouse.glob("geo_seo_setup-*.tar.gz"))
        if setup_sdists:
            with tarfile.open(setup_sdists[0], "r:gz") as tf:
                names = set(tf.getnames())
            prefix = setup_sdists[0].name.removesuffix(".tar.gz")
            for rel in ("COMPATIBILITY_MATRIX.md", "LICENSE", "README.md", "MANIFEST.in",
                        "aeo_universal_setup.py", "test_aeo_universal_setup.py"):
                assert f"{prefix}/{rel}" in names, f"missing {rel} in {setup_sdists[0].name}"
        setup_wheels = sorted(wheelhouse.glob("geo_seo_setup-*.whl"))
        if setup_wheels:
            with zipfile.ZipFile(setup_wheels[0]) as zf:
                wnames = set(zf.namelist())
            assert "aeo_universal_setup.py" in wnames, f"missing module in {setup_wheels[0].name}"
            assert any(n.endswith("/METADATA") for n in wnames)
            assert any(n.endswith("/entry_points.txt") for n in wnames)
            assert any(n.endswith("/licenses/LICENSE") for n in wnames)


def smoke_wheelhouse(wheelhouse):
    _verify_archive_contents(wheelhouse)
    script = Path(__file__).resolve()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        venv.create(root / "env", with_pip=True)
        scripts = root / "env" / ("Scripts" if os.name == "nt" else "bin")
        python = scripts / ("python.exe" if os.name == "nt" else "python")
        pip = [python, "-I", "-m", "pip", "--isolated", "--disable-pip-version-check",
               "install", "--no-index", "--no-cache-dir", "--only-binary=:all:", "--find-links", wheelhouse]
        env = dict(os.environ, PATH=str(scripts), TMPDIR=tmp, TEMP=tmp, TMP=tmp)
        env.pop("PYTHONPATH", None)
        for package, phase in (("geo-seo-kit-mcp==1.3.0", "mcp"), ("geo-seo-studio==1.3.0", "studio")):
            subprocess.run([*pip, package], cwd=root, check=True, timeout=90)
            subprocess.run([python, "-I", script, "--phase", phase], cwd=root, check=True, env=env, timeout=150)
        others = ["geo-seo-cron==1.3.0"]
        if sys.version_info >= (3, 12):
            others.extend(["geo-seo-setup==1.3.0", "geo-seo-site-verify==1.3.0"])
        subprocess.run([*pip, *others], cwd=root, check=True, timeout=90)
        subprocess.run([python, "-I", "-m", "pip", "check"], cwd=root, check=True, timeout=60)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--wheelhouse", type=Path)
    parser.add_argument("--phase", choices=("mcp", "studio"), default="mcp", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.wheelhouse:
        smoke_wheelhouse(args.wheelhouse.resolve(strict=True))
    elif args.phase == "mcp":
        check_mcp()
    else:
        check_studio()
