"""Gate on qualified release dispositions, adapter size and Kit isolation."""

import ast
import json
from pathlib import Path
import subprocess
import tempfile

from benchmark_v100_wheels import build, install
from measure_v100_baselines import definitions

ROOT = Path(__file__).resolve().parents[1]
KIT = ROOT / "packages/geo-seo-kit/src/parapro_aeo"
MCP = ROOT / "packages/geo-seo-mcp/src/parapro_aeo_mcp"
REEXPORTS = {
    "analysis",
    "audits",
    "freshness_integrity",
    "gsc_delta",
    "history",
    "parity_schema",
    "watch_scoreboard",
}
ALLOWED = REEXPORTS | {
    "__main__",
    "__init__",
    "schemas",
    "tools",
    "network",
    "semantic_audit",
}
# These pairs are protocol entry points, validation, and injected dependencies.
WIRING = {
    "__main__.main",
    "tools.string",
    "tools.validate",
    "network.fetch",
    "network.request",
    "network.follow",
    "network.read_body",
    "semantic_audit.audit_semantic_clusters",
    "semantic_audit._build_sparse_sim_matrix",
}


def reverse_import(node):
    names = []
    if isinstance(node, ast.Import):
        names = [item.name for item in node.names]
    elif isinstance(node, ast.ImportFrom):
        names = [node.module or "", *(item.name for item in node.names)]
    elif isinstance(node, ast.Call) and node.args:
        if getattr(node.func, "attr", getattr(node.func, "id", "")) in {
            "import_module",
            "__import__",
        }:
            names = [str(getattr(node.args[0], "value", ""))]
    return any("parapro_aeo_mcp" in name.split(".") for name in names)


def scan():
    kit_functions = set()
    symbols = set()
    errors = []
    for package in (KIT, MCP):
        for path in sorted(package.rglob("*.py")):
            tree = ast.parse(path.read_bytes(), filename=str(path))
            key = ".".join(path.relative_to(package).with_suffix("").parts)
            if package == MCP and key not in ALLOWED:
                errors.append(f"Unexpected adapter module {key}")
            if package == MCP and key in REEXPORTS:
                for node in tree.body:
                    if isinstance(node, ast.ImportFrom) and (
                        node.module or ""
                    ).startswith("parapro_aeo."):
                        continue
                    if not (
                        isinstance(node, ast.Expr)
                        and isinstance(node.value, ast.Constant)
                    ):
                        errors.append(f"Non-import in {key}:{node.lineno}")
            for name, kind, _ in definitions(tree):
                symbols.add(f"{package.name}.{key}.{name}")
                if kind == "function":
                    if package == KIT:
                        kit_functions.add(name)
                    elif name in kit_functions and f"{key}.{name}" not in WIRING:
                        errors.append(f"Duplicate domain function {key}.{name}")
            for node in ast.walk(tree):
                if package == KIT and reverse_import(node):
                    errors.append(f"Reverse import {key}:{node.lineno}")
                if package == MCP and isinstance(
                    node, (ast.FunctionDef, ast.AsyncFunctionDef)
                ):
                    start = min([node.lineno] + [d.lineno for d in node.decorator_list])
                    length = node.end_lineno - start + 1
                    if length > 40:
                        errors.append(f"{key}.{node.name} spans {length} lines")
    return symbols, errors


def dispositions(symbols, errors):
    report = json.loads((ROOT / "docs/v100-baselines-v070.json").read_bytes())
    expected = (
        report["mcp_only_domain"]
        + report["mcp_only_adapter"]
        + [entry for group in report["shared"].values() for entry in group["mcp"]]
    )
    table = (ROOT / "docs/v100-divergence-winner-table.md").read_text("utf-8")
    rows = {}
    for line in table.splitlines():
        if not line.startswith("| `parapro_aeo_mcp."):
            continue
        source, kind, alternatives, action, target = [
            v.strip().strip("`") for v in line.split("|")[1:-1]
        ]
        if source in rows or target not in symbols or not action:
            errors.append(f"Invalid disposition {source} -> {target}")
        rows[source] = (kind, alternatives, action, target)
    for entry in expected:
        key = f"{entry['symbol']}@{entry['line']}"
        kind, alternatives, action, target = rows.pop(key, ("", "", "", ""))
        if kind != entry["kind"] or (
            entry["role"] == "domain" and not target.startswith("parapro_aeo.")
        ):
            errors.append(f"Missing or invalid disposition for {key}")
        name = entry["symbol"].split(".")[-1]
        for other in report["shared"].get(name, {}).get("kit", []):
            if f"{other['symbol']}@{other['line']}" not in alternatives:
                errors.append(f"Missing Kit alternative for {key}")
    if rows:
        errors.append(f"Orphaned dispositions {list(rows)}")
    return len(expected)


def check_limits():
    # Keep the adapter out of the Kit-only interpreter used by cold_import.
    import sys
    from inspect import signature

    sys.path[:0] = [str(KIT.parent), str(MCP.parent)]
    from parapro_aeo import bot_logs, semantic_audit
    from parapro_aeo_mcp import semantic_audit as seam, tools

    def cap(tool, field, key):
        return tools.TOOLS[tool][1]["properties"][field][key]

    limits = {
        "Kit lines": (
            signature(bot_logs.analyze_bot_logs).parameters["max_lines"].default,
            50_000,
        ),
        "Kit pages": (
            signature(semantic_audit.run_semantic_audit)
            .parameters["max_pages"]
            .default,
            2_000,
        ),
        "MCP lines": (tools.MAX_LOG_LINES, 5_000),
        "MCP pages": (seam._MAX_PAGES, 500),
        "matrix seconds": (seam._SIM_MATRIX_BUDGET_SECONDS, 4.0),
        "HTML characters": (tools.MAX_HTML_CHARS, 1_000_000),
        "log schema": (
            cap("aeo_analyze_bot_logs", "lines", "maxItems"),
            tools.MAX_LOG_LINES,
        ),
        "page schema": (
            cap("aeo_audit_semantic_clusters", "pages", "maxItems"),
            seam._MAX_PAGES,
        ),
        "HTML schema": (
            cap("aeo_lint_html", "html", "maxLength"),
            tools.MAX_HTML_CHARS,
        ),
        "conversion pages": (
            cap("aeo_audit_conversion_readiness", "pages", "maxItems"),
            200,
        ),
    }
    for key, (actual, expected) in limits.items():
        if actual != expected:
            raise SystemExit(f"{key} changed from {expected} to {actual}")


def cold_import():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        python = install(root / "env", [build(ROOT, root, "geo-seo-kit")])
        subprocess.run(
            [
                python,
                "-I",
                "-c",
                """
import importlib.util, pkgutil, sys
from pathlib import Path
assert importlib.util.find_spec('parapro_aeo_mcp') is None
import parapro_aeo
assert Path(parapro_aeo.__file__).is_relative_to(sys.prefix)
for module in pkgutil.walk_packages(parapro_aeo.__path__, 'parapro_aeo.'):
    importlib.import_module(module.name)
assert 'parapro_aeo_mcp' not in sys.modules
""",
            ],
            check=True,
            cwd=root,
        )


if __name__ == "__main__":
    symbols, errors = scan()
    count = dispositions(symbols, errors)
    if errors:
        raise SystemExit("\n".join(errors))
    cold_import()
    check_limits()
    print(
        f"shared domain functions=0, >40 lines=0, dispositions={count}, reverse imports=0, Kit-only -I import passed, caps passed"
    )
