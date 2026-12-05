"""Do not mistake an unresolved derived read or a shadowed alias for no read."""

import pytest

from dbt_plan.columns import columns_read_by_relation, columns_read_from
from tests.test_audit24_cli import check, project, save

SCHEMA = {
    "stg_orders": {"order_id": "INT", "customer_id": "INT"},
    "dim_customers": {"customer_id": "INT", "tier": "TEXT"},
}


@pytest.mark.parametrize(
    "sql",
    [
        "WITH orders AS (SELECT * FROM stg_orders) SELECT o.customer_id FROM orders o",
        "SELECT o.customer_id FROM (SELECT * FROM stg_orders) o",
        "WITH orders AS (SELECT * FROM stg_orders), recent AS (SELECT * FROM orders) "
        "SELECT customer_id FROM recent",
    ],
)
def test_explicit_read_through_derived_source_requires_review(sql):
    assert columns_read_by_relation(sql, SCHEMA, dialect="duckdb") is None


def test_alias_reuse_in_another_scope_cannot_hide_a_physical_read():
    sql = (
        "SELECT c.customer_id FROM stg_orders c WHERE EXISTS "
        "(SELECT 1 FROM dim_customers c WHERE c.tier = 'premium')"
    )
    assert columns_read_from(sql, "stg_orders", SCHEMA, dialect="duckdb") == ["customer_id"]
    assert columns_read_from(sql, "dim_customers", SCHEMA, dialect="duckdb") == ["tier"]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM stg_orders",
        "WITH orders AS (SELECT * FROM stg_orders) SELECT * FROM orders",
    ],
)
def test_pure_stars_still_have_no_explicit_column_read(sql):
    assert columns_read_from(sql, "stg_orders", SCHEMA, dialect="duckdb") == []


@pytest.mark.parametrize("prefix", ["", "\ufeff"])
def test_view_column_loss_with_a_cte_reader_is_destructive(tmp_path, capsys, prefix):
    manifest = project(tmp_path, config={"materialized": "view"})
    manifest["nodes"]["model.bookshop.orders"].pop("unrendered_config")
    sql = prefix + "WITH recent AS (SELECT * FROM orders) SELECT r.tax FROM recent r"
    manifest["nodes"]["model.bookshop.reader"] = {
        "name": "reader",
        "resource_type": "model",
        "original_file_path": "models/reader.sql",
        "config": {"materialized": "table"},
        "depends_on": {"nodes": ["model.bookshop.orders"]},
    }
    manifest["child_map"] = {"model.bookshop.orders": ["model.bookshop.reader"]}
    for directory in ("target/compiled/bookshop/models", ".dbt-plan/base/compiled/models"):
        (tmp_path / directory / "reader.sql").write_text(sql, encoding="utf-8")
    save(tmp_path, manifest, True)
    save(tmp_path, manifest)

    code, report = check(tmp_path, capsys)

    assert code == 1
    assert report["summary"]["destructive"] == 1
    assert any(
        impact["model_name"] == "reader" and impact["risk"] == "broken_ref"
        for model in report["models"]
        for impact in model.get("downstream_impacts", [])
    )


def test_correlated_subquery_outer_alias_disambiguation(tmp_path, capsys):
    safe_sql = (
        "SELECT o.order_id FROM orders o "
        "WHERE EXISTS (SELECT 1 FROM customers c WHERE c.customer_id = o.order_id)"
    )
    broken_sql = (
        "SELECT o.order_id FROM orders o "
        "WHERE EXISTS (SELECT 1 FROM customers c WHERE c.customer_id = o.customer_id)"
    )
    shadowed_sql = (
        "SELECT o.order_id FROM orders o "
        "WHERE EXISTS (SELECT 1 FROM customers o WHERE o.customer_id = 1)"
    )
    cte_sql = (
        "WITH c AS (SELECT * FROM customers) "
        "SELECT o.order_id FROM orders o "
        "WHERE EXISTS (SELECT 1 FROM c x WHERE x.customer_id = o.customer_id)"
    )
    schema = {
        "orders": {"order_id": "INT", "customer_id": "INT"},
        "customers": {"customer_id": "INT"},
    }
    assert columns_read_from(safe_sql, "orders", schema, dialect="duckdb") == ["order_id"]
    assert columns_read_from(broken_sql, "orders", schema, dialect="duckdb") == [
        "customer_id",
        "order_id",
    ]
    assert columns_read_from(shadowed_sql, "orders", schema, dialect="duckdb") == ["order_id"]
    assert columns_read_by_relation(cte_sql, schema, dialect="duckdb") is None

    manifest = project(
        tmp_path,
        before="SELECT 1 AS order_id, 2 AS customer_id",
        after="SELECT 1 AS order_id",
        config={"materialized": "view"},
    )
    manifest["nodes"]["model.bookshop.orders"].pop("unrendered_config")
    manifest["nodes"]["model.bookshop.customers"] = {
        "name": "customers",
        "resource_type": "model",
        "original_file_path": "models/customers.sql",
        "config": {"materialized": "table"},
    }
    for name, sql in (("safe_child", safe_sql), ("broken_child", broken_sql)):
        manifest["nodes"][f"model.bookshop.{name}"] = {
            "name": name,
            "resource_type": "model",
            "original_file_path": f"models/{name}.sql",
            "config": {"materialized": "table"},
            "depends_on": {"nodes": ["model.bookshop.orders", "model.bookshop.customers"]},
        }
        for directory in (
            "target/compiled/bookshop/models",
            ".dbt-plan/base/compiled/models",
        ):
            (tmp_path / directory / f"{name}.sql").write_text(sql, encoding="utf-8")
    for directory in (
        "target/compiled/bookshop/models",
        ".dbt-plan/base/compiled/models",
    ):
        (tmp_path / directory / "customers.sql").write_text(
            "SELECT 1 AS customer_id", encoding="utf-8"
        )
    manifest["child_map"] = {
        "model.bookshop.orders": [
            "model.bookshop.safe_child",
            "model.bookshop.broken_child",
        ]
    }
    save(tmp_path, manifest, True)
    save(tmp_path, manifest)

    code, report = check(tmp_path, capsys)
    assert code == 1
    impacts = {
        (impact["model_name"], impact["risk"])
        for model in report["models"]
        for impact in model.get("downstream_impacts", [])
    }
    assert ("broken_child", "broken_ref") in impacts
    assert all(model_name != "safe_child" for model_name, _ in impacts)

