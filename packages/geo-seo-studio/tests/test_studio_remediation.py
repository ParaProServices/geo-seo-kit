import os
from pathlib import Path
import shutil
import subprocess

import pytest

from conftest import EOLS, HTML, MALFORMED_ROBOTS, page_bytes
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
    assert after == other + tag.replace("content=noindex>", "content=index>")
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


def test_malformed_robots_refused(client):
    refused(client.resume(client.proposal(html=MALFORMED_ROBOTS)))
    assert rem._build_unified_patch(MALFORMED_ROBOTS) == (MALFORMED_ROBOTS, "")


def test_malformed_robots_independent_of_lint(client, bridge, monkeypatch):
    monkeypatch.setattr(bridge, "call_tool", lambda *_: {"isError": False, "data": {"issues": []}})
    for prefix in ("", HTML):
        refused(client.resume(client.proposal(html=prefix + MALFORMED_ROBOTS)))


@pytest.mark.parametrize(
    "suffix", ['"a="b', "'x", "=x", "<x", "`x", " data-x=bad`value", " / junk", " id=a ID=b"]
)
def test_malformed_attribute_walk(suffix):
    html = f"<meta name=robots content=noindex{suffix}>"
    assert rem._build_unified_patch(html) == (html, "")


@pytest.mark.parametrize("comment", ["<!-->", "<!--->", "<!-- x --!>"])
def test_abrupt_comment(client, comment):
    tag = '<meta name="robots" content="noindex">'
    assert rem._build_unified_patch(comment + tag)[0] == comment + tag.replace("noindex", "index, follow")
    # A later normal comment must not swallow the intervening live directive.
    html = comment + tag + "<!-- end -->"
    after, _ = rem._build_unified_patch(html)
    assert after == html.replace("noindex", "index, follow")
    pid = client.proposal(html=tag + html)
    assert client.server.proposals[pid]["expected_remediated_bytes"] == (tag + html).replace(
        "noindex", "index, follow"
    ).encode()
    assert client.resume(pid)[0] == 200


@pytest.mark.parametrize(
    "container",
    [
        "<template><template></template>{}</template>",
        "<template/>{}</template>",
        "<noembed>{}</noembed>",
        "<noembed/>{}</noembed>",
        "<noframes>{}</noframes>",
        "<noframes/>{}</noframes>",
        "<plaintext></plaintext>{}",
        """<script>const s = '<!--<script></script>{}';</script>""",
    ],
)
def test_inert_meta(container):
    tag = '<meta name="robots" content="noindex">'
    inert = container.format(tag)
    assert rem._build_unified_patch(inert) == (inert, "")
    assert not rem._MetaTagSpanLocator(inert).restricted
    if not container.startswith("<plaintext>"):
        after, _ = rem._build_unified_patch(inert + tag)
        assert after == inert + tag.replace("noindex", "index, follow")


@pytest.mark.parametrize(
    "html_template",
    [
        '<meta name="robots" content="noindex"><svg><g>{0}</g></svg>',
        "<svg><title>{0}</title></svg>",
        "<svg><style>{0}</style></svg>",
        "<svg><textarea>{0}</textarea></svg>",
        "<svg><script>{0}</script></svg>",
        "<svg><p>{0}",
        "<math><mtext>{0}</mtext></math>",
        '<meta name="robots" content="noindex"><svg><foreignObject><p></p></foreignObject><title>{0}</title></svg>',
        '<meta name="robots" content="noindex"><![CDATA[>{0}]]>',
        '<meta name="robots" content="noindex"><svg><desc><svg><title>{0}</title></svg></desc></svg>',
        '<meta name="robots" content="noindex"><svg><foreignObject><svg><style>{0}</style></svg></foreignObject></svg>',
        '<meta name="robots" content="noindex"><svg><foreignObject><math><textarea>{0}</textarea></math></foreignObject></svg>',
        '<meta name="robots" content="noindex"><svg><foreignObject><svg><script>{0}</script></svg></foreignObject></svg>',
        '<meta name="robots" content="noindex"><svg><foreignObject><svg><plaintext>{0}',
        '<meta name="robots" content="noindex"><svg><foreignObject><svg><foreignObject></foreignObject><title>{0}</title></svg></foreignObject></svg>',
        '<meta name="robots" content="noindex"><math><desc><style>{0}</style></desc></math>',
        '<meta name="robots" content="noindex"><svg><annotation-xml><title>{0}</title></annotation-xml></svg>',
        '<meta name="robots" content="noindex"><math><annotation-xml><script>{0}</script></annotation-xml></math>',
        '<meta name="robots" content="noindex"><math><annotation-xml><title>{0}</title></annotation-xml></math>',
        '<meta name="robots" content="noindex"><math><foreignObject><title>{0}</title></foreignObject></math>',
        '<meta name="robots" content="noindex"><math><mi><b>x</b></mi><title>{0}</title></math>',
        '<meta name="robots" content="noindex"><svg><title><b>x</b></title><style>{0}</style></svg>',
        '<meta name="robots" content="noindex"><svg><math><annotation-xml encoding="text/html"><title>{0}</title></annotation-xml></math></svg>',
        '<meta name="robots" content="noindex"><math><annotation-xml encoding="application/xhtml+xml"><p></p></annotation-xml><style>{0}</style></math>',
        '<meta name="robots" content="noindex"><svg><title/><style>{0}</style></svg>',
        '<meta name="robots" content="noindex"><math><mi><malignmark><style>{0}</style></malignmark></mi></math>',
        '<meta name="robots" content="noindex"><math><mi><mglyph><title>{0}</title></mglyph></mi></math>',
        '<meta name="robots" content="noindex"><math><ms><mglyph><textarea>{0}</textarea>',
        '<meta name="robots" content="noindex"><math><annotation-xml encoding="text/html "><style>{0}</style></annotation-xml></math>',
        '<meta name="robots" content="noindex"><math><annotation-xml encoding=" text/html"><style>{0}</style></annotation-xml></math>',
        '<meta name="robots" content="noindex"><math><annotation-xml><svg><mi><title>{0}</title></mi></svg></annotation-xml></math>',
        '<meta name="robots" content="noindex"><math><annotation-xml><svg><annotation-xml encoding="text/html"><style>{0}</style>',
        '<meta name="robots" content="noindex"><svg><desc><svg></desc></svg></desc><math><desc><style>{0}</style></desc></math>',
    ],
)
def test_foreign_content_meta_not_ignored(client, html_template):
    tag = '<meta name="robots" content="noindex">'
    html = html_template.format(tag)
    assert rem._MetaTagSpanLocator(html).restricted
    after, patch = rem._build_unified_patch(html)
    assert patch and not rem._MetaTagSpanLocator(after).restricted
    assert after == html.replace("noindex", "index, follow")


@pytest.mark.parametrize(
    "html",
    [
        '<meta name="robots" content="noindex"><svg></p><![CDATA[><meta name="robots" content="noindex">]]>',
        '<meta name="robots" content="noindex"><svg><desc><p></desc><![CDATA[><meta name="robots" content="noindex">]]>',
        '<meta name="robots" content="noindex"><table><svg><desc><td></desc><![CDATA[><meta name="robots" content="noindex">]]>',
        '<meta name="robots" content="noindex"><svg></p><title><!--</title><meta name="robots" content="noindex">-->',
        '<meta name="robots" content="noindex"><svg></p><title><a x="</title><meta name="robots" content="noindex">">',
        "<meta name=\"robots\" content=\"noindex\"><meta name=robots content=noindex,\x0bx='>",
        "<meta name=\"robots\" content=\"noindex\"><meta name=robots content=noindex,\x1cx='>",
        "<meta name=\"robots\" content=\"noindex\"><meta name=robots content=noindex,\x1fx='>",
        "<meta name=\"robots\" content=\"noindex\"><meta name=robots content=noindex,\x85x='>",
        "<meta name=\"robots\" content=\"noindex\"><meta name=robots content=noindex,\xa0x='>",
        "<meta name=\"robots\" content=\"noindex\"><meta name=robots content=noindex,\u2028x='>",
        "<meta name=\"robots\" content=\"noindex\"><svg></p><![CDATA[><meta name=robots content=noindex,\x0bx='>]]>",
        '<meta name="robots" content="noindex"><svg></p><title><!--</title><meta  =\rcontent=none&#x2C;x\rname = robots >"\'>-->',
    ],
)
def test_foreign_content_desync_fails_closed(client, html):
    code, events, _ = client.run(html=html)
    assert code == 200
    pid = (events[-1].get("result") or {}).get("proposal_id")
    assert pid
    res_code, res_body, _ = client.resume(pid)
    refused((res_code, res_body, {}))


@pytest.mark.parametrize(
    "html",
    [
        "<meta name=\"robots\" content=\"noindex\"><p a=b\x1cx='><meta name=robots content=noindex><i t='>",
        "<meta name=\"robots\" content=\"noindex\"><p a=b\x0bx='><meta name=robots content=noindex><i t='>",
        "<meta name=\"robots\" content=\"noindex\"><p a=b\xa0x='><meta name=robots content=noindex><i t='>",
        "<meta name=\"robots\" content=\"noindex\"><body a=b\u3000x='><meta name=robots content=noindex><i t='>",
    ],
)
def test_host_tag_non_html_whitespace_never_leaves_noindex(client, html):
    code, events, _ = client.run(html=html)
    assert code == 200
    pid = (events[-1].get("result") or {}).get("proposal_id")
    assert pid
    expected = client.server.proposals[pid]["expected_remediated_bytes"].decode()
    res_code, res_body, _ = client.resume(pid)
    if res_code == 200:
        assert "noindex" not in expected.lower()
        assert not rem._has_conservative_foreign_robots(expected)
    else:
        refused((res_code, res_body, {}))


def test_conservative_meta_scan_linear_time():
    import time

    blob = '<meta name="robots" content="index, follow"><svg></svg>' + ("<meta a " * 16_000)
    t0 = time.monotonic()
    assert not rem._has_conservative_foreign_robots(blob)
    elapsed = time.monotonic() - t0
    assert elapsed < 1.0, f"Conservative meta scan took {elapsed:.3f}s (expected linear < 1.0s)"


@pytest.mark.parametrize(
    "html",
    [
        "<!-- x><meta name=robots content=index,--,noindex><script>window.__marker=1</script>",
        "<!-- x><meta name=robots content=index,--!,noindex><script>window.__marker=1</script>",
        "<!-- x><meta name=robots content=index,--,none><script>window.__marker=1</script>",
        "<svg><![CDATA[ x><meta name=robots content=index,]],noindex><script>window.__marker=1</script>",
        '<meta name="robots" content="noindex"><!-- x><meta name=robots content=index,--,noindex><script>window.__marker=1</script>',
    ],
)
def test_unquoted_never_synthesizes_comment_or_cdata_close(client, html):
    updated, patch = rem._build_unified_patch(html)
    assert "-->" not in updated and "--!>" not in updated and "]]>" not in updated
    code, events, _ = client.run(html=html)
    assert code == 200
    pid = (events[-1].get("result") or {}).get("proposal_id")
    if pid:
        res_code, res_body, _ = client.resume(pid)
        if html.startswith('<meta name="robots" content="noindex">'):
            # On Python 3.12+ the first valid meta may patch while the unterminated comment stays intact;
            # on Python 3.11 the suspicious prefix refuses approval (422). Either way, no terminator is synthesized.
            if res_code == 200:
                out_patch = res_body[-1]["result"]["patch"]
                assert "-->" not in out_patch and "--!>" not in out_patch and "]]>" not in out_patch
            else:
                refused((res_code, res_body, {}))
        else:
            refused((res_code, res_body, {}))
    else:
        assert not patch


@pytest.mark.parametrize(
    "prefix",
    [
        '<a b="foo>',
        '<p><a href="x>',
        '<a b\x00="x>',
        '<a\x0cb="x>',
        '<a <b="x>',
    ],
)
def test_unterminated_prefix_never_adds_quotes_or_approves(client, prefix):
    html = f"{prefix}<meta name=robots content=noindex><script>window.__marker=1</script>"
    updated, patch = rem._build_unified_patch(html)
    # Never introduces quotes into unquoted content values.
    assert 'content="index"' not in updated
    assert "content='index'" not in updated
    code, events, _ = client.run(html=html)
    assert code == 200
    pid = (events[-1].get("result") or {}).get("proposal_id")
    if pid:
        refused(client.resume(pid))
    else:
        assert not patch


def test_script_escape_closes_before_live_meta():
    script = '<script>const s = "<!--><script>";</script>'
    assert rem._build_unified_patch(script + HTML)[0] == script + HTML.replace("noindex", "index, follow")


def test_git_ignores_launch_directory(client, monkeypatch, tmp_path):
    real_git = Path(shutil.which("git")).resolve()
    pid = client.proposal()
    stub = tmp_path / ("git.exe" if os.name == "nt" else "git")
    stub.touch(mode=0o755)
    monkeypatch.chdir(tmp_path)
    unsafe = ["", ".", str(tmp_path), str(tmp_path / ".." / tmp_path.name)]
    monkeypatch.setenv("PATH", os.pathsep.join([*unsafe, os.environ["PATH"]]))
    run = subprocess.run
    commands = []

    def checked_run(argv, **kwargs):
        commands.append(argv[0])
        assert Path(argv[0]).is_absolute() and Path(argv[0]).resolve() == real_git
        return run(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", checked_run)
    assert client.resume(pid)[0] == 200, commands
    assert len(commands) == 3
    assert Path(rem._resolve_safe_git_executable()) == real_git
    monkeypatch.setenv("PATH", os.pathsep.join(unsafe))
    assert rem._resolve_safe_git_executable() is None
    refused(client.resume(client.proposal()))
    assert len(commands) == 3


def test_git_ignores_relative_and_non_executable_entries(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    relative = tmp_path / "relative"
    relative.mkdir()
    (relative / ("git.exe" if os.name == "nt" else "git")).touch(mode=0o755)
    other = tmp_path / "other"
    other.mkdir()
    for name in ("git.bat", "git.cmd", "git"):
        (other / name).touch(mode=0o600)
    entries = ["relative", str(other)]
    if os.name == "nt":
        entries.append(os.path.splitdrive(str(relative))[1])
    monkeypatch.setenv("PATH", os.pathsep.join(entries))
    assert rem._resolve_safe_git_executable() is None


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
        monkeypatch.setenv("PATH", "")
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
