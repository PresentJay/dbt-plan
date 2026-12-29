"""Rewriting a query without changing its output must not change its columns.

Each query has a column list written by hand, and an edit that does change the
output. The rewrites are plain text and never ask SQLGlot what the answer is.
"""

import random
import re
from string import Formatter
from typing import NamedTuple

import pytest

from dbt_plan.columns import extract_columns

SEEDS = range(10)
STEPS = ("rename", "unused_cte", "casing", "comments")
# Each rewrite alone, so a failure names the cause, then all of them together.
REWRITES = [pytest.param((step,), id=step) for step in STEPS] + [pytest.param(STEPS, id="all")]


class Query(NamedTuple):
    # Keywords are upper case and other names lower case. A {name} is internal to
    # the query, so renaming it cannot change the output.
    sql: str
    columns: list[str]
    # A (before, after) edit that drops or renames an output column.
    edit: tuple[str, str]
    edited_columns: list[str]


QUERIES = {
    "explicit_projection": Query(
        "SELECT {o}.order_id, {o}.customer_id AS buyer_id, 'FROM o, book_id' AS note "
        "FROM raw_orders AS {o} WHERE {o}.status = 'PAID  IN FULL'",
        ["order_id", "buyer_id", "note"],
        (", {o}.customer_id AS buyer_id", ""),
        ["order_id", "note"],
    ),
    # The CTE shares its name with an output column and a literal.
    "cte_star": Query(
        "WITH {orders} AS (SELECT order_id, amount AS orders, status FROM raw_orders), "
        "{paid} AS (SELECT * FROM {orders} WHERE status <> 'orders') "
        "SELECT {paid}.* FROM {paid}",
        ["order_id", "orders", "status"],
        ("amount AS orders", "amount AS total"),
        ["order_id", "total", "status"],
    ),
    "nested_subquery": Query(
        "SELECT * FROM (SELECT {i}.book_id, SUM({i}.quantity) AS copies_sold "
        "FROM (SELECT book_id, quantity FROM raw_items WHERE quantity > 0) AS {i} "
        "GROUP BY {i}.book_id) AS {sales}",
        ["book_id", "copies_sold"],
        (", SUM({i}.quantity) AS copies_sold", ""),
        ["book_id"],
    ),
    # The first branch names the output.
    "set_operation": Query(
        "SELECT {o}.order_id AS id, 'online' AS channel FROM raw_orders AS {o} "
        "UNION ALL SELECT {r}.return_id, 'returned' AS reason FROM raw_returns AS {r}",
        ["id", "channel"],
        ("AS channel", "AS source"),
        ["id", "source"],
    ),
    "join": Query(
        "SELECT {c}.customer_id, {c}.full_name AS customer_name, {o}.order_id "
        "FROM raw_customers AS {c} LEFT JOIN raw_orders AS {o} "
        "ON {o}.customer_id = {c}.customer_id",
        ["customer_id", "customer_name", "order_id"],
        (", {o}.order_id", ""),
        ["customer_id", "customer_name"],
    ),
    "window": Query(
        "SELECT {o}.order_id, ROW_NUMBER() OVER "
        "(PARTITION BY {o}.customer_id ORDER BY {o}.order_date) AS order_rank, "
        "SUM({o}.amount) OVER (ORDER BY {o}.order_date "
        "ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS running_total "
        "FROM raw_orders AS {o}",
        ["order_id", "order_rank", "running_total"],
        ("AS order_rank", "AS visit_number"),
        ["order_id", "visit_number", "running_total"],
    ),
}

# These parse, but their column names cannot be read from the SQL alone.
UNKNOWN = {
    "unnamed_expression": (
        "SELECT {o}.order_id, CASE WHEN {o}.amount > 0 THEN 'paid' END FROM raw_orders AS {o}"
    ),
    "star_exclude_from_table": "SELECT {o}.* EXCLUDE (status) FROM raw_orders AS {o}",
}


def _rewrite(template: str, steps: tuple[str, ...], seed: int) -> str:
    rng = random.Random(seed)
    names = sorted({name for _, name, _, _ in Formatter().parse(template) if name})
    renamed = dict(zip(names, rng.sample([f"t{n}" for n in range(100)], len(names)), strict=True))
    sql = template.format(**(renamed if "rename" in steps else {name: name for name in names}))

    if "unused_cte" in steps:
        unused = "WITH unused AS (SELECT 1 AS decoy)"
        sql = f"{unused}, {sql[5:]}" if sql.startswith("WITH ") else f"{unused} {sql}"

    # Matching a whole literal first leaves its contents alone.
    literal = r"('[^']*')"
    if "casing" in steps:
        cases = (str.upper, str.lower, str.capitalize)
        sql = re.sub(
            rf"{literal}|\b[A-Z][A-Z_]*\b",
            lambda match: match[1] or rng.choice(cases)(match[0]),
            sql,
        )
    if "comments" in steps:
        gaps = ("\n\t", " /* , 1 AS decoy */ ", " -- FROM decoy\n")
        # Not inside GROUP BY, ORDER BY or PARTITION BY: SQLGlot 28.0.0, the oldest
        # supported release, cannot parse a comment there, so the columns are unknown.
        sql = re.sub(
            rf"{literal}|\s+(?!(?i:BY)\b)", lambda match: match[1] or rng.choice(gaps), sql
        )
    return sql


def _assert_columns(
    template: str, steps: tuple[str, ...], seed: int, expected: list[str] | None
) -> None:
    sql = _rewrite(template, steps, seed)
    actual = extract_columns(sql)
    assert actual == expected, f"steps={steps} seed={seed}\n{sql}"


@pytest.mark.parametrize("steps", REWRITES)
@pytest.mark.parametrize("query", QUERIES.values(), ids=QUERIES)
def test_rewrites_keep_the_exact_columns(query, steps):
    for seed in SEEDS:
        _assert_columns(query.sql, steps, seed, query.columns)


@pytest.mark.parametrize("steps", REWRITES)
@pytest.mark.parametrize("query", QUERIES.values(), ids=QUERIES)
def test_rewrites_do_not_hide_a_changed_column(query, steps):
    assert query.sql.count(query.edit[0]) == 1
    edited = query.sql.replace(*query.edit)
    for seed in SEEDS:
        _assert_columns(edited, steps, seed, query.edited_columns)


@pytest.mark.parametrize("steps", REWRITES)
@pytest.mark.parametrize("template", UNKNOWN.values(), ids=UNKNOWN)
def test_rewrites_do_not_make_unknown_columns_known(template, steps):
    for seed in SEEDS:
        _assert_columns(template, steps, seed, None)


def test_a_wrong_expectation_fails_and_shows_how_to_reproduce_it():
    with pytest.raises(AssertionError, match=r"seed=3\n(?s:.*)raw_orders"):
        _assert_columns(QUERIES["cte_star"].sql, STEPS, 3, ["order_id", "orders"])


@pytest.mark.parametrize(
    ("step", "expected"),
    [
        ("rename", "SELECT t49.id AS o, 'o  AS' AS x FROM raw_o AS t49"),
        (
            "unused_cte",
            "WITH unused AS (SELECT 1 AS decoy) SELECT o.id AS o, 'o  AS' AS x FROM raw_o AS o",
        ),
        ("casing", None),
        ("comments", None),
    ],
)
def test_each_rewrite_changes_only_what_it_names(step, expected):
    template = "SELECT {o}.id AS o, 'o  AS' AS x FROM raw_o AS {o}"
    original = template.format(o="o")
    rewritten = _rewrite(template, (step,), 0)

    assert rewritten != original
    assert rewritten == _rewrite(template, (step,), 0)
    if expected is not None:
        assert rewritten == expected
        return
    assert "'o  AS'" in rewritten
    if step == "casing":
        assert rewritten.lower() == original.lower()
    else:
        without_comments = re.sub(r"/\*.*?\*/|--.*", "", rewritten)
        assert without_comments.split() == original.split()
