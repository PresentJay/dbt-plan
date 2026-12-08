"""Expose dbt-plan to coding agents over the Model Context Protocol.

An agent editing dbt models cannot pause and eyeball a diff the way a person does,
and one holding dbt's own MCP server can *execute*. That combination is the reason
this exists: the more able the agent is to run things, the more it needs to be told
what a change will do first.

Two design decisions worth knowing before changing anything here.

**The CLI is invoked as a subprocess rather than imported.** stdio transport owns
this process's stdout, and `dbt_plan.cli` writes its report there. Importing it and
redirecting would work until something printed outside the redirect and silently
corrupted the protocol stream. A subprocess cannot do that.

**A refusal is never flattened into a boolean.** A person reading "safe" may still
glance at the diff; an agent reading it proceeds. So "could not extract columns",
"the compile is incomplete" and "columns came from the manifest" are returned as
themselves. If this ever answers `{"safe": true}` for something dbt-plan actually
declined to judge, it is worse than not existing.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any

import anyio
from mcp.server.mcpserver import Context, MCPServer
from mcp.types import CallToolResult, ToolAnnotations

from dbt_plan_mcp.report_validation import ReportValidationError, report_severity, validate_report


class _DbtPlanMCPServer(MCPServer):
    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        context: Context[Any, Any] | None = None,
    ) -> Any:
        result = await super().call_tool(name, arguments, context)
        if (
            isinstance(result, CallToolResult)
            and not result.is_error
            and isinstance(result.structured_content, dict)
            and (
                (name == "plan" and result.structured_content.get("verdict") == "error")
                or (name == "snapshot" and result.structured_content.get("ok") is False)
            )
        ):
            return result.model_copy(update={"is_error": True})
        return result


server = _DbtPlanMCPServer(
    name="dbt-plan",
    instructions=(
        "Reviews dbt schema changes from compiled artifacts. Use `snapshot` on "
        "the baseline revision to replace the saved baseline. Compile the changed "
        "revision, then use `plan` before `dbt run` or `dbt build`.\n\n"
        "Read `verdict` and `refusals` together. A non-empty `refusals` list identifies "
        "parts of the project that require review. An error means the check could not complete."
    ),
)

# Use the standard codes as a fallback for reports with no raw findings.
_VERDICTS = {0: "safe", 1: "destructive", 2: "review_required"}
_PLAN_TIMEOUT_ENV = "DBT_PLAN_MCP_PLAN_TIMEOUT_SECONDS"


class _PlanTimeoutConfigurationError(ValueError):
    """The server's plan limit is invalid; no child has been started."""


def _plan_timeout_seconds() -> int:
    value = os.environ.get(_PLAN_TIMEOUT_ENV, "120").lstrip("0")
    # Accept decimal digits only, and bound significant digits before int() so
    # even an oversized setting produces a structured configuration error.
    if value.isascii() and value.isdecimal() and len(value) <= 4:
        seconds = int(value)
        if 1 <= seconds <= 3600:
            return seconds
    raise _PlanTimeoutConfigurationError(
        f"{_PLAN_TIMEOUT_ENV} must be an integer from 1 through 3600 (seconds)"
    )


def _run_cli(args: list[str]) -> subprocess.CompletedProcess[str]:
    # Snapshot mutates the baseline and has no interruption/recovery contract.
    timeout = _plan_timeout_seconds() if args[0] == "check" else None
    return subprocess.run(
        [sys.executable, "-m", "dbt_plan.cli", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


async def _run_plan_cli(args: list[str]) -> subprocess.CompletedProcess[str]:
    command = [sys.executable, "-m", "dbt_plan.cli", *args]
    seconds = _plan_timeout_seconds()
    try:
        with anyio.fail_after(seconds):
            result = await anyio.run_process(command, check=False, stdin=subprocess.DEVNULL)
    except TimeoutError as exc:
        raise subprocess.TimeoutExpired(command, seconds) from exc
    return subprocess.CompletedProcess(
        result.args,
        result.returncode,
        result.stdout.decode("utf-8", errors="replace"),
        result.stderr.decode("utf-8", errors="replace"),
    )


def _matches_custom_warning_code(project_dir: str, code: int) -> bool:
    if not 4 <= code <= 255:
        return False
    from dbt_plan.config import Config, ConfigError

    try:
        return Config.load(project_dir).warning_exit_code == code
    except ConfigError:
        return False


@server.tool(
    description=(
        "Review DDL risks by comparing current compiled SQL with the saved baseline. "
        "Use matching compiled SQL and manifest artifacts. For `select`, use comma-separated "
        "model names with optional graph expansion, or omit it to check the project."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
)
def plan(
    project_dir: str,
    dialect: str | None = None,
    select: str | None = None,
    target_dir: str = "target",
    *,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """Compare compiled SQL against the baseline and report what dbt would do.

    Args:
        project_dir: dbt project directory, the one containing the target directory.
        dialect: sqlglot dialect for parsing compiled SQL. Defaults to the
            configured value, or snowflake.
        select: Comma-separated model names to restrict the check to.
        target_dir: dbt target directory, relative to `project_dir` (default: `target`).
    """
    args = [
        "check",
        "--project-dir",
        project_dir,
        "--target-dir",
        target_dir,
        "--format",
        "json",
        "--no-color",
    ]
    if dialect:
        args += ["--dialect", dialect]
    if select is not None:
        args += ["--select", select]

    try:
        # The SDK's worker thread carries the request's cancellation scope.
        result = anyio.from_thread.run(_run_plan_cli, args) if ctx is not None else _run_cli(args)
    except _PlanTimeoutConfigurationError as exc:
        return {"verdict": "error", "reason": "configuration_error", "error": str(exc)}
    except subprocess.TimeoutExpired as exc:
        # Both process runners reap their child before reporting timeouts.
        return {
            "verdict": "error",
            "reason": "timeout",
            "timeout_seconds": exc.timeout,
            "error": f"dbt-plan analysis timed out after {exc.timeout} seconds",
        }

    # Require a complete report before interpreting configurable exit codes.
    try:
        report = json.loads(result.stdout)
    except (ValueError, RecursionError):
        return {
            "verdict": "error",
            "error": result.stderr.strip() or "dbt-plan produced no report",
            "hint": (
                "Most often there is no baseline yet, or `dbt compile` has not run. "
                "Call `snapshot` on the revision you are changing from, then compile."
            ),
        }

    try:
        report = validate_report(report)
    except ReportValidationError as exc:
        return {"verdict": "error", "error": f"Invalid dbt-plan report: {exc}"}

    raw_severity = report_severity(report)
    code = result.returncode
    if code not in _VERDICTS and (
        raw_severity == "safe" or not _matches_custom_warning_code(project_dir, code)
    ):
        return {
            "verdict": "error",
            "error": result.stderr.strip() or f"dbt-plan exited {code}",
        }

    # Everything dbt-plan declined to judge, kept apart from the verdict rather than
    # folded into it. An empty list here is the only thing that makes "safe" mean safe.
    refusals: list[dict[str, Any]] = []
    for fact in report.get("findings", []):
        if fact["rule_code"] == "input.refusal":
            refusals.append(
                {
                    "reason": fact["evidence"]["reason_code"],
                    "models": [fact["affected"]["name"]] if fact["affected"] else [],
                    "detail": fact["message"],
                    "finding": fact,
                }
            )
    for kind, names in (
        ("columns_unreadable", report["parse_failures"]),
        ("missing_from_manifest", report["skipped_models"]),
        ("never_compiled", report["uncompiled_models"]),
        ("stale_sources", report["stale_sources"]),
    ):
        if names:
            refusals.append({"reason": kind, "models": names})
    for model in report["models"]:
        for op in model["operations"]:
            if "REVIEW REQUIRED" in op["operation"]:
                refusals.append(
                    {
                        "reason": "not_decidable",
                        "models": [model["model_name"]],
                        "detail": op["operation"],
                    }
                )

    for model in report["models"]:
        for impact in model.get("downstream_impacts", []):
            if impact["risk"] in {"unit_test_unreadable", "data_test_unreadable"}:
                refusals.append(
                    {
                        "reason": impact["risk"],
                        "models": [impact["model_name"]],
                        "detail": impact["reason"],
                    }
                )

    if report.get("baseline_problem"):
        refusals.append(
            {"reason": "baseline_problem", "detail": report["baseline_problem"], "models": []}
        )

    if raw_severity == "safe":
        verdict = _VERDICTS[code]
    elif raw_severity == "destructive":
        verdict = "destructive"
    else:
        verdict = "review_required"
    # warning_exit_code is configurable, so exit 0 alone does not guarantee that
    # every model was judged. Refusals always require human review.
    if verdict == "safe" and refusals:
        verdict = "review_required"

    return {
        **report,
        "verdict": verdict,
        "exit_code": code,
        "summary": report["summary"],
        "models": report["models"],
        "refusals": refusals,
    }


@server.tool(
    description=(
        "Replace the saved baseline with this revision's compiled SQL and manifest "
        "for future plan calls. Use the revision you are changing from."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False),
)
def snapshot(project_dir: str, target_dir: str = "target") -> dict[str, Any]:
    """Save compiled SQL and `manifest.json` as the comparison baseline.

    Args:
        project_dir: dbt project directory, the one containing the target directory.
        target_dir: dbt target directory, relative to `project_dir` (default: `target`).
    """
    result = _run_cli(["snapshot", "--project-dir", project_dir, "--target-dir", target_dir])
    if result.returncode != 0:
        return {
            "ok": False,
            "error": result.stderr.strip() or "snapshot failed",
            "hint": "`dbt compile` has to have run first; there is nothing to snapshot without it.",
        }
    return {"ok": True, "detail": result.stdout.strip()}


def main() -> None:
    server.run(transport="stdio")
