"""`--select` with dbt's graph operators.

It used to be an exact set-membership test, so anyone reaching for a flag spelled
`--select` on a dbt tool got the one meaning dbt gives it that dbt-plan supported.
`fct_orders+` matched nothing and the run reported "no changed models" for a
filter the author believed was broader.

Only the three operators dbt-plan already holds the graph for are supported.
`tag:` and `path:` are reported rather than silently matching nothing, because a
`--select` narrower than intended hides findings.
"""

from __future__ import annotations

import pytest

from dbt_plan.cli import _expand_selection
from dbt_plan.manifest import build_model_id_index

# stg_orders -> dim_books -> rpt_top_books, and stg_orders -> fct_orders
_CHILD_MAP = {
    "model.p.stg_orders": ["model.p.dim_books", "model.p.fct_orders", "test.p.not_null.abc"],
    "model.p.dim_books": ["model.p.rpt_top_books"],
    "model.p.fct_orders": [],
    "model.p.rpt_top_books": [],
}
_NODE_INDEX = build_model_id_index(
    {
        "metadata": {"project_name": "p"},
        "nodes": {
            f"model.p.{name}": {"name": name, "path": f"{name}.sql", "config": {}}
            for name in ("stg_orders", "dim_books", "fct_orders", "rpt_top_books")
        },
    }
)


def _select(terms):
    return _expand_selection(terms, _CHILD_MAP, _NODE_INDEX)


class TestGraphOperators:
    def test_a_bare_name_is_that_model_alone(self):
        assert _select("dim_books") == ({"dim_books"}, [])

    def test_trailing_plus_takes_everything_downstream(self):
        """The one that earns its keep: this model and what it breaks."""
        selected, _ = _select("stg_orders+")
        assert selected == {"stg_orders", "dim_books", "fct_orders", "rpt_top_books"}

    def test_leading_plus_takes_everything_upstream(self):
        selected, _ = _select("+rpt_top_books")
        assert selected == {"rpt_top_books", "dim_books", "stg_orders"}

    def test_both_ends_take_the_whole_line_through_the_model(self):
        selected, _ = _select("+dim_books+")
        assert selected == {"dim_books", "stg_orders", "rpt_top_books"}

    def test_non_model_children_are_not_selected(self):
        """A test node is downstream, but `--select` filters the changed *models*."""
        selected, _ = _select("stg_orders+")
        assert not any(name.startswith("not_null") for name in selected)

    def test_terms_are_unioned(self):
        selected, _ = _select("fct_orders, +dim_books")
        assert selected == {"fct_orders", "dim_books", "stg_orders"}

    def test_a_leaf_with_a_plus_is_just_itself(self):
        assert _select("rpt_top_books+") == ({"rpt_top_books"}, [])

    def test_a_name_not_in_the_manifest_still_selects_itself(self):
        """Keep the unresolved name so the caller rejects it rather than reporting no changes."""
        assert _select("typo_model+") == ({"typo_model"}, [])

    @pytest.mark.parametrize("term", ["", "  ", "+", "++", "dim_books,", ",dim_books"])
    def test_empty_terms_are_rejected(self, term):
        assert _select(term)[1]


class TestUnsupportedSelectors:
    @pytest.mark.parametrize(
        "term",
        [
            "tag:nightly",
            "path:models/staging",
            "staging.*",
            "fct_orders+2",
            "2+dim_books",
            "@fct_orders",
            "dim_books++",
            "++dim_books",
            "dim_books fct_orders",
            "dim?",
            "dim[12]",
        ],
    )
    def test_they_are_reported_rather_than_matching_nothing(self, term):
        """Silently matching nothing is how a filter hides findings."""
        selected, unsupported = _select(term)
        assert selected == set()
        assert unsupported == [term]

    def test_the_supported_half_of_a_mixed_filter_still_runs(self):
        selected, unsupported = _select("dim_books, tag:nightly")
        assert selected == {"dim_books"}
        assert unsupported == ["tag:nightly"]


class TestCompiledNames:
    @pytest.fixture
    def index(self):
        return build_model_id_index(
            {
                "metadata": {"project_name": "p"},
                "nodes": {
                    "model.p.orders.v1": {
                        "name": "orders",
                        "version": 1,
                        "path": "orders_v1.sql",
                        "config": {},
                    },
                    "model.p.orders.v2": {
                        "name": "orders",
                        "version": 2,
                        "path": "orders_current.sql",
                        "config": {},
                    },
                    "model.p.reader": {"name": "reader", "path": "reader.sql", "config": {}},
                },
            }
        )

    @pytest.mark.parametrize("term", ["orders_current", "orders_v2"])
    def test_explicit_version_and_defined_in_alias_use_compiled_stem(self, index, term):
        assert _expand_selection(term, {}, index) == ({"orders_current"}, [])

    def test_graph_resolves_node_id_back_to_the_actual_compiled_stem(self, index):
        graph = {
            "model.p.orders.v1": ["model.p.orders.v2"],
            "model.p.orders.v2": ["model.p.reader"],
        }
        assert _expand_selection("orders_v1+", graph, index) == (
            {"orders_v1", "orders_current", "reader"},
            [],
        )
        assert _expand_selection("+reader", graph, index) == (
            {"orders_v1", "orders_current", "reader"},
            [],
        )

    def test_version_family_is_not_implicitly_expanded(self, index):
        # The caller rejects this unresolved name and explains explicit version selection.
        assert _expand_selection("orders", {}, index) == ({"orders"}, [])


class TestCombiningMarks:
    """Exact compiled stems may carry combining marks (#379).

    dbt accepts a model file named ``cafe\\u0301.sql`` (ASCII e + U+0301), but
    the selector only allowed Python word characters and hyphens, so the exact
    stem was rejected with exit 3. Names match exactly, never normalized: an
    NFC stem and an NFD stem are separate models.
    """

    _NFD = "cafe\u0301"  # e + U+0301
    _NFC = "caf\u00e9"  # single code point U+00E9

    @pytest.fixture
    def index(self):
        return build_model_id_index(
            {
                "metadata": {"project_name": "p"},
                "nodes": {
                    f"model.p.{name}": {"name": name, "path": f"{name}.sql", "config": {}}
                    for name in (self._NFD, self._NFC)
                },
            }
        )

    def test_nfd_stem_selects_the_nfd_model(self, index):
        assert _expand_selection(self._NFD, {}, index) == ({self._NFD}, [])

    def test_nfc_stem_selects_the_nfc_model(self, index):
        assert _expand_selection(self._NFC, {}, index) == ({self._NFC}, [])

    def test_the_two_forms_stay_separate_models(self, index):
        """Selecting one form must not also select the other."""
        assert _expand_selection(self._NFD, {}, index)[0] == {self._NFD}
        assert _expand_selection(self._NFC, {}, index)[0] == {self._NFC}

    def test_combining_mark_term_with_a_graph_operator(self, index):
        graph = {f"model.p.{self._NFD}": ["model.p.reader"]}
        index_with_reader = build_model_id_index(
            {
                "metadata": {"project_name": "p"},
                "nodes": {
                    f"model.p.{self._NFD}": {
                        "name": self._NFD,
                        "path": f"{self._NFD}.sql",
                        "config": {},
                    },
                    "model.p.reader": {"name": "reader", "path": "reader.sql", "config": {}},
                },
            }
        )
        assert _expand_selection(f"{self._NFD}+", graph, index_with_reader) == (
            {self._NFD, "reader"},
            [],
        )

    def test_combining_mark_term_unions_with_another_term(self, index):
        selected, unsupported = _expand_selection(f"{self._NFD}, {self._NFC}", {}, index)
        assert selected == {self._NFD, self._NFC}
        assert unsupported == []

    def test_run_syntax_check_accepts_a_combining_mark_term(self):
        """`run` validates syntax with empty indexes before compiling."""
        assert _expand_selection(self._NFD, {}, {}) == ({self._NFD}, [])
