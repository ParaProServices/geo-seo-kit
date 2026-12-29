"""Console and module entry points."""

import argparse
import csv
import importlib.resources
import re
import sys
from pathlib import Path

from . import (
    __version__,
    backlink_gap,
    bing_ai,
    cohort_retention,
    content_decay,
    credibility_audit,
    cro_audit,
    ctr_audit,
    pre_commit,
    report_dashboard,
    snippet_telemetry,
    accuracy,
    attribution,
    bot_logs,
    brand_audit,
    buyer_panel,
    ci_gate,
    cited_urls,
    claim_trace,
    claims,
    cwv,
    exa_search,
    fanout,
    freshness,
    freshness_integrity,
    gsc,
    gsc_delta,
    gsc_genai,
    gsc_scoreboard,
    history,
    join_gsc,
    link_graph,
    lint,
    md_parity,
    nextjs_scaffold,
    prioritize,
    profiles_audit,
    render_audit,
    schema_audit,
    semantic_audit,
    sov,
    template_uniqueness,
    tracker,
    watch,
)
from .budget_guard import BudgetExceededError
from .common import (
    ConcurrentModificationError,
    DeadlineExceededError,
    LockAcquisitionError,
    check_output_parents,
    is_linked,
    publish,
    require,
)


def _configure_examples(parser):
    parser.add_argument(
        "directory",
        type=Path,
        help="Destination directory for the bundled offline example files",
    )


def _run_examples(args):
    dest = args.directory
    require(not is_linked(dest), f"Refusing linked destination: {dest}")
    if dest.exists():
        require(dest.is_dir(), f"Destination is not a directory: {dest}")
    root = importlib.resources.files("parapro_aeo") / "examples"
    files = {}

    def collect(node, target_dir):
        for entry in sorted(node.iterdir(), key=lambda item: item.name):
            out = target_dir / entry.name
            if entry.is_dir():
                collect(entry, out)
            elif entry.is_file():
                check_output_parents(dest, out)
                require(not out.exists(), f"Example file already exists: {out}")
                files[out] = entry.read_text(encoding="utf-8")

    collect(root, dest)
    for out in files:
        out.parent.mkdir(parents=True, exist_ok=True)
    publish(files)
    print(f"Copied {len(files)} example files to {dest.resolve()}")
    return 0


class _ExamplesCommand:
    configure = staticmethod(_configure_examples)
    run = staticmethod(_run_examples)


COMMANDS = {
    "lint": (lint, "Audit static HTML, metadata and extractable answers"),
    "claims": (claims, "Check brand identity, availability and claims"),
    "tracker": (tracker, "Manage a local weekly citation ledger"),
    "sov": (sov, "Compare weekly share of voice by brand and engine"),
    "accuracy": (accuracy, "Score saved answers against reviewed rules and URLs"),
    "freshness": (freshness, "Compare source digests against a saved ledger"),
    "cwv": (cwv, "Check local Lighthouse reports against mobile lab budgets"),
    "brand-audit": (
        brand_audit,
        "Generate 5-part brand prompts and score multi-run LLM consensus and drift",
    ),
    "buyer-panel": (
        buyer_panel,
        "Validate dual-cohort buyer panels, render paste packs, score loss taxonomy, and diff reruns",
    ),
    "gsc": (
        gsc,
        "Mine conversational/question GSC queries and archive snapshots beyond 16 months",
    ),
    "bot-logs": (
        bot_logs,
        "Analyze server logs for non-JS AI crawlers and silent 403/429 blocks",
    ),
    "ci-gate": (
        ci_gate,
        "Evaluate JSON audit reports against CI severity limits and baseline regressions",
    ),
    "attribution": (
        attribution,
        "Join bot logs, AI brand citations, and PostHog/GA4 referrals into per-engine funnel metrics",
    ),
    "nextjs-scaffold": (
        nextjs_scaffold,
        "Generate Next.js App Router SEO/AEO/GEO templates (robots, sitemap, llms.txt, JSON-LD, AI telemetry)",
    ),
    "link-graph": (
        link_graph,
        "Compute internal link click depth, orphans, PageRank equity, and internal-link recommendations",
    ),
    "join-gsc": (
        join_gsc,
        "Join exported GSC query demand with AI brand-audit consensus to surface AI blindspots",
    ),
    "prioritize": (
        prioritize,
        "Rank audit findings, link-graph orphans, GSC blindspots, and brand drift into a Top-N action queue",
    ),
    "md-parity": (
        md_parity,
        "Audit HTML <-> Markdown parity, Accept: text/markdown negotiation, RFC 8288 Link, tokens, signals, and cookie bypass",
    ),
    "render-audit": (render_audit, "Check saved server HTML for hidden answers and pricing drift without JavaScript"),
    "schema-audit": (
        schema_audit,
        "Audit Schema.org JSON-LD syntax, required/recommended fields, @id graph integrity, and noindex leakage",
    ),
    "fanout": (
        fanout,
        "Analyze offline AI search query fan-out traces, pulled-vs-cited funnels, and brand visibility buckets",
    ),
    "freshness-integrity": (
        freshness_integrity,
        "Audit QRG Section 9.4 freshness integrity across sitemap <lastmod> and JSON-LD datePublished/dateModified",
    ),
    "gsc-delta": (
        gsc_delta,
        "Classify GSC Compare Pages click deltas (POSITION/DEMAND/CTR_AIO/GAIN/FLAT/MIXED) with Google rollout overlay and scope=generativeAi support",
    ),
    "scoreboard": (
        gsc_scoreboard,
        "Compute 4-track non-brand GSC scoreboard and Google scope=generativeAi share/trend with position-leak guard",
    ),
    "watch": (
        watch,
        "Run 14-day post-publish HTML/JSON-LD and overall/generativeAi GSC regression guardrail with 3-day lag awareness",
    ),
    "claim-trace": (
        claim_trace,
        "Check answers against canonical brand facts and trace wrong claims to cited pages",
    ),
    "dead-cited-urls": (
        cited_urls,
        "Audit AI-cited URLs on your domain for 404/410/5xx, 403/429 blocks, noindex, and canonical mismatches",
    ),
    "profiles": (
        profiles_audit,
        "Audit cross-directory entity descriptions for consistency, drift, and namesake confusion",
    ),
    "semantic-audit": (
        semantic_audit,
        "Offline semantic clustering, cannibalization, internal-link gap, 2D PCA, and passage fan-out/anaphora audit",
    ),
    "template-uniqueness": (
        template_uniqueness,
        "Find near-duplicate landing pages offline with MinHash and exact shingle Jaccard scores",
    ),
    "history": (
        history,
        "Record, trend, and export unified longitudinal AI/search visibility history beyond vendor retention windows",
    ),
    "report": (report_dashboard, "Build an offline HTML dashboard from JSON reports"),
    "ctr-audit": (ctr_audit, "Measure SERP click opportunities and snippet widths"),
    "cro-audit": (cro_audit, "Audit conversion readiness in static HTML"),
    "credibility": (credibility_audit, "Audit credibility and trust signals in static HTML"),
    "cohort": (cohort_retention, "Analyze conversion and retention by acquisition cohort"),
    "backlink-gap": (backlink_gap, "Analyze Bing Webmaster Tools competitor backlink-gap CSV exports"),
    "bing-ai": (bing_ai, "Summarize Bing Webmaster Tools AI Performance CSV exports"),
    "gsc-genai": (gsc_genai, "Analyze Search Console generative AI data and join citations with clicks"),
    "decay": (content_decay, "Measure content decay across archived GSC windows"),
    "snippet-telemetry": (snippet_telemetry, "Generate the consent-aware passage telemetry script"),
    "pre-commit": (pre_commit, "Check staged HTML and TSX files"),
    "exa-search": (
        exa_search,
        "Optional Exa web search (EXA_API_KEY + budget cap; search results, not AI answers)",
    ),
    "examples": (_ExamplesCommand, "Copy bundled offline examples into a directory"),
}


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="geo-seo",
        description="Audit answer visibility and the evidence behind it.",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name, (module, description) in COMMANDS.items():
        command = commands.add_parser(name, help=description, description=description)
        module.configure(command)
        command.set_defaults(handler=module.run)
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except (
        BudgetExceededError,
        ConcurrentModificationError,
        DeadlineExceededError,
        LockAcquisitionError,
        OSError,
        csv.Error,
        ValueError,
        KeyError,
        TypeError,
        RecursionError,
        re.error,
        OverflowError,
    ) as exc:
        print(f"geo-seo {args.command} error: {exc}", file=sys.stderr)
        return 2


def lint_main():
    return main(["lint", *sys.argv[1:]])


def claims_main():
    return main(["claims", *sys.argv[1:]])


def tracker_main():
    return main(["tracker", *sys.argv[1:]])


def freshness_main():
    return main(["freshness", *sys.argv[1:]])


def cwv_main():
    return main(["cwv", *sys.argv[1:]])
