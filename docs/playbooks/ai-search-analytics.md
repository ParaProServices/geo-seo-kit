# AI Search Analytics: Bing AI Performance and Search Console Generative AI

Read saved exports from Bing Webmaster Tools and Google Search Console, then see which cited pages get no clicks and which clicked pages get no citations. Everything runs offline on files you export yourself.

## 1. Summarize Bing AI Performance exports

Download the CSV files from the AI Performance report and pass the ones you have:

```sh
geo-seo bing-ai --queries grounding-queries.csv --pages pages.csv --citations citations.csv --topics topics.csv --json-out bing-ai.json --md-out bing-ai.md
```

| Option | Export | Recognized columns |
| --- | --- | --- |
| `--queries` | Grounding queries | Grounding Query, Citations, Intent, Topic, Citation Share |
| `--pages` | Pages | Page, Citations |
| `--citations` | Citations over time | Date, Citations, Cited Pages |
| `--topics` | Topics Portfolio | Topic, Topic Size, Sites Cited, Queries |

Topics Portfolio figures are approximate, so the report keeps them as text. The separate Opportunity Queries tables are not supported.

## 2. Join citations with clicks

```sh
geo-seo gsc-genai --genai https://example.com/=ai-pages.csv --organic https://example.com/=pages.csv --bing-pages bing-pages.csv --json-out gsc-genai.json --csv-out next-steps.csv
geo-seo report --input bing-ai.json --input gsc-genai.json --html-out ai-search.html
```

| Status | Meaning | Next step |
| --- | --- | --- |
| `cited_unclicked` | Cited by Bing or shown in Google AI features, with organic clicks at or below `--max-clicks` (default 0) | `improve_brand_and_snippet` |
| `uncited` | Present in the click export with no known citation or AI impression | `review_grounding_and_content` |
| `cited_clicks_unknown` | Cited, but absent from the click export | `supply_click_data` |
| `cited_clicked` | Cited and clicked | `keep_and_monitor` |

Read the result with these limits in mind:

- Use the same dates for every export. CSV files do not state their period, so the command can only warn you.
- An `uncited` page is one the files do not list. Both reports can leave rows out, so confirm the page in the report before you rewrite it.
- Google's overall clicks include clicks from AI features. Search Console does not separate AI Overviews from AI Mode.
- Google's generative AI download writes unavailable values as zero.
- URLs are matched by scheme, host, path and query. A tracking parameter or trailing slash makes a different page.

### Saved API responses

`--genai` and `--organic` also accept a saved Search Analytics API response. Name its dimensions in request order:

```sh
geo-seo gsc-genai --genai sc-domain:example.com=response.json --dimensions page
```

`--dimensions` and `--search-type` describe only the file before them. If you state a search type for one file, state it for every file that has no saved request:

```sh
geo-seo gsc-genai --genai web.csv --search-type web --genai discover.csv --search-type discover --organic pages.csv --search-type web
```

Without `--search-type`, a file counts as `web`, the API default.

To keep the dates and scope with the data, save an object with `siteUrl`, `request` and `response`. The command then checks the request. The request must contain `"scope": "generativeAi"`, because the API default is `overall`. A request with filters covers only part of the property, and the report warns about it.

### Branded split, query groups and platform properties

- **Branded split:** pass an overall export with a `brandedClassification` column (`BRANDED` or `NON_BRANDED`) as a second `--organic` file. The data starts on 2026-02-21. Google does not offer this dimension for generative AI data.
- **Query groups:** Google shows them in the Insights report and documents no export or API for them. Copy them into a CSV with the columns `Query group`, `Impressions` and `Impression share`, then pass `--query-groups`. The share is one of five ranges: 0-20%, 20-40%, 40-60%, 60-80% or 80-100%. Leave it empty when Google does not show one.
- **Platform properties:** pass the `sc-creator-profile:` identifier as the property and a saved `sites.list` response with `--sites`. The platform (`youtube`, `instagram`, `tiktok` or `x`) comes only from that response.

## 3. Unrecognized columns

Neither vendor publishes the header row of its CSV download. Column names in this toolkit come from the labels in the reports and help pages. A file with any other column is refused, and the error names it. Tell the command what the column means, or drop it:

```sh
geo-seo bing-ai --pages pages.csv --map "pages:page=Cited URL" --map "pages:ignore=Region"
```

Dates must be `YYYY-MM-DD` unless you pass `--date-format`. Citation share values without a `%` sign need `--citation-share-unit`. Excel files are not read, so export CSV.

MCP equivalents (offline): `aeo_analyze_bing_ai` and `aeo_analyze_gsc_genai`.

## Sources

Checked on 2026-12-29.

| Fact | Source |
| --- | --- |
| `scope`, supported search types, 2026-05-18 start, `brandedClassification`, response fields | [Search Analytics: query](https://developers.google.com/webmaster-tools/v1/searchanalytics/query) |
| Generative AI dimensions, no position or query breakdown, platform properties in the API | [Search Console API update, December 2026](https://developers.google.com/search/blog/2026/12/search-console-api-ai-platforms) |
| `platformProperty` and property identifiers | [Sites resource](https://developers.google.com/webmaster-tools/v1/sites) |
| Query groups and the five impression share ranges | [Generative AI in Search Console Insights](https://developers.google.com/search/blog/2026/12/search-generative-ai-insights) |
| Metrics, 1,000-row limit and zeros in the download | [Generative AI performance report](https://support.google.com/webmasters/answer/16984139) |
| Bing metrics, sampling, filters and CSV or Excel download | [Bing AI Performance help](https://www.bing.com/webmasters/help/ai-performance-9f8e7d6c) |
| Topics Portfolio columns | [Introducing Topics Portfolio](https://blogs.bing.com/webmaster/2026/10/introducing-topics-portfolio-beta-in-ai-performance/) |

Not documented by either vendor, and therefore not assumed: the CSV header rows, the date format and citation share format in Bing files, and any export of Google query groups. The Topics Portfolio announcement does not describe a download either.
