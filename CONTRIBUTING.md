# Contributing to dbt-plan

New here? [Start with a small, ready contribution](docs/first-contribution.md):
choose a task, reproduce it locally and open a draft PR.

Already opened a PR? See [Checking CI on your pull request](#checking-ci-on-your-pull-request)
for automatic status updates and comment commands.

## The one rule

A false warning is fine. A false safe is not.

If columns cannot be extracted, `extract_columns` returns `None` and the caller
reports a warning. Nothing in this codebase may return `SAFE` on a path where a
column could have been dropped without us noticing. Every other rule here is
negotiable; this one is the reason the tool exists.

## Development setup

The fixtures are checked in and the dbt integration tests use local DuckDB.
For the `make` workflow, install Git, uv, Make and Bash. Python 3.12 matches the
required integration job. For PowerShell commands, see [developing on Windows](docs/development-windows.md).

```bash
git clone https://github.com/PresentJay/dbt-plan
cd dbt-plan
UV_PYTHON=3.12 make dev
uv build
make test
make lint
```

`make dev` installs pytest and Ruff (`dev`), Core and DuckDB (`dbt`), and the
MCP SDK (`mcp`) in `.venv` using `uv.lock`. `uv build` creates the local wheel
and source distribution used by the packaging tests.

For a focused parser test or the sample report, the `test` extra is enough.
With only that extra, optional integration tests may skip. Run
`uv run --extra test pytest -rs` to see the reasons. The required `integrations`
job uses pinned dbt versions and fails on skips in its suite.

## Making a change

1. Write the failing test first
2. Write the smallest code that passes it
3. `make test` and `make lint`
4. Commit with a message that says what breaks without the change

Most valuable contribution, by a wide margin: a compiled SQL pattern that
dbt-plan reads wrong. That is usually a fixture plus a line of parsing logic.

### Checking CI on your pull request

A bot maintains one **CI status** comment on PRs to `PresentJay/dbt-plan`.
This is repository contributor tooling, not part of `dbt-plan ci-setup` or the
GitHub Action installed in your own dbt project. It shows the current commit,
whether CI is waiting for approval or running, and the result with links to failed
jobs and steps. You do not need to ask a maintainer to interpret an approval wait
as a test failure.

If the status comment is missing or shows an older commit, look for GitHub's
**Awaiting approval** status on the PR. Open the PR's **Checks** tab and look
for `CI` on the current commit. If no jobs are listed yet, find that commit in
the [CI workflow runs](https://github.com/PresentJay/dbt-plan/actions/workflows/ci.yml)
to check whether the run is waiting for execution approval. You can also post
`/ci` to request a status comment for the current commit.

| Comment | Who can use it | What happens |
|---|---|---|
| `/ci` | PR author or a maintainer with write access | Refreshes the status comment. |
| `/ci retry` | PR author or a maintainer with write access | Retries failed jobs from an already executed CI run for the current commit. |
| `/ci approve <full commit SHA>` | Maintainer with write access | Approves the current CI run if GitHub is holding it for execution approval. Copy the command from the bot comment after reviewing the changes. |

For a code or test failure, fix the problem and push a commit; CI starts for the new
commit automatically, subject to GitHub's external-contributor approval policy.
Use retry for transient infrastructure failures. Retries have a five-minute
cooldown and stop after three total run attempts. Running, successful, cancelled,
or approval-waiting runs are not restarted by `/ci retry`; a maintainer can inspect
the run in Actions when manual intervention is needed. A retry never approves an
unreviewed external commit. Execution approval does not approve or merge the PR.

Post commands as new comments, not edits or code blocks. Automatic status
refreshes follow CI run events. The first comment may arrive after the PR opens.
Commands queued together are reconciled using the latest authorized command.

The feedback workflow only runs code from the repository's default branch and
uses GitHub's API to control the existing `CI` workflow. It never executes fork
code with its write token. Its tests use Node's built-in runner, without npm
dependencies: `node --test .github/scripts/ci-feedback.test.cjs`.

### Adding a SQL fixture

Drop a `.sql` file in `tests/fixtures/` with the expected column list in a header
comment, then assert on it from the test module specified in the issue (or
`tests/test_columns.py` for an unscoped fixture):

```sql
-- Pattern: lateral flatten over a VARIANT array
-- Expected: ["order_id", "item_sku", "item_qty"]
SELECT ...
```

Use the invented bookstore domain the other fixtures use — orders, customers,
books, publishers. Never paste schema from a real warehouse; this package is
published to PyPI, and a published artifact cannot be taken back.

## Using an AI assistant

Allowed, with two conditions.

**Run it and understand it.** If you cannot explain why the change is correct
without the assistant, it is not ready. Review time is the scarce resource here,
and a patch that has to be verified from scratch costs more than it saves.

**Open a focused pull request directly.** Prior issue discussion, assignment or
team agreement is not required, including for behaviour changes, new flags and
refactors. Explain the problem, the chosen approach and the checks you ran in the
pull request. An issue is optional when it helps discuss a larger change.

Every pull request must still follow the project's scope and safety rules: never
return SAFE when unsure, never connect to a warehouse, and keep sqlglot as the
only runtime dependency. Include tests for behaviour changes and keep the patch
small enough to review.

Some of that is enforced mechanically in `tests/test_invariants.py` — a
warehouse driver import, a network import, or `shell=True` fails CI rather than
waiting for review. Those checks exist to save you a round trip, not to catch
you out.

## Architecture

| Start here | What it owns |
|------------|--------------|
| [`cli.py`](src/dbt_plan/cli.py) | Command options and `_do_check`, which validates inputs and coordinates the analysis. |
| [`config.py`](src/dbt_plan/config.py) and [`snapshot_layout.py`](src/dbt_plan/snapshot_layout.py) | Configuration and the compiled-input layout used by `check`, `snapshot` and `stats`. Snapshot writes and integrity checks live in the other `snapshot_*.py` modules. |
| [`diff.py`](src/dbt_plan/diff.py) and [`columns.py`](src/dbt_plan/columns.py) | Compare compiled files and derive column names from SQL. |
| [`manifest.py`](src/dbt_plan/manifest.py) and [`predictor.py`](src/dbt_plan/predictor.py) | Read dbt metadata and dependencies, predict DDL, and find downstream effects. |
| [`findings.py`](src/dbt_plan/findings.py) and [`formatter.py`](src/dbt_plan/formatter.py) | Build the findings shared by text, GitHub Markdown and JSON reports. |
| [`stash.py`](src/dbt_plan/stash.py) | Manage Git state during `dbt-plan run`. |
| [`src/dbt_plan_mcp/server.py`](src/dbt_plan_mcp/server.py) | Wrap the CLI for MCP tools and validate the CLI report. |

See [design notes](docs/design-notes.md) for the project boundaries and DDL rules.

## Things worth knowing before you change them

- **sqlglot is the only runtime dependency, and its version is a correctness
  boundary.** Below 28.0.0, `SELECT * EXCEPT(col)` parses as plain `*`, which
  hides a dropped column. The `minimum-deps` CI job pins the declared floor for
  this reason; do not widen it without re-running that job.
- **`SELECT *` returns `["*"]`**, and the manifest column definitions are the
  fallback. It never silently expands to a guess.
- **Helpers in `cli.py` exit the process rather than returning.** If you call one
  while holding recoverable state, wrap it — `dbt-plan run` lost users'
  uncommitted work this way once, which is what `stash.py` now prevents.
- **`enabled: false` models are excluded from the index**, so they do not show up
  as removed.

## Testing

```bash
make test          # everything, verbose
make test-quick    # the same suite with quieter output
make test-cov      # in-process coverage report (threshold 85%)
make lint          # ruff check
make format        # ruff format
uv run --extra test pytest -k sync   # by name pattern
uv run --extra test pytest -rs        # show skip reasons
```

The coverage floor measures Python executed in the pytest process. It does not
measure the CLI subprocesses in the real-dbt E2E tier. Those tests are enforced
separately by the required `integrations` job; a coverage percentage is not a
measure of end-to-end workflow or adapter coverage.

Generated-workflow tests execute the actual shell blocks under Bash. Installation
tests use real uv with offline fixture wheels to verify environment selection and
lock preservation; they need uv on a POSIX host. The required integrations job
installs uv and rejects skips in these suites. Real-dbt E2E additionally compiles
both Git revisions and checks summary/gate behavior for safe, warning, and
destructive changes. Regenerate `examples/ci-workflow/dbt-plan.yml` from
`_CI_WORKFLOW` whenever the template changes; an equality test prevents drift.

Real-dbt selection tests cover upstream/downstream operators, unions, known
unchanged models, invalid terms, explicit model versions and `defined_in` aliases.
See [selection semantics](docs/selection.md) before extending the grammar; silently
narrowing an unsupported selection can hide destructive findings.

### Compiled fixtures and Action integration

`tests/test_compiled_fixture.py` compares a fresh compile with the committed
`tests/dbt_project/target/compiled/` SQL and meaningful `manifest.json` fields:
model identity/configuration, raw and compiled code, columns, lineage, and test
fixtures. Runtime timestamps, invocation IDs, absolute compiled paths, and
adapter macro internals are excluded. Negative controls verify that SQL, schema,
configuration, and dependency drift are detected.

Run the fixture check after `make dev`, which installs the pinned fixture
toolchain from `uv.lock`. The test compiles in a temporary directory.

```bash
uv run --no-sync python .github/scripts/required-tests.py tests/test_compiled_fixture.py -q
# To regenerate after an intentional source change:
(cd tests/dbt_project && uv run --no-sync dbt compile --profiles-dir . --no-partial-parse)
git status --short -- tests/dbt_project/target
```

Review and stage the intended changes in `tests/dbt_project/target/compiled/`
and `manifest.json`. A compile can also rewrite graph files and volatile metadata.
The fixture check compares the SQL and meaningful manifest fields. A toolchain
upgrade needs an explicit pin change and a fixture review.

`tests/test_action_e2e.py` executes the actual composite shell blocks with real
Git, DuckDB compilation and the CLI. The required integrations job additionally
invokes `uses: ./` against five real projects: safe, warning, destructive, failed
baseline compile, and failed current compile. It installs the current checkout's
built wheel from a local wheel directory, rather than testing an older PyPI
release. Assertions check the revisions compiled, reports, outputs and job
policy; `continue-on-error` permits inspecting expected failures, and the following
verification step fails CI on any mismatch. Compilation errors must fail even
with `fail-on: never`. PostgreSQL parser inference and explicit overrides are
also exercised by the shell/CLI tests, without connecting to PostgreSQL.

For performance changes, run the [CLI benchmark](docs/performance.md). The unit
smoke test validates its workloads and result schema; elapsed-time numbers are
measurements, not cross-machine CI thresholds.

## Where to start

Browse [open starter issues](https://github.com/PresentJay/dbt-plan/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22)
and use the [first-contribution guide](docs/first-contribution.md) to check for
overlapping PRs before starting.
If none are available, propose a small, anonymized SQL example in an issue;
maintainers can check existing coverage before scoping a fixture.

## Repository settings

Branch protection, the Actions allowlist, and SHA-pinning enforcement live in
the GitHub API, not in this tree — cloning does not bring them along and
recreating the repository loses them. `scripts/apply-repo-settings.sh` puts them
back, and `--check` reports the current state without changing anything.

Branch protection applies to everyone including maintainers, so every change
reaches `main` through a pull request with green CI. Tag pushes are exempt, so
releases are unaffected, and no review is required, so a PR can be merged as
soon as the checks pass.

Required checks include lint, minimum dependencies, every Linux and Windows
Python matrix job, dbt/MCP integrations, and built-package validation. The
Linux matrix alone does not exercise the optional dependencies or installed
artifacts, and Windows failures can expose filesystem and encoding regressions.

If you add or rename a job in `.github/workflows/ci.yml`, update the required
check list in that script too. `tests/test_repo_settings.py` compares the
expanded workflow job names with the list, so an omitted check or a nonexistent
name fails CI. After changing the list, verify the live branch protection too;
merging the script does not apply repository settings automatically.

## If it was useful

Tell us what you tried, what dbt-plan found and what was confusing. A small,
anonymized reproduction helps us improve the tool. Please omit credentials and
private schema details.

A star is optional. Stars, clones and downloads do not establish active usage;
reproductions, feedback and reviewed contributions give us more useful context.
You never need to star or promote the repository to receive help or review.

## Code of Conduct

By participating you agree to the [Code of Conduct](CODE_OF_CONDUCT.md).
