"""Execute the published showcase and compare its committed report."""

import html
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "examples/sample-project"


def run_sample(fmt):
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "dbt_plan.cli",
            "check",
            "--base-dir",
            str(SAMPLE / "base"),
            "--project-dir",
            str(SAMPLE / "current"),
            "--format",
            fmt,
            "--no-color",
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def test_showcase_uses_resolved_column_reader():
    result = run_sample("json")
    assert result.returncode == 1, result.stderr
    report = json.loads(result.stdout)
    model = next(m for m in report["models"] if m["model_name"] == "int_order_enriched")
    assert model["downstream_impacts"] == [
        {
            "model_name": "fct_daily_sales",
            "risk": "broken_ref",
            "reason": "reads dropped column(s): shipping_info",
        }
    ]
    assert report["summary"]["cascade_risks"] == 1


def test_committed_showcase_matches_current_cli():
    result = run_sample("text")
    assert result.returncode == 1, result.stderr
    expected = (SAMPLE / "output.txt").read_text(encoding="utf-8")
    assert result.stdout == expected
    for document in (
        "docs/use-cases.md",
        "README.md",
        "README.ko.md",
        "examples/sample-project/README.md",
    ):
        assert expected.rstrip() in (ROOT / document).read_text(encoding="utf-8")
    page = (ROOT / "docs/index.html").read_text(encoding="utf-8")
    rendered = html.unescape(re.sub(r"<[^>]+>", "", page))
    assert expected.rstrip() in rendered


def fenced_blocks(document, language):
    text = (ROOT / document).read_text(encoding="utf-8")
    return re.findall(rf"^```{language}\n(.*?)^```$", text, re.MULTILINE | re.DOTALL)


def test_configuration_json_example_reports_sample_finding():
    block = next(
        b for b in fenced_blocks("docs/configuration.md", "bash") if "DBT_PLAN_FORMAT=json" in b
    )
    assignment, program, *args = shlex.split(block.replace("\\\n", " "))
    assert program == "dbt-plan"
    name, value = assignment.split("=", 1)

    result = subprocess.run(
        [sys.executable, "-m", "dbt_plan.cli"]
        + [arg.replace("$PWD", ROOT.as_posix()) for arg in args],
        cwd=ROOT,
        env={**os.environ, name: value},
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )

    assert result.returncode == 1, result.stderr
    assert json.loads(result.stdout)["summary"]["destructive"] == 1


def test_reproduction_python_example_prints_documented_output(tmp_path):
    guide = "docs/reproducing-findings.md"
    script = next(b for b in fenced_blocks(guide, "python") if "repo = Path(" in b)
    expected = next(b for b in fenced_blocks(guide, "text") if b.startswith("exit code:"))
    assert "/absolute/path/to/dbt-plan" in script

    result = subprocess.run(
        [sys.executable, "-c", script.replace("/absolute/path/to/dbt-plan", ROOT.as_posix())],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == expected


def test_readme_puts_credential_free_first_run_before_dbt_run():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    no_warehouse = readme.index("### See a result without a warehouse")
    project = readme.index("### Use it with your dbt project")

    assert no_warehouse < project
    assert "bash examples/sample-project/run-example.sh" in readme
    assert "does not connect to a warehouse" in readme
    assert "needs whatever credentials your" in readme


def test_landing_page_distinguishes_sample_and_project_paths():
    page = (ROOT / "docs/index.html").read_text(encoding="utf-8")
    rendered = html.unescape(re.sub(r"<[^>]+>", "", page))

    assert "See a result in 2 minutes" in rendered
    assert "bash examples/sample-project/run-example.sh" in rendered
    assert "same credentials as your normal dbt compile" in rendered
    assert "Add it to CI" in rendered
