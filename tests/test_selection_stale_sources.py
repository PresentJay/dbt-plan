"""Selection must not let unrelated paths exhaust the freshness warning limit."""

import copy
import json
import os

import pytest

from tests.test_audit24_cli import check, project, save


@pytest.mark.parametrize("unrelated_count", [4, 5, 8])
@pytest.mark.parametrize("shared_path", [None, "dbt_project.yml", "models/schema.yml"])
def test_unrelated_sources_cannot_hide_shared_changes(
    tmp_path, capsys, unrelated_count, shared_path
):
    manifest = project(tmp_path, after="select 1 as id, 2 as tax")
    source_dir = tmp_path / "aaa_unrelated"
    source_dir.mkdir()
    for number in range(unrelated_count):
        name = f"unrelated_{number}"
        node = copy.deepcopy(manifest["nodes"]["model.bookshop.orders"])
        node.update(
            name=name,
            original_file_path=f"aaa_unrelated/{name}.sql",
            raw_code="select 1 as id",
        )
        manifest["nodes"][f"model.bookshop.{name}"] = node
        (source_dir / f"{name}.sql").write_text(node["raw_code"], encoding="utf-8")

    # Sorted source directories put all unrelated model paths before models/
    # and the project file. Only the shared path must affect --select orders.
    save(tmp_path, manifest, base=True)
    save(tmp_path, manifest)
    manifest_path = tmp_path / "target/manifest.json"
    manifest_mtime = manifest_path.stat().st_mtime
    # The synthetic compiled SQL is the selected model's only compilation
    # evidence. With no run_results to confirm it, the freshness check falls
    # back to file age with one second of tolerance, and write order alone left
    # the compiled file a hair older than the manifest. On a filesystem with
    # two-second timestamps (Windows CI) that rounds into a stale-input warning
    # for models/orders.sql. Pin it to the manifest's own time.
    compiled = tmp_path / "target/compiled/bookshop/models/orders.sql"
    os.utime(compiled, (manifest_mtime, manifest_mtime))
    timestamp = manifest_mtime + 2
    for path in source_dir.iterdir():
        os.utime(path, (timestamp, timestamp))
    if shared_path:
        source = tmp_path / shared_path
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("# changed shared configuration\n", encoding="utf-8")
        os.utime(source, (timestamp, timestamp))

    code, report = check(tmp_path, capsys, select="orders")
    assert code == (2 if shared_path else 0), report
    assert report["stale_sources"] == ([shared_path] if shared_path else [])


@pytest.mark.parametrize("refresh_rates", [False, True])
def test_selection_checks_other_inputs_to_downstream_models(tmp_path, capsys, refresh_rates):
    query = "select 1 as id"
    manifest = project(tmp_path, before=query, after=query)
    orders = manifest["nodes"]["model.bookshop.orders"]
    orders.update(compiled=True, compiled_code=query)
    for name in ("combined", "rates", "unrelated"):
        node = copy.deepcopy(orders)
        node.update(name=name, original_file_path=f"models/{name}.sql")
        manifest["nodes"][f"model.bookshop.{name}"] = node
        for directory in (".dbt-plan/base/compiled/models", "target/compiled/bookshop/models"):
            (tmp_path / directory / f"{name}.sql").write_text(query)
    manifest["child_map"] = {
        "model.bookshop.orders": ["model.bookshop.combined"],
        "model.bookshop.rates": ["model.bookshop.combined", "model.bookshop.unrelated"],
    }
    save(tmp_path, manifest, base=True)
    manifest["metadata"]["invocation_id"] = "current-compile"
    save(tmp_path, manifest)
    refreshed = ["orders", "combined"] + (["rates"] if refresh_rates else [])
    (tmp_path / "target/run_results.json").write_text(
        json.dumps(
            {
                "metadata": {"invocation_id": "current-compile"},
                "results": [
                    {"unique_id": f"model.bookshop.{name}", "status": "success"}
                    for name in refreshed
                ],
            }
        )
    )
    code, report = check(tmp_path, capsys, "orders")
    assert code == (0 if refresh_rates else 2)
    assert report["stale_sources"] == ([] if refresh_rates else ["models/rates.sql"])
    assert report["models"] == []
