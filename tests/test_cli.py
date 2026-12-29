"""Tests for CLI entry points — snapshot and check subcommands."""

import json
from collections import Counter
from unittest.mock import patch

import pytest

from dbt_plan import cli, diff, predictor
from dbt_plan.cli import _do_check, _do_snapshot, main


def _make_project(tmp_path, *, models_sql=None, manifest=None, base_sql=None, base_manifest=None):
    """Helper to set up a fake dbt project structure for CLI tests.

    Returns:
        project_dir Path
    """
    project_dir = tmp_path / "project"
    project_dir.mkdir()

    # target/compiled/{proj}/models/
    target = project_dir / "target"
    compiled = target / "compiled" / "my_project" / "models"
    compiled.mkdir(parents=True)
    if models_sql:
        for name, sql in models_sql.items():
            (compiled / f"{name}.sql").write_text(sql)

    # manifest.json
    if manifest is not None:
        (target / "manifest.json").write_text(json.dumps(manifest))

    # base snapshot
    if base_sql is not None:
        base_compiled = project_dir / ".dbt-plan" / "base" / "compiled"
        base_compiled.mkdir(parents=True)
        for name, sql in base_sql.items():
            (base_compiled / f"{name}.sql").write_text(sql)

    if base_manifest is not None:
        base_dir = project_dir / ".dbt-plan" / "base"
        base_dir.mkdir(parents=True, exist_ok=True)
        (base_dir / "manifest.json").write_text(json.dumps(base_manifest))

    return project_dir


def _make_check_args(
    project_dir, fmt="text", no_color=True, manifest=None, select=None, max_cascade_lines=None
):
    """Build an argparse.Namespace for _do_check."""
    import argparse

    return argparse.Namespace(
        project_dir=str(project_dir),
        target_dir="target",
        base_dir=".dbt-plan/base",
        manifest=manifest,
        format=fmt,
        no_color=no_color,
        select=select,
        verbose=False,
        dialect=None,
        max_cascade_lines=max_cascade_lines,
    )


def _make_snapshot_args(project_dir, target_dir="target"):
    import argparse

    return argparse.Namespace(
        project_dir=str(project_dir),
        target_dir=target_dir,
    )


def test_check_reuses_compiled_paths_and_baseline_relation_index(tmp_path, capsys):
    before, after = "SELECT 1 AS id, 2 AS amount", "SELECT 1 AS id"
    model = {
        "name": "orders",
        "config": {"materialized": "incremental"},
        "unrendered_config": {"on_schema_change": "sync_all_columns"},
    }
    project = _make_project(
        tmp_path,
        models_sql={"orders": after},
        base_sql={"orders": before},
        manifest={"nodes": {"model.p.orders": {**model, "compiled_code": after}}},
        base_manifest={"nodes": {"model.p.orders": {**model, "compiled_code": before}}},
    )
    scans = Counter()
    iter_model_sql = diff.iter_model_sql

    def count_model_scans(root, model_dirs):
        scans[root] += 1
        return iter_model_sql(root, model_dirs)

    with (
        patch.object(diff, "iter_model_sql", count_model_scans),
        patch.object(cli, "_build_relation_index", wraps=cli._build_relation_index) as relations,
    ):
        assert _do_check(_make_check_args(project, fmt="json")) == 1

    report = json.loads(capsys.readouterr().out)
    assert report["models"][0]["columns_removed"] == ["amount"]
    assert report["models"][0]["safety"] == "destructive"
    assert scans[project / "target/compiled/my_project"] <= 2
    assert scans[project / ".dbt-plan/base/compiled"] <= 2
    assert relations.call_count == 2


def test_check_reuses_a_shared_contract_and_keeps_each_roots_impact(tmp_path, capsys):
    parents = {"left_orders": "model.p.left_orders", "right_orders": "model.p.right_orders"}
    dependent = "model.p.down"
    down_sql = "SELECT l.*, r.* FROM left_orders l CROSS JOIN right_orders r"
    before = {
        "left_orders": "SELECT 1 AS left_id, 2 AS left_amount",
        "right_orders": "SELECT 1 AS right_id, 2 AS right_amount",
        "down": down_sql,
    }
    after = {
        "left_orders": "SELECT 1 AS left_id",
        "right_orders": "SELECT 1 AS right_id",
        "down": down_sql,
    }

    def manifest(sql):
        return {
            "metadata": {"project_name": "p"},
            "nodes": {
                **{
                    nid: {
                        "name": name,
                        "compiled_code": sql[name],
                        "config": {"materialized": "view"},
                    }
                    for name, nid in parents.items()
                },
                dependent: {
                    "name": "down",
                    "compiled_code": sql["down"],
                    "config": {"materialized": "table", "contract": {"enforced": True}},
                    "columns": {
                        name: {} for name in ("left_id", "right_id", "left_amount", "right_amount")
                    },
                    "depends_on": {"nodes": list(parents.values())},
                },
            },
            "child_map": {nid: [dependent] for nid in parents.values()},
        }

    project = _make_project(
        tmp_path,
        base_sql=before,
        models_sql=after,
        base_manifest=manifest(before),
        manifest=manifest(after),
    )
    with patch.object(predictor, "apply_contract", wraps=predictor.apply_contract) as contracts:
        assert _do_check(_make_check_args(project, fmt="json")) == 2

    report = json.loads(capsys.readouterr().out)
    assert [model["model_name"] for model in report["models"]] == list(parents)
    for model in report["models"]:
        assert any(
            impact["model_name"] == "down" and impact["risk"] == "contract_violation"
            for impact in model["downstream_impacts"]
        )
    assert sum(call.args[1].node_id == dependent for call in contracts.call_args_list) == 1


def _make_cascade_project(tmp_path, n_children=12):
    """A project where `orders` drops a column and n children inherit it via SELECT *.

    Each child is incremental + sync_all_columns, so the inherited drop is a
    reported impact rather than a harmless rebuild (a view child loses nothing).
    Manifests are backdated so the compiled SQL counts as current for the
    cascade filter, which otherwise drops children whose files predate the
    manifest by more than a second.
    """
    import os
    import time

    before = {"orders": "SELECT 1 AS id, 2 AS amount"}
    after = {"orders": "SELECT 1 AS id"}
    # Fully-qualified relation, as dbt-compiled SQL has it: a bare table name
    # does not resolve through the ref() column expansion, so the inherited
    # drop degrades to an unresolved inherited_change warning.
    children = {
        f"child_{i:02d}": 'SELECT * FROM "db"."schema"."orders"' for i in range(n_children)
    }
    before.update(children)
    after.update(children)

    def manifest(sql):
        nodes = {
            "model.p.orders": {
                "name": "orders",
                "compiled": True,
                "compiled_code": sql["orders"],
                "relation_name": '"db"."schema"."orders"',
                "config": {"materialized": "incremental"},
                "unrendered_config": {"on_schema_change": "sync_all_columns"},
            }
        }
        child_map = {"model.p.orders": []}
        for name, code in children.items():
            nid = f"model.p.{name}"
            nodes[nid] = {
                "name": name,
                "compiled": True,
                "compiled_code": code,
                "relation_name": f'"db"."schema"."{name}"',
                "config": {"materialized": "incremental"},
                "unrendered_config": {"on_schema_change": "sync_all_columns"},
                "depends_on": {"nodes": ["model.p.orders"]},
            }
            child_map["model.p.orders"].append(nid)
        return {"metadata": {"project_name": "p"}, "nodes": nodes, "child_map": child_map}

    project = _make_project(
        tmp_path,
        base_sql=before,
        models_sql=after,
        base_manifest=manifest(before),
        manifest=manifest(after),
    )
    old = time.time() - 60
    for manifest_path in (
        project / "target" / "manifest.json",
        project / ".dbt-plan" / "base" / "manifest.json",
    ):
        os.utime(manifest_path, (old, old))
    return project


class TestMaxCascadeLines:
    """#102: the cascade line cap is configurable (CLI > env > file > default 10)."""

    def test_default_cap_is_ten(self, tmp_path, capsys):
        project = _make_cascade_project(tmp_path)
        assert _do_check(_make_check_args(project)) == 1
        out = capsys.readouterr().out
        assert out.count(">> ") == 11  # 10 impacts + the held-back line
        assert ">> ... and 2 more -- use --format json for all of them" in out

    def test_config_file_cap(self, tmp_path, capsys):
        project = _make_cascade_project(tmp_path)
        (project / ".dbt-plan.yml").write_text("max_cascade_lines: 3\n")
        assert _do_check(_make_check_args(project)) == 1
        out = capsys.readouterr().out
        assert out.count(">> ") == 4  # 3 impacts + the held-back line
        assert ">> ... and 9 more -- use --format json for all of them" in out

    def test_cli_flag_beats_env_and_file(self, tmp_path, capsys, monkeypatch):
        project = _make_cascade_project(tmp_path)
        (project / ".dbt-plan.yml").write_text("max_cascade_lines: 3\n")
        monkeypatch.setenv("DBT_PLAN_MAX_CASCADE_LINES", "5")
        assert _do_check(_make_check_args(project, max_cascade_lines=2)) == 1
        out = capsys.readouterr().out
        assert out.count(">> ") == 3
        assert ">> ... and 10 more -- use --format json for all of them" in out

    def test_env_beats_file(self, tmp_path, capsys, monkeypatch):
        project = _make_cascade_project(tmp_path)
        (project / ".dbt-plan.yml").write_text("max_cascade_lines: 3\n")
        monkeypatch.setenv("DBT_PLAN_MAX_CASCADE_LINES", "5")
        assert _do_check(_make_check_args(project)) == 1
        out = capsys.readouterr().out
        assert out.count(">> ") == 6
        assert ">> ... and 7 more -- use --format json for all of them" in out

    def test_zero_from_cli_shows_everything(self, tmp_path, capsys):
        project = _make_cascade_project(tmp_path)
        assert _do_check(_make_check_args(project, max_cascade_lines=0)) == 1
        out = capsys.readouterr().out
        assert out.count(">> ") == 12
        assert "more -- use --format json" not in out

    def test_negative_cli_value_is_an_error(self, tmp_path, capsys):
        project = _make_cascade_project(tmp_path)
        assert _do_check(_make_check_args(project, max_cascade_lines=-1)) == 3
        assert "max-cascade-lines" in capsys.readouterr().err

    def test_json_is_complete_under_a_cap(self, tmp_path, capsys):
        project = _make_cascade_project(tmp_path)
        (project / ".dbt-plan.yml").write_text("max_cascade_lines: 3\n")
        assert _do_check(_make_check_args(project, fmt="json")) == 1
        report = json.loads(capsys.readouterr().out)
        assert len(report["models"][0]["downstream_impacts"]) == 12

    def test_github_format_honours_the_cap(self, tmp_path, capsys):
        project = _make_cascade_project(tmp_path)
        (project / ".dbt-plan.yml").write_text("max_cascade_lines: 3\n")
        assert _do_check(_make_check_args(project, fmt="github")) == 1
        out = capsys.readouterr().out
        assert out.count("INHERITED_DROP") == 3
        assert "- ... and 9 more -- use `--format json` for all of them" in out

    def test_cli_flag_via_argv(self, tmp_path, capsys):
        project = _make_cascade_project(tmp_path)
        with (
            patch(
                "sys.argv",
                ["dbt-plan", "check", "--project-dir", str(project), "--max-cascade-lines", "3"],
            ),
            pytest.raises(SystemExit) as error,
        ):
            main()
        assert error.value.code == 1
        out = capsys.readouterr().out
        assert out.count(">> ") == 4
        assert ">> ... and 9 more -- use --format json for all of them" in out


@pytest.mark.parametrize(
    ("command", "message"),
    [("check", "Could not read configuration"), ("init", "Config already exists")],
)
def test_dangling_project_config_link_is_an_error(
    tmp_path, capsys, make_symlink, command, message
):
    manifest = {"nodes": {"model.p.orders": {"name": "orders", "config": {}}}}
    sql = {"orders": "select 1 as id"}
    project = _make_project(
        tmp_path, models_sql=sql, base_sql=sql, manifest=manifest, base_manifest=manifest
    )
    destination = tmp_path / "shared settings.yml"
    link = project / ".dbt-plan.yml"
    make_symlink(link, destination)

    with (
        patch("sys.argv", ["dbt-plan", command, "--project-dir", str(project)]),
        pytest.raises(SystemExit) as error,
    ):
        main()

    output = capsys.readouterr()
    assert error.value.code == 3
    assert output.out == "" and message in output.err
    assert str(link) in output.err
    assert link.is_symlink() and not destination.exists()
    assert not (project / ".gitignore").exists()


class TestSnapshotPathValidation:
    def test_snapshot_rejects_base_dir_escaping_project(self, tmp_path, capsys, make_symlink):
        """Snapshot aborts if base_dir resolves outside project directory."""
        project_dir = tmp_path / "project"
        project_dir.mkdir()

        # Create compiled SQL so we get past the first check
        compiled = project_dir / "target" / "compiled" / "proj" / "models"
        compiled.mkdir(parents=True)
        (compiled / "m.sql").write_text("SELECT 1")

        # Create a symlink that escapes the project dir
        escape_target = tmp_path / "outside"
        escape_target.mkdir()
        base_dir = project_dir / ".dbt-plan" / "base"
        base_dir.parent.mkdir(parents=True, exist_ok=True)
        make_symlink(base_dir, escape_target, target_is_directory=True)

        args = _make_snapshot_args(project_dir)
        with pytest.raises(SystemExit) as exc_info:
            _do_snapshot(args)
        assert exc_info.value.code == 3
        assert "snapshot base directory escapes project directory" in capsys.readouterr().err

    def test_snapshot_rejects_base_dir_resolving_to_project(self, tmp_path, make_symlink):
        """Snapshot must not delete the project when base_dir resolves to it."""
        project_dir = tmp_path / "project"
        project_dir.mkdir()

        compiled = project_dir / "target" / "compiled" / "proj" / "models"
        compiled.mkdir(parents=True)
        (compiled / "m.sql").write_text("SELECT 1")

        base_dir = project_dir / ".dbt-plan" / "base"
        base_dir.parent.mkdir(parents=True, exist_ok=True)
        make_symlink(base_dir, project_dir, target_is_directory=True)

        args = _make_snapshot_args(project_dir)
        with pytest.raises(SystemExit) as exc_info:
            _do_snapshot(args)
        assert exc_info.value.code == 3
        assert project_dir.exists()

    def test_snapshot_missing_manifest_refuses(self, tmp_path, capsys):
        """Snapshot names the configured directory when manifest.json is missing."""
        project_dir = tmp_path / "project"
        project_dir.mkdir()

        target = project_dir / "build"
        compiled = target / "compiled" / "proj" / "models"
        compiled.mkdir(parents=True)
        (compiled / "m.sql").write_text("SELECT 1")
        # No manifest.json created

        args = _make_snapshot_args(project_dir, target_dir="build")
        with pytest.raises(SystemExit) as exc:
            _do_snapshot(args)
        assert exc.value.code == 3

        captured = capsys.readouterr()
        assert f"manifest.json not found in {target}" in captured.err
        assert "dbt compile" in captured.err
        assert "Snapshot saved to" not in captured.err
        assert "Snapshot saved to" not in captured.out
        assert not (project_dir / ".dbt-plan/base").exists()

    def test_snapshot_happy_path(self, tmp_path, capsys):
        """Snapshot copies compiled SQL + manifest to .dbt-plan/base/."""
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        compiled = project_dir / "target" / "compiled" / "proj" / "models"
        compiled.mkdir(parents=True)
        (compiled / "m.sql").write_text("SELECT 1")
        (project_dir / "target" / "manifest.json").write_text('{"nodes":{}}')

        args = _make_snapshot_args(project_dir)
        _do_snapshot(args)

        captured = capsys.readouterr()
        assert "Snapshot saved to" in captured.err
        assert "Snapshot saved to" not in captured.out
        base = project_dir / ".dbt-plan" / "base"
        assert (base / "compiled" / "models" / "m.sql").exists()
        assert (base / "manifest.json").exists()

    def test_snapshot_overwrites_existing(self, tmp_path, capsys):
        """Running snapshot twice overwrites the first snapshot."""
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        compiled = project_dir / "target" / "compiled" / "proj" / "models"
        compiled.mkdir(parents=True)
        (compiled / "m.sql").write_text("SELECT 1")
        (project_dir / "target" / "manifest.json").write_text('{"nodes":{}}')

        args = _make_snapshot_args(project_dir)
        _do_snapshot(args)
        # Modify and re-snapshot
        (compiled / "m.sql").write_text("SELECT 2")
        _do_snapshot(args)

        base = project_dir / ".dbt-plan" / "base"
        assert (base / "compiled" / "models" / "m.sql").read_text(encoding="utf-8") == "SELECT 2"

    def test_snapshot_no_compiled_sql_exits_3(self, tmp_path):
        """Snapshot exits 3 when no compiled SQL exists."""
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        (project_dir / "target").mkdir()

        args = _make_snapshot_args(project_dir)
        with pytest.raises(SystemExit) as exc_info:
            _do_snapshot(args)
        assert exc_info.value.code == 3


class TestFindCompiledDir:
    def test_flat_layout(self, tmp_path):
        """Flat layout: target/compiled/models/ without project subdir."""
        from dbt_plan.cli import _find_compiled_dir

        compiled = tmp_path / "compiled"
        models = compiled / "models"
        models.mkdir(parents=True)
        (models / "m.sql").write_text("SELECT 1")

        result = _find_compiled_dir(tmp_path)
        assert result == (compiled, ("models",))

    def test_standard_layout(self, tmp_path):
        """Standard layout: target/compiled/{project}/models/."""
        from dbt_plan.cli import _find_compiled_dir

        compiled = tmp_path / "compiled"
        models = compiled / "my_project" / "models"
        models.mkdir(parents=True)
        (models / "m.sql").write_text("SELECT 1")

        result = _find_compiled_dir(tmp_path)
        assert result == (compiled / "my_project", ("models",))

    def test_no_compiled_dir(self, tmp_path):
        """No compiled dir → None."""
        from dbt_plan.cli import _find_compiled_dir

        result = _find_compiled_dir(tmp_path)
        assert result is None

    def test_multiple_projects_raises(self, tmp_path):
        """Multiple project dirs → ValueError."""
        from dbt_plan.cli import _find_compiled_dir

        compiled = tmp_path / "compiled"
        (compiled / "proj_a" / "models").mkdir(parents=True)
        (compiled / "proj_b" / "models").mkdir(parents=True)

        with pytest.raises(ValueError, match="Multiple dbt projects"):
            _find_compiled_dir(tmp_path)


class TestCheckLegacyAndEdgePaths:
    def test_legacy_snapshot_format(self, tmp_path, capsys):
        """check works with old snapshot format (SQL directly in base_dir, no compiled/ subdir)."""
        manifest = {
            "nodes": {
                "model.p.m": {"name": "m", "config": {"materialized": "table"}},
            },
            "child_map": {},
        }
        project_dir = _make_project(
            tmp_path,
            models_sql={"m": "SELECT a, b FROM t"},
            manifest=manifest,
        )
        # Create legacy format: SQL directly in .dbt-plan/base/ (no compiled/ subdir)
        base_dir = project_dir / ".dbt-plan" / "base"
        base_dir.mkdir(parents=True)
        (base_dir / "m.sql").write_text("SELECT a FROM t")
        (base_dir / "manifest.json").write_text(json.dumps(manifest))

        args = _make_check_args(project_dir)
        exit_code = _do_check(args)
        assert exit_code == 0
        output = capsys.readouterr().out
        assert "m" in output

    def test_missing_current_compiled_returns_3(self, tmp_path, capsys):
        """check returns 3 when current compiled SQL directory doesn't exist."""
        manifest = {
            "nodes": {"model.p.m": {"name": "m", "config": {"materialized": "table"}}},
            "child_map": {},
        }
        project_dir = _make_project(
            tmp_path,
            manifest=manifest,
            base_sql={"m": "SELECT 1"},
            base_manifest=manifest,
        )
        # Remove compiled dir but keep target/
        import shutil

        compiled = project_dir / "target" / "compiled"
        if compiled.exists():
            shutil.rmtree(compiled)

        args = _make_check_args(project_dir)
        exit_code = _do_check(args)
        assert exit_code == 3
        assert "compile" in capsys.readouterr().err.lower()


class TestCheckErrorPaths:
    def test_missing_base_dir_returns_3(self, tmp_path, capsys):
        """check returns 3 when base dir does not exist."""
        project_dir = _make_project(
            tmp_path,
            models_sql={"m": "SELECT 1"},
            manifest={"nodes": {}, "child_map": {}},
        )
        # No base snapshot
        args = _make_check_args(project_dir)
        exit_code = _do_check(args)
        assert exit_code == 3
        assert "snapshot" in capsys.readouterr().err.lower()

    def test_missing_manifest_returns_3(self, tmp_path, capsys):
        """check returns 3 when manifest.json is missing."""
        project_dir = _make_project(
            tmp_path,
            models_sql={"m": "SELECT 1"},
            base_sql={"m": "SELECT 1"},
        )
        # manifest not created
        args = _make_check_args(project_dir)
        exit_code = _do_check(args)
        assert exit_code == 3
        assert "manifest" in capsys.readouterr().err.lower()

    def test_corrupt_manifest_returns_3(self, tmp_path, capsys):
        """check returns 3 when manifest.json is invalid JSON and there are changes."""
        project_dir = _make_project(
            tmp_path,
            models_sql={"m": "SELECT a, b FROM t"},
            base_sql={"m": "SELECT a FROM t"},
        )
        (project_dir / "target" / "manifest.json").write_text("{invalid json")
        args = _make_check_args(project_dir)
        exit_code = _do_check(args)
        assert exit_code == 3
        assert "manifest" in capsys.readouterr().err.lower()


class TestCheckValueErrorCatch:
    def test_check_catches_duplicate_model_valueerror(self, tmp_path, capsys):
        """check returns 3 when diff_compiled_dirs raises ValueError (duplicate models)."""
        manifest = {
            "nodes": {"model.p.m": {"name": "m", "config": {"materialized": "table"}}},
            "child_map": {},
        }
        project_dir = _make_project(
            tmp_path,
            models_sql={"m": "SELECT 1"},
            manifest=manifest,
            base_sql={"m": "SELECT 1"},
            base_manifest=manifest,
        )

        # Create duplicate in current compiled dir
        compiled = project_dir / "target" / "compiled" / "my_project" / "models"
        sub = compiled / "subdir"
        sub.mkdir()
        (sub / "m.sql").write_text("SELECT 2")

        args = _make_check_args(project_dir)
        exit_code = _do_check(args)
        assert exit_code == 3
        captured = capsys.readouterr()
        assert "Duplicate model name" in captured.err


class TestCheckJsonFormatRouting:
    def test_empty_diff_json_format(self, tmp_path, capsys):
        """When no diffs exist, --format=json outputs valid JSON."""
        manifest = {
            "nodes": {"model.p.m": {"name": "m", "config": {"materialized": "table"}}},
            "child_map": {},
        }
        project_dir = _make_project(
            tmp_path,
            models_sql={"m": "SELECT 1"},
            manifest=manifest,
            base_sql={"m": "SELECT 1"},
            base_manifest=manifest,
        )

        args = _make_check_args(project_dir, fmt="json")
        exit_code = _do_check(args)
        assert exit_code == 0
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["summary"]["total"] == 0

    def test_empty_diff_github_format(self, tmp_path, capsys):
        """When no diffs exist, --format=github outputs markdown header."""
        manifest = {
            "nodes": {"model.p.m": {"name": "m", "config": {"materialized": "table"}}},
            "child_map": {},
        }
        project_dir = _make_project(
            tmp_path,
            models_sql={"m": "SELECT 1"},
            manifest=manifest,
            base_sql={"m": "SELECT 1"},
            base_manifest=manifest,
        )

        args = _make_check_args(project_dir, fmt="github")
        exit_code = _do_check(args)
        assert exit_code == 0
        captured = capsys.readouterr()
        assert "no model changes detected" in captured.out

    def test_empty_diff_text_no_color(self, tmp_path, capsys):
        """When no diffs exist, --format=text --no-color outputs plain text."""
        manifest = {
            "nodes": {"model.p.m": {"name": "m", "config": {"materialized": "table"}}},
            "child_map": {},
        }
        project_dir = _make_project(
            tmp_path,
            models_sql={"m": "SELECT 1"},
            manifest=manifest,
            base_sql={"m": "SELECT 1"},
            base_manifest=manifest,
        )

        args = _make_check_args(project_dir, fmt="text", no_color=True)
        exit_code = _do_check(args)
        assert exit_code == 0
        captured = capsys.readouterr()
        assert "no model changes detected" in captured.out
        assert "\033[" not in captured.out


class TestCheckSkippedModels:
    def test_model_not_in_manifest_is_skipped(self, tmp_path, capsys):
        """Model in diff but not in any manifest → appears in skipped_models."""
        manifest = {
            "nodes": {},
            "child_map": {},
        }
        project_dir = _make_project(
            tmp_path,
            models_sql={"orphan": "SELECT 1"},
            manifest=manifest,
            base_sql={},
            base_manifest=manifest,
        )

        args = _make_check_args(project_dir, fmt="json")
        _do_check(args)
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert "orphan" in data["skipped_models"]


class TestCheckJsonFormatWithPredictions:
    def test_check_json_with_changes(self, tmp_path, capsys):
        """check --format=json with actual model changes produces valid JSON."""
        manifest = {
            "nodes": {
                "model.p.m": {
                    "name": "m",
                    "config": {"materialized": "table"},
                },
            },
            "child_map": {},
        }
        project_dir = _make_project(
            tmp_path,
            models_sql={"m": "SELECT a, b, c FROM t"},
            manifest=manifest,
            base_sql={"m": "SELECT a, b FROM t"},
            base_manifest=manifest,
        )

        args = _make_check_args(project_dir, fmt="json")
        exit_code = _do_check(args)
        assert exit_code == 0
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["summary"]["total"] == 1
        assert data["models"][0]["model_name"] == "m"
        assert data["models"][0]["safety"] == "safe"


class TestExitCodes:
    def test_warning_prediction_returns_warning_exit_code(self, tmp_path, capsys):
        """WARNING prediction (e.g., BUILD FAILURE) returns warning_exit_code, not 0."""
        manifest = {
            "nodes": {
                "model.p.m": {
                    "name": "m",
                    "config": {
                        "materialized": "incremental",
                        "on_schema_change": "fail",
                    },
                },
            },
            "child_map": {},
        }
        project_dir = _make_project(
            tmp_path,
            models_sql={"m": "SELECT a, b, c FROM t"},
            manifest=manifest,
            base_sql={"m": "SELECT a, b FROM t"},
            base_manifest=manifest,
        )

        args = _make_check_args(project_dir)
        exit_code = _do_check(args)
        assert exit_code == 2  # default warning_exit_code

    def test_safe_prediction_returns_zero(self, tmp_path, capsys):
        """SAFE prediction returns exit code 0."""
        manifest = {
            "nodes": {
                "model.p.m": {
                    "name": "m",
                    "config": {"materialized": "table"},
                },
            },
            "child_map": {},
        }
        project_dir = _make_project(
            tmp_path,
            models_sql={"m": "SELECT a, b FROM t"},
            manifest=manifest,
            base_sql={"m": "SELECT a FROM t"},
            base_manifest=manifest,
        )

        args = _make_check_args(project_dir)
        exit_code = _do_check(args)
        assert exit_code == 0


class TestConfigChangeDetection:
    def test_materialization_change_detected(self, tmp_path, capsys):
        """Model changing from table to incremental shows MATERIALIZATION CHANGED."""
        base_manifest = {
            "nodes": {
                "model.p.m": {
                    "name": "m",
                    "config": {"materialized": "table"},
                },
            },
            "child_map": {},
        }
        current_manifest = {
            "nodes": {
                "model.p.m": {
                    "name": "m",
                    "config": {"materialized": "incremental", "on_schema_change": "ignore"},
                },
            },
            "child_map": {},
        }
        project_dir = _make_project(
            tmp_path,
            models_sql={"m": "SELECT a, b FROM t"},
            manifest=current_manifest,
            base_sql={"m": "SELECT a FROM t"},
            base_manifest=base_manifest,
        )
        args = _make_check_args(project_dir)
        exit_code = _do_check(args)
        captured = capsys.readouterr()
        assert "MATERIALIZATION CHANGED" in captured.out
        assert "table -> incremental" in captured.out
        assert exit_code == 2  # WARNING

    def test_on_schema_change_policy_change_detected(self, tmp_path, capsys):
        """on_schema_change changing from ignore to sync_all_columns shows warning."""
        base_manifest = {
            "nodes": {
                "model.p.m": {
                    "name": "m",
                    "config": {"materialized": "incremental", "on_schema_change": "ignore"},
                },
            },
            "child_map": {},
        }
        current_manifest = {
            "nodes": {
                "model.p.m": {
                    "name": "m",
                    "config": {
                        "materialized": "incremental",
                        "on_schema_change": "sync_all_columns",
                    },
                },
            },
            "child_map": {},
        }
        project_dir = _make_project(
            tmp_path,
            models_sql={"m": "SELECT a, b, c FROM t"},
            manifest=current_manifest,
            base_sql={"m": "SELECT a, b FROM t"},
            base_manifest=base_manifest,
        )
        args = _make_check_args(project_dir)
        exit_code = _do_check(args)
        captured = capsys.readouterr()
        assert "on_schema_change CHANGED" in captured.out
        assert "ignore -> sync_all_columns" in captured.out
        assert exit_code == 2  # WARNING (osc change + SAFE from sync = WARNING wins)

    def test_no_change_no_extra_ops(self, tmp_path, capsys):
        """Same materialization and osc → no config change ops."""
        manifest = {
            "nodes": {
                "model.p.m": {
                    "name": "m",
                    "config": {"materialized": "table"},
                },
            },
            "child_map": {},
        }
        project_dir = _make_project(
            tmp_path,
            models_sql={"m": "SELECT a, b FROM t"},
            manifest=manifest,
            base_sql={"m": "SELECT a FROM t"},
            base_manifest=manifest,
        )
        args = _make_check_args(project_dir)
        _do_check(args)
        captured = capsys.readouterr()
        assert "MATERIALIZATION CHANGED" not in captured.out
        assert "on_schema_change CHANGED" not in captured.out


class TestSelectFilter:
    def test_select_single_model(self, tmp_path, capsys):
        """--select filters results to only the specified model."""
        manifest = {
            "nodes": {
                "model.p.m1": {
                    "name": "m1",
                    "config": {"materialized": "table"},
                },
                "model.p.m2": {
                    "name": "m2",
                    "config": {"materialized": "table"},
                },
            },
            "child_map": {},
        }
        project_dir = _make_project(
            tmp_path,
            models_sql={"m1": "SELECT a, b FROM t", "m2": "SELECT x, y FROM t"},
            manifest=manifest,
            base_sql={"m1": "SELECT a FROM t", "m2": "SELECT x FROM t"},
            base_manifest=manifest,
        )

        args = _make_check_args(project_dir, fmt="json", select="m1")
        exit_code = _do_check(args)
        assert exit_code == 0
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["summary"]["total"] == 1
        assert data["models"][0]["model_name"] == "m1"

    def test_select_multiple_models(self, tmp_path, capsys):
        """--select with comma-separated models includes all specified."""
        manifest = {
            "nodes": {
                "model.p.m1": {
                    "name": "m1",
                    "config": {"materialized": "table"},
                },
                "model.p.m2": {
                    "name": "m2",
                    "config": {"materialized": "table"},
                },
                "model.p.m3": {
                    "name": "m3",
                    "config": {"materialized": "table"},
                },
            },
            "child_map": {},
        }
        project_dir = _make_project(
            tmp_path,
            models_sql={
                "m1": "SELECT a, b FROM t",
                "m2": "SELECT x, y FROM t",
                "m3": "SELECT p, q FROM t",
            },
            manifest=manifest,
            base_sql={
                "m1": "SELECT a FROM t",
                "m2": "SELECT x FROM t",
                "m3": "SELECT p FROM t",
            },
            base_manifest=manifest,
        )

        args = _make_check_args(project_dir, fmt="json", select="m1,m3")
        exit_code = _do_check(args)
        assert exit_code == 0
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        model_names = sorted(m["model_name"] for m in data["models"])
        assert model_names == ["m1", "m3"]

    @pytest.mark.parametrize(("first", "expected"), [("orders", 1), ("", 3)])
    def test_repeated_select_keeps_the_first_term(self, tmp_path, capsys, first, expected):
        manifest = {
            "nodes": {
                "model.p.orders": {
                    "name": "orders",
                    "config": {
                        "materialized": "incremental",
                        "on_schema_change": "sync_all_columns",
                    },
                },
                "model.p.catalog": {"name": "catalog", "config": {}},
            },
            "child_map": {},
        }
        project_dir = _make_project(
            tmp_path,
            models_sql={"orders": "select 1 as id", "catalog": "select 1 as id"},
            base_sql={"orders": "select 1 as id, 2 as amount", "catalog": "select 1 as id"},
            manifest=manifest,
            base_manifest=manifest,
        )
        argv = [
            "dbt-plan",
            "check",
            "--project-dir",
            str(project_dir),
            "--format",
            "json",
            "-s",
            first,
            "--select",
            "catalog",
        ]
        with patch("sys.argv", argv), pytest.raises(SystemExit) as exc_info:
            main()
        output = capsys.readouterr()
        assert exc_info.value.code == expected
        if first:
            assert [m["model_name"] for m in json.loads(output.out)["models"]] == ["orders"]
        else:
            assert output.out == ""
            assert "<empty>" in output.err

    @pytest.mark.parametrize(
        ("selector", "expected"),
        [("anchor+", {"retired", "retired_leaf"}), ("+sink", {"retired", "retired_root", "sink"})],
    )
    def test_graph_selection_keeps_removed_models(self, tmp_path, capsys, selector, expected):
        active = ("anchor", "bridge", "sink")
        removed = ("retired", "retired_leaf", "retired_root", "independent")
        nodes = {f"model.p.{name}": {"name": name, "config": {}} for name in active + removed}
        base_graph = {
            "model.p.anchor": ["model.p.retired"],
            "model.p.retired": ["model.p.retired_leaf", "model.p.bridge"],
            "model.p.retired_root": ["model.p.bridge"],
            "model.p.bridge": ["model.p.sink"],
        }
        # The surviving bridge is now upstream of neither anchor nor sink.
        manifest = {
            "nodes": {f"model.p.{name}": nodes[f"model.p.{name}"] for name in active},
            "child_map": {f"model.p.{name}": [] for name in active},
        }
        project_dir = _make_project(
            tmp_path,
            models_sql={name: "select 1 as id" for name in active},
            base_sql={
                name: "select 2 as id" if name in {"bridge", "sink"} else "select 1 as id"
                for name in active + removed
            },
            manifest=manifest,
            base_manifest={"nodes": nodes, "child_map": base_graph},
        )
        args = _make_check_args(project_dir, fmt="json", select=selector)
        code = _do_check(args)
        output = json.loads(capsys.readouterr().out)
        assert code == 1, output["models"]
        assert {row["model_name"] for row in output["models"]} == expected

    @pytest.mark.parametrize("rename", [False, True])
    def test_version_selector_includes_all_matching_compiled_stems(self, tmp_path, capsys, rename):
        versioned_id = "model.p.orders.v2"
        versioned = {
            "name": "orders",
            "path": "orders_current.sql",
            "version": 2,
            "config": {"materialized": "incremental", "on_schema_change": "sync_all_columns"},
        }
        ordinary = {"name": "orders_v2", "path": "orders_v2.sql", "config": {}}
        manifest = {
            "nodes": {versioned_id: versioned, "model.p.orders_v2": ordinary},
            "child_map": {},
        }
        previous_stem = "orders_before" if rename else "orders_current"
        base_manifest = {
            **manifest,
            "nodes": {
                **manifest["nodes"],
                versioned_id: {**versioned, "path": f"{previous_stem}.sql"},
            },
        }
        project_dir = _make_project(
            tmp_path,
            models_sql={"orders_current": "select 1 as id", "orders_v2": "select 2 as id"},
            base_sql={previous_stem: "select 1 as id, 2 as amount", "orders_v2": "select 1 as id"},
            manifest=manifest,
            base_manifest=base_manifest,
        )
        code = _do_check(_make_check_args(project_dir, fmt="json", select="orders_v2"))
        output = json.loads(capsys.readouterr().out)
        assert code == 1, output["models"]
        assert {row["model_name"] for row in output["models"]} == {
            "orders_current",
            "orders_v2",
            previous_stem,
        }

    def test_select_no_match_is_an_error(self, tmp_path, capsys):
        """An unknown model is not evidence that nothing changed."""
        manifest = {
            "nodes": {
                "model.p.m1": {
                    "name": "m1",
                    "config": {"materialized": "table"},
                },
            },
            "child_map": {},
        }
        project_dir = _make_project(
            tmp_path,
            models_sql={"m1": "SELECT a, b FROM t"},
            manifest=manifest,
            base_sql={"m1": "SELECT a FROM t"},
            base_manifest=manifest,
        )

        args = _make_check_args(project_dir, fmt="json", select="nonexistent")
        exit_code = _do_check(args)
        assert exit_code == 3
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "unknown model" in captured.err

    @pytest.mark.parametrize("stem", ["cafe\u0301", "caf\u00e9"])
    def test_select_accepts_a_combining_mark_stem(self, tmp_path, capsys, stem):
        """--select accepts the exact compiled stem of a combining-mark model (#379)."""
        node = {
            "name": stem,
            "path": f"{stem}.sql",
            "config": {"materialized": "incremental"},
            "unrendered_config": {"on_schema_change": "sync_all_columns"},
        }
        manifest = {"nodes": {f"model.p.{stem}": node}, "child_map": {}}
        project_dir = _make_project(
            tmp_path,
            models_sql={stem: "select 1 as id"},
            base_sql={stem: "select 1 as id, 2 as customer_uuid"},
            manifest=manifest,
            base_manifest=manifest,
        )
        code = _do_check(_make_check_args(project_dir, fmt="json", select=stem))
        output = json.loads(capsys.readouterr().out)
        assert code == 1, output
        assert [m["model_name"] for m in output["models"]] == [stem]
        assert output["models"][0]["columns_removed"] == ["customer_uuid"]
        assert output["models"][0]["safety"] == "destructive"

    def test_select_keeps_nfc_and_nfd_models_separate(self, tmp_path, capsys):
        """Two models differing only by normalization stay separate identities (#379)."""
        nfd = "cafe\u0301"  # e + U+0301
        nfc = "caf\u00e9"  # single code point U+00E9
        nodes = {
            f"model.p.{stem}": {
                "name": stem,
                "path": f"{stem}.sql",
                "config": {"materialized": "incremental"},
                "unrendered_config": {"on_schema_change": "sync_all_columns"},
            }
            for stem in (nfd, nfc)
        }
        manifest = {"nodes": nodes, "child_map": {}}
        project_dir = _make_project(
            tmp_path,
            models_sql={nfd: "select 1 as id", nfc: "select 1 as id"},
            base_sql={
                nfd: "select 1 as id, 2 as customer_uuid",
                nfc: "select 1 as id, 2 as customer_uuid",
            },
            manifest=manifest,
            base_manifest=manifest,
        )
        code = _do_check(_make_check_args(project_dir, fmt="json", select=nfd))
        output = json.loads(capsys.readouterr().out)
        assert code == 1, output
        assert [m["model_name"] for m in output["models"]] == [nfd]


class TestIgnoreModels:
    def test_ignore_models_excludes_from_check(self, tmp_path, capsys):
        """Models in ignore_models config are excluded from check."""
        manifest = {
            "nodes": {
                "model.p.m1": {"name": "m1", "config": {"materialized": "table"}},
                "model.p.m2": {"name": "m2", "config": {"materialized": "table"}},
            },
            "child_map": {},
        }
        project_dir = _make_project(
            tmp_path,
            models_sql={"m1": "SELECT a, b FROM t", "m2": "SELECT x, y FROM t"},
            manifest=manifest,
            base_sql={"m1": "SELECT a FROM t", "m2": "SELECT x FROM t"},
            base_manifest=manifest,
        )
        # Create config with ignore_models
        (project_dir / ".dbt-plan.yml").write_text("ignore_models: [m2]\n")

        args = _make_check_args(project_dir, fmt="json")
        _do_check(args)
        data = json.loads(capsys.readouterr().out)
        model_names = [m["model_name"] for m in data["models"]]
        assert "m1" in model_names
        assert "m2" not in model_names


class TestParseFailures:
    def test_parse_failure_incremental_produces_warning(self, tmp_path, capsys):
        """Unparseable SQL on incremental model → parse failure warning."""
        manifest = {
            "nodes": {
                "model.p.m": {
                    "name": "m",
                    "config": {
                        "materialized": "incremental",
                        "on_schema_change": "sync_all_columns",
                    },
                },
            },
            "child_map": {},
        }
        project_dir = _make_project(
            tmp_path,
            models_sql={"m": "THIS IS NOT VALID SQL AT ALL"},
            manifest=manifest,
            base_sql={"m": "SELECT a, b FROM t"},
            base_manifest=manifest,
        )
        args = _make_check_args(project_dir, fmt="json")
        exit_code = _do_check(args)
        data = json.loads(capsys.readouterr().out)
        assert "m" in data["parse_failures"]
        assert exit_code == 2  # warning


class TestManifestColumnFallback:
    def test_explicit_derived_columns_override_declared_schema(self, tmp_path, capsys):
        manifest = {
            "metadata": {"project_name": "my_project", "adapter_type": "duckdb"},
            "nodes": {
                "model.my_project.books": {
                    "name": "books",
                    "config": {"materialized": "incremental"},
                    "unrendered_config": {"on_schema_change": "sync_all_columns"},
                    "columns": {"book_id": {}, "description": {}},
                }
            },
        }
        project = _make_project(
            tmp_path,
            models_sql={"books": "SELECT * FROM (SELECT 1 AS book_id) b WHERE 1 = 0"},
            manifest=manifest,
            base_sql={
                "books": "SELECT * FROM (SELECT 1 AS book_id, 'sample' AS description) b "
                "WHERE 1 = 0"
            },
            base_manifest=manifest,
        )

        assert _do_check(_make_check_args(project, fmt="json")) == 1
        report = json.loads(capsys.readouterr().out)
        assert report["models"][0]["columns_removed"] == ["description"]
        assert any(
            finding["rule_code"] == "ddl.drop_column" and finding["column"] == "description"
            for finding in report["findings"]
        )

    def test_current_cols_fallback_from_manifest(self, tmp_path, capsys):
        """When extract_columns returns ['*'], use node.columns from manifest."""
        manifest = {
            "nodes": {
                "model.p.m": {
                    "name": "m",
                    "config": {
                        "materialized": "incremental",
                        "on_schema_change": "sync_all_columns",
                    },
                    "columns": {"id": {}, "name": {}, "email": {}},
                },
            },
            "child_map": {},
        }
        project_dir = _make_project(
            tmp_path,
            # Current SQL uses SELECT * which triggers fallback
            models_sql={"m": "SELECT * FROM t"},
            manifest=manifest,
            base_sql={"m": "SELECT id, name FROM t"},
            base_manifest=manifest,
        )

        args = _make_check_args(project_dir, fmt="json")
        _do_check(args)
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["summary"]["total"] == 1
        pred = data["models"][0]
        assert pred["model_name"] == "m"
        # The fallback still does its job: a real column diff instead of a bare
        # "REVIEW REQUIRED (SELECT *)" with nothing in it.
        assert "email" in pred["columns_added"]
        # But it cannot conclude "safe". The current SQL is SELECT * over a table
        # whose real columns nobody read; the documented list may be missing some,
        # so an ADD-only diff is plausible rather than established.
        op_texts = [op["operation"] for op in pred["operations"]]
        assert any("came from the manifest" in op for op in op_texts)
        assert pred["safety"] == "warning"

    def test_base_cols_fallback_from_base_manifest(self, tmp_path, capsys):
        """When base extract_columns returns ['*'], use base_node.columns from base manifest."""
        manifest = {
            "nodes": {
                "model.p.m": {
                    "name": "m",
                    "config": {
                        "materialized": "incremental",
                        "on_schema_change": "sync_all_columns",
                    },
                    "columns": {"id": {}, "name": {}, "email": {}},
                },
            },
            "child_map": {},
        }
        base_manifest = {
            "nodes": {
                "model.p.m": {
                    "name": "m",
                    "config": {
                        "materialized": "incremental",
                        "on_schema_change": "sync_all_columns",
                    },
                    "columns": {"id": {}, "name": {}},
                },
            },
            "child_map": {},
        }
        project_dir = _make_project(
            tmp_path,
            models_sql={"m": "SELECT id, name, email FROM t"},
            manifest=manifest,
            # Base SQL uses SELECT * which triggers fallback
            base_sql={"m": "SELECT * FROM t"},
            base_manifest=base_manifest,
        )

        args = _make_check_args(project_dir, fmt="json")
        _do_check(args)
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["summary"]["total"] == 1
        pred = data["models"][0]
        assert pred["model_name"] == "m"
        # Same as above, from the base side: the diff is real, the verdict is not
        # strong enough to be "safe".
        assert "email" in pred["columns_added"]
        op_texts = [op["operation"] for op in pred["operations"]]
        assert any("came from the manifest" in op for op in op_texts)
        assert pred["safety"] == "warning"

    def test_no_fallback_without_manifest_columns(self, tmp_path, capsys):
        """When manifest has no columns and SQL is SELECT *, no fallback occurs."""
        manifest = {
            "nodes": {
                "model.p.m": {
                    "name": "m",
                    "config": {
                        "materialized": "incremental",
                        "on_schema_change": "sync_all_columns",
                    },
                    # No columns defined in manifest
                },
            },
            "child_map": {},
        }
        project_dir = _make_project(
            tmp_path,
            models_sql={"m": "SELECT * FROM t"},
            manifest=manifest,
            base_sql={"m": "SELECT id, name FROM t"},
            base_manifest=manifest,
        )

        args = _make_check_args(project_dir, fmt="json")
        _do_check(args)
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["summary"]["total"] == 1
        pred = data["models"][0]
        # Without fallback columns, the prediction should indicate review needed
        op_texts = [op["operation"] for op in pred["operations"]]
        assert any("REVIEW REQUIRED" in op for op in op_texts)


class TestInit:
    def test_creates_config_file(self, tmp_path):
        """init creates .dbt-plan.yml with sample config."""
        import argparse

        args = argparse.Namespace(project_dir=str(tmp_path))
        from dbt_plan.cli import _do_init

        _do_init(args)
        config_path = tmp_path / ".dbt-plan.yml"
        assert config_path.exists()
        content = config_path.read_text(encoding="utf-8")
        assert "ignore_models" in content
        assert "warning_exit_code" in content

    def test_creates_gitignore_if_missing(self, tmp_path):
        """init creates .gitignore with .dbt-plan/ if absent."""
        import argparse

        args = argparse.Namespace(project_dir=str(tmp_path))
        from dbt_plan.cli import _do_init

        _do_init(args)
        gitignore = tmp_path / ".gitignore"
        assert gitignore.exists()
        assert ".dbt-plan/" in gitignore.read_text(encoding="utf-8")

    def test_appends_to_existing_gitignore(self, tmp_path):
        """init appends .dbt-plan/ to existing .gitignore."""
        import argparse

        gitignore = tmp_path / ".gitignore"
        gitignore.write_text("node_modules/\n")
        args = argparse.Namespace(project_dir=str(tmp_path))
        from dbt_plan.cli import _do_init

        _do_init(args)
        content = gitignore.read_text(encoding="utf-8")
        assert "node_modules/" in content
        assert ".dbt-plan/" in content

    def test_appends_to_gitignore_without_decoding_existing_bytes(self, tmp_path):
        import argparse

        from dbt_plan.cli import _do_init

        gitignore = tmp_path / ".gitignore"
        original = b"# caf\xe9\r\ntarget/"
        gitignore.write_bytes(original)

        _do_init(argparse.Namespace(project_dir=str(tmp_path)))

        updated = gitignore.read_bytes()
        assert updated.startswith(original)
        assert b"\r\ntarget/\r\n" in updated
        assert updated.endswith(b".dbt-plan/\r\n")

    def test_skips_gitignore_if_entry_exists(self, tmp_path, capsys):
        """init does not duplicate .dbt-plan/ in .gitignore."""
        import argparse

        gitignore = tmp_path / ".gitignore"
        gitignore.write_text(".dbt-plan/\n")
        args = argparse.Namespace(project_dir=str(tmp_path))
        from dbt_plan.cli import _do_init

        _do_init(args)
        output = capsys.readouterr().out
        assert "Added" not in output  # should not add again

    def test_rejects_existing_config(self, tmp_path):
        """init exits 3 when config already exists."""
        import argparse

        (tmp_path / ".dbt-plan.yml").write_text("# existing\n")
        args = argparse.Namespace(project_dir=str(tmp_path))
        from dbt_plan.cli import _do_init

        with pytest.raises(SystemExit) as exc_info:
            _do_init(args)
        assert exc_info.value.code == 3


class TestStats:
    def _make_stats_args(self, project_dir, manifest=None, dialect=None, fmt=None):
        import argparse

        return argparse.Namespace(
            project_dir=str(project_dir),
            target_dir="target",
            manifest=manifest,
            dialect=dialect,
            format=fmt,
        )

    def test_stats_counts_materializations(self, tmp_path, capsys):
        """stats shows materialization counts."""
        project_dir = _make_project(
            tmp_path,
            models_sql={"m1": "SELECT a FROM t"},
            manifest={
                "nodes": {
                    "model.p.m1": {
                        "name": "m1",
                        "config": {"materialized": "table"},
                    },
                    "model.p.m2": {
                        "name": "m2",
                        "config": {"materialized": "incremental", "on_schema_change": "fail"},
                    },
                },
                "child_map": {},
            },
        )
        from dbt_plan.cli import _do_stats

        _do_stats(self._make_stats_args(project_dir))
        output = capsys.readouterr().out
        assert "table" in output
        assert "incremental" in output
        assert "2 model(s) in manifest" in output

    def test_stats_cascade_risk(self, tmp_path, capsys):
        """stats shows cascade risk count for incremental+fail models."""
        project_dir = _make_project(
            tmp_path,
            models_sql={"m1": "SELECT a FROM t"},
            manifest={
                "nodes": {
                    "model.p.m1": {
                        "name": "m1",
                        "config": {"materialized": "incremental", "on_schema_change": "fail"},
                    },
                },
                "child_map": {},
            },
        )
        from dbt_plan.cli import _do_stats

        _do_stats(self._make_stats_args(project_dir))
        output = capsys.readouterr().out
        assert "Cascade risk" in output
        assert "1 incremental model(s)" in output

    def test_stats_json_contains_counts(self, tmp_path, capsys):
        """stats --format json exposes the same readiness counts as text."""
        project_dir = _make_project(
            tmp_path,
            models_sql={
                "m1": "SELECT a FROM t",
                "m2": "SELECT * FROM t",
            },
            manifest={
                "nodes": {
                    "model.p.m1": {
                        "name": "m1",
                        "config": {"materialized": "table"},
                    },
                    "model.p.m2": {
                        "name": "m2",
                        "config": {"materialized": "incremental", "on_schema_change": "fail"},
                    },
                    "model.p.m3": {
                        "name": "m3",
                        "config": {"materialized": "view"},
                    },
                },
                "child_map": {},
            },
        )
        from dbt_plan.cli import _do_stats

        _do_stats(self._make_stats_args(project_dir, fmt="json"))
        data = json.loads(capsys.readouterr().out)

        assert data["summary"] == {
            "total": 3,
            "materializations": {"incremental": 1, "table": 1, "view": 1},
            "on_schema_change": {"fail": 1},
            "select_star": {
                "used": 1,
                "compiled": 2,
                "percentage": 50,
                "resolved_through_ref_or_cte": 0,
            },
            "columns_readable": {"readable": 1, "compiled": 2, "unreadable": 1},
            "cascade_risk": 1,
            "ddl_rules": {"matched": 3, "total": 3},
            "model_sql": {
                "total": 3,
                "compiled": 2,
                "readable": 1,
                "unreadable": 1,
                "missing": 1,
                "manifest_only": 0,
                "unclassified": 0,
            },
        }
        assert data["details"] == {
            "unreadable_with_docs": 0,
            "unreadable_without_docs": 1,
            "no_rule": {},
            "missing_model_sql": ["model.p.m3"],
            "unclassified_model_nodes": [],
        }

    def test_stats_json_marks_compiled_counts_unavailable(self, tmp_path, capsys):
        """stats JSON does not turn a manifest-only project into zero coverage."""
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        target = project_dir / "target"
        target.mkdir()
        (target / "manifest.json").write_text(
            json.dumps(
                {
                    "nodes": {
                        "model.p.m": {"name": "m", "config": {"materialized": "view"}},
                    },
                    "child_map": {},
                }
            )
        )
        from dbt_plan.cli import _do_stats

        _do_stats(self._make_stats_args(project_dir, fmt="json"))
        data = json.loads(capsys.readouterr().out)

        assert data["summary"]["total"] == 1
        assert data["summary"]["select_star"] is None
        assert data["summary"]["columns_readable"] is None

    def test_stats_missing_manifest_exits_3(self, tmp_path):
        """stats exits 3 when manifest.json is missing."""
        project_dir = _make_project(tmp_path, models_sql={"m": "SELECT 1"})
        # No manifest
        from dbt_plan.cli import _do_stats

        with pytest.raises(SystemExit) as exc_info:
            _do_stats(self._make_stats_args(project_dir))
        assert exc_info.value.code == 3

    def test_stats_no_compiled_sql_still_works(self, tmp_path, capsys):
        """stats works when there's no compiled SQL directory (manifest only)."""
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        target = project_dir / "target"
        target.mkdir()
        (target / "manifest.json").write_text(
            json.dumps(
                {
                    "nodes": {
                        "model.p.m": {"name": "m", "config": {"materialized": "view"}},
                    },
                    "child_map": {},
                }
            )
        )
        from dbt_plan.cli import _do_stats

        _do_stats(self._make_stats_args(project_dir))
        output = capsys.readouterr().out
        assert "1 model(s) in manifest" in output
        # No division by zero — SELECT * section should be skipped
        assert "SELECT *" not in output


class TestCiSetup:
    def test_creates_workflow_file(self, tmp_path, capsys):
        """ci-setup creates .github/workflows/dbt-plan.yml."""
        import argparse

        from dbt_plan.cli import _do_ci_setup

        args = argparse.Namespace(project_dir=str(tmp_path))
        _do_ci_setup(args)

        workflow = tmp_path / ".github" / "workflows" / "dbt-plan.yml"
        assert workflow.exists()
        content = workflow.read_text(encoding="utf-8")
        assert "dbt-plan" in content
        assert "dbt compile" in content
        assert "dbt-plan check" in content
        assert "dbt-plan snapshot" in content

        output = capsys.readouterr().out
        assert "Created" in output

    def test_rejects_existing_workflow(self, tmp_path):
        """ci-setup exits 3 when workflow already exists."""
        import argparse

        from dbt_plan.cli import _do_ci_setup

        workflows = tmp_path / ".github" / "workflows"
        workflows.mkdir(parents=True)
        (workflows / "dbt-plan.yml").write_text("existing")

        args = argparse.Namespace(project_dir=str(tmp_path))
        with pytest.raises(SystemExit) as exc_info:
            _do_ci_setup(args)
        assert exc_info.value.code == 3


class TestRun:
    def test_run_forwards_acknowledge_to_check(self, tmp_path):
        """run passes --acknowledge through to the final check."""
        import argparse
        import subprocess

        from dbt_plan.cli import _do_run

        args = argparse.Namespace(
            project_dir=str(tmp_path),
            target_dir="build",
            format=None,
            no_color=True,
            verbose=False,
            dialect=None,
            select=None,
            acknowledge="model_a,model_b",
            compile_command="dbt compile",
        )

        def run_command(command, **kwargs):
            if command == ["dbt", "--version"]:
                return subprocess.CompletedProcess(command, returncode=0)
            if command[:3] == ["git", "status", "--porcelain"]:
                return subprocess.CompletedProcess(command, returncode=0, stdout="")
            if command == ["git", "rev-parse", "--short", "HEAD"]:
                return subprocess.CompletedProcess(command, returncode=0, stdout="abc123\n")
            if command == ["git", "rev-parse", "--absolute-git-dir"]:
                return subprocess.CompletedProcess(
                    command, returncode=0, stdout=f"{tmp_path / '.git'}\n"
                )
            if command[:2] == ["git", "ls-files"]:
                return subprocess.CompletedProcess(command, returncode=0, stdout=b"", stderr=b"")
            if command == ["dbt", "compile"]:
                return subprocess.CompletedProcess(command, returncode=0, stdout="", stderr="")
            raise AssertionError(f"Unexpected subprocess command: {command}")

        with (
            patch("subprocess.run", side_effect=run_command),
            patch("dbt_plan.cli._do_snapshot") as snapshot,
            patch("dbt_plan.cli._do_check", return_value=0) as check,
        ):
            exit_code = _do_run(args)

        assert exit_code == 0
        snapshot.assert_called_once()
        assert snapshot.call_args.args[0].target_dir == "build"
        check.assert_called_once()
        assert check.call_args.args[0].target_dir == "build"
        assert check.call_args.args[0].acknowledge == "model_a,model_b"

    def test_run_negative_max_cascade_lines_leaves_snapshot_intact(self, tmp_path, capsys):
        """run rejects a negative --max-cascade-lines before compiling or snapshotting.

        Regression test for the #411 review: the flag used to be validated only
        inside _do_check, so `run` compiled twice and replaced the saved
        baseline snapshot before returning exit 3.
        """
        import argparse

        from dbt_plan.cli import _do_run

        project = _make_cascade_project(tmp_path)
        baseline_dir = project / ".dbt-plan" / "base"
        before = {
            path: path.read_bytes() for path in sorted(baseline_dir.rglob("*")) if path.is_file()
        }
        assert before, "expected a saved baseline snapshot"

        args = argparse.Namespace(
            project_dir=str(project),
            target_dir="target",
            format="json",
            no_color=True,
            verbose=False,
            dialect=None,
            select=None,
            acknowledge=None,
            max_cascade_lines=-1,
            against=None,
            compile_command="dbt compile",
        )
        with (
            patch("subprocess.run", side_effect=AssertionError("compiler must not run")),
            patch("dbt_plan.cli._do_snapshot") as snapshot,
            patch("dbt_plan.cli._do_check") as check,
        ):
            assert _do_run(args) == 3
        assert "max-cascade-lines" in capsys.readouterr().err
        snapshot.assert_not_called()
        check.assert_not_called()
        after = {
            path: path.read_bytes() for path in sorted(baseline_dir.rglob("*")) if path.is_file()
        }
        assert after == before

    def test_run_missing_dbt_returns_3(self, tmp_path, capsys, monkeypatch):
        """run returns 3 when dbt is not available."""
        import argparse

        from dbt_plan.cli import _do_run

        # Make dbt unavailable by overriding PATH
        monkeypatch.setenv("PATH", str(tmp_path))

        args = argparse.Namespace(
            project_dir=str(tmp_path),
            format=None,
            no_color=True,
            verbose=False,
            dialect=None,
            select=None,
            compile_command=None,
        )
        exit_code = _do_run(args)
        assert exit_code == 3
        assert "not found" in capsys.readouterr().err

    def test_run_custom_compile_command_not_found(self, tmp_path, capsys, monkeypatch):
        """run returns 3 with helpful error when custom compile command not found."""
        import argparse

        from dbt_plan.cli import _do_run

        monkeypatch.setenv("PATH", str(tmp_path))

        args = argparse.Namespace(
            project_dir=str(tmp_path),
            format=None,
            no_color=True,
            verbose=False,
            dialect=None,
            select=None,
            compile_command="uv run dbt compile",
        )
        exit_code = _do_run(args)
        assert exit_code == 3
        err = capsys.readouterr().err
        assert "not found" in err
        assert "compile_command" in err


class TestRunGitHandling:
    def test_run_no_git_returns_3(self, tmp_path, capsys):
        """run returns 3 with helpful error when git is not available."""
        import argparse
        import subprocess

        from dbt_plan.cli import _do_run

        def run_command(command, **kwargs):
            if command == ["dbt", "--version"]:
                return subprocess.CompletedProcess(command, returncode=0)
            if command[:3] == ["git", "status", "--porcelain"]:
                raise FileNotFoundError
            raise AssertionError(f"Unexpected subprocess command: {command}")

        args = argparse.Namespace(
            project_dir=str(tmp_path),
            format=None,
            no_color=True,
            verbose=False,
            dialect=None,
            select=None,
            compile_command=None,
        )
        with patch("subprocess.run", side_effect=run_command):
            exit_code = _do_run(args)
        assert exit_code == 3
        err = capsys.readouterr().err
        assert "git" in err.lower()


class TestSelectWarning:
    def test_select_unknown_model_names_the_error(self, tmp_path, capsys):
        """Unknown selections identify the typo on stderr."""
        manifest = {
            "nodes": {
                "model.p.m1": {"name": "m1", "config": {"materialized": "table"}},
            },
            "child_map": {},
        }
        project_dir = _make_project(
            tmp_path,
            models_sql={"m1": "SELECT a, b FROM t"},
            manifest=manifest,
            base_sql={"m1": "SELECT a FROM t"},
            base_manifest=manifest,
        )
        args = _make_check_args(project_dir, select="nonexistent")
        _do_check(args)
        err = capsys.readouterr().err
        assert "unknown model" in err and "nonexistent" in err


class TestTargetDir:
    def test_check_missing_compiled_reports_target_dir(self, tmp_path, capsys):
        """A custom target directory is named in the missing-compiled error."""
        import argparse

        project_dir = tmp_path / "project"
        (project_dir / ".dbt-plan" / "base" / "compiled").mkdir(parents=True)
        args = argparse.Namespace(
            project_dir=str(project_dir),
            target_dir="build",
            base_dir=".dbt-plan/base",
            manifest=None,
            format="text",
            no_color=True,
            select=None,
            verbose=False,
            dialect=None,
        )

        assert _do_check(args) == 3
        err = capsys.readouterr().err
        assert f"No compiled SQL found in {project_dir / 'build'}" in err


class TestMainDispatch:
    def test_run_help_includes_common_check_flags_but_keeps_compile_command_run_only(self, capsys):
        """check and run share common check flags without leaking run-only flags."""
        with patch("sys.argv", ["dbt-plan", "check", "--help"]):
            with pytest.raises(SystemExit) as exc_info:
                main()
            assert exc_info.value.code == 0
        check_help = capsys.readouterr().out

        with patch("sys.argv", ["dbt-plan", "run", "--help"]):
            with pytest.raises(SystemExit) as exc_info:
                main()
            assert exc_info.value.code == 0
        run_help = capsys.readouterr().out

        for flag in [
            "--project-dir",
            "--target-dir",
            "--format",
            "--no-color",
            "--select",
            "--verbose",
            "--dialect",
            "--acknowledge",
        ]:
            assert flag in check_help
            assert flag in run_help

        assert "--compile-command" not in check_help
        assert "--compile-command" in run_help
        # run owns its baseline snapshot and current manifest, so these stay check-only.
        assert "--base-dir" in check_help
        assert "--manifest" in check_help
        assert "--base-dir" not in run_help
        assert "--manifest" not in run_help
        for help_text in (check_help, run_help):
            normalized = " ".join(help_text.split())
            assert "Findings on other resources still count." in normalized
            assert "An empty value clears inherited acknowledgements." in normalized

    def test_no_subcommand_exits_zero(self):
        """Running dbt-plan with no subcommand exits with code 0."""
        with patch("sys.argv", ["dbt-plan"]):
            with pytest.raises(SystemExit) as exc_info:
                main()
            assert exc_info.value.code == 0

    def test_main_init_dispatch(self, tmp_path):
        """main() dispatches init subcommand."""
        with patch("sys.argv", ["dbt-plan", "init", "--project-dir", str(tmp_path)]):
            main()
        assert (tmp_path / ".dbt-plan.yml").exists()

    def test_main_ci_setup_dispatch(self, tmp_path):
        """main() dispatches ci-setup subcommand."""
        with patch("sys.argv", ["dbt-plan", "ci-setup", "--project-dir", str(tmp_path)]):
            main()
        assert (tmp_path / ".github" / "workflows" / "dbt-plan.yml").exists()

    def test_main_stats_dispatch(self, tmp_path, capsys):
        """main() dispatches stats subcommand."""
        project_dir = _make_project(
            tmp_path,
            models_sql={"m": "SELECT 1"},
            manifest={
                "nodes": {"model.p.m": {"name": "m", "config": {"materialized": "table"}}},
                "child_map": {},
            },
        )
        with patch("sys.argv", ["dbt-plan", "stats", "--project-dir", str(project_dir)]):
            main()
        assert "1 model(s)" in capsys.readouterr().out


@pytest.mark.parametrize(
    "selector",
    [
        "tag:nightly",
        "path:models",
        "m1+2",
        "2+m1",
        "@m1",
        "m1++",
        "m1,tag:nightly",
        "m1,typo",
        "typo",
        "",
        " ",
        "+",
        "m1,",
    ],
)
@pytest.mark.parametrize("changed", [True, False])
def test_invalid_selection_is_an_execution_error_without_a_report(
    tmp_path, capsys, selector, changed
):
    manifest = {
        "nodes": {"model.p.m1": {"name": "m1", "config": {"materialized": "table"}}},
        "child_map": {},
    }
    project = _make_project(
        tmp_path,
        models_sql={"m1": "SELECT a, b FROM t"},
        base_sql={"m1": "SELECT a FROM t" if changed else "SELECT a, b FROM t"},
        manifest=manifest,
        base_manifest=manifest,
    )
    assert _do_check(_make_check_args(project, fmt="json", select=selector)) == 3
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Error: --select" in captured.err


def test_known_unchanged_selection_is_a_valid_empty_report(tmp_path, capsys):
    manifest = {
        "nodes": {
            f"model.p.{name}": {"name": name, "config": {"materialized": "table"}}
            for name in ["m1", "m2"]
        },
        "child_map": {},
    }
    project = _make_project(
        tmp_path,
        models_sql={"m1": "SELECT a, b FROM t", "m2": "SELECT x FROM t"},
        base_sql={"m1": "SELECT a FROM t", "m2": "SELECT x FROM t"},
        manifest=manifest,
        base_manifest=manifest,
    )
    assert _do_check(_make_check_args(project, fmt="json", select="m2")) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["models"] == []
    assert "no changed models" in captured.err


def test_selection_accepts_removed_models_from_baseline(tmp_path, capsys):
    base = {
        "nodes": {"model.p.removed": {"name": "removed", "config": {"materialized": "table"}}},
        "child_map": {},
    }
    project = _make_project(
        tmp_path,
        models_sql={},
        base_sql={"removed": "SELECT a FROM t"},
        manifest={"nodes": {}, "child_map": {}},
        base_manifest=base,
    )
    assert _do_check(_make_check_args(project, fmt="json", select="removed")) == 1
    assert json.loads(capsys.readouterr().out)["models"][0]["model_name"] == "removed"


@pytest.mark.parametrize("missing", ["current", "baseline", "neither"])
def test_version_aliases_do_not_create_phantom_artifacts(tmp_path, capsys, missing):
    manifest = {
        "metadata": {"project_name": "p"},
        "nodes": {
            "model.p.orders.v2": {
                "name": "orders",
                "version": 2,
                "path": "orders_current.sql",
                "config": {"materialized": "table"},
            }
        },
        "child_map": {},
    }
    sql = {"orders_current": "SELECT a FROM t"}
    project = _make_project(
        tmp_path,
        models_sql={} if missing == "current" else sql,
        base_sql={} if missing == "baseline" else sql,
        manifest=manifest,
        base_manifest=manifest,
    )
    code = _do_check(_make_check_args(project, fmt="json", select="orders_v2"))
    data = json.loads(capsys.readouterr().out)
    assert code == {"current": 1, "baseline": 2, "neither": 0}[missing]
    assert data["uncompiled_models"] == (["orders_current"] if missing == "current" else [])
    if missing == "current":
        assert data["models"] == []
        assert data["findings"][0]["affected"]["unique_id"] == "model.p.orders.v2"
    if missing == "baseline":
        assert "orders_current" in data["baseline_problem"]
        assert "orders_v2" not in data["baseline_problem"]


def test_removed_version_is_reported_once_by_its_compiled_name(tmp_path, capsys):
    baseline = {
        "metadata": {"project_name": "p"},
        "nodes": {
            "model.p.orders.v2": {
                "name": "orders",
                "version": 2,
                "path": "orders_current.sql",
                "config": {"materialized": "table"},
            }
        },
        "child_map": {},
    }
    project = _make_project(
        tmp_path,
        models_sql={"orders_current": "SELECT a FROM t"},
        base_sql={"orders_current": "SELECT a FROM t"},
        manifest={"nodes": {}, "child_map": {}},
        base_manifest=baseline,
    )
    assert _do_check(_make_check_args(project, fmt="json")) == 1
    data = json.loads(capsys.readouterr().out)
    assert [m["model_name"] for m in data["models"]] == ["orders_current"]


def test_invalid_selection_cannot_be_waived_by_warning_policy(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("DBT_PLAN_WARNING_EXIT_CODE", "0")
    manifest = {
        "nodes": {"model.p.m1": {"name": "m1", "config": {"materialized": "table"}}},
        "child_map": {},
    }
    project = _make_project(
        tmp_path,
        models_sql={"m1": "SELECT a FROM t"},
        base_sql={"m1": "SELECT a FROM t"},
        manifest=manifest,
        base_manifest=manifest,
    )
    assert _do_check(_make_check_args(project, fmt="json", select="m1+2")) == 3
    assert capsys.readouterr().out == ""
