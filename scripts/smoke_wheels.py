"""Run with the isolated wheel environment's Python (-I), on either host OS."""

from importlib import metadata, resources
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from parapro_aeo import ctr_audit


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
    ]
    with tempfile.TemporaryDirectory() as tmp:
        proc = subprocess.run(
            [sys.executable, "-I", "-m", "parapro_aeo_mcp"], cwd=tmp, timeout=30,
            input=b"".join(map(pack, messages)), capture_output=True, check=True,
        )
    assert not proc.stderr, proc.stderr
    stream = io.BytesIO(proc.stdout)
    for rid in range(1, 6):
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
            assert result["serverInfo"]["version"] == "0.6.0"
        elif rid == 2:
            tools = result["tools"]
            assert len(tools) == len({t["name"] for t in tools}) == 29
            assert sum(t["annotations"]["openWorldHint"] for t in tools) == 2
        else:
            assert result["isError"] is False, result
            report = json.loads(result["content"][0]["text"])
            kind = ("ctr-audit", "cro-audit", "cohort-retention")[rid - 3]
            assert report["schema"] == f"geo-seo-kit.{kind}.v1"
    assert not stream.read()
    print("OK 29 tools and 3 analytics calls", "Content-Length" if framed else "newline")


if __name__ == "__main__":
    assert sys.prefix != sys.base_prefix and sys.flags.isolated
    assert metadata.version("geo-seo-kit") == metadata.version("geo-seo-kit-mcp") == "0.6.0"
    assert Path(ctr_audit.__file__).is_relative_to(sys.prefix)
    for filename, loader in (("ctr_curve_default.json", ctr_audit.load_ctr_curve),
                             ("serp_font_widths.json", ctr_audit.load_font_widths)):
        path = resources.files("parapro_aeo") / "data" / filename
        assert loader() == {**json.loads(path.read_text("utf-8")), "_loaded_from": filename}
    print("OK installed CTR resources", sys.version.split()[0])
    for framed in (False, True):
        smoke(framed)
