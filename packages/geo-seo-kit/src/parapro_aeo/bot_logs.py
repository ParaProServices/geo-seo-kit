"""Server-log AI crawler and live retrieval bot analyzer (catches non-JS hits and silent blocks)."""

import csv
import io
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlsplit

from .common import emit, md, read_text, report_options, require

# Order matters: more specific tokens precede generic ones.
BOT_PATTERNS = (
    ("OAI-SearchBot", "openai_search", re.compile(r"OAI-SearchBot", re.I)),
    ("ChatGPT-User", "openai_live_fetch", re.compile(r"ChatGPT-User", re.I)),
    ("GPTBot", "openai_training", re.compile(r"GPTBot", re.I)),
    ("Perplexity-User", "perplexity_live_fetch", re.compile(r"Perplexity-User", re.I)),
    ("PerplexityBot", "perplexity_search", re.compile(r"PerplexityBot", re.I)),
    ("Claude-SearchBot", "anthropic_search", re.compile(r"Claude-SearchBot", re.I)),
    ("Claude-User", "anthropic_live_fetch", re.compile(r"Claude-User", re.I)),
    ("ClaudeBot", "anthropic_crawler", re.compile(r"ClaudeBot|anthropic-ai", re.I)),
    ("Google-Extended", "google_ai", re.compile(r"Google-Extended", re.I)),
    ("Googlebot", "google_search", re.compile(r"Googlebot", re.I)),
    ("Bingbot", "bing_search", re.compile(r"bingbot", re.I)),
    ("Applebot-Extended", "apple_ai", re.compile(r"Applebot-Extended", re.I)),
    ("GrokAgent", "xai_live_fetch", re.compile(r"GrokAgent|xAI-Bot", re.I)),
    ("Meta-ExternalAgent", "meta_ai", re.compile(r"Meta-ExternalAgent", re.I)),
    ("Bytespider", "bytedance", re.compile(r"Bytespider", re.I)),
    ("CCBot", "common_crawl", re.compile(r"CCBot", re.I)),
)

# Bots whose accidental 403/429 blocks harm AI/search discovery.
DISCOVERY_CRITICAL_BOTS = {
    "OAI-SearchBot",
    "ChatGPT-User",
    "PerplexityBot",
    "Perplexity-User",
    "Claude-SearchBot",
    "Claude-User",
    "ClaudeBot",
    "Googlebot",
    "Bingbot",
    "GrokAgent",
}

COMBINED_LOG_RE = re.compile(
    r'"(?P<method>[A-Z]+)\s+(?P<path>\S+)\s+HTTP/[^"]+"\s+(?P<status>\d{3})\s+\S+\s+"[^"]*"\s+"(?P<ua>[^"]*)"'
)
BLOCK_STATUSES = {401, 403, 429, 451}


def identify_bot(user_agent):
    ua = str(user_agent or "")
    for name, role, pattern in BOT_PATTERNS:
        if pattern.search(ua):
            return name, role
    return None, None


def _normalize_path(raw_path):
    if not raw_path:
        return "/"
    parsed = urlsplit(str(raw_path))
    return parsed.path or "/"


def _parse_line(line):
    stripped = line.strip()
    if not stripped:
        return None
    if stripped.startswith("{"):
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            return None
        if not isinstance(obj, dict):
            return None
        ua = (
            obj.get("user_agent")
            or obj.get("userAgent")
            or obj.get("requestUserAgent")
            or (obj.get("proxy") or {}).get("userAgent")
            or (obj.get("headers") or {}).get("user-agent")
            or ""
        )
        status_raw = (
            obj.get("status")
            or obj.get("statusCode")
            or obj.get("responseStatusCode")
            or (obj.get("proxy") or {}).get("statusCode")
            or 0
        )
        path_raw = (
            obj.get("path")
            or obj.get("requestPath")
            or obj.get("url")
            or (obj.get("proxy") or {}).get("path")
            or "/"
        )
        try:
            status = int(status_raw)
        except (TypeError, ValueError):
            status = 0
        return _normalize_path(path_raw), status, str(ua)

    m = COMBINED_LOG_RE.search(stripped)
    if not m:
        return None
    return _normalize_path(m.group("path")), int(m.group("status")), m.group("ua")


def analyze_bot_logs(lines, *, top_paths=10):
    """Analyze Combined or JSONL server logs for AI crawler/live-retrieval traffic and silent blocks."""
    require(isinstance(top_paths, int) and top_paths > 0, "top_paths must be positive")
    total_lines = 0
    parsed_lines = 0
    bot_hits = 0

    stats = defaultdict(
        lambda: {
            "role": "",
            "hits": 0,
            "s2xx": 0,
            "s3xx": 0,
            "s4xx": 0,
            "s5xx": 0,
            "blocked": 0,
            "paths": Counter(),
        }
    )
    global_paths = Counter()
    hallucinated_404s = Counter()

    for line in lines:
        if not str(line).strip():
            continue
        total_lines += 1
        parsed = _parse_line(str(line))
        if parsed is None:
            continue
        parsed_lines += 1
        path, status, ua = parsed
        bot, role = identify_bot(ua)
        if not bot:
            continue
        bot_hits += 1
        entry = stats[bot]
        entry["role"] = role
        entry["hits"] += 1
        if 200 <= status < 300:
            entry["s2xx"] += 1
        elif 300 <= status < 400:
            entry["s3xx"] += 1
        elif 400 <= status < 500:
            entry["s4xx"] += 1
        elif 500 <= status < 600:
            entry["s5xx"] += 1
        if status == 404:
            hallucinated_404s[path] += 1
        if status in BLOCK_STATUSES:
            entry["blocked"] += 1
        entry["paths"][path] += 1
        global_paths[path] += 1

    bots_out = []
    silent_blocks = []
    for bot in sorted(stats, key=lambda b: (-stats[b]["hits"], b)):
        e = stats[bot]
        blocked_pct = round(100.0 * e["blocked"] / e["hits"], 1) if e["hits"] else 0.0
        row = {
            "bot": bot,
            "role": e["role"],
            "hits": e["hits"],
            "status_2xx": e["s2xx"],
            "status_3xx": e["s3xx"],
            "status_4xx": e["s4xx"],
            "status_5xx": e["s5xx"],
            "blocked_hits": e["blocked"],
            "blocked_rate_pct": blocked_pct,
            "top_paths": [
                {"path": p, "hits": c}
                for p, c in sorted(e["paths"].items(), key=lambda kv: (-kv[1], kv[0]))[:top_paths]
            ],
        }
        bots_out.append(row)
        if bot in DISCOVERY_CRITICAL_BOTS and e["blocked"] > 0:
            silent_blocks.append(
                {
                    "bot": bot,
                    "role": e["role"],
                    "blocked_hits": e["blocked"],
                    "blocked_rate_pct": blocked_pct,
                    "severity": "error" if blocked_pct >= 25.0 else "warning",
                }
            )

    return {
        "total_lines": total_lines,
        "parsed_lines": parsed_lines,
        "ai_search_bot_hits": bot_hits,
        "bots": bots_out,
        "silent_block_alerts": silent_blocks,
        "hallucinated_404_paths": [
            {"path": p, "hits": c}
            for p, c in sorted(hallucinated_404s.items(), key=lambda kv: (-kv[1], kv[0]))[:top_paths]
        ],
        "top_crawled_paths": [
            {"path": p, "hits": c}
            for p, c in sorted(global_paths.items(), key=lambda kv: (-kv[1], kv[0]))[:top_paths]
        ],
    }


def _render_md(report):
    lines = [
        "# Server-Log AI & Search Bot Analysis",
        "",
        f"- Parsed lines: {report['parsed_lines']} / {report['total_lines']}",
        f"- Matched AI/search bot hits: {report['ai_search_bot_hits']}",
        f"- Silent block alerts: {len(report['silent_block_alerts'])}",
        "",
        "| Bot | Role | Hits | 2xx | 3xx | 4xx | 5xx | Blocked (401/403/429/451) |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for b in report["bots"]:
        lines.append(
            f"| {md(b['bot'])} | {md(b['role'])} | {b['hits']} | {b['status_2xx']} | "
            f"{b['status_3xx']} | {b['status_4xx']} | {b['status_5xx']} | "
            f"{b['blocked_hits']} ({b['blocked_rate_pct']}%) |"
        )
    if report["silent_block_alerts"]:
        lines.extend(["", "## Silent Block Alerts", ""])
        for alert in report["silent_block_alerts"]:
            lines.append(
                f"- **{md(alert['severity'].upper())}** {md(alert['bot'])} ({md(alert['role'])}): "
                f"{alert['blocked_hits']} blocked hits ({alert['blocked_rate_pct']}%)"
            )
    return "\n".join(lines) + "\n"


def _render_csv(report):
    buf = io.StringIO(newline="")
    fields = [
        "bot",
        "role",
        "hits",
        "status_2xx",
        "status_3xx",
        "status_4xx",
        "status_5xx",
        "blocked_hits",
        "blocked_rate_pct",
    ]
    writer = csv.DictWriter(buf, fieldnames=fields)
    writer.writeheader()
    for b in report["bots"]:
        writer.writerow({k: b[k] for k in fields})
    return buf.getvalue()


def configure(parser):
    parser.add_argument("log_path", type=Path, help="Combined access log or JSONL/Vercel server log")
    parser.add_argument("--top-paths", type=int, default=10, help="Top paths per bot (default: 10)")
    parser.add_argument(
        "--fail-on-block",
        action="store_true",
        help="Exit 1 if any discovery-critical AI or search bot received 401/403/429/451 responses",
    )
    report_options(parser, csv=True)


def run(args):
    lines = read_text(args.log_path).splitlines()
    report = analyze_bot_logs(lines, top_paths=args.top_paths)
    emit(args, report, _render_md(report), _render_csv(report), inputs=(args.log_path,))
    return 1 if args.fail_on_block and report["silent_block_alerts"] else 0
