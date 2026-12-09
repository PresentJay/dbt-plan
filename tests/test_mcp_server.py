"""The MCP server must not turn a refusal into a clean bill of health.

A person reading "safe" may still glance at the diff. An agent reading it runs the
change. So everything dbt-plan declined to judge has to arrive as itself rather than
being folded into the verdict -- these tests exist to stop that folding.

The server is a separate package from `dbt_plan` on purpose: it is async and speaks a
protocol, and tests/test_invariants.py forbids both in the analysis core.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from dbt_plan import __version__

mcp_server = pytest.importorskip(
    "dbt_plan_mcp.server", reason="needs the optional mcp extra: uv sync --extra mcp"
)


def _manifest(models: dict[str, dict]) -> dict:
    return {
        "nodes": {
            f"model.p.{n}": {
                "name": n,
                "config": {
                    "materialized": o.get("materialized", "incremental"),
                    "on_schema_change": o.get("on_schema_change", "sync_all_columns"),
                    "enabled": True,
                },
                "columns": {},
            }
            for n, o in models.items()
        },
        "child_map": {},
        "metadata": {"project_name": "p"},
    }


def _write(root: Path, sql: dict[str, str], manifest: dict, target_dir: str = "target") -> None:
    d = root / target_dir / "compiled" / "p" / "models"
    d.mkdir(parents=True, exist_ok=True)
    for name, body in sql.items():
        (d / f"{name}.sql").write_text(body, encoding="utf-8")
    (root / target_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def test_stdio_describes_baseline_writes_and_preserves_selector_presence(tmp_path):
    import anyio
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    manifest = _manifest({"orders": {}})
    model = manifest["nodes"]["model.p.orders"]
    model["compiled_code"] = "SELECT a, b FROM raw"
    _write(tmp_path, {"orders": model["compiled_code"]}, manifest)
    assert mcp_server.snapshot(str(tmp_path))["ok"]
    model["compiled_code"] = "SELECT a FROM raw"
    _write(tmp_path, {"orders": model["compiled_code"]}, manifest)

    async def inspect_tools():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-c", "from dbt_plan_mcp.server import main; main()"],
            env={
                key: value for key, value in os.environ.items() if not key.startswith("DBT_PLAN_")
            },
        )
        with anyio.fail_after(30):
            async with (
                stdio_client(params) as (read, write),
                ClientSession(read, write) as client,
            ):
                await client.initialize()
                tools = {tool.name: tool for tool in (await client.list_tools()).tools}
                plan_tool = tools["plan"]
                snapshot_tool = tools["snapshot"]
                assert plan_tool.annotations.read_only_hint is True
                assert set(plan_tool.input_schema["properties"]) == {
                    "project_dir",
                    "dialect",
                    "select",
                    "target_dir",
                }
                assert snapshot_tool.annotations.read_only_hint is False
                assert "replace" in snapshot_tool.description.lower()
                args = {"project_dir": str(tmp_path)}
                omitted = await client.call_tool("plan", args)
                assert omitted.is_error is False
                assert omitted.structured_content["verdict"] == "destructive"
                assert json.loads(omitted.content[0].text) == omitted.structured_content
                empty = await client.call_tool("plan", {**args, "select": ""})
                assert empty.is_error is True
                assert empty.structured_content["verdict"] == "error"
                assert "--select" in empty.structured_content["error"]
                assert "models" not in empty.structured_content

    anyio.run(inspect_tools)


@pytest.mark.parametrize(
    "appended",
    [["dbt-plan"], ["--index-url", "https://pypi.org", f"dbt-plan@{__version__}"]],
    ids=["inspector", "vscode"],
)
def test_console_script_serves_when_a_registry_client_appends_the_package(appended):
    """server.json runs `uvx --from 'dbt-plan[mcp]==X' dbt-plan-mcp`.

    Registry clients append the package after those runtime arguments, and uvx
    passes it to `dbt-plan-mcp`: MCP Inspector appends `dbt-plan`, VS Code its
    index URL and `dbt-plan@X`. Rejecting unknown arguments would make every
    registry install exit at startup.
    """
    import anyio
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    entry_point = (
        "import sys; from importlib.metadata import distribution; "
        "ep = next(e for e in distribution('dbt-plan').entry_points if e.name == 'dbt-plan-mcp'); "
        "sys.exit(ep.load()())"
    )

    async def list_tools():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-c", entry_point, *appended],
            env={
                key: value for key, value in os.environ.items() if not key.startswith("DBT_PLAN_")
            },
        )
        with anyio.fail_after(30):
            async with (
                stdio_client(params) as (read, write),
                ClientSession(read, write) as client,
            ):
                await client.initialize()
                return {tool.name for tool in (await client.list_tools()).tools}

    assert anyio.run(list_tools) == {"plan", "snapshot"}


class TestVerdicts:
    def test_custom_target_dir_is_used_for_snapshot_and_plan(self, tmp_path):
        m = _manifest({"fct_orders": {}})
        _write(tmp_path, {"fct_orders": "SELECT a, b FROM raw"}, m, target_dir="build")
        mcp_server.snapshot(str(tmp_path), target_dir="build")
        _write(tmp_path, {"fct_orders": "SELECT a FROM raw"}, m, target_dir="build")

        out = mcp_server.plan(str(tmp_path), dialect="duckdb", target_dir="build")

        assert out["verdict"] == "destructive"
        assert out["models"][0]["columns_removed"] == ["b"]

    def test_a_dropped_column_is_destructive(self, tmp_path):
        m = _manifest({"fct_orders": {}})
        _write(tmp_path, {"fct_orders": "SELECT a, b FROM raw"}, m)
        mcp_server.snapshot(str(tmp_path))
        _write(tmp_path, {"fct_orders": "SELECT a FROM raw"}, m)

        out = mcp_server.plan(str(tmp_path), dialect="duckdb")

        assert out["verdict"] == "destructive"
        assert out["exit_code"] == 1
        assert out["models"][0]["columns_removed"] == ["b"]

    def test_an_unchanged_project_is_safe_with_no_refusals(self, tmp_path):
        m = _manifest({"fct_orders": {}})
        _write(tmp_path, {"fct_orders": "SELECT a, b FROM raw"}, m)
        mcp_server.snapshot(str(tmp_path))

        out = mcp_server.plan(str(tmp_path), dialect="duckdb")

        assert out["verdict"] == "safe"
        assert out["summary"] == {"total": 0, "safe": 0, "warning": 0, "destructive": 0}
        assert out["models"] == []
        assert out["refusals"] == [], "safe must mean nothing was left unjudged"


class TestRefusalsSurvive:
    """Each of these would be reported as `safe` by a wrapper that collapsed them."""

    @pytest.mark.parametrize("problem", ["missing", "corrupt"])
    @pytest.mark.parametrize("warning_exit_code", [0, 1, 2, 7])
    def test_baseline_problem_survives_the_cli_round_trip(
        self, tmp_path, problem, warning_exit_code
    ):
        _write(tmp_path, {"orders": "SELECT a, b FROM raw"}, _manifest({"orders": {}}))
        assert mcp_server.snapshot(str(tmp_path))["ok"]
        baseline = tmp_path / ".dbt-plan" / "base" / "manifest.json"
        # This refusal report describes a historical, unrecorded baseline.
        (baseline.parent / "inventory.json").unlink()
        if problem == "missing":
            baseline.unlink()
        else:
            baseline.write_text("not json {{{", encoding="utf-8")
        (tmp_path / ".dbt-plan.yml").write_text(
            f"warning_exit_code: {warning_exit_code}\n", encoding="utf-8"
        )

        out = mcp_server.plan(str(tmp_path), dialect="duckdb")

        assert out["exit_code"] == warning_exit_code
        assert out["verdict"] == "review_required"
        assert {"reason": "baseline_problem", "detail": problem, "models": []} in out["refusals"]

    def test_zero_exit_with_refusals_requires_review(self, monkeypatch):
        report = {
            "parse_failures": ["fct_orders"],
            "skipped_models": [],
            "uncompiled_models": [],
            "stale_sources": [],
            "models": [],
            "summary": {"total": 0, "safe": 0, "warning": 0, "destructive": 0},
        }
        result = type(
            "Result",
            (),
            {"returncode": 0, "stdout": json.dumps(report), "stderr": ""},
        )()
        monkeypatch.setattr(mcp_server, "_run_cli", lambda _args: result)

        out = mcp_server.plan(".")

        assert out["verdict"] == "review_required"
        assert out["exit_code"] == 0
        assert out["refusals"] == [{"reason": "columns_unreadable", "models": ["fct_orders"]}]

    def test_an_incomplete_compile_is_reported_not_hidden(self, tmp_path):
        m = _manifest({"fct_orders": {}, "never_compiled": {}})
        _write(tmp_path, {"fct_orders": "SELECT a, b FROM raw"}, m)
        mcp_server.snapshot(str(tmp_path))
        _write(tmp_path, {"fct_orders": "SELECT a, b FROM raw WHERE x"}, m)

        out = mcp_server.plan(str(tmp_path), dialect="duckdb")

        reasons = {r["reason"] for r in out["refusals"]}
        assert "never_compiled" in reasons
        assert out["verdict"] != "safe"

    def test_a_model_missing_from_the_manifest_is_reported(self, tmp_path):
        empty = _manifest({})
        _write(tmp_path, {"fct_orders": "SELECT a, b FROM raw"}, empty)
        mcp_server.snapshot(str(tmp_path))
        _write(tmp_path, {"fct_orders": "SELECT a FROM raw"}, empty)

        out = mcp_server.plan(str(tmp_path), dialect="duckdb")

        reasons = {r["reason"] for r in out["refusals"]}
        assert "missing_from_manifest" in reasons
        assert out["verdict"] != "safe"

    def test_an_undecidable_model_names_itself(self, tmp_path):
        """`SELECT *` over a physical table with no manifest columns to fall back on."""
        m = _manifest({"fct_orders": {}})
        _write(tmp_path, {"fct_orders": "SELECT * FROM raw_orders"}, m)
        mcp_server.snapshot(str(tmp_path))
        _write(tmp_path, {"fct_orders": "SELECT * FROM raw_orders_v2"}, m)

        out = mcp_server.plan(str(tmp_path), dialect="duckdb")

        assert out["verdict"] != "safe"
        assert any(r["reason"] == "not_decidable" for r in out["refusals"])


class TestItFailsLegibly:
    def test_no_baseline_returns_an_error_with_a_next_step(self, tmp_path):
        _write(tmp_path, {"fct_orders": "SELECT a FROM raw"}, _manifest({"fct_orders": {}}))

        out = mcp_server.plan(str(tmp_path), dialect="duckdb")

        assert out["verdict"] == "error"
        assert "snapshot" in out["hint"]

    def test_snapshot_without_compiled_sql_says_so(self, tmp_path):
        out = mcp_server.snapshot(str(tmp_path))

        assert out["ok"] is False
        assert "compile" in out["hint"]


class TestTheCoreStaysClean:
    def test_the_server_does_not_import_the_analysis_core_into_its_process(self):
        """It shells out instead, so stdio transport cannot be corrupted by a stray print."""
        source = (Path(mcp_server.__file__)).read_text(encoding="utf-8")
        assert "subprocess.run" in source
        assert "from dbt_plan.cli import" not in source


def test_stdio_sets_is_error_only_when_plan_or_snapshot_cannot_complete(tmp_path):
    import anyio
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    safe_dir = tmp_path / "safe"
    review_dir = tmp_path / "review"
    destructive_dir = tmp_path / "destructive"
    uninitialized_dir = tmp_path / "uninitialized"
    empty_dir = tmp_path / "empty"
    for d in (safe_dir, review_dir, destructive_dir, uninitialized_dir, empty_dir):
        d.mkdir()

    safe_m = _manifest({"orders": {}})
    _write(safe_dir, {"orders": "SELECT a FROM raw"}, safe_m)
    assert mcp_server.snapshot(str(safe_dir))["ok"]
    _write(safe_dir, {"orders": "SELECT a, b FROM raw"}, safe_m)

    review_m = _manifest({"orders": {}})
    _write(review_dir, {"orders": "SELECT * FROM raw_a"}, review_m)
    assert mcp_server.snapshot(str(review_dir))["ok"]
    _write(review_dir, {"orders": "SELECT * FROM raw_b"}, review_m)

    dest_m = _manifest({"orders": {}})
    _write(destructive_dir, {"orders": "SELECT a, b FROM raw"}, dest_m)
    assert mcp_server.snapshot(str(destructive_dir))["ok"]
    _write(destructive_dir, {"orders": "SELECT a FROM raw"}, dest_m)

    _write(uninitialized_dir, {"orders": "SELECT a FROM raw"}, _manifest({"orders": {}}))

    async def exercise():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-c", "from dbt_plan_mcp.server import main; main()"],
            env={
                key: value for key, value in os.environ.items() if not key.startswith("DBT_PLAN_")
            },
        )
        with anyio.fail_after(30):
            async with (
                stdio_client(params) as (read, write),
                ClientSession(read, write) as client,
            ):
                await client.initialize()

                for proj, expected_verdict in (
                    (safe_dir, "safe"),
                    (review_dir, "review_required"),
                    (destructive_dir, "destructive"),
                ):
                    res = await client.call_tool(
                        "plan", {"project_dir": str(proj), "dialect": "duckdb"}
                    )
                    assert res.is_error is False
                    assert res.structured_content["verdict"] == expected_verdict
                    assert json.loads(res.content[0].text) == res.structured_content

                bad_selector = await client.call_tool(
                    "plan", {"project_dir": str(safe_dir), "select": "tag:nightly"}
                )
                assert bad_selector.is_error is True
                assert bad_selector.structured_content["verdict"] == "error"
                assert json.loads(bad_selector.content[0].text) == bad_selector.structured_content

                missing_baseline = await client.call_tool(
                    "plan", {"project_dir": str(uninitialized_dir), "dialect": "duckdb"}
                )
                assert missing_baseline.is_error is True
                assert missing_baseline.structured_content["verdict"] == "error"
                assert "snapshot" in missing_baseline.structured_content["hint"]
                assert (
                    json.loads(missing_baseline.content[0].text)
                    == missing_baseline.structured_content
                )

                bad_snap = await client.call_tool("snapshot", {"project_dir": str(empty_dir)})
                assert bad_snap.is_error is True
                assert bad_snap.structured_content["ok"] is False
                assert json.loads(bad_snap.content[0].text) == bad_snap.structured_content

                good_snap = await client.call_tool(
                    "snapshot", {"project_dir": str(uninitialized_dir)}
                )
                assert good_snap.is_error is False
                assert good_snap.structured_content["ok"] is True

    anyio.run(exercise)
