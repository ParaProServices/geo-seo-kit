"""Build a candidate and alternate isolated, installed release and candidate workers."""

import argparse
from contextlib import ExitStack
import gc
import hashlib
import json
from pathlib import Path
import platform
import random
import shutil
from statistics import median
import subprocess
import sys
import tempfile
from time import perf_counter

SEED = 20260601
WORKLOADS = ("kit_bot_logs_50000", "mcp_bot_logs_5000", "kit_semantic_audit_500_pages")


def logs():
    rng = random.Random(SEED)
    agents = [
        "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; OAI-SearchBot/1.0; +https://openai.com/searchbot",
        "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; ChatGPT-User/1.0; +https://openai.com/bot",
        "Mozilla/5.0 (compatible; PerplexityBot/1.0; +https://perplexity.ai/perplexitybot)",
        "Mozilla/5.0 (compatible; ClaudeBot/1.0; +https://anthropic.com)",
        "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
    ]
    for i in range(50_000):
        ua = rng.choice(agents)
        status = rng.choice([200, 200, 200, 200, 304, 403, 404, 429])
        path = f"/docs/topic-{rng.randrange(120)}"
        ip = f"203.0.113.{1 + i % 250}"
        if i % 2:
            yield json.dumps(
                dict(
                    ip=ip,
                    path=path,
                    status=status,
                    user_agent=ua,
                    accept="text/markdown, text/html;q=0.9" if i % 5 == 0 else "*/*",
                    timestamp_ms=1780000000000 + i * 150,
                ),
                separators=(",", ":"),
            )
        else:
            yield (
                f"{ip} - - [18/Dec/2026:12:{i // 60 % 60:02d}:{i % 60:02d} +0000] "
                f'"GET {path} HTTP/1.1" {status} 4096 "-" "{ua}"'
            )


def pages():
    rng = random.Random(SEED)
    topics = [
        "schema jsonld graph organization article breadcrumb faqpage validator canonical",
        "crawler robots sitemap googlebot claudebot perplexitybot cloudflare headers vary",
        "markdown negotiation accept tokens content parity headings ssr extractability",
        "analytics gsc impressions clicks delta attribution scoreboard visibility cohort",
        "semantics clustering cannibalization bm25 tfidf passage anaphora fanout outlier",
    ]
    for i in range(500):
        topic, *words = topics[i % len(topics)].split()
        sample = [rng.choice(words) for _ in range(28)]
        title = f"{topic.title()} Guide {i}"
        text = (
            f"# {title}\n\n## Overview of {topic} architecture {i % 10}\n\n"
            f"The {topic} module {i} handles {' '.join(sample[:14])} for deterministic audits. "
            f"Engineers verify {topic} outputs using {' '.join(sample[14:])} across production pages.\n\n"
            f"## Implementation details {i % 7}\n\n"
            f"{'It' if i % 5 == 0 else f'The {topic} guide'} improves coverage for {words[i % 8]} "
            f"and links to related topic cluster {i % 15}.\n"
        )
        base = f"https://example.com/{topic}/page-"
        yield dict(
            url=base + str(i),
            title=f"{title} | Example",
            category=topic,
            text=text,
            links=[base + str((i + j) % 500) for j in (1, 2)],
        )


def worker():
    from parapro_aeo import bot_logs, semantic_audit
    from parapro_aeo_mcp import tools

    for module in (bot_logs, semantic_audit, tools):
        if (
            not Path(module.__file__)
            .resolve()
            .is_relative_to(Path(sys.prefix).resolve())
        ):
            raise RuntimeError(f"Wrong module origin: {module.__file__}")
    lines = list(logs())
    small = lines[:5000]
    corpus = list(pages())
    calls = (
        lambda: bot_logs.analyze_bot_logs(lines),
        lambda: tools.call("aeo_analyze_bot_logs", {"lines": small}),
        lambda: semantic_audit.run_semantic_audit(corpus),
    )
    for request in sys.stdin:
        key = request.strip()
        if key == "stop":
            return
        fn = calls[WORKLOADS.index(key)]
        gc.collect()
        start = perf_counter()
        result = fn()
        elapsed = perf_counter() - start
        payload = json.dumps(
            result, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
        Path(key).write_bytes(payload)
        print(elapsed, flush=True)


def build(repo, root, slug):
    source = root / slug
    shutil.copytree(
        repo / "packages" / slug,
        source,
        ignore=shutil.ignore_patterns(
            "build", "dist", "*.egg-info", "__pycache__", ".venv"
        ),
    )
    dest = source / "dist"
    subprocess.run(
        ["uv", "build", "--wheel", "--quiet", "--out-dir", dest, source], check=True
    )
    (wheel,) = dest.glob("*.whl")
    return wheel


def install(folder, wheels):
    subprocess.run(
        ["uv", "venv", "--quiet", "--python", sys.executable, folder], check=True
    )
    python = folder / (
        "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
    )
    subprocess.run(
        [
            "uv",
            "pip",
            "install",
            "--quiet",
            "--python",
            python,
            "--no-deps",
            "--no-index",
            *wheels,
        ],
        check=True,
    )
    return python


def benchmark(args, root):
    release = [
        args.baseline_dir / f"{name}-0.7.0-py3-none-any.whl"
        for name in ("geo_seo_kit", "geo_seo_kit_mcp")
    ]
    if args.candidate_dir is None:
        candidate = [
            build(args.repo, root, slug) for slug in ("geo-seo-kit", "geo-seo-mcp")
        ]
    else:
        candidate = []
        for name in ("geo_seo_kit", "geo_seo_kit_mcp"):
            wheel, = args.candidate_dir.glob(f"{name}-*-py3-none-any.whl")
            candidate.append(wheel.resolve())
    for wheel in (*release, *candidate):
        print(wheel.name, hashlib.sha256(wheel.read_bytes()).hexdigest(), flush=True)
    with ExitStack() as stack:
        workers = []
        for i, wheels in enumerate((release, candidate)):
            folder = root / str(i)
            python = install(folder, wheels)
            proc = stack.enter_context(
                subprocess.Popen(
                    [python, "-I", Path(__file__).resolve(), "--worker"],
                    cwd=folder,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    text=True,
                )
            )
            workers.append(proc)
        ratios = {}
        for key in WORKLOADS:
            samples = [[], []]
            reference = None
            for pair in range(6):
                for i in (0, 1) if pair % 2 == 0 else (1, 0):
                    proc = workers[i]
                    print(key, file=proc.stdin, flush=True)
                    elapsed = float(proc.stdout.readline())
                    output = (root / str(i) / key).read_bytes()
                    if reference is None:
                        reference = output
                    if output != reference:
                        raise RuntimeError(
                            f"JSON drift in {key}, pair {pair}, worker {i}"
                        )
                    if pair:
                        samples[i].append(elapsed)
            before, after = map(median, samples)
            ratios[key] = before / after
            print(
                json.dumps(
                    dict(
                        workload=key,
                        baseline=samples[0],
                        candidate=samples[1],
                        median_ratio=before / after,
                        paired_median=median(x / y for x, y in zip(*samples)),
                        sha256=hashlib.sha256(reference).hexdigest(),
                    )
                ),
                flush=True,
            )
        for proc in workers:
            print("stop", file=proc.stdin, flush=True)
            if proc.wait():
                raise RuntimeError("worker failed")
    if ratios[WORKLOADS[0]] < 1.25:
        raise SystemExit("Kit bot log speedup below 1.25x")


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]:
        worker()
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument(
            "--repo", type=Path, default=Path(__file__).resolve().parents[1]
        )
        parser.add_argument("--baseline-dir", type=Path, required=True)
        parser.add_argument("--candidate-dir", type=Path, help="Use prebuilt Kit and MCP wheels")
        with tempfile.TemporaryDirectory() as tmp:
            print(platform.python_version(), SEED, flush=True)
            benchmark(parser.parse_args(), Path(tmp))
