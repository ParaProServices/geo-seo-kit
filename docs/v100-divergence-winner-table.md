# v1.0.0 engine decisions against v0.7.0

The frozen contract has no intentional output changes. No CLI `ok` verdict change is authorized.
A row identifies the original module and definition line. Kit alternatives with the same spelling
remain scoped to their own modules. The last column selects the implementation for the tool path.
A binding includes constants and module aliases. The two conditional `_dot_seq` rows cover both runtimes.

## Behavior and ownership

* Kit owns all computation. Reuse the existing engine for freshness integrity, entity profiles,
  vocabulary, fanout, entity extraction, regex validation and session aggregation. Fanout's compact
  result omits the CLI-only unmatched URL fields. The log profile retains rounded integer time
  and first-seen path capping. CLI sessions use fractional milliseconds and sorted paths.
* The bounded Kit modules handle wire-specific input and result contracts. These include per-host
  sitemap coverage, restricted fact rules, offline-only crawl and brand records, nested GSC totals,
  query and page tracks, and the robots-aware HTTPS client. Keep the CLI's file, live-fetch and
  report behavior. Identical spellings such as `resolve` (DNS versus URL joining) are scoped by role.
* Kit's `semantic_audit.run_semantic_audit` survives as the CLI engine for up to 2,000 pages.
  Kit's `bounded.clusters.audit_semantic_clusters` owns the exact similarity matrix profile for
  the 500-page tool, with a 4-second matrix deadline and compact PCA output. Use Kit's single
  runtime-selected dot product. Keep the two scoring contracts explicit.
* Kit's `schema_audit.audit_schema` keeps relative `#missing` IDs for the CLI and
  `test_issue25_26_regressions.py`. The bounded markup report resolves fragments against
  the supplied canonical URL and retains the wire graph layout. Both use Kit's vocabulary.
* The log tool accepts 5,000 lines. Supply a 50,000-line Kit evaluation limit for the benchmark.
  The tag's CLI streams logs without an enforced line count. Preserve streaming by default.
  The HTML tool limit is 1,000,000 characters. Preserve separate per-page and batch limits.

## MCP public API and compatibility

Use `parapro_aeo_mcp.tools.call`, the tool catalogue and the stdio entry points. Internal
imports are deprecated. The `ai_search_upgrades`, `fanout` and `vocabulary` modules are removed.
Use the Kit entries below for Python migration. Only `__init__`, `__main__`, `tools` and
`schemas` own transport or schema wiring. `network` and `semantic_audit` resolve patchable
dependencies at call time. `analysis`, `audits`, `freshness_integrity`, `gsc_delta`, `history`,
`parity_schema` and `watch_scoreboard` retain only imports used by existing regression tests.
The only shared transport function spellings allowed are `__main__.main`, `tools.string` and
`tools.validate`. No length exception is required.

## Qualified decisions

| Original MCP symbol | Kind | Kit names at the tag | Disposition | Destination |
| --- | --- | --- | --- | --- |
| `parapro_aeo_mcp.__init__.__version__@3` | binding | `parapro_aeo.__init__.__version__@3` | Keep transport | `parapro_aeo_mcp.__init__.__version__` |
| `parapro_aeo_mcp.__main__.VERSIONS@12` | binding | Only in MCP | Keep transport | `parapro_aeo_mcp.__main__.VERSIONS` |
| `parapro_aeo_mcp.__main__.MAX_MESSAGE@13` | binding | Only in MCP | Keep transport | `parapro_aeo_mcp.__main__.MAX_MESSAGE` |
| `parapro_aeo_mcp.__main__.MAX_ID_BYTES@14` | binding | Only in MCP | Keep transport | `parapro_aeo_mcp.__main__.MAX_ID_BYTES` |
| `parapro_aeo_mcp.__main__.MAX_TOOL_RESPONSE_BYTES@15` | binding | Only in MCP | Keep transport | `parapro_aeo_mcp.__main__.MAX_TOOL_RESPONSE_BYTES` |
| `parapro_aeo_mcp.__main__.unique_object@18` | function | Only in MCP | Keep transport | `parapro_aeo_mcp.__main__.unique_object` |
| `parapro_aeo_mcp.__main__.error@25` | function | Only in MCP | Keep transport | `parapro_aeo_mcp.__main__.error` |
| `parapro_aeo_mcp.__main__.encode@29` | function | Only in MCP | Keep transport | `parapro_aeo_mcp.__main__.encode` |
| `parapro_aeo_mcp.__main__.tool_result@33` | function | Only in MCP | Keep transport | `parapro_aeo_mcp.__main__.tool_result` |
| `parapro_aeo_mcp.__main__.Session@37` | class | Only in MCP | Keep transport | `parapro_aeo_mcp.__main__.Session` |
| `parapro_aeo_mcp.__main__.read_frame@119` | function | Only in MCP | Keep transport | `parapro_aeo_mcp.__main__.read_frame` |
| `parapro_aeo_mcp.__main__.write@138` | function | Only in MCP | Keep transport | `parapro_aeo_mcp.__main__.write` |
| `parapro_aeo_mcp.__main__.MAX_JSON_DEPTH@151` | binding | Only in MCP | Keep transport | `parapro_aeo_mcp.__main__.MAX_JSON_DEPTH` |
| `parapro_aeo_mcp.__main__._check_json_depth@154` | function | Only in MCP | Keep transport | `parapro_aeo_mcp.__main__._check_json_depth` |
| `parapro_aeo_mcp.__main__.serve@176` | function | Only in MCP | Keep transport | `parapro_aeo_mcp.__main__.serve` |
| `parapro_aeo_mcp.__main__.self_test@214` | function | Only in MCP | Keep transport | `parapro_aeo_mcp.__main__.self_test` |
| `parapro_aeo_mcp.__main__.main@249` | function | `parapro_aeo.__main__.main@4`, `parapro_aeo.cli.main@201`, `parapro_aeo.pre_commit.main@552` | Keep transport | `parapro_aeo_mcp.__main__.main` |
| `parapro_aeo_mcp.ai_search_upgrades._WORD_RE@17` | binding | `parapro_aeo.join_gsc._WORD_RE@14`, `parapro_aeo.profiles_audit._WORD_RE@26` | Reuse Kit | `parapro_aeo.join_gsc._WORD_RE` |
| `parapro_aeo_mcp.ai_search_upgrades._PRICE_RE@18` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.entities._PRICE_RE` |
| `parapro_aeo_mcp.ai_search_upgrades._MAX_CITED_PAGES@19` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.entities._MAX_CITED_PAGES` |
| `parapro_aeo_mcp.ai_search_upgrades._MAX_CITED_PAGE_CHARS@20` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.entities._MAX_CITED_PAGE_CHARS` |
| `parapro_aeo_mcp.ai_search_upgrades._MAX_CRAWL_PAGES@21` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.entities._MAX_CRAWL_PAGES` |
| `parapro_aeo_mcp.ai_search_upgrades._MAX_CRAWL_HTML_CHARS@22` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.entities._MAX_CRAWL_HTML_CHARS` |
| `parapro_aeo_mcp.ai_search_upgrades._MAX_BRAND_FACTS_LIST@23` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.entities._MAX_BRAND_FACTS_LIST` |
| `parapro_aeo_mcp.ai_search_upgrades._MAX_SNAPSHOT_ROWS@24` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.entities._MAX_SNAPSHOT_ROWS` |
| `parapro_aeo_mcp.ai_search_upgrades._MAX_CITED_ENTRIES@25` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.entities._MAX_CITED_ENTRIES` |
| `parapro_aeo_mcp.ai_search_upgrades._MAX_IDENTIFIERS@26` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.entities._MAX_IDENTIFIERS` |
| `parapro_aeo_mcp.ai_search_upgrades._MCP_REGEX_DISALLOWED_MSG@28` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.entities._MCP_REGEX_DISALLOWED_MSG` |
| `parapro_aeo_mcp.ai_search_upgrades._require@31` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.entities._require` |
| `parapro_aeo_mcp.ai_search_upgrades._require_str@36` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.entities._require_str` |
| `parapro_aeo_mcp.ai_search_upgrades._require_list@42` | function | `parapro_aeo.claim_trace._require_list@244` | Move bounded contract | `parapro_aeo.bounded.entities._require_list` |
| `parapro_aeo_mcp.ai_search_upgrades._parse_finite_pct@51` | function | `parapro_aeo.brand_audit._parse_finite_pct@179` | Reuse Kit | `parapro_aeo.brand_audit._parse_finite_pct` |
| `parapro_aeo_mcp.ai_search_upgrades._safe_url_hostname@60` | function | `parapro_aeo.cited_urls._safe_url_hostname@67` | Reuse Kit | `parapro_aeo.cited_urls._safe_url_hostname` |
| `parapro_aeo_mcp.ai_search_upgrades._norm_price@67` | function | `parapro_aeo.brand_audit._norm_price@167`, `parapro_aeo.claim_trace._norm_price@232` | Reuse Kit | `parapro_aeo.brand_audit._norm_price` |
| `parapro_aeo_mcp.ai_search_upgrades._slug@79` | function | `parapro_aeo.claim_trace._slug@368` | Reuse Kit | `parapro_aeo.claim_trace._slug` |
| `parapro_aeo_mcp.ai_search_upgrades._normalize_ws@84` | function | `parapro_aeo.profiles_audit._normalize_ws@72` | Reuse Kit | `parapro_aeo.profiles_audit._normalize_ws` |
| `parapro_aeo_mcp.ai_search_upgrades._url_host@88` | function | `parapro_aeo.claim_trace._url_host@373`, `parapro_aeo.fanout._url_host@241` | Reuse Kit | `parapro_aeo.claim_trace._url_host` |
| `parapro_aeo_mcp.ai_search_upgrades._host_matches@95` | function | `parapro_aeo.brand_audit._host_matches@139`, `parapro_aeo.claim_trace._host_matches@380` | Reuse Kit | `parapro_aeo.claim_trace._host_matches` |
| `parapro_aeo_mcp.ai_search_upgrades._normalize_domain@106` | function | `parapro_aeo.cited_urls._normalize_domain@50`, `parapro_aeo.profiles_audit._normalize_domain@55` | Reuse Kit | `parapro_aeo.cited_urls._normalize_domain` |
| `parapro_aeo_mcp.ai_search_upgrades._domain_matches@123` | function | `parapro_aeo.cited_urls._domain_matches@81` | Reuse Kit | `parapro_aeo.cited_urls._domain_matches` |
| `parapro_aeo_mcp.ai_search_upgrades._whole_word_regex@135` | function | `parapro_aeo.brand_audit._whole_word_regex@193` | Reuse Kit | `parapro_aeo.brand_audit._whole_word_regex` |
| `parapro_aeo_mcp.ai_search_upgrades._LIST_ITEM_RE@143` | binding | `parapro_aeo.brand_audit._LIST_ITEM_RE@31` | Reuse Kit | `parapro_aeo.brand_audit._LIST_ITEM_RE` |
| `parapro_aeo_mcp.ai_search_upgrades._AVOID_HEADING_RE@144` | binding | `parapro_aeo.brand_audit._AVOID_HEADING_RE@32` | Reuse Kit | `parapro_aeo.brand_audit._AVOID_HEADING_RE` |
| `parapro_aeo_mcp.ai_search_upgrades._POS_HEADING_RE@148` | binding | `parapro_aeo.brand_audit._POS_HEADING_RE@36` | Reuse Kit | `parapro_aeo.brand_audit._POS_HEADING_RE` |
| `parapro_aeo_mcp.ai_search_upgrades._RECOMMEND_CUE_RE@152` | binding | `parapro_aeo.brand_audit._RECOMMEND_CUE_RE@40` | Reuse Kit | `parapro_aeo.brand_audit._RECOMMEND_CUE_RE` |
| `parapro_aeo_mcp.ai_search_upgrades._UNKNOWN_BRAND_RE@162` | binding | `parapro_aeo.brand_audit._UNKNOWN_BRAND_RE@50` | Reuse Kit | `parapro_aeo.brand_audit._UNKNOWN_BRAND_RE` |
| `parapro_aeo_mcp.ai_search_upgrades._NEG_PRE_ENTITY_RE@166` | binding | `parapro_aeo.brand_audit._NEG_PRE_ENTITY_RE@54` | Reuse Kit | `parapro_aeo.brand_audit._NEG_PRE_ENTITY_RE` |
| `parapro_aeo_mcp.ai_search_upgrades._NEG_POST_ENTITY_RE@172` | binding | `parapro_aeo.brand_audit._NEG_POST_ENTITY_RE@66` | Reuse Kit | `parapro_aeo.brand_audit._NEG_POST_ENTITY_RE` |
| `parapro_aeo_mcp.ai_search_upgrades._MD_LINK_RE@178` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.entities._MD_LINK_RE` |
| `parapro_aeo_mcp.ai_search_upgrades._POS_SENTIMENT_RE@179` | binding | `parapro_aeo.brand_audit._POS_SENTIMENT_RE@72` | Reuse Kit | `parapro_aeo.brand_audit._POS_SENTIMENT_RE` |
| `parapro_aeo_mcp.ai_search_upgrades._NEG_SENTIMENT_RE@183` | binding | `parapro_aeo.brand_audit._NEG_SENTIMENT_RE@76` | Reuse Kit | `parapro_aeo.brand_audit._NEG_SENTIMENT_RE` |
| `parapro_aeo_mcp.ai_search_upgrades._NEGATED_NEG_SENTIMENT_RE@187` | binding | `parapro_aeo.brand_audit._NEGATED_NEG_SENTIMENT_RE@80` | Reuse Kit | `parapro_aeo.brand_audit._NEGATED_NEG_SENTIMENT_RE` |
| `parapro_aeo_mcp.ai_search_upgrades._SENTENCE_INITIAL_PRODUCT_FOLLOW_RE@190` | binding | `parapro_aeo.brand_audit._SENTENCE_INITIAL_PRODUCT_FOLLOW_RE@83` | Reuse Kit | `parapro_aeo.brand_audit._SENTENCE_INITIAL_PRODUCT_FOLLOW_RE` |
| `parapro_aeo_mcp.ai_search_upgrades._is_plain_single_word@198` | function | `parapro_aeo.brand_audit._is_plain_single_word@197` | Reuse Kit | `parapro_aeo.brand_audit._is_plain_single_word` |
| `parapro_aeo_mcp.ai_search_upgrades._is_prose_sentence_start@207` | function | `parapro_aeo.brand_audit._is_prose_sentence_start@208` | Reuse Kit | `parapro_aeo.brand_audit._is_prose_sentence_start` |
| `parapro_aeo_mcp.ai_search_upgrades._normalize_entities@222` | function | `parapro_aeo.brand_audit._normalize_entities@226` | Reuse Kit | `parapro_aeo.brand_audit._normalize_entities` |
| `parapro_aeo_mcp.ai_search_upgrades._find_entity_spans@295` | function | `parapro_aeo.brand_audit._find_entity_spans@308` | Reuse Kit | `parapro_aeo.brand_audit._find_entity_spans` |
| `parapro_aeo_mcp.ai_search_upgrades._avoid_line_flags@354` | function | `parapro_aeo.brand_audit._avoid_line_flags@371` | Reuse Kit | `parapro_aeo.brand_audit._avoid_line_flags` |
| `parapro_aeo_mcp.ai_search_upgrades._normalize_apostrophes@372` | function | `parapro_aeo.claim_trace._normalize_apostrophes@427` | Move bounded contract | `parapro_aeo.bounded.entities._normalize_apostrophes` |
| `parapro_aeo_mcp.ai_search_upgrades._normalize_markdown_links@376` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.entities._normalize_markdown_links` |
| `parapro_aeo_mcp.ai_search_upgrades._clause_around@395` | function | `parapro_aeo.brand_audit._clause_around@395` | Reuse Kit | `parapro_aeo.brand_audit._clause_around` |
| `parapro_aeo_mcp.ai_search_upgrades._classify_span@439` | function | `parapro_aeo.brand_audit._classify_span@457` | Reuse Kit | `parapro_aeo.brand_audit._classify_span` |
| `parapro_aeo_mcp.ai_search_upgrades.extract_entity_signals@492` | function | `parapro_aeo.brand_audit.extract_entity_signals@513` | Reuse Kit | `parapro_aeo.brand_audit.extract_entity_signals` |
| `parapro_aeo_mcp.ai_search_upgrades.is_branded_prompt@565` | function | `parapro_aeo.brand_audit.is_branded_prompt@588` | Move bounded contract | `parapro_aeo.bounded.entities.is_branded_prompt` |
| `parapro_aeo_mcp.ai_search_upgrades.classify_branded_sentiment@594` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.entities.classify_branded_sentiment` |
| `parapro_aeo_mcp.ai_search_upgrades._CLAUSE_BOUNDARY_RE@624` | binding | `parapro_aeo.claim_trace._CLAUSE_BOUNDARY_RE@18` | Move bounded contract | `parapro_aeo.bounded.claims._CLAUSE_BOUNDARY_RE` |
| `parapro_aeo_mcp.ai_search_upgrades._SUFFIX_BOUNDARY_RE@628` | binding | `parapro_aeo.claim_trace._SUFFIX_BOUNDARY_RE@22` | Move bounded contract | `parapro_aeo.bounded.claims._SUFFIX_BOUNDARY_RE` |
| `parapro_aeo_mcp.ai_search_upgrades._NEGATION_PREFIX_RE@629` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.claims._NEGATION_PREFIX_RE` |
| `parapro_aeo_mcp.ai_search_upgrades._SUBJECT_CLAUSE_BOUNDARY_RE@636` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.claims._SUBJECT_CLAUSE_BOUNDARY_RE` |
| `parapro_aeo_mcp.ai_search_upgrades._ANAPHORA_START_RE@640` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.claims._ANAPHORA_START_RE` |
| `parapro_aeo_mcp.ai_search_upgrades._THIRD_PARTY_SUBJECT_RE@646` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.claims._THIRD_PARTY_SUBJECT_RE` |
| `parapro_aeo_mcp.ai_search_upgrades._CAP_SUBJECT_START_RE@651` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.claims._CAP_SUBJECT_START_RE` |
| `parapro_aeo_mcp.ai_search_upgrades._BUILTIN_NOT_A_LAW_FIRM_PAT@653` | binding | `parapro_aeo.claim_trace._BUILTIN_NOT_A_LAW_FIRM_PAT@90` | Reuse Kit | `parapro_aeo.claim_trace._BUILTIN_NOT_A_LAW_FIRM_PAT` |
| `parapro_aeo_mcp.ai_search_upgrades._BUILTIN_NO_LEGAL_ADVICE_PAT@659` | binding | `parapro_aeo.claim_trace._BUILTIN_NO_LEGAL_ADVICE_PAT@96` | Reuse Kit | `parapro_aeo.claim_trace._BUILTIN_NO_LEGAL_ADVICE_PAT` |
| `parapro_aeo_mcp.ai_search_upgrades._BUILTIN_NO_PRIVILEGE_PAT@664` | binding | `parapro_aeo.claim_trace._BUILTIN_NO_PRIVILEGE_PAT@101` | Reuse Kit | `parapro_aeo.claim_trace._BUILTIN_NO_PRIVILEGE_PAT` |
| `parapro_aeo_mcp.ai_search_upgrades._BUILTIN_OK_ORA_PAT@665` | binding | `parapro_aeo.claim_trace._BUILTIN_OK_ORA_PAT@102` | Reuse Kit | `parapro_aeo.claim_trace._BUILTIN_OK_ORA_PAT` |
| `parapro_aeo_mcp.ai_search_upgrades._BUILTIN_TREATMENT_PAT@670` | binding | `parapro_aeo.claim_trace._BUILTIN_TREATMENT_PAT@107` | Reuse Kit | `parapro_aeo.claim_trace._BUILTIN_TREATMENT_PAT` |
| `parapro_aeo_mcp.ai_search_upgrades._BUILTIN_UPLOADS_GATED_PAT@676` | binding | `parapro_aeo.claim_trace._BUILTIN_UPLOADS_GATED_PAT@113` | Reuse Kit | `parapro_aeo.claim_trace._BUILTIN_UPLOADS_GATED_PAT` |
| `parapro_aeo_mcp.ai_search_upgrades._BUILTIN_PRE_LAUNCH_PAT@681` | binding | `parapro_aeo.claim_trace._BUILTIN_PRE_LAUNCH_PAT@118` | Reuse Kit | `parapro_aeo.claim_trace._BUILTIN_PRE_LAUNCH_PAT` |
| `parapro_aeo_mcp.ai_search_upgrades._BUILTIN_NO_PREDICTIVE_PAT@686` | binding | `parapro_aeo.claim_trace._BUILTIN_NO_PREDICTIVE_PAT@123` | Move bounded contract | `parapro_aeo.bounded.claims._BUILTIN_NO_PREDICTIVE_PAT` |
| `parapro_aeo_mcp.ai_search_upgrades._BUILTIN_RULE_PATTERNS_BY_ID@691` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.claims._BUILTIN_RULE_PATTERNS_BY_ID` |
| `parapro_aeo_mcp.ai_search_upgrades._BUILTIN_FACT_PATTERNS@701` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.claims._BUILTIN_FACT_PATTERNS` |
| `parapro_aeo_mcp.ai_search_upgrades._DIRECTORY_HOSTS@703` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.claims._DIRECTORY_HOSTS` |
| `parapro_aeo_mcp.ai_search_upgrades._ClaimTextExtractor@723` | class | Only in MCP | Move bounded contract | `parapro_aeo.bounded.claims._ClaimTextExtractor` |
| `parapro_aeo_mcp.ai_search_upgrades._feed_html@778` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.claims._feed_html` |
| `parapro_aeo_mcp.ai_search_upgrades._strip_html_text@786` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.claims._strip_html_text` |
| `parapro_aeo_mcp.ai_search_upgrades._norm_trace_url_key@795` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.claims._norm_trace_url_key` |
| `parapro_aeo_mcp.ai_search_upgrades._extract_snippet@812` | function | `parapro_aeo.claim_trace._extract_snippet@406` | Reuse Kit | `parapro_aeo.claim_trace._extract_snippet` |
| `parapro_aeo_mcp.ai_search_upgrades._is_negated_context@831` | function | `parapro_aeo.claim_trace._is_negated_context@596` | Move bounded contract | `parapro_aeo.bounded.claims._is_negated_context` |
| `parapro_aeo_mcp.ai_search_upgrades._build_target_subject_terms@849` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.claims._build_target_subject_terms` |
| `parapro_aeo_mcp.ai_search_upgrades._extract_competitor_terms@877` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.claims._extract_competitor_terms` |
| `parapro_aeo_mcp.ai_search_upgrades.is_attributed_to_other_subject@902` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.claims.is_attributed_to_other_subject` |
| `parapro_aeo_mcp.ai_search_upgrades.find_claim_match@949` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.claims.find_claim_match` |
| `parapro_aeo_mcp.ai_search_upgrades._find_claim_match@988` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.claims._find_claim_match` |
| `parapro_aeo_mcp.ai_search_upgrades._compile_fact_rules@991` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.claims._compile_fact_rules` |
| `parapro_aeo_mcp.ai_search_upgrades._parse_price_spec@1185` | function | `parapro_aeo.claim_trace._parse_price_spec@862` | Reuse Kit | `parapro_aeo.claim_trace._parse_price_spec` |
| `parapro_aeo_mcp.ai_search_upgrades.check_ground_truth_facts@1219` | function | `parapro_aeo.claim_trace.check_ground_truth_facts@939` | Move bounded contract | `parapro_aeo.bounded.claims.check_ground_truth_facts` |
| `parapro_aeo_mcp.ai_search_upgrades._recommend_outreach_action@1467` | function | `parapro_aeo.claim_trace._recommend_outreach_action@1224` | Move bounded contract | `parapro_aeo.bounded.claims._recommend_outreach_action` |
| `parapro_aeo_mcp.ai_search_upgrades._normalize_cited_pages@1494` | function | `parapro_aeo.claim_trace._normalize_cited_pages@1251` | Move bounded contract | `parapro_aeo.bounded.claims._normalize_cited_pages` |
| `parapro_aeo_mcp.ai_search_upgrades.trace_wrong_claims_mcp@1535` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.claims.trace_wrong_claims_mcp` |
| `parapro_aeo_mcp.ai_search_upgrades._normalize_prompt_key@1756` | function | `parapro_aeo.brand_audit._normalize_prompt_key@640` | Reuse Kit | `parapro_aeo.brand_audit._normalize_prompt_key` |
| `parapro_aeo_mcp.ai_search_upgrades._normalize_citation_url@1761` | function | `parapro_aeo.brand_audit._normalize_citation_url@645` | Reuse Kit | `parapro_aeo.brand_audit._normalize_citation_url` |
| `parapro_aeo_mcp.ai_search_upgrades._extract_snapshot_brand_meta@1778` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.surfaces._extract_snapshot_brand_meta` |
| `parapro_aeo_mcp.ai_search_upgrades._extract_surface_rows@1807` | function | `parapro_aeo.brand_audit._extract_surface_rows@1250` | Move bounded contract | `parapro_aeo.bounded.surfaces._extract_surface_rows` |
| `parapro_aeo_mcp.ai_search_upgrades.compare_surfaces_mcp@2036` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.surfaces.compare_surfaces_mcp` |
| `parapro_aeo_mcp.ai_search_upgrades._DEAD_STATUSES@2190` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.citations._DEAD_STATUSES` |
| `parapro_aeo_mcp.ai_search_upgrades._BLOCKED_STATUSES@2191` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.citations._BLOCKED_STATUSES` |
| `parapro_aeo_mcp.ai_search_upgrades._SEVERITY_RANK@2192` | binding | `parapro_aeo.ci_gate._SEVERITY_RANK@14` | Move bounded contract | `parapro_aeo.bounded.citations._SEVERITY_RANK` |
| `parapro_aeo_mcp.ai_search_upgrades._NOINDEX_RE@2194` | binding | `parapro_aeo.cited_urls._NOINDEX_RE@22` | Reuse Kit | `parapro_aeo.cited_urls._NOINDEX_RE` |
| `parapro_aeo_mcp.ai_search_upgrades._DIRECTIVE_SCOPE_RE@2195` | binding | `parapro_aeo.cited_urls._DIRECTIVE_SCOPE_RE@23` | Reuse Kit | `parapro_aeo.cited_urls._DIRECTIVE_SCOPE_RE` |
| `parapro_aeo_mcp.ai_search_upgrades._NON_BOT_DIRECTIVES@2196` | binding | `parapro_aeo.cited_urls._NON_BOT_DIRECTIVES@24` | Reuse Kit | `parapro_aeo.cited_urls._NON_BOT_DIRECTIVES` |
| `parapro_aeo_mcp.ai_search_upgrades._RELEVANT_ROBOT_SCOPES@2204` | binding | `parapro_aeo.cited_urls._RELEVANT_ROBOT_SCOPES@32` | Reuse Kit | `parapro_aeo.cited_urls._RELEVANT_ROBOT_SCOPES` |
| `parapro_aeo_mcp.ai_search_upgrades._normalize_cited_url@2222` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.citations._normalize_cited_url` |
| `parapro_aeo_mcp.ai_search_upgrades._cited_lookup_key@2259` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.citations._cited_lookup_key` |
| `parapro_aeo_mcp.ai_search_upgrades._HeadSignalsParser@2264` | class | `parapro_aeo.cited_urls._HeadSignalsParser@140` | Reuse Kit | `parapro_aeo.cited_urls._HeadSignalsParser` |
| `parapro_aeo_mcp.ai_search_upgrades._safe_urljoin@2288` | function | `parapro_aeo.cited_urls._safe_urljoin@74` | Reuse Kit | `parapro_aeo.cited_urls._safe_urljoin` |
| `parapro_aeo_mcp.ai_search_upgrades._extract_head_signals@2295` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.citations._extract_head_signals` |
| `parapro_aeo_mcp.ai_search_upgrades._has_noindex_directive@2309` | function | `parapro_aeo.cited_urls._has_noindex_directive@184`, `parapro_aeo.pre_commit._has_noindex_directive@166` | Reuse Kit | `parapro_aeo.cited_urls._has_noindex_directive` |
| `parapro_aeo_mcp.ai_search_upgrades._RECOGNIZED_CITED_SOURCE_KEYS@2353` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.citations._RECOGNIZED_CITED_SOURCE_KEYS` |
| `parapro_aeo_mcp.ai_search_upgrades._collect_wrong_claims_citations@2386` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.citations._collect_wrong_claims_citations` |
| `parapro_aeo_mcp.ai_search_upgrades._collect_source_citations@2417` | function | `parapro_aeo.cited_urls._collect_source_citations@244` | Move bounded contract | `parapro_aeo.bounded.citations._collect_source_citations` |
| `parapro_aeo_mcp.ai_search_upgrades._normalize_cited_input@2548` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.citations._normalize_cited_input` |
| `parapro_aeo_mcp.ai_search_upgrades._parse_crawl_status_code@2661` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.citations._parse_crawl_status_code` |
| `parapro_aeo_mcp.ai_search_upgrades._count_redirect_hops@2684` | function | `parapro_aeo.cited_urls._count_redirect_hops@403` | Move bounded contract | `parapro_aeo.bounded.citations._count_redirect_hops` |
| `parapro_aeo_mcp.ai_search_upgrades._exact_crawl_key@2713` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.citations._exact_crawl_key` |
| `parapro_aeo_mcp.ai_search_upgrades._index_crawl_pages@2735` | function | `parapro_aeo.cited_urls._index_crawl_pages@507` | Move bounded contract | `parapro_aeo.bounded.citations._index_crawl_pages` |
| `parapro_aeo_mcp.ai_search_upgrades._HEALTH_PRIORITY@2773` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.citations._HEALTH_PRIORITY` |
| `parapro_aeo_mcp.ai_search_upgrades._evaluate_crawl_record@2776` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.citations._evaluate_crawl_record` |
| `parapro_aeo_mcp.ai_search_upgrades.audit_dead_cited_urls_mcp@2906` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.citations.audit_dead_cited_urls_mcp` |
| `parapro_aeo_mcp.ai_search_upgrades._PROFILE_STATUS_ORDER@3034` | binding | Only in MCP | Reuse Kit | `parapro_aeo.profiles_audit.STATUS_ORDER` |
| `parapro_aeo_mcp.ai_search_upgrades._PROFILE_SKIP_TAGS@3040` | binding | Only in MCP | Reuse Kit | `parapro_aeo.profiles_audit._SKIP_TAGS` |
| `parapro_aeo_mcp.ai_search_upgrades._PROFILE_STOPWORDS@3041` | binding | Only in MCP | Reuse Kit | `parapro_aeo.profiles_audit._STOPWORDS` |
| `parapro_aeo_mcp.ai_search_upgrades._term_pattern@3068` | function | `parapro_aeo.profiles_audit._term_pattern@76` | Reuse Kit | `parapro_aeo.profiles_audit._term_pattern` |
| `parapro_aeo_mcp.ai_search_upgrades._find_term_spans@3077` | function | `parapro_aeo.profiles_audit._find_term_spans@86` | Reuse Kit | `parapro_aeo.profiles_audit._find_term_spans` |
| `parapro_aeo_mcp.ai_search_upgrades._span_covered@3087` | function | `parapro_aeo.profiles_audit._span_covered@96` | Reuse Kit | `parapro_aeo.profiles_audit._span_covered` |
| `parapro_aeo_mcp.ai_search_upgrades._content_tokens@3095` | function | `parapro_aeo.profiles_audit._content_tokens@104` | Reuse Kit | `parapro_aeo.profiles_audit._content_tokens` |
| `parapro_aeo_mcp.ai_search_upgrades._cosine_similarity@3101` | function | `parapro_aeo.profiles_audit._cosine_similarity@110` | Reuse Kit | `parapro_aeo.profiles_audit._cosine_similarity` |
| `parapro_aeo_mcp.ai_search_upgrades._token_similarity_pct@3116` | function | `parapro_aeo.profiles_audit._token_similarity_pct@125` | Reuse Kit | `parapro_aeo.profiles_audit._token_similarity_pct` |
| `parapro_aeo_mcp.ai_search_upgrades._ProfileHtmlParser@3133` | class | `parapro_aeo.profiles_audit._ProfileHtmlParser@142` | Reuse Kit | `parapro_aeo.profiles_audit._ProfileHtmlParser` |
| `parapro_aeo_mcp.ai_search_upgrades._extract_profile_html@3190` | function | `parapro_aeo.profiles_audit._extract_profile_html@201` | Reuse Kit | `parapro_aeo.profiles_audit._extract_profile_html` |
| `parapro_aeo_mcp.ai_search_upgrades._check_domain_linked@3201` | function | `parapro_aeo.profiles_audit._check_domain_linked@216` | Reuse Kit | `parapro_aeo.profiles_audit._check_domain_linked` |
| `parapro_aeo_mcp.ai_search_upgrades._normalize_string_list@3224` | function | `parapro_aeo.profiles_audit._normalize_string_list@241` | Reuse Kit | `parapro_aeo.profiles_audit._normalize_string_list` |
| `parapro_aeo_mcp.ai_search_upgrades._normalize_identifiers@3240` | function | `parapro_aeo.profiles_audit._normalize_identifiers@257` | Reuse Kit | `parapro_aeo.profiles_audit._normalize_identifiers` |
| `parapro_aeo_mcp.ai_search_upgrades._build_recommended_copy@3264` | function | `parapro_aeo.profiles_audit._build_recommended_copy@280` | Reuse Kit | `parapro_aeo.profiles_audit._build_recommended_copy` |
| `parapro_aeo_mcp.ai_search_upgrades.audit_entity_profiles_mcp@3301` | function | Only in MCP | Reuse Kit | `parapro_aeo.profiles_audit.audit_entity_profiles` |
| `parapro_aeo_mcp.analysis.normalize@10` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content.normalize` |
| `parapro_aeo_mcp.analysis._SENTENCE_END@14` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content._SENTENCE_END` |
| `parapro_aeo_mcp.analysis._LINE_START_BREAK@15` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content._LINE_START_BREAK` |
| `parapro_aeo_mcp.analysis._HTML_NEWLINE@16` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content._HTML_NEWLINE` |
| `parapro_aeo_mcp.analysis._is_hard_line_break@19` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content._is_hard_line_break` |
| `parapro_aeo_mcp.analysis.normalize_lines@28` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content.normalize_lines` |
| `parapro_aeo_mcp.analysis.reject_constant@48` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content.reject_constant` |
| `parapro_aeo_mcp.analysis._unique_json_pairs@52` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content._unique_json_pairs` |
| `parapro_aeo_mcp.analysis._SCHEMA_TYPE_PREFIX_RE@59` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content._SCHEMA_TYPE_PREFIX_RE` |
| `parapro_aeo_mcp.analysis._schema_name@62` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content._schema_name` |
| `parapro_aeo_mcp.analysis.strings@66` | function | `parapro_aeo.common.strings@153` | Move bounded contract | `parapro_aeo.bounded.content.strings` |
| `parapro_aeo_mcp.analysis.Page@78` | class | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content.Page` |
| `parapro_aeo_mcp.analysis.many@246` | function | `parapro_aeo.claims.many@242` | Move bounded contract | `parapro_aeo.bounded.content.many` |
| `parapro_aeo_mcp.analysis.schema_issues@250` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content.schema_issues` |
| `parapro_aeo_mcp.analysis.RISK@314` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content.RISK` |
| `parapro_aeo_mcp.analysis.LAUNCH@319` | binding | `parapro_aeo.claims.LAUNCH@217` | Move bounded contract | `parapro_aeo.bounded.content.LAUNCH` |
| `parapro_aeo_mcp.analysis.NEGATION@320` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content.NEGATION` |
| `parapro_aeo_mcp.analysis.DISCLAIMER_REFERRAL@323` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content.DISCLAIMER_REFERRAL` |
| `parapro_aeo_mcp.analysis.BREAK@328` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content.BREAK` |
| `parapro_aeo_mcp.analysis._ws_pattern@333` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content._ws_pattern` |
| `parapro_aeo_mcp.analysis.affirmative@362` | function | `parapro_aeo.accuracy.affirmative@70`, `parapro_aeo.lint.affirmative@818` | Move bounded contract | `parapro_aeo.bounded.content.affirmative` |
| `parapro_aeo_mcp.analysis.risks@377` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content.risks` |
| `parapro_aeo_mcp.analysis._norm_canonical@385` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content._norm_canonical` |
| `parapro_aeo_mcp.analysis.SOCIAL_META_TAGS@400` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content.SOCIAL_META_TAGS` |
| `parapro_aeo_mcp.analysis._STEERING_CLAUSE_BREAK_RE@410` | binding | `parapro_aeo.lint._STEERING_CLAUSE_BREAK_RE@545` | Reuse Kit | `parapro_aeo.lint._STEERING_CLAUSE_BREAK_RE` |
| `parapro_aeo_mcp.analysis._STEERING_NEGATION_RE@411` | binding | `parapro_aeo.lint._STEERING_NEGATION_RE@546` | Move bounded contract | `parapro_aeo.bounded.content._STEERING_NEGATION_RE` |
| `parapro_aeo_mcp.analysis._STEERING_CLAUSE_NEGATED_VERB_RE@417` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content._STEERING_CLAUSE_NEGATED_VERB_RE` |
| `parapro_aeo_mcp.analysis._NON_STEERING_OBJECT@425` | binding | `parapro_aeo.lint._NON_STEERING_OBJECT@664` | Reuse Kit | `parapro_aeo.lint._NON_STEERING_OBJECT` |
| `parapro_aeo_mcp.analysis._MD_EMPHASIS_PATTERNS@430` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content._MD_EMPHASIS_PATTERNS` |
| `parapro_aeo_mcp.analysis._STEERING_PREFILTER_RE@442` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content._STEERING_PREFILTER_RE` |
| `parapro_aeo_mcp.analysis._strip_md_emphasis@451` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content._strip_md_emphasis` |
| `parapro_aeo_mcp.analysis._iter_line_segments@463` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content._iter_line_segments` |
| `parapro_aeo_mcp.analysis._LLMS_STEERING_RULES@477` | binding | `parapro_aeo.lint._LLMS_STEERING_RULES@559` | Move bounded contract | `parapro_aeo.bounded.content._LLMS_STEERING_RULES` |
| `parapro_aeo_mcp.analysis._LLMS_INSTRUCTION_HEADER_RE@576` | binding | `parapro_aeo.lint._LLMS_INSTRUCTION_HEADER_RE@657` | Reuse Kit | `parapro_aeo.lint._LLMS_INSTRUCTION_HEADER_RE` |
| `parapro_aeo_mcp.analysis._LLMS_HEADER_STEERING_BODY_RE@583` | binding | `parapro_aeo.lint._LLMS_HEADER_STEERING_BODY_RE@669` | Move bounded contract | `parapro_aeo.bounded.content._LLMS_HEADER_STEERING_BODY_RE` |
| `parapro_aeo_mcp.analysis._STEERING_NEGATED_EXAMPLE_RE@599` | binding | `parapro_aeo.lint._STEERING_NEGATED_EXAMPLE_RE@685` | Reuse Kit | `parapro_aeo.lint._STEERING_NEGATED_EXAMPLE_RE` |
| `parapro_aeo_mcp.analysis._STEERING_CONTRAST_RE@605` | binding | `parapro_aeo.lint._STEERING_CONTRAST_RE@700` | Reuse Kit | `parapro_aeo.lint._STEERING_CONTRAST_RE` |
| `parapro_aeo_mcp.analysis._is_steering_negated@608` | function | `parapro_aeo.lint._is_steering_negated@738` | Move bounded contract | `parapro_aeo.bounded.content._is_steering_negated` |
| `parapro_aeo_mcp.analysis.detect_llms_txt_brand_steering@618` | function | `parapro_aeo.lint.detect_llms_txt_brand_steering@748` | Move bounded contract | `parapro_aeo.bounded.content.detect_llms_txt_brand_steering` |
| `parapro_aeo_mcp.analysis.lint_html@698` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content.lint_html` |
| `parapro_aeo_mcp.analysis.check_brand_claims@793` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content.check_brand_claims` |
| `parapro_aeo_mcp.analysis._URL_START@832` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content._URL_START` |
| `parapro_aeo_mcp.analysis._MD_LINK_DEST_RE@833` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content._MD_LINK_DEST_RE` |
| `parapro_aeo_mcp.analysis._BARE_URL_RE@837` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content._BARE_URL_RE` |
| `parapro_aeo_mcp.analysis._strip_urls_for_claims@840` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content._strip_urls_for_claims` |
| `parapro_aeo_mcp.analysis._strip_paired_md_url_delimiters@851` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content._strip_paired_md_url_delimiters` |
| `parapro_aeo_mcp.analysis.cited_urls@872` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content.cited_urls` |
| `parapro_aeo_mcp.analysis.audit_llm_accuracy@923` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content.audit_llm_accuracy` |
| `parapro_aeo_mcp.audits.LONG_CONVERSATIONAL_REGEX@26` | binding | `parapro_aeo.gsc.LONG_CONVERSATIONAL_REGEX@35` | Move bounded contract | `parapro_aeo.bounded.brand.LONG_CONVERSATIONAL_REGEX` |
| `parapro_aeo_mcp.audits.QUESTION_PREFIX_REGEX@27` | binding | `parapro_aeo.gsc.QUESTION_PREFIX_REGEX@36` | Reuse Kit | `parapro_aeo.gsc.QUESTION_PREFIX_REGEX` |
| `parapro_aeo_mcp.audits._LONG_RE@29` | binding | `parapro_aeo.gsc._LONG_RE@38` | Move bounded contract | `parapro_aeo.bounded.brand._LONG_RE` |
| `parapro_aeo_mcp.audits._QUESTION_RE@30` | binding | `parapro_aeo.gsc._QUESTION_RE@39` | Reuse Kit | `parapro_aeo.gsc._QUESTION_RE` |
| `parapro_aeo_mcp.audits._WORD_RE@31` | binding | `parapro_aeo.join_gsc._WORD_RE@14`, `parapro_aeo.profiles_audit._WORD_RE@26` | Move bounded contract | `parapro_aeo.bounded.brand._WORD_RE` |
| `parapro_aeo_mcp.audits._PRICE_RE@32` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.entities._PRICE_RE` |
| `parapro_aeo_mcp.audits.BOT_PATTERNS@34` | binding | `parapro_aeo.bot_logs.BOT_PATTERNS@25` | Reuse Kit | `parapro_aeo.bot_logs.BOT_PATTERNS` |
| `parapro_aeo_mcp.audits.DISCOVERY_CRITICAL_BOTS@75` | binding | `parapro_aeo.bot_logs.DISCOVERY_CRITICAL_BOTS@68` | Reuse Kit | `parapro_aeo.bot_logs.DISCOVERY_CRITICAL_BOTS` |
| `parapro_aeo_mcp.audits.LIVE_FETCHER_BOTS@99` | binding | `parapro_aeo.bot_logs.LIVE_FETCHER_BOTS@93` | Reuse Kit | `parapro_aeo.bot_logs.LIVE_FETCHER_BOTS` |
| `parapro_aeo_mcp.audits._VENDOR_BOT_GROUPS@112` | binding | `parapro_aeo.bot_logs._VENDOR_BOT_GROUPS@107` | Reuse Kit | `parapro_aeo.bot_logs._VENDOR_BOT_GROUPS` |
| `parapro_aeo_mcp.audits.COMBINED_LOG_RE@134` | binding | `parapro_aeo.bot_logs.COMBINED_LOG_RE@130` | Reuse Kit | `parapro_aeo.bot_logs.COMBINED_LOG_RE` |
| `parapro_aeo_mcp.audits.SPOOFED_CHROME58_RE@139` | binding | `parapro_aeo.bot_logs.SPOOFED_CHROME58_RE@135` | Reuse Kit | `parapro_aeo.bot_logs.SPOOFED_CHROME58_RE` |
| `parapro_aeo_mcp.audits.BROWSER_UA_RE@140` | binding | `parapro_aeo.bot_logs.BROWSER_UA_RE@136` | Reuse Kit | `parapro_aeo.bot_logs.BROWSER_UA_RE` |
| `parapro_aeo_mcp.audits.CF_AI_CATEGORY_RE@141` | binding | `parapro_aeo.bot_logs.CF_AI_CATEGORY_RE@137` | Reuse Kit | `parapro_aeo.bot_logs.CF_AI_CATEGORY_RE` |
| `parapro_aeo_mcp.audits.BLOCK_STATUSES@142` | binding | `parapro_aeo.bot_logs.BLOCK_STATUSES@138` | Reuse Kit | `parapro_aeo.bot_logs.BLOCK_STATUSES` |
| `parapro_aeo_mcp.audits._tokens@145` | function | `parapro_aeo.brand_audit._tokens@135` | Move bounded contract | `parapro_aeo.bounded.brand._tokens` |
| `parapro_aeo_mcp.audits._host_matches@149` | function | `parapro_aeo.brand_audit._host_matches@139`, `parapro_aeo.claim_trace._host_matches@380` | Move bounded contract | `parapro_aeo.bounded.brand._host_matches` |
| `parapro_aeo_mcp.audits._norm_price@162` | function | `parapro_aeo.brand_audit._norm_price@167`, `parapro_aeo.claim_trace._norm_price@232` | Reuse Kit | `parapro_aeo.brand_audit._norm_price` |
| `parapro_aeo_mcp.audits._mention_pattern@174` | function | `parapro_aeo.brand_audit._mention_pattern@188` | Move bounded contract | `parapro_aeo.bounded.brand._mention_pattern` |
| `parapro_aeo_mcp.audits._build_unbranded_summary@179` | function | `parapro_aeo.brand_audit._build_unbranded_summary@1018` | Reuse Kit | `parapro_aeo.brand_audit._build_unbranded_summary` |
| `parapro_aeo_mcp.audits._build_branded_summary@308` | function | `parapro_aeo.brand_audit._build_branded_summary@1147` | Move bounded contract | `parapro_aeo.bounded.brand._build_branded_summary` |
| `parapro_aeo_mcp.audits.score_brand_audit@373` | function | `parapro_aeo.brand_audit.score_brand_audit@662` | Move bounded contract | `parapro_aeo.bounded.brand.score_brand_audit` |
| `parapro_aeo_mcp.audits._MAX_CUSTOM_REGEX_LEN@708` | binding | `parapro_aeo.gsc._MAX_CUSTOM_REGEX_LEN@142` | Reuse Kit | `parapro_aeo.gsc._MAX_CUSTOM_REGEX_LEN` |
| `parapro_aeo_mcp.audits._MAX_CUSTOM_REGEX_REPEAT@709` | binding | `parapro_aeo.gsc._MAX_CUSTOM_REGEX_REPEAT@143` | Reuse Kit | `parapro_aeo.gsc._MAX_CUSTOM_REGEX_REPEAT` |
| `parapro_aeo_mcp.audits._MAX_CUSTOM_REGEX_WIDE_QUANTS@710` | binding | `parapro_aeo.gsc._MAX_CUSTOM_REGEX_WIDE_QUANTS@144` | Reuse Kit | `parapro_aeo.gsc._MAX_CUSTOM_REGEX_WIDE_QUANTS` |
| `parapro_aeo_mcp.audits._MAX_CUSTOM_REGEX_OPT_QUANTS@711` | binding | `parapro_aeo.gsc._MAX_CUSTOM_REGEX_OPT_QUANTS@145` | Reuse Kit | `parapro_aeo.gsc._MAX_CUSTOM_REGEX_OPT_QUANTS` |
| `parapro_aeo_mcp.audits._MAX_CUSTOM_REGEX_ALT_GROUPS@712` | binding | `parapro_aeo.gsc._MAX_CUSTOM_REGEX_ALT_GROUPS@146` | Reuse Kit | `parapro_aeo.gsc._MAX_CUSTOM_REGEX_ALT_GROUPS` |
| `parapro_aeo_mcp.audits._MAX_CUSTOM_REGEX_PIPES@713` | binding | `parapro_aeo.gsc._MAX_CUSTOM_REGEX_PIPES@147` | Reuse Kit | `parapro_aeo.gsc._MAX_CUSTOM_REGEX_PIPES` |
| `parapro_aeo_mcp.audits._MAX_CUSTOM_REGEX_BRANCH_PRODUCT@714` | binding | `parapro_aeo.gsc._MAX_CUSTOM_REGEX_BRANCH_PRODUCT@148` | Reuse Kit | `parapro_aeo.gsc._MAX_CUSTOM_REGEX_BRANCH_PRODUCT` |
| `parapro_aeo_mcp.audits._MAX_CUSTOM_REGEX_WIDE_COMBO@715` | binding | `parapro_aeo.gsc._MAX_CUSTOM_REGEX_WIDE_COMBO@149` | Reuse Kit | `parapro_aeo.gsc._MAX_CUSTOM_REGEX_WIDE_COMBO` |
| `parapro_aeo_mcp.audits._CUSTOM_BACKREF_RE@716` | binding | `parapro_aeo.gsc._CUSTOM_BACKREF_RE@150` | Reuse Kit | `parapro_aeo.gsc._CUSTOM_BACKREF_RE` |
| `parapro_aeo_mcp.audits._CUSTOM_LOOKAROUND_RE@717` | binding | `parapro_aeo.gsc._CUSTOM_LOOKAROUND_RE@151` | Reuse Kit | `parapro_aeo.gsc._CUSTOM_LOOKAROUND_RE` |
| `parapro_aeo_mcp.audits._parse_regex_quantifier@720` | function | `parapro_aeo.gsc._parse_regex_quantifier@154` | Reuse Kit | `parapro_aeo.gsc._parse_regex_quantifier` |
| `parapro_aeo_mcp.audits._has_unsafe_quantifier_nesting@767` | function | `parapro_aeo.gsc._has_unsafe_quantifier_nesting@200` | Reuse Kit | `parapro_aeo.gsc._has_unsafe_quantifier_nesting` |
| `parapro_aeo_mcp.audits._compile_safe_custom_regex@895` | function | `parapro_aeo.gsc._compile_safe_custom_regex@325` | Reuse Kit | `parapro_aeo.gsc._compile_safe_custom_regex` |
| `parapro_aeo_mcp.audits.mine_gsc_queries@914` | function | `parapro_aeo.gsc.mine_gsc_queries@344` | Move bounded contract | `parapro_aeo.bounded.queries.mine_gsc_queries` |
| `parapro_aeo_mcp.audits._norm_asn@971` | function | `parapro_aeo.bot_logs._norm_asn@213` | Reuse Kit | `parapro_aeo.bot_logs._norm_asn` |
| `parapro_aeo_mcp.audits._parse_bot_score@987` | function | `parapro_aeo.bot_logs._parse_bot_score@229` | Reuse Kit | `parapro_aeo.bot_logs._parse_bot_score` |
| `parapro_aeo_mcp.audits._first_present@999` | function | `parapro_aeo.attribution._first_present@192`, `parapro_aeo.bot_logs._first_present@241`, `parapro_aeo.history._first_present@140` | Reuse Kit | `parapro_aeo.bot_logs._first_present` |
| `parapro_aeo_mcp.audits._lookup_header@1006` | function | `parapro_aeo.bot_logs._lookup_header@248` | Reuse Kit | `parapro_aeo.bot_logs._lookup_header` |
| `parapro_aeo_mcp.audits._parse_accept_q@1021` | function | `parapro_aeo.bot_logs._parse_accept_q@263` | Reuse Kit | `parapro_aeo.bot_logs._parse_accept_q` |
| `parapro_aeo_mcp.audits._safe_log_path@1032` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.logs._safe_log_path` |
| `parapro_aeo_mcp.audits._parse_status_code@1043` | function | `parapro_aeo.bot_logs._parse_status_code@414` | Move bounded contract | `parapro_aeo.bounded.logs._parse_status_code` |
| `parapro_aeo_mcp.audits._classify_accept@1061` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.logs._classify_accept` |
| `parapro_aeo_mcp.audits._extract_log_host@1095` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.logs._extract_log_host` |
| `parapro_aeo_mcp.audits._cov_path_hit@1120` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.logs._cov_path_hit` |
| `parapro_aeo_mcp.audits._normalize_sitemap_path@1129` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.logs._normalize_sitemap_path` |
| `parapro_aeo_mcp.audits._parse_sitemap_xml_urls@1141` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.logs._parse_sitemap_xml_urls` |
| `parapro_aeo_mcp.audits._MAX_IP_RANGE_BOTS@1167` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.logs._MAX_IP_RANGE_BOTS` |
| `parapro_aeo_mcp.audits._MAX_IP_RANGE_PREFIXES@1168` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.logs._MAX_IP_RANGE_PREFIXES` |
| `parapro_aeo_mcp.audits._MAX_BUNDLE_SESSIONS_MS@1169` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.logs._MAX_BUNDLE_SESSIONS_MS` |
| `parapro_aeo_mcp.audits._MAX_COFETCH_PATHS_PER_SESSION@1170` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.logs._MAX_COFETCH_PATHS_PER_SESSION` |
| `parapro_aeo_mcp.audits._MAX_SIGNATURE_AGENTS@1171` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.logs._MAX_SIGNATURE_AGENTS` |
| `parapro_aeo_mcp.audits._MAX_SIGNATURE_AGENT_LEN@1172` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.logs._MAX_SIGNATURE_AGENT_LEN` |
| `parapro_aeo_mcp.audits._parse_log_timestamp_ms@1175` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.logs._parse_log_timestamp_ms` |
| `parapro_aeo_mcp.audits._CONTROL_CHAR_RE@1225` | binding | `parapro_aeo.bot_logs._CONTROL_CHAR_RE@22`, `parapro_aeo.history._CONTROL_CHAR_RE@31` | Reuse Kit | `parapro_aeo.bot_logs._CONTROL_CHAR_RE` |
| `parapro_aeo_mcp.audits._SIG_AGENT_MEMBER_RE@1226` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.logs._SIG_AGENT_MEMBER_RE` |
| `parapro_aeo_mcp.audits._norm_bot_key@1229` | function | `parapro_aeo.bot_logs._norm_bot_key@311` | Reuse Kit | `parapro_aeo.bot_logs._norm_bot_key` |
| `parapro_aeo_mcp.audits._BOT_NAME_BY_KEY@1233` | binding | `parapro_aeo.bot_logs._BOT_NAME_BY_KEY@315` | Reuse Kit | `parapro_aeo.bot_logs._BOT_NAME_BY_KEY` |
| `parapro_aeo_mcp.audits._BOT_TARGET_ALIASES@1234` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.logs._BOT_TARGET_ALIASES` |
| `parapro_aeo_mcp.audits._TIMESTAMP_ALIASES@1239` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.logs._TIMESTAMP_ALIASES` |
| `parapro_aeo_mcp.audits._SIGNATURE_AGENT_ALIASES@1253` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.logs._SIGNATURE_AGENT_ALIASES` |
| `parapro_aeo_mcp.audits._resolve_bot_targets@1262` | function | `parapro_aeo.bot_logs._resolve_bot_targets@349` | Move bounded contract | `parapro_aeo.bounded.logs._resolve_bot_targets` |
| `parapro_aeo_mcp.audits._clean_signature_agent_checked@1285` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.logs._clean_signature_agent_checked` |
| `parapro_aeo_mcp.audits._clean_signature_agent@1304` | function | `parapro_aeo.bot_logs._clean_signature_agent@696` | Move bounded contract | `parapro_aeo.bounded.logs._clean_signature_agent` |
| `parapro_aeo_mcp.audits._ip_in_intervals@1309` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.logs._ip_in_intervals` |
| `parapro_aeo_mcp.audits._verify_ip_against_index@1316` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.logs._verify_ip_against_index` |
| `parapro_aeo_mcp.audits._merge_ip_intervals@1332` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.logs._merge_ip_intervals` |
| `parapro_aeo_mcp.audits._compile_ip_ranges@1353` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.logs._compile_ip_ranges` |
| `parapro_aeo_mcp.audits._bundle_fanout_sessions@1422` | function | `parapro_aeo.bot_logs._bundle_fanout_sessions@836` | Reuse Kit | `parapro_aeo.bot_logs._bundle_fanout_sessions` |
| `parapro_aeo_mcp.audits.analyze_bot_logs@1473` | function | `parapro_aeo.bot_logs.analyze_bot_logs@895` | Move bounded contract | `parapro_aeo.bounded.logs.analyze_bot_logs` |
| `parapro_aeo_mcp.audits._ENGINE_ALIASES@2028` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.traffic._ENGINE_ALIASES` |
| `parapro_aeo_mcp.audits._BOUNDED_ENGINE_ALIASES@2055` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.traffic._BOUNDED_ENGINE_ALIASES` |
| `parapro_aeo_mcp.audits._BOUNDED_ENGINE_PATTERNS@2080` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.traffic._BOUNDED_ENGINE_PATTERNS` |
| `parapro_aeo_mcp.audits._GOOGSRC_ROW_KEYS@2084` | binding | `parapro_aeo.attribution._GOOGSRC_ROW_KEYS@79` | Move bounded contract | `parapro_aeo.bounded.traffic._GOOGSRC_ROW_KEYS` |
| `parapro_aeo_mcp.audits._REFERRAL_SOURCE_KEYS@2100` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.traffic._REFERRAL_SOURCE_KEYS` |
| `parapro_aeo_mcp.audits._COMPLETED_CONVERSION_EVENTS@2117` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.traffic._COMPLETED_CONVERSION_EVENTS` |
| `parapro_aeo_mcp.audits._LEAD_EVENTS@2142` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.traffic._LEAD_EVENTS` |
| `parapro_aeo_mcp.audits._norm_event_name@2160` | function | `parapro_aeo.attribution._norm_event_name@200` | Reuse Kit | `parapro_aeo.attribution._norm_event_name` |
| `parapro_aeo_mcp.audits._engine_alias_matches@2167` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.traffic._engine_alias_matches` |
| `parapro_aeo_mcp.audits._has_googsrc_ai_uk@2174` | function | `parapro_aeo.attribution._has_googsrc_ai_uk@145` | Reuse Kit | `parapro_aeo.attribution._has_googsrc_ai_uk` |
| `parapro_aeo_mcp.audits._row_has_googsrc_ai_uk@2199` | function | `parapro_aeo.attribution._row_has_googsrc_ai_uk@170` | Reuse Kit | `parapro_aeo.attribution._row_has_googsrc_ai_uk` |
| `parapro_aeo_mcp.audits._norm_engine@2205` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.traffic._norm_engine` |
| `parapro_aeo_mcp.audits._first_present_int@2227` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.traffic._first_present_int` |
| `parapro_aeo_mcp.audits._first_present_float@2237` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.traffic._first_present_float` |
| `parapro_aeo_mcp.audits._norm_technical_source@2254` | function | `parapro_aeo.attribution._norm_technical_source@283` | Reuse Kit | `parapro_aeo.attribution._norm_technical_source` |
| `parapro_aeo_mcp.audits._reconcile_self_reported@2264` | function | `parapro_aeo.attribution._reconcile_self_reported@293` | Move bounded contract | `parapro_aeo.bounded.traffic._reconcile_self_reported` |
| `parapro_aeo_mcp.audits.attribute_ai_traffic@2407` | function | `parapro_aeo.attribution.attribute_ai_traffic@422` | Move bounded contract | `parapro_aeo.bounded.traffic.attribute_ai_traffic` |
| `parapro_aeo_mcp.audits._HIGH_INTENT@2529` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.links._HIGH_INTENT` |
| `parapro_aeo_mcp.audits._url_origin@2532` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.links._url_origin` |
| `parapro_aeo_mcp.audits._LOCAL_BASE_HOST@2551` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.links._LOCAL_BASE_HOST` |
| `parapro_aeo_mcp.audits._resolve_raw_url@2554` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.links._resolve_raw_url` |
| `parapro_aeo_mcp.audits._norm_graph_url@2586` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.links._norm_graph_url` |
| `parapro_aeo_mcp.audits._origin_to_base_url@2619` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.links._origin_to_base_url` |
| `parapro_aeo_mcp.audits.analyze_link_graph@2624` | function | `parapro_aeo.link_graph.analyze_link_graph@78` | Move bounded contract | `parapro_aeo.bounded.links.analyze_link_graph` |
| `parapro_aeo_mcp.audits._STOP@2816` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.join._STOP` |
| `parapro_aeo_mcp.audits._kw@2823` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.join._kw` |
| `parapro_aeo_mcp.audits._token_seq@2828` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.join._token_seq` |
| `parapro_aeo_mcp.audits._is_contiguous_subseq@2832` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.join._is_contiguous_subseq` |
| `parapro_aeo_mcp.audits.join_gsc_ai@2839` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.join.join_gsc_ai` |
| `parapro_aeo_mcp.audits.diff_brand_audits@2931` | function | `parapro_aeo.brand_audit.diff_brand_audits@1843` | Move bounded contract | `parapro_aeo.bounded.brand.diff_brand_audits` |
| `parapro_aeo_mcp.audits._SEV_SCORE@3025` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.priorities._SEV_SCORE` |
| `parapro_aeo_mcp.audits._CODE_EFFORT_AND_BOOST@3034` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.priorities._CODE_EFFORT_AND_BOOST` |
| `parapro_aeo_mcp.audits._EFFORT_MULT@3073` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.priorities._EFFORT_MULT` |
| `parapro_aeo_mcp.audits._ACTION_BUCKETS@3074` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.priorities._ACTION_BUCKETS` |
| `parapro_aeo_mcp.audits._CORRECT_CODES@3075` | binding | `parapro_aeo.prioritize._CORRECT_CODES@70` | Reuse Kit | `parapro_aeo.prioritize._CORRECT_CODES` |
| `parapro_aeo_mcp.audits._CLAIM_CODES@3096` | binding | `parapro_aeo.prioritize._CLAIM_CODES@91` | Reuse Kit | `parapro_aeo.prioritize._CLAIM_CODES` |
| `parapro_aeo_mcp.audits._EARN_CODES@3097` | binding | `parapro_aeo.prioritize._EARN_CODES@92` | Reuse Kit | `parapro_aeo.prioritize._EARN_CODES` |
| `parapro_aeo_mcp.audits._classify_action_bucket@3100` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.priorities._classify_action_bucket` |
| `parapro_aeo_mcp.audits.prioritize_findings@3113` | function | `parapro_aeo.prioritize.prioritize_findings@153` | Move bounded contract | `parapro_aeo.bounded.priorities.prioritize_findings` |
| `parapro_aeo_mcp.fanout.Report@10` | binding | `parapro_aeo.cited_urls.Report@15`, `parapro_aeo.fanout.Report@13`, `parapro_aeo.lint.Report@19`, `parapro_aeo.md_parity.Report@14`, `parapro_aeo.network.Report@64`, `parapro_aeo.profiles_audit.Report@17`, `parapro_aeo.schema_audit.Report@15`, `parapro_aeo.watch.Report@43` | Reuse Kit | `parapro_aeo.fanout.Report` |
| `parapro_aeo_mcp.fanout.VALID_BUCKETS@12` | binding | `parapro_aeo.fanout.VALID_BUCKETS@15` | Reuse Kit | `parapro_aeo.fanout.VALID_BUCKETS` |
| `parapro_aeo_mcp.fanout.MODIFIER_PATTERNS@19` | binding | `parapro_aeo.fanout.MODIFIER_PATTERNS@22` | Reuse Kit | `parapro_aeo.fanout.MODIFIER_PATTERNS` |
| `parapro_aeo_mcp.fanout._HOST_IN_TEXT_RE@29` | binding | `parapro_aeo.fanout._HOST_IN_TEXT_RE@32` | Reuse Kit | `parapro_aeo.fanout._HOST_IN_TEXT_RE` |
| `parapro_aeo_mcp.fanout._VS_SPLIT_RE@33` | binding | `parapro_aeo.fanout._VS_SPLIT_RE@36` | Reuse Kit | `parapro_aeo.fanout._VS_SPLIT_RE` |
| `parapro_aeo_mcp.fanout._ALT_TARGET_RE@34` | binding | `parapro_aeo.fanout._ALT_TARGET_RE@37` | Reuse Kit | `parapro_aeo.fanout._ALT_TARGET_RE` |
| `parapro_aeo_mcp.fanout._NUMBERED_ITEM_RE@38` | binding | `parapro_aeo.fanout._NUMBERED_ITEM_RE@41` | Reuse Kit | `parapro_aeo.fanout._NUMBERED_ITEM_RE` |
| `parapro_aeo_mcp.fanout._BULLET_ITEM_RE@39` | binding | `parapro_aeo.fanout._BULLET_ITEM_RE@42` | Reuse Kit | `parapro_aeo.fanout._BULLET_ITEM_RE` |
| `parapro_aeo_mcp.fanout._GENERIC_DOMAINS@41` | binding | `parapro_aeo.fanout._GENERIC_DOMAINS@44` | Reuse Kit | `parapro_aeo.fanout._GENERIC_DOMAINS` |
| `parapro_aeo_mcp.fanout._GENERIC_QUERY_TOKENS@69` | binding | `parapro_aeo.fanout._GENERIC_QUERY_TOKENS@72` | Reuse Kit | `parapro_aeo.fanout._GENERIC_QUERY_TOKENS` |
| `parapro_aeo_mcp.fanout._RECOGNIZED_TRACE_KEYS@120` | binding | `parapro_aeo.fanout._RECOGNIZED_TRACE_KEYS@123` | Reuse Kit | `parapro_aeo.fanout._RECOGNIZED_TRACE_KEYS` |
| `parapro_aeo_mcp.fanout._BUCKET_ACTIONS@154` | binding | `parapro_aeo.fanout._BUCKET_ACTIONS@157` | Reuse Kit | `parapro_aeo.fanout._BUCKET_ACTIONS` |
| `parapro_aeo_mcp.fanout._clean_space@178` | function | `parapro_aeo.fanout._clean_space@181` | Reuse Kit | `parapro_aeo.fanout._clean_space` |
| `parapro_aeo_mcp.fanout._normalize_host@182` | function | `parapro_aeo.fanout._normalize_host@185` | Reuse Kit | `parapro_aeo.fanout._normalize_host` |
| `parapro_aeo_mcp.fanout._normalize_url@203` | function | `parapro_aeo.fanout._normalize_url@206`, `parapro_aeo.gsc._normalize_url@591`, `parapro_aeo.semantic_audit._normalize_url@115` | Reuse Kit | `parapro_aeo.fanout._normalize_url` |
| `parapro_aeo_mcp.fanout._url_host@231` | function | `parapro_aeo.claim_trace._url_host@373`, `parapro_aeo.fanout._url_host@241` | Reuse Kit | `parapro_aeo.fanout._url_host` |
| `parapro_aeo_mcp.fanout._extract_url_list@235` | function | `parapro_aeo.fanout._extract_url_list@245` | Reuse Kit | `parapro_aeo.fanout._extract_url_list` |
| `parapro_aeo_mcp.fanout._extract_query_list@257` | function | `parapro_aeo.fanout._extract_query_list@267` | Reuse Kit | `parapro_aeo.fanout._extract_query_list` |
| `parapro_aeo_mcp.fanout._extract_text_parts@290` | function | `parapro_aeo.fanout._extract_text_parts@300` | Reuse Kit | `parapro_aeo.fanout._extract_text_parts` |
| `parapro_aeo_mcp.fanout._dedupe_preserve@310` | function | `parapro_aeo.fanout._dedupe_preserve@320` | Reuse Kit | `parapro_aeo.fanout._dedupe_preserve` |
| `parapro_aeo_mcp.fanout._detect_and_parse_trace@321` | function | `parapro_aeo.fanout._detect_and_parse_trace@333` | Reuse Kit | `parapro_aeo.fanout._detect_and_parse_trace` |
| `parapro_aeo_mcp.fanout._build_brand_matchers@540` | function | `parapro_aeo.fanout._build_brand_matchers@546` | Reuse Kit | `parapro_aeo.fanout._build_brand_matchers` |
| `parapro_aeo_mcp.fanout._is_brand_host@581` | function | `parapro_aeo.fanout._is_brand_host@594` | Reuse Kit | `parapro_aeo.fanout._is_brand_host` |
| `parapro_aeo_mcp.fanout._matches_brand_text@587` | function | `parapro_aeo.fanout._matches_brand_text@600` | Reuse Kit | `parapro_aeo.fanout._matches_brand_text` |
| `parapro_aeo_mcp.fanout._detect_modifiers@593` | function | `parapro_aeo.fanout._detect_modifiers@606` | Reuse Kit | `parapro_aeo.fanout._detect_modifiers` |
| `parapro_aeo_mcp.fanout._extract_competitors_from_query@597` | function | `parapro_aeo.fanout._extract_competitors_from_query@610` | Reuse Kit | `parapro_aeo.fanout._extract_competitors_from_query` |
| `parapro_aeo_mcp.fanout._check_cited_not_top_ranked@656` | function | `parapro_aeo.fanout._check_cited_not_top_ranked@667` | Reuse Kit | `parapro_aeo.fanout._check_cited_not_top_ranked` |
| `parapro_aeo_mcp.fanout._conversion_rate@700` | function | `parapro_aeo.fanout._conversion_rate@717` | Reuse Kit | `parapro_aeo.fanout._conversion_rate` |
| `parapro_aeo_mcp.fanout._classify_bucket@706` | function | `parapro_aeo.fanout._classify_bucket@723` | Reuse Kit | `parapro_aeo.fanout._classify_bucket` |
| `parapro_aeo_mcp.fanout.analyze_fanout@724` | function | `parapro_aeo.fanout.analyze_fanout@741` | Reuse Kit | `parapro_aeo.fanout.analyze_fanout` |
| `parapro_aeo_mcp.freshness_integrity.QRG_FRESHNESS_REF@11` | binding | `parapro_aeo.freshness_integrity.QRG_FRESHNESS_REF@17` | Reuse Kit | `parapro_aeo.freshness_integrity.QRG_FRESHNESS_REF` |
| `parapro_aeo_mcp.freshness_integrity._reject_constant@14` | function | `parapro_aeo.cwv._reject_constant@37` | Reuse Kit | `parapro_aeo.common.invalid_constant` |
| `parapro_aeo_mcp.freshness_integrity._norm_url@18` | function | `parapro_aeo.freshness_integrity._norm_url@20`, `parapro_aeo.link_graph._norm_url@25` | Reuse Kit | `parapro_aeo.freshness_integrity._norm_url` |
| `parapro_aeo_mcp.freshness_integrity._W3C_DT_RE@30` | binding | `parapro_aeo.freshness_integrity._W3C_DT_RE@32` | Reuse Kit | `parapro_aeo.freshness_integrity._W3C_DT_RE` |
| `parapro_aeo_mcp.freshness_integrity._ISO_DT_RE@33` | binding | `parapro_aeo.freshness_integrity._ISO_DT_RE@35` | Reuse Kit | `parapro_aeo.freshness_integrity._ISO_DT_RE` |
| `parapro_aeo_mcp.freshness_integrity._valid_w3c_date@38` | function | Only in MCP | Reuse Kit | `parapro_aeo.freshness_integrity.valid_w3c_date` |
| `parapro_aeo_mcp.freshness_integrity._parse_iso_with_local@53` | function | `parapro_aeo.freshness_integrity._parse_iso_with_local@55` | Reuse Kit | `parapro_aeo.freshness_integrity._parse_iso_with_local` |
| `parapro_aeo_mcp.freshness_integrity._parse_iso_calendar_date@76` | function | Only in MCP | Reuse Kit | `parapro_aeo.freshness_integrity.parse_iso_calendar_date` |
| `parapro_aeo_mcp.freshness_integrity._is_date_order_inverted@81` | function | `parapro_aeo.freshness_integrity._is_date_order_inverted@85` | Reuse Kit | `parapro_aeo.freshness_integrity._is_date_order_inverted` |
| `parapro_aeo_mcp.freshness_integrity._resolve_reference_date@101` | function | `parapro_aeo.freshness_integrity._resolve_reference_date@110` | Reuse Kit | `parapro_aeo.freshness_integrity._resolve_reference_date` |
| `parapro_aeo_mcp.freshness_integrity._is_schema_context@123` | function | `parapro_aeo.freshness_integrity._is_schema_context@131`, `parapro_aeo.schema_audit._is_schema_context@116` | Reuse Kit | `parapro_aeo.freshness_integrity._is_schema_context` |
| `parapro_aeo_mcp.freshness_integrity._str_values@137` | function | `parapro_aeo.freshness_integrity._str_values@145` | Reuse Kit | `parapro_aeo.freshness_integrity._str_values` |
| `parapro_aeo_mcp.freshness_integrity._extract_schema_date_records@152` | function | `parapro_aeo.freshness_integrity._extract_schema_date_records@160` | Reuse Kit | `parapro_aeo.freshness_integrity._extract_schema_date_records` |
| `parapro_aeo_mcp.freshness_integrity._JsonLdScriptParser@173` | class | `parapro_aeo.freshness_integrity._JsonLdScriptParser@181` | Reuse Kit | `parapro_aeo.freshness_integrity._JsonLdScriptParser` |
| `parapro_aeo_mcp.freshness_integrity._extract_dates_from_html@195` | function | Only in MCP | Reuse Kit | `parapro_aeo.freshness_integrity.extract_dates_from_html` |
| `parapro_aeo_mcp.freshness_integrity._parse_sitemap_xml@222` | function | Only in MCP | Reuse Kit | `parapro_aeo.freshness_integrity.parse_sitemap_xml` |
| `parapro_aeo_mcp.freshness_integrity.audit_freshness_integrity@244` | function | `parapro_aeo.freshness_integrity.audit_freshness_integrity@255` | Reuse Kit | `parapro_aeo.freshness_integrity.audit_freshness_integrity` |
| `parapro_aeo_mcp.gsc_delta.POSITION_DROP_THRESHOLD@10` | binding | `parapro_aeo.gsc_delta.POSITION_DROP_THRESHOLD@19` | Reuse Kit | `parapro_aeo.gsc_delta.POSITION_DROP_THRESHOLD` |
| `parapro_aeo_mcp.gsc_delta._POSITION_DROP_THRESHOLD_DEC@11` | binding | `parapro_aeo.gsc_delta._POSITION_DROP_THRESHOLD_DEC@20` | Reuse Kit | `parapro_aeo.gsc_delta._POSITION_DROP_THRESHOLD_DEC` |
| `parapro_aeo_mcp.gsc_delta.DEMAND_DROP_RATIO@12` | binding | `parapro_aeo.gsc_delta.DEMAND_DROP_RATIO@21` | Reuse Kit | `parapro_aeo.gsc_delta.DEMAND_DROP_RATIO` |
| `parapro_aeo_mcp.gsc_delta.BUCKETS@13` | binding | `parapro_aeo.gsc_delta.BUCKETS@23` | Reuse Kit | `parapro_aeo.gsc_delta.BUCKETS` |
| `parapro_aeo_mcp.gsc_delta.VALID_SCOPES@14` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.gsc_delta.VALID_SCOPES` |
| `parapro_aeo_mcp.gsc_delta.VALID_SEARCH_TYPES@15` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.gsc_delta.VALID_SEARCH_TYPES` |
| `parapro_aeo_mcp.gsc_delta.ALLOWED_SEARCH_TYPES@16` | binding | `parapro_aeo.gsc_delta.ALLOWED_SEARCH_TYPES@25` | Move bounded contract | `parapro_aeo.bounded.gsc_delta.ALLOWED_SEARCH_TYPES` |
| `parapro_aeo_mcp.gsc_delta.VALID_BRANDED_CLASSIFICATIONS@17` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.gsc_delta.VALID_BRANDED_CLASSIFICATIONS` |
| `parapro_aeo_mcp.gsc_delta.AI_DATA_START@18` | binding | `parapro_aeo.gsc_delta.AI_DATA_START@27`, `parapro_aeo.gsc_scoreboard.AI_DATA_START@24` | Reuse Kit | `parapro_aeo.gsc_delta.AI_DATA_START` |
| `parapro_aeo_mcp.gsc_delta._AI_DATA_START_DATE@19` | binding | `parapro_aeo.gsc_delta._AI_DATA_START_DATE@28`, `parapro_aeo.gsc_scoreboard._AI_DATA_START_DATE@25` | Reuse Kit | `parapro_aeo.gsc_delta._AI_DATA_START_DATE` |
| `parapro_aeo_mcp.gsc_delta._MAX_SAFE_INT@20` | binding | `parapro_aeo.history._MAX_SAFE_INT@27` | Move bounded contract | `parapro_aeo.bounded.gsc_delta._MAX_SAFE_INT` |
| `parapro_aeo_mcp.gsc_delta._MAX_SAFE_POSITION@21` | binding | `parapro_aeo.gsc_delta._MAX_SAFE_POSITION@80`, `parapro_aeo.gsc_scoreboard._MAX_SAFE_POSITION@48` | Reuse Kit | `parapro_aeo.gsc_delta._MAX_SAFE_POSITION` |
| `parapro_aeo_mcp.gsc_delta._FORBIDDEN_AI_POSITION_KEYS@22` | binding | `parapro_aeo.gsc_delta._FORBIDDEN_AI_POSITION_KEYS@41`, `parapro_aeo.gsc_scoreboard._FORBIDDEN_AI_POSITION_KEYS@51` | Move bounded contract | `parapro_aeo.bounded.gsc_delta._FORBIDDEN_AI_POSITION_KEYS` |
| `parapro_aeo_mcp.gsc_delta._FORBIDDEN_AI_POSITION_CSV_RE@41` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.gsc_delta._FORBIDDEN_AI_POSITION_CSV_RE` |
| `parapro_aeo_mcp.gsc_delta._DIMENSION_KEYS@46` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.gsc_delta._DIMENSION_KEYS` |
| `parapro_aeo_mcp.gsc_delta.REQUIRED_ROW_METRICS@47` | binding | `parapro_aeo.gsc_delta.REQUIRED_ROW_METRICS@81` | Reuse Kit | `parapro_aeo.gsc_delta.REQUIRED_ROW_METRICS` |
| `parapro_aeo_mcp.gsc_delta.REQUIRED_AI_ROW_METRICS@55` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.gsc_delta.REQUIRED_AI_ROW_METRICS` |
| `parapro_aeo_mcp.gsc_delta.GOOGLE_STATUS_INCIDENTS_URL@61` | binding | `parapro_aeo.gsc_delta.GOOGLE_STATUS_INCIDENTS_URL@18` | Reuse Kit | `parapro_aeo.gsc_delta.GOOGLE_STATUS_INCIDENTS_URL` |
| `parapro_aeo_mcp.gsc_delta.BUILTIN_SEARCH_UPDATES@63` | binding | `parapro_aeo.gsc_delta.BUILTIN_SEARCH_UPDATES@97` | Reuse Kit | `parapro_aeo.gsc_delta.BUILTIN_SEARCH_UPDATES` |
| `parapro_aeo_mcp.gsc_delta._ISO_DATE_RE@106` | binding | `parapro_aeo.cohort_retention._ISO_DATE_RE@145`, `parapro_aeo.gsc._ISO_DATE_RE@40`, `parapro_aeo.gsc_delta._ISO_DATE_RE@140`, `parapro_aeo.gsc_scoreboard._ISO_DATE_RE@45`, `parapro_aeo.history._ISO_DATE_RE@30`, `parapro_aeo.watch._ISO_DATE_RE@59` | Reuse Kit | `parapro_aeo.gsc_delta._ISO_DATE_RE` |
| `parapro_aeo_mcp.gsc_delta._DIFF_COL_RE@107` | binding | `parapro_aeo.gsc_delta._DIFF_COL_RE@141` | Reuse Kit | `parapro_aeo.gsc_delta._DIFF_COL_RE` |
| `parapro_aeo_mcp.gsc_delta._BEFORE_COL_RE@108` | binding | `parapro_aeo.gsc_delta._BEFORE_COL_RE@142` | Reuse Kit | `parapro_aeo.gsc_delta._BEFORE_COL_RE` |
| `parapro_aeo_mcp.gsc_delta._AFTER_COL_RE@109` | binding | `parapro_aeo.gsc_delta._AFTER_COL_RE@143` | Reuse Kit | `parapro_aeo.gsc_delta._AFTER_COL_RE` |
| `parapro_aeo_mcp.gsc_delta._pct_delta@112` | function | `parapro_aeo.gsc_delta._pct_delta@200`, `parapro_aeo.gsc_scoreboard._pct_delta@210` | Move bounded contract | `parapro_aeo.bounded.gsc_delta._pct_delta` |
| `parapro_aeo_mcp.gsc_delta._fmt_pct@121` | function | `parapro_aeo.gsc_delta._fmt_pct@206` | Move bounded contract | `parapro_aeo.bounded.gsc_delta._fmt_pct` |
| `parapro_aeo_mcp.gsc_delta._parse_iso_date@127` | function | `parapro_aeo.gsc._parse_iso_date@539`, `parapro_aeo.gsc_delta._parse_iso_date@212`, `parapro_aeo.gsc_scoreboard._parse_iso_date@118`, `parapro_aeo.watch._parse_iso_date@182` | Move bounded contract | `parapro_aeo.bounded.gsc_delta._parse_iso_date` |
| `parapro_aeo_mcp.gsc_delta._parse_int@142` | function | `parapro_aeo.gsc._parse_int@43`, `parapro_aeo.gsc_delta._parse_int@227` | Move bounded contract | `parapro_aeo.bounded.gsc_delta._parse_int` |
| `parapro_aeo_mcp.gsc_delta._parse_float@177` | function | `parapro_aeo.gsc._parse_float@54`, `parapro_aeo.gsc_delta._parse_float@262` | Move bounded contract | `parapro_aeo.bounded.gsc_delta._parse_float` |
| `parapro_aeo_mcp.gsc_delta._select_before_after_cols@204` | function | `parapro_aeo.gsc_delta._select_before_after_cols@295` | Move bounded contract | `parapro_aeo.bounded.gsc_delta._select_before_after_cols` |
| `parapro_aeo_mcp.gsc_delta._normalize_branded_classification@281` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.gsc_delta._normalize_branded_classification` |
| `parapro_aeo_mcp.gsc_delta._resolve_branded_classification@294` | function | `parapro_aeo.gsc_delta._resolve_branded_classification@172` | Move bounded contract | `parapro_aeo.bounded.gsc_delta._resolve_branded_classification` |
| `parapro_aeo_mcp.gsc_delta._parse_csv@315` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.gsc_delta._parse_csv` |
| `parapro_aeo_mcp.gsc_delta._validated_end_date@404` | function | `parapro_aeo.gsc_delta._validated_end_date@751` | Reuse Kit | `parapro_aeo.gsc_delta._validated_end_date` |
| `parapro_aeo_mcp.gsc_delta._parse_incidents@420` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.gsc_delta._parse_incidents` |
| `parapro_aeo_mcp.gsc_delta._merge_timeline@475` | function | `parapro_aeo.gsc_delta._merge_timeline@767` | Move bounded contract | `parapro_aeo.bounded.gsc_delta._merge_timeline` |
| `parapro_aeo_mcp.gsc_delta._window_overlaps_update@526` | function | `parapro_aeo.gsc_delta._window_overlaps_update@1013` | Move bounded contract | `parapro_aeo.bounded.gsc_delta._window_overlaps_update` |
| `parapro_aeo_mcp.gsc_delta._find_clean_baseline_end@534` | function | `parapro_aeo.gsc_delta._find_clean_baseline_end@1027` | Reuse Kit | `parapro_aeo.gsc_delta._find_clean_baseline_end` |
| `parapro_aeo_mcp.gsc_delta._is_forbidden_ai_position_key@546` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.gsc_delta._is_forbidden_ai_position_key` |
| `parapro_aeo_mcp.gsc_delta._find_position_leak_key@553` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.gsc_delta._find_position_leak_key` |
| `parapro_aeo_mcp.gsc_delta._check_dimensionless_obj@562` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.gsc_delta._check_dimensionless_obj` |
| `parapro_aeo_mcp.gsc_delta._parse_totals_obj@572` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.gsc_delta._parse_totals_obj` |
| `parapro_aeo_mcp.gsc_delta._safe_share_pct@624` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.gsc_delta._safe_share_pct` |
| `parapro_aeo_mcp.gsc_delta._classify_ai_window_availability@636` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.gsc_delta._classify_ai_window_availability` |
| `parapro_aeo_mcp.gsc_delta._classify_row@646` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.gsc_delta._classify_row` |
| `parapro_aeo_mcp.gsc_delta._norm_search_type@815` | function | `parapro_aeo.gsc_delta._norm_search_type@160` | Move bounded contract | `parapro_aeo.bounded.gsc_delta._norm_search_type` |
| `parapro_aeo_mcp.gsc_delta._resolve_search_type@826` | function | `parapro_aeo.gsc_delta._resolve_search_type@189` | Move bounded contract | `parapro_aeo.bounded.gsc_delta._resolve_search_type` |
| `parapro_aeo_mcp.gsc_delta.classify_gsc_delta@837` | function | `parapro_aeo.gsc_delta.classify_gsc_delta@1359` | Move bounded contract | `parapro_aeo.bounded.gsc_delta.classify_gsc_delta` |
| `parapro_aeo_mcp.history._MAX_SNAPSHOTS@7` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.history._MAX_SNAPSHOTS` |
| `parapro_aeo_mcp.history._MAX_BRAND_LEN@8` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.history._MAX_BRAND_LEN` |
| `parapro_aeo_mcp.history._MAX_SAFE_INT@9` | binding | `parapro_aeo.history._MAX_SAFE_INT@27` | Move bounded contract | `parapro_aeo.bounded.gsc_delta._MAX_SAFE_INT` |
| `parapro_aeo_mcp.history._MAX_SAFE_FLOAT@10` | binding | `parapro_aeo.history._MAX_SAFE_FLOAT@28` | Reuse Kit | `parapro_aeo.history._MAX_SAFE_FLOAT` |
| `parapro_aeo_mcp.history._ISO_DATE_RE@11` | binding | `parapro_aeo.cohort_retention._ISO_DATE_RE@145`, `parapro_aeo.gsc._ISO_DATE_RE@40`, `parapro_aeo.gsc_delta._ISO_DATE_RE@140`, `parapro_aeo.gsc_scoreboard._ISO_DATE_RE@45`, `parapro_aeo.history._ISO_DATE_RE@30`, `parapro_aeo.watch._ISO_DATE_RE@59` | Reuse Kit | `parapro_aeo.gsc._ISO_DATE_RE` |
| `parapro_aeo_mcp.history.CHATGPT_RETENTION_DAYS@13` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.history.CHATGPT_RETENTION_DAYS` |
| `parapro_aeo_mcp.history.BING_RETENTION_DAYS@14` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.history.BING_RETENTION_DAYS` |
| `parapro_aeo_mcp.history.GSC_RETENTION_DAYS@15` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.history.GSC_RETENTION_DAYS` |
| `parapro_aeo_mcp.history._SNAPSHOT_ALLOWED_KEYS@17` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.history._SNAPSHOT_ALLOWED_KEYS` |
| `parapro_aeo_mcp.history.METRIC_FAMILIES@23` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.history.METRIC_FAMILIES` |
| `parapro_aeo_mcp.history._FAMILY_FIELD_SPECS@53` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.history._FAMILY_FIELD_SPECS` |
| `parapro_aeo_mcp.history._parse_brand@59` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.history._parse_brand` |
| `parapro_aeo_mcp.history._parse_iso_date@67` | function | `parapro_aeo.gsc._parse_iso_date@539`, `parapro_aeo.gsc_delta._parse_iso_date@212`, `parapro_aeo.gsc_scoreboard._parse_iso_date@118`, `parapro_aeo.watch._parse_iso_date@182` | Move bounded contract | `parapro_aeo.bounded.history._parse_iso_date` |
| `parapro_aeo_mcp.history._parse_nonneg_int@79` | function | `parapro_aeo.gsc_scoreboard._parse_nonneg_int@133` | Move bounded contract | `parapro_aeo.bounded.history._parse_nonneg_int` |
| `parapro_aeo_mcp.history._parse_nonneg_float@89` | function | `parapro_aeo.gsc_scoreboard._parse_nonneg_float@168` | Move bounded contract | `parapro_aeo.bounded.history._parse_nonneg_float` |
| `parapro_aeo_mcp.history._pct_delta@105` | function | `parapro_aeo.gsc_delta._pct_delta@200`, `parapro_aeo.gsc_scoreboard._pct_delta@210` | Move bounded contract | `parapro_aeo.bounded.history._pct_delta` |
| `parapro_aeo_mcp.history._classify_metric_direction@117` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.history._classify_metric_direction` |
| `parapro_aeo_mcp.history._compute_delta@135` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.history._compute_delta` |
| `parapro_aeo_mcp.history._validate_family_block@142` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.history._validate_family_block` |
| `parapro_aeo_mcp.history.summarize_visibility_history@170` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.history.summarize_visibility_history` |
| `parapro_aeo_mcp.network.AGENT@19` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.https.AGENT` |
| `parapro_aeo_mcp.network.AI_CRAWLERS@20` | binding | `parapro_aeo.nextjs_scaffold.AI_CRAWLERS@14` | Move bounded contract | `parapro_aeo.bounded.https.AI_CRAWLERS` |
| `parapro_aeo_mcp.network._ROBOTS_KNOWN_DIRECTIVES@48` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.https._ROBOTS_KNOWN_DIRECTIVES` |
| `parapro_aeo_mcp.network.MAX_BYTES@51` | binding | `parapro_aeo.common.MAX_BYTES@30` | Move bounded contract | `parapro_aeo.bounded.https.MAX_BYTES` |
| `parapro_aeo_mcp.network.MAX_HEADER_VALUE@52` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.https.MAX_HEADER_VALUE` |
| `parapro_aeo_mcp.network.MAX_REDIRECTS@53` | binding | `parapro_aeo.network.MAX_REDIRECTS@22` | Move bounded contract | `parapro_aeo.bounded.https.MAX_REDIRECTS` |
| `parapro_aeo_mcp.network.TIMEOUT@54` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.https.TIMEOUT` |
| `parapro_aeo_mcp.network.CALL_TIMEOUT@55` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.https.CALL_TIMEOUT` |
| `parapro_aeo_mcp.network._DEADLINE@56` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.https._DEADLINE` |
| `parapro_aeo_mcp.network.LOCAL_TLDS@57` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.https.LOCAL_TLDS` |
| `parapro_aeo_mcp.network.TLD_RE@71` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.https.TLD_RE` |
| `parapro_aeo_mcp.network.DENIED@74` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.https.DENIED` |
| `parapro_aeo_mcp.network.GLOBAL_V6@94` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.https.GLOBAL_V6` |
| `parapro_aeo_mcp.network.public_ip@97` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.https.public_ip` |
| `parapro_aeo_mcp.network.parse_url@112` | function | `parapro_aeo.network.parse_url@85` | Move bounded contract | `parapro_aeo.bounded.https.parse_url` |
| `parapro_aeo_mcp.network.resolve@146` | function | `parapro_aeo.network.resolve@128` | Move bounded contract | `parapro_aeo.bounded.https.resolve` |
| `parapro_aeo_mcp.network._DeadlineRawIO@158` | class | Only in MCP | Move bounded contract | `parapro_aeo.bounded.https._DeadlineRawIO` |
| `parapro_aeo_mcp.network._DeadlineSocket@191` | class | Only in MCP | Move bounded contract | `parapro_aeo.bounded.https._DeadlineSocket` |
| `parapro_aeo_mcp.network.PinnedHTTPS@235` | class | Only in MCP | Move bounded contract | `parapro_aeo.bounded.https.PinnedHTTPS` |
| `parapro_aeo_mcp.network.Response@269` | class | `parapro_aeo.network.Response@359` | Move bounded contract | `parapro_aeo.bounded.https.Response` |
| `parapro_aeo_mcp.network.read_body@289` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.https.read_body` |
| `parapro_aeo_mcp.network.request@344` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.https.request` |
| `parapro_aeo_mcp.network.matches@411` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.https.matches` |
| `parapro_aeo_mcp.network.octets@433` | function | `parapro_aeo.lint.octets@925` | Move bounded contract | `parapro_aeo.bounded.https.octets` |
| `parapro_aeo_mcp.network.allowed@441` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.https.allowed` |
| `parapro_aeo_mcp.network.classify_robots_policy@470` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.https.classify_robots_policy` |
| `parapro_aeo_mcp.network.ai_crawler_status@491` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.https.ai_crawler_status` |
| `parapro_aeo_mcp.network.follow@500` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.https.follow` |
| `parapro_aeo_mcp.network.fetch@528` | function | `parapro_aeo.freshness.fetch@581`, `parapro_aeo.network.fetch@384` | Move bounded contract | `parapro_aeo.bounded.https.fetch` |
| `parapro_aeo_mcp.parity_schema._FRONTMATTER_RE@11` | binding | `parapro_aeo.md_parity._FRONTMATTER_RE@16` | Move bounded contract | `parapro_aeo.bounded.markup._FRONTMATTER_RE` |
| `parapro_aeo_mcp.parity_schema._ATX_HEADING_RE@12` | binding | `parapro_aeo.md_parity._ATX_HEADING_RE@17` | Reuse Kit | `parapro_aeo.md_parity._ATX_HEADING_RE` |
| `parapro_aeo_mcp.parity_schema._SETEXT_H1_RE@13` | binding | `parapro_aeo.md_parity._SETEXT_H1_RE@18` | Reuse Kit | `parapro_aeo.md_parity._SETEXT_H1_RE` |
| `parapro_aeo_mcp.parity_schema._SETEXT_H2_RE@14` | binding | `parapro_aeo.md_parity._SETEXT_H2_RE@19` | Reuse Kit | `parapro_aeo.md_parity._SETEXT_H2_RE` |
| `parapro_aeo_mcp.parity_schema._FENCE_RE@15` | binding | `parapro_aeo.md_parity._FENCE_RE@20` | Reuse Kit | `parapro_aeo.md_parity._FENCE_RE` |
| `parapro_aeo_mcp.parity_schema._LINK_ENTRY_RE@16` | binding | `parapro_aeo.md_parity._LINK_ENTRY_RE@21` | Reuse Kit | `parapro_aeo.md_parity._LINK_ENTRY_RE` |
| `parapro_aeo_mcp.parity_schema._LINK_PARAM_RE@17` | binding | `parapro_aeo.md_parity._LINK_PARAM_RE@22` | Reuse Kit | `parapro_aeo.md_parity._LINK_PARAM_RE` |
| `parapro_aeo_mcp.parity_schema._WORD_RE@18` | binding | `parapro_aeo.join_gsc._WORD_RE@14`, `parapro_aeo.profiles_audit._WORD_RE@26` | Move bounded contract | `parapro_aeo.bounded.markup._WORD_RE` |
| `parapro_aeo_mcp.parity_schema._VOID@20` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.markup._VOID` |
| `parapro_aeo_mcp.parity_schema._SKIP@21` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.markup._SKIP` |
| `parapro_aeo_mcp.parity_schema._CHROME@22` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.markup._CHROME` |
| `parapro_aeo_mcp.parity_schema._HEADINGS@23` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.markup._HEADINGS` |
| `parapro_aeo_mcp.parity_schema.TYPE_FIELD_RULES@25` | binding | `parapro_aeo.schema_audit.TYPE_FIELD_RULES@18` | Reuse Kit | `parapro_aeo.schema_audit.TYPE_FIELD_RULES` |
| `parapro_aeo_mcp.parity_schema._LEAKAGE_FIELDS@78` | binding | `parapro_aeo.schema_audit._LEAKAGE_FIELDS@71` | Reuse Kit | `parapro_aeo.schema_audit._LEAKAGE_FIELDS` |
| `parapro_aeo_mcp.parity_schema._PRICE_SPEC_TYPES@79` | binding | `parapro_aeo.schema_audit._PRICE_SPEC_TYPES@72` | Move bounded contract | `parapro_aeo.bounded.markup._PRICE_SPEC_TYPES` |
| `parapro_aeo_mcp.parity_schema._clean@90` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.markup._clean` |
| `parapro_aeo_mcp.parity_schema._words@94` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.markup._words` |
| `parapro_aeo_mcp.parity_schema._strip_md_inline@98` | function | `parapro_aeo.md_parity._strip_md_inline@31` | Move bounded contract | `parapro_aeo.bounded.markup._strip_md_inline` |
| `parapro_aeo_mcp.parity_schema._norm_heading@108` | function | `parapro_aeo.md_parity._norm_heading@25` | Move bounded contract | `parapro_aeo.bounded.markup._norm_heading` |
| `parapro_aeo_mcp.parity_schema._HtmlExtractor@114` | class | Only in MCP | Move bounded contract | `parapro_aeo.bounded.markup._HtmlExtractor` |
| `parapro_aeo_mcp.parity_schema._extract_markdown@228` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.markup._extract_markdown` |
| `parapro_aeo_mcp.parity_schema._has_noindex@291` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.markup._has_noindex` |
| `parapro_aeo_mcp.parity_schema._norm_headers@300` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.markup._norm_headers` |
| `parapro_aeo_mcp.parity_schema._first_hdr@320` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.markup._first_hdr` |
| `parapro_aeo_mcp.parity_schema._safe_urljoin@325` | function | `parapro_aeo.cited_urls._safe_urljoin@74` | Move bounded contract | `parapro_aeo.bounded.markup._safe_urljoin` |
| `parapro_aeo_mcp.parity_schema._parse_links@334` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.markup._parse_links` |
| `parapro_aeo_mcp.parity_schema._parse_kv@363` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.markup._parse_kv` |
| `parapro_aeo_mcp.parity_schema._validate_raw_http_ref@375` | function | `parapro_aeo.md_parity._validate_raw_http_ref@282`, `parapro_aeo.schema_audit._validate_raw_http_ref@146` | Reuse Kit | `parapro_aeo.md_parity._validate_raw_http_ref` |
| `parapro_aeo_mcp.parity_schema._norm_url@387` | function | `parapro_aeo.freshness_integrity._norm_url@20`, `parapro_aeo.link_graph._norm_url@25` | Move bounded contract | `parapro_aeo.bounded.markup._norm_url` |
| `parapro_aeo_mcp.parity_schema._try_norm_url@420` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.markup._try_norm_url` |
| `parapro_aeo_mcp.parity_schema._norm_id@427` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.markup._norm_id` |
| `parapro_aeo_mcp.parity_schema._headings_match@459` | function | `parapro_aeo.md_parity._headings_match@328` | Move bounded contract | `parapro_aeo.bounded.markup._headings_match` |
| `parapro_aeo_mcp.parity_schema.check_md_parity@478` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.markup.check_md_parity` |
| `parapro_aeo_mcp.parity_schema._decode_strict_json@734` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.markup._decode_strict_json` |
| `parapro_aeo_mcp.parity_schema._as_list@747` | function | `parapro_aeo.schema_audit._as_list@96` | Move bounded contract | `parapro_aeo.bounded.markup._as_list` |
| `parapro_aeo_mcp.parity_schema._nonempty@753` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.markup._nonempty` |
| `parapro_aeo_mcp.parity_schema._is_id_ref@763` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.markup._is_id_ref` |
| `parapro_aeo_mcp.parity_schema._SCHEMA_TYPE_PREFIX_RE@767` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content._SCHEMA_TYPE_PREFIX_RE` |
| `parapro_aeo_mcp.parity_schema._schema_name@770` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.markup._schema_name` |
| `parapro_aeo_mcp.parity_schema._node_types@774` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.markup._node_types` |
| `parapro_aeo_mcp.parity_schema._offer_has_required_field@778` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.markup._offer_has_required_field` |
| `parapro_aeo_mcp.parity_schema._extract_urls@797` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.markup._extract_urls` |
| `parapro_aeo_mcp.parity_schema._find_cycles@812` | function | `parapro_aeo.schema_audit._find_cycles@247` | Move bounded contract | `parapro_aeo.bounded.markup._find_cycles` |
| `parapro_aeo_mcp.parity_schema.audit_schema@847` | function | `parapro_aeo.schema_audit.audit_schema@286` | Move bounded contract | `parapro_aeo.bounded.markup.audit_schema` |
| `parapro_aeo_mcp.schemas.__all__@13` | binding | `parapro_aeo.cohort_retention.__all__@31`, `parapro_aeo.cro_audit.__all__@38`, `parapro_aeo.ctr_audit.__all__@41` | Keep transport | `parapro_aeo_mcp.schemas.__all__` |
| `parapro_aeo_mcp.semantic_audit._MAX_PAGES@12` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._MAX_PAGES` |
| `parapro_aeo_mcp.semantic_audit._MAX_URL_LEN@13` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._MAX_URL_LEN` |
| `parapro_aeo_mcp.semantic_audit._MAX_TITLE_LEN@14` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._MAX_TITLE_LEN` |
| `parapro_aeo_mcp.semantic_audit._MAX_CATEGORY_LEN@15` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._MAX_CATEGORY_LEN` |
| `parapro_aeo_mcp.semantic_audit._MAX_PAGE_TEXT_LEN@16` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._MAX_PAGE_TEXT_LEN` |
| `parapro_aeo_mcp.semantic_audit._MAX_PAGE_HTML_LEN@17` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._MAX_PAGE_HTML_LEN` |
| `parapro_aeo_mcp.semantic_audit._MAX_BATCH_CONTENT_LEN@18` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._MAX_BATCH_CONTENT_LEN` |
| `parapro_aeo_mcp.semantic_audit._MAX_LINKS_PER_PAGE@19` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._MAX_LINKS_PER_PAGE` |
| `parapro_aeo_mcp.semantic_audit._MAX_FANOUT_QUERIES@20` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._MAX_FANOUT_QUERIES` |
| `parapro_aeo_mcp.semantic_audit._MAX_QUERY_LEN@21` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._MAX_QUERY_LEN` |
| `parapro_aeo_mcp.semantic_audit._MAX_VECTOR_MODELS@22` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._MAX_VECTOR_MODELS` |
| `parapro_aeo_mcp.semantic_audit._MAX_VECTOR_DIMS@23` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._MAX_VECTOR_DIMS` |
| `parapro_aeo_mcp.semantic_audit._MAX_UNCLOSED_MARKUP_TOKENS@24` | binding | `parapro_aeo.watch._MAX_UNCLOSED_MARKUP_TOKENS@57` | Reuse Kit | `parapro_aeo.watch._MAX_UNCLOSED_MARKUP_TOKENS` |
| `parapro_aeo_mcp.semantic_audit._MAX_HTML_NESTING@25` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._MAX_HTML_NESTING` |
| `parapro_aeo_mcp.semantic_audit._MAX_PASSAGE_WORDS@26` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._MAX_PASSAGE_WORDS` |
| `parapro_aeo_mcp.semantic_audit._MAX_RETURNED_PAIRS@27` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._MAX_RETURNED_PAIRS` |
| `parapro_aeo_mcp.semantic_audit._SPARSE_EXACT_MAX_DOCS@28` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._SPARSE_EXACT_MAX_DOCS` |
| `parapro_aeo_mcp.semantic_audit._SPARSE_MAX_POSTING_OPS@29` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._SPARSE_MAX_POSTING_OPS` |
| `parapro_aeo_mcp.semantic_audit._SPARSE_TO_DENSE_COST_RATIO@30` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._SPARSE_TO_DENSE_COST_RATIO` |
| `parapro_aeo_mcp.semantic_audit._DENSE_MAX_OPS@31` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._DENSE_MAX_OPS` |
| `parapro_aeo_mcp.semantic_audit._SIM_MATRIX_BUDGET_SECONDS@32` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._SIM_MATRIX_BUDGET_SECONDS` |
| `parapro_aeo_mcp.semantic_audit._SIM_BUDGET_ERROR@33` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._SIM_BUDGET_ERROR` |
| `parapro_aeo_mcp.semantic_audit._dot_seq@36` | binding | `parapro_aeo.semantic_audit._dot_seq@39`, `parapro_aeo.semantic_audit._dot_seq@42` | Reuse Kit | `parapro_aeo.semantic_audit._dot_seq` |
| `parapro_aeo_mcp.semantic_audit._dot_seq@39` | function | `parapro_aeo.semantic_audit._dot_seq@39`, `parapro_aeo.semantic_audit._dot_seq@42` | Reuse Kit | `parapro_aeo.semantic_audit._dot_seq` |
| `parapro_aeo_mcp.semantic_audit._WORD_RE@42` | binding | `parapro_aeo.join_gsc._WORD_RE@14`, `parapro_aeo.profiles_audit._WORD_RE@26` | Move bounded contract | `parapro_aeo.bounded.brand._WORD_RE` |
| `parapro_aeo_mcp.semantic_audit._WORD_MIN2_RE@43` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._WORD_MIN2_RE` |
| `parapro_aeo_mcp.semantic_audit._SENTENCE_SPLIT_RE@44` | binding | `parapro_aeo.semantic_audit._SENTENCE_SPLIT_RE@77` | Move bounded contract | `parapro_aeo.bounded.clusters._SENTENCE_SPLIT_RE` |
| `parapro_aeo_mcp.semantic_audit._MD_H2_RE@45` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._MD_H2_RE` |
| `parapro_aeo_mcp.semantic_audit._CDATA_OPEN_RE@46` | binding | `parapro_aeo.watch._CDATA_OPEN_RE@61` | Reuse Kit | `parapro_aeo.watch._CDATA_OPEN_RE` |
| `parapro_aeo_mcp.semantic_audit._ANAPHORA_RE@47` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._ANAPHORA_RE` |
| `parapro_aeo_mcp.semantic_audit._VOID_TAGS@49` | binding | `parapro_aeo.semantic_audit._VOID_TAGS@89` | Reuse Kit | `parapro_aeo.semantic_audit._VOID_TAGS` |
| `parapro_aeo_mcp.semantic_audit._SKIP_TAGS@50` | binding | `parapro_aeo.profiles_audit._SKIP_TAGS@27`, `parapro_aeo.semantic_audit._SKIP_TAGS@92` | Move bounded contract | `parapro_aeo.bounded.clusters._SKIP_TAGS` |
| `parapro_aeo_mcp.semantic_audit._BLOCK_TAGS@51` | binding | `parapro_aeo.semantic_audit._BLOCK_TAGS@93` | Move bounded contract | `parapro_aeo.bounded.clusters._BLOCK_TAGS` |
| `parapro_aeo_mcp.semantic_audit._STOPWORDS@56` | binding | `parapro_aeo.join_gsc._STOPWORDS@15`, `parapro_aeo.profiles_audit._STOPWORDS@28`, `parapro_aeo.semantic_audit._STOPWORDS@60` | Move bounded contract | `parapro_aeo.bounded.clusters._STOPWORDS` |
| `parapro_aeo_mcp.semantic_audit.DISPOSITIONS@70` | binding | `parapro_aeo.semantic_audit.DISPOSITIONS@51` | Reuse Kit | `parapro_aeo.semantic_audit.DISPOSITIONS` |
| `parapro_aeo_mcp.semantic_audit._clean_ws@80` | function | `parapro_aeo.watch._clean_ws@121` | Move bounded contract | `parapro_aeo.bounded.clusters._clean_ws` |
| `parapro_aeo_mcp.semantic_audit._tokenize@84` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._tokenize` |
| `parapro_aeo_mcp.semantic_audit._norm_url_key@92` | function | `parapro_aeo.claim_trace._norm_url_key@391` | Move bounded contract | `parapro_aeo.bounded.clusters._norm_url_key` |
| `parapro_aeo_mcp.semantic_audit._has_excessive_unclosed@126` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._has_excessive_unclosed` |
| `parapro_aeo_mcp.semantic_audit._screen_hostile_html@136` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._screen_hostile_html` |
| `parapro_aeo_mcp.semantic_audit._SemanticHtmlParser@148` | class | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._SemanticHtmlParser` |
| `parapro_aeo_mcp.semantic_audit._sections_from_plain_text@291` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._sections_from_plain_text` |
| `parapro_aeo_mcp.semantic_audit._split_sentences@318` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._split_sentences` |
| `parapro_aeo_mcp.semantic_audit._extract_primary_entity@326` | function | `parapro_aeo.semantic_audit._extract_primary_entity@510` | Move bounded contract | `parapro_aeo.bounded.clusters._extract_primary_entity` |
| `parapro_aeo_mcp.semantic_audit._build_passages_and_anaphora@337` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._build_passages_and_anaphora` |
| `parapro_aeo_mcp.semantic_audit._validate_threshold@408` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._validate_threshold` |
| `parapro_aeo_mcp.semantic_audit._validate_vectors@420` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._validate_vectors` |
| `parapro_aeo_mcp.semantic_audit._build_bm25_tfidf_vectors@500` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._build_bm25_tfidf_vectors` |
| `parapro_aeo_mcp.semantic_audit._sparse_dot@547` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._sparse_dot` |
| `parapro_aeo_mcp.semantic_audit._build_sparse_sim_matrix@560` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._build_sparse_sim_matrix` |
| `parapro_aeo_mcp.semantic_audit._dense_dot@657` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._dense_dot` |
| `parapro_aeo_mcp.semantic_audit._power_iteration_top2@664` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._power_iteration_top2` |
| `parapro_aeo_mcp.semantic_audit._compute_pca_2d@753` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._compute_pca_2d` |
| `parapro_aeo_mcp.semantic_audit._score_query_against_passages@864` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._score_query_against_passages` |
| `parapro_aeo_mcp.semantic_audit.audit_semantic_clusters@899` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters.audit_semantic_clusters` |
| `parapro_aeo_mcp.tools.lint_url@39` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content.lint_url` |
| `parapro_aeo_mcp.tools.check_source_freshness@52` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.content.check_source_freshness` |
| `parapro_aeo_mcp.tools.obj@97` | function | Only in MCP | Keep transport | `parapro_aeo_mcp.tools.obj` |
| `parapro_aeo_mcp.tools.string@106` | function | `parapro_aeo.common.string@148` | Keep transport | `parapro_aeo_mcp.tools.string` |
| `parapro_aeo_mcp.tools.array@110` | function | Only in MCP | Keep transport | `parapro_aeo_mcp.tools.array` |
| `parapro_aeo_mcp.tools._SCOREBOARD_QUERY_ROW@114` | binding | Only in MCP | Keep transport | `parapro_aeo_mcp.tools._SCOREBOARD_QUERY_ROW` |
| `parapro_aeo_mcp.tools._SCOREBOARD_AI_QUERY_ROW@125` | binding | Only in MCP | Keep transport | `parapro_aeo_mcp.tools._SCOREBOARD_AI_QUERY_ROW` |
| `parapro_aeo_mcp.tools._SCOREBOARD_PAGE_ROW@135` | binding | Only in MCP | Keep transport | `parapro_aeo_mcp.tools._SCOREBOARD_PAGE_ROW` |
| `parapro_aeo_mcp.tools._BRANDED_CLASSIFICATION_SCHEMA@148` | binding | Only in MCP | Keep transport | `parapro_aeo_mcp.tools._BRANDED_CLASSIFICATION_SCHEMA` |
| `parapro_aeo_mcp.tools._SEARCH_TYPE_SCHEMA@154` | binding | Only in MCP | Keep transport | `parapro_aeo_mcp.tools._SEARCH_TYPE_SCHEMA` |
| `parapro_aeo_mcp.tools._HIST_COUNT@160` | binding | Only in MCP | Keep transport | `parapro_aeo_mcp.tools._HIST_COUNT` |
| `parapro_aeo_mcp.tools._HIST_PCT@161` | binding | Only in MCP | Keep transport | `parapro_aeo_mcp.tools._HIST_PCT` |
| `parapro_aeo_mcp.tools._HIST_USD@162` | binding | Only in MCP | Keep transport | `parapro_aeo_mcp.tools._HIST_USD` |
| `parapro_aeo_mcp.tools.URL@165` | binding | Only in MCP | Keep transport | `parapro_aeo_mcp.tools.URL` |
| `parapro_aeo_mcp.tools.TERMS@166` | binding | Only in MCP | Keep transport | `parapro_aeo_mcp.tools.TERMS` |
| `parapro_aeo_mcp.tools.FACTS@167` | binding | Only in MCP | Keep transport | `parapro_aeo_mcp.tools.FACTS` |
| `parapro_aeo_mcp.tools.RULES@176` | binding | Only in MCP | Keep transport | `parapro_aeo_mcp.tools.RULES` |
| `parapro_aeo_mcp.tools.HEADER@188` | binding | Only in MCP | Keep transport | `parapro_aeo_mcp.tools.HEADER` |
| `parapro_aeo_mcp.tools.PRIOR@189` | binding | Only in MCP | Keep transport | `parapro_aeo_mcp.tools.PRIOR` |
| `parapro_aeo_mcp.tools.CONSENSUS_ROW@200` | binding | Only in MCP | Keep transport | `parapro_aeo_mcp.tools.CONSENSUS_ROW` |
| `parapro_aeo_mcp.tools.handle_audit_serp_ctr@221` | function | Only in MCP | Keep transport | `parapro_aeo_mcp.tools.handle_audit_serp_ctr` |
| `parapro_aeo_mcp.tools.handle_audit_conversion_readiness@247` | function | Only in MCP | Keep transport | `parapro_aeo_mcp.tools.handle_audit_conversion_readiness` |
| `parapro_aeo_mcp.tools.handle_analyze_cohort_retention@263` | function | Only in MCP | Keep transport | `parapro_aeo_mcp.tools.handle_analyze_cohort_retention` |
| `parapro_aeo_mcp.tools.TOOLS@271` | binding | Only in MCP | Keep transport | `parapro_aeo_mcp.tools.TOOLS` |
| `parapro_aeo_mcp.tools.catalogue@1209` | function | Only in MCP | Keep transport | `parapro_aeo_mcp.tools.catalogue` |
| `parapro_aeo_mcp.tools._reject_nonfinite_nested@1226` | function | Only in MCP | Keep transport | `parapro_aeo_mcp.tools._reject_nonfinite_nested` |
| `parapro_aeo_mcp.tools.validate@1237` | function | `parapro_aeo.tracker.validate@78` | Keep transport | `parapro_aeo_mcp.tools.validate` |
| `parapro_aeo_mcp.tools.call@1320` | function | Only in MCP | Keep transport | `parapro_aeo_mcp.tools.call` |
| `parapro_aeo_mcp.vocabulary.SCHEMA_TYPES@7` | binding | `parapro_aeo.vocabulary.SCHEMA_TYPES@7` | Reuse Kit | `parapro_aeo.vocabulary.SCHEMA_TYPES` |
| `parapro_aeo_mcp.vocabulary.SCHEMA_PROPERTY_DOMAINS@168` | binding | Only in MCP | Reuse Kit | `parapro_aeo.vocabulary.DOMAINS` |
| `parapro_aeo_mcp.watch_scoreboard.AI_DATA_START@13` | binding | `parapro_aeo.gsc_delta.AI_DATA_START@27`, `parapro_aeo.gsc_scoreboard.AI_DATA_START@24` | Reuse Kit | `parapro_aeo.gsc_delta.AI_DATA_START` |
| `parapro_aeo_mcp.watch_scoreboard._AI_DATA_START_DATE@14` | binding | `parapro_aeo.gsc_delta._AI_DATA_START_DATE@28`, `parapro_aeo.gsc_scoreboard._AI_DATA_START_DATE@25` | Reuse Kit | `parapro_aeo.gsc_delta._AI_DATA_START_DATE` |
| `parapro_aeo_mcp.watch_scoreboard.ALLOWED_SEARCH_TYPES@15` | binding | `parapro_aeo.gsc_delta.ALLOWED_SEARCH_TYPES@25` | Reuse Kit | `parapro_aeo.gsc_delta.ALLOWED_SEARCH_TYPES` |
| `parapro_aeo_mcp.watch_scoreboard.ALLOWED_BRANDED_CLASSIFICATIONS@16` | binding | `parapro_aeo.gsc_delta.ALLOWED_BRANDED_CLASSIFICATIONS@26` | Reuse Kit | `parapro_aeo.gsc_delta.ALLOWED_BRANDED_CLASSIFICATIONS` |
| `parapro_aeo_mcp.watch_scoreboard._MAX_SAFE_INT@17` | binding | `parapro_aeo.history._MAX_SAFE_INT@27` | Move bounded contract | `parapro_aeo.bounded.gsc_delta._MAX_SAFE_INT` |
| `parapro_aeo_mcp.watch_scoreboard._MAX_SAFE_POSITION@18` | binding | `parapro_aeo.gsc_delta._MAX_SAFE_POSITION@80`, `parapro_aeo.gsc_scoreboard._MAX_SAFE_POSITION@48` | Reuse Kit | `parapro_aeo.gsc_delta._MAX_SAFE_POSITION` |
| `parapro_aeo_mcp.watch_scoreboard._MAX_SCOREBOARD_QUERY_LEN@19` | binding | `parapro_aeo.gsc_scoreboard._MAX_SCOREBOARD_QUERY_LEN@49` | Reuse Kit | `parapro_aeo.gsc_scoreboard._MAX_SCOREBOARD_QUERY_LEN` |
| `parapro_aeo_mcp.watch_scoreboard._MAX_SCOREBOARD_URL_LEN@20` | binding | `parapro_aeo.gsc_scoreboard._MAX_SCOREBOARD_URL_LEN@50` | Reuse Kit | `parapro_aeo.gsc_scoreboard._MAX_SCOREBOARD_URL_LEN` |
| `parapro_aeo_mcp.watch_scoreboard._MAX_WATCH_ITEM_HTML_LEN@21` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._MAX_WATCH_ITEM_HTML_LEN` |
| `parapro_aeo_mcp.watch_scoreboard._MAX_WATCH_BATCH_HTML_LEN@22` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._MAX_WATCH_BATCH_HTML_LEN` |
| `parapro_aeo_mcp.watch_scoreboard._MAX_UNCLOSED_MARKUP_TOKENS@23` | binding | `parapro_aeo.watch._MAX_UNCLOSED_MARKUP_TOKENS@57` | Reuse Kit | `parapro_aeo.watch._MAX_UNCLOSED_MARKUP_TOKENS` |
| `parapro_aeo_mcp.watch_scoreboard._STRIKING_POS_MIN@24` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._STRIKING_POS_MIN` |
| `parapro_aeo_mcp.watch_scoreboard._STRIKING_POS_MAX@25` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._STRIKING_POS_MAX` |
| `parapro_aeo_mcp.watch_scoreboard.DEFAULT_MIN_BASELINE_CLICKS@26` | binding | `parapro_aeo.watch.DEFAULT_MIN_BASELINE_CLICKS@49` | Reuse Kit | `parapro_aeo.watch.DEFAULT_MIN_BASELINE_CLICKS` |
| `parapro_aeo_mcp.watch_scoreboard.DEFAULT_MIN_BASELINE_IMPRESSIONS@27` | binding | `parapro_aeo.watch.DEFAULT_MIN_BASELINE_IMPRESSIONS@50` | Reuse Kit | `parapro_aeo.watch.DEFAULT_MIN_BASELINE_IMPRESSIONS` |
| `parapro_aeo_mcp.watch_scoreboard.DEFAULT_T1_REGEX@29` | binding | `parapro_aeo.gsc_scoreboard.DEFAULT_T1_REGEX@40` | Reuse Kit | `parapro_aeo.gsc_scoreboard.DEFAULT_T1_REGEX` |
| `parapro_aeo_mcp.watch_scoreboard._DEFAULT_T1_RE@33` | binding | `parapro_aeo.gsc_scoreboard._DEFAULT_T1_RE@44` | Reuse Kit | `parapro_aeo.gsc_scoreboard._DEFAULT_T1_RE` |
| `parapro_aeo_mcp.watch_scoreboard._CDATA_OPEN_RE@34` | binding | `parapro_aeo.watch._CDATA_OPEN_RE@61` | Reuse Kit | `parapro_aeo.watch._CDATA_OPEN_RE` |
| `parapro_aeo_mcp.watch_scoreboard._FORBIDDEN_AI_POSITION_KEYS@36` | binding | `parapro_aeo.gsc_delta._FORBIDDEN_AI_POSITION_KEYS@41`, `parapro_aeo.gsc_scoreboard._FORBIDDEN_AI_POSITION_KEYS@51` | Move bounded contract | `parapro_aeo.bounded.monitoring._FORBIDDEN_AI_POSITION_KEYS` |
| `parapro_aeo_mcp.watch_scoreboard._DIMENSION_KEYS@55` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.gsc_delta._DIMENSION_KEYS` |
| `parapro_aeo_mcp.watch_scoreboard._WATCH_ITEM_ALLOWED_KEYS@56` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._WATCH_ITEM_ALLOWED_KEYS` |
| `parapro_aeo_mcp.watch_scoreboard._ISO_DATE_RE@87` | binding | `parapro_aeo.cohort_retention._ISO_DATE_RE@145`, `parapro_aeo.gsc._ISO_DATE_RE@40`, `parapro_aeo.gsc_delta._ISO_DATE_RE@140`, `parapro_aeo.gsc_scoreboard._ISO_DATE_RE@45`, `parapro_aeo.history._ISO_DATE_RE@30`, `parapro_aeo.watch._ISO_DATE_RE@59` | Reuse Kit | `parapro_aeo.gsc._ISO_DATE_RE` |
| `parapro_aeo_mcp.watch_scoreboard._ISO_DATETIME_PREFIX_RE@88` | binding | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._ISO_DATETIME_PREFIX_RE` |
| `parapro_aeo_mcp.watch_scoreboard._reject_json_constant@93` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._reject_json_constant` |
| `parapro_aeo_mcp.watch_scoreboard._clean_ws@97` | function | `parapro_aeo.watch._clean_ws@121` | Move bounded contract | `parapro_aeo.bounded.clusters._clean_ws` |
| `parapro_aeo_mcp.watch_scoreboard._parse_nonneg_int@101` | function | `parapro_aeo.gsc_scoreboard._parse_nonneg_int@133` | Move bounded contract | `parapro_aeo.bounded.monitoring._parse_nonneg_int` |
| `parapro_aeo_mcp.watch_scoreboard._parse_finite_float@119` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._parse_finite_float` |
| `parapro_aeo_mcp.watch_scoreboard._parse_iso_date@137` | function | `parapro_aeo.gsc._parse_iso_date@539`, `parapro_aeo.gsc_delta._parse_iso_date@212`, `parapro_aeo.gsc_scoreboard._parse_iso_date@118`, `parapro_aeo.watch._parse_iso_date@182` | Move bounded contract | `parapro_aeo.bounded.monitoring._parse_iso_date` |
| `parapro_aeo_mcp.watch_scoreboard._pct_change@160` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._pct_change` |
| `parapro_aeo_mcp.watch_scoreboard._pct_drop@172` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._pct_drop` |
| `parapro_aeo_mcp.watch_scoreboard._normalize_fetch_error@184` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._normalize_fetch_error` |
| `parapro_aeo_mcp.watch_scoreboard._resolve_int_alias@195` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._resolve_int_alias` |
| `parapro_aeo_mcp.watch_scoreboard._resolve_date_aliases@205` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._resolve_date_aliases` |
| `parapro_aeo_mcp.watch_scoreboard._normalize_url_key@223` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._normalize_url_key` |
| `parapro_aeo_mcp.watch_scoreboard._host_allowed@234` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._host_allowed` |
| `parapro_aeo_mcp.watch_scoreboard._has_excessive_unclosed@246` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.clusters._has_excessive_unclosed` |
| `parapro_aeo_mcp.watch_scoreboard._screen_hostile_html@256` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._screen_hostile_html` |
| `parapro_aeo_mcp.watch_scoreboard._PublishWatchHtmlParser@270` | class | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._PublishWatchHtmlParser` |
| `parapro_aeo_mcp.watch_scoreboard._inspect_html_offline@364` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._inspect_html_offline` |
| `parapro_aeo_mcp.watch_scoreboard._evaluate_traffic_scope@477` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._evaluate_traffic_scope` |
| `parapro_aeo_mcp.watch_scoreboard.evaluate_publish_watch@654` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring.evaluate_publish_watch` |
| `parapro_aeo_mcp.watch_scoreboard._linear_regression@1000` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._linear_regression` |
| `parapro_aeo_mcp.watch_scoreboard._validate_scoreboard_row_strings@1047` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._validate_scoreboard_row_strings` |
| `parapro_aeo_mcp.watch_scoreboard._extract_query_text@1071` | function | `parapro_aeo.gsc_scoreboard._extract_query_text@417` | Move bounded contract | `parapro_aeo.bounded.monitoring._extract_query_text` |
| `parapro_aeo_mcp.watch_scoreboard._extract_page_url@1083` | function | `parapro_aeo.gsc_scoreboard._extract_page_url@430` | Move bounded contract | `parapro_aeo.bounded.monitoring._extract_page_url` |
| `parapro_aeo_mcp.watch_scoreboard._is_forbidden_ai_position_key@1095` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.gsc_delta._is_forbidden_ai_position_key` |
| `parapro_aeo_mcp.watch_scoreboard._has_position_leak@1102` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._has_position_leak` |
| `parapro_aeo_mcp.watch_scoreboard._check_envelope_error@1108` | function | `parapro_aeo.gsc_scoreboard._check_envelope_error@269` | Move bounded contract | `parapro_aeo.bounded.monitoring._check_envelope_error` |
| `parapro_aeo_mcp.watch_scoreboard._has_dimension_keys@1128` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._has_dimension_keys` |
| `parapro_aeo_mcp.watch_scoreboard._parse_totals_block@1141` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._parse_totals_block` |
| `parapro_aeo_mcp.watch_scoreboard._normalize_t2_paths@1213` | function | `parapro_aeo.gsc_scoreboard._normalize_t2_paths@252` | Move bounded contract | `parapro_aeo.bounded.monitoring._normalize_t2_paths` |
| `parapro_aeo_mcp.watch_scoreboard._aggregate_page_rows@1240` | function | `parapro_aeo.gsc._aggregate_page_rows@887`, `parapro_aeo.gsc_scoreboard._aggregate_page_rows@1327` | Move bounded contract | `parapro_aeo.bounded.monitoring._aggregate_page_rows` |
| `parapro_aeo_mcp.watch_scoreboard._summarize_track_pages@1320` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._summarize_track_pages` |
| `parapro_aeo_mcp.watch_scoreboard._unpack_page_collection@1355` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._unpack_page_collection` |
| `parapro_aeo_mcp.watch_scoreboard._norm_branded_classification@1401` | function | `parapro_aeo.gsc_delta._norm_branded_classification@146` | Move bounded contract | `parapro_aeo.bounded.monitoring._norm_branded_classification` |
| `parapro_aeo_mcp.watch_scoreboard._resolve_branded_classification@1414` | function | `parapro_aeo.gsc_delta._resolve_branded_classification@172` | Move bounded contract | `parapro_aeo.bounded.monitoring._resolve_branded_classification` |
| `parapro_aeo_mcp.watch_scoreboard._norm_search_type@1435` | function | `parapro_aeo.gsc_delta._norm_search_type@160` | Move bounded contract | `parapro_aeo.bounded.monitoring._norm_search_type` |
| `parapro_aeo_mcp.watch_scoreboard._resolve_search_type@1446` | function | `parapro_aeo.gsc_delta._resolve_search_type@189` | Move bounded contract | `parapro_aeo.bounded.monitoring._resolve_search_type` |
| `parapro_aeo_mcp.watch_scoreboard._weeks_have_explicit_branded_classification@1457` | function | Only in MCP | Move bounded contract | `parapro_aeo.bounded.monitoring._weeks_have_explicit_branded_classification` |
| `parapro_aeo_mcp.watch_scoreboard.compute_seo_scoreboard@1484` | function | `parapro_aeo.gsc_scoreboard.compute_seo_scoreboard@1628` | Move bounded contract | `parapro_aeo.bounded.monitoring.compute_seo_scoreboard` |
