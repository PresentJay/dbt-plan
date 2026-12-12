"""Opt-in smoke for dbt Core and DuckDB on native Windows."""

import json
import os
import sys

import pytest

from tests.test_dbt_e2e import _dbt_compile, _dbt_plan


@pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("DBT_PLAN_WINDOWS_SMOKE") != "1",
    reason="opt in on native Windows with DBT_PLAN_WINDOWS_SMOKE=1",
)
def test_native_windows_compile_to_report(dbt_project):
    config = dbt_project / "dbt_project.yml"
    config.write_text(config.read_text().replace('["models"]', '["warehouse/models"]'))
    warehouse = dbt_project / "warehouse"
    warehouse.mkdir()
    (dbt_project / "models").rename(warehouse / "models")

    _dbt_compile(dbt_project)
    manifest = (dbt_project / "target/manifest.json").read_bytes()
    snapshot = _dbt_plan(["snapshot", "--project-dir", str(dbt_project)])
    assert snapshot.returncode == 0, snapshot.stdout + snapshot.stderr
    assert (dbt_project / ".dbt-plan/base/manifest.json").read_bytes() == manifest

    check = ["check", "--format", "json", "--project-dir", str(dbt_project)]
    unchanged = _dbt_plan(check)
    assert unchanged.returncode == 0, unchanged.stdout + unchanged.stderr
    assert not json.loads(unchanged.stdout)["models"]

    source = "warehouse/models/marts/fct_orders.sql"
    model = dbt_project / source
    model.write_text(model.read_text().replace("    customer_uuid,\n", ""))
    _dbt_compile(dbt_project)
    changed = _dbt_plan(check)
    assert changed.returncode == 1, changed.stdout + changed.stderr
    report = json.loads(changed.stdout)
    orders = next(m for m in report["models"] if m["model_name"] == "fct_orders")
    assert orders["columns_removed"] == ["customer_uuid"]
    drop = next(f for f in report["findings"] if f["rule_code"] == "ddl.drop_column")
    assert drop["source"]["original_file_path"] == source
