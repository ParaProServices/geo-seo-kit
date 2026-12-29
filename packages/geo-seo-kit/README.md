# geo-seo-kit

Check what a reader or AI agent can extract from a page, audit HTML <-> Markdown mirror parity and Schema.org JSON-LD `@id` graphs, compare published claims with an approved profile, and track how often saved answers cite your work. The CLI runs on Python 3.11+ with **zero runtime dependencies**.

**Live Docs & Interactive Portal:** [https://geoseokit.ai.studio](https://geoseokit.ai.studio)

The examples use fictional sites under `.invalid`. They run offline and make no claims about a real business. Offline commands work strictly with files and answers you supply and never query an answer engine or send outreach. One optional CLI command (`geo-seo exa-search`) queries the Exa web search API only when you invoke it with `EXA_API_KEY` and `--max-budget-usd` (returning web search results, not AI answers).

## Quickstart

The distribution name is `geo-seo-kit` (see `pyproject.toml`). Install it from a local checkout of this directory with `python -m pip install --no-deps .`. On machines whose default Python is older than 3.11, install with `uv tool install --python 3.11 .` from the same directory. Do not install an unrelated package named `aeo-kit`.

```sh
python -m pip install --no-deps .
aeo-kit --version
aeo-kit examples demo && cd demo
aeo-kit lint --html-file offline/guide.html --url https://atlas.invalid/guide --config brand_profile.json --fail-on-error
aeo-kit render-audit --html-file offline/guide.html --fail-on-error
aeo-kit claims --config brand_profile.json --brand atlas offline/guide.html
aeo-kit accuracy --rules accuracy_rules.json --input answers.json --fail-on-error
aeo-kit freshness --sources sources.json --offline-dir offline --check
```

The guide should have zero lint and render findings. It has no pricing data, so the pricing status is `insufficient_evidence`. Accuracy should report one supported citation. The freshness check previews a baseline without saving files. The URL passed with `--html-file` supplies a canonical reference only.

For an isolated install from a source checkout, use `pipx install .` or `uvx --from . aeo-kit --help`. To run directly from a checkout without installation, run `PYTHONPATH=src python -m parapro_aeo --help` in a POSIX shell (in PowerShell: `$env:PYTHONPATH = "src"; python -m parapro_aeo --help`).

### Record two weeks of observations

In the `demo` directory (with no existing `state.json`), these commands write a local ledger and two reports.

```sh
aeo-kit tracker --config brand_profile.json init --prompts prompts.json
aeo-kit tracker --config brand_profile.json import-targets targets.json
aeo-kit tracker --config brand_profile.json record-run runs.json
aeo-kit tracker --config brand_profile.json report --json-out weekly.json --md-out weekly.md
aeo-kit sov --config brand_profile.json --md-out voice.md --csv-out voice.csv
aeo-kit accuracy --rules accuracy_rules.json --config brand_profile.json --state state.json
```

The second week moves from **unmentioned** to **cited**. The demo engine's direct citation rate rises from 0% to 100%. The other engine has no observations, so its rates are blank in CSV. One run per week illustrates the calculation only.

## Auditing localhost or staging

Online commands (`lint --url`, `claims https://...`, `freshness` without `--offline-dir`) accept only public HTTP(S) hostnames on standard ports (`80`/`443`) to prevent SSRF against local or internal services. To audit a dev or staging server (for example `http://localhost:3000/`), save the HTML and optional `robots.txt` locally first and pass your intended public canonical URL with `--url`:

```sh
curl -sS http://localhost:3000/guide -o page.html
curl -sS http://localhost:3000/robots.txt -o robots.txt
aeo-kit lint --html-file page.html --robots-file robots.txt --url https://atlas.invalid/guide --config brand_profile.json
```

On Windows PowerShell 5.1, avoid `>` (which writes UTF-16LE) and use `curl.exe -sS URL -o page.html` or `Out-File -Encoding utf8`.

## Capturing answers

The kit never calls answer-engine APIs. Save each captured answer as plain UTF-8 text (for example `chatgpt-w01.txt`, `perplexity-w01.txt`, `aio-w01.txt`) and use `aeo-kit tracker capture` to build a validated run row:

```sh
aeo-kit tracker --config brand_profile.json --state state.json capture \
  --prompt-id packing --engine demo --answer-file chatgpt-w01.txt \
  --cited-url https://atlas.invalid/guide --not-recommended --out week1-run.json
aeo-kit tracker --config brand_profile.json --state state.json record-run week1-run.json
```

Add `--record` to write the captured row directly into `state.json` in one step.

**Boolean decision rules:**
- `brand_mentioned`: derived automatically from the brand's `canonical_name` or domain in `brand_profile.json`.
- `brand_recommended`: required explicit flag (`--recommended` or `--not-recommended`). Set `--recommended` only when the answer affirmatively endorses or suggests using the brand (not merely lists or defines it); requires `brand_mentioned` to be true.
- `brand_cited_directly` and `newly_placed_url_cited`: derived automatically by `record-run` from `cited_urls` and live placements in `state.json`.

## Commands and inputs

The toolkit provides 44 CLI commands. Run `geo-seo --help` for the complete list.

`geo-seo credibility --input pages.json --crawl-status-json crawl-status.json --out credibility.json` scores five trust pillars from saved HTML. Supply a JSON list of `url`, `html`, and optional `page_type` records, or use `--input page.html --url https://example.org/guide --page-type article`. Omit crawl status when link health is unknown. Each pillar starts at 100 and loses 25, 15, or 5 points per high, medium, or low finding, with a floor of zero. The page score is the rounded mean of all five pillars. Candidate citations and design flags require manual verification in context.

Single-file HTML audits require an absolute HTTP(S) `--url` to use crawl status. The report records whether the page URL resolved and how many unique links matched crawl observations. JSON inputs are capped at 8 MiB each. The audit checks privacy and terms links on all page types. Research, article, legal, and methodology pages also require editorial standards, disclaimers, and editorial metadata.

Use an up-to-date CPython patch release for captured HTML. The test matrix uses Python 3.11.14+ and 3.12.12+ within their respective series for parser fixes. The audit deadline is cooperative and is checked around parser work and in callbacks.

`geo-seo schema-audit --html-file page.html --trust-advisories` adds optional Trust Project and YMYL recommendations in `trust_advisories`. Existing findings, counts and pass criteria retain their established contract.

| Command | What to supply | What it checks |
| --- | --- | --- |
| `lint` | `--html-file` (with optional `--robots-file`), repeatable `--url`, or a UTF-8 `--urls-file` | Titles, descriptions, social cards, headings, answer blocks, canonical links, robots controls, JSON-LD and paired language routes |
| `claims` | `--config`, `--brand` and one or more files or URLs | Text, markup, metadata, JSON-LD, operator identity, scope, launch status and disallowed claims |
| `tracker` | `--config`, optional `--state`, then `init`, `import-targets`, `capture`, `record-run` or `report` | Prompt identity, weekly uniqueness, placement chronology and citation evidence |
| `sov` | `--config` and the tracker ledger | Observed mention, recommendation, direct and live-placement rates by UTC week and engine |
| `accuracy` | `--rules` plus `--input` JSON/JSONL or `--state` with `--config` | Configured contradictions, missing citations, omissions and reviewed URL matches |
| `freshness` | `--sources` and optionally `--offline-dir` | Changes in scoped content, headers, source configuration or registry membership |
| `cwv` | Local mobile Lighthouse JSON and `--template home\|research\|faq\|es`, optionally `--baseline`, `--interaction` or `--budgets` | Lab budgets for LCP, INP, CLS, TTFB and decoded HTML bytes. Exit 1 when a budget fails or INP is unknown |
| `md-parity` | Offline `--html-file` + `--md-file` (plus optional header JSONs) or online `--url` (optional `--md-url`, `--cookie-probe`) | HTML <-> Markdown heading/word drift, `Accept: text/markdown` + `Vary: Accept`, RFC 8288 `Link`, `X-Robots-Tag: noindex`, `x-markdown-tokens`, `Content-Signal`/`Content-Usage`, and fail-closed cookie bypass |
| `schema-audit` | Offline `--html-file` / `--jsonld-file` (optional `--x-robots-tag`, `--noindex-url`) or online `--url` | JSON-LD syntax, Schema.org `@type` & required/recommended fields, Google Dataset `creator.@type` (`Organization`/`Person`), `@id` graph integrity (duplicates, dangling refs, cycles), and `noindex` leakage |
| `fanout` | Repeatable `--input` JSON/JSONL trace files (ChatGPT SSE, OpenAI Responses, Gemini Grounding, Claude Web Search, or normalized JSON), optional `--brand`, `--domain`, `--alias`, `--fail-on-bucket` | Fan-out query frequency & modifiers (`pricing`, `official`, `vs`, `alternatives`, `reviews`), pulled-vs-cited funnel conversion, competitor queries, Rob Hallam brand buckets (`NOT_IN_FANOUT`, `IN_FANOUT_NOT_PULLED`, `PULLED_NOT_CITED`, `CITED`), and Google/Bing verification queries |
| `report` | Repeat `--input` for report files or directories and set `--html-out` | Builds a standalone HTML dashboard after validating every report |
| `ctr-audit` | `--gsc` CSV or JSON and optional `--pages-json` | Estimates missed clicks and checks snippet widths |
| `cro-audit` | `--input` HTML file or JSON array of pages | Checks calls to action and conversion barriers |
| `buyer-panel` | Validate dual-cohort panels, render paste packs, score 5-label loss taxonomy, repeated-run citation shares with 95% intervals & distinct brand seats per query cluster ([method](docs/buyer-panel-sampling.md)), and diff reruns |
| `credibility` | `--input` HTML file or JSON array of pages | Scores five credibility and trust pillars |
| `cohort` | `analyze --events` JSON or JSONL, `--reference-date` and `--brand` | Measures revenue, conversion and D7/D30 retention |
| `template-uniqueness` | `--pages pages.json` with a distinct `url` and `text` or `html` for each page | Scores landing pages against their closest match and flags [near-duplicate copy](#check-landing-pages-for-near-duplicates) offline |
| `backlink-gap` | Repeatable `--own` and `--competitor LABEL=path.csv` Bing Webmaster Tools backlink CSV exports, optional `--own-domain`, `--min-competitors`, `--top`, `--exclude-domain` | Surfaces referring domains linking to competitors but not your site, ranked by multi-competitor overlap and total links, plus anchor themes and shared-domain gaps (offline, pure stdlib) |
| `bing-ai` | `--queries`, `--pages`, `--citations`, `--topics` Bing AI Performance CSV exports, optional `--map` for unlisted column names | Normalizes citations, grounding queries, pages and the Topics Portfolio |
| `gsc-genai` | Repeatable `--genai` and `--organic` Search Console CSV or saved API JSON, optional `--bing-pages`, `--query-groups`, `--sites` | Summarizes generative AI performance and separates cited-but-unclicked pages from uncited pages |
| `decay` | `--archive` of GSC page windows and `--reference-date` | Compares non-brand clicks across windows |
| `snippet-telemetry` | Optional `--out` JavaScript file | Generates a consent-aware landing page helper |
| `pre-commit` | `--staged` or filenames | Checks HTML and TSX before committing |
| `exa-search` | `--questions-file` or `--question`, optional `--domain`, `--dry-run` or `--max-budget-usd` + `EXA_API_KEY` env var | Optional Exa web search (`source_kind: "search"`, not AI answers) with spend cap and domain rank check |
| `examples` | Destination directory path | Copies the bundled offline example fixtures into a working folder |
| `render-audit` | `--html-file` plus optional `--pricing-html`, `--pricing-md`, `--llms-txt` and `--jsonld-file` | Finds answers hidden behind interaction and conflicting pricing in saved snapshots |

### Check server-rendered answers and pricing

Save the initial HTML response before running JavaScript. For a single page, run `geo-seo render-audit --html-file page.html`. To compare a site's public prices, capture the following files from the same revision.

```sh
geo-seo render-audit --html-file index.html --pricing-html pricing.html --pricing-md pricing.md --llms-txt llms.txt --json-out render.json --md-out render.md --fail-on-error
```

The audit reads local UTF-8 files only, up to 1,000,000 characters each. It inspects both HTML files, including embedded Product and Offer JSON-LD. Use `--jsonld-file` for a separate JSON-LD capture. Omitting output flags prints JSON. Findings include a source and, for interaction risks, the starting line of the container. The report lists up to 200 findings and counts any omitted findings. With `--fail-on-error`, high-severity findings give exit status 1.

The no-JS model checks for hidden answers, FAQ bodies and tables in tabs, accordions, dialogs and streamed Suspense content. A missing panel or pending boundary prompts manual review. Native `details` disclosures and visible `noscript` answers are readable without scripts. The audit cannot evaluate external CSS, recover missing text or establish what any particular crawler indexed.

Pricing uses visible `/pricing` prices as the reference when available, otherwise the first supplied surface with explicit prices. It compares amounts, currencies and stated billing periods, allows a summary to show a subset of tiers, and flags stale placeholders such as “Coming soon”. A bare dollar sign means USD. Review regional, promotional and tier differences manually. `insufficient_evidence` means the audit could not establish parity. Missing files are never fetched.

Direct commands are `geo-seo-lint`, `geo-seo-claims`, `geo-seo-tracker`, `geo-seo-freshness` and `geo-seo-cwv`, with the aliases `aeo-lint`, `aeo-claims`, `aeo-tracker`, `aeo-freshness` and `aeo-cwv`. Each command accepts `--help`.

### Check landing pages for near-duplicates

Save a UTF-8 JSON array like this as `pages.json`. A `{"pages": [...]}` wrapper also works.

```json
[
  {"url": "/cedar", "text": "Cedar bicycle repairs include a frame check and wheel alignment before we adjust the brakes and test every gear."},
  {"url": "/birch", "html": "<nav>Book online</nav><main><p>Birch bicycle repairs include a frame check and wheel alignment before we adjust the brakes and test every gear.</p></main>"},
  {"url": "/routes", "text": "Meet beside the fountain for Saturday morning trail rides."}
]
```

```sh
geo-seo template-uniqueness --pages pages.json
geo-seo template-uniqueness --pages pages.json --threshold 0.8 --fail-on-duplicates --json-out matches.json --md-out matches.md
```

The first command prints JSON. The second writes both reports and exits 1 if any pair meets the threshold. Without `--fail-on-duplicates`, a successful audit exits 0 even with matches. Invalid input exits 2.

URLs identify pages and are never fetched. Use distinct URLs or paths of up to 2,048 printable characters. Supply 2 to 1,000 pages, up to 250,000 characters of copy or HTML per page and one million words per batch, within the 8 MiB file limit. The command uses `text` when provided. Otherwise it extracts visible main content from static `html`. Each page needs at least one word.

The audit normalizes Unicode and case, then compares sets of consecutive words called shingles. Use `--shingle-size` to choose 1 to 10 words (default 3). A shorter page contributes one shingle. MinHash uses 128 values and `--seed` (default 42) to find likely matches. A second pass checks for missed matches. Only exact Jaccard similarity, the number of shared shingles divided by the number in the union, determines whether a pair meets `--threshold` (default 0.8).

Uniqueness is 100 × (1 − the highest Jaccard similarity to another page). The two repair pages share 16 of 18 shingles in their union, so each scores 11.11% uniqueness. The routes page scores 100%. The report lists up to 200 strongest pairs and counts all matches. Review flagged pages for missing local or topic-specific information. This measures repeated wording and cannot assess factual accuracy or detect paraphrases reliably.

### Configure your own checks

1. Copy [the brand profile](https://github.com/ParaProServices/geo-seo-kit/blob/main/packages/geo-seo-kit/examples/brand_profile.json). Use lowercase domain keys and a unique lowercase `id` starting with a letter. Use letters, digits and underscores in IDs. Set `canonical_name` and, for claims, `operator.name`. Tracker and share of voice require an `engines` list. Put IDs in prompts and accuracy rules.
2. Add literal `forbidden_mischaracterizations` or Python regular expressions in `forbidden_patterns`. Launch status defaults to `live`. Other accepted values are `preview`, `prelaunch` and `prelaunch_pilot`. Optional operator keys include `filing_number`, `publisher_id`, `name_pattern` and `identifier_pattern`. Brand entries can limit `allowed_areas` and reject `excluded_hosts`, `excluded_identities` or `excluded_ids` in sameAs fields.
3. For lint, set `restricted_terms` for redaction and `lint_rules` for claim detection. Each rule needs a code and pattern. Optional `brand` and `scope_pattern` limit applicability. Set `allow_comparison` to true to exempt explicitly labeled comparisons. The optional `language_pair` array defaults to `["en", "es"]`. Use two lowercase language codes. The first represents unprefixed routes and x-default. Online lint retrieves robots.txt once per final origin (offline lint accepts `--robots-file`). Static checks do not execute JavaScript.
4. Copy [the accuracy rules](https://github.com/ParaProServices/geo-seo-kit/blob/main/packages/geo-seo-kit/examples/accuracy_rules.json). Each brand has an alias expression, approved first-party `sources`, optional `primary_sources`, optional `"held": true`, and rule IDs. Use noncapturing groups in aliases. Rules use `pattern` and a severity of `CRITICAL_LEGAL_RISK`, `HIGH_ENTITY_DRIFT` or `MEDIUM_UNSUPPORTED`. A `sentence_scope` expression enables comparison-aware checks across a sentence. A `requires_hold` rule applies only to brands marked `"held": true` (or targets with `launch_gate: "hold_until_public_launch"` in `--state`). The reserved rule ID `retired_active` requires top-level `retired_label_sha256` (64 lowercase hex chars). Supply trusted, reviewed regexes only.
5. Copy [the source registry](https://github.com/ParaProServices/geo-seo-kit/blob/main/packages/geo-seo-kit/examples/sources.json). Each source needs a unique lowercase ID, descriptive title, direct HTTPS URL and scope. For `main`, provide a required text marker. The digest includes ordered main text, link destinations and frame URLs. For `pdf`, the digest covers the complete file. For `zip_csv`, supply a CSV member name, header prefixes in `headers` and a byte-level `row_pattern` matching exactly one row. A selected row with a slash-letter footnote also requires a unique matching note.

For online checks, replace synthetic URLs with public sources you have reviewed. Omit `--offline-dir` to fetch registry entries. Local fixtures use the ID plus `.html`, `.pdf` or `.zip`. Keep online and offline ledgers separate (`--ledger`).

## Optional checks in 1.1.0

- Give `lint` a repeatable `--sitemap-url` for each known page URL. For an offline audit, supply `--url`, `--html-file` and optionally `--robots-file`. Membership checks ignore trailing path slashes and preserve queries. Malformed entries produce warnings on the first page. Valid entries still apply.
- In `link-graph`, use strings or objects such as `{"href":"/guide","text":"Setup guide"}` in `links` or `outbound_links`. A page can supply `canonical`, `noindex`, `noindex_meta` or `noindex_header`. The last three are booleans. Inspect `findings` for `duplicate_anchor_different_targets` and `internal_link_to_noindex`. Anchor comparisons ignore case, repeated whitespace and common navigation labels.
  Each duplicate anchor shows up to 50 sorted unique targets. Larger sets include `total_target_count` and `truncated: true`. Link findings distinguish meaningful query variants. Recommendations use path-level scores and exclude a path if any observed variant has `noindex`.
- In the generated Next.js page's `generateMetadata`, call `buildPageMetadata({ title, description, path, searchParams: await searchParams })`. Canonicals drop all query parameters by default. Set `canonicalParams: ["page"]` to retain a public key. Matching is case-sensitive, keys are sorted and repeated values keep their order. Tracking and facet keys are always excluded. Filter, sort and search variants receive `noindex, follow` without a canonical link. Review `FACETS` in `lib/metadata.ts` against your routes.
- A freshness source may include `"facts": [{"id":"rate","marker":"Published rate"}]`. A marker must match one complete line in a `main` or `text` capture. An `excerpt` must occur in the snapshot and may span lines. A bare `evidence_hash` must match the lowercase SHA-256 of one complete line. Text comparisons and UTF-8 hashes collapse whitespace and preserve case. Missing or ambiguous markers, unavailable or truncated text, and missing initial evidence fail capture. Later evidence loss appears in `excerpt_missing`. Loss, recovery and changed hashes appear in `evidence_hash_drift`.
- To check query coverage, add `page_clicks` to a visible query row for each URL in `gsc archive --granularity page` or `ctr-audit`. Use the same dates and search scope. Include all query rows, including brand traffic. Page archive records still contain verified non-brand metrics. Coverage uses complete raw query clicks for each archived page or web CTR URL. Incomplete evidence suppresses the gap. A shortfall of at least 20% produces `gsc_anonymized_query_gap` in `query_warnings`. Check filtering and export limits before attributing the gap to anonymization.
  If totals disagree for a normalized URL, `conflicting_page_clicks_variants` lists distinct raw URL and total pairs sorted by URL then count, including conflicts on one raw URL. Only that URL's gap is skipped. Other analysis continues.
- For a migration, supply `--transition-kind domain` or `--transition-kind url` and `--pre-window-end YYYY-MM-DD`. Page archives use `--window-start` as the post-migration boundary. For `ctr-audit`, also supply `--post-window-start YYYY-MM-DD`. When the two boundaries are fewer than 90 days apart, `transition_guard.active` advises caution. The guard leaves measured values unchanged.

## Lint finding codes

| Code | Severity | Meaning | How to fix |
| --- | --- | --- | --- |
| `input.parse` | error | HTML or input could not be parsed (e.g. >200 nesting depth) | Inspect the exception detail in the message and fix malformed HTML |
| `V02.fetch` / `V02.status` / `V02.content_type` | error | Transport failure, non-200 HTTP status, or non-HTML response | Verify URL is live, public, and returns HTTP 200 `text/html` |
| `V02.redirect` | warning | Page redirected one or more times | Link directly to the canonical final URL |
| `V02.noindex` / `V02.nosnippet` | error | `noindex`/`none` or `nosnippet`/`max-snippet:0` blocks indexing or snippets | Remove blocking meta or `X-Robots-Tag` directives on public pages |
| `robots_noindex_contradiction` | warning | A noindex URL appears in a sitemap or robots.txt blocks Googlebot from seeing the directive | Keep soft retirements crawlable and remove them from the sitemap |
| `invalid_sitemap_url` | warning | A malformed sitemap entry was ignored | Correct the indicated `--sitemap-url` argument |
| `V02.image_preview` | warning | Missing or conflicting `max-image-preview:large` | Add `<meta name="robots" content="max-image-preview:large">` |
| `V02.canonical_missing` / `V02.canonical` | warning / error | Missing, duplicate, or mismatched `<link rel="canonical">` | Emit one canonical URL matching the final page URL |
| `V02.canonical_unverified` | info | Offline file audited without `--url` | Pass `--url https://...` to verify canonical alignment |
| `V02.data_nosnippet` | warning | `data-nosnippet` attribute hides text from snippets | Confirm hidden spans do not contain core answers |
| `V02.description_missing` / `V02.description_length` | warning | Missing description or length outside the 120–160 character target | Write a concise, page-specific meta description |
| `V02.og_*_missing` / `V02.twitter_*_missing` | warning | Missing or blank social preview metadata | Supply title, description, image and URL for Open Graph and the card type, title and description for Twitter |
| `V03.restricted` / `V03.<code>` | error | Restricted term or configured `lint_rules` claim detected | Remove or qualify the flagged claim in copy, metadata, or JSON-LD |
| `V05.title_missing` / `V05.title_length` | error / warning | Missing title or title outside 20–65 characters | Provide one `<title>` of 20–65 characters |
| `V05.h1` / `V05.multiple_h1` | error / warning | Missing or multiple main `<h1>` elements | Render exactly one non-empty `<h1>` in `<main>` |
| `V05.snippet` | warning | Opening 200 characters lack a clear sentence or >=12 words | Place a substantive lead sentence at the top of `<main>` |
| `V05.ssr` | error / warning | Fewer than 35 (error) or 150 (warning) SSR main words | Server-render core copy instead of client-only hydration |
| `V05.structure` / `V05.headings` / `V05.capsules` | warning | Missing lists/tables, missing H2/H3, or H2/H3 next block outside 35–75 words | Add scannable lists/tables and direct 35–75 word answers under each H2/H3 |
| `V05.heading_scope` | info | Full-document heading count differs from visible `<main>` | Verify important headings are inside visible `<main>` |
| `V05.jsonld_*` / `V05.type_*` / `V05.schema_domain` | error / warning | Missing/invalid JSON-LD, unknown Schema.org `@type`, or out-of-domain property | Fix JSON syntax and use valid Schema.org types and property domains |
| `V11.*` | error / warning | Bilingual `language_pair` mismatch (`lang`, `hreflang`, `inLanguage`, headings, redirect) | Align reciprocal `hreflang` (including `x-default`), `inLanguage`, and structure |
| `V12.*` | warning / info | Robots policy unavailable/invalid, rule tie, search/user block, mixed crawler policy, or a preference against search or AI answers | Review `/robots.txt` rules for search vs training crawlers |

Lint, the Next.js scaffold, the log analyzers, the MCP server and geo-seo-site-verify read crawler names from one registry, `parapro_aeo/crawlers.py`. Each entry has `purposes` (`training`, `search`, `user-triggered`, `ads`, `dataset`, `control-token`, `other` or `unknown`), `may_ignore_robots` (`true`, `false` or `null` when the vendor does not say), the vendor pages and the date they were read. The lint JSON repeats these fields for each token under `policy.agents`. geo-seo-site-verify installs separately and ships a copy. After an edit, run `python scripts/sync_shared_modules.py`; CI runs it with `--check`.

When robots.txt states AI-use preferences, `policy.ai_preferences` gives one answer for each class of use: `search`, `ai_use` (input to AI answers) and `training`. It reads `Content-Signal`, the IETF drafts for `Content-Usage` (`draft-ietf-aipref-vocab-09` and `draft-ietf-aipref-attach-05`) and the shared `__usage_ai-training` group, for the path of the page. `default` is `allow`, `disallow`, `unknown` or `not_crawlable` for crawlers without their own group. `stated_by` names the lines behind it, and `exceptions` lists the registry crawlers whose own group gives another answer. If two sources disagree, `disallow` wins. A preference does not block a crawler, and the drafts can still change.

### Evidence and reporting

- [The tracker schema](https://github.com/ParaProServices/geo-seo-kit/blob/main/packages/geo-seo-kit/src/parapro_aeo/schema.json) defines saved state. Imports accept a single object, an array or the matching state key around an array. Tracker derives direct and newly placed citation flags. Use `import-targets --replace` or `record-run --replace` to correct an existing target or week. Each prompt and engine has one observation per Monday-based UTC week. A missing preceding week resets the transition baseline.
- Comparison keys ignore URL fragments, common tracking parameters and trailing slashes. Other query parameters and path case matter. The share-of-voice report counts a third-party domain once per answer and excludes all configured first-party domains. A repeated live placement still counts. Rates use observed answers as denominators.
- [Answer captures](https://github.com/ParaProServices/geo-seo-kit/blob/main/packages/geo-seo-kit/examples/answers.json) can include `brand`, `answer`, `cited_urls`, `engine`, `prompt_id` and `run_date_utc`. When scoring a ledger, a prompt supplies the brand. Blank answers are skipped. A matching URL alone cannot establish that a source supports a sentence. Review flagged text and any consequential claim against the source.
- Report commands print JSON by default. Use `--json-out` and `--md-out` to write files instead. Tracker reports and share of voice also accept `--csv-out`. Create parent directories first and keep inputs separate from outputs.
- Freshness prints JSON and saves `source_ledger.json` plus `source_ledger.md` unless you pass `--check`. Set `--json-out` / `--ledger` to choose the ledger used for both reading and writing. An unsuccessful capture leaves the last good files intact. A changed digest calls for review. It cannot establish a new publication date.

| Exit | Meaning |
| --- | --- |
| 0 | Completed. Lint and accuracy report findings without failing by default. |
| 1 | Claims findings, failed freshness capture, or `--fail-on-error` triggered by high-severity render findings, lint errors or accuracy findings and unsupported mentions |
| 2 | Usage, configuration, validation or file error, including unreadable claim inputs |

## Architecture

```text
                        aeo-kit / python -m parapro_aeo
                                     |
             +-----------------------+----------------------+
             |                       |                      |
       lint + claims          tracker -> state.json     freshness
       HTML and profile              |               registry + ledger
             |                sov + accuracy                |
             |                answers + rules               |
             +-----------------------+----------------------+
                                     |
                       JSON / Markdown / optional CSV
```

Only online lint, claims, freshness and the optional `exa-search` command share the bounded HTTP transport. `exa-search` is off unless you explicitly invoke it with `EXA_API_KEY` in the environment and a `--max-budget-usd` limit (`--dry-run` previews estimated cost using Exa prices dated 2026-12-23 with zero network calls; check Exa's current pricing page before live runs). `exa-search` sends your question text to Exa (`https://api.exa.ai/search`) and returns web search results (`source_kind: "search"`), not AI answers — do not present `exa-search` or downstream `brand-audit` rows from it as AI citations. Exa's Terms of Service allow Exa to retain and use submitted queries, so never enter private, confidential, or client information. Report files use same-directory staging and atomic replacement. See [SECURITY.md](https://github.com/ParaProServices/geo-seo-kit/blob/main/packages/geo-seo-kit/SECURITY.md) for operating limits.

## Continuous integration

The [full example workflow](https://github.com/ParaProServices/geo-seo-kit/blob/main/packages/geo-seo-kit/.github/workflows/aeo-ci-example.yml) installs the package and checks every command. To add an offline check to an existing job after checkout and Python setup, use this step.

```yaml
- name: Check static content
  env:
    PYTHONPATH: src
  run: |
    python -m unittest discover -s tests -v
    python -m parapro_aeo lint --html-file examples/offline/guide.html --fail-on-error
```

See [CONTRIBUTING.md](https://github.com/ParaProServices/geo-seo-kit/blob/main/packages/geo-seo-kit/CONTRIBUTING.md) for local testing and [CITATION.cff](https://github.com/ParaProServices/geo-seo-kit/blob/main/packages/geo-seo-kit/CITATION.cff) for citation metadata. The code uses the [MIT License](https://github.com/ParaProServices/geo-seo-kit/blob/main/packages/geo-seo-kit/LICENSE) and the embedded Schema.org vocabulary subset uses Creative Commons Attribution-ShareAlike 3.0 ([NOTICE](https://github.com/ParaProServices/geo-seo-kit/blob/main/packages/geo-seo-kit/NOTICE)), declared as `MIT AND CC-BY-SA-3.0`.
