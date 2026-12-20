"""Canonical AI/search crawler registry shared across robots.txt and log analysis."""

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class CrawlerSpec:
    """Metadata for one recognized AI or search crawler."""

    name: str
    role: str
    pattern: re.Pattern[str]
    aliases: tuple[str, ...] = ()
    robots_tokens: tuple[str, ...] = ()
    discovery_critical: bool = False
    live_fetcher: bool = False
    robots_applicable: bool = False


# Order matters for regex matching: more specific tokens precede generic ones.
CRAWLER_REGISTRY: tuple[CrawlerSpec, ...] = (
    CrawlerSpec(
        name="OAI-SearchBot",
        role="openai_search",
        pattern=re.compile(r"OAI-SearchBot", re.I),
        discovery_critical=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="OAI-AdsBot",
        role="openai_ads",
        pattern=re.compile(r"OAI-AdsBot", re.I),
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="ChatGPT-User",
        role="openai_live_fetch",
        pattern=re.compile(r"ChatGPT-User", re.I),
        discovery_critical=True,
        live_fetcher=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="GPTBot",
        role="openai_training",
        pattern=re.compile(r"GPTBot", re.I),
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Perplexity-User",
        role="perplexity_live_fetch",
        pattern=re.compile(r"Perplexity-User", re.I),
        discovery_critical=True,
        live_fetcher=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="PerplexityBot",
        role="perplexity_search",
        pattern=re.compile(r"PerplexityBot", re.I),
        discovery_critical=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Claude-SearchBot",
        role="anthropic_search",
        pattern=re.compile(r"Claude-SearchBot", re.I),
        discovery_critical=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Claude-User",
        role="anthropic_live_fetch",
        pattern=re.compile(r"Claude-User", re.I),
        discovery_critical=True,
        live_fetcher=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Claude-Code",
        role="anthropic_coding_agent",
        pattern=re.compile(r"Claude-Code|ClaudeCode", re.I),
        aliases=("ClaudeCode",),
        discovery_critical=True,
        live_fetcher=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Claude-Agent",
        role="anthropic_agent",
        pattern=re.compile(r"Claude-Agent", re.I),
        discovery_critical=True,
        live_fetcher=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="ClaudeBot",
        role="anthropic_crawler",
        pattern=re.compile(r"ClaudeBot|anthropic-ai", re.I),
        aliases=("anthropic-ai",),
        discovery_critical=True,
        robots_applicable=True,
    ),
    # Google renamed the NotebookLM fetcher to Google-GeminiNotebook while keeping
    # Google-NotebookLM supported as the legacy alias until August 2026.
    CrawlerSpec(
        name="Google-GeminiNotebook",
        role="google_gemini_notebook",
        pattern=re.compile(r"Google-GeminiNotebook", re.I),
        aliases=("Google-NotebookLM",),
        discovery_critical=True,
        live_fetcher=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Google-NotebookLM",
        role="google_notebooklm",
        pattern=re.compile(r"Google-NotebookLM", re.I),
        aliases=("Google-GeminiNotebook",),
        discovery_critical=True,
        live_fetcher=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Google-CloudVertexBot",
        role="google_vertex_ai",
        pattern=re.compile(r"Google-CloudVertexBot", re.I),
    ),
    CrawlerSpec(
        name="Google-Extended",
        role="google_ai",
        pattern=re.compile(r"Google-Extended", re.I),
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="GoogleOther",
        role="google_other",
        pattern=re.compile(r"GoogleOther", re.I),
    ),
    CrawlerSpec(
        name="Googlebot",
        role="google_search",
        pattern=re.compile(r"Googlebot", re.I),
        discovery_critical=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Bingbot",
        role="bing_search",
        pattern=re.compile(r"bingbot", re.I),
        discovery_critical=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="MSNBot",
        role="bing_legacy_search",
        pattern=re.compile(r"msnbot", re.I),
    ),
    CrawlerSpec(
        name="Applebot-Extended",
        role="apple_ai",
        pattern=re.compile(r"Applebot-Extended", re.I),
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Applebot",
        role="apple_search",
        pattern=re.compile(r"Applebot(?!-Extended)", re.I),
        discovery_critical=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="GrokAgent",
        role="xai_live_fetch",
        pattern=re.compile(r"GrokAgent|xAI-Bot", re.I),
        aliases=("xAI-Bot",),
        robots_tokens=("xAI-Bot", "GrokAgent"),
        discovery_critical=True,
        live_fetcher=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="GrokBot",
        role="xai_search",
        pattern=re.compile(r"GrokBot", re.I),
        discovery_critical=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Meta-ExternalFetcher",
        role="meta_live_fetch",
        pattern=re.compile(r"Meta-ExternalFetcher", re.I),
        discovery_critical=True,
        live_fetcher=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Meta-ExternalAgent",
        role="meta_ai",
        pattern=re.compile(r"Meta-ExternalAgent", re.I),
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="YouBot",
        role="you_search",
        pattern=re.compile(r"YouBot", re.I),
        discovery_critical=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="DuckAssistBot",
        role="duckduckgo_ai",
        pattern=re.compile(r"DuckAssistBot", re.I),
        discovery_critical=True,
        live_fetcher=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Amzn-SearchBot",
        role="amazon_search",
        pattern=re.compile(r"Amzn-SearchBot", re.I),
        discovery_critical=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Amzn-User",
        role="amazon_live_fetch",
        pattern=re.compile(r"Amzn-User", re.I),
        discovery_critical=True,
        live_fetcher=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Amazonbot",
        role="amazon_ai",
        pattern=re.compile(r"Amazonbot", re.I),
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="DeepSeek",
        role="deepseek_ai",
        pattern=re.compile(r"DeepSeek", re.I),
    ),
    CrawlerSpec(
        name="ExaSearchBot",
        role="exa_search",
        pattern=re.compile(r"ExaSearchBot", re.I),
        discovery_critical=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="ShapBot",
        role="shap_ai",
        pattern=re.compile(r"ShapBot", re.I),
    ),
    CrawlerSpec(
        name="Bytespider",
        role="bytedance",
        pattern=re.compile(r"Bytespider", re.I),
    ),
    CrawlerSpec(
        name="CCBot",
        role="common_crawl",
        pattern=re.compile(r"CCBot", re.I),
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Twitterbot",
        role="social_search",
        pattern=re.compile(r"Twitterbot", re.I),
        robots_applicable=True,
    ),
)

BOT_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = tuple(
    (spec.name, spec.role, spec.pattern) for spec in CRAWLER_REGISTRY
)

DISCOVERY_CRITICAL_BOTS: set[str] = {
    spec.name for spec in CRAWLER_REGISTRY if spec.discovery_critical
}

LIVE_FETCHER_BOTS: set[str] = {
    spec.name for spec in CRAWLER_REGISTRY if spec.live_fetcher
}

ROBOTS_AI_CRAWLERS: tuple[str, ...] = tuple(
    token
    for spec in CRAWLER_REGISTRY
    if spec.robots_applicable
    for token in (spec.robots_tokens or (spec.name,))
)
