# Your first contribution to dbt-plan

Start with a small task whose behavior is already agreed. The tasks below use
committed SQL and manifests: **no warehouse account or credentials are needed**.
You can contribute documentation, SQL examples, or a small Bash/Python fix.

Read [CONTRIBUTING](../CONTRIBUTING.md) for setup and review rules, and
[CLAUDE.md](../CLAUDE.md) before changing production code. When analysis cannot
determine safety, it must report uncertainty for review; never turn a parse
failure into an all-clear.

## Choose one task

Choose an [open issue labelled good first issue](https://github.com/PresentJay/dbt-plan/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22)
with a clear expected result and a check you can run locally. Read the assignee,
recent comments and linked work. Search the [open PR list](https://github.com/PresentJay/dbt-plan/pulls?q=is%3Apr+is%3Aopen)
for the issue number and model or test name. Draft PRs can cover an issue that
still has no assignee.

## Reproduce, then open a draft

1. Fork the repository, clone your fork and branch from current upstream `main`.
2. Install the needed dependencies and run the issue's reproduction. For a SQL
   fixture or sample report, start with `uv sync --extra test`. See
   [development setup](../CONTRIBUTING.md#development-setup) for the full suite.
3. For a bug, write the failing test first. For a working SQL pattern, write the
   regression assertion first, then its fixture. Documentation work should be
   checked by running its examples and previewing links.
4. Open a draft PR directly with what changed, the command results and any
   questions. Use `Fixes #<number>` when the change closes an issue. Run the
   focused checks, then `make test` and `make lint` before requesting review.
   Include any local skips and their reasons.

A maintainer aims to acknowledge a question within **two business days**; this is
a capacity goal, not a guaranteed response time. You can continue preparing your
pull request while waiting for a reply.

Earlier valid work takes priority when PRs overlap. Correctness still decides
what can merge: if a later patch is selected, the review should explain the
specific gap in the earlier one and credit useful work from both contributors.

AI assistance is allowed under the
[run it and understand it rule](../CONTRIBUTING.md#using-an-ai-assistant).
You should be able to explain the result and its safety limits.

## Try a local report first

After `uv sync --extra test`, run this from the repository root:

```bash
uv run --no-sync dbt-plan check \
  --base-dir "$PWD/examples/sample-project/base" \
  --project-dir "$PWD/examples/sample-project/current" \
  --format json
```

This uses checked-in compiled artifacts. It does not compile a project or connect
to a warehouse. At `f15827b`, it checks four changed models, reports three safe and
one destructive, and records one cascade risk. `int_order_enriched` drops
`shipping_info` and `billing_info`. **Exit code 1 is the expected destructive
finding**, not a setup failure. The JSON is useful even though the exit is nonzero.

This is a contributor demo from `main`, not a live warehouse test or a promise
that an older PyPI release has the same behavior. See the
[exit-code contract](exit-codes.md) for the release boundary. The optional
`dbt-plan run` workflow invokes a compile command and has different setup needs.

## Check your PR's CI

The repository bot keeps one status comment with the tested commit, approval
waits and failed-job links. Comment `/ci` to refresh it. Use `/ci retry` for a
transient failure after a run has executed; fix code failures and push a commit.
An external commit may wait for a maintainer's execution approval. That wait is
recorded before the tests run. Look up the run for your latest commit in the
[CI workflow runs](https://github.com/PresentJay/dbt-plan/actions/workflows/ci.yml).

See [CI commands and limits](../CONTRIBUTING.md#checking-ci-on-your-pull-request).
Maintainers review the exact change and required CI before merging. Stars,
promotional posts and recruiting other contributors are never conditions of
getting help or having a contribution accepted.
