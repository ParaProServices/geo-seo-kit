"""Measure a checkout, preferably a clean detached release tag."""

import argparse
import ast
import json
import platform
import subprocess
import tomllib
from collections import Counter, defaultdict
from pathlib import Path

SCOPE = ["packages", "scripts", "geo_seo_pre_commit.py"]
ADAPTERS = {"__init__", "__main__", "tools", "schemas"}


def run(repo, *args, codes=(0,)):
    proc = subprocess.run(args, cwd=repo, capture_output=True, encoding="utf-8")
    if proc.returncode not in codes or proc.stderr.strip():
        raise RuntimeError((args, proc.returncode, proc.stderr, proc.stdout))
    return proc.stdout.strip()


def is_test(path):
    return (
        "tests" in path.parts
        or path.name.startswith("test_")
        or path.name.endswith("_test.py")
    )


def definitions(tree):
    for node in tree.body:
        if isinstance(node, ast.If):
            yield from definitions(node)
            yield from definitions(ast.Module(body=node.orelse, type_ignores=[]))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node.name, "function", node
        elif isinstance(node, ast.ClassDef):
            yield node.name, "class", node
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                for name in ast.walk(target):
                    if isinstance(name, ast.Name) and isinstance(name.ctx, ast.Store):
                        yield name.id, "binding", node


def inventory(repo, files, package):
    result = defaultdict(list)
    for path in files:
        if package not in path.parts or is_test(path):
            continue
        module = ".".join(path.with_suffix("").parts[path.parts.index(package) :])
        for name, kind, node in definitions(ast.parse((repo / path).read_bytes())):
            role = (
                "adapter"
                if package.endswith("_mcp") and path.stem in ADAPTERS
                else "domain"
            )
            if path.stem == "tools" and name in {"lint_url", "check_source_freshness"}:
                role = "domain"
            result[name].append(
                dict(
                    symbol=f"{module}.{name}",
                    kind=kind,
                    role=role,
                    line=node.lineno,
                    loc=node.end_lineno - node.lineno + 1,
                )
            )
    return result


def measure(repo):
    files = sorted(
        Path(f)
        for f in run(
            repo,
            "git",
            "ls-files",
            "--cached",
            "--others",
            "--exclude-standard",
            "--",
            *SCOPE,
        ).splitlines()
        if f.endswith(".py") and (repo / f).is_file()
    )
    loc = defaultdict(Counter)
    for path in files:
        lines = (repo / path).read_text(encoding="utf-8").splitlines()
        key = path.parts[1] if path.parts[0] == "packages" else path.parts[0]
        for group in (key, "total"):
            prefix = "test" if is_test(path) else "source"
            loc[group][prefix + "_files"] += 1
            loc[group][prefix + "_lines"] += len(lines)
            loc[group][prefix + "_nonblank_noncomment"] += sum(
                bool(s.strip()) and not s.lstrip().startswith("#") for s in lines
            )
    prod = [path.as_posix() for path in files if not is_test(path)]
    violations = json.loads(
        run(
            repo,
            "ruff",
            "check",
            "--select",
            "C901",
            "--config",
            "lint.mccabe.max-complexity=35",
            "--output-format=json",
            *SCOPE,
            codes=(0, 1),
        )
    )
    complexity = [
        dict(
            file=Path(v["filename"]).relative_to(repo).as_posix(),
            line=v["location"]["row"],
            message=v["message"],
        )
        for v in violations
    ]
    candidates = run(repo, "vulture", *prod, "--min-confidence", "60", codes=(0, 3))
    kit, mcp = [inventory(repo, files, p) for p in ("parapro_aeo", "parapro_aeo_mcp")]
    shared = sorted(kit.keys() & mcp.keys())
    shared_functions = [
        name
        for name in shared
        if all(
            any(x["kind"] == "function" for x in table[name]) for table in (kit, mcp)
        )
    ]
    unique = [d for name, rows in mcp.items() if name not in kit for d in rows]
    return dict(
        commit=run(repo, "git", "rev-parse", "HEAD"),
        python=platform.python_version(),
        ruff=run(repo, "ruff", "--version"),
        vulture=run(repo, "vulture", "--version"),
        loc=loc,
        c901=complexity,
        production_files=prod,
        vulture_60=candidates.replace(chr(92), "/").splitlines(),
        shared_functions=shared_functions,
        shared={k: dict(kit=kit[k], mcp=mcp[k]) for k in shared},
        mcp_only_domain=[d for d in unique if d["role"] == "domain"],
        mcp_only_adapter=[d for d in unique if d["role"] == "adapter"],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    repo = args.repo.resolve()
    version = tomllib.loads(
        (repo / "packages/geo-seo-kit/pyproject.toml").read_text("utf-8")
    )["project"]["version"]
    report = measure(repo)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    path = args.out_dir / f"v100-baselines-v{version.replace('.', '')}.json"
    path.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(path, report["loc"]["total"])
    print({k: len(v) for k, v in report.items() if isinstance(v, (list, dict))})


if __name__ == "__main__":
    main()
