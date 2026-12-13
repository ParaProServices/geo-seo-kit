# ParaPro AEO Site Setup Verifier & Adaptive Setup Skills

Public HTTPS site diagnostics and portable Agent Skills (`skills/setup-*/SKILL.md`) for verifying Search Console readiness, Bing Webmaster / IndexNow key hosting, Next.js App Router SSR & structured data, DNS SPF/DMARC/BIMI publication, and open-source release hygiene. Python 3.12+, standard library only.

## Install

```sh
python -m pip install .
```

This installs the `aeo-site-verify` console command. You can also run `python aeo_site_setup_verifier.py` directly from this directory.

To install the five `setup-*` Agent Skills into Claude Code, Grok CLI, Codex, Antigravity, or Cursor (from a PyPI install or source checkout), use the companion installer with `aeo-site-verify skills-dir`:

```sh
# From an installed wheel (or pass ./skills from a source checkout)
aeo-setup install-skills --platform all --skills-src "$(aeo-site-verify skills-dir)" --target-dir /path/to/project --apply
```

## Commands

Both commands operate on a **single exact HTTPS hostname** on port 443 with strict SSRF protection (all DNS answers must be public IPs, IP-pinned TLS connections, same-host redirects, 2 MiB identity-only body cap, robots.txt compliance, and per-call wall-clock deadlines).

```sh
# Full public setup diagnostic (HTML/SSR, robots.txt, sitemap, llms.txt, DNS TXT)
aeo-site-verify verify-setup https://example.com/

# Fail with exit code 1 if any structured finding is raised
aeo-site-verify verify-setup https://example.com/ --strict

# Optional local Next.js htmlLimitedBots regex check and IndexNow root key verification
aeo-site-verify verify-setup https://example.com/ --html-limited-bots '/GPTBot|ClaudeBot/i' --indexnow-key <public-key>

# Same-host bounded crawl for SSR, canonical, hreflang, and JSON-LD signals
aeo-site-verify crawl https://example.com/ --max-pages 10 --max-depth 2
```

### Exit codes

| Exit | Meaning |
| --- | --- |
| `0` | Seed page returned HTTP 200 without errors (and, with `--strict`, zero findings) |
| `1` | Seed page failed / blocked, or `--strict` was passed and `findings` is non-empty |
| `2` | Invalid CLI arguments or refused URL / host |

### MCP adapter contract (`handle_tool`)

Embedding servers may register `TOOLS` and call `handle_tool(name, arguments, allowed_hosts=...)`. Always supply `allowed_hosts` from server configuration outside model input. Results are JSON data with structured `findings` (each containing `code`, `severity`, `message`, and `fix`).

## Bundled Adaptive Skills

- `skills/setup-google-search-console/SKILL.md`
- `skills/setup-bing-webmaster-indexnow/SKILL.md`
- `skills/setup-nextjs-aeo-ssr/SKILL.md`
- `skills/setup-dns-dmarc-bimi-trust/SKILL.md`
- `skills/setup-open-source-mcp-and-dataset-release/SKILL.md`

## Tests

Run offline unit tests (no live network requests):

```sh
python -B -m unittest discover -s . -v
```

Licensed under the [MIT License](LICENSE).
