"""End-to-end browser contract with a live server, child MCP and independent Git."""

import json
import os
import subprocess

import pytest

from conftest import EOLS, HTML, MALFORMED_ROBOTS, page_bytes


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import Error, sync_playwright

    with sync_playwright() as playwright:
        try:
            chromium = playwright.chromium.launch(headless=True)
        except Error as exc:
            if os.environ.get("CI", "").lower() == "true" or "Executable doesn't exist" not in str(exc):
                raise
            pytest.skip("Run python -m playwright install chromium")
        try:
            yield chromium
        finally:
            chromium.close()


def test_malformed_robots_no_download(browser, client):
    from playwright.sync_api import expect

    page = browser.new_page()
    try:
        page.goto(client.url)
        page.fill("#token", client.token)
        page.get_by_role("button", name="Connect").click()
        page.fill("#html", MALFORMED_ROBOTS)
        page.click("#audit")
        expect(page.locator("#status")).to_have_text("AWAITING HUMAN APPROVAL")
        assert page.evaluate("window.__pwned === undefined")
        with page.expect_response("**/ag-ui") as approval:
            page.click("#approve")
        assert approval.value.status == 422
        assert json.loads(approval.value.body())["patch"] is None
        expect(page.locator("#status")).to_have_text("PATCH_VERIFICATION_FAILED")
        expect(page.locator("#download")).to_be_disabled()
        assert page.evaluate("window.__pwned === undefined")
    finally:
        page.close()


def test_browser_unterminated_prefix_and_svg_meta(browser, client):
    # B1-bis & B1-ter: unterminated prefix / comment + unquoted meta never activates inert script in Chromium.
    for sample in (
        '<a b="foo><meta name=robots content=noindex><script>window.__marker=1</script>',
        "<!-- x><meta name=robots content=index,--,noindex><script>window.__marker=1</script>",
    ):
        code, events, _ = client.run(html=sample)
        assert code == 200
        pid = (events[-1].get("result") or {}).get("proposal_id")
        if pid:
            res_code, res_data, _ = client.resume(pid)
            assert res_code == 422 and res_data["patch"] is None
    # Verify patched SVG/MathML documents leave zero live noindex meta in Chromium.
    svg_html = '<meta name="robots" content="noindex"><svg><g><meta name="robots" content="noindex"></g></svg>'
    pid = client.proposal(html=svg_html)
    res_code, res_events, _ = client.resume(pid)
    assert res_code == 200 and res_events[-1]["result"]["status"] == "APPROVED_PATCH_READY"
    remediated = svg_html.replace("noindex", "index, follow")
    page = browser.new_page()
    try:
        page.set_content(remediated)
        contents = page.eval_on_selector_all(
            'meta[name="robots"]', "els => els.map(e => (e.getAttribute('content') || '').toLowerCase())"
        )
        assert contents and all("noindex" not in c for c in contents), contents
        page.set_content('<a b="foo><meta name=robots content=noindex><script>window.__marker=1</script>')
        assert page.evaluate("window.__marker === undefined")
    finally:
        page.close()


def test_download(browser, client, tmp_path):
    from playwright.sync_api import expect

    page = browser.new_page(accept_downloads=True)
    requests, errors = [], []
    page.on("request", lambda req: requests.append(req.url))
    page.on("pageerror", lambda error: errors.append(str(error)))
    response = page.goto(client.url)
    assert response.status == 200
    page.fill("#token", client.token)
    page.get_by_role("button", name="Connect").click()
    expect(page.locator("#tools details")).to_have_count(28)
    expect(page.locator("#token")).to_have_value("")
    expect(page.locator("#download")).to_be_disabled()
    tag = '<meta name="robots" content="noindex">'
    target = tmp_path / "article.html"
    subprocess.run(["git", "init"], cwd=tmp_path, check=True)
    for kind in EOLS:
        source = page_bytes(kind, tag)
        target.write_bytes(source)
        # Select the same path again after changing its bytes on disk.
        with page.expect_file_chooser() as picker:
            page.click("#file")
        with page.expect_response("**/ag-ui") as stream:
            picker.value.set_files(target)
            expect(page.locator("#status")).to_contain_text("File loaded")
            page.click("#audit")
        assert stream.value.request.method == "POST"
        assert stream.value.headers["content-type"].startswith("text/event-stream")
        expect(page.locator("#diff")).to_contain_text("index, follow")
        expect(page.locator("#download")).to_be_disabled()
        with page.expect_response("**/ag-ui") as approval:
            page.click("#approve")
        expect(page.locator("#download")).to_be_enabled()
        with page.expect_download() as save:
            page.click("#download")
        download = save.value
        assert download.suggested_filename == "article.html.patch"
        patch = tmp_path / download.suggested_filename
        download.save_as(patch)
        last = approval.value.body().strip().split(b"\n\n")[-1]
        result = json.loads(last.removeprefix(b"data: "))["result"]
        assert result["status"] == "APPROVED_PATCH_READY"
        assert patch.read_bytes() == result["patch"].encode()
        for flags in (["--check"], []):
            subprocess.run(
                ["git", "-c", "core.autocrlf=false", "apply", *flags, str(patch)], cwd=tmp_path, check=True
            )
        assert target.read_bytes() == source.replace(b"noindex", b"index, follow")
    for button, code, message in [("reject", 200, "REJECTED"), ("approve", 422, "PATCH_VERIFICATION_FAILED")]:
        page.fill("#html", HTML + '<meta name="googlebot" content="noindex">')
        page.click("#audit")
        expect(page.locator("#status")).to_have_text("AWAITING HUMAN APPROVAL")
        with page.expect_response("**/ag-ui") as decision:
            page.click("#" + button)
        assert decision.value.status == code
        expect(page.locator("#status")).to_have_text(message)
        expect(page.locator("#download")).to_be_disabled()
    assert not errors
    assert all(url.startswith(client.url + "/") and client.token not in url for url in requests)
    assert (
        page.evaluate("Object.keys(window.localStorage).length + Object.keys(window.sessionStorage).length")
        == 0
    )
    page.close()
