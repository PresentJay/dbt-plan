"""Versioned layout selection must never silently discard baseline models."""

import json
import shutil
from pathlib import Path

import pytest

from dbt_plan.cli import _do_check, _do_snapshot
from tests.test_dbt_e2e import (
    _dbt_compile,
    _dbt_plan,
    _missing_requirement,
    renamed_paths_project,  # noqa: F401 -- shared pytest fixture
)
from tests.test_snapshot_lifecycle import (
    _check_args,
    _minimal_manifest,
    _setup_target,
    _snapshot_args,
)


@pytest.fixture
def project(tmp_path, capsys):
    manifest = _minimal_manifest(
        {"orders": {"materialized": "incremental", "on_schema_change": "sync_all_columns"}}
    )
    manifest["nodes"]["model.my_project.orders"]["original_file_path"] = "models/orders.sql"
    _setup_target(tmp_path, {"orders": "select 1 as id, 2 as title"}, manifest)
    _do_snapshot(_snapshot_args(tmp_path))
    capsys.readouterr()
    return tmp_path


def metadata(project, value):
    (project / ".dbt-plan/base/provenance.json").write_text(json.dumps(value), encoding="utf-8")


def baseline_bytes(project):
    base = project / ".dbt-plan/base"
    return {p.relative_to(base): p.read_bytes() for p in base.rglob("*") if p.is_file()}


@pytest.mark.parametrize("windows_side", ["baseline", "current", "both"])
def test_windows_manifest_paths_work_across_snapshots(tmp_path, capsys, windows_side):
    manifest = _minimal_manifest(
        {"orders": {"materialized": "incremental", "on_schema_change": "sync_all_columns"}}
    )
    model = manifest["nodes"]["model.my_project.orders"]
    artifact = tmp_path / "target/manifest.json"
    compiled = tmp_path / "target/compiled/my_project/models/nested/orders.sql"
    compiled.parent.mkdir(parents=True)

    def write_revision(sql, windows):
        model.update(
            path=r"nested\orders.sql" if windows else "nested/orders.sql",
            original_file_path=r"models\nested\orders.sql"
            if windows
            else "models/nested/orders.sql",
            compiled_code=sql,
        )
        artifact.write_text(json.dumps(manifest), encoding="utf-8")
        compiled.write_text(sql, encoding="utf-8")

    write_revision("SELECT 1 AS id, 2 AS amount", windows_side != "current")
    _do_snapshot(_snapshot_args(tmp_path))
    assert (tmp_path / ".dbt-plan/base/manifest.json").read_bytes() == artifact.read_bytes()
    capsys.readouterr()

    write_revision("SELECT 1 AS id", windows_side != "baseline")
    args = _check_args(tmp_path)
    args.select = "orders"
    assert _do_check(args) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["uncompiled_models"] == []
    assert report["models"][0]["columns_removed"] == ["amount"]
    drop = next(
        finding for finding in report["findings"] if finding["rule_code"] == "ddl.drop_column"
    )
    assert drop["source"]["original_file_path"] == "models/nested/orders.sql"


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("missing", ["models", "extras"])
def test_snapshot_rejects_incomplete_layout_before_publication(tmp_path, existing, missing):
    """Exercise the real CLI, including a valid baseline as the positive control."""
    manifest = _minimal_manifest({"orders": {}, "customers": {}})
    manifest["nodes"]["model.my_project.orders"].update(
        original_file_path="models/orders.sql", path="orders.sql"
    )
    manifest["nodes"]["model.my_project.customers"].update(
        original_file_path="extras/customers.sql", path="customers.sql"
    )
    _setup_target(tmp_path, {"orders": "select 1 as id"}, manifest)
    root = tmp_path / "target/compiled/my_project"
    (root / "extras").mkdir()
    (root / "extras/customers.sql").write_text("select 2 as id")
    before = None
    if existing:
        result = _dbt_plan(["snapshot", "--project-dir", str(tmp_path)])
        assert result.returncode == 0, result.stderr
        result = _dbt_plan(["check", "--project-dir", str(tmp_path), "--format", "json"])
        assert result.returncode == 0, result.stderr
        before = baseline_bytes(tmp_path)
    shutil.rmtree(root / missing)
    # dbt show can leave only artifact SQL. The producer must not publish this
    # merely because _find_compiled_dir finds another declared root.
    manifest["nodes"]["model.my_project.inline"] = {
        "name": "inline",
        "original_file_path": "target/inline.sql",
        "config": {"materialized": "table"},
    }
    (tmp_path / "target/manifest.json").write_text(json.dumps(manifest))
    (root / "target").mkdir()
    (root / "target/inline.sql").write_text("select 3 as id")
    (root / "target/orphan.sql").write_text("select 4 as id")
    result = _dbt_plan(["snapshot", "--project-dir", str(tmp_path)])
    assert result.returncode == 3, result.stderr
    assert f"missing model directory: {missing}" in result.stderr
    assert "dbt compile" in result.stderr
    assert "recreate the baseline" not in result.stderr
    assert "Snapshot saved" not in result.stderr
    base = tmp_path / ".dbt-plan/base"
    if existing:
        assert baseline_bytes(tmp_path) == before
        assert list(base.parent.iterdir()) == [base]
    else:
        assert not base.exists()
        assert not list(base.parent.iterdir())


def test_snapshot_allows_partial_sql_with_reader_compatible_directories(project, capsys):
    """Missing files in a declared root remain reviewable; do not ban partial compile."""
    manifest_path = project / "target/manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["nodes"]["model.my_project.customers"] = {
        "name": "customers",
        "original_file_path": "models/customers.sql",
        "config": {"materialized": "table"},
    }
    manifest_path.write_text(json.dumps(manifest))
    _do_snapshot(_snapshot_args(project))
    capsys.readouterr()
    assert _do_check(_check_args(project)) == 2
    output = capsys.readouterr()
    assert "layout_version 1 is missing" not in output.err


@pytest.mark.parametrize("raw", ["{", "[]", "null", '{"nodes": []}'])
def test_snapshot_invalid_manifest_preserves_previous_baseline(project, raw):
    before = baseline_bytes(project)
    (project / "target/manifest.json").write_text(raw)
    result = _dbt_plan(["snapshot", "--project-dir", str(project)])
    assert result.returncode == 3, result.stderr
    assert "dbt compile" in result.stderr
    assert "Traceback" not in result.stderr
    assert baseline_bytes(project) == before


@pytest.mark.parametrize("flat", [False, True])
def test_snapshot_reader_compatibility_for_custom_paths_and_versions(tmp_path, flat):
    root = tmp_path / "target/compiled"
    if not flat:
        root /= "my_project"
    nodes = {}
    for version, directory, filename in [(1, "transforms", "orders_v1"), (2, "extra", "latest")]:
        folder = root / directory
        folder.mkdir(parents=True)
        (folder / f"{filename}.sql").write_text("select 1 as id")
        nodes[f"model.my_project.orders.v{version}"] = {
            "name": "orders",
            "version": version,
            "path": f"{filename}.sql",
            "original_file_path": f"{directory}/{filename}.sql",
            "config": {"materialized": "table"},
        }
    (tmp_path / "target/manifest.json").write_text(
        json.dumps(
            {
                "nodes": nodes,
                "metadata": {"project_name": "my_project"},
                "child_map": {},
            }
        )
    )
    result = _dbt_plan(["snapshot", "--project-dir", str(tmp_path)])
    assert result.returncode == 0, result.stderr
    result = _dbt_plan(["check", "--project-dir", str(tmp_path), "--format", "json"])
    assert result.returncode == 0, result.stderr


def test_new_snapshot_has_layout_version(project, capsys):
    stored = json.loads((project / ".dbt-plan/base/provenance.json").read_text())
    assert type(stored["layout_version"]) is int
    assert stored["layout_version"] == 1
    assert _do_check(_check_args(project)) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["analysis"]["baseline"]["layout_status"] == "versioned"


@pytest.mark.parametrize("layout", ["project-root", "model-root", "direct"])
@pytest.mark.parametrize("provenance", [False, True])
def test_legacy_layouts_are_read_only_and_detect_drops(project, capsys, layout, provenance):
    base = project / ".dbt-plan/base"
    (base / "inventory.json").unlink()  # Historical snapshots predate integrity inventories.
    if provenance:
        metadata(project, {"dbt_plan_version": "0.13.0"})
    else:
        (base / "provenance.json").unlink()
    if layout != "project-root":
        dest = base if layout == "direct" else base / "compiled"
        shutil.move(str(base / "compiled/models/orders.sql"), str(dest / "orders.sql"))
        (base / "compiled/models").rmdir()
        if layout == "direct":
            (base / "compiled").rmdir()
    before = baseline_bytes(project)
    (project / "target/compiled/my_project/models/orders.sql").write_text("select 1 as id")
    assert _do_check(_check_args(project)) == 1
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert result["models"][0]["safety"] == "destructive"
    assert result["analysis"]["baseline"]["layout_status"] == "legacy"
    assert result["analysis"]["baseline"]["layout_version"] is None
    assert "legacy/unversioned" in output.err
    assert baseline_bytes(project) == before


@pytest.mark.parametrize("version", [2, -1, 0, True, False, None, "1", 1.0, [], {}])
def test_invalid_explicit_version_fails_before_analysis(project, capsys, version):
    metadata(project, {"layout_version": version})
    before = baseline_bytes(project)
    args = _check_args(project)
    args.select = "does_not_exist"
    assert _do_check(args) == 3
    output = capsys.readouterr()
    assert output.out == ""
    assert "layout_version" in output.err
    assert "dbt-plan snapshot" in output.err
    assert baseline_bytes(project) == before


@pytest.mark.parametrize("raw", ['{"layout_version":', "[]", "null", "\xff"])
def test_unreadable_metadata_cannot_be_treated_as_legacy(project, capsys, raw):
    (project / ".dbt-plan/base/provenance.json").write_bytes(raw.encode("latin-1"))
    assert _do_check(_check_args(project)) == 3
    output = capsys.readouterr()
    assert output.out == ""
    assert "dbt-plan snapshot" in output.err


@pytest.mark.parametrize("mismatch", ["flattened", "missing-root", "nested-project", "mixed"])
def test_declared_layout_mismatch_is_error(project, capsys, mismatch):
    metadata(project, {"layout_version": 1})
    base = project / ".dbt-plan/base"
    (base / "inventory.json").unlink()  # Keep testing the historical layout boundary itself.
    compiled = base / "compiled"
    if mismatch == "missing-root":
        compiled.rename(base / "elsewhere")
    elif mismatch == "nested-project":
        (compiled / "my_project").mkdir()
        (compiled / "models").rename(compiled / "my_project/models")
    elif mismatch == "mixed":
        (compiled / "hidden.sql").write_text("select 1 as hidden")
    else:
        (compiled / "models/orders.sql").rename(compiled / "orders.sql")
        (compiled / "models").rmdir()
    assert _do_check(_check_args(project)) == 3
    output = capsys.readouterr()
    assert not output.out
    assert "dbt-plan snapshot" in output.err


@pytest.mark.parametrize("legacy", [False, True])
def test_baseline_uses_its_own_model_paths(tmp_path, capsys, legacy):
    manifest = _minimal_manifest(
        {
            "orders": {"materialized": "incremental", "on_schema_change": "sync_all_columns"},
            "catalog": {"materialized": "table"},
        }
    )
    orders = manifest["nodes"]["model.my_project.orders"]
    orders["original_file_path"] = "historic models/orders.sql"
    manifest["nodes"]["model.my_project.catalog"]["original_file_path"] = "models/catalog.sql"
    _setup_target(
        tmp_path, {"orders": "select 1 as id, 2 as amount", "catalog": "select 1 as id"}, manifest
    )
    target = tmp_path / "target"
    compiled = target / "compiled/my_project"
    (compiled / "historic models").mkdir()
    (compiled / "models/orders.sql").rename(compiled / "historic models/orders.sql")
    _do_snapshot(_snapshot_args(tmp_path))
    capsys.readouterr()
    if legacy:
        (tmp_path / ".dbt-plan/base/inventory.json").unlink()
        metadata(tmp_path, {"dbt_plan_version": "0.16.1"})
    before = baseline_bytes(tmp_path)

    (compiled / "historic models").rename(compiled / "current models")
    orders["original_file_path"] = "current models/orders.sql"
    (target / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (compiled / "current models/orders.sql").write_text("select 1 as id", encoding="utf-8")
    args = _check_args(tmp_path)
    args.fail_on = "destructive"
    assert _do_check(args) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["models"][0]["safety"] == "destructive"
    assert result["models"][0]["columns_removed"] == ["amount"]
    assert baseline_bytes(tmp_path) == before


def test_snapshot_drops_stale_sql_from_another_revision_model_path(tmp_path, capsys):
    """#346: a shared target keeps the previous revision's compiled SQL.

    `dbt compile` does not remove compiled SQL for a model path the current
    revision no longer uses, so a second `run` snapshots a tree holding both
    revisions' `orders.sql`. The snapshot must keep only the revision its
    manifest describes, and the following check must still report the drop
    the first run reported.
    """
    manifest = _minimal_manifest(
        {
            "orders": {"materialized": "incremental", "on_schema_change": "sync_all_columns"},
            "catalog": {"materialized": "table"},
        }
    )
    orders = manifest["nodes"]["model.my_project.orders"]
    orders["original_file_path"] = "historic models/orders.sql"
    manifest["nodes"]["model.my_project.catalog"]["original_file_path"] = "models/catalog.sql"
    target = tmp_path / "target"
    compiled = target / "compiled/my_project"
    (compiled / "historic models").mkdir(parents=True)
    (compiled / "historic models/orders.sql").write_text("select 1 as id, 2 as doomed")
    (compiled / "models").mkdir()
    (compiled / "models/catalog.sql").write_text("select 1 as id")
    # Stale compiled SQL the other revision left in the shared target.
    (compiled / "current models").mkdir()
    (compiled / "current models/orders.sql").write_text("select 1 as id")
    (target / "manifest.json").write_text(json.dumps(manifest))

    _do_snapshot(_snapshot_args(tmp_path))
    output = capsys.readouterr()
    assert "stale compiled SQL" in output.err
    assert "current models/orders.sql" in output.err
    base = tmp_path / ".dbt-plan/base/compiled"
    assert (base / "historic models/orders.sql").read_text() == "select 1 as id, 2 as doomed"
    assert (base / "models/catalog.sql").exists()
    assert not (base / "current models").exists()

    # The current revision moved the model and dropped the column.
    orders["original_file_path"] = "current models/orders.sql"
    (target / "manifest.json").write_text(json.dumps(manifest))
    args = _check_args(tmp_path)
    args.fail_on = "destructive"
    assert _do_check(args) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["models"][0]["columns_removed"] == ["doomed"]


def test_snapshot_keeps_unexplained_misplaced_sql_an_error(tmp_path):
    """#346: SQL no manifest model explains stays a layout error.

    A renamed model leaves compiled SQL whose stem matches no model in the
    snapshot manifest, so it cannot be told apart from genuinely misplaced
    SQL. The snapshot must still refuse, and say how to get a clean target.
    """
    manifest = _minimal_manifest({"orders": {}})
    manifest["nodes"]["model.my_project.orders"]["original_file_path"] = "models/orders.sql"
    _setup_target(tmp_path, {"orders": "select 1 as id"}, manifest)
    stray = tmp_path / "target/compiled/my_project/elsewhere"
    stray.mkdir()
    (stray / "orders_new.sql").write_text("select 1 as id")
    result = _dbt_plan(["snapshot", "--project-dir", str(tmp_path)])
    assert result.returncode == 3, result.stderr
    assert "misplaced SQL" in result.stderr
    assert "fresh target directory" in result.stderr
    assert not (tmp_path / ".dbt-plan/base").exists()


def test_snapshot_keeps_misplaced_sql_without_a_valid_current_copy(tmp_path, capsys):
    """#409 review: don't drop a stray file on the manifest alone.

    Start with `models/orders.sql` and `models/catalog.sql` in the compiled
    target, then move just the compiled `orders.sql` one level outside
    `models/`, with no valid copy left under `models/`. The snapshot has to
    refuse (exit 3) and leave the baseline alone: that moved file might be
    the model's only compiled SQL, not a leftover from another revision.
    Once a valid copy is back under `models/`, the same stray file really is
    a leftover and the snapshot can drop it.
    """
    manifest = _minimal_manifest(
        {
            "orders": {"materialized": "incremental", "on_schema_change": "sync_all_columns"},
            "catalog": {"materialized": "table"},
        }
    )
    manifest["nodes"]["model.my_project.orders"]["original_file_path"] = "models/orders.sql"
    manifest["nodes"]["model.my_project.catalog"]["original_file_path"] = "models/catalog.sql"
    _setup_target(
        tmp_path,
        {"orders": "select 1 as id, 2 as amount", "catalog": "select 1 as id"},
        manifest,
    )
    _do_snapshot(_snapshot_args(tmp_path))
    capsys.readouterr()
    before = baseline_bytes(tmp_path)

    compiled = tmp_path / "target/compiled/my_project"
    (compiled / "models/orders.sql").rename(compiled / "orders.sql")
    result = _dbt_plan(["snapshot", "--project-dir", str(tmp_path)])
    assert result.returncode == 3, result.stderr
    assert "misplaced SQL" in result.stderr
    assert "Snapshot saved" not in result.stderr
    assert baseline_bytes(tmp_path) == before

    # A valid current copy under the manifest-declared path is the evidence
    # the stray file is a leftover: the snapshot may drop it now.
    (compiled / "models/orders.sql").write_text("select 1 as id, 2 as amount")
    result = _dbt_plan(["snapshot", "--project-dir", str(tmp_path)])
    assert result.returncode == 0, result.stderr
    assert "stale compiled SQL" in result.stderr
    assert "orders.sql" in result.stderr
    base = tmp_path / ".dbt-plan/base/compiled"
    assert (base / "models/orders.sql").read_text() == "select 1 as id, 2 as amount"
    assert (base / "models/catalog.sql").exists()
    assert not (base / "orders.sql").exists()


@pytest.mark.parametrize("resource", ["snapshot", "python"])
def test_versioned_manifest_only_snapshot(project, capsys, resource):
    shutil.rmtree(project / "target/compiled")
    manifest = {
        "metadata": {"project_name": "my_project"},
        "nodes": {
            "snapshot.my_project.orders": {
                "name": "orders",
                "resource_type": "snapshot",
                "config": {"enabled": True, "materialized": "snapshot"},
            }
        },
    }
    if resource == "python":
        node = manifest["nodes"].pop("snapshot.my_project.orders")
        node.update(
            resource_type="model", language="python", original_file_path="models/orders.py"
        )
        node["config"]["materialized"] = "table"
        manifest["nodes"]["model.my_project.orders"] = node
    (project / "target/manifest.json").write_text(json.dumps(manifest))
    _do_snapshot(_snapshot_args(project))
    capsys.readouterr()
    assert _do_check(_check_args(project)) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["analysis"]["baseline"]["layout_version"] == 1


def test_metadata_failure_preserves_versioned_baseline(project, monkeypatch):
    before = baseline_bytes(project)
    original = Path.write_text

    def fail(path, *args, **kwargs):
        if path.name == "provenance.json":
            raise OSError("metadata publication failed")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", fail)
    with pytest.raises(OSError, match="metadata publication failed"):
        _do_snapshot(_snapshot_args(project))
    assert baseline_bytes(project) == before


def test_declared_sql_layout_requires_model_directory(project, capsys):
    (project / ".dbt-plan/base/inventory.json").unlink()  # Versioned, pre-inventory snapshot.
    shutil.rmtree(project / ".dbt-plan/base/compiled/models")
    assert _do_check(_check_args(project)) == 3
    output = capsys.readouterr()
    assert output.out == ""
    assert "dbt-plan snapshot" in output.err


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
@pytest.mark.parametrize("legacy", [False, True])
def test_baseline_manifest_problem_remains_warning(project, capsys, damage, legacy):
    (project / ".dbt-plan/base/inventory.json").unlink()  # Pre-inventory warning contract.
    if legacy:
        (project / ".dbt-plan/base/provenance.json").unlink()
    path = project / ".dbt-plan/base/manifest.json"
    if damage == "missing":
        path.unlink()
    else:
        path.write_text("{")
    assert _do_check(_check_args(project)) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["baseline_problem"] == damage


def test_custom_non_model_sql_is_not_a_layout_mismatch(project, capsys):
    base = project / ".dbt-plan/base"
    (base / "inventory.json").unlink()  # Exercise layout validation independently of hashes.
    tests = base / "compiled/checks"
    tests.mkdir()
    (tests / "assert_orders.sql").write_text("select 1")
    manifest = json.loads((base / "manifest.json").read_text())
    manifest["nodes"]["test.my_project.assert_orders"] = {
        "resource_type": "test",
        "original_file_path": "checks/assert_orders.sql",
    }
    (base / "manifest.json").write_text(json.dumps(manifest))
    assert _do_check(_check_args(project)) == 0


def test_layout_status_is_derived_not_trusted(project, capsys):
    metadata(project, {"layout_status": "versioned", "revision": "abc"})
    assert _do_check(_check_args(project)) == 0
    baseline = json.loads(capsys.readouterr().out)["analysis"]["baseline"]
    assert baseline["layout_status"] == "legacy"
    assert baseline["layout_version"] is None
    assert baseline["revision"] == "abc"


@pytest.mark.parametrize(
    "declared",
    [
        ".",
        "/",
        "///",
        "../orders.sql",
        r"..\outside\orders.sql",
        r"C:\outside\orders.sql",
        r"\outside\orders.sql",
        r"\\host\share\orders.sql",
        "C:outside/orders.sql",
        "C:/outside/orders.sql",
        "models/\norders.sql",
        "models/\torders.sql",
        "models/\x00orders.sql",
        "models/\x7forders.sql",
    ],
)
def test_invalid_manifest_model_path_is_clear_error(project, capsys, declared):
    (project / ".dbt-plan/base/inventory.json").unlink()  # Historical layout validation.
    path = project / ".dbt-plan/base/manifest.json"
    manifest = json.loads(path.read_text())
    manifest["nodes"]["model.my_project.orders"]["original_file_path"] = declared
    path.write_text(json.dumps(manifest))
    assert _do_check(_check_args(project)) == 3
    output = capsys.readouterr()
    assert output.out == ""
    assert "original_file_path" in output.err
    assert "dbt-plan snapshot" in output.err


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_custom_model_path_manifest_problem_remains_warning(project, capsys, damage):
    target = project / "target"
    (target / "compiled/my_project/models").rename(target / "compiled/my_project/transforms")
    manifest = json.loads((target / "manifest.json").read_text())
    manifest["nodes"]["model.my_project.orders"]["original_file_path"] = "transforms/orders.sql"
    (target / "manifest.json").write_text(json.dumps(manifest))
    _do_snapshot(_snapshot_args(project))
    baseline_manifest = project / ".dbt-plan/base/manifest.json"
    (baseline_manifest.parent / "inventory.json").unlink()  # Pre-inventory warning contract.
    if damage == "missing":
        baseline_manifest.unlink()
    else:
        baseline_manifest.write_text("{")
    capsys.readouterr()
    before = baseline_bytes(project)
    assert _do_check(_check_args(project)) == 2
    assert json.loads(capsys.readouterr().out)["baseline_problem"] == damage
    assert baseline_bytes(project) == before


@pytest.mark.parametrize("raw", ["null", "[]", '{"nodes": []}', '{"nodes": {"model.p.x": null}}'])
def test_malformed_manifest_shape_refuses_without_traceback(project, capsys, raw):
    (project / ".dbt-plan/base/inventory.json").unlink()  # Exercise legacy manifest validation.
    (project / ".dbt-plan/base/manifest.json").write_text(raw)
    assert _do_check(_check_args(project)) in (2, 3)
    output = capsys.readouterr()
    assert "Traceback" not in output.err


def test_explicit_empty_model_directory_is_supported(project, capsys):
    for base in [project / "target", project / ".dbt-plan/base"]:
        (base / "manifest.json").write_text(json.dumps(_minimal_manifest()))
    (project / "target/compiled/my_project/models/orders.sql").unlink()
    _do_snapshot(_snapshot_args(project))
    capsys.readouterr()
    assert _do_check(_check_args(project)) == 0
    assert json.loads(capsys.readouterr().out)["summary"]["total"] == 0


@pytest.mark.skipif(_missing_requirement() is not None, reason=_missing_requirement() or "")
@pytest.mark.parametrize("flatten", [False, True])
def test_real_dbt_unversioned_layouts(renamed_paths_project, flatten):  # noqa: F811
    _dbt_compile(renamed_paths_project)
    result = _dbt_plan(["snapshot", "--project-dir", str(renamed_paths_project)])
    assert result.returncode == 0, result.stderr
    base = renamed_paths_project / ".dbt-plan/base"
    (base / "inventory.json").unlink()  # Reproduce a genuinely historical snapshot.
    stored = json.loads((base / "provenance.json").read_text())
    del stored["layout_version"]
    (base / "provenance.json").write_text(json.dumps(stored))
    if flatten:
        for name in ("transformations", "extras"):
            folder = base / "compiled" / name
            for sql in folder.glob("*.sql"):
                sql.rename(base / "compiled" / sql.name)
            folder.rmdir()
    before = baseline_bytes(renamed_paths_project)
    result = _dbt_plan(["check", "--project-dir", str(renamed_paths_project), "--format", "json"])
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["summary"]["total"] == 0
    assert report["analysis"]["baseline"]["layout_status"] == "legacy"
    assert baseline_bytes(renamed_paths_project) == before
