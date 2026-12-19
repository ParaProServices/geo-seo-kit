---
name: setup-nextjs-aeo-ssr
description: "Audit and improve Next.js App Router metadata streaming, server-rendered content, Markdown discovery and structured data for AI crawlers."
---

# App Router discovery

Confirm the installed Next.js version from the lockfile, router, deployment target, approved origin and public route inventory. Follow repository conventions. If config or routing differs, search the matching Next.js docs and inspect the installed source before editing. Stop framework-specific edits if the app uses another router. Never submit external web forms, send email or deploy without authorization.

## Establish evidence

Run `geo-seo-site-verify` (install via `pip install geo-seo-site-verify`, legacy alias `aeo-site-verify`) with the exact canonical public HTTPS hostname substituted.

```text
aeo-site-verify verify-setup <https-url>
aeo-site-verify crawl <https-url> --max-pages 10 --max-depth 2
```

Compare raw initial HTML and rendered output for a landing page, content page and supported locale. Inspect the actual title, description, canonical, language alternates, heading, answer text, links and schema. Investigate `ssr.hidden_suspense` and `metadata_in_body` in context. A hidden `<div hidden id="S:` marker alone cannot establish whether critical text was streamed or whether a bot saw it.

If a local override exists, pass its exact quoted literal to `verify-setup` with `--html-limited-bots`. For example, `--html-limited-bots '/GPTBot|ClaudeBot/i'` checks a sample pattern. The checker supports plain alternatives with an optional case-insensitive flag. Test dynamic patterns and complex expressions in the project itself. Confirm the deployed version separately.

## Implement a minimal change

- Check [htmlLimitedBots](https://nextjs.org/docs/app/api-reference/config/next-config-js/htmlLimitedBots). It selects user agents for blocking metadata. A custom regular expression replaces the built-in list. Preserve the installed defaults and existing overrides when adding approved [OpenAI](https://developers.openai.com/api/docs/bots) or [Anthropic](https://support.claude.com/en/articles/8896518-does-anthropic-crawl-data-from-the-web-and-how-can-site-owners-block-the-crawler) tokens. Test positive and negative matches locally. Keep crawler permissions independent. Render essential answers in the initial server component outside deferred boundaries. Defer nonessential widgets.
- Generate [canonical URLs](https://developers.google.com/search/docs/crawling-indexing/consolidate-duplicate-urls) and reciprocal [hreflang](https://developers.google.com/search/docs/specialty/international/localized-versions) only for published equivalents. Preserve intentional noindex pages.
- Follow the [llms.txt proposal](https://llmstxt.org/). Generate `/llms.txt` and optional `/llms-full.txt` from reviewed public content. Publish stable `.md` mirrors from the same source with `text/markdown`. Use static files or [route handlers](https://nextjs.org/docs/app/api-reference/file-conventions/route) consistent with the build. Exclude drafts, accounts and private data.
- On the corresponding HTML response, add [RFC 8288](https://www.rfc-editor.org/rfc/rfc8288.html) links using supported [headers](https://nextjs.org/docs/app/api-reference/config/next-config-js/headers). Adapt this example to real destinations and retain existing relations.

```http
Link: </guide.md>; rel="alternate"; type="text/markdown", </llms.txt>; rel="describedby"
```

- Add [JSON-LD](https://nextjs.org/docs/app/guides/json-ld) to the relevant page or layout. Choose [Schema.org](https://schema.org/docs/gs.html) types matching visible facts. Serialize safely, escaping literal less-than characters, and check for duplicates and invalid properties. Block counts alone cannot validate semantics.

Run local project checks and compare built responses under ordinary and configured bot user agents locally. After an authorized release, repeat both verifier commands. Inspect header values, mirror content and media types directly. Record remaining differences, expected exceptions and the change to revert if rendering regresses.
