"""MCP server for dbt-plan.

Deliberately a separate package from `dbt_plan`. The analysis core promises to be
offline and synchronous -- `tests/test_invariants.py` fails the build if anything
under `src/dbt_plan/` imports asyncio or a network module -- and an MCP server is
neither. Keeping them apart is what makes that guarantee provable rather than
aspirational.
"""

__all__ = ["__version__"]

from dbt_plan import __version__


def main() -> None:
    """Serve over stdio. Command-line arguments are ignored on purpose.

    The registry entry in server.json runs `uvx --from 'dbt-plan[mcp]==X'
    dbt-plan-mcp`, and clients append the package reference (`dbt-plan` or
    `dbt-plan@X`), which uvx passes here. Rejecting it would stop every registry
    install at startup.
    """
    try:
        from dbt_plan_mcp.server import main as serve
    except ModuleNotFoundError as exc:
        if exc.name not in {"anyio", "mcp", "mcp.server.mcpserver"}:
            raise
        raise SystemExit('MCP support requires: python -m pip install "dbt-plan[mcp]"') from None
    serve()
