# Playbook 3: Weekly GSC + `generativeAi` Scoreboard & Delta Loop

Track organic non-brand growth alongside Google Search Console `generativeAi` search performance without conflating anonymized query sums, web rankings, or core-update baselines.

## Key Measurement Invariants

1. **`AI_DATA_START = "2026-05-18"`**: Google Search Console `generativeAi` reporting begins `2026-05-18`. Weeks ending earlier are marked `pre_ai_data`; weeks straddling `2026-05-18` or shorter than 7 days are flagged `partial_window: true`.
2. **Strict `position`-leak guard**: GSC `generativeAi` exports do **not** report a classic `position` metric. Any `generativeAi` row, totals object, or CSV carrying `position` is rejected (`data_error` / `position_leak` in `aeo_compute_seo_scoreboard`, `ValueError` in `aeo_classify_gsc_delta`).
3. **Dimensionless AI share (`includes_brand_searches: true`)**: Because GSC anonymizes low-volume queries when querying with `dimensions=["query"]`, compute `ai_share_of_site_impressions_pct` strictly from dimensionless `ai_totals` divided by dimensionless `site_totals` — never from summed query rows.
4. **Raw GSC empty rows vs errors**: A raw GSC response carrying `responseAggregationType` (for example `"byProperty"`) with omitted or empty `rows` is a valid zero-row response (`empty_rows: true`), not a `data_error`.

## 1. Mine Conversational & Question Queries and Surface AI Blindspots

Filter exported GSC queries with the conversational (`7+` words) and question-prefix regexes, then cross-reference against AI brand-audit consensus:

```sh
geo-seo gsc mine gsc-queries.csv --json-out gsc-mined.json
geo-seo join-gsc --gsc gsc-queries.csv --brand-audit brand-audit.json --json-out join-gsc.json
```

MCP equivalents (offline): `aeo_mine_gsc_queries` and `aeo_join_gsc_ai`.

## 2. Compute the Weekly 4-Track + `tracks_ai` Scoreboard

Run `geo-seo scoreboard` locally or call `aeo_compute_seo_scoreboard` offline with weekly query exports, a ReDoS-safe `brand_regex`, optional `pages` and `ai_pages`, Track 1 `t1_regex`, Track 2 `t2_paths`, and `allowed_hosts`:

```sh
geo-seo scoreboard --weeks scoreboard-weeks.json --brand-regex "example" --t2-path /pricing --json-out scoreboard.json
```

- **`non_brand_curve`**: OLS linear regression slope (`slope_clicks_per_week`, `slope_impressions_per_week`, `r_squared`, direction) across chronologically sorted weeks.
- **`ai_search` & `ai_trend`**: Weekly `generativeAi` status, `ai_share_of_site_impressions_pct`, `partial_window`, `stale` (flags when the latest overall week lacks valid AI data), and `position_leak_detected`.
- **`tracks` (exclusive 4-track page model)**:
  - `track_1` (`category_competitor`): Pages matching `t1_regex` (defaults to `/alternatives`, `/vs`, `/solutions`, and comparison blog slugs matching `-vs-`, `alternative`, or `compared`)
  - `track_2` (`core_product`): Pages matching `t2_paths` by exact normalized path (excluding Track 1)
  - `track_3` (`other_editorial`): Remaining editorial pages not matched by Tracks 1, 2, or 4 (paired with non-brand organic query growth / off-site authority context)
  - `track_4` (`striking_distance`): Exclusive non-homepage pages (`path != "/"`) at Google overall `position` `4.0..15.0` (excluding Tracks 1 and 2)
- **`tracks_ai` (Track 1 / 2 / 3 / 4)**:
  - `track_1` & `track_2`: `ai_pages` matching `t1_regex` and exact normalized `t2_paths` (exclusive)
  - `track_4`: Non-homepage `ai_pages` (excluding Tracks 1 and 2) joined with overall `pages` by normalized URL/path to inherit `overall_position` (`4.0..15.0`), reporting matched vs unmatched AI pages
  - `track_3`: Remaining editorial `ai_pages` (including homepage and pages outside `4.0..15.0` or without an overall position match)

## 3. Triage Click Drops (`overall` vs `generativeAi`)

Classify GSC Compare Pages exports into `POSITION`, `DEMAND`, `CTR_AIO`, `GAIN`, `FLAT`, or `MIXED` buckets with Google Search Status Dashboard rollout overlay and baseline-overlap warnings:

```sh
geo-seo gsc-delta compare-pages.csv --baseline-end 2026-12-01 --compare-start 2026-12-02 --compare-end 2026-12-16 --json-out delta.json
```

In MCP (`aeo_classify_gsc_delta`):
- Use `"scope": "overall"` (default) for classic web search exports (`clicks`, `impressions`, `position`).
- Use `"scope": "generativeAi"` for AI search exports (`clicks`, `impressions` only — strict `position_leak` rejection) plus optional dimensionless `ai_totals_before`/`ai_totals_after`/`site_totals_before`/`site_totals_after` to track AI share delta in percentage points.
- If `baseline_overlap_warnings` is non-empty, re-export a clean pre-update baseline ending on or before `recommended_baseline_end` before making structural page edits.
