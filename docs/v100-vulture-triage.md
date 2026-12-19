# Vulture triage for 1.0.0

The initial production scan at `546e249` used Vulture 2.16 at 60% confidence with tests excluded. Each of its 96 findings has a row below. Line numbers refer to that snapshot. Removing the unused symmetric scorer also exposed its private raw scorer, listed last.

`tests/test_v100_triage.py` checks removed symbols, HTML limits and the demand threshold. `scripts/check_v100_ci_guards.py` scans production sources with `scripts/vulture_whitelist.py`. The whitelist groups repeated diagnostics by identifier because Vulture matches names across modules.

| Source | Candidate | Disposition | Evidence |
| --- | --- | --- | --- |
| `packages/geo-seo-cron/src/parapro_aeo_langgraph/collect.py:87` | `_page_from_lint` | delete | The collector consumes both values from _parse_lint_pages directly. |
| `packages/geo-seo-cron/src/parapro_aeo_langgraph/graph.py:25` | `fingerprints` | whitelist | State schema field accessed by mapping key during graph execution or serialization. |
| `packages/geo-seo-cron/src/parapro_aeo_langgraph/graph.py:26` | `freshness_diff` | whitelist | State schema field accessed by mapping key during graph execution or serialization. |
| `packages/geo-seo-cron/src/parapro_aeo_langgraph/graph.py:27` | `lint_findings` | whitelist | State schema field accessed by mapping key during graph execution or serialization. |
| `packages/geo-seo-cron/src/parapro_aeo_langgraph/graph.py:28` | `claim_conflicts` | whitelist | State schema field accessed by mapping key during graph execution or serialization. |
| `packages/geo-seo-cron/src/parapro_aeo_langgraph/graph.py:29` | `accuracy_findings` | whitelist | State schema field accessed by mapping key during graph execution or serialization. |
| `packages/geo-seo-cron/src/parapro_aeo_langgraph/graph.py:30` | `sov_summary` | whitelist | State schema field accessed by mapping key during graph execution or serialization. |
| `packages/geo-seo-cron/src/parapro_aeo_langgraph/graph.py:31` | `budget_steps_used` | whitelist | State schema field accessed by mapping key during graph execution or serialization. |
| `packages/geo-seo-cron/src/parapro_aeo_langgraph/graph.py:33` | `budget_exhausted` | whitelist | State schema field accessed by mapping key during graph execution or serialization. |
| `packages/geo-seo-cron/src/parapro_aeo_langgraph/graph.py:36` | `regressions` | whitelist | State schema field accessed by mapping key during graph execution or serialization. |
| `packages/geo-seo-cron/src/parapro_aeo_langgraph/state.py:25` | `basis_points` | whitelist | State schema field accessed by mapping key during graph execution or serialization. |
| `packages/geo-seo-cron/src/parapro_aeo_langgraph/state.py:29` | `fingerprints` | whitelist | State schema field accessed by mapping key during graph execution or serialization. |
| `packages/geo-seo-cron/src/parapro_aeo_langgraph/state.py:30` | `lint_findings` | whitelist | State schema field accessed by mapping key during graph execution or serialization. |
| `packages/geo-seo-cron/src/parapro_aeo_langgraph/state.py:31` | `claim_conflicts` | whitelist | State schema field accessed by mapping key during graph execution or serialization. |
| `packages/geo-seo-cron/src/parapro_aeo_langgraph/state.py:32` | `accuracy_findings` | whitelist | State schema field accessed by mapping key during graph execution or serialization. |
| `packages/geo-seo-cron/src/parapro_aeo_langgraph/state.py:33` | `sov_summary` | whitelist | State schema field accessed by mapping key during graph execution or serialization. |
| `packages/geo-seo-cron/src/parapro_aeo_langgraph/state.py:40` | `schema_version` | whitelist | State schema field accessed by mapping key during graph execution or serialization. |
| `packages/geo-seo-cron/src/parapro_aeo_langgraph/state.py:44` | `target_urls` | whitelist | State schema field accessed by mapping key during graph execution or serialization. |
| `packages/geo-seo-cron/src/parapro_aeo_langgraph/state.py:50` | `freshness_diff` | whitelist | State schema field accessed by mapping key during graph execution or serialization. |
| `packages/geo-seo-cron/src/parapro_aeo_langgraph/state.py:51` | `regressions` | whitelist | State schema field accessed by mapping key during graph execution or serialization. |
| `packages/geo-seo-cron/src/parapro_aeo_langgraph/state.py:54` | `budget_steps_used` | whitelist | State schema field accessed by mapping key during graph execution or serialization. |
| `packages/geo-seo-cron/src/parapro_aeo_langgraph/state.py:59` | `budget_exhausted` | whitelist | State schema field accessed by mapping key during graph execution or serialization. |
| `packages/geo-seo-kit/src/parapro_aeo/bounded/claims.py:170` | `handle_data` | whitelist | HTMLParser dispatches text tokens to this override. |
| `packages/geo-seo-kit/src/parapro_aeo/bounded/clusters.py:258` | `handle_data` | whitelist | HTMLParser dispatches text tokens to this override. |
| `packages/geo-seo-kit/src/parapro_aeo/bounded/clusters.py:646` | `_power_iteration_top2` | delete | Active PCA centers the matrix implicitly. The separate Gram solver had no caller. |
| `packages/geo-seo-kit/src/parapro_aeo/bounded/content.py:223` | `handle_data` | whitelist | HTMLParser dispatches text tokens to this override. |
| `packages/geo-seo-kit/src/parapro_aeo/bounded/history.py:251` | `fam_stb` | delete | stable_metrics records each result. Nothing reads the additional family counter. |
| `packages/geo-seo-kit/src/parapro_aeo/bounded/history.py:283` | `fam_stb` | delete | stable_metrics records each result. Nothing reads the additional family counter. |
| `packages/geo-seo-kit/src/parapro_aeo/bounded/https.py:170` | `readable` | whitelist | The stream protocol queries this method before reading. |
| `packages/geo-seo-kit/src/parapro_aeo/bounded/markup.py:149` | `handle_data` | whitelist | HTMLParser dispatches text tokens to this override. |
| `packages/geo-seo-kit/src/parapro_aeo/bounded/monitoring.py:348` | `handle_data` | whitelist | HTMLParser dispatches text tokens to this override. |
| `packages/geo-seo-kit/src/parapro_aeo/budget_guard.py:40` | `SpendGuard` | whitelist | Public budget object instantiated by library clients. |
| `packages/geo-seo-kit/src/parapro_aeo/budget_guard.py:74` | `charge` | whitelist | Public SpendGuard method to charge a caller-supplied cost and request count. |
| `packages/geo-seo-kit/src/parapro_aeo/ci_gate.py:195` | `_extract_findings` | delete | Both gate paths use _extract_findings_split to retain technical findings. |
| `packages/geo-seo-kit/src/parapro_aeo/ci_gate.py:595` | `evaluate_ci_gate` | whitelist | Public alias of evaluate_gate for existing integrations. |
| `packages/geo-seo-kit/src/parapro_aeo/claim_trace.py:210` | `handle_data` | whitelist | HTMLParser dispatches text tokens to this override. |
| `packages/geo-seo-kit/src/parapro_aeo/claims.py:168` | `handle_data` | whitelist | HTMLParser dispatches text tokens to this override. |
| `packages/geo-seo-kit/src/parapro_aeo/cli.py:234` | `lint_main` | whitelist | Console entry point registered in the Kit pyproject.toml. |
| `packages/geo-seo-kit/src/parapro_aeo/cli.py:238` | `claims_main` | whitelist | Console entry point registered in the Kit pyproject.toml. |
| `packages/geo-seo-kit/src/parapro_aeo/cli.py:242` | `tracker_main` | whitelist | Console entry point registered in the Kit pyproject.toml. |
| `packages/geo-seo-kit/src/parapro_aeo/cli.py:246` | `freshness_main` | whitelist | Console entry point registered in the Kit pyproject.toml. |
| `packages/geo-seo-kit/src/parapro_aeo/cli.py:250` | `cwv_main` | whitelist | Console entry point registered in the Kit pyproject.toml. |
| `packages/geo-seo-kit/src/parapro_aeo/cohort_retention.py:665` | `MCP_COHORT_TOOL_NAME` | whitelist | Public cohort tool identifier for registration by consumers. |
| `packages/geo-seo-kit/src/parapro_aeo/cohort_retention.py:709` | `mcp_analyze_cohort_retention` | whitelist | Compatibility alias for analyze_cohort_retention_mcp. |
| `packages/geo-seo-kit/src/parapro_aeo/common.py:77` | `capped_timeout` | whitelist | DeadlineBudget API for clients limiting one operation. |
| `packages/geo-seo-kit/src/parapro_aeo/content_decay.py:488` | `detect_content_decay` | whitelist | Public alias for audit_content_decay. |
| `packages/geo-seo-kit/src/parapro_aeo/contract_validator.py:407` | `_req_iso_date_or_datetime` | whitelist | Strict date/time validator exercised directly by test_contract_validator.py. |
| `packages/geo-seo-kit/src/parapro_aeo/cro_audit.py:36` | `MCP_CRO_AUDIT_TOOL_NAME` | whitelist | Public conversion tool identifier for registration by consumers. |
| `packages/geo-seo-kit/src/parapro_aeo/cro_audit.py:906` | `has_code_block` | delete | No CRO rule reads this flag. Code text handling stays unchanged. |
| `packages/geo-seo-kit/src/parapro_aeo/cro_audit.py:973` | `has_seen_head` | delete | The parser uses head_depth. No rule reads the historical flag. |
| `packages/geo-seo-kit/src/parapro_aeo/cro_audit.py:1296` | `has_seen_head` | delete | The parser uses head_depth. No rule reads the historical flag. |
| `packages/geo-seo-kit/src/parapro_aeo/cro_audit.py:1446` | `has_code_block` | delete | No CRO rule reads this flag. Code text handling stays unchanged. |
| `packages/geo-seo-kit/src/parapro_aeo/cro_audit.py:1448` | `has_code_block` | delete | No CRO rule reads this flag. Code text handling stays unchanged. |
| `packages/geo-seo-kit/src/parapro_aeo/cro_audit.py:1675` | `handle_data` | whitelist | HTMLParser dispatches text tokens to this override. |
| `packages/geo-seo-kit/src/parapro_aeo/cro_audit.py:2101` | `audit_page` | whitelist | Compatibility alias for audit_html_cro. |
| `packages/geo-seo-kit/src/parapro_aeo/ctr_audit.py:39` | `MCP_CTR_AUDIT_TOOL_NAME` | whitelist | Public CTR tool identifier for registration by consumers. |
| `packages/geo-seo-kit/src/parapro_aeo/ctr_audit.py:254` | `handle_data` | whitelist | HTMLParser dispatches text tokens to this override. |
| `packages/geo-seo-kit/src/parapro_aeo/ctr_audit.py:442` | `estimate_serp_width_px` | whitelist | Public scalar wrapper around the detailed SERP estimator. |
| `packages/geo-seo-kit/src/parapro_aeo/ctr_audit.py:499` | `parse_supplied_ctr_fraction` | whitelist | Public float conversion for consumers of the decimal parser. |
| `packages/geo-seo-kit/src/parapro_aeo/freshness.py:37` | `MAX_HTML_PARSE_CHARS` | wire-up-with-test | Both main and text HTML prescreens now use the character cap. The byte limit remains separate. |
| `packages/geo-seo-kit/src/parapro_aeo/freshness.py:251` | `handle_data` | whitelist | HTMLParser dispatches text tokens to this override. |
| `packages/geo-seo-kit/src/parapro_aeo/freshness.py:352` | `handle_data` | whitelist | HTMLParser dispatches text tokens to this override. |
| `packages/geo-seo-kit/src/parapro_aeo/freshness.py:383` | `_bound_snapshot_lines` | delete | Writers use _bound_snapshot_lines_with_flag to retain truncation information. |
| `packages/geo-seo-kit/src/parapro_aeo/freshness.py:469` | `_extract_json_prefixes` | whitelist | Compatibility wrapper returning only prefixes, exercised by test_astra_review8_kit.py. |
| `packages/geo-seo-kit/src/parapro_aeo/freshness_integrity.py:193` | `handle_data` | whitelist | HTMLParser dispatches text tokens to this override. |
| `packages/geo-seo-kit/src/parapro_aeo/gsc.py:1258` | `archive_gsc_page_snapshot` | whitelist | Public alias for archive_gsc_page_window. |
| `packages/geo-seo-kit/src/parapro_aeo/gsc_delta.py:21` | `DEMAND_DROP_RATIO` | wire-up-with-test | Convert the decimal threshold to an integer ratio once and cross multiply to keep the inclusive 20% boundary exact. |
| `packages/geo-seo-kit/src/parapro_aeo/gsc_delta.py:596` | `_extract_totals_impressions` | delete | _extract_totals_metrics supplies both metrics to all callers. |
| `packages/geo-seo-kit/src/parapro_aeo/gsc_scoreboard.py:1877` | `add_subparser` | whitelist | External CLI builders register this command on their own parser. |
| `packages/geo-seo-kit/src/parapro_aeo/lint.py:132` | `handle_data` | whitelist | HTMLParser dispatches text tokens to this override. |
| `packages/geo-seo-kit/src/parapro_aeo/network.py:178` | `readable` | whitelist | The stream protocol queries this method before reading. |
| `packages/geo-seo-kit/src/parapro_aeo/network.py:262` | `response_class` | whitelist | HTTPConnection constructs the configured response wrapper. |
| `packages/geo-seo-kit/src/parapro_aeo/profiles_audit.py:184` | `handle_data` | whitelist | HTMLParser dispatches text tokens to this override. |
| `packages/geo-seo-kit/src/parapro_aeo/semantic_audit.py:397` | `handle_data` | whitelist | HTMLParser dispatches text tokens to this override. |
| `packages/geo-seo-kit/src/parapro_aeo/semantic_audit.py:684` | `_symmetric_bm25_similarity` | delete | Active pair scorers compute both directions directly from prepared vectors. |
| `packages/geo-seo-kit/src/parapro_aeo/snippet_telemetry.py:353` | `sanitize_telemetry_payload` | whitelist | Public sanitizer for downstream telemetry collectors. |
| `packages/geo-seo-kit/src/parapro_aeo/snippet_telemetry.py:1034` | `generate_passage_telemetry_snippet` | whitelist | Public compatibility name for the snippet generator. |
| `packages/geo-seo-kit/src/parapro_aeo/watch.py:309` | `handle_data` | whitelist | HTMLParser dispatches text tokens to this override. |
| `packages/geo-seo-kit/src/parapro_aeo/watch.py:543` | `response_class` | whitelist | HTTPConnection constructs the configured response wrapper. |
| `packages/geo-seo-kit/src/parapro_aeo/watch.py:1390` | `add_subparser` | whitelist | External CLI builders register this command on their own parser. |
| `packages/geo-seo-site-verify/parapro_aeo_site_verify/html_checks.py:488` | `handle_data` | whitelist | HTMLParser dispatches text tokens to this override. |
| `packages/geo-seo-site-verify/parapro_aeo_site_verify/robots_sitemap.py:120` | `content_signals` | whitelist | Default robots policy exposed to callers and checked by test_16_issue_benchmark.py. |
| `packages/geo-seo-studio/src/parapro_aeo_studio/remediation.py:214` | `handle_data` | whitelist | HTMLParser dispatches text tokens to this override. |
| `packages/geo-seo-studio/src/parapro_aeo_studio/remediation.py:231` | `parse_comment` | whitelist | Parser callback for comment handling in remediation. |
| `packages/geo-seo-studio/src/parapro_aeo_studio/server.py:61` | `server_name` | whitelist | HTTP server metadata exposed to request handlers. |
| `packages/geo-seo-studio/src/parapro_aeo_studio/server.py:65` | `request_queue_size` | whitelist | TCPServer passes this backlog to listen. |
| `packages/geo-seo-studio/src/parapro_aeo_studio/server.py:67` | `allow_reuse_address` | whitelist | TCPServer reads the address reuse policy at bind time. |
| `packages/geo-seo-studio/src/parapro_aeo_studio/server.py:143` | `service_actions` | whitelist | BaseServer.serve_forever invokes this hook on each poll. |
| `packages/geo-seo-studio/src/parapro_aeo_studio/server.py:308` | `readable` | whitelist | The stream protocol queries this method before reading. |
| `packages/geo-seo-studio/src/parapro_aeo_studio/server.py:328` | `log_message` | whitelist | BaseHTTPRequestHandler routes request logging through this override. |
| `packages/geo-seo-studio/src/parapro_aeo_studio/server.py:442` | `do_DELETE` | whitelist | BaseHTTPRequestHandler dispatches the DELETE method by name. |
| `packages/geo-seo-studio/src/parapro_aeo_studio/server.py:442` | `do_HEAD` | whitelist | BaseHTTPRequestHandler dispatches the HEAD method by name. |
| `packages/geo-seo-studio/src/parapro_aeo_studio/server.py:442` | `do_OPTIONS` | whitelist | BaseHTTPRequestHandler dispatches the OPTIONS method by name. |
| `packages/geo-seo-studio/src/parapro_aeo_studio/server.py:442` | `do_PATCH` | whitelist | BaseHTTPRequestHandler dispatches the PATCH method by name. |
| `packages/geo-seo-studio/src/parapro_aeo_studio/server.py:442` | `do_POST` | whitelist | BaseHTTPRequestHandler dispatches the POST method by name. |
| `packages/geo-seo-studio/src/parapro_aeo_studio/server.py:442` | `do_PUT` | whitelist | BaseHTTPRequestHandler dispatches the PUT method by name. |
| `packages/geo-seo-kit/src/parapro_aeo/semantic_audit.py:651` | `_bm25_raw_score` | delete | Only the removed symmetric scorer called this fallback. |
