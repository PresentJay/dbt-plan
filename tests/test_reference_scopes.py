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


def test_correlated_subquery_outer_alias_resolves_to_the_enclosing_scope():
    """dbt-plan#335: `o.customer_id` inside EXISTS reads stg_orders, `o.order_id` does not."""
    broken = (
        "SELECT o.order_id FROM stg_orders o WHERE EXISTS "
        "(SELECT 1 FROM dim_customers c WHERE c.customer_id = o.customer_id)"
    )
    healthy = (
        "SELECT o.order_id FROM stg_orders o WHERE EXISTS "
        "(SELECT 1 FROM dim_customers c WHERE c.customer_id = o.order_id)"
    )
    assert columns_read_from(broken, "stg_orders", SCHEMA, dialect="duckdb") == [
        "customer_id",
        "order_id",
    ]
    assert columns_read_from(broken, "dim_customers", SCHEMA, dialect="duckdb") == ["customer_id"]
    assert columns_read_from(healthy, "stg_orders", SCHEMA, dialect="duckdb") == ["order_id"]
    assert columns_read_from(healthy, "dim_customers", SCHEMA, dialect="duckdb") == ["customer_id"]


def test_inner_alias_shadows_the_outer_one_it_reuses():
    """Nearest scope wins: the subquery's `o` is dim_customers, not stg_orders."""
    sql = (
        "SELECT o.order_id FROM stg_orders o WHERE EXISTS "
        "(SELECT 1 FROM dim_customers o WHERE o.customer_id = 1)"
    )
    assert columns_read_from(sql, "stg_orders", SCHEMA, dialect="duckdb") == ["order_id"]
    assert columns_read_from(sql, "dim_customers", SCHEMA, dialect="duckdb") == ["customer_id"]


@pytest.mark.parametrize("prefix", ["", "\ufeff"])
def test_correlated_pair_only_the_true_broken_reference_is_destructive(tmp_path, capsys, prefix):
    """dbt-plan#335, end to end: two children, one broken, one healthy."""
    manifest = project(
        tmp_path,
        before="select 1 as order_id, 2 as customer_id",
        after="select 1 as order_id",
        config={"materialized": "view"},
    )
    manifest["nodes"]["model.bookshop.orders"].pop("unrendered_config")
    broken_sql = (
        "SELECT o.order_id FROM orders o WHERE EXISTS "
        "(SELECT 1 FROM customers c WHERE c.customer_id = o.customer_id)"
    )
    healthy_sql = (
        "SELECT o.order_id FROM orders o WHERE EXISTS "
        "(SELECT 1 FROM customers c WHERE c.customer_id = o.order_id)"
    )
    manifest["nodes"]["model.bookshop.customers"] = {
        "name": "customers",
        "resource_type": "model",
        "original_file_path": "models/customers.sql",
        "config": {"materialized": "table"},
        "depends_on": {"nodes": []},
    }
    for name, _sql in (("broken_child", broken_sql), ("healthy_child", healthy_sql)):
        manifest["nodes"][f"model.bookshop.{name}"] = {
            "name": name,
            "resource_type": "model",
            "original_file_path": f"models/{name}.sql",
            "config": {"materialized": "table"},
            "depends_on": {"nodes": ["model.bookshop.orders", "model.bookshop.customers"]},
        }
    manifest["child_map"] = {
        "model.bookshop.orders": [
            "model.bookshop.broken_child",
            "model.bookshop.healthy_child",
        ],
        "model.bookshop.customers": [
            "model.bookshop.broken_child",
            "model.bookshop.healthy_child",
        ],
    }
    for directory in ("target/compiled/bookshop/models", ".dbt-plan/base/compiled/models"):
        (tmp_path / directory / "customers.sql").write_text(
            "select 1 as customer_id, 2 as tier", encoding="utf-8"
        )
        (tmp_path / directory / "broken_child.sql").write_text(
            prefix + broken_sql, encoding="utf-8"
        )
        (tmp_path / directory / "healthy_child.sql").write_text(
            prefix + healthy_sql, encoding="utf-8"
        )
    save(tmp_path, manifest, True)
    save(tmp_path, manifest)

    code, report = check(tmp_path, capsys)

    assert code == 1
    assert report["summary"]["destructive"] == 1
    broken = [
        impact
        for model in report["models"]
        for impact in model.get("downstream_impacts", [])
        if impact["model_name"] == "broken_child"
    ]
    assert broken and all(impact["risk"] == "broken_ref" for impact in broken)
    assert not any(
        impact["model_name"] == "healthy_child"
        for model in report["models"]
        for impact in model.get("downstream_impacts", [])
    )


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
