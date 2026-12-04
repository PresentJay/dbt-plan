"""The CI gates must exercise optional integrations and built artifacts."""

import os
import sys
import textwrap
from pathlib import Path

from tests.action_project import git
from tests.test_generated_ci_execution import shell

ROOT = Path(__file__).resolve().parents[1]


def test_ci_runs_integrations_and_packaging_without_allowing_skips():
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    assert ".[test,dbt,mcp]" in ci
    assert "dbt-core==1.11.7" in ci
    assert "dbt-duckdb==1.10.1" in ci
    assert "required-tests.py tests/test_dbt_e2e.py tests/test_mcp_server.py" in ci
    assert "required-tests.py tests/test_packaging.py" in ci
    assert ci.index("python -m build") < ci.index("required-tests.py tests/test_packaging.py")


def test_release_checks_artifacts_before_publication():
    release = (ROOT / ".github/workflows/release.yml").read_text()
    assert (
        release.index("fetch-depth: 0")
        < release.index("Verify release source and version")
        < release.index("python -m build")
        < release.index("required-tests.py tests/test_packaging.py")
        < release.index("uses: pypa/")
    )


def test_release_requires_the_tagged_commit_to_be_in_main(tmp_path):
    release = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    guard = textwrap.dedent(release.split("        run: |\n", 1)[1].split("\n\n", 1)[0])
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "1.0.0rc1"\n', encoding="utf-8")
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.name", "Release guard test")
    git(tmp_path, "config", "user.email", "test@example.test")
    git(tmp_path, "config", "commit.gpgsign", "false")
    git(tmp_path, "add", "pyproject.toml")
    git(tmp_path, "commit", "-qm", "Merged release candidate")
    git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")
    env = {
        **os.environ,
        "GITHUB_REF_NAME": "v1.0.0rc1",
        "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", ""),
    }

    accepted = shell(guard, tmp_path, env)
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr
    mismatch = shell(guard, tmp_path, {**env, "GITHUB_REF_NAME": "v1.0.0rc2"})
    assert mismatch.returncode == 1 and "does not match" in mismatch.stdout

    git(tmp_path, "commit", "--allow-empty", "-qm", "Unmerged release candidate")
    rejected = shell(guard, tmp_path, env)
    assert rejected.returncode == 1, rejected.stdout + rejected.stderr
    assert "main" in rejected.stderr


def test_docs_protect_jinja_from_liquid():
    import re

    for page in (ROOT / "docs").rglob("*.md"):
        text = re.sub(
            r"{% raw %}.*?{% endraw %}", "", page.read_text(encoding="utf-8"), flags=re.S
        )
        assert "{%" not in text, page


def test_integration_job_runs_new_mcp_verdict_regressions():
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    integrations = ci.split("  integrations:", 1)[1].split("  packaging:", 1)[0]
    assert "tests/test_review_safety_gaps.py" in integrations
