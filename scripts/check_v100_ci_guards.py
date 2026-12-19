"""Enforce the repository complexity ceiling and production dead-code policy."""

from pathlib import Path
import re
import subprocess
import tokenize
import tomllib

ROOT = Path(__file__).resolve().parents[1]
TARGETS = ("packages/", "scripts/", "geo_seo_pre_commit.py")
WHITELIST = Path("scripts/vulture_whitelist.py")
SKIP = {".git", ".venv", "node_modules", "__pycache__", "build", "dist", ".tox"}
NOQA = re.compile(r"#\s*(?:(ruff|flake8)\s*:\s*)?noqa\b([^#]*)", re.I)
RUFF_DISABLE = re.compile(r"#\s*ruff\s*:\s*(?:disable|enable)\b", re.I)
CODE = re.compile(r":\s*[A-Z]+\d+", re.I)


def production_files(root):
    site = root / "packages/geo-seo-site-verify"
    yield root / "geo_seo_pre_commit.py"
    yield site / "aeo_site_setup_verifier.py"
    for folder in (
        *sorted(root.glob("packages/*/src")),
        site / "parapro_aeo_site_verify",
        root / "scripts",
    ):
        for file in sorted(folder.rglob("*.py")):
            if set(file.relative_to(root).parts) & (
                SKIP | {"tests"}
            ) or file.name.startswith("test_"):
                continue
            if file != root / WHITELIST:
                yield file


def ignores(config, *, in_ruff=False):
    for key, value in config.items():
        norm = key.replace("_", "-")
        if norm == "ruff" and isinstance(value, dict):
            if ignores(value, in_ruff=True):
                return True
            continue
        if in_ruff:
            if (
                norm in ("per-file-ignores", "extend-per-file-ignores", "ignore", "extend-ignore")
                and "C901" in str(value).upper()
            ):
                return True
            if norm in ("exclude", "extend-exclude") and value:
                return True
        if isinstance(value, dict) and ignores(value, in_ruff=in_ruff):
            return True
    return False


def suppressions(root):
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if SKIP.intersection(rel.parts) or not path.is_file():
            continue
        if path.name in ("pyproject.toml", ".ruff.toml", "ruff.toml"):
            if ignores(tomllib.loads(path.read_text("utf-8")), in_ruff=path.name != "pyproject.toml"):
                yield f"{rel}: forbidden ruff complexity suppression or exclude"
        elif path.suffix in (".py", ".pyi"):
            with path.open("rb") as f:
                for token in tokenize.tokenize(f.readline):
                    if token.type != tokenize.COMMENT:
                        continue
                    line = token.start[0]
                    if (
                        rel == WHITELIST
                        and line == 1
                        and token.string == "# ruff: noqa: F821"
                    ):
                        continue
                    if RUFF_DISABLE.search(token.string):
                        yield f"{rel}:{line}: forbidden suppression"
                        continue
                    for match in NOQA.finditer(token.string):
                        codes = match[2].strip()
                        if match[1] or not CODE.match(codes) or "C901" in codes.upper():
                            yield f"{rel}:{line}: forbidden suppression"


def complexity(root):
    errors = list(suppressions(root))
    if errors:
        raise SystemExit("\n".join(errors))
    subprocess.run(
        [
            "ruff",
            "check",
            "--isolated",
            "--ignore-noqa",
            "--select",
            "C901",
            "--config",
            "lint.mccabe.max-complexity=35",
            *TARGETS,
        ],
        cwd=root,
        check=True,
    )


def main():
    complexity(ROOT)
    sources = [str(path.relative_to(ROOT)) for path in production_files(ROOT)]
    subprocess.run(
        ["vulture", *sources, str(WHITELIST), "--min-confidence", "60"],
        cwd=ROOT,
        check=True,
    )
    print(
        f"C901 <= 35, no forbidden suppressions, Vulture clean across {len(sources)} production files"
    )


if __name__ == "__main__":
    main()
