"""Contract tests for token-free PyPI Trusted Publishing (.github/workflows/publish.yml)."""

from pathlib import Path
import re
import tomllib

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "publish.yml"
EXPECTED_PROJECTS = (
    ("geo-seo-kit", "geo-seo-kit"),
    ("geo-seo-mcp", "geo-seo-kit-mcp"),
    ("geo-seo-site-verify", "geo-seo-site-verify"),
    ("geo-seo-setup", "geo-seo-setup"),
    ("geo-seo-cron", "geo-seo-cron"),
    ("geo-seo-studio", "geo-seo-studio"),
)


def test_publish_workflow_uses_trusted_publishing_without_tokens():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "permissions: {}" in text
    assert "environment: pypi" in text
    assert "id-token: write" in text
    assert "persist-credentials: false" in text
    assert "pypa/gh-action-pypi-publish@" in text
    for forbidden in ("PYPI_API_TOKEN", "TWINE_PASSWORD", "UV_PUBLISH_TOKEN", "secrets."):
        assert forbidden not in text, f"workflow must not reference {forbidden}"


def test_publish_workflow_pins_all_actions_to_full_commit_shas():
    text = WORKFLOW.read_text(encoding="utf-8")
    uses_lines = re.findall(r"^\s*-?\s*uses:\s*([^\s#]+)", text, re.MULTILINE)
    assert len(uses_lines) >= 10
    for ref in uses_lines:
        assert re.fullmatch(r"[^@]+@[0-9a-f]{40}", ref), f"unpinned action ref: {ref}"


def test_publish_workflow_covers_all_six_monorepo_packages():
    text = WORKFLOW.read_text(encoding="utf-8")
    for pkg_dir, pypi_name in EXPECTED_PROJECTS:
        pyproject = ROOT / "packages" / pkg_dir / "pyproject.toml"
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        assert data["project"]["name"] == pypi_name
        assert f'["{pypi_name}"]="packages/{pkg_dir}"' in text
        assert f"packages-dir: dist/{pypi_name}/" in text
