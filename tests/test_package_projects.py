"""A dbt package that ships models must not stop dbt-plan from running.

dbt compiles every package into `target/compiled/<package>/models/`, so a project
depending on elementary, dbt_project_evaluator, dbt_artifacts or anything else
with models has more than one directory there. `_find_compiled_dir` treated that
as unresolvable and aborted, which meant dbt-plan could not run on such a project
at all -- and the error told the user to pass `--project-dir`, which points at the
dbt project and therefore changes nothing.

The manifest says which project owns the target directory, and dbt-plan already
trusts that field: `build_node_index` uses `metadata.project_name` to keep package
models out of the index. This makes the file side agree with the manifest side.
"""

from __future__ import annotations

import json

import pytest

from dbt_plan.cli import _find_compiled_dir
from tests.test_dbt_e2e import _dbt_plan


def _sql(path, body="SELECT 1 AS a"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def _manifest(target, project_name, nodes=None):
    target.mkdir(parents=True, exist_ok=True)
    (target / "manifest.json").write_text(
        json.dumps(
            {"nodes": nodes or {}, "child_map": {}, "metadata": {"project_name": project_name}}
        ),
        encoding="utf-8",
    )


@pytest.mark.parametrize("with_python", [False, True], ids=["sql-only", "mixed"])
def test_package_named_models_keeps_root_sql(tmp_path, with_python):
    target = tmp_path / "target"
    compiled = target / "compiled"
    root_sql = compiled / "review/models/orders.sql"
    package_sql = compiled / "models/models/orders.sql"
    _sql(root_sql, "SELECT id, doomed FROM raw")
    _sql(package_sql, "SELECT id FROM raw_pkg")
    nodes = {
        "model.review.orders": {
            "name": "orders",
            "config": {"materialized": "incremental", "on_schema_change": "sync_all_columns"},
            "original_file_path": "models/orders.sql",
        },
        "model.models.orders": {"name": "orders", "original_file_path": "models/orders.sql"},
    }
    if with_python:
        python_path = "models/models/forecast.py"
        _sql(compiled / python_path, "def model(dbt, session): pass")
        nodes["model.review.forecast"] = {
            "name": "forecast",
            "language": "python",
            "original_file_path": python_path,
        }
        nodes["model.models.forecast"] = {
            "name": "forecast",
            "language": "python",
            "original_file_path": "models/forecast.py",
        }
    _manifest(target, "review", nodes)

    project = ["--project-dir", str(tmp_path)]
    stats = _dbt_plan(["stats", *project])
    assert stats.returncode == 0, stats.stderr
    assert "Model SQL present: 1/1 SQL model(s)" in stats.stdout
    assert "Missing model SQL" not in stats.stdout
    if with_python:
        assert "Manifest-only model nodes: 1" in stats.stdout

    snapshot = _dbt_plan(["snapshot", *project])
    assert snapshot.returncode == 0, snapshot.stderr
    baseline = tmp_path / ".dbt-plan/base/compiled"
    assert list(baseline.rglob("*.sql")) == [baseline / "models/orders.sql"]
    assert (baseline / "models/orders.sql").read_bytes() == root_sql.read_bytes()

    check = ["check", "--format", "text", *project]
    _sql(package_sql, "SELECT id, extra FROM raw_pkg")
    unchanged = _dbt_plan(check)
    assert unchanged.returncode == 0, unchanged.stdout + unchanged.stderr

    _sql(root_sql, "SELECT id FROM raw")
    dropped = _dbt_plan(check)
    assert dropped.returncode == 1, dropped.stdout + dropped.stderr
    assert "DROP COLUMN" in dropped.stdout and "doomed" in dropped.stdout


def test_flat_model_paths_can_include_project_name(tmp_path):
    target = tmp_path / "target"
    compiled = target / "compiled"
    paths = {
        "orders": "review/orders.sql",
        "items": "review/models/items.sql",
        "catalog": "models/catalog.sql",
    }
    for path in paths.values():
        _sql(compiled / path)
    _manifest(
        target,
        "review",
        {
            f"model.review.{name}": {"name": name, "original_file_path": path}
            for name, path in paths.items()
        },
    )

    project = ["--project-dir", str(tmp_path)]
    stats = _dbt_plan(["stats", *project])
    assert stats.returncode == 0, stats.stderr
    assert "Model SQL present: 3/3 SQL model(s)" in stats.stdout
    snapshot = _dbt_plan(["snapshot", *project])
    assert snapshot.returncode == 0, snapshot.stderr
    baseline = tmp_path / ".dbt-plan/base/compiled"
    assert {file.relative_to(baseline).as_posix() for file in baseline.rglob("*.sql")} == set(
        paths.values()
    )


@pytest.mark.parametrize("schema_dir", ["schema.yml", "schema.yaml"])
def test_sql_below_yaml_directory_is_not_layout_evidence(tmp_path, schema_dir):
    target = tmp_path / "target"
    compiled = target / "compiled"
    excluded = f"models/{schema_dir}/forecast.sql"
    _sql(compiled / excluded)
    _sql(compiled / "review/models/orders.SQL")
    _manifest(
        target,
        "review",
        {
            "model.review.orders": {"name": "orders", "original_file_path": r"models\orders.SQL"},
            "model.review.forecast": {"name": "forecast", "original_file_path": excluded},
        },
    )

    assert _find_compiled_dir(target) == (compiled / "review", ("models",))


class TestPackagesNoLongerBlock:
    def test_the_root_project_is_chosen_by_name(self, tmp_path):
        target = tmp_path / "target"
        _sql(target / "compiled" / "my_project" / "models" / "m.sql")
        _sql(target / "compiled" / "elementary" / "models" / "e.sql")
        _manifest(target, "my_project")

        assert _find_compiled_dir(target) == (target / "compiled" / "my_project", ("models",))

    def test_it_works_regardless_of_alphabetical_order(self, tmp_path):
        """`elementary` sorts before `my_project`; picking the first would be luck."""
        target = tmp_path / "target"
        _sql(target / "compiled" / "aaa_package" / "models" / "a.sql")
        _sql(target / "compiled" / "zzz_project" / "models" / "z.sql")
        _manifest(target, "zzz_project")

        assert _find_compiled_dir(target) == (target / "compiled" / "zzz_project", ("models",))

    def test_several_packages_are_fine(self, tmp_path):
        target = tmp_path / "target"
        for name in ("elementary", "dbt_artifacts", "dbt_project_evaluator", "my_project"):
            _sql(target / "compiled" / name / "models" / "m.sql")
        _manifest(target, "my_project")

        assert _find_compiled_dir(target) == (target / "compiled" / "my_project", ("models",))


class TestItStillRefusesWhenItCannotTell:
    """Guessing which project to check would be worse than stopping."""

    def test_no_manifest_still_raises(self, tmp_path):
        target = tmp_path / "target"
        _sql(target / "compiled" / "proj_a" / "models" / "m.sql")
        _sql(target / "compiled" / "proj_b" / "models" / "m.sql")

        with pytest.raises(ValueError, match="Multiple dbt projects"):
            _find_compiled_dir(target)

    def test_a_manifest_naming_none_of_them_raises(self, tmp_path):
        target = tmp_path / "target"
        _sql(target / "compiled" / "proj_a" / "models" / "m.sql")
        _sql(target / "compiled" / "proj_b" / "models" / "m.sql")
        _manifest(target, "some_other_project")

        with pytest.raises(ValueError, match="Multiple dbt projects"):
            _find_compiled_dir(target)

    def test_an_unreadable_manifest_raises_rather_than_crashing(self, tmp_path):
        target = tmp_path / "target"
        _sql(target / "compiled" / "proj_a" / "models" / "m.sql")
        _sql(target / "compiled" / "proj_b" / "models" / "m.sql")
        target.mkdir(parents=True, exist_ok=True)
        (target / "manifest.json").write_text("{not json", encoding="utf-8")

        with pytest.raises(ValueError, match="Multiple dbt projects"):
            _find_compiled_dir(target)

    def test_the_error_does_not_suggest_project_dir(self, tmp_path):
        """It used to, and it does not work: the directories are inside that project."""
        target = tmp_path / "target"
        _sql(target / "compiled" / "proj_a" / "models" / "m.sql")
        _sql(target / "compiled" / "proj_b" / "models" / "m.sql")

        with pytest.raises(ValueError) as err:
            _find_compiled_dir(target)

        message = str(err.value)
        assert "proj_a" in message and "proj_b" in message
        assert "--project-dir" not in message
        assert "manifest.json" in message


class TestTheOrdinaryCaseIsUntouched:
    def test_a_single_project_needs_no_manifest(self, tmp_path):
        """The common path must not start requiring a manifest to be parsed."""
        target = tmp_path / "target"
        _sql(target / "compiled" / "my_project" / "models" / "m.sql")

        assert _find_compiled_dir(target) == (target / "compiled" / "my_project", ("models",))

    def test_flat_layout_is_unaffected(self, tmp_path):
        target = tmp_path / "target"
        _sql(target / "compiled" / "models" / "m.sql")

        assert _find_compiled_dir(target) == (target / "compiled", ("models",))


class TestEndToEnd:
    def test_snapshot_and_check_run_with_a_package_present(self, tmp_path, capsys):
        import argparse

        from dbt_plan.cli import _do_check, _do_snapshot

        target = tmp_path / "target"
        models = target / "compiled" / "my_project" / "models"
        _sql(models / "fct_orders.sql", "SELECT order_id, amount FROM raw")
        _sql(target / "compiled" / "elementary" / "models" / "e.sql")
        (target / "manifest.json").write_text(
            json.dumps(
                {
                    "nodes": {
                        "model.my_project.fct_orders": {
                            "name": "fct_orders",
                            "config": {
                                "materialized": "incremental",
                                "on_schema_change": "sync_all_columns",
                                "enabled": True,
                            },
                            "columns": {},
                        }
                    },
                    "child_map": {},
                    "metadata": {"project_name": "my_project"},
                }
            ),
            encoding="utf-8",
        )

        _do_snapshot(argparse.Namespace(project_dir=str(tmp_path), target_dir="target"))
        _sql(models / "fct_orders.sql", "SELECT order_id FROM raw")
        capsys.readouterr()

        code = _do_check(
            argparse.Namespace(
                project_dir=str(tmp_path),
                target_dir="target",
                base_dir=".dbt-plan/base",
                manifest=None,
                format="text",
                no_color=True,
                select=None,
                verbose=False,
                dialect="duckdb",
            )
        )

        out = capsys.readouterr().out
        assert code == 1, out
        assert "DROP COLUMN" in out and "amount" in out
