"""Dated AI and search crawler registry for robots.txt checks and log analysis.

This file exists twice: in geo-seo-kit (parapro_aeo) and in geo-seo-site-verify
(parapro_aeo_site_verify), because the two packages install separately. Edit the kit file, then
run ``python scripts/sync_shared_modules.py``. CI fails when the copies differ.

Purposes and the robots.txt answer come from the vendor pages in ``sources``, read on ``checked``.
Where no vendor page was found or the page does not say, the value is "unknown" or None.
"""

from dataclasses import dataclass
import re
from typing import Literal

Purpose = Literal[
    "training",  # content may be used to train AI models
    "search",  # builds a search index or answers search queries
    "user-triggered",  # fetches a page because a user asked for it
    "ads",  # checks pages submitted as ads
    "dataset",  # publishes an open crawl dataset
    "control-token",  # a robots.txt token with no crawler of its own
    "other",  # a stated purpose outside the classes above
    "unknown",  # no vendor page states a purpose
]

SHARED_TRAINING_TOKEN = "__usage_ai-training"

OPENAI_BOTS = "https://developers.openai.com/api/docs/bots"
ANTHROPIC_BOTS = (
    "https://support.claude.com/en/articles/"
    "8896518-does-anthropic-crawl-data-from-the-web-and-how-can-site-owners-block-the-crawler"
)
ANTHROPIC_BROWSER = (
    "https://support.claude.com/en/articles/18234133-how-do-anthropic-hosted-browsers-"
    "identify-themselves-when-they-browse-the-web-on-a-user-s-behalf"
)
PERPLEXITY_BOTS = "https://docs.perplexity.ai/docs/resources/perplexity-crawlers"
GOOGLE_COMMON = "https://developers.google.com/crawling/docs/crawlers-fetchers/google-common-crawlers"
GOOGLE_USER = (
    "https://developers.google.com/crawling/docs/crawlers-fetchers/google-user-triggered-fetchers"
)
GOOGLE_EXTENDED = "https://developers.google.com/crawling/docs/google-extended"
GOOGLE_TRAINING = "https://developers.google.com/search/blog/2026/10/ai-training-control"
BING_PREFERENCES = (
    "https://blogs.bing.com/search/2026/10/"
    "your-content-your-choice-clearer-preferences-for-training-and-grounding/"
)
APPLE_BOTS = "https://support.apple.com/en-us/119829"
META_BOTS = "https://developers.facebook.com/documentation/sharing/webmasters/web-crawlers"
AMAZON_BOTS = "https://developer.amazon.com/docs/amazonbot/amazonbot"


@dataclass(frozen=True, kw_only=True)
class CrawlerSpec:
    """Metadata for one recognized AI or search crawler."""

    name: str
    role: str
    vendor: str
    # Main purpose first.
    purposes: tuple[Purpose, ...]
    # True: the vendor says robots.txt may not apply. False: the vendor says it follows robots.txt
    # or gives robots.txt as its control. None: the vendor does not say.
    may_ignore_robots: bool | None
    sources: tuple[str, ...]
    checked: str
    pattern: re.Pattern[str]
    aliases: tuple[str, ...] = ()
    robots_tokens: tuple[str, ...] = ()
    discovery_critical: bool = False
    live_fetcher: bool = False
    training_crawler: bool = False
    robots_applicable: bool = False
    log_track: bool = True


# Order matters for regex matching: more specific tokens precede generic ones.
CRAWLER_REGISTRY: tuple[CrawlerSpec, ...] = (
    CrawlerSpec(
        name="OAI-SearchBot",
        role="openai_search",
        vendor="openai",
        purposes=("search",),
        may_ignore_robots=False,
        sources=(OPENAI_BOTS,),
        checked="2026-12-29",
        pattern=re.compile(r"OAI-SearchBot", re.I),
        discovery_critical=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="OAI-AdsBot",
        role="openai_ads",
        vendor="openai",
        purposes=("ads",),
        may_ignore_robots=None,
        sources=(OPENAI_BOTS,),
        checked="2026-12-29",
        pattern=re.compile(r"OAI-AdsBot", re.I),
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="ChatGPT-User",
        role="openai_live_fetch",
        vendor="openai",
        purposes=("user-triggered",),
        may_ignore_robots=True,
        sources=(OPENAI_BOTS,),
        checked="2026-12-29",
        pattern=re.compile(r"ChatGPT-User", re.I),
        discovery_critical=True,
        live_fetcher=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="GPTBot",
        role="openai_training",
        vendor="openai",
        purposes=("training",),
        may_ignore_robots=False,
        sources=(OPENAI_BOTS,),
        checked="2026-12-29",
        pattern=re.compile(r"GPTBot", re.I),
        training_crawler=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Perplexity-User",
        role="perplexity_live_fetch",
        vendor="perplexity",
        purposes=("user-triggered",),
        may_ignore_robots=True,
        sources=(PERPLEXITY_BOTS,),
        checked="2026-12-29",
        pattern=re.compile(r"Perplexity-User", re.I),
        discovery_critical=True,
        live_fetcher=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="PerplexityBot",
        role="perplexity_search",
        vendor="perplexity",
        purposes=("search",),
        may_ignore_robots=False,
        sources=(PERPLEXITY_BOTS,),
        checked="2026-12-29",
        pattern=re.compile(r"PerplexityBot", re.I),
        discovery_critical=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Claude-SearchBot",
        role="anthropic_search",
        vendor="anthropic",
        purposes=("search",),
        may_ignore_robots=False,
        sources=(ANTHROPIC_BOTS,),
        checked="2026-12-29",
        pattern=re.compile(r"Claude-SearchBot", re.I),
        discovery_critical=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Claude-User",
        role="anthropic_live_fetch",
        vendor="anthropic",
        purposes=("user-triggered",),
        may_ignore_robots=False,
        sources=(ANTHROPIC_BOTS,),
        checked="2026-12-29",
        pattern=re.compile(r"Claude-User", re.I),
        discovery_critical=True,
        live_fetcher=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Claude-Code",
        role="anthropic_coding_agent",
        vendor="anthropic",
        purposes=("unknown",),
        may_ignore_robots=None,
        sources=(),
        checked="2026-12-29",
        pattern=re.compile(r"Claude-Code|ClaudeCode", re.I),
        aliases=("ClaudeCode",),
        discovery_critical=True,
        live_fetcher=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Claude-Agent",
        role="anthropic_agent",
        vendor="anthropic",
        purposes=("user-triggered",),
        may_ignore_robots=None,
        sources=(ANTHROPIC_BROWSER,),
        checked="2026-12-29",
        pattern=re.compile(r"Claude-Agent", re.I),
        discovery_critical=True,
        live_fetcher=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="ClaudeBot",
        role="anthropic_crawler",
        vendor="anthropic",
        purposes=("training",),
        may_ignore_robots=False,
        sources=(ANTHROPIC_BOTS,),
        checked="2026-12-29",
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
        vendor="google",
        purposes=("user-triggered",),
        may_ignore_robots=True,
        sources=(GOOGLE_USER,),
        checked="2026-12-29",
        pattern=re.compile(r"Google-GeminiNotebook", re.I),
        aliases=("Google-NotebookLM",),
        discovery_critical=True,
        live_fetcher=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Google-NotebookLM",
        role="google_notebooklm",
        vendor="google",
        purposes=("user-triggered",),
        may_ignore_robots=True,
        sources=(GOOGLE_USER,),
        checked="2026-12-29",
        pattern=re.compile(r"Google-NotebookLM", re.I),
        aliases=("Google-GeminiNotebook",),
        discovery_critical=True,
        live_fetcher=True,
    ),
    CrawlerSpec(
        name="Google-CloudVertexBot",
        role="google_vertex_ai",
        vendor="google",
        purposes=("other",),
        may_ignore_robots=False,
        sources=(GOOGLE_COMMON,),
        checked="2026-12-29",
        pattern=re.compile(r"Google-CloudVertexBot", re.I),
    ),
    CrawlerSpec(
        name="Google-Extended",
        role="google_ai",
        vendor="google",
        purposes=("control-token",),
        may_ignore_robots=False,
        sources=(GOOGLE_COMMON, GOOGLE_EXTENDED),
        checked="2026-12-29",
        pattern=re.compile(r"Google-Extended", re.I),
        training_crawler=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="GoogleOther",
        role="google_other",
        vendor="google",
        purposes=("other",),
        may_ignore_robots=False,
        sources=(GOOGLE_COMMON,),
        checked="2026-12-29",
        pattern=re.compile(r"GoogleOther", re.I),
    ),
    CrawlerSpec(
        name="Googlebot",
        role="google_search",
        vendor="google",
        purposes=("search",),
        may_ignore_robots=False,
        sources=(GOOGLE_COMMON,),
        checked="2026-12-29",
        pattern=re.compile(r"Googlebot", re.I),
        discovery_critical=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Bingbot",
        role="bing_search",
        vendor="microsoft",
        purposes=("search",),
        may_ignore_robots=False,
        sources=(BING_PREFERENCES,),
        checked="2026-12-29",
        pattern=re.compile(r"bingbot", re.I),
        discovery_critical=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="MSNBot",
        role="bing_legacy_search",
        vendor="microsoft",
        purposes=("unknown",),
        may_ignore_robots=None,
        sources=(),
        checked="2026-12-29",
        pattern=re.compile(r"msnbot", re.I),
    ),
    CrawlerSpec(
        name="Applebot-Extended",
        role="apple_ai",
        vendor="apple",
        purposes=("control-token",),
        may_ignore_robots=False,
        sources=(APPLE_BOTS,),
        checked="2026-12-29",
        pattern=re.compile(r"Applebot-Extended", re.I),
        training_crawler=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Applebot",
        role="apple_search",
        vendor="apple",
        purposes=("search", "training"),
        may_ignore_robots=False,
        sources=(APPLE_BOTS,),
        checked="2026-12-29",
        pattern=re.compile(r"Applebot(?!-Extended)", re.I),
        discovery_critical=True,
    ),
    CrawlerSpec(
        name="GrokAgent",
        role="xai_live_fetch",
        vendor="xai",
        purposes=("unknown",),
        may_ignore_robots=None,
        sources=(),
        checked="2026-12-29",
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
        vendor="xai",
        purposes=("unknown",),
        may_ignore_robots=None,
        sources=(),
        checked="2026-12-29",
        pattern=re.compile(r"GrokBot", re.I),
        discovery_critical=True,
    ),
    CrawlerSpec(
        name="Meta-ExternalFetcher",
        role="meta_live_fetch",
        vendor="meta",
        purposes=("user-triggered",),
        may_ignore_robots=True,
        sources=(META_BOTS,),
        checked="2026-12-29",
        pattern=re.compile(r"Meta-ExternalFetcher", re.I),
        discovery_critical=True,
        live_fetcher=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Meta-ExternalAgent",
        role="meta_ai",
        vendor="meta",
        purposes=("training", "other"),
        may_ignore_robots=False,
        sources=(META_BOTS,),
        checked="2026-12-29",
        pattern=re.compile(r"Meta-ExternalAgent", re.I),
        training_crawler=True,
    ),
    CrawlerSpec(
        name="YouBot",
        role="you_search",
        vendor="you.com",
        purposes=("search",),
        may_ignore_robots=False,
        sources=("https://you.com/docs/youbot",),
        checked="2026-12-29",
        pattern=re.compile(r"YouBot", re.I),
        discovery_critical=True,
    ),
    CrawlerSpec(
        name="DuckAssistBot",
        role="duckduckgo_ai",
        vendor="duckduckgo",
        purposes=("search",),
        may_ignore_robots=False,
        sources=("https://duckduckgo.com/duckduckgo-help-pages/results/duckassistbot",),
        checked="2026-12-29",
        pattern=re.compile(r"DuckAssistBot", re.I),
        discovery_critical=True,
        live_fetcher=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Amzn-SearchBot",
        role="amazon_search",
        vendor="amazon",
        purposes=("search",),
        may_ignore_robots=False,
        sources=(AMAZON_BOTS,),
        checked="2026-12-29",
        pattern=re.compile(r"Amzn-SearchBot", re.I),
        discovery_critical=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Amzn-User",
        role="amazon_live_fetch",
        vendor="amazon",
        purposes=("user-triggered",),
        may_ignore_robots=True,
        sources=(AMAZON_BOTS,),
        checked="2026-12-29",
        pattern=re.compile(r"Amzn-User", re.I),
        discovery_critical=True,
        live_fetcher=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Amazonbot",
        role="amazon_ai",
        vendor="amazon",
        purposes=("other", "training"),
        may_ignore_robots=False,
        sources=(AMAZON_BOTS,),
        checked="2026-12-29",
        pattern=re.compile(r"Amazonbot", re.I),
        training_crawler=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="DeepSeek",
        role="deepseek_ai",
        vendor="deepseek",
        purposes=("unknown",),
        may_ignore_robots=None,
        sources=(),
        checked="2026-12-29",
        pattern=re.compile(r"DeepSeek", re.I),
    ),
    CrawlerSpec(
        name="ExaSearchBot",
        role="exa_search",
        vendor="exa",
        purposes=("search",),
        may_ignore_robots=False,
        sources=("https://exa.ai/docs/admin/crawlers",),
        checked="2026-12-29",
        pattern=re.compile(r"ExaSearchBot", re.I),
        discovery_critical=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="ShapBot",
        role="shap_ai",
        vendor="parallel",
        purposes=("search",),
        may_ignore_robots=False,
        sources=("https://parallel.ai/parallel-web-systems-bots",),
        checked="2026-12-29",
        pattern=re.compile(r"ShapBot", re.I),
    ),
    CrawlerSpec(
        name="Bytespider",
        role="bytedance",
        vendor="bytedance",
        purposes=("unknown",),
        may_ignore_robots=None,
        sources=(),
        checked="2026-12-29",
        pattern=re.compile(r"Bytespider", re.I),
        training_crawler=True,
    ),
    CrawlerSpec(
        name="CCBot",
        role="common_crawl",
        vendor="common crawl",
        purposes=("dataset",),
        may_ignore_robots=False,
        sources=("https://commoncrawl.org/ccbot",),
        checked="2026-12-29",
        pattern=re.compile(r"CCBot", re.I),
        training_crawler=True,
        robots_applicable=True,
    ),
    CrawlerSpec(
        name="Twitterbot",
        role="social_search",
        vendor="x",
        purposes=("unknown",),
        may_ignore_robots=None,
        sources=(),
        checked="2026-12-29",
        pattern=re.compile(r"Twitterbot", re.I),
        robots_applicable=True,
        log_track=False,
    ),
    # A shared robots.txt token, not a crawler. Microsoft starts honoring it on 2027-02-01, Google
    # aims for 2027 and Anthropic is rolling it out, so whether a given vendor follows it is open.
    CrawlerSpec(
        name=SHARED_TRAINING_TOKEN,
        role="shared_training_token",
        vendor="shared",
        purposes=("control-token",),
        may_ignore_robots=None,
        sources=(BING_PREFERENCES, GOOGLE_TRAINING, ANTHROPIC_BOTS),
        checked="2026-12-29",
        pattern=re.compile(re.escape(SHARED_TRAINING_TOKEN), re.I),
        log_track=False,
    ),
)

BOT_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = tuple(
    (spec.name, spec.role, spec.pattern) for spec in CRAWLER_REGISTRY if spec.log_track
)

DISCOVERY_CRITICAL_BOTS: set[str] = {
    spec.name for spec in CRAWLER_REGISTRY if spec.discovery_critical
}

LIVE_FETCHER_BOTS: set[str] = {
    spec.name for spec in CRAWLER_REGISTRY if spec.live_fetcher
}

TRAINING_BOTS: set[str] = {
    spec.name for spec in CRAWLER_REGISTRY if spec.training_crawler
}

ROBOTS_AI_CRAWLERS: tuple[str, ...] = tuple(
    token
    for spec in CRAWLER_REGISTRY
    if spec.robots_applicable
    for token in (spec.robots_tokens or (spec.name,))
)

# Lower-case robots.txt token to its entry. An entry's own name wins over another entry's alias.
CRAWLER_BY_TOKEN: dict[str, CrawlerSpec] = {
    **{
        token.lower(): spec
        for spec in CRAWLER_REGISTRY
        for token in (*spec.aliases, *spec.robots_tokens)
    },
    **{spec.name.lower(): spec for spec in CRAWLER_REGISTRY},
}

# The tokens each report covers, in its output order. Every token must have an entry above.
LINT_POLICY_TOKENS: tuple[str, ...] = (
    "Googlebot",
    "Google-Extended",
    "OAI-SearchBot",
    "GPTBot",
    "ChatGPT-User",
    "PerplexityBot",
    "ClaudeBot",
    "Claude-SearchBot",
    "Claude-User",
    "Perplexity-User",
    "GrokAgent",
    "xAI-Bot",
    "Bingbot",
)

SCAFFOLD_TOKENS: tuple[str, ...] = (
    "OAI-SearchBot",
    "ChatGPT-User",
    "GPTBot",
    "PerplexityBot",
    "Perplexity-User",
    "Claude-SearchBot",
    "Claude-User",
    "ClaudeBot",
    "Google-Extended",
    "GrokAgent",
    "xAI-Bot",
)

SITE_VERIFY_TOKENS: tuple[str, ...] = (
    "GPTBot",
    "OAI-SearchBot",
    "OAI-AdsBot",
    "ChatGPT-User",
    "ClaudeBot",
    "Claude-SearchBot",
    "Claude-User",
    "Claude-Code",
    "Claude-Agent",
    "PerplexityBot",
    "Perplexity-User",
    "Google-GeminiNotebook",
    "Google-Extended",
    "Bingbot",
    "Applebot-Extended",
    "Meta-ExternalFetcher",
    "DuckAssistBot",
    "Amzn-SearchBot",
    "Amzn-User",
    "xAI-Bot",
    "GrokAgent",
    "Twitterbot",
    SHARED_TRAINING_TOKEN,
)
