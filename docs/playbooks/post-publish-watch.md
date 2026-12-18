# Playbook 4: Post-Publish Watch & Rollback Guard

After publishing or updating high-value pages, verify HTML integrity immediately and evaluate traffic regressions only after Google Search Console's 3-day reporting lag has settled.

## Why Strict Lag & Error Separation Matter

- **No premature rollback alerts**: GSC data typically lags by 3 days (`gsc_lag_days=3`). For a 7-day post-publish window (`window_days=7`), settled data is not complete until `shipped_at + 10 days` (`ready_date`). Use `shipped_at` (canonical ISO `YYYY-MM-DD`) in both CLI watch baselines and MCP watch items; `published_at` and `published_date` are accepted aliases (conflicting date values are rejected). Before `ready_date`, both `geo-seo watch` and `aeo_evaluate_publish_watch` report `status: "waiting_for_data"` — even if raw exported current clicks/impressions are `0`.
- **No silent zeroes on fetch failures**: Supplying `gsc_error` or `ai_gsc_error` produces explicit `status: "data_error"` alerts (`gsc_data_error` / `ai_gsc_data_error`) instead of treating failed fetches as zero traffic.
- **Independent `generativeAi` monitoring**: A page can hold steady in overall web search while losing AI search clicks or impressions. `aeo_evaluate_publish_watch` evaluates `baseline_ai_*` / `current_ai_*` independently and prefixes every AI alert with `"AI "`.

## Step 1: Day-0 Offline HTML & Metadata Check

Capture rendered HTML for each newly published or edited URL and pass it into `aeo_evaluate_publish_watch` (along with `expected_title` and optional `expected_canonical`):

- Verifies `<title>` presence and exact match against `expected_title` while ignoring nested `<svg><title>` icon labels.
- Verifies `<meta name="description">` and `<link rel="canonical">`.
- Validates every `<script type="application/ld+json">` block for strict JSON syntax.
- Rejects malformed HTML markup cleanly with `isError: true` (never a JSON-RPC internal error).

Combine with `aeo_lint_html` and `aeo_audit_schema` before shipping, and `geo-seo ci-gate` in pull requests. For CLI watch runs, create a `watch-baseline.json` array using canonical `shipped_at` (or accepted aliases `published_at` / `published_date`) and run an offline dry-run before the 3-day lag clears:

```json
[
  {
    "url": "https://example.com/guide",
    "shipped_at": "2026-06-14",
    "expected_title": "Example Guide",
    "baseline_clicks_7d": 120,
    "baseline_impr_7d": 4200,
    "current_clicks_7d": 0,
    "current_impr_7d": 0
  }
]
```

```sh
geo-seo watch --baseline watch-baseline.json --dry-run --as-of 2026-06-15 --json-out watch-report.json
```

## Step 2: Day 10+ Complete-Window Traffic Evaluation

Once `as_of >= ready_date` (`shipped_at + window_days + gsc_lag_days`, with `published_at` / `published_date` accepted as aliases), re-run `geo-seo watch` or `aeo_evaluate_publish_watch` with 7-day pre-publish baselines and settled 7-day post-publish totals for both overall (`baseline_clicks_7d`, `current_clicks_7d`, `baseline_impr_7d`, `current_impr_7d`) and `generativeAi` (`baseline_ai_clicks_7d`, `current_ai_clicks_7d`, `baseline_ai_impr_7d`, `current_ai_impr_7d`):

```sh
geo-seo watch --baseline watch-baseline.json --as-of 2026-06-24 --window-days 7 --gsc-lag-days 3 --drop-threshold 25 --json-out watch-report.json
```

| Status | Trigger | Recommended Action |
| --- | --- | --- |
| `waiting_for_data` | `as_of < ready_date`, `window_complete: false`, or publish date (`shipped_at`/`published_at`/`published_date`) omitted without explicit `window_complete: true` | Wait until `ready_date` (or supply a publish date / explicit `window_complete: true`); do not roll back on partial or undated data |
| `data_error` | `gsc_error` or `ai_gsc_error` set, or required baseline/current traffic metrics omitted on a complete window | Fix export/API credential, quota, or missing-metric issue and re-run |
| `rollback_alert` | Complete window with baseline > 0 and confirmed `0` current clicks & impressions (`rollback_recommended: true`) | Immediately inspect HTTP status (`status_code`), `robots.txt`, `noindex`, canonical tag, and consider reverting the deploy |
| `alert` | Complete window drop `>= drop_threshold_pct` (default `25.0%`), HTTP `>= 400`, or HTML/JSON-LD defect | Run `aeo_classify_gsc_delta` (check whether loss is `POSITION`, `DEMAND`, or `CTR_AIO`) and fix any HTML/schema regression |
| `ok` | HTML healthy and traffic within threshold | Archive baseline snapshot with `aeo_check_source_freshness` (if tracking primary sources) and close the watch item |
