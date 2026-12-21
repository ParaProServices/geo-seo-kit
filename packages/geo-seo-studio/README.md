# GEO-SEO Studio

Studio reviews UTF-8 HTML locally and exports a unified Git patch for robots meta
directives. It never edits the source file. Python 3.11+ runs the server and its
two pinned sibling packages. Git on PATH is required for approvals.

## Quickstart

```sh
python -m pip install geo-seo-studio==1.1.0
geo-seo-studio --self-test
geo-seo-studio serve
```

Install Studio from a trusted directory. Inside an untrusted website directory,
use `geo-seo-studio serve` or `python -P -m parapro_aeo_studio serve`.
Bare `python -m` puts the current directory on `sys.path` before `__main__.py`
runs, so Python can import code from the website during startup.

Open the printed loopback URL and paste the terminal's Bearer token. Open a file
to retain its exact line endings, set its relative path in your repository,
then choose **Review page**. Pasting or editing text normalizes line endings to
LF. Review the diff before approving. Only a verified approval enables
**Download .patch**. Rejecting discards the proposal. Check the downloaded file
against your own checkout with `git apply --check article.html.patch`.

The default port is 8765. Use `--port 0` to choose a free port. By default Studio
prints a fresh 43-character token. To supply one through the environment, use
`--token-env GEO_SEO_STUDIO_TOKEN` with a random ASCII Bearer value at least
32 characters long. Missing or invalid values stop startup. Keep the terminal
private. Stop Studio with Ctrl+C to discard the session.

## Loopback and offline boundary

Studio binds only to `127.0.0.1`. The Host must be that address or `localhost`
with the actual port. An absent Origin is accepted. Supplied origins must match
one of those HTTP origins or a strictly validated `--allowed-origin` loopback
HTTP origin with an explicit port. Only GET of `/`, `/static/app.js` and
`/static/app.css` is public. Every API call needs `Authorization: Bearer <token>`.
There are no cookies, URL tokens, browser storage, remote assets or inline code.
The UI holds the token in memory. Use a trusted local machine and Python and Git
installations. Do not expose the service through a proxy.

Studio dispatches no outbound network calls. It queries the installed MCP child
over stdio and exposes only the 28 tools with explicit offline annotations.
URL lint and source freshness are always denied. HTML is treated as text. Git
works in a disposable directory with inherited Git settings removed. Studio
only changes bare noindex and none directives on robots meta tags. Other
directives, including bot-specific rules, can still cause verification to fail.

## AG-UI 1.0.0 API

Use authenticated GET `/health` and GET `/api/tools` to inspect the child and
catalog. POST `/api/tool` takes a JSON object with `name` and `arguments`.
Unknown or network tools return 403. POST `/ag-ui` takes JSON and returns
`text/event-stream`. Each data frame contains one JSON event.

```json
{"threadId":"article","runId":"audit","state":{"filename":"article.html","html":"<meta name=robots content=noindex>"},"messages":[],"tools":[],"context":[],"forwardedProps":{}}
```

A run streams state, tool calls and results, then a success or interrupt
`RUN_FINISHED.outcome`. A failed stream ends with `RUN_ERROR`. Read the
`CUSTOM` event named `hitl_interrupt` for `value.unified_diff`, expiry and
proposal ID. Resume with a new run ID on the same thread, supplying the
original run ID and returned proposal ID. Use `reject` to decline.

```json
{"threadId":"article","runId":"decision","state":{},"messages":[],"tools":[],"context":[],"forwardedProps":{"resume":{"proposal_id":"returned-id","run_id":"audit","decision":"approve"}}}
```

`APPROVED_PATCH_READY` returns the exact patch after scratch Git check, apply,
byte comparison, MCP lint and a second robots inspection. `REJECTED` and
HTTP 422 `PATCH_VERIFICATION_FAILED` return a null patch. Outbound dispatch is
always false. A new run supersedes any open proposal on the same thread,
including one under verification. Unknown IDs return 404, consumed or
superseded IDs 409, expired IDs 410 and capacity exhaustion 503. The most
recent 4,096 terminal IDs are retained. The default TTL is 300 seconds.
Set `--proposal-ttl` or `state.proposal_ttl_seconds` within 5–3600 seconds.
HTML is capped at 1,000,000 characters and the entire raw JSON body at
4,194,304 bytes, including escapes. Either overflow returns 413.

## Verification

From the repository root, install the local siblings and test dependencies in
a clean environment. Node and both SDKs are for verification only.

```sh
python -m pip install ./packages/geo-seo-kit ./packages/geo-seo-mcp "./packages/geo-seo-studio[agui]" pytest playwright==1.65.3
python -m playwright install chromium
npm install --prefix "$RUNNER_TEMP/studio-sdk" --ignore-scripts @ag-ui/core@0.0.47
NODE_PATH="$RUNNER_TEMP/studio-sdk/node_modules" CI=true python -m pytest packages/geo-seo-studio/tests
```

Set `RUNNER_TEMP` to a writable scratch directory first. Python
`ag-ui-protocol==1.0.0` checks full outcomes and the Node SDK checks base
events across 286 live frames. Playwright uses real headless Chromium and
checks downloaded bytes with Git for LF, missing final newline, CRLF, mixed
LF/CRLF and lone CR. CI requires Chromium. The runtime has no Node or SDK
requirement.
