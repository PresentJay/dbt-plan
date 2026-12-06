"""Reproductions from the post-release issue triage."""

import json
import subprocess
from unittest.mock import patch

import pytest

from dbt_plan.columns import extract_cast_types, extract_columns
from dbt_plan.predictor import Safety, predict_ddl


@pytest.mark.parametrize(
    "sql",
    [
        "(select a, b from t) union all select a, c from u",
        "((select a, b from t)) union all select a, c from u",
    ],
)
def test_set_operation_uses_left_projection(sql):
    assert extract_columns(sql) == ["a", "b"]


def test_union_casts_use_left_projection():
    assert extract_cast_types(
        "(select cast(a as int) as a from t) union all select cast(a as text) as a from u"
    ) == {"a": "INT"}


@pytest.mark.parametrize(
    ("dialect", "sql"),
    [
        ("duckdb", "(select 1 as id union all by name select 2 as id, 3 as region)"),
        ("snowflake", "select 1 as id union all by name select 2 as id, 3 as region"),
        ("bigquery", "select 1 as id full outer union all by name select 2 as id, 3 as region"),
        ("duckdb", "select * from (select 1 as id union all by name select 2 as region) t"),
        ("duckdb", "select unnest({'id': 1, 'region': 2}) as payload"),
        ("duckdb", r"select columns(*) as '\0' from (select 1 as id, 2 as region) t"),
        ("duckdb", "with c as (select unnest({'id': 1}) as payload) select * from c"),
    ],
)
def test_unsupported_output_shape_does_not_supply_columns_or_casts(dialect, sql):
    assert extract_columns(sql, dialect=dialect) is None
    assert extract_cast_types(sql, dialect=dialect) is None


@pytest.mark.parametrize("suffix", ["", " union all select 3 as id, 4 as region"])
def test_parenthesized_output_uses_the_cte_in_its_own_scope(suffix):
    sql = "(with carrier as (select cast(1 as bigint) as id, 2 as region) select * from carrier)"
    kwargs = {"dialect": "duckdb", "table_columns": lambda name: ["id"]}
    assert extract_columns(sql + suffix, **kwargs) == ["id", "region"]
    assert extract_cast_types(sql + suffix, **kwargs) == {"id": "BIGINT"}


@pytest.mark.parametrize("recursive", [False, True])
def test_cte_star_with_forward_reference_requires_review(recursive):
    sql = (
        f"(with {'recursive ' if recursive else ''}current_data as (select * from carrier), "
        "carrier as (select 1 as id) select * from current_data)"
    )
    columns = extract_columns(sql, dialect="duckdb", table_columns=lambda name: ["id", "region"])
    assert columns is None


def test_scalar_subquery_with_unnest_keeps_its_explicit_output_name():
    sql = "select (select max(value) from unnest([1, 2]) t(value)) as maximum"
    assert extract_columns(sql, dialect="duckdb") == ["maximum"]


@pytest.mark.parametrize("projection", ["*", "r.*"])
@pytest.mark.parametrize(
    "suffix", ["pivot (sum(v) for k in ('a','b'))", "unpivot (value for name in (k, v))"]
)
def test_transformed_relation_does_not_reuse_input_columns(projection, suffix):
    sql = f"with r as (select k, v, id from t) select {projection} from r {suffix}"
    assert extract_columns(sql) in (None, ["*"])
    assert extract_cast_types(sql) is None


@pytest.mark.parametrize("projection", ["*", "orders.*"])
def test_qualified_relation_is_not_shadowed_by_cte(projection):
    sql = f"with orders as (select id from db.sch.orders) select {projection} from db.sch.orders"
    assert extract_columns(sql, table_columns=lambda name: ["id", "amount"]) == ["id", "amount"]


@pytest.mark.parametrize("projection", ["*", "orders.*"])
@pytest.mark.parametrize("relation", ["actual_orders", "db.sch.actual_orders"])
def test_physical_relation_alias_does_not_select_an_unrelated_cte(projection, relation):
    sql = (
        f"with orders as (select id from raw_input) select {projection} from {relation} as orders"
    )
    columns = extract_columns(
        sql, table_columns=lambda name: {relation: ["id", "amount"]}.get(name)
    )
    # Both star forms must use the physical relation, not the unrelated CTE.
    assert columns == ["id", "amount"]


@pytest.mark.parametrize("projection", ["*", "orders.*"])
def test_unknown_physical_alias_cannot_borrow_cte_columns_or_casts(projection):
    sql = (
        "with orders as (select cast(id as int) as id from raw_input) "
        f"select {projection} from actual_orders as orders"
    )
    assert extract_columns(sql) == ["*"]
    assert extract_cast_types(sql) is None


@pytest.mark.parametrize("projection", ["*", "orders.*"])
def test_cte_alias_resolves_the_source_name_and_preserves_casts(projection):
    sql = (
        "with actual_orders as (select cast(id as int) as id, amount from raw_input), "
        "orders as (select wrong_column from raw_input) "
        f"select {projection} from actual_orders as orders"
    )
    assert extract_columns(sql) == ["id", "amount"]
    assert extract_cast_types(sql) == {"id": "INT"}


@pytest.mark.parametrize("projection", ["*", "orders.*"])
@pytest.mark.parametrize("rename_at", ["source", "cte"])
def test_aliased_cte_column_renaming_is_not_ignored(projection, rename_at):
    cte_names = "(order_id, total)" if rename_at == "cte" else ""
    source_names = "(order_id, total)" if rename_at == "source" else ""
    sql = (
        f"with src{cte_names} as (select cast(id as int) as id, amount from raw_input) "
        f"select {projection} from src as orders{source_names}"
    )
    assert extract_columns(sql, dialect="duckdb") == ["*"]
    assert extract_cast_types(sql, dialect="duckdb") is None


def test_physical_alias_column_renaming_does_not_reuse_input_schema():
    sql = "select * from actual_orders as orders(order_id, total)"
    assert extract_columns(sql, dialect="duckdb", table_columns=lambda name: ["id", "amount"]) == [
        "*"
    ]


def test_physical_alias_does_not_inherit_an_unrelated_cte_cast():
    sql = (
        "with orders as (select cast(id as int) as id from raw_input) "
        "select * from actual_orders as orders"
    )
    assert (
        extract_cast_types(
            sql, table_columns=lambda name: {"actual_orders": ["id", "amount"]}.get(name)
        )
        == {}
    )


def test_cte_alias_collision_does_not_hide_a_physical_column_drop():
    sql = "with orders as (select id from raw_input) select * from actual_orders as orders"
    base = extract_columns(
        sql, table_columns=lambda name: {"actual_orders": ["id", "amount"]}.get(name)
    )
    current = extract_columns(sql, table_columns=lambda name: {"actual_orders": ["id"]}.get(name))
    verdict = predict_ddl("orders", "incremental", "sync_all_columns", base, current)
    assert verdict.safety == Safety.DESTRUCTIVE
    assert any(
        op.operation == "DROP COLUMN" and op.column == "amount" for op in verdict.operations
    )


def test_physical_alias_columns_match_duckdb():
    duckdb = pytest.importorskip("duckdb")
    sql = "with orders as (select id from raw_input) select * from actual_orders as orders"
    with duckdb.connect(":memory:") as connection:
        connection.execute("create table raw_input (id integer)")
        connection.execute("create table actual_orders (id integer, amount integer)")
        actual = [column[0] for column in connection.execute(sql).description]
    assert actual == ["id", "amount"]
    assert (
        extract_columns(
            sql, dialect="duckdb", table_columns=lambda name: {"actual_orders": actual}.get(name)
        )
        == actual
    )


@pytest.mark.parametrize("current", [["id"], ["id", "tax", "extra"]])
def test_incremental_ignore_warns_on_column_changes(current):
    result = predict_ddl("orders", "incremental", "ignore", ["id", "tax"], current)
    assert result.safety == Safety.WARNING
    assert not any(op.operation == "DROP COLUMN" for op in result.operations)


def test_new_incremental_ignore_is_still_safe():
    assert (
        predict_ddl("orders", "incremental", "ignore", None, ["id"], status="added").safety
        == Safety.SAFE
    )


@pytest.mark.parametrize(
    ("report", "expected"),
    [
        (
            {"models": [{"model_name": "orders", "safety": "destructive", "acknowledged": True}]},
            "destructive",
        ),
        ({"models": [{"model_name": "orders", "safety": "warning"}]}, "review_required"),
        ({"stale_sources": ["models/orders.sql"]}, "review_required"),
        (
            {
                "models": [
                    {
                        "model_name": "orders",
                        "safety": "safe",
                        "downstream_impacts": [
                            {
                                "model_name": "test.orders",
                                "risk": "data_test_unreadable",
                                "reason": "unknown columns",
                            }
                        ],
                    }
                ]
            },
            "review_required",
        ),
    ],
)
def test_mcp_verdict_describes_findings_even_when_exit_zero(report, expected):
    server = pytest.importorskip("dbt_plan_mcp.server")
    for key in (
        "parse_failures",
        "skipped_models",
        "uncompiled_models",
        "stale_sources",
        "models",
    ):
        report.setdefault(key, [])
    for model in report["models"]:
        model.update(
            materialization="table",
            on_schema_change=None,
            operations=[],
            columns_added=[],
            columns_removed=[],
        )
        model.setdefault("acknowledged", False)
    report["summary"] = {
        "total": len(report["models"]),
        **{
            safety: sum(m["safety"] == safety for m in report["models"])
            for safety in ("safe", "warning", "destructive")
        },
    }
    with patch.object(
        server, "_run_cli", return_value=subprocess.CompletedProcess([], 0, json.dumps(report), "")
    ):
        result = server.plan(".")
    assert result["verdict"] == expected
    if report.get("stale_sources") or any(
        m.get("downstream_impacts") for m in report.get("models", [])
    ):
        assert result["refusals"]
