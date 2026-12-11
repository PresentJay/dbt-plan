# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed

- Warn on stderr when `DBT_PLAN_FORMAT` holds an invalid value instead of
  silently falling back to the project format. The warning names the variable
  and the available values (`text`, `github`, `json`); precedence, fallback
  and JSON stdout are unchanged. (#350)
- Attribute a column read inside a correlated subquery to the physical table in
  the enclosing scope, so a healthy child is no longer reported as a broken
  reference when a sibling reads the dropped column. (#335)
- Accept exact compiled model names with combining marks in `--select`, so a
  model such as `café` spelled with a combining accent can be selected by its
  compiled stem. NFC and NFD spellings stay separate models. (#379)
- Report SQL and manifest changes that could previously pass unnoticed, including
  ambiguous DuckDB output names, changes to enforced contracts and snapshots,
  and broken downstream reads and unit tests. (#326, #328, #331, #333, #336)
- Retain destructive findings when selecting through deleted models, using a
  versioned alias, or repeating `--select`. Check related inputs for stale SQL.
  (#339, #362)
- Preserve the saved baseline on an interrupted snapshot and recognize relocated
  legacy baselines. Protect pending Git operations and local files during `run`.
  (#343, #349)
- Resolve relative Windows manifest paths across platforms, recognize `.SQL`,
  and compare source checksums with their original line endings. (#378)
- Keep raw findings and exit policy distinct in JSON, CI and MCP. The Action
  uses a separate report file for each invocation. MCP preserves warnings when
  custom exit codes overlap with destructive codes and stops the plan subprocess
  when the request is cancelled. (#362, #366, #367, #372)
- Link package descriptions to the repository docs and show how to install the
  MCP extra when `dbt-plan-mcp` needs it. (#387)
- Start the MCP server from the MCP Registry entry. Clients imported it as
  `uvx dbt-plan`, which ran the analysis CLI and exited; the entry now runs
  `dbt-plan-mcp` with the `mcp` extra. (#386)
- Ignore compiled SQL a previous revision left in a shared target directory
  when snapshotting, so a second `run` after a model moved model-paths reports
  the same drop instead of failing on misplaced SQL. A leftover is ignored
  only when the same model also has a valid compiled copy under the path the
  manifest declares, so a moved file that is the model's only compiled SQL
  still refuses the snapshot instead of publishing a baseline missing it.
  SQL no manifest model explains still refuses the snapshot, with guidance
  to use a fresh target. (#346)

### Changed

- Reuse parsed layouts, relation indexes and shared downstream contract checks.
  (#374)
- Verify release tags point to commits in `main` history before building for
  publication.

### Upgrade notes

- An explicitly empty ignore or acknowledgement setting clears the lower-priority
  list. Correct duplicate policy keys before running a check. (#351)
- Piped text is uncolored by default. A failed stdout write exits 3, and relative
  compile executables resolve from the project directory. (#353)
- The Action and generated workflow normalize a warning code of 1 to 2 so the gate
  can distinguish it from a destructive finding. Direct CLI calls retain the
  configured code. Pin the Action ref and Python package version separately.
  (#366, #367)
- When using 0.18.6, combine selections in one comma-separated `--select` flag.
  Repeated flags keep only the last value in that release. (#339)
- Old unversioned snapshots report unrecorded integrity. For a hashed baseline,
  recompile the intended baseline revision and take a fresh snapshot.

## [0.18.6] - 2026-11-03

### Fixed

- Resolve downstream physical aliases within their SQL query scope. CTE and
  derived-table named reads that cannot be attributed to a physical source now
  retain conservative review instead of an empty all-clear. Reused aliases in
  nested queries no longer hide an outer read. (#321)
- Stop the repository sample runner on execution errors while continuing through
  completed verdict codes 0/1/2. (#208)

### Upgrade notes

- Derived reads may now require review where an older version reported safe.
  Report fields, snapshot format, dependencies and exit policies are unchanged.
- The package release does not move the Marketplace Action tag. Pin its Python
  package separately with the Action's version input.


## [0.18.5] - 2026-10-29

### Fixed

- Verify dbt 1.12 normalized SQL-snapshot checksums against exact, named block
  bodies. Unchanged snapshots no longer trigger stale-source warnings; meaningful
  whitespace edits, missing evidence and unsupported wrappers still require review. (#314)
- Exclude proven comment-only model dependencies from SQL cascade traversal. Keep
  actual reads and uncertain dependencies, and preserve dbt graph selection. (#316)
- Preserve dependencies inside MySQL/MariaDB executable comments. SQL inside
  `/*! ... */` and `/*M! ... */` is not evidence of an inactive dependency.

## [0.18.4] - 2026-10-28

### Fixed

- Accept the nested SQL directories produced by dbt 1.12 for snapshots, including
  multiple snapshot blocks in one source file. Capture inventories every SQL
  leaf instead of rejecting the source-file directory. (#313)
- Keep empty SQL-named directories, links, special files, changed membership and
  modified baseline bytes as integrity errors. Compiled SQL iterators skip
  directories while still visiting their descendants.

### Upgrade notes

- A project with ordinary models and dbt 1.12 snapshots can now create and check
  its baseline. Snapshot definition changes still require review; this does not
  add snapshot DDL prediction. Inventory format and exit policies are unchanged.
- dbt 1.12 normalized snapshot checksums may still cause false stale-source
  warnings. They remain conservative pending a sound source-verification fix. (#314)

## [0.18.3] - 2026-10-26

### Fixed

- Resolve bare stars over a single derived SELECT with explicitly named
  projections. Empty-table macros can now expose known column removals instead
  of falling back to manifest declarations. Preserve explicit CAST evidence
  within the same SQL statement. (#311, #312)
- Keep unknown projections, nested stars, joins, source-column alias lists,
  value-table SELECTs, pivots, column-expanding expressions and unsupported
  star modifiers reviewable. No warehouse fallback or runtime dependency is added.

### Upgrade notes

- A known column removal in an incremental `sync_all_columns` model can now
  produce a named destructive finding (exit 1) where manifest fallback previously
  required review (exit 2). Existing exit policies and report fields are unchanged.
- The package release does not move the Marketplace `v1` Action tag. Pin the
  Python package separately with the Action's `version` input.

## [0.18.2] - 2026-10-22

### Fixed

- Show report-wide review status before text/GitHub model rows and in the final
  summary. Separate input or downstream warnings remain visible when model DDL
  counts say `0 warning`, including when exit policy permits the check.
- Add deduplicated next actions for unresolved downstream SQL, unreadable
  columns, incomplete/mismatched artifacts, stale sources and legacy baseline
  problems. Ignored models are explicitly not checked; no-risk wording is
  limited to the supplied artifacts.
- Reuse the existing MCP/CI severity interpretation without changing JSON
  summary counts, findings, acknowledgement behavior or CLI exit codes.

## [0.18.1] - 2026-10-10

### Upgrade notes

- An unresolved `SELECT *` in an added or modified model now appears in
  `parse_failures`, even when its replacement DDL is safe. The default `check`
  warning policy can therefore exit 2 on previously passing changes. Use explicit
  output columns or artifacts with enough relation metadata to resolve them.

### Fixed

- Reject new snapshots with unreadable manifests, incompatible compiled layouts,
  or unverifiable inventories before publication. Failed capture preserves all
  previous baseline bytes; regenerate the compiled input before retrying.
- Count each model node ID once in `stats`, preserving filename aliases and
  distinct model versions. Add `summary.model_sql` plus missing/unclassified
  node lists to separate model SQL presence and readability from legacy SQL-file
  measurements. The existing JSON file-count fields remain available; their
  text labels now explicitly refer to SQL files. See [stats](docs/stats.md).
- Normalize equivalent manifest-relative model paths when matching compiled
  SQL. Match relation indexes by node ID and refuse ambiguous bare names or
  aliases, so excluded package models cannot borrow project-model columns.
- Keep schema/catalog identity when resolving `SELECT *`. A qualified source,
  seed or unknown relation no longer borrows columns from a same-named model;
  unresolved changed SQL remains reviewable in `check` and unreadable in `stats`.
- Preserve every enabled model in an ID index before registering filename
  aliases. `stats` counts and model SQL resolution no longer depend on manifest
  key order when an ordinary model name overlaps a versioned model alias.
  Compiled filenames take precedence over generated aliases, so `check` applies
  the owning model's DDL rules rather than another version's materialization.
- Preserve dialect-specific quoted relation identity and physical aliases when
  resolving model SQL. Logical model names and filenames no longer stand in for
  a table whose alias is different. CTE names, table aliases and qualified stars
  also preserve their identifier and schema/catalog identity.
- Resolve cascade, downstream contracts and selected-input checks by node ID.
  A version alias colliding with an ordinary model filename cannot substitute
  the ordinary model's SQL or policy and hide a broken downstream reference.
  Data tests use the attached model's compiled filename when known.

## [0.18.0] - 2026-10-06

### Upgrade notes

- An unresolved downstream SQL read can now produce a separate, unwaivable
  review finding instead of an all-clear. Previously passing checks can exit 2
  under the default warning policy. Explicit exit policies still apply, but raw
  findings remain visible and MCP requires review. (#307)
- New snapshots carry layout and SHA256 inventory metadata. Unsupported or
  malformed metadata, or changed/missing/unexpected inventoried SQL, stops
  analysis with exit 3. Existing snapshots without an inventory remain readable
  but are reported as unrecorded, not verified. Recompile the intended baseline
  and capture it again to recover; do not remove metadata to bypass validation.
  (#301, #304)
- Text/GitHub output now includes bounded causal explanations. Machine consumers
  should use JSON; new `findings` and `causal_graph` fields are additive, and their
  absence in older reports does not mean an empty or safe analysis. (#305, #307)

### Added

- Bound MCP `plan` subprocess waits to 120 seconds by default, configurable with
  `DBT_PLAN_MCP_PLAN_TIMEOUT_SECONDS` (1–3600). Timeouts discard partial output
  and return an error; snapshot calls are not covered by this limit. (#299)
- Version snapshot layouts independently of the package version. (#301)
- Expose actual ignored models and unmatched ignore names in reports. Excluded
  resources are not presented as checked or safe. (#302)
- Add `--fail-on warning|destructive|never` to `check` and `run`, with CLI >
  environment > config precedence. Absent settings preserve legacy warning
  policy; execution errors remain exit 3 even with `never`. (#303)
- Verify snapshot manifest and compiled SQL bytes with SHA256 inventories.
  This detects drift, not malicious replacement or SQL safety. (#304)
- Define canonical findings with stable rule codes, qualified resource identities,
  raw severity and explicit evidence. Preserve them across CLI, JSON, GitHub,
  MCP and CI report consumers. (#300, #305)
- Build bounded causal evidence graphs without enumerating every possible path.
  Distinguish proven direct reads from candidate dependencies and unknown
  attribution; retain relevant graph details in JSON. (#306)
- Render source changes, affected resources/columns and configuration evidence,
  link trustworthy original files, disclose omitted detail, and publish three
  reproducible report examples. External consumer coverage remains unknown. (#307)

### Fixed

- Reject malformed or contradictory canonical findings and causal references
  rather than treating them as safe. Keep raw CI verdicts separate from exit
  policy, including acknowledged risks. (#305, #307)

### Maintenance

- Update contributor CI feedback to `actions/github-script` 9. (#298)

See the [v0.18.0 release notes](docs/releases/v0.18.0.md) for migration details.

## [0.17.0] - 2026-09-25

### Breaking

- Scope acknowledgements to each affected resource. Acknowledging an upstream
  model no longer waives an unacknowledged downstream risk. Existing CI can now
  exit 1 or 2; review each affected model before acknowledging it. Raw JSON and
  MCP risk classifications remain visible. See [migration instructions](docs/exit-codes.md#0170-acknowledge-each-affected-resource). (#296)

### Added

- Add `dbt-plan stats --format json` for machine-readable project statistics. (#292)
- Publish an executable Draft 2020-12 JSON Schema for check reports, with real CLI
  regression coverage and additive-field compatibility. Schema validity alone
  does not establish safety. See [report schema](docs/report-schema.md). (#295)

### Fixed

- Stage snapshot publication and restore the previous baseline after recoverable
  failures. If restoration fails, preserve the backup and report its recovery
  path. This is not a concurrent-writer or power-loss guarantee. (#293)
- Reject malformed, incomplete and inconsistent CLI reports before MCP can
  report safety; retain review/destructive classifications for downstream risks. (#294)

## [0.16.1] - 2026-09-15

### Added

- Add regression fixtures for PostgreSQL, BigQuery, Snowflake, DuckDB and Trino
  projection syntax, covering the dialects users can select in compiled SQL.
  (#201–#205, #211–#213, #233–#240)
- Document warehouse-free reproduction, terminal output precedence, configuration
  syntax, the stats report, Windows development and the first-run onboarding path.
  (#206, #207, #214–#216, #241, #290)

### Fixed

- Parse inline unit-test CSV headers with Python's strict CSV parser instead of
  splitting on commas. Malformed, blank and duplicate headers remain review-required
  rather than being treated as reliable column evidence. (#227, #287)

## [0.16.0] - 2026-09-09

### Breaking

- Reject unsupported, empty and unknown `--select` terms with exit 3 and no completed
  report, including mixed valid/invalid selections. Existing unchanged selections
  remain valid. Versioned models require an explicit version/file name. (#145, #101)
- Execution failures now exit 3; completed warning findings still use `warning_exit_code`
  (default 2). Invalid arguments, missing/invalid artifacts, compile/recovery failures,
  and unexpected CLI exceptions cannot masquerade as warning/destructive verdicts.
  Unreadable config is an error instead of silently loading defaults, and code 3 is
  reserved from warning configuration. See [migration instructions](docs/exit-codes.md). (#113)

### Added

- Add a first-contribution guide with verified, scoped starter tasks. (#209)
- Compare snapshot and Python-model changes through manifests, including projects
  with no compiled SQL models. Changed Python models require review; DataFrame
  schema inference remains unsupported. (#138, #144)
- Report dialect selection and baseline revision/time, and support an explicit
  instruction file with `agent-setup --file`. (#149, #170)
- Check unchanged downstream contracts and surface exposure owners when safe
  table/view replacement removes columns. (#159, #169)
- Required CI compares pinned real compilation with committed fixtures and executes
  the composite Action against safe, warning, destructive and failed-compile projects.
  A reproducible CLI benchmark replaces unsupported timing claims. (#164)

### Fixed

- Validate source content and compilation evidence for models and relevant data
  tests. Partial compiles and orphaned test SQL no longer establish safety; shared
  source warnings survive selection filtering and the diagnostic path limit.
  (#133, #152, #168, #191, #200)
- Detect relation/config changes with unchanged SQL and casts added or removed on
  one side of an incremental change. (#140, #141)
- Expand EXCLUDE/EXCEPT against known columns and retain readable names alongside
  unknown projections. Refuse case-sensitive quoted identities rather than
  folding them into false matches. (#142, #154, #160)
- Inspect generic-test SQL even for local macros and built-in overrides; resolve
  versioned unit-test inputs and propagate losses through ephemeral models.
  (#143, #157, #167)
- Validate SQL snapshot files with dbt's whole-file checksum and recognize
  snapshot-only layouts containing compiled data tests. (#138, #200)
- Treat projection reordering alone as no schema DDL under sync_all_columns. (#168)
- Preserve the worktree, index and recovery information across run/stash failures. (#195)
- Repair sample projections and synchronize generated English/Korean examples. (#163)
- Resolve selection graph nodes and version aliases to compiled file stems, including
  `defined_in`. Aliases no longer create phantom missing/deleted artifacts. Real-dbt
  tests cover graph operators, explicit versions and invalid-selection recovery. (#101)
- The Action preserves manifest dialect detection when its dialect input is empty;
  explicit overrides apply consistently to JSON, summary and text reports. (#134)
- Generated CI installs dbt/project dependencies and dbt-plan in one environment
  for uv projects or requirements.txt layouts, honors existing uv locks, and keeps
  the environment outside revision checkouts. Capture and validate the check report
  before rendering; Gate defaults to destructive-only and always blocks execution
  errors. The checked-in example now exactly matches the generator. Regenerate
  existing workflows and review custom settings to adopt the new policy. (#166)
- Non-UTF-8 compiled SQL produces a review finding, including added models, instead
  of an uncaught exception. All model SQL analysis paths share the guarded read. (#173)
- The Action captures nonzero check results under Bash errexit so verdicts reach
  the gate and execution failures produce an explicit error. Require a JSON report
  before applying policy so errors from older pinned packages cannot pass as warnings.
- Refuse incomplete baseline snapshots instead of interpreting missing SQL as safe additions. (#158)
- Read UNION projections from the left branch; refuse PIVOT/UNPIVOT star expansion and avoid CTE shadowing of qualified physical relations. (#161)
- MCP verdicts preserve warnings and acknowledged destructive findings, and include stale-source and unreadable-test refusals. (#162)
- Warn on changed or unknown columns under incremental `on_schema_change: ignore`: no schema DDL does not imply a successful build. New models and unchanged known columns remain safe. (#139)

## [0.15.0] - 2026-09-07

### Added
- Custom target-directory support in `run`, the GitHub Action, and MCP. (#172)
- Contributor CI feedback: an automatically updated PR comment, status refresh,
  controlled retries, and maintainer-only execution approval. (#184, #186)

### Changed
- Generated CI workflows run for every pull request, including changes outside
  conventional model and macro paths. Regenerate existing workflows to adopt this. (#181)
- Long generated data-test names are shortened in human-readable output; JSON
  retains the full names. (#179)
- Documented the JSON output contract and explained missing verdicts in generated
  agent setup guidance. (#180, #178)

### Fixed
- `run` forwards acknowledgements to `check`. (#125)
- MCP verdicts no longer report safe when unresolved refusals remain. (#137)
- `run --format json` keeps snapshot progress on stderr so stdout remains JSON. (#175)
- Unreadable baselines produce an explicit warning instead of a quiet successful
  result, including in MCP output. (#176)
- Added regression coverage tying cascade risk names to the severity table. (#126)

- **A view whose SQL will not parse no longer exits 0.** (#131) A parse failure was
  recorded only for materializations other than `table` and `view`, on the reasoning
  that `CREATE OR REPLACE` is safe whatever the columns are. That is true of the model
  and false of everything reading it: with the column sets unknown, cascade cannot see
  which column was dropped, so `BROKEN_REF` never fired and the run exited 0 while the
  report said `SAFE`.

  ```
  stg_f:  SELECT id, customer_id, {% if x %}a{% endif %} FROM raw.orders
       -> SELECT id, {% if x %}a{% endif %} FROM raw.orders
  fct_f:  SELECT customer_id FROM stg_f
  ```

  Same SQL as a `view`: `SAFE`, exit 0, nothing about `fct_f`. As an `incremental`:
  `Could not extract columns`, exit 2. Only the materialization differed, and
  `view`/`table` are what most dbt projects are made of.

  The model's own verdict still reads `SAFE` -- `CREATE OR REPLACE VIEW` is what dbt
  will run. The refusal is reported beside it, so "this DDL is safe and I cannot tell
  you what it does to anything downstream" stays sayable, and the exit code follows the
  refusal rather than the verdict.

- **A deleted model is reported.** (#127) `dbt compile` never removes what it wrote
  before, so a model deleted from the source left its compiled SQL in `target/`, the
  diff found identical bytes on both sides, and `check` said `no model changes
  detected`. The `MODEL REMOVED -> DESTRUCTIVE` rule that exists for exactly this
  case could never fire in the normal flow -- only after `dbt clean`.

  The manifest is the authority now: a model the base manifest had and the current
  one does not is gone, whatever `target/` still contains, and it goes through the
  removed-model rule and the cascade like any other removal.

- **A column read two hops away, through a `SELECT *` passthrough, is a broken ref
  again.** 0.14.0's resolved cascade asked about one relation -- the model that
  changed -- and a downstream model that reads the column from the passthrough never
  mentions that model. The resolver said `[]`, which was true and beside the point,
  and that answer suppressed the text search that had caught it by accident.

  ```
  stg_orders:  SELECT order_id, customer_id  ->  SELECT order_id
  mid:         SELECT * FROM stg_orders
  fct_twohop:  SELECT customer_id FROM mid
  ```

  Measured on dbt 1.11.7: `dbt build` fails `fct_twohop`; 0.14.0 reported nothing
  about it. A regression introduced the same day, found by a gap audit, and fixed
  by checking every downstream model against every model that is losing a column,
  not only the one that changed.

  That is downstream x lost-models questions, and asking each one by re-qualifying
  the SQL put a 200-model chain at 38 seconds. Each downstream model is now parsed
  once and answers for every relation it names -- 0.5s, where 0.14.0 was 0.5s.

- **A model with an `alias:` config is found by its relation.** Compiled SQL names
  the relation a model writes to, never the model, so the resolved reader looked for
  a table called `stg_orders` in SQL that says `orders_clean`. It was caught by the
  text fallback refusing rather than by design; the reader now knows every name a
  model is known by, from the relation index it already had.


## [0.14.0] - 2026-09-05

### Added
- **A contract's declared `data_type` is now compared with the SQL's cast.** (#103)
  0.13.0 shipped contract checking by column name and said types were out of reach,
  because deciding that `varchar` and `TEXT` differ needs a per-adapter type table.

  They are compared by **family** instead -- text against number against date/time
  against boolean -- which is the line dbt's own behaviour draws. Measured against
  dbt 1.11.7 with a contract declaring `varchar`:

  ```
  CAST('c' AS TEXT)    -> builds
  CAST(5 AS INTEGER)   -> | customer_id | INTEGER | VARCHAR | data type mismatch |
  ```

  ```
  CONTRACT VIOLATION: customer_id declared varchar, cast as INT -- data type mismatch
  ```

  Deliberately not reported: a widening inside a family (`int` to `bigint`), a type
  neither side can be placed in one (`variant`, a struct), and a column with no
  explicit cast -- its type is whatever the warehouse infers, which dbt-plan does
  not ask. Casts are read only under an enforced contract, since that is the one
  place dbt checks the declaration against the SQL.
- **`dbt-plan run --against main`.** (#114) The baseline was HEAD of the current
  branch, so a change you had already committed was not in the comparison:

  ```
  $ git commit -am "drop status"
  $ dbt-plan run
  dbt-plan -- no model changes detected
  ```

  That is a `DROP COLUMN` against a table with data in it, reported as nothing --
  and "before opening a pull request", which is what the command is for and what
  the instructions `dbt-plan agent-setup` writes tell an agent to do, is exactly
  when the interesting changes are committed already. `action.yml` had this right
  all along; the local command did not.

  `--against` compares with the **branch point**, not the tip, so nothing other
  people merged while the branch was open is reported as yours.

  The default is unchanged, because changing it would mean checking out another
  commit on every run and moving someone's HEAD uninvited. What is new is that the
  default says what it is:

  ```
  Baseline: your last commit (a1b2c3d). Anything already committed on this branch
  is not compared -- pass --against main for that.
  ```

  The HEAD restore is structural, like the stash restore next to it, and HEAD comes
  back *before* the stash is popped so the work lands on the tree it came from.

### Changed
- **Cascade detection resolves the reference instead of searching for the name.**
  `docs/use-cases.md` apologised for this one -- "a column named `id` will match a
  great deal" -- and the apology was earned:

  ```sql
  -- customer_id used to live here
  SELECT o.order_id, c.customer_id, c.tier
  FROM stg_orders o JOIN dim_customers c ON o.order_id = 1
  WHERE 'customer_id' <> ''
  ```

  Nothing there reads `stg_orders.customer_id`. 0.13.0 reported it as a broken ref,
  on three separate matches: the comment, the string literal, and the other table's
  column of the same name. `dbt build` builds that model without complaint.

  dbt-plan already knows every model's columns, from the project's own compiled SQL,
  so the downstream model is now parsed against that schema and a break is reported
  only when the name resolves to the changed relation.

  Stars are deliberately not counted. `select *` never fails when a column
  disappears -- it returns one column fewer -- and that loss is already reported, for
  the model that inherits it.

  **The text search is still there as the fallback.** When the SQL will not parse, or
  a column cannot be attributed to a relation, dbt-plan drops back to it: a refusal
  has to widen what gets reported, never narrow it.

  Measured at 0.43-0.55s on the 200-model `SELECT *` chain, against 0.22s before and
  a budget of 5s.

### Fixed
- **`dbt-plan run` no longer stashes its own snapshot, which could leave your work
  in the stash.** (#119) `.dbt-plan/` is untracked, so `--include-untracked` took it;
  `run` then wrote a new snapshot before popping, and the pop refused because the
  untracked files it held already existed:

  ```
  Error: could not restore your stashed changes:
  error: could not restore untracked files from stash
    Your work is NOT lost -- it is still in the stash.
  ```

  The loud message was doing its job -- the work was recoverable, and the command
  said exactly how. The bug is that a command which touched nothing of theirs left
  someone's uncommitted work in a stash, on any project that had run `dbt-plan
  snapshot` before.

  The stash now excludes the snapshot directory by pathspec, so it stays in the tree
  and the snapshot written during the block cannot collide with the pop. `:/` keeps
  the rest of the repository included, so a dbt project in a subdirectory still gets
  the whole tree stashed. `run` also stops counting the snapshot as a change at all,
  so an otherwise clean tree is not stashed for it.

  Not fixed by gitignoring the snapshot from `snapshot`, which was the first attempt:
  that write lands inside `run`'s stash window and makes `.gitignore` the file the pop
  cannot restore -- the same failure one step along.
- **A failed `dbt compile` is no longer reported as a clean run.** (#106) dbt-plan
  reads `target/`, and nothing in `target/` says whether it is current. Measured on
  jaffle_shop:

  ```
  $ dbt compile          # exit 2, nothing recompiled
  $ dbt-plan check
  dbt-plan -- no model changes detected
  exit=0
  ```

  The column really was gone. Not a rule getting the wrong answer -- every rule
  answering about code the user no longer had.

  A source file newer than the manifest that claims to describe it is the signal,
  and it costs one `stat` per file. The directories to look in come from the
  manifest's own `original_file_path` values, so `macro-paths` and `test-paths` are
  covered wherever they are, and package files are left out -- their mtimes move
  when `dbt deps` runs, not when anyone edits.

  ```
  WARNING: target/ may be out of date -- models/staging/stg_orders.sql is newer than
  the manifest. Recompile, or this report describes code you no longer have.
  ```

  It survives an otherwise empty report, because an empty diff is exactly what a
  failed compile produces, and it drives the exit code for the same reason. `--format
  json` gains a `stale_sources` key.

  One direction only: a `git checkout` moves mtimes without changing content, and
  reports a `target/` that really is stale. A file **deleted** since the compile is
  not caught -- a deletion leaves no mtime behind.
- **`dbt-plan run --select` documented the graph operators it already supported.**
  (part of #116) 0.13.0 taught `--select` dbt's `model+` syntax and updated only the
  `check` parser's help. `run` hands the value straight to the same code, so the
  feature worked and the help said otherwise.
- **A project that renames `model-paths` is no longer refused.** (#95) `model-paths`
  is configurable in `dbt_project.yml`, and dbt-plan assumed it was `models`:

  ```
  # model-paths: ["transformations"]
  $ dbt compile
  $ dbt-plan snapshot
  Error: No compiled SQL found. Run 'dbt compile' first to generate compiled SQL
  in the target/ directory.
  ```

  The compile was right there. The message named the one thing the user had already
  done, which sends them to check dbt rather than dbt-plan.

  A project listing **several** paths was worse: `models/` was scanned and the rest
  were skipped without a word, so a change in one of them was never diffed. That is
  a missed finding, not an error.

  No `dbt_project.yml` parsing was needed for either -- every model node records
  where it was declared, in `original_file_path`.

  `dbt-plan snapshot` now saves the project's compiled root rather than its model
  directory, so the snapshot layout gained one level. A snapshot taken by an earlier
  version is detected and compared as before, rather than being read as an empty
  baseline and reporting every model as added.

### Documentation
- **`docs/use-cases.md` now reports what dbt-plan says on jaffle_shop.** (#98) Every
  other example on that page uses a project written to show the tool working. This
  one is a project anyone can clone: seven ordinary changes, the output length and
  exit code for each, no false positives and no misses, and both destructive
  predictions checked against `dbt build`. It also records the two things
  jaffle_shop cannot exercise -- it has no incremental models, so every model-level
  verdict there is `SAFE` and every finding came from cascade.

## [0.13.0] - 2026-09-05

### Added
- **`--select` understands dbt's graph operators.** (#31) It was an exact
  set-membership test, so `fct_orders+` matched nothing and the run reported "no
  changed models" for a filter its author believed was broader.

  ```bash
  dbt-plan check --select fct_orders    # one model
  dbt-plan check --select fct_orders+   # it and everything downstream
  dbt-plan check --select +fct_orders   # it and everything upstream
  ```

  Only these three, because they are the ones dbt-plan already holds the graph
  for. `tag:` and `path:` are reported on stderr rather than quietly matching
  nothing -- a `--select` narrower than intended hides findings, which is the
  failure worth being loud about.
- **A change an enforced contract will reject is now reported.** (#87) dbt-plan read
  no contract information at all -- `grep -rn contract src/dbt_plan/` returned one
  docstring -- so a change dbt refuses to build reported SAFE.

  ```
  WARNING  fct_contract (table, ignore)
    CONTRACT VIOLATION: customer_id missing in definition
    CREATE OR REPLACE TABLE
  ```

  The wording is dbt's own, from the table it prints when it refuses the model.

  Under an enforced contract the ordinary rules invert: dbt requires every column
  to be declared, so a column **added** to the SQL fails the build exactly as a
  removed one does. Everywhere else in dbt-plan an added column is safe and a
  `table` is `CREATE OR REPLACE`.

  Names only. dbt compares its declared `data_type` against what the warehouse
  reports; dbt-plan sees only what the SQL casts explicitly, and deciding that
  `varchar` and `TEXT` are the same claim needs a per-adapter type table that does
  not exist here. Both measured failures are name mismatches.

  Columns that cannot be read from the SQL become REVIEW REQUIRED rather than
  silence -- a contract makes that refusal more important, not less, since the one
  thing the author stated is the thing going unchecked.

- **Data tests broken by a dropped column are now reported.** (#85, #86) This closes
  a false all-clear, and the most common one left: unit tests are rare, `not_null`
  is in nearly every dbt project.

  A `not_null` on a dropped column is not a failing assertion, it is a query dbt
  cannot bind:

  ```
  Failure in test not_null_stg_orders_customer_id (models/schema.yml)
    Binder Error: Referenced column "customer_id" not found in FROM clause!
    Candidate bindings: "order_id"
  ```

  0.12.0 reported `SAFE  stg_orders (view, ignore)` and exited 0.

  A generic test names its column in the manifest, so `not_null`, `unique` and
  `accepted_values` are answered without reading a file. `relationships` is the one
  built-in that reads a second model, and the far side is named only in its kwargs;
  that is matched too. A singular test names nothing in the manifest, so its
  compiled SQL is searched — which meant indexing `target/compiled/<project>/tests/`,
  outside the `models/` tree dbt-plan scans. A test whose SQL cannot be found is
  reported as unreadable rather than passed over.

  Tests on a model that inherits the loss through a `SELECT *` are caught as well.
  Neither this nor #24 covered that alone: a downstream `table` is rebuilt safely, so
  the inherited-loss check stays quiet, while the `not_null` on it still cannot bind.

### Changed
- **The dialect is read from the manifest.** (#27) `--dialect` defaulted to
  `snowflake`, and `metadata.adapter_type` had been sitting in the file dbt-plan
  parses on every run. A BigQuery or Postgres project with no flag passed was
  parsed as Snowflake. Precedence is unchanged where anyone spoke:
  `--dialect` > `DBT_PLAN_DIALECT` > `.dbt-plan.yml` > the manifest > `snowflake`.
  An adapter sqlglot has no dialect for falls back rather than failing.

  `dbt-plan stats` was reading neither the config file nor the environment for
  this; it now resolves it the same way `check` does.

- **An enforced contract makes the manifest columns trustworthy.** (#28) 0.10.0
  stopped a `SAFE` verdict built from manifest columns being reported as safe,
  because `schema.yml` conventionally documents only the columns you test -- the
  same partial list lands on both sides of the diff and cancels out. A contract is
  the case where that reasoning does not hold: dbt requires every column to be
  declared and fails the build otherwise. Those models are now analysed rather
  than escalated to review.

- **Snapshots say what changed.** (#30) Every snapshot got
  `REVIEW REQUIRED (snapshot)` and nothing else, though the column diff had
  already been computed and thrown away. The verdict is deliberately unchanged --
  snapshot schema changes are not auto-managed, and the `dbt_valid_from` columns
  are invisible to a compiled-SQL diff -- but the report now names the columns.
  Along the way, a `SELECT *` on either side is no longer differenced into
  `DROP COLUMN *`, which affected the unknown-materialization report too.

### Fixed
- **The guard against materializations dbt-plan has no rule for now actually fires.**
  (#91) This closes a false all-clear that has been live since 0.11.0 added the
  guard.

  ```python
  if materialization != "incremental" and on_schema_change is None:
  ```

  dbt resolves `on_schema_change` for **every** model, so a view, a materialized
  view and a custom materialization all carry `'ignore'` whether or not anyone
  wrote it. The guard never saw `None`, fell through to the incremental rules, and
  answered with the thing it was written to prevent. Measured on dbt 1.11.7, a
  materialized view dropping a column:

  ```
  SAFE  mv_thing (materialized_view, ignore)
    NO DDL
  exit=0
  ```

  `on_schema_change` is now read from `unrendered_config`, which carries only what
  a human wrote -- in the model or in `dbt_project.yml`. An explicit setting is
  still honoured, so a custom materialization declared `sync_all_columns` still
  earns a destructive verdict. A manifest too old to have `unrendered_config` keeps
  the resolved value for `incremental`, whose default is dbt's own documented rule,
  and refuses for everything else.

- **`dbt-plan stats` no longer contradicts `dbt-plan check`.** (#52) It reported
  `SELECT * usage: 1/5` and `Coverage: 5/5 models fully analyzed` one line apart.

  - The `SELECT *` count ran the extraction **without** the resolver `check`
    passes, so a `select * from {{ ref(x) }}` that check expands through the DAG
    was counted as unanalysable -- and the advice underneath it, "add column docs
    to resolve", was wrong for exactly those models. There are now two lines:
    how many models write `*`, and how many models' columns dbt-plan can read.
  - "Coverage" counted materializations, not analysability. It left out
    `append_new_columns` and `ignore`, which dbt-plan analyses exactly, and never
    learned about #41. It is now `DDL rules: N/M`, derived by asking `predict_ddl`
    rather than restating the table, and it names the materializations with no
    rule instead of leaving you to work out which.
  - Both counts now run over the same index `check` builds, so package models and
    disabled ones are out of both.
- **Versioned models are analysed instead of skipped.** (#53) Two versions of a
  model share one dbt name, and the node_id carries the version where every other
  model carries its name -- `model.p.fct_orders.v2`. dbt-plan read that last
  segment as the model name, so:

  ```
  dbt-plan -- 0 model(s) changed
  WARNING: Skipped 1 model(s) not found in manifest: fct_orders_v2
  WARNING: The compile is incomplete -- 1 model(s) in the manifest have no
           compiled SQL: fct_orders
  ```

  A `sync_all_columns` DROP COLUMN went entirely unanalysed under those two
  warnings. It now reports
  `DESTRUCTIVE fct_orders_v2 (incremental, sync_all_columns)` and exits 1.

  The index is keyed by the name the compiled file was written under throughout,
  since the diff is a comparison of files. `defined_in:` is honoured -- the node's
  own `path` is the authority, with the derived `<name>_v<n>` kept as an alias so
  both spellings resolve. Two versions no longer collapse into one entry either;
  they can differ in materialization and `on_schema_change`, and only the first
  used to be indexed.

## [0.12.0] - 2026-09-05

### Added
- **A model that loses a column without its own file changing is now reported.**
  (#24) This closes a false all-clear.

  ```
  stg_orders:  SELECT order_id, customer_id, status  ->  SELECT order_id, status
  fct_orders:  SELECT * FROM {{ ref('stg_orders') }}  ->  byte-identical
  ```

  `fct_orders` loses `customer_id` too, and on `incremental` + `sync_all_columns`
  dbt issues a DROP COLUMN against a table with data in it. Measured on duckdb:

  ```
  alter table "dev"."main"."fct_orders" drop column
  ```

  0.11.2 reported `SAFE  stg_orders (view, ignore)` and exited 0. The diff only
  carries models whose own file changed, and the broken-ref check looks for the
  column by name in SQL that never names it.

  Both sides of an unchanged downstream model are now resolved through `ref()`
  from the project's own compiled SQL and run back through `predict_ddl`, so the
  verdict follows the same materialization rules as any other model. A downstream
  model that rebuilds itself -- `table`, `view`, `incremental` + `ignore` -- is
  still safe and still silent. One whose columns cannot be read on both sides
  gets REVIEW REQUIRED where its configuration allows a drop.

  Measured at 0.20-0.30s on a 200-model project chained entirely by `SELECT *`,
  the worst case for this, against a budget of 5s.

### Changed
- **Long cascade lists are truncated in the text and GitHub reports.** One
  `SELECT *` chain can put every model in the project downstream of one change,
  and a hundred bullets in a pull request comment is a wall nobody reads. Sorted
  worst-first before the cut, so it only ever removes the least severe;
  `--format json` still carries all of them.

- **Exposures downstream of a change that is not safe are now named, with their
  owners.** (#44) An exposure records that something outside the project -- a
  dashboard, a notebook, a reverse-ETL sync -- reads a model. `find_downstream`
  walked into them and `build_node_index` dropped them, so the report never
  mentioned the people who most needed telling:

  ```
  -- EXPOSURE  orders_dashboard (dashboard) -- owner: Data Team <data@example.com>
  ```

  An exposure declares its dependencies at model granularity, with no columns in
  it, so this never claims a dashboard breaks. It is deliberately not a risk and
  deliberately does not escalate the verdict: an exposure existing does not make
  a change more dangerous, and inflating the verdict for it would train people to
  ignore the line. For the same reason it is left off safe verdicts.

- **Unit tests downstream of a dropped column are now reported.** (#43) A dbt unit
  test pins its columns down by hand, in `expect` and in every `given` input, and
  dbt checks each of those against the real relation it stands for:

  ```
  Invalid column name: 'customer_id' in unit test fixture for 'stg_orders'.
  Accepted columns for 'stg_orders' are: ['order_id', 'store_id', 'order_date']
  ```

  So dropping a column fails the build even when the model's own DDL is safe --
  a view is `CREATE OR REPLACE`, and dbt-plan called that SAFE while `dbt build`
  was going to stop. It is now a `UNIT_TEST_FAILURE` cascade risk and a warning.

  Both the `expect` block of the changed model's own tests and the `given` inputs
  of tests further downstream are checked, since a `given` fixture standing in for
  the changed model is validated the same way. Only fixtures that stand for the
  changed model are compared. Only removals are reported: adding a column leaves
  every fixture passing, measured against dbt 1.11.7.

  A fixture that cannot be read from the manifest -- `fixture:` file references,
  `format: sql` -- is reported as `UNIT_TEST_UNREADABLE` rather than passed over.

### Fixed
- **dbt-plan no longer treats compiled unit test SQL as a model.** `dbt build`
  writes unit tests into `target/compiled/` alongside the models, under a
  directory named for the schema file that declared them. dbt-plan diffed them
  as models, so any project with unit tests got a spurious
  `Skipped N model(s) not found in manifest` on every run -- and two models that
  each carried a `test_shape` aborted the run outright on the duplicate-name
  check. Anything under a `*.yml` path segment is now skipped.

## [0.11.2] - 2026-09-05

### Added
- **An `mcp-name:` line in the README, so the MCP registry will accept the entry.**
  The registry will not take a PyPI-backed server on the publisher's word that they
  own the package: it fetches the package page and looks for the server name spelled
  `mcp-name: io.github.PresentJay/dbt-plan`. Without it, `mcp-publisher publish`
  fails with a 400 and no entry is created.

  It checks the README on PyPI, not the one on GitHub, and the PyPI page is only
  rebuilt by a release — which is what this release is for. `tests/test_packaging.py`
  now fails if the line is dropped, because otherwise dropping it costs nothing until
  the next release, by which point the cause is several commits back.

  No source changes.

## [0.11.1] - 2026-09-05

### Changed
- **Documentation only, released so PyPI stops describing the tool by the wrong
  axis.** The PyPI page is built from `README.md` and only updates on a release,
  and it is currently the first search result for this project — so the page most
  people read was still framing dbt-plan as a CI check.

  It is used the way `terraform plan` is used: before the command that changes
  the warehouse, not only in CI afterwards. The README now leads with that loop,
  states the measured cost of running it (`check` 0.11s on 3 models, 0.48s on 200
  with every one changed — the `dbt compile` is the whole cost and you were paying
  it anyway), and surfaces `agent-setup` in Quick Start rather than fourth in a
  command list.

  `docs/use-cases.md` gains a first case with no cheap alternative anywhere else:
  a macro change. One line removed from a macro, no model file touched, and
  `fct_orders` loses a column from a table that has data in it. The pull request
  diff is two lines and says none of that.

  No source changes.

## [0.11.0] - 2026-09-03

### Removed
- **The `include_packages` config key and `DBT_PLAN_INCLUDE_PACKAGES`.** It
  claimed to "also check models from dbt packages" and never did. It widened the
  manifest index to keep package models, while the compiled scan covers the root
  project's directory alone — so those models were indexed and then never
  examined.

  It was worse than a no-op. The uncompiled-model check added in 0.7.0
  cross-references the manifest against the compiled directory, found those
  entries with no compiled SQL, and reported **"the compile is incomplete — fix
  the compile and rerun"** about a compile that was fine. The advice could not be
  followed, because there was nothing to fix.

  Setting it now warns, with the line number, that it is ignored. Removing the
  key outright would have been silent, and this way a stale config says what
  happened rather than quietly changing meaning.

  Making it work would mean scanning several project directories, which runs into
  `diff_compiled_dirs` refusing on a duplicate file stem — dbt requires model
  names to be unique per package, not globally, so a collision is legal. That is a
  real design question and not worth opening for a feature whose only observable
  effect was a wrong warning. The finding that matters — a package model dropping
  a column one of your models reads — is already caught as a broken ref by
  cascade analysis.

  `build_node_index(include_packages=True)` is untouched. That was the half that
  worked, it stays tested, and it is the hook if the scan is ever widened.

## [0.10.1] - 2026-09-03

### Fixed
- **A dbt package that ships models no longer stops dbt-plan from running.**
  dbt compiles every installed package into its own directory under
  `target/compiled/`, and `_find_compiled_dir` treated more than one as
  unresolvable and aborted. Any project depending on elementary,
  dbt_project_evaluator, dbt_artifacts or similar could not run `snapshot` or
  `check` at all.

  The error also suggested `--project-dir`, which does not help: that flag points
  at the dbt project, and the competing directories are inside *that project's*
  `target/`. Passing it produced the identical message, so the only advice given
  was a dead end.

  The root project is now identified from `metadata.project_name` in the
  manifest — the same field `build_node_index` already uses to keep package
  models out of the index. The file side and the manifest side now agree on which
  project is yours.

  Still refuses when it genuinely cannot tell: no manifest, an unreadable one, or
  one naming a project that is not there. The message now points at the manifest
  rather than at a flag that changes nothing. The manifest is read only when there
  is more than one candidate, so the ordinary single-project case does not start
  paying to parse the largest file dbt writes.

## [0.10.0] - 2026-09-02

### Fixed
- **A materialization dbt-plan has no rule for is no longer reported safe.**
  `predict_ddl` handled `table`, `view`, `ephemeral` and `snapshot` by name and
  fell through to the incremental branch for everything else. With no
  `on_schema_change` set, that branch defaulted to `"ignore"` and returned
  `SAFE / NO DDL` — so a `materialized_view`, a Snowflake dynamic table or a
  custom materialization could drop a column and report clean.

  It was reasoning with a setting that does not apply: dbt drives materialized
  views with `on_configuration_change`, not `on_schema_change`, and its docs do
  not say what a column change does to one. `materialized_view` now says exactly
  that instead of a generic "unknown".

  Note the asymmetry this closes. An unrecognized *`on_schema_change`* already
  returned `WARNING`; an unrecognized *materialization* did not.

### Changed
- **An explicitly set `on_schema_change` is still honoured on any
  materialization.** Setting it is an assertion by the author about how their
  materialization behaves, so a custom materialization with `sync_all_columns`
  still earns a `DESTRUCTIVE` verdict rather than being downgraded to a warning.
  Only its *absence* is treated as unknown — silence is not a claim, and reading
  it as `"ignore"` is what produced the false all-clear.

  The verdict carries the column diff either way, since "unknown" with nothing
  attached tells a reviewer nothing about what to look at.

## [0.9.2] - 2026-09-02

### Fixed
- **Files are read and written as UTF-8 rather than as whatever the locale
  happens to be.** `Path.read_text()` with no `encoding=` uses the locale codec,
  which is cp1252 on Windows, so a UTF-8 file containing any non-ASCII byte
  raised `UnicodeDecodeError`. dbt writes `manifest.json` as UTF-8 and compiled
  SQL inherits the model's encoding, so **a project with a column description in
  any language but English could not be read on Windows at all.** Twenty-two call
  sites, covering compiled SQL, `manifest.json`, `.dbt-plan.yml`, `.gitignore`,
  the generated CI workflow and the consumer's `AGENTS.md`.

  `subprocess(text=True)` decodes the same way, so `git` and `dbt compile` output
  is now decoded explicitly too — with `errors="replace"`, since crashing on
  another tool's diagnostic output would be absurd and the values actually
  consumed from it are commit ids and emptiness checks.

  File reads stay strict: a genuinely mis-encoded compiled SQL file still raises,
  and the caller treats that as "could not read", which is the safe direction.

  It hit this project's own guarantees first. `tests/test_invariants.py` reads
  `src/dbt_plan/cli.py` to assert the package imports no database driver, nothing
  that reaches the network, and never passes `shell=True`. That file contains 72
  non-ASCII bytes, so on Windows **the three checks enforcing this tool's security
  premises did not run at all.**

  Found because an outside contributor added a Windows CI matrix while fixing a
  different bug (#38, #32). Nothing in this repository had ever run on Windows.

### Added
- An invariant test asserting that no `read_text` / `write_text` / `open` /
  `subprocess(text=True)` call in `src/` omits its encoding, so this cannot
  return quietly.

## [0.9.1] - 2026-09-01

### Fixed
- **A star carrying `EXCEPT` / `EXCLUDE` / `RENAME` / `REPLACE` is no longer
  resolved as if it were plain.** Regression introduced in 0.8.0 by CTE star
  resolution and widened in 0.9.0 by `ref()` resolution. Each of these modifiers
  changes what the star expands to, so resolving it while ignoring the modifier
  produced the *unmodified* column list — on both sides of the diff, which made
  adding an `EXCEPT(secret)` compare equal and report `SAFE` while dbt drops the
  column. A false all-clear, the one verdict this tool exists to prevent.

  The guard shipped with the feature only checked `except_` on the outer
  expression. For a qualified `a.*` the modifier hangs off the inner `Star` node,
  so it was never seen — and `RENAME` and `REPLACE` were not checked at all, in
  either form. The check is now a whitelist: a star with *any* argument is
  refused, so a modifier this code has not heard of cannot default to being
  ignored.

  Affects 0.8.0 and 0.9.0 only. Before 0.8.0 these all returned `["*"]` and the
  verdict was "review required".

## [0.9.0] - 2026-09-01

### Added
- **`select * from {{ ref(other_model) }}` is resolved through the project's own
  DAG.** After 0.8.0 this was the last shape dbt-plan could not read on the
  measured corpus. The columns are not in the file, but they are not in the
  warehouse either — they are in the other model's compiled SQL, which dbt-plan
  already holds on disk, indexed by the manifest it already parses. Compiled SQL
  names the physical relation rather than the model, so the lookup is keyed on
  the manifest's `relation_name`, with the bare model name as a fallback (dbt
  model names are unique across a project). Resolution is memoized per model and
  refuses on a chain that loops; a referenced model that is itself unreadable
  propagates the refusal instead of yielding a shorter, wrong list.

  On the measured corpus, precise extraction is now **6 of 6** — up from 4 of 11
  before 0.8.0.

  The refusals from 0.8.0 all still apply. A qualified `t.*` over a physical
  table is deliberately not resolved: that needs alias-to-table mapping, which is
  not attempted.
- **A `SELECT *` left behind by `dbt_utils.star()` is explained.** The macro
  introspects the warehouse at compile time, so against a schema where the
  relation does not exist yet — a fresh CI run — it returns nothing and emits a
  bare `*`. dbt-plan reported "review required (SELECT *)" on every such model
  forever with no hint that the cause was upstream of it, which reads as the tool
  being noisy and makes `ignore_models` look like the fix. It now names the macro
  and says to compile against an environment where the relation exists.

### Changed
- `extract_columns` and `extract_cast_types` take an optional `table_columns`
  resolver. Without it, behaviour is exactly as before.

## [0.8.0] - 2026-09-01

### Fixed
- **A verdict resting on the manifest fallback is no longer reported as safe.**
  When a model's SQL resolves to `["*"]`, dbt-plan substitutes the columns
  documented in `manifest.json` — on *both* sides of the diff. `schema.yml`
  conventionally documents only the columns you test (jaffle_shop's own
  `stg_orders` lists 2 of its 4), and you edit SQL far more often than docs, so
  both sides receive the same incomplete list, the difference is zero, and the
  verdict was `SAFE` for a model whose SQL may have dropped a column. The
  comparison never happened. Such a model is now "review required". Scoped to
  materializations where columns matter: `table` and `view` are rebuilt by
  `CREATE OR REPLACE` regardless, so escalating those would be noise. A real
  destructive finding still stands on its own and still exits 1.

### Added
- The guidance `dbt-plan agent-setup` writes lists the two new ways to reach an
  exit code of 2, and warns against the matching new silencer: adding columns to
  `schema.yml` purely to clear "columns came from the manifest". Documenting the
  columns is right; documenting *some* of them is what caused the problem.
- **Explicit `CAST` type changes are detected.** The README listed this as
  deliberately out of scope, reasoning that deciding whether a type changed needs
  the warehouse's current type. True in general, and false in the case that
  matters: when both revisions carry an explicit `CAST` on the same column, the
  comparison is compiled SQL against compiled SQL, which is all this tool ever
  does. dbt acts on it — its docs describe `sync_all_columns` as "inclusive of
  data type changes" — and dbt-plan previously said `SAFE` because the column
  *names* matched. Reported as review required, never destructive and never safe,
  since whether `VARCHAR -> INT` loses data or `INT -> BIGINT` is a harmless
  widening is not decidable from the SQL. Columns cast on only one side are not
  reported: the other type is unknown.
- **`SELECT *` is now resolved through the CTEs of the same statement.** The
  canonical dbt staging model — the one dbt's own style guide teaches — ends in
  `select * from renamed`, where `renamed` is a CTE with an explicit column list.
  Every name is in the file, and dbt-plan used to answer `["*"]` to all of them.
  On a jaffle_shop project extended with realistic patterns (window functions,
  pivots, unions, nested CTEs), precise extraction went from **4 of 11 models to
  10 of 11**. No warehouse, no new dependency — the SQL was already in hand.

  This matters beyond coverage. A model that falls back to `["*"]` then falls
  back again to the manifest's documented columns, and a `schema.yml` that lists
  only the tested columns makes both sides of the diff identical — a confident
  "safe" built on a column list that was never complete. jaffle_shop's own
  `stg_orders` documents 2 of its 4 columns.

  Resolution refuses rather than guesses. It falls back to `["*"]` for an
  unqualified star over a join (whose columns come from every joined source), a
  set operation or recursive CTE, a source that is not a CTE, a subquery source,
  a chain that bottoms out in another unknown, a circular reference, and anything
  combined with `EXCEPT`. A merely plausible column list is worse than admitting
  ignorance: it gets compared against another plausible list and yields a silent
  "safe".

## [0.7.0] - 2026-09-01

### Fixed
- **A model dbt-plan never examined no longer reports as safe.** Two paths
  computed a warning and then discarded it. `skipped_models` — a model in the
  compiled diff but absent from the manifest — was dropped twice over: the text
  and markdown formatters returned "no model changes detected" before reaching
  the warning block, and `_exit_code_for` never consulted it. Through 0.6.0, a
  model that dropped a column reported clean and exited 0 whenever the manifest
  did not contain it, which a stale manifest or a wrong `--manifest` path is
  enough to cause. This is a false all-clear, the one verdict this tool exists
  to prevent.
- An unreadable `manifest.json` is no longer exit 0 when nothing changed. The
  path with a diff already exited 2; the two now agree. "I could not read your
  project metadata" is not evidence of safety.

### Added
- **Incomplete-compile detection, for the dbt Fusion engine.** dbt Core aborts a
  compile on the first failure, so `target/compiled/` was effectively
  all-or-nothing. Fusion keeps compiling the rest of the DAG after a node fails,
  which makes a partial target directory an ordinary outcome. A model missing
  from *both* compiled directories produces no diff entry at all, so it was
  silently never examined — and with nothing else changed, dbt-plan printed
  "no model changes detected" and exited 0. It now cross-checks the manifest
  against the compiled directory and reports what did not compile, naming the
  compile rather than implying a deletion.
- `uncompiled_models` in the JSON output. Additive; the four existing top-level
  keys are unchanged.
- The guidance `dbt-plan agent-setup` writes now separates the three things an
  exit code of 2 can mean — columns unreadable, manifest stale, compile
  incomplete — because each needs a different response, and names the newest way
  to silence the check: adding an uncompiled model to `ignore_models`, which
  turns the check green while leaving the one unexamined model unexamined.

### Changed
- Verified against the dbt Fusion engine `2.0.0-preview.218`: the compiled
  layout matches dbt Core, the manifest is schema v12 with only additive
  Fusion-specific fields, ephemeral models are written to `compiled/` as before,
  and the `<model>.macro_spans.json` sidecars Fusion writes beside each `.sql`
  are ignored. No code change was needed for compatibility itself.
- Exit codes: a skipped or uncompiled model now yields `warning_exit_code`
  (default 2) where it previously yielded 0. A destructive finding still
  outranks both and exits 1.

## [0.6.0] - 2026-08-31

### Added
- **`dbt-plan agent-setup`** writes dbt-plan guidance into a consuming project's
  `AGENTS.md`, creating the file or appending a marked section. It leads with
  what a coding agent is most likely to get wrong: adding a model to
  `ignore_models`, or downgrading `on_schema_change` from `sync_all_columns` to
  `ignore`, silences a real finding without making the change safe.
- **A GitHub Action.** `PresentJay/dbt-plan@v1` wraps install, compile-base,
  snapshot, compile-head, check and gate. Seven inputs, all defaulted; outputs
  `verdict`, `exit-code` and `report`. Inputs reach the shell through `env:`
  rather than being interpolated into `run:`, since the action runs beside
  pull-request-authored code compiling with credentials attached.
- `docs/llms.txt`, plus canonical and social meta tags on the landing page, so
  an agent asked about dbt-plan reads the scope boundaries instead of guessing.

### Changed
- **`dbt-plan ci-setup` now wires warehouse credentials.** The generated
  workflow had none, so it failed in CI the same way it fails locally. `dbt
  compile` runs Jinja and macros authored in the pull request, so secrets sit
  in a job-level `env:` instead of being interpolated into `run:`,
  `pull_request_target` is forbidden in a header comment, `permissions` drops
  from `pull-requests: write` to `contents: read`, `persist-credentials` is
  off, and a Preflight step fails fast naming the fork case.
- The README leads with the output example rather than a feature table. The
  `What Works` table was a changelog with a version number in its heading, so
  it was guaranteed to go stale — and had, claiming v0.3.5 at v0.5.2.
- The release workflow triggers on `v*.*.*` rather than `v*`, so the action's
  moving `v1` tag cannot fire a PyPI publish.

### Fixed
- **"No warehouse connection needed" is gone from the README, the Korean
  README and the landing page.** dbt-plan never connects, but producing its
  input requires `dbt compile`, which does — and that sentence was the one
  users acted on before hitting an empty-password error. It shipped on the
  PyPI page, which is where most people meet this project.

## [0.5.2] - 2026-08-22

### Fixed
- **`dbt-plan run` could strand your uncommitted work in the stash.** The
  command stashes changes to compile a clean baseline, but `_do_snapshot`
  exits the process rather than returning, so any snapshot failure — the
  common one being "No compiled SQL found" — skipped the restore entirely.
  The work vanished from the tree, sat in the stash, and nothing said so.
  Restore now runs in a `finally`.
- A failed `git stash push` no longer continues. Previously the return code
  was ignored, so the baseline was compiled from the still-dirty tree — making
  it identical to the current state and reporting "no changes", a false safe —
  and the later restore popped a stash entry dbt-plan never created, which
  could be the user's own.
- A failed `git stash pop` is now reported with the recovery command instead
  of being discarded. The restore also verifies the entry it pushed is still
  on top before popping, so it can never consume an unrelated stash.

## [0.5.1] - 2026-08-22

### Changed
- The sdist now ships only the package source, READMEs, CHANGELOG, LICENSE
  and SECURITY.md (320 KB -> 36 KB). Previously hatchling's default swept the
  entire working tree in, including `docs/` and `tests/`. An sdist is
  published permanently and mirrored worldwide, so its contents should be a
  deliberate list. Tests, docs and examples remain in the git repository.

### Added
- Packaging tests that assert the sdist declares an explicit include list and
  contains no `docs/`, `tests/`, `examples/` or `.github/` entries, while
  still carrying everything needed to build (`pyproject.toml`, README,
  LICENSE, source, `py.typed`)
- Python 3.14 added to the packaging classifier test

## [0.5.0] - 2026-08-22

### Added
- `--acknowledge` / `DBT_PLAN_ACKNOWLEDGE` / `acknowledge_models`: an escape
  hatch for an intentional destructive change. The model is still reported in
  full and marked `[ACKNOWLEDGED]`; it just stops driving the exit code.
  Models must be named individually — there is deliberately no blanket
  "acknowledge all", which would let unrelated destructive changes ride along
  behind one reviewer's approval.
- `acknowledged` field per model and in the summary of `--format json`

### Changed
- README: replaced the "Future Improvements" table. INFORMATION_SCHEMA
  querying and column type detection both require a warehouse connection,
  which contradicts the tool's stated scope, so they are now listed under
  "Deliberately Not Planned" with the reasoning.

## [0.4.1] - 2026-08-22

### Fixed
- Raised the `sqlglot` floor to `>=28.0.0`. On sqlglot < 28,
  `SELECT * EXCEPT(col)` was extracted as plain `*`, so a dropped column
  produced no diff and the model was reported SAFE — a false safe. The
  declared floor of `>=26.0.0` allowed that combination to be installed.

### Added
- Python 3.14 support (classifier + CI matrix)
- CI job that runs the suite against the declared minimum dependency
  versions, so the floor cannot silently regress

### Changed
- Corrected stale test/coverage counts in both READMEs (1141 tests, 98%)

## [0.4.0] - 2026-08-21

### Changed
- All examples, fixtures, and tests now use a self-contained bookstore demo
  domain (`stg_orders`, `int_order_enriched`, `fct_orders`, `dim_customers`, ...)
- Repository moved to `PresentJay/dbt-plan`; docs at
  https://presentjay.github.io/dbt-plan

### Note
- Releases 0.2.0–0.3.5 were removed from PyPI. Install 0.4.0 or later.

## [0.3.5] - 2026-04-11

### Added
- Real-world dbt SQL test fixtures (window functions, CTE chains, UNION ALL)
- 216 tests total, 93% coverage

### Fixed
- mypy strict type annotations — 0 errors (deque[str], dict[str, Any])
- Release workflow: version-tag consistency check + test gate before publish

## [0.3.4] - 2026-04-11

### Fixed
- `dbt-plan run` no longer crashes when git is not installed (graceful error with fallback instructions)
- `dbt-plan run` detects non-git directories and shows manual workflow alternative
- `--select` with no matching changed models now warns on stderr

### Changed
- README feature table updated to v0.3.3 with all current features
- 211 tests, 93% coverage

## [0.3.3] - 2026-04-10

### Fixed
- **Duplicate column names no longer produce FALSE SAFE**: columns with duplicates (e.g., from JOINs) now return REVIEW REQUIRED instead of potentially wrong SAFE

### Changed
- Landing page: added "Safe by design" and "200+ tests" feature cards
- Test coverage: 206 tests, 93% overall, 6/8 modules at 100%

## [0.3.2] - 2026-04-10

### Changed
- PyPI classifier: `Alpha` → `Beta` (reflecting production readiness)
- Added License, Python version classifiers for PyPI discoverability
- Documentation URL added to PyPI metadata

### Fixed
- README feature table version v0.2.0 → v0.3.1
- CONTRIBUTING.md stale version reference and Good First Issues
- CHANGELOG entries moved from Unreleased to proper version sections
- CI now enforces coverage threshold (`--cov` flag)

### Added
- `SECURITY.md` with vulnerability reporting policy
- CI concurrency groups (cancel duplicate runs)
- 200 tests total, config.py at 100% coverage

## [0.3.1] - 2026-04-08

### Added
- **`compile_command` config**: customizable compile command via CLI flag, env var, or `.dbt-plan.yml`
  - Supports `uv run dbt compile`, `poetry run dbt compile`, custom scripts
  - Priority: CLI flag > env var > config file > default (`dbt compile`)
- **Landing page updates**: All Commands table, Configuration section, CI integration steps

## [0.3.0] - 2026-04-08

### Added
- **Cascade impact analysis**: detect downstream broken column references and build failures
  - `BROKEN_REF`: downstream SQL references a dropped column (word-boundary matching)
  - `BUILD_FAILURE`: downstream incremental with `on_schema_change=fail`
  - Table/view downstream models checked for broken column refs (SQL will fail even though DDL is safe)
  - Removed models trigger cascade analysis (all base columns treated as removed)
  - `incremental+ignore` correctly skips cascade (no physical schema change)
  - Safety escalation: cascade risks affect exit code (broken_ref → DESTRUCTIVE)
  - Cascade risk count in summary line and JSON output
  - Shown in all output formats (text, github, json)
- **Config change detection**: detect materialization and `on_schema_change` policy changes
  - `MATERIALIZATION CHANGED: table -> incremental` shown as WARNING
  - `on_schema_change CHANGED: ignore -> sync_all_columns` shown as WARNING
  - Helps catch dangerous policy transitions (e.g., accumulated schema drift)
- **`dbt-plan run`**: one-command check (compile baseline → compile current → check)
  - Stashes uncommitted changes, compiles baseline, restores, compiles current, runs check
  - Requires dbt to be installed (convenience wrapper, not a core dependency)
- **`dbt-plan ci-setup`**: generates GitHub Actions workflow for dbt-plan CI
  - Creates `.github/workflows/dbt-plan.yml` with snapshot → check → gate pipeline
- **Landing page**: `docs/index.html` for GitHub Pages

### Fixed
- **Exit code for WARNING predictions**: `BUILD FAILURE`, `STALE COLUMNS`, and other WARNING-level predictions now correctly return `warning_exit_code` (default 2) instead of 0
- **Disabled models excluded**: models with `enabled: false` are no longer indexed, preventing false `MODEL REMOVED` warnings
- Exit code bounds validation: `warning_exit_code` now requires 0-255 range
- Graceful handling of unreadable downstream SQL files during cascade analysis
- `--format text` correctly overrides config `format: github`
- `_do_init` exit code consistency (1 → 2)
- Unknown `on_schema_change` shows operation name in output

## [0.2.0] - 2026-04-06

### Added
- **Config system**: `.dbt-plan.yml` + 7 environment variables (`DBT_PLAN_*`)
- **New commands**: `dbt-plan init` (generates config + updates .gitignore), `dbt-plan stats` (project analysis)
- **New flags**: `--format json`, `--select` / `-s`, `--verbose` / `-v`, `--no-color`, `--dialect`
- **Manifest column fallback**: resolves SELECT * models using dbt column definitions
- **Package model filtering**: auto-excludes dbt package models
- **Multi-dialect support**: snowflake, bigquery, postgres, mysql, duckdb, trino
- **CI workflow template**: `examples/ci-workflow/dbt-plan.yml` with PR comment posting
- **CI summary line**: grepable `dbt-plan: N checked, X safe, Y warning, Z destructive`
- **ANSI color output**: red/yellow/green safety labels (auto-disabled when piped)
- **PyPI publishing**: `pip install dbt-plan`

### Fixed
- Qualified star (`SELECT t.*`) correctly returns `["*"]`
- Removed ephemeral models return SAFE (no physical object)
- Snapshot materialization handled explicitly (WARNING)
- Column reordering detected for `sync_all_columns`
- Stale column warnings for `append_new_columns`
- Unaliased expression ambiguity detection
- Flat compiled dir layout support
- Multi-project dir safety (ValueError on ambiguity)
- Actionable error messages
- Exit code 0 for no-args help

### Performance
- O(1) node index, streaming manifest, SQL caching, lazy imports
- Memoized batch downstream BFS, file-size fast path

## [0.1.0] - 2026-04-03

### Added
- `dbt-plan check` command: diff compiled SQL and predict DDL impact
- `dbt-plan snapshot` command: save baseline compiled state + manifest
- SQLGlot-based column extraction (Snowflake dialect)
- DDL prediction rules for all materialization x on_schema_change combinations
- Downstream impact discovery via manifest child_map (BFS with cycle protection)
- Text and GitHub markdown output formats
- Exit codes: 0 (safe), 1 (destructive), 2 (parse error/warning)
- Parse failure safety: never returns SAFE when columns cannot be extracted
- SELECT * detection: returns WARNING instead of false predictions
- Removed model detection: DESTRUCTIVE regardless of materialization
- Base manifest fallback: finds removed models in snapshot manifest
