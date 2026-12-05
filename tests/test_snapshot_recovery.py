"""Tests for snapshot corruption and recovery scenarios.

Verifies dbt-plan handles broken, incomplete, or unexpected snapshot states
gracefully — no crashes, clear errors, correct fallback behavior.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from dbt_plan.cli import _do_check, _do_snapshot

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _minimal_manifest(models: dict[str, dict] | None = None, project_name: str = "my_project"):
    """Build a minimal manifest.json dict."""
    nodes = {}
    child_map = {}
    for name, overrides in (models or {}).items():
        node_id = f"model.{project_name}.{name}"
        nodes[node_id] = {
            "name": name,
            "config": {
                "materialized": overrides.get("materialized", "table"),
                "on_schema_change": overrides.get("on_schema_change"),
                "enabled": overrides.get("enabled", True),
            },
            "columns": overrides.get("columns", {}),
        }
        child_map[node_id] = overrides.get("children", [])
    return {
        "nodes": nodes,
        "child_map": child_map,
        "metadata": {"project_name": project_name},
    }


def _snapshot_args(project_dir: Path) -> argparse.Namespace:
    return argparse.Namespace(
        project_dir=str(project_dir),
        target_dir="target",
    )


def _check_args(
    project_dir: Path, *, fmt: str = "json", no_color: bool = True
) -> argparse.Namespace:
    return argparse.Namespace(
        project_dir=str(project_dir),
        target_dir="target",
        base_dir=".dbt-plan/base",
        manifest=None,
        format=fmt,
        no_color=no_color,
        select=None,
        verbose=False,
        dialect=None,
    )


def _setup_target(project_dir: Path, models_sql: dict[str, str], manifest: dict):
    """Create target/compiled/{project}/models/*.sql and manifest.json."""
    models_dir = project_dir / "target" / "compiled" / "my_project" / "models"
    models_dir.mkdir(parents=True, exist_ok=True)
    for name, sql in models_sql.items():
        (models_dir / f"{name}.sql").write_text(sql)
    (project_dir / "target" / "manifest.json").write_text(json.dumps(manifest))


# ---------------------------------------------------------------------------
# 1. Corrupted manifest.json in snapshot
# ---------------------------------------------------------------------------


class TestCorruptedManifest:
    """Base manifest contains invalid JSON — _do_check should not crash."""

    def test_corrupted_base_manifest_is_reported_not_walked_past(self, tmp_path, capsys):
        """A base manifest that will not parse is not the revision it claims to be.

        It must not be skipped in silence: deleted-model detection is off, so a
        check that exits 0 would be a confident wrong answer (#155). The model
        diffs that can still be computed are still shown -- the report just has to
        say the baseline is unusable and refuse to exit clean.
        """
        project_dir = tmp_path / "project"
        project_dir.mkdir()

        manifest = _minimal_manifest({"dim_user": {"materialized": "table"}})

        # Current target
        _setup_target(project_dir, {"dim_user": "SELECT id, name FROM users"}, manifest)

        # Base snapshot with valid compiled SQL but corrupted manifest
        base_compiled = project_dir / ".dbt-plan" / "base" / "compiled"
        base_compiled.mkdir(parents=True)
        (base_compiled / "dim_user.sql").write_text("SELECT id FROM users")
        (project_dir / ".dbt-plan" / "base" / "manifest.json").write_text("{broken")

        exit_code = _do_check(_check_args(project_dir))
        captured = capsys.readouterr()
        result = json.loads(captured.out)

        assert exit_code == 2
        assert result["baseline_problem"] == "corrupt"
        assert result["summary"]["total"] == 1
        assert result["models"][0]["model_name"] == "dim_user"
        assert result["models"][0]["safety"] == "safe"

    def test_corrupted_current_manifest_returns_error(self, tmp_path, capsys):
        """Corrupted current manifest.json should return exit code 3 with error message."""
        project_dir = tmp_path / "project"
        project_dir.mkdir()

        # Current target with corrupted manifest
        models_dir = project_dir / "target" / "compiled" / "my_project" / "models"
        models_dir.mkdir(parents=True)
        (models_dir / "dim_user.sql").write_text("SELECT id, name FROM users")
        (project_dir / "target" / "manifest.json").write_text("{broken json")

        # Valid base snapshot
        base_compiled = project_dir / ".dbt-plan" / "base" / "compiled"
        base_compiled.mkdir(parents=True)
        (base_compiled / "dim_user.sql").write_text("SELECT id FROM users")
        base_manifest = _minimal_manifest({"dim_user": {"materialized": "table"}})
        (project_dir / ".dbt-plan" / "base" / "manifest.json").write_text(
            json.dumps(base_manifest)
        )

        exit_code = _do_check(_check_args(project_dir))
        captured = capsys.readouterr()

        assert exit_code == 3
        assert "Could not parse manifest.json" in captured.err


# ---------------------------------------------------------------------------
# 2. Empty manifest.json in snapshot
# ---------------------------------------------------------------------------


class TestEmptyManifest:
    """Base manifest.json is an empty string — json.JSONDecodeError should be caught."""

    def test_empty_base_manifest_is_a_corrupt_baseline(self, tmp_path, capsys):
        """Empty base manifest.json cannot claim to describe the baseline stats.

        Empty input is not JSON, so it is the corrupt case (#155), not a missing
        one: the snapshot is not the revision it claims to be, and a check that
        exits 0 on it would be a confident wrong answer.
        """
        project_dir = tmp_path / "project"
        project_dir.mkdir()

        manifest = _minimal_manifest({"dim_user": {"materialized": "table"}})
        _setup_target(project_dir, {"dim_user": "SELECT id, name FROM users"}, manifest)

        # Base snapshot with valid SQL but empty manifest
        base_compiled = project_dir / ".dbt-plan" / "base" / "compiled"
        base_compiled.mkdir(parents=True)
        (base_compiled / "dim_user.sql").write_text("SELECT id FROM users")
        (project_dir / ".dbt-plan" / "base" / "manifest.json").write_text("")

        exit_code = _do_check(_check_args(project_dir))
        captured = capsys.readouterr()
        result = json.loads(captured.out)

        assert exit_code == 2
        assert result["baseline_problem"] in ("missing", "corrupt")
        assert result["summary"]["total"] == 1

    def test_empty_current_manifest_returns_error(self, tmp_path, capsys):
        """Empty current manifest.json should return exit code 3 when diffs exist."""
        project_dir = tmp_path / "project"
        project_dir.mkdir()

        # Use different SQL so a diff is detected, forcing manifest load
        models_dir = project_dir / "target" / "compiled" / "my_project" / "models"
        models_dir.mkdir(parents=True)
        (models_dir / "dim_user.sql").write_text("SELECT id, name FROM users")
        (project_dir / "target" / "manifest.json").write_text("")

        base_compiled = project_dir / ".dbt-plan" / "base" / "compiled"
        base_compiled.mkdir(parents=True)
        (base_compiled / "dim_user.sql").write_text("SELECT id FROM users")
        base_manifest = _minimal_manifest({"dim_user": {"materialized": "table"}})
        (project_dir / ".dbt-plan" / "base" / "manifest.json").write_text(
            json.dumps(base_manifest)
        )

        exit_code = _do_check(_check_args(project_dir))
        captured = capsys.readouterr()

        assert exit_code == 3
        assert "Could not parse manifest.json" in captured.err

    def test_empty_current_manifest_is_an_error_even_with_no_diff(self, tmp_path, capsys):
        """An unreadable manifest is never a green light, changes or not.

        This used to return 0 on the reasoning that an unchanged project does not
        need the manifest. But dbt-plan now reads it to check that every model it
        declares actually compiled, and more to the point, "I could not read your
        project metadata" is not evidence of safety. The path with a diff already
        exited 2 (see the test above); this makes the two agree.
        """
        project_dir = tmp_path / "project"
        project_dir.mkdir()

        # Same SQL in both base and current -> no diff -> manifest never loaded
        models_dir = project_dir / "target" / "compiled" / "my_project" / "models"
        models_dir.mkdir(parents=True)
        (models_dir / "dim_user.sql").write_text("SELECT id FROM users")
        (project_dir / "target" / "manifest.json").write_text("")

        base_compiled = project_dir / ".dbt-plan" / "base" / "compiled"
        base_compiled.mkdir(parents=True)
        (base_compiled / "dim_user.sql").write_text("SELECT id FROM users")
        (project_dir / ".dbt-plan" / "base" / "manifest.json").write_text(
            json.dumps(_minimal_manifest({"dim_user": {"materialized": "table"}}))
        )

        exit_code = _do_check(_check_args(project_dir))
        captured = capsys.readouterr()

        assert exit_code == 3
        assert "manifest" in captured.err.lower()


# ---------------------------------------------------------------------------
# 3. Missing compiled SQL in snapshot but manifest exists
# ---------------------------------------------------------------------------


class TestMissingCompiledInSnapshot:
    """Snapshot has manifest.json but compiled/ is empty — all current models appear as 'added'."""

    def test_empty_base_compiled_shows_all_as_added(self, tmp_path, capsys):
        """Empty base compiled dir means every current model is 'added'."""
        project_dir = tmp_path / "project"
        project_dir.mkdir()

        manifest = _minimal_manifest(
            {
                "model_a": {"materialized": "table"},
                "model_b": {"materialized": "incremental", "on_schema_change": "fail"},
            }
        )
        _setup_target(
            project_dir,
            {
                "model_a": "SELECT id, name FROM users",
                "model_b": "SELECT order_id, ts FROM events",
            },
            manifest,
        )

        # Base snapshot: manifest exists, compiled dir exists but is empty
        base_compiled = project_dir / ".dbt-plan" / "base" / "compiled"
        base_compiled.mkdir(parents=True)
        (project_dir / ".dbt-plan" / "base" / "manifest.json").write_text(json.dumps(manifest))

        exit_code = _do_check(_check_args(project_dir))
        captured = capsys.readouterr()
        result = json.loads(captured.out)

        # All models should appear as added (not in base)
        assert result["summary"]["total"] == 2
        model_map = {m["model_name"]: m for m in result["models"]}
        assert model_map["model_a"]["safety"] == "safe"
        assert model_map["model_b"]["safety"] == "safe"
        assert exit_code == 2
        assert result["baseline_problem"]


# ---------------------------------------------------------------------------
# 4. Snapshot with extra non-SQL files
# ---------------------------------------------------------------------------


class TestExtraNonSQLFiles:
    """Snapshot contains .tmp, .bak files alongside .sql — only .sql should be compared."""

    def test_non_sql_files_ignored_in_diff(self, tmp_path, capsys):
        """Only .sql files in base/current should be compared."""
        project_dir = tmp_path / "project"
        project_dir.mkdir()

        manifest = _minimal_manifest({"model_a": {"materialized": "table"}})
        _setup_target(project_dir, {"model_a": "SELECT id, name FROM users"}, manifest)

        # Base snapshot with .sql + extra non-SQL files
        base_compiled = project_dir / ".dbt-plan" / "base" / "compiled"
        base_compiled.mkdir(parents=True)
        (base_compiled / "model_a.sql").write_text("SELECT id FROM users")
        (base_compiled / "model_a.sql.tmp").write_text("temp garbage")
        (base_compiled / "model_a.sql.bak").write_text("backup garbage")
        (base_compiled / "notes.txt").write_text("some notes")
        (base_compiled / ".DS_Store").write_bytes(b"\x00\x00")
        (project_dir / ".dbt-plan" / "base" / "manifest.json").write_text(json.dumps(manifest))

        exit_code = _do_check(_check_args(project_dir))
        captured = capsys.readouterr()
        result = json.loads(captured.out)

        # Only model_a should appear as modified (the .sql file changed)
        assert result["summary"]["total"] == 1
        assert result["models"][0]["model_name"] == "model_a"
        assert exit_code == 0

    def test_extra_files_in_current_also_ignored(self, tmp_path, capsys):
        """Non-.sql files in current target should also be ignored."""
        project_dir = tmp_path / "project"
        project_dir.mkdir()

        manifest = _minimal_manifest({"model_a": {"materialized": "table"}})

        # Set up target with extra files
        models_dir = project_dir / "target" / "compiled" / "my_project" / "models"
        models_dir.mkdir(parents=True)
        (models_dir / "model_a.sql").write_text("SELECT id FROM users")
        (models_dir / "model_a.sql.bak").write_text("backup")
        (models_dir / "random.tmp").write_text("temp")
        (project_dir / "target" / "manifest.json").write_text(json.dumps(manifest))

        # Base with same SQL content
        base_compiled = project_dir / ".dbt-plan" / "base" / "compiled"
        base_compiled.mkdir(parents=True)
        (base_compiled / "model_a.sql").write_text("SELECT id FROM users")
        (project_dir / ".dbt-plan" / "base" / "manifest.json").write_text(json.dumps(manifest))

        exit_code = _do_check(_check_args(project_dir))
        captured = capsys.readouterr()
        result = json.loads(captured.out)

        # No changes because only .sql files are compared and content is identical
        assert result["summary"]["total"] == 0
        assert exit_code == 0


# ---------------------------------------------------------------------------
# 5. Partially written snapshot (interrupted mid-write)
# ---------------------------------------------------------------------------


class TestPartialSnapshot:
    """Snapshot has only a subset of model files — missing ones appear as 'added'."""

    def test_partial_base_missing_models_appear_as_added(self, tmp_path, capsys):
        """If base only has model_a.sql, but current has model_a + model_b,
        model_b should appear as 'added'."""
        project_dir = tmp_path / "project"
        project_dir.mkdir()

        manifest = _minimal_manifest(
            {
                "model_a": {"materialized": "table"},
                "model_b": {"materialized": "table"},
                "model_c": {"materialized": "view"},
            }
        )
        _setup_target(
            project_dir,
            {
                "model_a": "SELECT id FROM users",
                "model_b": "SELECT id, name FROM orders",
                "model_c": "SELECT order_id FROM events",
            },
            manifest,
        )

        # Base snapshot: only model_a was written (interrupted mid-write)
        base_compiled = project_dir / ".dbt-plan" / "base" / "compiled"
        base_compiled.mkdir(parents=True)
        (base_compiled / "model_a.sql").write_text("SELECT id FROM users")
        # model_b and model_c are missing from base
        (project_dir / ".dbt-plan" / "base" / "manifest.json").write_text(json.dumps(manifest))

        exit_code = _do_check(_check_args(project_dir))
        captured = capsys.readouterr()
        result = json.loads(captured.out)

        # model_a is unchanged (same SQL) -> not in results
        # model_b and model_c are "added" (not in base)
        model_names = {m["model_name"] for m in result["models"]}
        assert "model_a" not in model_names  # unchanged
        assert "model_b" in model_names  # added
        assert "model_c" in model_names  # added
        assert result["summary"]["total"] == 2
        assert exit_code == 2
        assert result["baseline_problem"]  # added models are safe


# ---------------------------------------------------------------------------
# 6. Re-snapshot after check (full lifecycle)
# ---------------------------------------------------------------------------


class TestReSnapshotAfterCheck:
    """Snapshot -> modify -> check (changes) -> re-snapshot -> check (no changes)."""

    def test_full_lifecycle(self, tmp_path, capsys):
        project_dir = tmp_path / "project"
        project_dir.mkdir()

        manifest = _minimal_manifest({"dim_user": {"materialized": "table"}})

        # Step 1: Initial target
        _setup_target(project_dir, {"dim_user": "SELECT id FROM users"}, manifest)

        # Step 2: Snapshot
        _do_snapshot(_snapshot_args(project_dir))
        capsys.readouterr()  # discard

        # Step 3: Modify model
        models_dir = project_dir / "target" / "compiled" / "my_project" / "models"
        (models_dir / "dim_user.sql").write_text("SELECT id, name, email FROM users")

        # Step 4: Check -> should show changes
        exit_code = _do_check(_check_args(project_dir))
        captured = capsys.readouterr()
        result = json.loads(captured.out)
        assert result["summary"]["total"] == 1
        assert result["models"][0]["model_name"] == "dim_user"
        assert exit_code == 0

        # Step 5: Re-snapshot (overwrites old snapshot with current state)
        _do_snapshot(_snapshot_args(project_dir))
        capsys.readouterr()  # discard

        # Step 6: Check again -> should show NO changes
        exit_code = _do_check(_check_args(project_dir))
        captured = capsys.readouterr()
        result = json.loads(captured.out)
        assert result["summary"]["total"] == 0
        assert exit_code == 0


# ---------------------------------------------------------------------------
# 7. Snapshot dir is a file, not a directory
# ---------------------------------------------------------------------------


class TestSnapshotDirIsFile:
    """`.dbt-plan/base` is a regular file instead of a directory."""

    def test_snapshot_overwrites_file_with_directory(self, tmp_path, capsys):
        """_do_snapshot should handle the case where base_dir is a file.

        shutil.rmtree raises NotADirectoryError on a file. The snapshot
        command should either handle this gracefully or we document the bug.
        """
        project_dir = tmp_path / "project"
        project_dir.mkdir()

        manifest = _minimal_manifest({"dim_user": {"materialized": "table"}})
        _setup_target(project_dir, {"dim_user": "SELECT id FROM users"}, manifest)

        # Create .dbt-plan/base as a regular FILE (not directory)
        dbt_plan_dir = project_dir / ".dbt-plan"
        dbt_plan_dir.mkdir(parents=True)
        base_file = dbt_plan_dir / "base"
        base_file.write_text("I am a file, not a directory")

        # _do_snapshot calls shutil.rmtree(base_dir) when base_dir.exists()
        # shutil.rmtree on a file raises NotADirectoryError
        # This is a potential bug — let's see if it crashes
        try:
            _do_snapshot(_snapshot_args(project_dir))
            # If it succeeds, verify the snapshot was created properly
            captured = capsys.readouterr()
            assert "Snapshot saved" in captured.err
            assert "Snapshot saved" not in captured.out
            assert (project_dir / ".dbt-plan" / "base" / "compiled").is_dir()
            snapshot_succeeded = True
        except (NotADirectoryError, OSError):
            snapshot_succeeded = False

        if not snapshot_succeeded:
            # This is a bug: _do_snapshot should handle file-instead-of-dir
            pytest.fail(
                "BUG: _do_snapshot crashes when .dbt-plan/base is a file. "
                "shutil.rmtree cannot remove a regular file."
            )

    def test_check_when_base_is_file_returns_error(self, tmp_path, capsys):
        """_do_check should return error exit code when base_dir is a file."""
        project_dir = tmp_path / "project"
        project_dir.mkdir()

        manifest = _minimal_manifest({"dim_user": {"materialized": "table"}})
        _setup_target(project_dir, {"dim_user": "SELECT id FROM users"}, manifest)

        # Create .dbt-plan/base as a regular file
        dbt_plan_dir = project_dir / ".dbt-plan"
        dbt_plan_dir.mkdir(parents=True)
        (dbt_plan_dir / "base").write_text("I am a file")

        # _do_check looks for base_dir / "compiled" which would fail on a file
        exit_code = _do_check(_check_args(project_dir))
        capsys.readouterr()

        # Should return error exit code, not crash with unhandled exception
        assert exit_code == 3


# ---------------------------------------------------------------------------
# 8. Very old snapshot with completely different models
# ---------------------------------------------------------------------------


class TestCompletelyDifferentModels:
    """Base has A, B, C; current has D, E, F. All old removed, all new added."""

    def test_all_removed_and_all_added(self, tmp_path, capsys):
        project_dir = tmp_path / "project"
        project_dir.mkdir()

        # Base snapshot: models A, B, C
        base_manifest = _minimal_manifest(
            {
                "model_a": {"materialized": "table"},
                "model_b": {"materialized": "view"},
                "model_c": {"materialized": "incremental", "on_schema_change": "ignore"},
            }
        )
        base_compiled = project_dir / ".dbt-plan" / "base" / "compiled"
        base_compiled.mkdir(parents=True)
        (base_compiled / "model_a.sql").write_text("SELECT a1, a2 FROM src_a")
        (base_compiled / "model_b.sql").write_text("SELECT b1, b2 FROM src_b")
        (base_compiled / "model_c.sql").write_text("SELECT c1, c2 FROM src_c")
        (project_dir / ".dbt-plan" / "base" / "manifest.json").write_text(
            json.dumps(base_manifest)
        )

        # Current: completely different models D, E, F
        current_manifest = _minimal_manifest(
            {
                "model_d": {"materialized": "table"},
                "model_e": {"materialized": "view"},
                "model_f": {"materialized": "incremental", "on_schema_change": "sync_all_columns"},
            }
        )
        _setup_target(
            project_dir,
            {
                "model_d": "SELECT d1, d2 FROM src_d",
                "model_e": "SELECT e1, e2 FROM src_e",
                "model_f": "SELECT f1, f2 FROM src_f",
            },
            current_manifest,
        )

        exit_code = _do_check(_check_args(project_dir))
        captured = capsys.readouterr()
        result = json.loads(captured.out)

        model_map = {m["model_name"]: m for m in result["models"]}

        # 6 total changes: 3 removed + 3 added
        assert result["summary"]["total"] == 6

        # Old models are removed -> destructive (except ephemeral)
        assert model_map["model_a"]["safety"] == "destructive"
        assert model_map["model_b"]["safety"] == "destructive"
        # model_c is incremental, removed -> destructive
        assert model_map["model_c"]["safety"] == "destructive"

        # New models are added -> safe
        assert model_map["model_d"]["safety"] == "safe"
        assert model_map["model_e"]["safety"] == "safe"
        assert model_map["model_f"]["safety"] == "safe"

        # Exit code 1 because of destructive removals
        assert exit_code == 1

    def test_removed_models_operations(self, tmp_path, capsys):
        """Removed models should have 'MODEL REMOVED' operation."""
        project_dir = tmp_path / "project"
        project_dir.mkdir()

        base_manifest = _minimal_manifest(
            {
                "old_model": {"materialized": "table"},
            }
        )
        base_compiled = project_dir / ".dbt-plan" / "base" / "compiled"
        base_compiled.mkdir(parents=True)
        (base_compiled / "old_model.sql").write_text("SELECT 1 AS id")
        (project_dir / ".dbt-plan" / "base" / "manifest.json").write_text(
            json.dumps(base_manifest)
        )

        current_manifest = _minimal_manifest(
            {
                "new_model": {"materialized": "table"},
            }
        )
        _setup_target(project_dir, {"new_model": "SELECT 2 AS id"}, current_manifest)

        _do_check(_check_args(project_dir))
        captured = capsys.readouterr()
        result = json.loads(captured.out)

        model_map = {m["model_name"]: m for m in result["models"]}

        # Removed model should have MODEL REMOVED operation
        old_ops = [op["operation"] for op in model_map["old_model"]["operations"]]
        assert "MODEL REMOVED" in old_ops

        # Added model (table) should have CREATE OR REPLACE TABLE
        new_ops = [op["operation"] for op in model_map["new_model"]["operations"]]
        assert "CREATE OR REPLACE TABLE" in new_ops


# ---------------------------------------------------------------------------
# 9. Base manifest missing entirely (not corrupted, just absent)
# ---------------------------------------------------------------------------


class TestBaseManifestMissing:
    """Base snapshot has compiled SQL but no manifest.json at all."""

    def test_check_works_without_base_manifest(self, tmp_path, capsys):
        """The model diff can still be read, but the check must not exit 0.

        With the base manifest gone, deleted-model detection is off and the
        baseline is not the revision it claims to be, so the report has to say so
        and the exit code has to refuse to pass (see #155). The diff itself is
        computed from the compiled SQL and is still reported.
        """
        project_dir = tmp_path / "project"
        project_dir.mkdir()

        manifest = _minimal_manifest({"dim_user": {"materialized": "table"}})
        _setup_target(project_dir, {"dim_user": "SELECT id, name FROM users"}, manifest)

        # Base: compiled SQL but NO manifest.json
        base_compiled = project_dir / ".dbt-plan" / "base" / "compiled"
        base_compiled.mkdir(parents=True)
        (base_compiled / "dim_user.sql").write_text("SELECT id FROM users")
        # Deliberately no manifest.json in base

        exit_code = _do_check(_check_args(project_dir))
        captured = capsys.readouterr()
        result = json.loads(captured.out)

        assert exit_code == 2
        assert result["baseline_problem"] == "missing"
        assert result["summary"]["total"] == 1
        assert result["models"][0]["model_name"] == "dim_user"


# ---------------------------------------------------------------------------
# 10. Snapshot with binary files mixed in
# ---------------------------------------------------------------------------


class TestBinaryFilesInSnapshot:
    """Snapshot contains binary files (.pyc, .DS_Store) — should be ignored."""

    def test_binary_files_do_not_interfere(self, tmp_path, capsys):
        project_dir = tmp_path / "project"
        project_dir.mkdir()

        manifest = _minimal_manifest({"model_a": {"materialized": "table"}})
        _setup_target(project_dir, {"model_a": "SELECT id, name FROM users"}, manifest)

        base_compiled = project_dir / ".dbt-plan" / "base" / "compiled"
        base_compiled.mkdir(parents=True)
        (base_compiled / "model_a.sql").write_text("SELECT id FROM users")
        # Add binary junk files
        (base_compiled / "__pycache__").mkdir()
        (base_compiled / "__pycache__" / "something.pyc").write_bytes(b"\x00\x01\x02\x03\xff\xfe")
        (project_dir / ".dbt-plan" / "base" / "manifest.json").write_text(json.dumps(manifest))

        exit_code = _do_check(_check_args(project_dir))
        captured = capsys.readouterr()
        result = json.loads(captured.out)

        # Only the .sql file should be compared
        assert result["summary"]["total"] == 1
        assert result["models"][0]["model_name"] == "model_a"
        assert exit_code == 0


@pytest.mark.parametrize("missing", [["orders"], ["orders", "reader"]])
def test_missing_baseline_sql_is_not_a_new_safe_model(tmp_path, capsys, missing):
    from dbt_plan.cli import _do_check, _do_snapshot

    manifest = _minimal_manifest({"orders": {}, "reader": {}})
    _setup_target(
        tmp_path,
        {"orders": "select id, tax from raw", "reader": "select tax from orders"},
        manifest,
    )
    _do_snapshot(_snapshot_args(tmp_path))
    # Exercise recovery warnings for a historical snapshot without recorded hashes.
    (tmp_path / ".dbt-plan/base/inventory.json").unlink()
    for name in missing:
        next((tmp_path / ".dbt-plan/base/compiled").rglob(name + ".sql")).unlink()
    _setup_target(
        tmp_path, {"orders": "select id from raw", "reader": "select tax from orders"}, manifest
    )
    capsys.readouterr()
    code = _do_check(_check_args(tmp_path))
    report = json.loads(capsys.readouterr().out)
    assert code != 0
    assert "orders" in report["baseline_problem"]


def _incremental_drop_manifest():
    return {
        "nodes": {
            "model.my_project.orders": {
                "name": "orders",
                "config": {"materialized": "incremental"},
                "unrendered_config": {"on_schema_change": "sync_all_columns"},
                "columns": {"id": {"name": "id", "data_type": "INT"}},
            }
        },
        "child_map": {},
        "metadata": {"project_name": "my_project"},
    }


def _snapshot_tree_bytes(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_check_interrupted_snapshot_points_to_retained_backup_and_leaves_files_untouched(
    tmp_path,
):
    import subprocess
    import sys

    manifest = _incremental_drop_manifest()
    _setup_target(tmp_path, {"orders": "SELECT 1 AS id, 2 AS doomed"}, manifest)
    assert (
        subprocess.run(
            [sys.executable, "-m", "dbt_plan.cli", "snapshot", "--project-dir", str(tmp_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        ).returncode
        == 0
    )

    _setup_target(tmp_path, {"orders": "SELECT 1 AS id"}, manifest)
    intact = subprocess.run(
        [
            sys.executable,
            "-m",
            "dbt_plan.cli",
            "check",
            "--project-dir",
            str(tmp_path),
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert intact.returncode == 1
    assert json.loads(intact.stdout)["models"][0]["columns_removed"] == ["doomed"]

    kill_script = (
        "import os, sys; from pathlib import Path\n"
        "orig = Path.rename\n"
        "def kill_after_backup(self, dst):\n"
        "    res = orig(self, dst)\n"
        "    if dst.parent.name.startswith('.snapshot-backup-'):\n"
        "        os._exit(1)\n"
        "    return res\n"
        "Path.rename = kill_after_backup\n"
        "from dbt_plan.cli import main\n"
        "sys.argv = ['dbt-plan', 'snapshot', '--project-dir', sys.argv[1]]\n"
        "main()\n"
    )
    killed = subprocess.run(
        [sys.executable, "-c", kill_script, str(tmp_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert killed.returncode == 1

    dbt_plan_dir = tmp_path / ".dbt-plan"
    assert not (dbt_plan_dir / "base").exists()
    backups = list(dbt_plan_dir.glob(".snapshot-backup-*/base"))
    stages = list(dbt_plan_dir.glob(".snapshot-stage-*"))
    assert len(backups) == 1
    assert len(stages) == 1
    before_bytes = _snapshot_tree_bytes(dbt_plan_dir)

    broken = subprocess.run(
        [
            sys.executable,
            "-m",
            "dbt_plan.cli",
            "check",
            "--project-dir",
            str(tmp_path),
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert broken.returncode == 3
    assert broken.stdout == ""
    assert str(backups[0].absolute()) in broken.stderr
    assert "docs/snapshot-recovery.md" in broken.stderr
    assert "Run 'dbt-plan snapshot'" not in broken.stderr
    assert _snapshot_tree_bytes(dbt_plan_dir) == before_bytes
    assert list(dbt_plan_dir.glob(".snapshot-stage-*")) == stages

    backups[0].rename(dbt_plan_dir / "base")
    restored = subprocess.run(
        [
            sys.executable,
            "-m",
            "dbt_plan.cli",
            "check",
            "--project-dir",
            str(tmp_path),
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert restored.returncode == 1
    assert json.loads(restored.stdout)["models"][0]["columns_removed"] == ["doomed"]


def test_check_missing_baseline_keeps_setup_guidance_without_retained_backup(tmp_path, capsys):
    manifest = _minimal_manifest({"orders": {}})
    _setup_target(tmp_path, {"orders": "SELECT 1 AS id"}, manifest)

    # No .dbt-plan dir at all
    assert _do_check(_check_args(tmp_path)) == 3
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Run 'dbt-plan snapshot' first." in captured.err
    assert "docs/snapshot-recovery.md" not in captured.err

    # Incomplete staging directory and empty backup container are not backups
    (tmp_path / ".dbt-plan/.snapshot-stage-incomplete/compiled").mkdir(parents=True)
    (tmp_path / ".dbt-plan/.snapshot-backup-empty").mkdir(parents=True)
    assert _do_check(_check_args(tmp_path)) == 3
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Run 'dbt-plan snapshot' first." in captured.err
    assert "docs/snapshot-recovery.md" not in captured.err


def test_check_missing_baseline_lists_multiple_backups_and_respects_custom_base_dir(
    tmp_path, capsys, monkeypatch
):
    manifest = _minimal_manifest({"orders": {}})
    _setup_target(tmp_path, {"orders": "SELECT 1 AS id"}, manifest)
    backup_b = tmp_path / ".dbt-plan/.snapshot-backup-b/base"
    backup_a = tmp_path / ".dbt-plan/.snapshot-backup-a/base"
    backup_link = tmp_path / ".dbt-plan/.snapshot-backup-link/base"
    backup_b.mkdir(parents=True)
    backup_a.mkdir(parents=True)
    backup_link.parent.mkdir(parents=True)

    original_is_symlink = Path.is_symlink

    def fake_is_symlink(self: Path) -> bool:
        if self == backup_link:
            return True
        return original_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)

    # Default base missing: lists all backups in deterministic order, none modified
    assert _do_check(_check_args(tmp_path)) == 3
    captured = capsys.readouterr()
    assert captured.out == ""
    idx_a = captured.err.index(str(backup_a.absolute()))
    idx_b = captured.err.index(str(backup_b.absolute()))
    idx_link = captured.err.index(str(backup_link.absolute()))
    assert idx_a < idx_b < idx_link
    assert "docs/snapshot-recovery.md" in captured.err
    assert "Run 'dbt-plan snapshot'" not in captured.err
    assert backup_a.is_dir() and backup_b.is_dir()

    # Custom --base-dir does not consult default .dbt-plan retained backups
    args = _check_args(tmp_path)
    args.base_dir = "custom/base"
    assert _do_check(args) == 3
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Run 'dbt-plan snapshot' first." in captured.err
    assert "docs/snapshot-recovery.md" not in captured.err
