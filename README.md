# dbt-plan

[![CI](https://github.com/PresentJay/dbt-plan/actions/workflows/ci.yml/badge.svg)](https://github.com/PresentJay/dbt-plan/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/dbt-plan.svg)](https://pypi.org/project/dbt-plan/)

Static analysis tool that warns about risky DDL changes before `dbt run`.

Like `terraform plan` for dbt, and used the same way: you run it **before** the thing
that changes your warehouse, not only in CI afterwards.

Analyzes compiled SQL files from warehouses including Snowflake, BigQuery,
Redshift, Postgres and DuckDB through one code path. SQL dialect support varies;
see [analysis limits](https://github.com/PresentJay/dbt-plan/blob/main/docs/analysis-limits.md).

## What It Looks Like

```
$ dbt-plan check

dbt-plan -- 4 model(s) changed
  dialect: snowflake (default; adapter: unknown)
  baseline: unknown revision, unknown snapshot time


Review required: DESTRUCTIVE (before policy; exit policy is separate)
Next: Review the finding evidence and affected source files before running dbt.
Next: Resolve the unreadable downstream SQL and recompile before rerunning check.

DESTRUCTIVE  int_order_enriched (incremental, sync_all_columns)
  ADD COLUMN  billing_method
  ADD COLUMN  shipping_city
  DROP COLUMN  billing_info
  DROP COLUMN  shipping_info
  Downstream: dim_customers, fct_daily_sales (2 model(s))
  >> BROKEN_REF  fct_daily_sales: reads dropped column(s): shipping_info

SAFE  dim_customers (table)
  CREATE OR REPLACE TABLE

SAFE  dim_publishers (table)
  CREATE OR REPLACE TABLE

SAFE  fct_daily_sales (incremental, append_new_columns)
  ADD COLUMN  total_sales

Causal explanations (before policy)

- DESTRUCTIVE cascade.broken_ref: source model.sample.int_order_enriched; affected model.sample.fct_daily_sales
  reads dropped column(s): shipping_info
  Source change: added billing_method, shipping_city; removed billing_info, shipping_info
  Affected/evidence columns: (not recorded); evidence: legacy_cascade / unknown / provenance_unavailable; raw risk: broken_ref; waiver eligible: false
  Review: provenance_unavailable
  Source config: materialized=incremental; on_schema_change=None
  Affected config: materialized=incremental; on_schema_change=None
  Step: model.sample.int_order_enriched -> model.sample.fct_daily_sales; exact direct compiled read; root attribution not established; removed shipping_info
    Config: materialized=incremental; on_schema_change=None

- DESTRUCTIVE ddl.drop_column: source model.sample.int_order_enriched; affected model.sample.int_order_enriched
  DROP COLUMN; column: billing_info
  Source change: added billing_method, shipping_city; removed billing_info, shipping_info
  Affected/evidence columns: billing_info, billing_method, customer_id, order_date, order_id, revenue, shipping_city, shipping_info; 1 columns omitted; evidence: compiled_sql / exact / column_diff_checked; raw risk: destructive; waiver eligible: true
  Compiled SQL (not a source/Jinja line): target/compiled/sample/models/int_order_enriched.sql
  Source config: materialized=incremental; on_schema_change=None
  Affected config: materialized=incremental; on_schema_change=None

- DESTRUCTIVE ddl.add_column: source model.sample.int_order_enriched; affected model.sample.int_order_enriched
  ADD COLUMN; column: billing_method
  Source change: added billing_method, shipping_city; removed billing_info, shipping_info
  Affected/evidence columns: billing_info, billing_method, customer_id, order_date, order_id, revenue, shipping_city, shipping_info; 1 columns omitted; evidence: compiled_sql / exact / column_diff_checked; raw risk: destructive; waiver eligible: true
  Compiled SQL (not a source/Jinja line): target/compiled/sample/models/int_order_enriched.sql
  Source config: materialized=incremental; on_schema_change=None
  Affected config: materialized=incremental; on_schema_change=None

- DESTRUCTIVE ddl.add_column: source model.sample.int_order_enriched; affected model.sample.int_order_enriched
  ADD COLUMN; column: shipping_city
  Source change: added billing_method, shipping_city; removed billing_info, shipping_info
  Affected/evidence columns: billing_info, billing_method, customer_id, order_date, order_id, revenue, shipping_city, shipping_info; 1 columns omitted; evidence: compiled_sql / exact / column_diff_checked; raw risk: destructive; waiver eligible: true
  Compiled SQL (not a source/Jinja line): target/compiled/sample/models/int_order_enriched.sql
  Source config: materialized=incremental; on_schema_change=None
  Affected config: materialized=incremental; on_schema_change=None

- DESTRUCTIVE ddl.drop_column: source model.sample.int_order_enriched; affected model.sample.int_order_enriched
  DROP COLUMN; column: shipping_info
  Source change: added billing_method, shipping_city; removed billing_info, shipping_info
  Affected/evidence columns: billing_info, billing_method, customer_id, order_date, order_id, revenue, shipping_city, shipping_info; 1 columns omitted; evidence: compiled_sql / exact / column_diff_checked; raw risk: destructive; waiver eligible: true
  Compiled SQL (not a source/Jinja line): target/compiled/sample/models/int_order_enriched.sql
  Source config: materialized=incremental; on_schema_change=None
  Affected config: materialized=incremental; on_schema_change=None

- WARNING input.refusal: source model.sample.dim_customers; affected model.sample.dim_customers
  Unresolved compiled SQL read from int_order_enriched while checking int_order_enriched; affected columns: billing_info, shipping_info
  Source change: not recorded
  Affected/evidence columns: (not recorded); evidence: input / unknown / read_unresolved; raw risk: warning; waiver eligible: false
  Review: read_unresolved
  Source config: materialized=table; on_schema_change=None
  Affected config: materialized=table; on_schema_change=None

- SAFE ddl.replace_table: source model.sample.dim_customers; affected model.sample.dim_customers
  CREATE OR REPLACE TABLE
  Source change: not recorded
  Affected/evidence columns: country, created_at, customer_id, customer_tier; evidence: compiled_sql / exact / column_diff_checked; raw risk: safe; waiver eligible: true
  Compiled SQL (not a source/Jinja line): target/compiled/sample/models/dim_customers.sql
  Source config: materialized=table; on_schema_change=None
  Affected config: materialized=table; on_schema_change=None

- SAFE ddl.replace_table: source model.sample.dim_publishers; affected model.sample.dim_publishers
  CREATE OR REPLACE TABLE
  Source change: not recorded
  Affected/evidence columns: end_date, publisher_id, publisher_name, start_date; evidence: compiled_sql / exact / column_diff_checked; raw risk: safe; waiver eligible: true
  Compiled SQL (not a source/Jinja line): target/compiled/sample/models/dim_publishers.sql
  Source config: materialized=table; on_schema_change=None
  Affected config: materialized=table; on_schema_change=None

- SAFE ddl.add_column: source model.sample.fct_daily_sales; affected model.sample.fct_daily_sales
  ADD COLUMN; column: total_sales
  Source change: added total_sales; removed (not recorded)
  Affected/evidence columns: order_count, order_date, shipping_info, store_id, total_sales, unique_customers; evidence: compiled_sql / exact / column_diff_checked; raw risk: safe; waiver eligible: true
  Compiled SQL (not a source/Jinja line): target/compiled/sample/models/fct_daily_sales.sql
  Source config: materialized=incremental; on_schema_change=None
  Affected config: materialized=incremental; on_schema_change=None

  Observation: model.sample.int_order_enriched -> model.sample.dim_customers; unknown read check; not a column-flow edge; columns (not recorded); read_unresolved
Explanation detail omitted: 0 associations; 0 graph edges not displayed. Full relevant graph and findings: JSON.
External consumer coverage: unknown. Exposures are declared consumers only.

dbt-plan: 4 checked, 3 safe, 0 warning, 1 destructive, 1 cascade risk(s); overall review: DESTRUCTIVE (before policy)
```

## What It Does

dbt-plan analyzes compiled SQL diffs to catch dangerous schema changes at PR time:

- **Column changes**: detects ADD/DROP COLUMN from SQL diff
- **Risk assessment**: judges safety based on materialization x on_schema_change rules
- **Cascade analysis**: finds downstream models broken by a dropped column — the ones that
  name it, resolved against the project's own schema rather than matched as text; the ones
  that select `*` and lose it without their own file changing; and the tests whose fixtures
  pin it down. Names the exposures whose owners need telling
- **Contracts**: reports a change an enforced contract will reject, in either direction
- **Config changes**: detects materialization or on_schema_change policy changes
- **Type changes**: compares explicit `CAST` types between revisions
- **`SELECT *` resolution**: reads the columns from the CTEs of the same statement, and follows a `ref()` into the referenced model's compiled SQL

The analysis reads files, compares them, and warns; it does not connect to a warehouse or simulate `dbt run`. The optional `dbt-plan run` workflow invokes your compile command, which can require credentials and execute macros.

## Quick Start

### See a result without a warehouse

The repository includes before/after compiled SQL and a manifest, so you can try the
analysis without installing dbt or configuring warehouse credentials:

```bash
git clone --depth 1 https://github.com/PresentJay/dbt-plan
cd dbt-plan
python -m pip install dbt-plan
bash examples/sample-project/run-example.sh
```

The sample prints text, GitHub markdown and JSON output. It intentionally contains a
dropped column, so the inner check reports exit code `1` (`destructive`); the example
script itself completes successfully. See the [sample scenario](https://github.com/PresentJay/dbt-plan/blob/main/docs/use-cases.md) for
the expected finding.

### Use it with your dbt project

Run these commands from your dbt project's Git checkout in the environment you
use for `dbt compile`.

```bash
python -m pip install dbt-plan
dbt-plan run
```

`dbt-plan run` compares uncommitted changes with `HEAD` and needs whatever credentials your
`dbt compile` normally needs. To check committed changes on a branch, use
`dbt-plan run --against main`. That uses the merge base with `main`.

### Compile and check by hand

Compile the revision you want as the baseline and save its artifacts.

```bash
dbt compile && dbt-plan snapshot
```

After editing, compile the current revision and compare it with that saved baseline.

```bash
dbt compile && dbt-plan check
```

If the baseline is saved and the current artifacts are already compiled, run `dbt-plan check`
on its own. It reads local files and does not connect to a warehouse.
See the [reproducible CLI benchmark](https://github.com/PresentJay/dbt-plan/blob/main/docs/performance.md) for measured workloads,
raw samples, and commands to measure your machine.

### Working with a coding agent

An agent editing models cannot eyeball a diff and hesitate. Give it the check and the
reasons behind it:

```bash
dbt-plan agent-setup       # writes dbt-plan guidance into your AGENTS.md
dbt-plan check --format json
```

The guidance leads with what an agent most often gets wrong: adding a model to
`ignore_models`, or downgrading `on_schema_change` from `sync_all_columns` to `ignore`,
silences a real finding without making the change safe.

Or give it the check as an MCP tool:

```bash
pip install 'dbt-plan[mcp]'
dbt-plan-mcp                # stdio MCP server exposing `plan` and `snapshot`
```

To run it without installing, use `uvx --from 'dbt-plan[mcp]' dbt-plan-mcp`. The
[MCP Registry entry](https://registry.modelcontextprotocol.io/v0.1/servers/io.github.PresentJay%2Fdbt-plan/versions/latest)
passes the same arguments to `uvx`, pinned to the release. A client that ignores them
starts `uvx dbt-plan` instead: the analysis CLI prints its help and exits without
answering MCP. Configure such a client by hand with `"command": "uvx"` and
`"args": ["--from", "dbt-plan[mcp]", "dbt-plan-mcp"]`.

`plan` returns the verdict, the per-model operations, and — separately — a `refusals`
list naming everything dbt-plan declined to judge. That separation is the point: a person
reading "safe" may still glance at the diff, an agent reading it proceeds, so a
non-empty `refusals` must never be collapsed into the verdict.

`exit_code` records the CLI's configured exit policy. `verdict` uses the report's
severity, including review findings when a warning exit is permitted.
`snapshot` replaces the saved baseline with the selected project's compiled artifacts.

Both tools accept `target_dir` when dbt writes artifacts outside the default `target/`,
for example `plan(project_dir=".", target_dir="build")`.

The server is a separate package from the analysis core. The core is offline and
synchronous by design and `tests/test_invariants.py` fails the build on an `asyncio` or
network import anywhere inside it; an MCP server is both, so keeping them apart is what
keeps that guarantee provable.

Registry entry — the line below is how the MCP registry verifies that whoever publishes
the entry also owns this PyPI package, so it has to stay in the README that ships:

```
mcp-name: io.github.PresentJay/dbt-plan
```

### More commands

```bash
dbt-plan init              # Generate .dbt-plan.yml config + update .gitignore
dbt-plan stats             # Analyze project readiness
dbt-plan ci-setup          # Generate GitHub Actions workflow
dbt-plan check --format github   # GitHub markdown output
dbt-plan check --format json     # JSON for CI pipelines
dbt-plan run --against main           # compare with where this branch left main
dbt-plan check --select fct_orders    # one model
dbt-plan check --select fct_orders+   # it and everything downstream
```


`--select` accepts model names and optional upstream/downstream `+` operators;
comma-separated terms form a union. Unsupported or unknown selections fail with
exit 3. Use explicit version names such as
`fct_orders_v2`. See the [selection contract and examples](https://github.com/PresentJay/dbt-plan/blob/main/docs/selection.md).

## Scope

dbt-plan is a **static analysis warning tool**, not a runtime simulator.

| In scope | Out of scope |
|----------|-------------|
| Column ADD/DROP detection from compiled SQL | `dbt run` simulation |
| materialization × on_schema_change risk rules | Warehouse connection |
| Cascade: broken refs, build failures, inherited column loss | `seed` / `source` change detection |
| Config change detection (materialization, osc) | `pre_hook` / `post_hook` DDL analysis |
| Unit test fixtures and exposure owners downstream | `seed` / `source` fixtures dbt-plan cannot read |
| Enforced-contract violations: names, and types by family | Contract types compared more finely than family |
| Explicit `CAST` type changes | Type changes on uncast columns |
| `SELECT *` resolved through CTEs and `ref()` | `SELECT *` over a source or a raw table |
| CI exit codes + structured output | `full_refresh` mode judgment |

**Design principle**: false warnings are OK, false safe is never OK.

## When to use it

dbt-plan works as a file-based check before a warehouse-connected tool such as
Recce, SQLMesh, or data-diff. A fork pull request can run the check when its CI
job can produce or obtain compiled artifacts with the credentials available to it.
See [use cases](https://github.com/PresentJay/dbt-plan/blob/main/docs/use-cases.md) for the comparison, real timings, and what it
gets wrong.

## Deliberately Not Planned

Ideas that look useful but contradict what this tool is:

| Idea | Why not |
|------|---------|
| INFORMATION_SCHEMA query | Requires a warehouse connection. dbt-plan can run wherever compiled artifacts are available. |
| Type changes on columns with no explicit `CAST` | The type is whatever the warehouse assigned, so seeing a change would mean asking it. Columns that *are* cast explicitly on both sides are compared — see below. |

## DDL Prediction Rules

| Materialization | on_schema_change | Predicted DDL | Safety |
|-----------------|------------------|---------------|--------|
| table | any | `CREATE OR REPLACE TABLE` | SAFE |
| view | any | `CREATE OR REPLACE VIEW` | SAFE |
| ephemeral | any | (no physical object) | SAFE |
| snapshot | any | `REVIEW REQUIRED` | WARNING |
| incremental | ignore | no schema DDL; existing targets may fail on column changes | WARNING on changed/unknown columns |
| incremental | fail | build failure | WARNING |
| incremental | append_new_columns | `ADD COLUMN` only | SAFE |
| incremental | sync_all_columns | `ADD + DROP COLUMN` | DESTRUCTIVE if columns removed |
| any | (model removed) | `MODEL REMOVED` | DESTRUCTIVE |
| any | (unknown osc) | `UNKNOWN on_schema_change` | WARNING |
| materialized_view / custom | (not set by you) | `UNKNOWN materialization` | WARNING |
| materialized_view / custom | (you set one) | follows the incremental rules | per osc |
| any | (`contract: {enforced: true}`) | `CONTRACT VIOLATION` | WARNING |

Under a contract, a column's declared `data_type` is compared with its explicit `CAST`,
by family -- text against number against date/time against boolean. `varchar` and `text`
are the same family and not a finding; `varchar` and `integer` are a build failure.
Comparing more finely means a per-adapter type table, and a wrong answer about a type is
worse than no answer.

"Not set by you" means the author wrote no `on_schema_change`, in the model or in
`dbt_project.yml`. dbt resolves one for every model regardless, so the resolved value
asserts nothing; an explicit setting is a claim about how that materialization behaves
and is honoured. dbt-plan reads `unrendered_config` to tell them apart.

An enforced contract inverts the rules above: dbt requires every column to be declared,
so a column added to the SQL fails the build just as a removed one does. Names only —
dbt compares its declared `data_type` against the warehouse, which dbt-plan does not read.

## CI Integration (GitHub Actions)

```yaml
name: dbt-plan
on:
  pull_request:

jobs:
  plan:
    runs-on: ubuntu-latest
    permissions:
      contents: read
    env:
      # Whatever your profiles.yml reads. `dbt compile` connects; dbt-plan does not.
      UV_PROJECT_ENVIRONMENT: ${{ runner.temp }}/project-venv
      SNOWFLAKE_ACCOUNT: ${{ secrets.SNOWFLAKE_ACCOUNT }}
      SNOWFLAKE_USER: ${{ secrets.SNOWFLAKE_USER }}
      SNOWFLAKE_PRIVATE_KEY: ${{ secrets.SNOWFLAKE_PRIVATE_KEY }}
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0          # the base revision has to be in the clone
          persist-credentials: false
      - uses: actions/setup-python@v5
        with: { python-version: '3.12' }
      - run: pip install uv
      - run: uv sync --locked

      - uses: PresentJay/dbt-plan@v0.18.6
        with:
          version: '0.18.6'
          compile-command: uv run --no-sync dbt compile
```

The example pins both the Action and the Python package. Update both pins to
the matching release when upgrading. [Release v0.18.6](https://github.com/PresentJay/dbt-plan/releases/tag/v0.18.6)

The Action compares `base-ref` with the commit checked out when the Action starts.
The default `pull_request` checkout is GitHub's merge preview. To check the PR
head commit, set `ref: ${{ github.event.pull_request.head.sha }}` in the checkout
step. For jobs outside `pull_request`, pass `base-ref` explicitly. [GitHub PR checkout behavior](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#how-the-merge-branch-affects-your-workflow)

This example assumes a checked-in `uv.lock` with your dbt adapter included. The
virtual environment lives outside the checkout so changing revisions cannot replace
it. With pip/requirements.txt, install your adapter before the Action and use the
default `dbt compile` command. Run `dbt deps` first if your project uses dbt packages.

Keep the `pull_request` trigger. Never switch it to `pull_request_target` — `dbt compile`
runs Jinja and macros written in the pull request, so that would hand your warehouse
credentials to code from any fork.

| Input | Default | |
|---|---|---|
| `compile-command` | `dbt compile` | Runs twice, once per revision. |
| `base-ref` | the PR base | The revision to compare against. |
| `project-dir` | `.` | dbt project directory. |
| `target-dir` | `target` | dbt artifact directory relative to `project-dir`; set this when dbt writes to a custom path such as `build`. |
| `dialect` | empty | Preserve CLI configuration and manifest adapter detection, then fall back to `snowflake`. Set only to override the project. |
| `version` | latest compatible release | Install an exact dbt-plan package version when set. |
| `fail-on` | `destructive` | Or `warning`, or `never`. |
| `summary` | `true` | Write the report to the job step summary. |

Outputs `verdict` (`safe` / `destructive` / `warning`), `exit-code`, and `report`
(path to the JSON report), so a later step can comment on the PR or open a ticket.

`dbt-plan ci-setup` generates a workflow with credential wiring and least-privilege
notes inline. It supports `pyproject.toml`/`uv.lock` and `requirements.txt`, installs dbt and
dbt-plan in one environment, and separates summary rendering from its gate. The default
`FAIL_ON: destructive` allows warnings but always blocks execution errors. Regenerate
existing workflows to adopt it. [CI integration guide](https://github.com/PresentJay/dbt-plan/blob/main/docs/ci-integration.md)

## Exit codes

Starting with v0.16.0, execution failures and review findings use separate exit codes.

| Code | Meaning |
|---|---|
| `0` | No blocking findings under the configured policy. |
| `1` | Destructive findings. |
| `2` | Review required: SQL uncertainty or potential build/test failures. |
| `3` | Execution failed: invalid input, missing artifacts, compile/recovery failure, or an internal error. No completed verdict. |

`warning_exit_code` still controls review findings; its default remains `2`.
Setting it to `0` does not suppress execution errors. Code `3` is reserved and cannot
be used for warnings. The Action fails on execution errors even with `fail-on: never`.
See [the migration guide](https://github.com/PresentJay/dbt-plan/blob/main/docs/exit-codes.md) before upgrading a CI script or pinned Action, and
[action version pinning](https://github.com/PresentJay/dbt-plan/blob/main/docs/action-version-pinning.md) for what the `uses:` ref and the
`version` input each pin.

## How It Works

```mermaid
flowchart TD
    A[dbt-plan snapshot] --> B[Save compiled SQL + manifest.json]

    C[dbt-plan check] --> D[diff_compiled_dirs]
    D --> E[base compiled SQL]
    D --> F[current compiled SQL]
    E --> G[extract_columns]
    F --> H[extract_columns]
    G --> I[base columns]
    H --> J[current columns]
    I --> K[column diff]
    J --> K
    K --> L[predict_ddl + manifest config]
    L --> M{Safety?}
    M -->|SAFE| N[exit 0]
    M -->|WARNING| O[exit 2]
    M -->|DESTRUCTIVE| P[exit 1 — block merge]
    L --> Q[find_downstream]
    Q --> R[format_text / format_github]
```

## Contributing

See [CONTRIBUTING.md](https://github.com/PresentJay/dbt-plan/blob/main/CONTRIBUTING.md) for development setup, TDD workflow, and coding rules.

**First contribution?** [Choose a small, ready task](https://github.com/PresentJay/dbt-plan/blob/main/docs/first-contribution.md):
SQL fixtures, documentation or a sample-script fix, with exact expected results
and no warehouse credentials required.

**CI feedback for contributors:** PRs to this repository get one automatically
updated status comment with the tested commit, approval waits, and links to failed
jobs. Comment `/ci` to refresh it, or `/ci retry` to retry a transient failure.
External contributions still need a maintainer's execution approval; retrying does
not bypass it. See [commands and limits](https://github.com/PresentJay/dbt-plan/blob/main/CONTRIBUTING.md#checking-ci-on-your-pull-request).
This helper is for contributions to dbt-plan itself, separate from the GitHub Action
you install in your own dbt project.

### Architecture

See the [code map in CONTRIBUTING](https://github.com/PresentJay/dbt-plan/blob/main/CONTRIBUTING.md#architecture) for the CLI,
analysis, reporting and MCP entry points.

### How to Contribute

**Where to start:** the [open issues](https://github.com/PresentJay/dbt-plan/issues),
particularly those labelled [good first issue](https://github.com/PresentJay/dbt-plan/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22).
Each starter issue has an agreed scope, expected results and validation commands.
Check its assignee, recent comments and related open PRs, including drafts.

See [design notes](https://github.com/PresentJay/dbt-plan/blob/main/docs/design-notes.md).

## Supported

- Python 3.10 or later. CI tests Python 3.10–3.14 on Linux and Windows.
- The analysis CLI reads existing artifacts and needs only `sqlglot>=28.0.0`. The
  optional `dbt` extra installs dbt Core and dbt-duckdb, each at version 1.7.0 or later.
  The required dbt integration job uses Core 1.11.7 and dbt-duckdb 1.10.1 on Ubuntu.
- A previous Fusion run used `2.0.0-preview.218` to compile a three-model Snowflake
  example. [Test record](https://github.com/PresentJay/dbt-plan/blob/main/docs/use-cases.md#2-a-pull-request-from-a-fork-on-fusion)
- The manifest selects the dialect for Snowflake, BigQuery, Redshift, Postgres, DuckDB and
  other mapped adapters. Unmapped adapters fall back to Snowflake. [Analysis limits](https://github.com/PresentJay/dbt-plan/blob/main/docs/analysis-limits.md)
- CTE, UNION ALL, QUALIFY, window functions, VARIANT access

## License

Apache-2.0

For adapter dialect fallback, dbt Mesh consumers, and stars over sources or seeds,
see [analysis limits](https://github.com/PresentJay/dbt-plan/blob/main/docs/analysis-limits.md). For CLI `compile_command` argv
semantics, the Action's shell command input, and `dbt deps` setup, see
[compile commands](https://github.com/PresentJay/dbt-plan/blob/main/docs/ci-integration.md#컴파일-명령과-dbt-패키지).
