import shutil
import subprocess

import pytest

from conftest import EOLS, HTML, page_bytes
from parapro_aeo_studio import remediation as rem

DATE = "unavailable_after: 25 Jun 2030 15:00:00 GMT"
DIRECTIVES = [
    ("noindex " + DATE, DATE),
    ("noindex max-snippet: -1", "max-snippet: -1"),
    ("noindex max-snippet:-1", "max-snippet:-1"),
    ("noindex, " + DATE, DATE),
]


@pytest.mark.parametrize("kind", EOLS)
@pytest.mark.parametrize("before,after", DIRECTIVES)
def test_exact_apply(client, kind, before, after, tmp_path):
    tag = '<meta name="robots" content="{}">'
    source = page_bytes(kind, tag.format(before))
    pid = client.proposal(html=source.decode(), filename="docs/a.html")
    status, events, _ = client.resume(pid)
    assert status == 200, events
    result = events[-1]["result"]
    assert result["status"] == "APPROVED_PATCH_READY" and result["post_patch_lint_verified"]
    assert not result["outbound_dispatched"]
    target = tmp_path / "docs" / "a.html"
    target.parent.mkdir()
    target.write_bytes(source)
    for args in (["init"], ["apply", "--check"], ["apply"]):
        subprocess.run(
            ["git", "-c", "core.autocrlf=false", *args],
            cwd=tmp_path,
            check=True,
            input=result["patch"].encode(),
        )
    assert target.read_bytes() == page_bytes(kind, tag.format("index, " + after))


def test_robots_only():
    other = (
        '<title>a"><script>alert(1)</script></title><meta name="googlebot" content="nosnippet">'
        '<!--<meta name=robots content=noindex>--><script>"<meta name=robots content=none>"</script>'
    )
    tag = "<META data-x='content=noindex >' name=robots content=noindex>"
    after, patch = rem._build_unified_patch(other + tag)
    assert after == other + tag.replace("content=noindex>", 'content="index">')
    assert after.count("<script>") == other.count("<script>")
    assert "example.com" not in patch
    assert rem._build_unified_patch(other) == (other, "")


@pytest.mark.parametrize(
    "filename",
    [
        "",
        "a\n",
        "a\r",
        "\0",
        "x:ads",
        "a/../b",
        ".",
        "./a",
        "a//b.html",
        "a/",
        "-x.html",
        ".git/config",
        "a/.GiT/b",
        "x.html.",
        "C:/a",
        "x\\b",
        "/a",
        "a./b",
        "NUL.html",
    ],
)
def test_filename(client, filename):
    with pytest.raises(ValueError):
        rem._build_unified_patch(HTML, filename=filename)
    assert client.run(filename=filename)[0] == 400


def refused(response):
    code, data, _ = response
    assert code == 422 and data["status"] == "PATCH_VERIFICATION_FAILED", data
    assert data["patch"] is None and data["outbound_dispatched"] is False
    assert not data["post_patch_lint"]["ok"]
    return data["post_patch_lint"]


def test_non_target_and_parameter(client):
    html = HTML.replace("noindex", "max-image-preview: none noindex")
    result = client.resume(client.proposal(html=html))[1][-1]["result"]
    assert "index, max-image-preview: none" in result["patch"]
    refused(client.resume(client.proposal(html=HTML + '<meta name="googlebot" content="noindex">')))
    assert client.run(html="x" * 1_000_001)[0] == 413


@pytest.mark.parametrize("fault", ["missing", "timeout", "exit", "oversize", "extra", "corrupt"])
def test_git_refusal(client, monkeypatch, fault):
    pid = client.proposal()
    proposal = client.server.proposals[pid]
    if fault == "missing":
        monkeypatch.setattr(shutil, "which", lambda name: None)
    elif fault in ("timeout", "exit"):

        def fail(*args, **kwargs):
            assert kwargs["timeout"] == 15
            if fault == "timeout":
                raise subprocess.TimeoutExpired("git", 15)
            raise subprocess.CalledProcessError(1, "git")

        monkeypatch.setattr(subprocess, "run", fail)
    elif fault == "oversize":
        proposal["original_html_bytes"] = b"x" * 1_000_001
    elif fault == "extra":
        proposal["patch"] += "--- /dev/null\n+++ b/other\n@@ -0,0 +1 @@\n+x\n"
    else:
        proposal["patch"] = "invalid"
    refused(client.resume(pid))


@pytest.mark.parametrize(
    "reply",
    [
        {"isError": True, "data": {"issues": []}},
        {},
        {"isError": False, "data": {}},
        {"isError": False, "data": {"issues": "ok"}},
        {"isError": False, "data": {"issues": [None]}},
    ],
)
def test_invalid_lint(client, bridge, monkeypatch, reply):
    pid = client.proposal()
    monkeypatch.setattr(bridge, "call_tool", lambda *_: reply)
    refused(client.resume(pid))


@pytest.mark.parametrize(
    "value",
    [
        '"noindex ' + DATE + '"',
        '"noindex max-snippet: -1"',
        '"noindex max-snippet:-1"',
        '"max-snippet:-1 none"',
        "noindex",
    ],
)
def test_mutate_patch_only(client, value):
    html = f"<meta name=robots content={value}>"
    pid = client.proposal(html=html)
    proposal = client.server.proposals[pid]
    proposal["patch"] = rem._emit_git_unified_diff(html, html + "\n", filename="page.html")
    audit = refused(client.resume(pid))
    assert audit["git_apply_rc"] == 0 and audit["git_apply_check_rc"] == 0
    assert not audit["applied_bytes_match_expected"]
    assert audit["surviving_noindex_or_none"] and audit["robots_restricted_in_lint"]


def test_consistently_broken(client, monkeypatch, bridge):
    pid = client.proposal()
    proposal = client.server.proposals[pid]
    broken = HTML.replace("noindex", "max-snippet:-1 none")
    proposal["patch"] = rem._emit_git_unified_diff(HTML, broken, filename="page.html")
    proposal["expected_remediated_bytes"] = broken.encode()
    monkeypatch.setattr(bridge, "call_tool", lambda *_: {"isError": False, "data": {"issues": []}})
    assert refused(client.resume(pid))["surviving_noindex_or_none"]
