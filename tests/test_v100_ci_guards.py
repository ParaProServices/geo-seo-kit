"""Negative controls exercise the same guard and Ruff invocation as CI."""

from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import check_v100_ci_guards as guards


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "packages").mkdir()
    (tmp_path / "scripts").mkdir()
    (tmp_path / "geo_seo_pre_commit.py").touch()
    return tmp_path


def test_complexity_boundary(repo, capfd):
    path = repo / "scripts/branches.py"
    body = "def branches(n):\n" + "".join(
        f"    if n == {i}: return {i}\n" for i in range(34)
    )
    path.write_text(body, encoding="utf-8")
    guards.complexity(repo)
    path.write_text(body + "    if n == 34: return 34\n", encoding="utf-8")
    with pytest.raises(subprocess.CalledProcessError):
        guards.complexity(repo)
    assert "36 > 35" in capfd.readouterr().out


@pytest.mark.parametrize(
    "comment",
    [
        "# noqa: C901",
        "# NOQA: F401, C901",
        "# noqa",
        "# ruff: noqa: F821",
        "# ruff: disable[C901]",
        "# ruff: enable[C901]",
    ],
)
def test_suppression_rejected(repo, comment):
    (repo / "packages/bypass.py").write_text(f"x = 1  {comment}\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="forbidden suppression"):
        guards.complexity(repo)


def test_whitelist_exemption_is_exact(repo):
    path = repo / guards.WHITELIST
    path.write_text("# ruff: noqa: F821\n", encoding="utf-8")
    assert not list(guards.suppressions(repo))
    path.write_text("\n# ruff: noqa: F821\n", encoding="utf-8")
    assert list(guards.suppressions(repo))


def test_per_file_ignore_rejected(repo):
    (repo / "packages/pyproject.toml").write_text(
        '[tool.ruff.lint.per-file-ignores]\n"*.py" = [\n"C901",\n]\n', encoding="utf-8"
    )
    with pytest.raises(SystemExit, match="forbidden ruff complexity"):
        guards.complexity(repo)


@pytest.mark.parametrize(
    "filename,content",
    [
        ("packages/pyproject.toml", '[tool.ruff]\nextend-exclude = ["packages/m.py"]\n'),
        ("packages/pyproject.toml", '[tool.ruff]\nexclude = ["packages/m.py"]\n'),
        ("packages/pyproject.toml", '[tool.ruff.lint]\nignore = ["C901"]\n'),
        ("ruff.toml", 'extend-exclude = ["scripts/m.py"]\n'),
    ],
)
def test_ruff_exclude_and_ignore_rejected(repo, filename, content):
    (repo / filename).write_text(content, encoding="utf-8")
    with pytest.raises(SystemExit, match="forbidden ruff complexity"):
        guards.complexity(repo)


def test_production_discovery(repo):
    for file in ("src/sub/deeper.py", "src/tests/mask.py", "tests/mask.py"):
        path = repo / "packages/example" / file
        path.parent.mkdir(parents=True)
        path.touch()
    names = {p.name for p in guards.production_files(repo)}
    assert "deeper.py" in names
    assert "mask.py" not in names
