"""CLI entry point for dbt-plan — static analysis tool for dbt DDL risk warnings."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from dbt_plan.config import ConfigError
from dbt_plan.formatter import CheckResult, format_github, format_json, format_text
from dbt_plan.snapshot_layout import SnapshotLayoutError, manifest_path_root

ERROR_EXIT_CODE = 3


class _TableResolver(NamedTuple):
    by_relation: Callable[[str], list[str] | None]
    by_model: Callable[[str], list[str] | None]

    def __call__(self, relation: str) -> list[str] | None:
        return self.by_relation(relation)


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.print_usage(sys.stderr)
        self.exit(ERROR_EXIT_CODE, f"{self.prog}: error: {message}\n")


def _read_diff_sql(cached: str | None, path: Path | None) -> str | None:
    """An undecodable model is reviewable uncertainty, not a process failure."""
    if cached is not None or path is None:
        return cached
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return None


def _compiled_evidence_path(path: Path | None, project_dir: Path) -> str | None:
    """Expose only a portable compiled location within the actual project root."""
    if path is None:
        return None
    try:
        return path.resolve().relative_to(project_dir.resolve()).as_posix()
    except (ValueError, OSError, RuntimeError):
        # External baselines and unresolvable paths have no project-relative
        # location. Withhold it rather than fabricate a source or leak a host path.
        return None


def _configure_output_streams() -> None:
    """Write CLI output as UTF-8 even when Windows defaults to a legacy code page.

    The GitHub formatter intentionally emits Unicode status icons and argparse's
    help includes arrows. Leaving the streams at cp1252 makes either path crash
    before the command can report its result.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def _flush_stdout() -> None:
    try:
        sys.stdout.flush()
    except OSError as exc:
        import os

        # Python flushes buffered streams again at shutdown and can replace exit 3.
        with open(os.devnull, "w", encoding="utf-8") as sink:
            os.dup2(sink.fileno(), sys.stdout.fileno())
        raise OSError(f"could not write standard output: {exc}") from exc


class CompiledLayout(NamedTuple):
    """Where this project's compiled SQL is, and which of it is models."""

    root: Path  # target/compiled/<project>/
    model_dirs: tuple[str, ...]  # its `model-paths`, as written on disk


def _manifest_layout(target_dir: Path) -> tuple[str | None, tuple[str, ...]]:
    """The project that produced this target/, and the directories its models live in.

    `model-paths` is configurable in `dbt_project.yml` and is not always `models`;
    a project that renames it used to get "No compiled SQL found", and one that
    lists several had every model outside `models/` silently skipped. Neither needs
    `dbt_project.yml` parsed -- every model node records where it was declared:

        "original_file_path": "transformations/stg_orders.sql"

    The project name is the same field `build_node_index` uses to keep package
    models out of the index. The two sides of dbt-plan should agree on which
    project is yours.
    """
    manifest_path = target_dir / "manifest.json"
    try:
        with manifest_path.open("r", encoding="utf-8") as f:
            manifest = json.load(f)
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None, ()
    return _manifest_layout_data(manifest_path, manifest)


def _manifest_layout_data(
    manifest_path: Path, manifest: object
) -> tuple[str | None, tuple[str, ...]]:
    if (
        not isinstance(manifest, dict)
        or not isinstance(manifest.get("nodes", {}), dict)
        or not isinstance(manifest.get("metadata", {}), dict)
        or any(not isinstance(node, dict) for node in manifest.get("nodes", {}).values())
    ):
        raise ValueError(
            f"Invalid manifest layout metadata in {manifest_path}. "
            "Run 'dbt compile' and 'dbt-plan snapshot' again."
        )
    metadata = manifest.get("metadata") or {}
    name = metadata.get("project_name")
    project = name if isinstance(name, str) and name else None

    model_dirs: dict[str, None] = {}
    for node_id, node in (manifest.get("nodes") or {}).items():
        if not node_id.startswith("model."):
            continue
        if project and node_id.split(".")[1] != project:
            continue  # a package's models are compiled elsewhere and are not ours
        declared = node.get("original_file_path")
        if isinstance(declared, str) and declared:
            model_dirs[manifest_path_root(declared)] = None
    return project, tuple(model_dirs)


# Compiled-file age fallback allows for coarse filesystem timestamps. Source
# mtimes use nanosecond ordering without a blind tolerance window; source content
# and matching invocation evidence provide stronger checks where available.
_STALE_TOLERANCE_SECONDS = 1.0


def _stale_sources(
    project_dir: Path,
    manifest_path: Path,
    source_dirs: Sequence[str],
    limit: int = 5,
    *,
    excluded_paths: set[str] | None = None,
) -> list[str]:
    """Source files modified after the manifest that claims to describe them.

    dbt-plan reads `target/`, and nothing in `target/` says whether it is current.
    When `dbt compile` fails, the compiled SQL is whatever was there before, the
    diff comes out empty, and an empty diff reads as "nothing changed" -- so a
    dropped column can be reported as a clean run.

    A source newer than the manifest is the signal that costs nothing to check.
    It is a heuristic in one direction only: a `git checkout` moves mtimes without
    changing content, which reports a stale target that really is stale. A file
    deleted since the compile is not caught, because a deletion leaves no mtime.

    Returns at most `limit` paths, relative to the project; naming a couple is
    enough to point somebody at the compile.
    """
    try:
        cutoff = manifest_path.stat().st_mtime_ns
    except OSError:
        return []

    newer: list[str] = []
    candidates = [project_dir / name for name in source_dirs]
    candidates.append(project_dir / "dbt_project.yml")
    for root in candidates:
        if root.is_file():
            paths: Iterable[Path] = [root]
        elif root.is_dir():
            paths = (p for p in root.rglob("*") if p.is_file() and not p.is_symlink())
        else:
            continue
        for path in paths:
            relative = path.relative_to(project_dir).as_posix()
            if excluded_paths and relative in excluded_paths:
                continue  # Excluded models must not consume the diagnostic limit.
            try:
                if path.stat().st_mtime_ns > cutoff:
                    # Forward slashes on every platform: this is read next to the
                    # manifest's own `original_file_path`, which is always posix.
                    newer.append(relative)
            except OSError:
                continue
            if len(newer) >= limit:
                return sorted(newer)
    return sorted(newer)


def _compilation_results(manifest_path: Path, manifest: dict, target_dir: Path) -> dict | None:
    """Execution evidence is useful only for the manifest's own invocation."""
    invocation = (manifest.get("metadata") or {}).get("invocation_id")
    if not invocation:
        return None
    # A manifest override may move just the manifest, leaving the matching
    # run results beside the compiled SQL in the target directory.
    directories = [manifest_path.parent]
    if target_dir != manifest_path.parent:
        directories.append(target_dir)
    for directory in directories:
        try:
            report = json.loads((directory / "run_results.json").read_text(encoding="utf-8"))
            if (report.get("metadata") or {}).get("invocation_id") == invocation:
                return {r.get("unique_id"): r.get("status") for r in report.get("results", [])}
        except (OSError, ValueError, AttributeError, TypeError):
            continue
    return None


def _compiled_input_evidence(node_id, raw, path, invocation, results) -> bool | None:
    """Validate SQL against compilation artifacts, if they carry evidence."""
    compiled_code = raw.get("compiled_code")
    if raw.get("compiled") is False:
        return False
    try:
        if isinstance(compiled_code, str) and compiled_code != _read_diff_sql(None, path):
            return False  # Success cannot validate a replaced/orphaned file.
    except OSError:
        return False
    if results is not None:
        if (raw.get("config") or {}).get("materialized") == "ephemeral":
            # Ephemeral nodes never appear in execution results.
            return bool(raw.get("compiled")) and isinstance(compiled_code, str)
        return results.get(node_id) in ("success", "pass")
    if isinstance(compiled_code, str):
        return True
    if invocation and isinstance(raw.get("raw_code"), str):
        return False  # Modern parsed-only nodes lack compilation evidence.
    return None


def _compiled_input_is_current(node_id, raw, path, manifest_path, invocation, results):
    """Use file age only as a fallback for current model and test inputs."""
    evidence = _compiled_input_evidence(node_id, raw, path, invocation, results)
    if evidence is not None:
        return evidence
    try:
        return path.stat().st_mtime + _STALE_TOLERANCE_SECONDS >= manifest_path.stat().st_mtime
    except OSError:
        return False


def _mismatched_baseline_models(
    manifest: dict,
    model_id_index: dict,
    compiled_paths: dict[str, Path],
    results: dict | None = None,
) -> list[str]:
    """Find existing baseline SQL files contradicted by compilation evidence."""
    invocation = (manifest.get("metadata") or {}).get("invocation_id")
    stale = []
    for node_id, node in model_id_index.items():
        path = compiled_paths.get(node.name)
        if path is None or not node_id.startswith("model."):
            continue
        raw = manifest["nodes"][node_id]
        if (
            raw.get("language") != "python"
            and _compiled_input_evidence(node_id, raw, path, invocation, results) is False
        ):
            stale.append(node.name)
    return sorted(stale)


def _provenance_problems(
    project_dir,
    manifest_path,
    manifest,
    base_manifest,
    node_index,
    compiled_paths,
    relevant_names,
    results,
):
    """Refuse incomplete/currently invalid inputs using local manifest evidence."""
    from dbt_plan.manifest import snapshot_source_is_current

    problems = []
    root = project_dir.resolve()
    invocation = (manifest.get("metadata") or {}).get("invocation_id")
    complete_compile = results is not None and all(
        results.get(node.node_id) in ("success", "pass")
        for node in node_index.values()
        if node.materialization not in ("snapshot", "ephemeral")
    )
    has_sources = (project_dir / "dbt_project.yml").is_file() or any(
        (project_dir / name).is_dir() for name in manifest.get("source_dirs", ())
    )
    for source in (manifest, base_manifest) if has_sources else ():
        for field in ("source_files", "source_macros", "source_snapshots"):
            for filename, expected in source.get(field, {}).items():
                if source is base_manifest and complete_compile:
                    continue
                path = project_dir / filename
                # Only project-local source files, never package paths or escapes.
                if not path.resolve().is_relative_to(root):
                    continue
                try:
                    # dbt records the source with its original line endings.
                    with path.open("r", encoding="utf-8", newline="") as stream:
                        content = stream.read()
                except (OSError, UnicodeError):
                    problems.append(filename)
                    continue
                # Old baseline content is supposed to differ. It only tells us
                # which deleted directories must remain visible after recompile.
                if source is base_manifest:
                    current_known = filename in manifest.get(field, {})
                    if not current_known and not complete_compile:
                        problems.append(filename)
                    continue
                if field == "source_snapshots":
                    prefix = "snapshot."
                    if project := (manifest.get("metadata") or {}).get("project_name"):
                        prefix += f"{project}."
                    nodes = [
                        node
                        for nid, node in manifest.get("nodes", {}).items()
                        if nid.startswith(prefix) and node.get("original_file_path") == filename
                    ]
                    matches = snapshot_source_is_current(content, expected, nodes)
                elif field == "source_files":
                    matches = content.strip() == expected.strip()
                else:
                    matches = all(block in content for block in expected)
                if not matches:
                    problems.append(filename)
    for name, node in node_index.items():
        if name not in relevant_names:
            continue
        raw = manifest.get("nodes", {}).get(node.node_id, {})
        if raw.get("language") == "python" or node.materialization == "snapshot":
            continue
        path = compiled_paths.get(name)
        if path is None:
            continue
        if not _compiled_input_is_current(
            node.node_id, raw, path, manifest_path, invocation, results
        ):
            problems.append(raw.get("original_file_path") or f"compiled model {name}")
    return problems


def _has_exclusive_root_sql(layout: CompiledLayout, flat_root: Path, manifest: dict) -> bool:
    """Only a scan of the manifest-named root finds its declared model SQL."""
    from dbt_plan.diff import iter_model_sql
    from dbt_plan.manifest import build_model_id_index

    declared_sql: set[str] = set()
    for node_id, model in build_model_id_index(manifest).items():
        node = manifest["nodes"][node_id]
        if node.get("language") not in (None, "sql") or model.materialization == "snapshot":
            continue
        declared = node.get("original_file_path")
        if isinstance(declared, str) and declared:
            path = PurePosixPath(declared.replace("\\", "/"))
            if path.suffix.lower() == ".sql":
                declared_sql.add(path.as_posix())

    def has_declared_sql(root: Path) -> bool:
        return any(
            sql.relative_to(root).as_posix() in declared_sql
            for sql in iter_model_sql(root, layout.model_dirs)
        )

    return bool(declared_sql) and has_declared_sql(layout.root) and not has_declared_sql(flat_root)


def _find_compiled_dir(
    target_dir: Path, *, manifest_path: Path | None = None
) -> CompiledLayout | None:
    """The directory dbt compiled this project into, and its model subdirectories.

    Supports two dbt layouts:
    1. target/compiled/{project_name}/  (standard)
    2. target/compiled/            (flat, some dbt versions/configs)

    Returns the project root rather than the model directory, because `model-paths`
    can name several and can be renamed. What is under it is grouped by the path
    each node was declared in, so the caller filters with `iter_model_sql`.

    dbt compiles every installed package into its own directory here, so a project
    depending on a package that ships models has several. The root project is
    identified from the manifest; only a genuinely undecidable case raises.
    A manifest override changes the lookup metadata, while compiled SQL stays
    under target_dir.
    """
    compiled = target_dir / "compiled"
    manifest_path = manifest_path or target_dir / "manifest.json"
    raw = {}
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        project = (raw.get("metadata") or {}).get("project_name")
        resources = [
            node
            for nid, node in raw.get("nodes", {}).items()
            if nid.startswith(("model.", "snapshot."))
            and (not project or nid.split(".")[1] == project)
            and (node.get("config") or {}).get("enabled", True)
        ]
        if resources and all(
            node.get("resource_type") == "snapshot" or node.get("language") == "python"
            for node in resources
        ):
            # These resources are compared through the manifest, not SQL.
            return CompiledLayout(
                compiled if compiled.is_dir() else target_dir,
                ("__dbt_plan_manifest_only__",),
            )
    except (OSError, ValueError, AttributeError):
        pass
    if not compiled.exists():
        return None

    root_project, model_dirs = _manifest_layout_data(manifest_path, raw)
    # An unreadable manifest, or one with no models: fall back to dbt's default
    # rather than scanning nothing.
    model_dirs = model_dirs or ("models",)

    flat = any((compiled / name).is_dir() for name in model_dirs)
    if flat and not root_project:
        return CompiledLayout(compiled, model_dirs)

    candidates = [
        d
        for d in sorted(compiled.iterdir())
        if d.is_dir() and any((d / name).is_dir() for name in model_dirs)
    ]
    if flat:
        # A package named after a model directory can look like a flat root.
        # Keep flat precedence unless only the named root has declared model SQL.
        named_root = next(
            (candidate for candidate in candidates if candidate.name == root_project), None
        )
        if named_root is not None:
            layout = CompiledLayout(named_root, model_dirs)
            if _has_exclusive_root_sql(layout, compiled, raw):
                return layout
        return CompiledLayout(compiled, model_dirs)

    if not candidates:
        return None
    if len(candidates) > 1:
        # A package that ships models, almost always. The manifest names the
        # project that owns this target directory; anything else here is a
        # dependency and is not ours to check.
        for candidate in candidates:
            if candidate.name == root_project:
                return CompiledLayout(candidate, model_dirs)

        project_names = [c.name for c in candidates]
        # Deliberately does not suggest --project-dir: these directories are
        # inside that project's target/, so passing it changes nothing.
        raise ValueError(
            f"Multiple dbt projects found in {compiled}: {project_names}. "
            f"Could not tell which is yours: {manifest_path} "
            + (
                f"names project '{root_project}', which is not among them."
                if root_project
                else "is missing or unreadable. Run 'dbt compile' to regenerate it."
            )
        )
    return CompiledLayout(candidates[0], model_dirs)


def _do_snapshot(args: argparse.Namespace) -> None:
    """Save current compiled state as baseline (compiled SQL + manifest)."""
    from dbt_plan.diff import iter_model_sql
    from dbt_plan.manifest import build_model_id_index, normalize_manifest_paths
    from dbt_plan.snapshot_layout import (
        LAYOUT_VERSION,
        MisplacedSnapshotSQLError,
        discard_staged_model_leftovers,
        read_snapshot_layout,
    )
    from dbt_plan.snapshot_store import staged_snapshot

    project_dir = Path(args.project_dir)
    target_dir = project_dir / args.target_dir
    base_dir = project_dir / ".dbt-plan" / "base"

    try:
        found = _find_compiled_dir(target_dir)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(ERROR_EXIT_CODE)
    compiled_dir = found[0] if found else None
    if compiled_dir is None:
        print(
            f"Error: No compiled SQL found in {target_dir}. "
            "Run 'dbt compile' first to generate compiled SQL there.",
            file=sys.stderr,
        )
        sys.exit(ERROR_EXIT_CODE)

    import subprocess
    from datetime import datetime, timezone

    from dbt_plan import __version__

    revision = None
    try:
        git = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=project_dir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if git.returncode == 0:
            revision = git.stdout.strip()
    except OSError:
        pass
    try:
        with staged_snapshot(project_dir, base_dir) as stage:
            # Preserve symlinks rather than copying their targets outside the project.
            compiled_dest = stage / "compiled"
            if found and found.model_dirs == ("__dbt_plan_manifest_only__",):
                compiled_dest.mkdir()
            else:
                shutil.copytree(compiled_dir, compiled_dest, symlinks=True)

            manifest_src = target_dir / "manifest.json"
            if manifest_src.exists():
                shutil.copy2(manifest_src, stage / "manifest.json")
            else:
                raise ValueError(f"manifest.json not found in {target_dir}")
            # New snapshots must be readable. Legacy missing/corrupt manifests
            # remain reviewable by check, but must not replace a valid baseline.
            try:
                manifest = json.loads((stage / "manifest.json").read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise ValueError(f"Cannot read compiled input manifest.json: {exc}") from exc
            (stage / "provenance.json").write_text(
                json.dumps(
                    {
                        "revision": revision,
                        "created_at": datetime.now(timezone.utc).isoformat(),
                        "dbt_plan_version": __version__,
                        "layout_version": LAYOUT_VERSION,
                    }
                ),
                encoding="utf-8",
            )
            _, staged_model_dirs = _manifest_layout(stage)
            normalize_manifest_paths(manifest)
            models = build_model_id_index(manifest)
            try:
                layout = read_snapshot_layout(stage, found.model_dirs, staged_model_dirs)
            except MisplacedSnapshotSQLError as e:
                if not discard_staged_model_leftovers(compiled_dest, e, manifest, models):
                    raise
                layout = read_snapshot_layout(stage, found.model_dirs, staged_model_dirs)
            stale = _mismatched_baseline_models(
                manifest,
                models,
                {f.stem: f for f in iter_model_sql(layout.root, layout.model_dirs)},
                _compilation_results(manifest_src, manifest, target_dir),
            )
            if stale:
                raise ValueError(
                    f"compiled SQL does not match the manifest for: {', '.join(stale)}"
                )
    except ValueError as e:
        problem = e.problem if isinstance(e, SnapshotLayoutError) else str(e)
        print(
            f"Error: Cannot create snapshot from compiled input: {problem}. "
            "Run 'dbt compile' for the intended revision to regenerate the input, "
            "then run 'dbt-plan snapshot'.",
            file=sys.stderr,
        )
        if isinstance(e, MisplacedSnapshotSQLError):
            print(
                "  If misplaced SQL remains, compile into a fresh target directory.",
                file=sys.stderr,
            )
        sys.exit(ERROR_EXIT_CODE)
    print(f"Snapshot saved to {base_dir}", file=sys.stderr)


_SAMPLE_CONFIG = """\
# dbt-plan configuration
# Place this file in your dbt project root as .dbt-plan.yml
# All settings can also be set via environment variables (DBT_PLAN_*)

# Models to skip during check (e.g., known-safe scratch models)
# ignore_models: [scratch_model, staging_temp]

# Models whose destructive change has been reviewed and accepted.
# Unlike ignore_models these are still reported in full -- they just stop
# failing the build. Name each model; there is deliberately no "all".
# acknowledge_models: [int_order_enriched]

# Exit code when warnings occur (default: 2, set to 0 to treat as pass)
# warning_exit_code: 2

# Output format: text, github, json (default: text)
# format: text

# Cascade impacts printed per model in text/github output (default: 10).
# 0 means no limit; --format json always carries all of them.
# max_cascade_lines: 10

# SQL dialect for parsing. Left unset, dbt-plan reads the adapter that produced
# your manifest, so this is only needed to override that.
# Supports any sqlglot dialect: snowflake, bigquery, postgres, mysql, etc.
# dialect: snowflake

# Disable colored terminal output (default: false)
# no_color: false

# Include models from dbt packages in analysis (default: false)
# By default, only models from the root project are checked

# Command to compile dbt project (default: dbt compile)
# Use this if you run dbt through a wrapper like uv, poetry, or a custom script
# compile_command: uv run dbt compile
"""


SNAPSHOT_DIR = ".dbt-plan/"


def _gitignore_snapshots(project_dir: Path) -> None:
    """Add the snapshot directory to `.gitignore`, for `dbt-plan init`.

    Deliberately not called from `snapshot`. `dbt-plan run` snapshots with the
    user's tree stashed, so writing to `.gitignore` there makes `.gitignore` the
    file the pop cannot restore -- the same failure one level along. `run` keeps
    the snapshot out of the stash instead; see `_STASH_PATHSPEC`.
    """
    gitignore = project_dir / ".gitignore"
    banner = "# dbt-plan snapshots (ephemeral, do not commit)"
    try:
        if gitignore.exists():
            content = gitignore.read_bytes()
            if SNAPSHOT_DIR.encode("ascii") in content:
                return
            newline = b"\r\n" if b"\r\n" in content else b"\n"
            with gitignore.open("ab") as f:
                if content and not content.endswith(b"\n"):
                    f.write(newline)
                f.write(f"\n{banner}\n{SNAPSHOT_DIR}\n".encode("ascii").replace(b"\n", newline))
            print(f"Added {SNAPSHOT_DIR} to .gitignore")
        else:
            gitignore.write_text(f"{banner}\n{SNAPSHOT_DIR}\n", encoding="utf-8")
            print(f"Created .gitignore with {SNAPSHOT_DIR}")
    except OSError as e:
        print(
            f"Warning: could not add {SNAPSHOT_DIR} to .gitignore ({e}).\n"
            "  Add it by hand -- otherwise git sees the snapshot as your change.",
            file=sys.stderr,
        )


def _do_init(args: argparse.Namespace) -> None:
    """Generate a sample .dbt-plan.yml config file."""
    project_dir = Path(args.project_dir)
    config_path = project_dir / ".dbt-plan.yml"

    try:
        if config_path.is_symlink():
            raise FileExistsError(config_path)
        with config_path.open("x", encoding="utf-8") as config_file:
            config_file.write(_SAMPLE_CONFIG)
    except FileExistsError:
        print(
            f"Config already exists: {config_path}\n"
            "Edit it directly, or delete it and re-run 'dbt-plan init'.",
            file=sys.stderr,
        )
        sys.exit(ERROR_EXIT_CODE)

    print(f"Created {config_path}")

    _gitignore_snapshots(project_dir)


def _model_sql_inputs(manifest, model_nodes, project_dir, target_dir, compiled_dir, model_dirs):
    """Identify unique SQL models and their files, separately from a file scan.

    Artifact-relative nodes may be dbt show queries or authored models sharing
    the artifact directory. Without authored configuration we cannot decide;
    report them as unclassified instead of calling them regular models. Older
    manifests without original_file_path retain unambiguous stem lookup.
    """
    from dbt_plan.diff import iter_model_sql
    from dbt_plan.manifest import model_key

    files = list(iter_model_sql(compiled_dir, model_dirs)) if compiled_dir else []
    by_relative = {path.relative_to(compiled_dir).as_posix(): path for path in files}
    by_stem: dict[str, list[Path]] = {}
    for path in files:
        by_stem.setdefault(path.stem, []).append(path)
    sql_nodes = {}
    paths = {}
    manifest_only = []
    unclassified = []
    for node_id, node in model_nodes.items():
        raw = manifest["nodes"][node_id]
        language = raw.get("language")
        declared = raw.get("original_file_path")
        if language == "python" or node.materialization == "snapshot":
            manifest_only.append(node_id)
            continue
        if language not in (None, "sql"):
            unclassified.append(node_id)
            continue
        if isinstance(declared, str) and declared:
            manifest_path_root(declared)  # Reject escaping paths before joining.
            if Path(declared).suffix == ".py":
                manifest_only.append(node_id)
                continue
            if Path(declared).suffix.lower() != ".sql" or (
                project_dir / declared
            ).resolve().is_relative_to(target_dir.resolve()):
                unclassified.append(node_id)
                continue
            path = by_relative.get(Path(declared).as_posix())
        else:
            matches = {
                path
                for alias in {node.name, model_key(node_id)}
                for path in by_stem.get(alias, [])
            }
            path = next(iter(matches)) if len(matches) == 1 else None
        sql_nodes[node_id] = node
        if path is not None:
            paths[node_id] = path
    return sql_nodes, paths, manifest_only, sorted(unclassified)


def _do_stats(args: argparse.Namespace) -> None:
    """Show project analysis: materializations, schema change settings, SELECT * usage."""
    from collections import Counter

    from dbt_plan.columns import extract_columns
    from dbt_plan.config import Config
    from dbt_plan.diff import iter_model_sql
    from dbt_plan.manifest import build_model_id_index, build_node_index, load_manifest
    from dbt_plan.predictor import has_ddl_rule

    project_dir = Path(args.project_dir)
    target_dir = project_dir / args.target_dir
    manifest_path = Path(args.manifest if args.manifest else str(target_dir / "manifest.json"))

    if not manifest_path.exists():
        print(
            f"Error: manifest.json not found: {manifest_path}\n"
            "Run 'dbt compile' to generate it, or use --manifest to specify a custom path.",
            file=sys.stderr,
        )
        sys.exit(ERROR_EXIT_CODE)

    try:
        manifest = load_manifest(manifest_path)
    except SnapshotLayoutError as e:
        print(f"Error: Invalid stats model input: {e}", file=sys.stderr)
        sys.exit(ERROR_EXIT_CODE)
    except (json.JSONDecodeError, OSError, UnicodeDecodeError) as e:
        print(f"Error: Could not parse manifest.json: {e}", file=sys.stderr)
        sys.exit(ERROR_EXIT_CODE)

    # Count over the same index `check` builds, so package models and disabled
    # ones are out of both. Counting models check never looks at is half of what
    # made the two commands disagree.
    node_index = build_node_index(manifest)
    unique_nodes = build_model_id_index(manifest)
    mat_counts: Counter[str] = Counter()
    incremental_osc: Counter[str] = Counter()
    no_rule: Counter[str] = Counter()

    for node in unique_nodes.values():
        mat_counts[node.materialization] += 1
        if node.materialization == "incremental":
            incremental_osc[node.on_schema_change or "ignore"] += 1
        if not has_ddl_rule(node.materialization, node.on_schema_change):
            label = node.materialization
            if node.on_schema_change:
                label += f" + {node.on_schema_change}"
            elif node.materialization != "snapshot":
                label += " (no on_schema_change)"
            no_rule[label] += 1
    total = len(unique_nodes)

    # Read every model's columns the way `check` does, resolver included. Without
    # it, a `select * from {{ ref(x) }}` that check expands through the DAG was
    # counted here as unanalysable, and the advice printed underneath -- "add
    # column docs to resolve" -- was wrong for exactly those models.
    try:
        found = _find_compiled_dir(target_dir, manifest_path=manifest_path)
    except ValueError:
        found = None
    compiled_dir, model_dirs = found if found else (None, ())
    try:
        sql_nodes, model_paths, manifest_only, unclassified = _model_sql_inputs(
            manifest, unique_nodes, project_dir, target_dir, compiled_dir, model_dirs
        )
    except ValueError as exc:
        print(f"Error: Invalid stats model input: {exc}", file=sys.stderr)
        sys.exit(ERROR_EXIT_CODE)
    missing_model_sql = sorted(set(sql_nodes) - set(model_paths))
    model_readable = 0

    star_written = 0  # the SQL asks for `*`
    unreadable = 0  # and dbt-plan still cannot say which columns that is
    unreadable_with_docs = 0
    sql_count = 0
    if compiled_dir:
        dialect = getattr(args, "dialect", None) or Config.load(project_dir).resolve_dialect(
            (manifest.get("metadata") or {}).get("adapter_type")
        )
        resolver = _make_table_resolver(
            {f.stem: f for f in iter_model_sql(compiled_dir, model_dirs)},
            _build_relation_index(manifest, node_index, dialect=dialect),
            dialect,
        )
        model_resolver = _make_table_resolver(
            model_paths,
            _build_relation_index(manifest, sql_nodes, by_node_id=True, dialect=dialect),
            dialect,
        )
        for path in model_paths.values():
            cols = extract_columns(
                _read_diff_sql(None, path) or "", dialect=dialect, table_columns=model_resolver
            )
            if cols is not None and cols and not any(col.startswith("*") for col in cols):
                model_readable += 1
        for sql_file in iter_model_sql(compiled_dir, model_dirs):
            sql_count += 1
            sql = _read_diff_sql(None, sql_file) or ""
            if extract_columns(sql, dialect=dialect) == ["*"]:
                star_written += 1
            cols = extract_columns(sql, dialect=dialect, table_columns=resolver)
            if (
                cols is None
                or cols == ["*"]
                or (len(cols) == 1 and cols[0].startswith("* except("))
            ):
                unreadable += 1
                node = node_index.get(sql_file.stem)
                if node is not None and node.columns:
                    unreadable_with_docs += 1

    # Cascade risk: reuse already-computed counter instead of re-scanning manifest
    fail_chains = incremental_osc.get("fail", 0)

    compiled_stats = None
    if sql_count:
        compiled_stats = {
            "select_star": {
                "used": star_written,
                "compiled": sql_count,
                "percentage": star_written * 100 // sql_count,
                "resolved_through_ref_or_cte": star_written - min(star_written, unreadable),
            },
            "columns_readable": {
                "readable": sql_count - unreadable,
                "compiled": sql_count,
                "unreadable": unreadable,
            },
        }

    with_rule = total - sum(no_rule.values())
    model_sql = {
        "total": len(sql_nodes),
        "compiled": len(model_paths),
        "readable": model_readable,
        "unreadable": len(model_paths) - model_readable,
        "missing": len(missing_model_sql),
        "manifest_only": len(manifest_only),
        "unclassified": len(unclassified),
    }
    if getattr(args, "format", None) == "json":
        details = {
            "unreadable_with_docs": unreadable_with_docs if sql_count else None,
            "unreadable_without_docs": (unreadable - unreadable_with_docs if sql_count else None),
            "no_rule": dict(sorted(no_rule.items())),
            "missing_model_sql": missing_model_sql,
            "unclassified_model_nodes": unclassified,
        }
        summary = {
            "total": total,
            "materializations": dict(sorted(mat_counts.items())),
            "on_schema_change": dict(sorted(incremental_osc.items())),
            "select_star": compiled_stats["select_star"] if compiled_stats else None,
            "columns_readable": (compiled_stats["columns_readable"] if compiled_stats else None),
            "cascade_risk": fail_chains,
            "ddl_rules": {"matched": with_rule, "total": total},
            "model_sql": model_sql,
        }
        print(json.dumps({"summary": summary, "details": details}, indent=2))
        return

    # Output
    print(f"dbt-plan stats -- {total} model(s) in manifest\n")
    print("Materializations:")
    for mat, count in mat_counts.most_common():
        print(f"  {mat:20s} {count:>4}")

    print("\non_schema_change (incremental only):")
    for osc, count in incremental_osc.most_common():
        risk = "  ← dbt-plan monitors this" if osc in ("sync_all_columns", "fail") else ""
        print(f"  {osc:20s} {count:>4}{risk}")

    print(f"\nModel SQL present: {model_sql['compiled']}/{model_sql['total']} SQL model(s)")
    print(
        f"Model columns readable: {model_sql['readable']}/{model_sql['compiled']} compiled model(s)"
    )
    if missing_model_sql:
        print(f"  Missing model SQL: {', '.join(missing_model_sql)}")
    if manifest_only:
        print(f"  Manifest-only model nodes: {len(manifest_only)} (SQL counts do not apply)")
    if unclassified:
        print(f"  Unclassified model nodes: {len(unclassified)} ({', '.join(unclassified)})")
        print("  Artifact-relative or unsupported nodes are outside the SQL model counts.")

    if sql_count:
        # Two lines, because they are two questions. One "Coverage" answering
        # neither is how this output used to print `SELECT * usage: 1/5` and
        # `Coverage: 5/5 fully analyzed` one after the other.
        pct = star_written * 100 // sql_count
        print(f"\nSELECT * usage: {star_written}/{sql_count} SQL files ({pct}%)")
        print(f"Columns readable: {sql_count - unreadable}/{sql_count} compiled SQL file(s)")
        resolved_stars = star_written - min(star_written, unreadable)
        if resolved_stars:
            print(f"  SELECT * resolved through ref() or a CTE: {resolved_stars}")
        if unreadable:
            print(f"  unresolved: {unreadable} -- these report review required")
            if unreadable_with_docs:
                print(f"    manifest columns documented for {unreadable_with_docs} of them")
            remaining = unreadable - unreadable_with_docs
            if remaining:
                print(f"    no fallback for {remaining} (add column docs to resolve)")

    if fail_chains:
        print(f"\nCascade risk: {fail_chains} incremental model(s) with on_schema_change=fail")
        print("  These will break if upstream schema changes")

    print(f"\nDDL rules: {with_rule}/{total} model(s)")
    if no_rule:
        print("  no rule, always review required:")
        for label, count in no_rule.most_common():
            print(f"    {label:38s} {count:>4}")


def _ambiguous_acknowledgement_names(*manifests: dict) -> set[str]:
    """Retain collisions lost by name-keyed indexes, including other resource kinds.

    The same unique ID in both revisions is one resource. Distinct package,
    version, test or exposure IDs sharing a spelling must never share a waiver.
    """
    from dbt_plan.manifest import model_key

    identities: dict[str, set[str]] = {}
    for manifest in manifests:
        for section in ("nodes", "unit_tests", "exposures"):
            for node_id, node in (manifest.get(section) or {}).items():
                if (node.get("config") or {}).get("enabled") is False:
                    continue
                if node_id.startswith("model."):
                    names = {model_key(node_id)}
                    if node.get("path"):
                        names.add(Path(node["path"]).stem)
                else:
                    names = {node.get("name")}
                for name in names:
                    if name:
                        identities.setdefault(name, set()).add(node_id)
    return {name for name, ids in identities.items() if len(ids) > 1}


def _attach_causal_explanations(result: CheckResult, manifest: dict, base_manifest: dict | None):
    """Compose existing facts; unresolved actual reads need their own refusal.

    Do not reinterpret candidate dependencies, empty reads or loss attribution.
    Canonical own DDL and the existing known-risk acknowledgement policy survive.
    """
    from dataclasses import replace

    from dbt_plan.explained_paths import explain_findings
    from dbt_plan.findings import InputRefusal, findings_from_predictions

    facts = list(result.findings or ())
    observations = {}
    for pred in result.predictions:
        if pred.provenance is None:
            continue
        for read in pred.provenance.reads:
            if read.columns_read is not None:
                continue
            observations.setdefault((pred.model_name, read.reader), read)
    # Resolve all candidates in one adapter call: its manifest index is shared.
    refusals = (
        findings_from_predictions(
            [],
            manifest,
            base_manifest=base_manifest,
            ambiguous_resources=result.ambiguous_resources,
            refusals=[
                InputRefusal("read_unresolved", "Unresolved compiled SQL read", reader)
                for reader in sorted({reader for _, reader in observations})
            ],
        )
        if observations
        else ()
    )
    by_reader = {fact.affected.name: fact for fact in refusals}
    for (root, reader), read in sorted(observations.items()):
        refusal = replace(
            by_reader[reader],
            message=f"Unresolved compiled SQL read from {read.source} while checking "
            f"{root}; affected columns: {', '.join(read.columns_removed)}",
        )
        if any(
            (
                fact.affected == refusal.affected
                or (
                    fact.affected is not None
                    and fact.affected.unique_id is not None
                    and fact.affected.unique_id == refusal.affected.unique_id
                )
            )
            and (
                fact.rule_code == "input.refusal"
                or (
                    fact.severity != "safe"
                    and (
                        not fact.rule_code.startswith("cascade.")
                        or (fact.source and fact.source.name == root)
                    )
                )
            )
            for fact in facts
        ):
            continue
        facts.append(refusal)
    result.findings = tuple(facts)
    explained = explain_findings(
        result.findings,
        result.predictions,
        manifest,
        base_manifest=base_manifest,
        ambiguous_resources=result.ambiguous_resources,
    )
    result.causal_graph = explained.graph_dict()


def _exit_code_for(result: CheckResult, warning_exit_code: int, fail_on: str | None = None) -> int:
    """Map a check result to a process exit code.

    Waive known findings only on the named affected resource. Raw aggregate
    severities remain intact for reports and MCP consumers.
    """
    from dbt_plan.predictor import RISK_SAFETY, Safety

    # Only completed reports reach this function; errors are never policy verdicts.
    if fail_on == "never":
        return 0
    if fail_on == "destructive":
        warning_exit_code = 0
    elif fail_on == "warning":
        warning_exit_code = warning_exit_code or 2

    active = []
    for pred in result.predictions:
        if not result.own_waived(pred):
            active.append(pred.own_verdict)
        active.extend(
            RISK_SAFETY.get(impact.risk, Safety.WARNING)
            for impact in pred.downstream_impacts
            if not result.impact_waived(impact)
        )
    if Safety.DESTRUCTIVE in active:
        return 1
    if Safety.WARNING in active:
        return warning_exit_code
    if result.parse_failures or any(
        f.rule_code == "input.refusal" for f in (result.findings or ())
    ):
        return warning_exit_code
    # Models dbt-plan could not examine are "unknown", not "safe", and both of
    # these were previously computed and then dropped on the floor: a model in
    # the diff but absent from the manifest, and a model in the manifest that
    # the compile never produced. Either way the tool did not look, so it must
    # not answer "safe". Ranked below destructive so a real finding still exits 1.
    if (
        result.skipped_models
        or result.uncompiled_models
        or result.stale_sources
        or result.baseline_problem
    ):
        return warning_exit_code
    return 0


# dbt_utils.star() introspects the warehouse at compile time. Against a schema
# where the relation does not exist yet -- a fresh CI run -- it returns nothing
# and emits a bare `*` with this comment. Matching two phrases rather than one
# keeps it from firing on ordinary SQL that happens to mention columns.
_STAR_MACRO_MARKERS = ("No columns were returned", "star is only output during")


def _star_macro_degraded(sql: str) -> bool:
    """True when a `*` in this SQL came from dbt_utils.star() finding nothing."""
    return all(marker in sql for marker in _STAR_MACRO_MARKERS)


def _build_relation_index(
    manifest: dict, node_index: dict, *, by_node_id: bool = False, dialect: str = "snowflake"
) -> dict[str, str]:
    """Map the relation a model writes -> the key its compiled SQL is indexed under.

    `select * from {{ ref(x) }}` compiles to the physical relation, not the model
    name, so matching needs the manifest's `relation_name`. Register bare physical
    names only when they identify a single node, including excluded models.
    Qualified SQL uses its full relation key; logical names and compiled-file
    aliases cannot stand in for a different physical relation.
    """
    from dbt_plan.columns import relation_keys
    from dbt_plan.manifest import model_key

    index: dict[str, str] = {}
    owners: dict[str, set[str]] = {}
    for node_id, node in (manifest.get("nodes") or {}).items():
        if not node_id.startswith("model."):
            continue
        name = node.get("name")
        path = node.get("path")
        key = Path(path).stem if path else model_key(node_id)
        if not name:
            continue
        relation = node.get("relation_name")
        if relation:
            keys = relation_keys(relation, dialect)
        else:
            # Older manifests may still name the physical alias. A compiled
            # filename or logical model name is not an overridden table alias.
            physical = (
                node.get("alias") or (node.get("config") or {}).get("alias") or model_key(node_id)
            )
            keys = relation_keys(physical, dialect)
        aliases = set(keys or ())
        for alias in aliases:
            owners.setdefault(alias, set()).add(node_id)
        lookup_key = node_id if by_node_id else key
        entry = node_index.get(lookup_key)
        if entry is None or entry.node_id != node_id:
            continue
        for alias in aliases:
            index[alias] = lookup_key
    return {alias: key for alias, key in index.items() if len(owners[alias]) == 1}


def _make_reference_reader(
    compiled_sql_index: dict[str, Path],
    node_index: dict,
    table_columns,
    dialect: str,
    relation_index: dict[str, str] | None = None,
    *,
    model_columns=None,
):
    """(downstream model, changed model) → the columns the first reads from the second.

    None when that cannot be resolved, which is the caller's signal to fall back to
    searching the text. The schema is every model whose columns dbt-plan can already
    work out, keyed by bare name -- sqlglot matches that against the fully qualified
    relation compiled dbt SQL actually contains.

    Built from the *base* columns on purpose. The question is whether the downstream
    SQL reads a column that is going away, and that column exists only on the base
    side; against the current schema the reference is already unresolvable, which
    would refuse and hand the true finding back to the text search.

    A model with an `alias:` config writes to a relation that is not its name, and
    compiled SQL contains only the relation. So every name a model is known by --
    from the relation index, which already maps relations to model keys -- goes into
    the schema and into the question. Matching on the model name alone answered
    "does not read it" for a model that read nothing else.

    SQLGlot normalizes the entire schema when given a dict. Reuse one normalized
    schema across downstream models and cache each model's resolved reads.
    """
    from functools import cache

    from sqlglot import MappingSchema
    from sqlglot.errors import SqlglotError

    from dbt_plan.columns import columns_read_by_relation

    # One parse per downstream model, cached, answering for every relation it names.
    parsed: dict[str, dict[str, list[str]] | None] = {}

    names_for: dict[str, set[str]] = {name: {name.lower()} for name in node_index}
    for relation, key in (relation_index or {}).items():
        if key in names_for:
            names_for[key].add(relation.rsplit(".", 1)[-1].lower())

    @cache
    def build_schema() -> tuple[MappingSchema | None, set[str]]:
        schema: dict[str, dict[str, str]] = {}
        for name in node_index:
            columns = model_columns(name) if model_columns else table_columns(name.lower())
            if columns:
                # sqlglot only needs the names; the types are never compared here.
                for known_as in names_for.get(name, {name}):
                    schema[known_as] = dict.fromkeys(columns, "UNKNOWN")
        # Keep the lookup names before dialect-specific identifier normalization.
        known_relations = set(schema)
        try:
            return MappingSchema(schema, dialect=dialect), known_relations
        except (SqlglotError, ValueError, KeyError, RecursionError):
            return None, set()

    def reads_of(downstream: str, schema: MappingSchema) -> dict[str, list[str]] | None:
        if downstream in parsed:
            return parsed[downstream]
        path = compiled_sql_index.get(downstream)
        answer = None
        if path is not None:
            try:
                answer = columns_read_by_relation(
                    path.read_text(encoding="utf-8"), schema, dialect=dialect
                )
            except (OSError, UnicodeDecodeError):
                answer = None
        parsed[downstream] = answer
        return answer

    def read(downstream: str, changed: str) -> list[str] | None:
        # Only answer when the changed model's columns are in the schema: without
        # them a bare column could be attributed elsewhere, and `[]` would read as
        # "does not use it" -- a false all-clear rather than a false warning.
        schema, known_relations = build_schema()
        if schema is None or changed.lower() not in known_relations:
            return None
        by_relation = reads_of(downstream, schema)
        if by_relation is None:
            return None
        return sorted(
            {
                col
                for name in names_for.get(changed, {changed})
                for col in by_relation.get(name, [])
            }
        )

    return read


def _cascade_child_map(
    child_map, manifest, base_manifest, nodes_by_id, paths, manifest_path, dialect, results
):
    """Keep manifest selection intact; exclude proven disabled SQL from cascade only."""
    from dbt_plan.columns import comment_only_relations

    nodes = manifest.get("nodes", {})
    old_nodes = (base_manifest or {}).get("nodes", {})
    invocation = (manifest.get("metadata") or {}).get("invocation_id")
    filtered = {nid: list(children) for nid, children in child_map.items()}
    verified = {}

    def is_current(nid):
        if nid not in verified:
            raw = nodes.get(nid, {})
            path = paths.get(nodes_by_id[nid].name)
            verified[nid] = (
                raw.get("compiled") is True
                and isinstance(raw.get("compiled_code"), str)
                and path is not None
                and _compiled_input_is_current(nid, raw, path, manifest_path, invocation, results)
            )
        return verified[nid]

    for child_id, node in nodes_by_id.items():
        raw = nodes.get(child_id, {})
        config = raw.get("config") or {}
        if (
            raw.get("language", "sql") != "sql"
            or node.materialization not in {"table", "view", "incremental"}
            or config.get("pre-hook")
            or config.get("post-hook")
            or not is_current(child_id)
        ):
            continue
        candidates = {}
        declared_relations = set()
        for parent in (raw.get("depends_on") or {}).get("nodes", []):
            parent_raw = nodes.get(parent, {})
            parent_config = parent_raw.get("config") or {}
            relation = parent_raw.get("relation_name")
            if parent in nodes_by_id and isinstance(relation, str) and relation:
                declared_relations.add(relation)
            if (
                parent in nodes_by_id
                and child_id in child_map.get(parent, [])
                and isinstance(relation, str)
                and relation
                and old_nodes.get(parent, {}).get("relation_name") == relation
                and parent_raw.get("language", "sql") == "sql"
                and parent_config.get("materialized") in {"table", "view", "incremental"}
                and not parent_config.get("pre-hook")
                and not parent_config.get("post-hook")
                and is_current(parent)
            ):
                candidates[parent] = relation
        path = paths.get(node.name)
        if not candidates or path is None:
            continue
        try:
            absent = comment_only_relations(
                path.read_text(encoding="utf-8"), candidates, declared_relations, dialect=dialect
            )
        except (OSError, UnicodeError):
            continue
        for parent in absent:
            filtered[parent].remove(child_id)
    return filtered


def _make_table_resolver(
    sql_by_model: dict[str, Path],
    relation_index: dict[str, str],
    dialect: str,
):
    """Resolve a relation to the columns of the model that produces it.

    dbt-plan already holds every model's compiled SQL and a manifest naming the
    relation each one writes, so `select * from {{ ref(x) }}` is answerable from
    the project itself -- no warehouse, which is the whole reason this tool can
    run on a fork's pull request.

    Memoized per model, and guarded against a chain that loops back on itself.
    A referenced model that is itself unreadable resolves to None, so the refusal
    propagates instead of turning into a shorter, wrong column list.
    Model lookups for cascade are explicit; SQL relation lookups use physical
    aliases rather than logical names or compiled filenames.
    """
    from dbt_plan.columns import extract_columns

    cache: dict[str, list[str] | None] = {}
    in_progress: set[str] = set()

    def read_model(model: str | None) -> list[str] | None:
        if model is None or model in in_progress:
            return None
        if model in cache:
            return cache[model]
        path = sql_by_model.get(model)
        if path is None:
            return None

        in_progress.add(model)
        try:
            columns = extract_columns(
                path.read_text(encoding="utf-8"), dialect=dialect, table_columns=resolve
            )
        except (OSError, UnicodeDecodeError):
            columns = None
        finally:
            in_progress.discard(model)

        unresolved = columns is None or not columns or columns[0].startswith("*")
        cache[model] = None if unresolved else columns
        return cache[model]

    def resolve(key: str) -> list[str] | None:
        return read_model(relation_index.get(key))

    return _TableResolver(resolve, read_model)


def _make_star_sources_resolver(
    base_paths: dict[str, Path],
    current_paths: dict[str, Path],
    base_relation_index: dict[str, str],
    current_relation_index: dict[str, str],
    dialect: str,
):
    """Map a model name -> upstream model names supplying its star projections, or None."""
    from dbt_plan.columns import extract_star_sources

    cache: dict[str, set[str] | None] = {}

    def sources_for(model: str) -> set[str] | None:
        if model in cache:
            return cache[model]
        combined: set[str] = set()
        saw_sql = False
        for paths, rel_index in (
            (base_paths, base_relation_index),
            (current_paths, current_relation_index),
        ):
            path = paths.get(model)
            if path is None:
                continue
            saw_sql = True
            try:
                sql = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                cache[model] = None
                return None
            raw = extract_star_sources(sql, dialect=dialect)
            if raw is None:
                cache[model] = None
                return None
            for rel_key in raw:
                target = rel_index.get(rel_key)
                if target is None:
                    cache[model] = None
                    return None
                combined.add(target)
        cache[model] = combined if saw_sql else None
        return cache[model]

    return sources_for


def _parent_graph(child_map: dict[str, list[str]]) -> dict[str, list[str]]:
    parents: dict[str, list[str]] = {}
    for parent, children in child_map.items():
        for child in children:
            parents.setdefault(child, []).append(parent)
    return parents


def _report_unsupported_selection(unsupported: list[str]) -> None:
    print(
        f"Error: --select does not support {', '.join(unsupported)}. "
        "Use comma-separated model names with one optional '+' at either end.",
        file=sys.stderr,
    )


def _is_selection_name(name: str) -> bool:
    """Whether `name` is a bare model name a `--select` term may carry.

    dbt accepts combining marks in exact model names. A file named
    ``cafe\\u0301.sql`` (ASCII e + U+0301) is a real model, but Python's
    ``\\w`` excludes marks (Unicode categories Mn/Mc/Me), so the old
    ``\\+?[\\w-]+\\+?`` pattern rejected the exact stem with exit 3. Accept
    word characters, hyphens, and combining marks. The name is matched
    exactly, never normalized, so an NFC stem and an NFD stem stay separate
    models. Dots are permitted in a fractional version suffix such as `_v1.5`.
    """
    if "." in name:
        name, _, version = name.rpartition("_v")
        if not all(part.isascii() and part.isdecimal() for part in version.split(".")):
            return False
    return bool(name) and all(
        char == "-" or char == "_" or char.isalnum() or unicodedata.category(char).startswith("M")
        for char in name
    )


def _parse_selection(select_models: str) -> tuple[list[tuple[str, str]], list[str]]:
    """Validate selector syntax before resolving model names."""
    terms: list[tuple[str, str]] = []
    unsupported: list[str] = []
    for term in select_models.split(","):
        raw = term.strip()
        name = raw.removeprefix("+").removesuffix("+")
        if _is_selection_name(name):
            terms.append((raw, name))
        else:
            unsupported.append(raw or "<empty>")
    return terms, unsupported


def _expand_selection(
    select_models: str,
    child_map: dict[str, list[str]],
    node_ids: dict,
    *,
    base_child_map: dict[str, list[str]] | None = None,
    base_node_ids: dict | None = None,
) -> tuple[set[str], list[str]]:
    """Resolve each term and optional graph operators to compiled file names."""
    from dbt_plan.manifest import model_key, reachable_nodes

    def aliases(nodes: dict) -> dict[str, set[str]]:
        by_name: dict[str, set[str]] = {}
        for nid, node in nodes.items():
            by_name.setdefault(node.name, set()).add(nid)
            by_name.setdefault(model_key(nid), set()).add(nid)
        return by_name

    def walk(anchors, nodes, children, parents, term):
        reached = set(anchors)
        if term.startswith("+"):
            reached.update(reachable_nodes(anchors, parents))
        if term.endswith("+"):
            reached.update(reachable_nodes(anchors, children))
        return {
            nodes[nid].name
            for nid in reached
            if nid in nodes and (nid in anchors or nid.startswith("model."))
        }

    base_child_map = base_child_map or {}
    base_node_ids = base_node_ids or {}
    current_aliases = aliases(node_ids)
    base_aliases = aliases(base_node_ids)
    current_stems = {node.name for node in node_ids.values()}
    terms, unsupported = _parse_selection(select_models)
    upstream = any(term.startswith("+") for term, _ in terms)
    parents = _parent_graph(child_map) if upstream else {}
    base_parents = _parent_graph(base_child_map) if upstream else {}

    selected: set[str] = set()
    for raw, name in terms:
        roots = current_aliases.get(name, set())
        base_roots = base_aliases.get(name, set())
        if not roots and not base_roots:
            selected.add(name)  # The caller reports unknown names together.
            continue

        # A stable ID can carry a different file name in the other revision.
        roots = roots | (base_roots & node_ids.keys())
        base_roots = base_roots | (roots & base_node_ids.keys())
        selected.update(walk(roots, node_ids, child_map, parents, raw))
        historical = walk(base_roots, base_node_ids, base_child_map, base_parents, raw)
        # Old edges find removals while the current graph supplies live neighbors.
        selected.update(historical - current_stems if roots else historical)
    return selected, unsupported


def _validate_max_cascade_lines(value: int | None) -> bool:
    """Reject a negative --max-cascade-lines value before any work happens.

    A negative cap is not a setting, so it exits 3 with a clear error. `run`
    validates up front, before invoking the compiler or writing the baseline,
    so an invalid flag cannot replace a saved snapshot.
    """
    if value is not None and value < 0:
        print(
            "Error: --max-cascade-lines must be 0 or greater (0 means no limit).",
            file=sys.stderr,
        )
        return False
    return True


def _do_check(args: argparse.Namespace) -> int:
    """Analyze compiled SQL changes and warn about DDL risks.

    Returns:
        Exit code: 0=safe, 1=destructive, 2=warning, 3=execution error.
    """
    # Lazy imports: sqlglot and heavy modules only loaded when actually needed
    from dataclasses import replace as _replace
    from functools import cache

    from dbt_plan.columns import (
        extract_cast_types,
        extract_column_details,
        extract_columns,
        new_set_width_mismatch,
    )
    from dbt_plan.config import Config, sqlglot_dialect_for_adapter
    from dbt_plan.diff import ModelDiff, diff_compiled_dirs, iter_model_sql, iter_non_model_sql
    from dbt_plan.findings import Evidence, findings_from_result
    from dbt_plan.manifest import (
        ModelNode,
        build_data_test_index,
        build_exposure_index,
        build_model_id_index,
        build_node_index,
        build_unit_test_index,
        find_downstream_batch,
        load_manifest,
        model_key,
        reachable_nodes,
    )
    from dbt_plan.predictor import (
        DDLOperation,
        DDLPrediction,
        DownstreamImpact,
        Safety,
        analyze_cascade_impacts,
        apply_contract,
        attach_downstream_exposures,
        predict_ddl,
        worst_safety,
    )

    project_dir = Path(args.project_dir)

    # Load config: .dbt-plan.yml → env vars → CLI flags (highest precedence)
    config = Config.load(project_dir, fail_on=getattr(args, "fail_on", None))
    # CLI flags override config/env (getattr for backward compat with tests)
    fmt = getattr(args, "format", None)
    if fmt is None:
        fmt = config.format
    no_color = getattr(args, "no_color", False) or config.no_color
    verbose = getattr(args, "verbose", False) or config.verbose
    cli_dialect = getattr(args, "dialect", None)
    if (ack_flag := getattr(args, "acknowledge", None)) is not None:
        config.acknowledge_models = [m.strip() for m in ack_flag.split(",") if m.strip()]
    if not _validate_max_cascade_lines(getattr(args, "max_cascade_lines", None)):
        return ERROR_EXIT_CODE
    if (mcl := getattr(args, "max_cascade_lines", None)) is not None:
        config.max_cascade_lines = mcl

    def _log(msg: str) -> None:
        if verbose:
            print(f"  [verbose] {msg}", file=sys.stderr)

    _log(f"Config: ignore={config.ignore_models}")

    target_dir = project_dir / args.target_dir
    base_dir = project_dir / Path(args.base_dir)
    manifest_path = Path(args.manifest if args.manifest else str(target_dir / "manifest.json"))

    # Validate paths
    if not base_dir.exists():
        from dbt_plan.snapshot_store import retained_backups

        message = f"Error: Base directory not found: {base_dir}."
        backups = retained_backups(project_dir, base_dir)
        if backups:
            locations = ", ".join(str(path) for path in backups)
            message += (
                f" Found retained snapshot backup(s): {locations}. "
                "Follow the manual recovery steps before running 'dbt-plan snapshot' "
                "or 'dbt-plan check': "
                "https://github.com/PresentJay/dbt-plan/blob/main/docs/snapshot-recovery.md"
                "#when-rollback-fails"
            )
        else:
            message += " Run 'dbt-plan snapshot' first."
        print(message, file=sys.stderr)
        return ERROR_EXIT_CODE

    # Integrity is an all-or-nothing boundary before reading baseline metadata
    # or SQL. Selection/ignores must not hide a damaged snapshot.
    from dbt_plan.snapshot_integrity import validate_snapshot_inventory

    try:
        integrity = validate_snapshot_inventory(base_dir)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return ERROR_EXIT_CODE

    # Resolve compiled SQL directories
    try:
        found = _find_compiled_dir(target_dir, manifest_path=manifest_path)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return ERROR_EXIT_CODE
    current_compiled, model_dirs = found if found else (None, ())
    from dbt_plan.snapshot_layout import read_snapshot_layout

    try:
        _, baseline_model_dirs = _manifest_layout(base_dir)
        base_compiled, base_model_dirs, provenance = read_snapshot_layout(
            base_dir, model_dirs, baseline_model_dirs
        )
        provenance["integrity"] = integrity
    except (ValueError, OSError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return ERROR_EXIT_CODE
    if provenance["layout_status"] == "legacy":
        print("Baseline snapshot layout: legacy/unversioned (not verified).", file=sys.stderr)
    _log(f"Base compiled: {base_compiled} (model dirs: {base_model_dirs or 'legacy layout'})")
    _log(f"Current compiled: {current_compiled} (model dirs: {', '.join(model_dirs)})")
    if not manifest_path.exists() and (args.manifest or current_compiled is not None):
        print(
            f"Error: manifest.json not found: {manifest_path}\n"
            "Run 'dbt compile' to generate it, or use --manifest to specify a custom path.",
            file=sys.stderr,
        )
        return ERROR_EXIT_CODE
    if current_compiled is None:
        print(
            f"Error: No compiled SQL found in {target_dir}. "
            "Run 'dbt compile' first to generate compiled SQL there.",
            file=sys.stderr,
        )
        return ERROR_EXIT_CODE

    # 1. Diff compiled dirs
    _log(f"Manifest: {manifest_path}")
    try:
        model_diffs = diff_compiled_dirs(
            base_compiled, current_compiled, base_model_dirs, model_dirs
        )
    except (ValueError, FileNotFoundError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return ERROR_EXIT_CODE
    _log(f"Found {len(model_diffs)} changed model(s)")
    requested_ignores = set(config.ignore_models)

    # 2. Load manifests (current + base for removed model fallback)
    try:
        manifest = load_manifest(manifest_path)
    except SnapshotLayoutError as e:
        print(f"Error: {e}", file=sys.stderr)
        return ERROR_EXIT_CODE
    except (json.JSONDecodeError, OSError, UnicodeDecodeError) as e:
        # JSONDecodeError: invalid JSON; OSError: file I/O error;
        # UnicodeDecodeError: non-UTF-8 file (not a subclass of OSError)
        print(f"Error: Could not parse manifest.json: {e}", file=sys.stderr)
        return ERROR_EXIT_CODE

    base_manifest_path = base_dir / "manifest.json"
    baseline_problem: str | None = None
    base_manifest = None
    if base_manifest_path.exists():
        try:
            base_manifest = load_manifest(base_manifest_path)
        except SnapshotLayoutError as e:
            print(f"Error: {e}", file=sys.stderr)
            return ERROR_EXIT_CODE
        except (json.JSONDecodeError, OSError, UnicodeDecodeError):
            # A manifest that exists and will not parse is a corrupted snapshot:
            # it is not the revision it claims to be, and walking past it in
            # silence produces a confident wrong answer (see #155).
            baseline_problem = "corrupt"
            _log(
                "Base manifest exists but will not parse; deleted-model detection is off. "
                "Re-run 'dbt-plan snapshot'."
            )
    elif base_dir.exists():
        # No base manifest: an older snapshot (taken before the manifest was
        # copied) or an interrupted one. Recoverable, but deletions cannot be
        # seen, so it is not a reason to answer safe either.
        baseline_problem = "missing"
        _log("Base manifest missing; deleted-model detection is off. Re-run 'dbt-plan snapshot'.")

    # The manifest names the adapter that produced the project, so it decides the
    # dialect when nobody else did -- a BigQuery project used to be parsed as
    # Snowflake with no flags passed.
    dialect = cli_dialect or config.resolve_dialect(
        (manifest.get("metadata") or {}).get("adapter_type")
    )
    _log(f"Dialect: {dialect}")

    current_child_map = manifest.get("child_map") or {}
    base_child_map = (base_manifest or {}).get("child_map") or {}
    # Cascade uses baseline children for models no longer in the current graph.
    child_map = {**base_child_map, **current_child_map}

    # Build O(1) lookup indexes instead of O(N) scan per model
    node_index = build_node_index(manifest)
    base_node_index = build_node_index(base_manifest) if base_manifest else {}
    node_id_index = build_model_id_index(manifest)
    base_node_id_index = build_model_id_index(base_manifest) if base_manifest else {}
    reenabled_incrementals = {
        nid
        for nid in (base_manifest or {}).get("disabled_model_ids", ())
        if nid not in base_node_id_index
        and nid in node_id_index
        and node_id_index[nid].materialization == "incremental"
    }
    # Manifest-only resources and configuration can change without changing SQL.
    non_sql_names: set[str] = set()
    for source, index, id_index in (
        (manifest, node_index, node_id_index),
        (base_manifest or {}, base_node_index, base_node_id_index),
    ):
        project_name = (source.get("metadata") or {}).get("project_name")
        for nid, raw in source.get("nodes", {}).items():
            if project_name and nid.split(".")[1] != project_name:
                continue
            if not (raw.get("config") or {}).get("enabled", True):
                continue
            if nid.startswith("snapshot."):
                name = model_key(nid)
                index[name] = ModelNode(nid, name, "snapshot", None)
                id_index[nid] = index[name]
                non_sql_names.add(name)
            elif nid.startswith("model.") and raw.get("language") == "python":
                node = id_index.get(nid)
                if node is not None:
                    non_sql_names.add(node.name)
    # Index keys include version aliases; only node.name identifies a compiled file.
    model_names = {node.name for node in node_index.values()}
    base_model_names = {node.name for node in base_node_index.values()}
    current_paths = {f.stem: f for f in iter_model_sql(current_compiled, model_dirs)}
    base_paths = {f.stem: f for f in iter_model_sql(base_compiled, base_model_dirs)}
    if base_manifest and (
        stale := _mismatched_baseline_models(base_manifest, base_node_id_index, base_paths)
    ):
        print(
            f"Error: Baseline compiled SQL does not match its manifest for: {', '.join(stale)}. "
            "Run 'dbt compile' on the intended baseline revision and recreate the snapshot.",
            file=sys.stderr,
        )
        return ERROR_EXIT_CODE
    already_changed = {d.model_name for d in model_diffs}
    metadata_fields = (
        "config",
        "unrendered_config",
        "database",
        "schema",
        "alias",
        "relation_name",
        "columns",
        "language",
    )
    for name, node in node_index.items():
        if name in already_changed:
            continue
        raw = manifest.get("nodes", {}).get(node.node_id, {})
        old_node = base_node_index.get(name)
        old = (base_manifest or {}).get("nodes", {}).get(old_node.node_id, {}) if old_node else {}
        fields = (*metadata_fields, "raw_code") if name in non_sql_names else metadata_fields
        if node.node_id.startswith("snapshot."):
            fields += ("compiled_code",)
        if old_node and all(raw.get(k) == old.get(k) for k in fields):
            continue
        # Ordinary new SQL models already have a file diff; missing SQL is a refusal.
        if name not in non_sql_names and name not in current_paths:
            continue
        model_diffs.append(
            ModelDiff(
                name,
                "modified" if old_node else "added",
                base_paths.get(name),
                current_paths.get(name),
            )
        )

    # dbt can leave earlier compiled SQL behind after a model disappears.
    deleted = {
        node.name
        for node_id, node in base_node_id_index.items()
        if node_id not in node_id_index and node.name not in model_names
    }
    if deleted:
        deleted_names = sorted(deleted)
        diffs_by_name = {diff.model_name: diff for diff in model_diffs}
        for name in deleted_names:
            diffs_by_name[name] = ModelDiff(name, "removed", base_paths.get(name), None)
        model_diffs = list(diffs_by_name.values())
        _log(f"Deleted from the manifest: {', '.join(deleted_names)}")

    # Filter: --select. After the manifest, because `fct_orders+` needs the graph.
    select_models = getattr(args, "select", None)
    relevant_names = model_names | base_model_names
    if select_models is not None:
        select_set, unsupported = _expand_selection(
            select_models,
            current_child_map,
            node_id_index,
            base_child_map=base_child_map,
            base_node_ids=base_node_id_index,
        )
        if not select_set and not unsupported:
            unsupported = [select_models]
        if unsupported:
            _report_unsupported_selection(unsupported)
            return ERROR_EXIT_CODE
        unknown = sorted(select_set - (model_names | base_model_names))
        if unknown:
            print(
                f"Error: --select contains unknown model(s): {', '.join(unknown)}. "
                "Use a compiled file stem; for versioned models specify the version "
                "(for example fct_orders_v2) or its defined_in file name.",
                file=sys.stderr,
            )
            return ERROR_EXIT_CODE
        models_by_id = tuple(base_node_id_index.values()) + tuple(node_id_index.values())
        selected_ids = {node.node_id for node in models_by_id if node.name in select_set}
        consumers = reachable_nodes(selected_ids, child_map)
        # A consumer can depend on another model's SQL as well as the selected change.
        inputs = reachable_nodes(
            selected_ids | {nid for nid in consumers if nid.startswith("model.")},
            _parent_graph(child_map),
        )
        relevant_names = select_set | {
            node.name for node in models_by_id if node.node_id in inputs
        }
        before_select = len(model_diffs)
        model_diffs = [d for d in model_diffs if d.model_name in select_set]
        _log(f"Selected {len(model_diffs)} of {before_select} changed model(s)")
        if before_select > 0 and not model_diffs:
            print(
                f"Warning: --select matched no changed models. Filter: {select_models}",
                file=sys.stderr,
            )
    # Apply exact ignores after selection so the report names only actual
    # exclusions, including manifest-only changes and deleted resources.
    ignored_models = {d.model_name for d in model_diffs if d.model_name in requested_ignores}
    model_diffs = [d for d in model_diffs if d.model_name not in requested_ignores]
    unmatched_ignore_models = sorted(
        requested_ignores - (model_names | base_model_names | set(current_paths) | set(base_paths))
    )

    # `select * from {{ ref(x) }}` names a relation, not a model. These let the
    # column resolver follow that reference into the other model's compiled SQL.
    current_relation_index = _build_relation_index(manifest, node_index, dialect=dialect)
    current_table_columns = _make_table_resolver(
        current_paths,
        current_relation_index,
        dialect,
    )
    base_relation_index = _build_relation_index(
        base_manifest or manifest, base_node_index or node_index, dialect=dialect
    )
    base_table_columns = _make_table_resolver(base_paths, base_relation_index, dialect)

    _log(f"Manifest: {len(node_index)} model(s) indexed")
    if base_node_index:
        _log(f"Base manifest: {len(base_node_index)} model(s) indexed")

    # Models the manifest declares that the compile never produced. dbt Core
    # aborted on the first failure, so a partial target/ was exceptional; the
    # Fusion engine keeps compiling the rest of the DAG after a node fails, which
    # makes it ordinary. It matters because a model missing from *both* compiled
    # directories yields no diff entry, so it is never examined -- and with
    # nothing else changed that used to print "no model changes" and exit 0.
    uncompiled_models = sorted(
        name
        for name in model_names
        if name not in current_paths and name not in non_sql_names and name in relevant_names
    )
    ignored_models.update(requested_ignores.intersection(uncompiled_models))
    uncompiled_models = [name for name in uncompiled_models if name not in requested_ignores]
    if uncompiled_models:
        _log(f"Uncompiled: {len(uncompiled_models)} manifest model(s) have no compiled SQL")

    # The base manifest distinguishes a genuinely new model from missing input.
    # A partial snapshot cannot establish safety, even when the diff says added.
    missing_base = sorted(
        name
        for name in base_model_names
        if name not in base_paths and name not in non_sql_names and name in relevant_names
    )
    ignored_models.update(requested_ignores.intersection(missing_base))
    missing_base = [name for name in missing_base if name not in requested_ignores]
    if ignored_models:
        _log(f"Ignored {len(ignored_models)} model(s) per config: {sorted(ignored_models)}")
    if missing_base:
        baseline_problem = "Baseline compiled SQL is missing for: " + ", ".join(missing_base)

    # Nothing in target/ says whether it is current. A source newer than the
    # manifest means it may not be, and every verdict below rests on it.
    source_dirs = sorted(
        set(manifest.get("source_dirs") or ())
        | set((base_manifest or {}).get("source_dirs") or ())
    )
    unrelated_paths: set[str] = set()
    if select_models:
        # Model files outside the selection's dependency/consumer graph do not
        # invalidate it. Macro/project/schema files remain shared dependencies.
        unrelated_paths = {
            raw.get("original_file_path")
            for nid, raw in manifest.get("nodes", {}).items()
            if nid.startswith("model.")
            and (node_id_index.get(nid) is None or node_id_index[nid].name not in relevant_names)
        }
        related_paths = {
            raw.get("original_file_path")
            for nid, raw in manifest.get("nodes", {}).items()
            if nid.startswith("model.")
            and node_id_index.get(nid) is not None
            and node_id_index[nid].name in relevant_names
        }
        unrelated_paths -= related_paths
    stale_sources = _stale_sources(
        project_dir, manifest_path, source_dirs, excluded_paths=unrelated_paths
    )
    results = _compilation_results(manifest_path, manifest, target_dir)
    stale_sources += [
        path
        for path in _provenance_problems(
            project_dir,
            manifest_path,
            manifest,
            base_manifest or {},
            node_index,
            current_paths,
            relevant_names,
            results,
        )
        if path not in unrelated_paths
    ]
    stale_sources = sorted(set(stale_sources))
    adapter = (manifest.get("metadata") or {}).get("adapter_type")
    analysis = {
        "dialect": dialect,
        "adapter_type": adapter,
        "dialect_source": "cli"
        if cli_dialect
        else "config"
        if config.dialect_explicit
        else "manifest"
        if sqlglot_dialect_for_adapter(adapter)
        else "fallback (unmapped adapter)"
        if adapter
        else "default",
        "baseline": provenance,
        "selection": select_models,
        "unsupported_languages": sorted(
            name
            for name in non_sql_names
            if (node_index.get(name) and node_index[name].materialization != "snapshot")
        ),
    }
    if stale_sources:
        _log(f"Stale: {', '.join(stale_sources)} newer than {manifest_path.name}")

    if not model_diffs:
        empty = CheckResult(
            uncompiled_models=uncompiled_models,
            stale_sources=stale_sources,
            baseline_problem=baseline_problem,
            max_cascade_lines=config.max_cascade_lines,
            analysis=analysis,
            ignored_models=sorted(ignored_models),
            unmatched_ignore_models=unmatched_ignore_models,
        )
        empty.findings = findings_from_result(empty, manifest, base_manifest=base_manifest)
        _attach_causal_explanations(empty, manifest, base_manifest)
        if fmt == "json":
            print(format_json(empty))
        elif fmt == "github":
            print(format_github(empty))
        else:
            print(format_text(empty, color=False if no_color else None))
        return _exit_code_for(empty, config.warning_exit_code, config.fail_on)

    # 3. For each changed model: extract columns, predict DDL
    predictions = []
    parse_failures: list[str] = []
    skipped_models: list[str] = []
    model_node_ids: dict[str, str] = {}  # model_name → node_id for batch downstream
    model_cols: dict[str, tuple[list[str] | None, list[str] | None]] = {}  # for cascade
    column_evidence: dict[str, Evidence] = {}
    uncompiled_names = set(uncompiled_models)

    for diff in model_diffs:
        # A current lookup alias can shadow a removed model's compiled name.
        node = None if diff.model_name in deleted else node_index.get(diff.model_name)
        if node is None:
            node = base_node_index.get(diff.model_name)
        if node is None:
            skipped_models.append(diff.model_name)
            _log(f"SKIP {diff.model_name}: not found in any manifest")
            continue

        status = "uncompiled" if diff.model_name in uncompiled_names else diff.status
        _log(
            f"{status.upper()} {diff.model_name}: "
            f"{node.materialization}, on_schema_change={node.on_schema_change}"
        )
        base_sql = _read_diff_sql(diff.base_sql, diff.base_path)
        current_sql = _read_diff_sql(diff.current_sql, diff.current_path)
        base_cols = (
            extract_columns(base_sql, dialect=dialect, table_columns=base_table_columns)
            if base_sql is not None
            else None
        )
        current_cols = (
            extract_columns(current_sql, dialect=dialect, table_columns=current_table_columns)
            if current_sql is not None
            else None
        )

        raw_node = manifest.get("nodes", {}).get(node.node_id, {})
        is_python = raw_node.get("language") == "python"
        non_sql = is_python or node.materialization == "snapshot"
        # Preserve known names for cascade even when another projection is opaque.
        base_detail = (
            extract_column_details(base_sql, dialect=dialect, table_columns=base_table_columns)
            if base_sql
            else None
        )
        current_detail = (
            extract_column_details(
                current_sql, dialect=dialect, table_columns=current_table_columns
            )
            if current_sql
            else None
        )
        partial_unknown = any(
            d is not None and d.has_unknown for d in (base_detail, current_detail)
        )
        if base_detail and base_detail.columns and base_detail.has_unknown:
            base_cols = base_detail.columns
        if current_detail and current_detail.columns and current_detail.has_unknown:
            current_cols = current_detail.columns
        sql_current_cols = None if partial_unknown else current_cols
        if dialect not in ("duckdb", "bigquery", "sqlite", "tsql", "mysql") and any(
            isinstance(col, dict) and col.get("quote")
            for col in (raw_node.get("columns") or {}).values()
        ):
            sql_current_cols = None

        # Fallback: use manifest columns when SELECT * detected
        base_node = base_node_index.get(diff.model_name)
        used_manifest_columns = False
        if base_cols == ["*"] and base_node and base_node.columns:
            base_cols = list(base_node.columns)
            used_manifest_columns = True
            _log(f"  base_cols fallback from manifest: {len(base_cols)} columns")
        if current_cols == ["*"] and node.columns:
            current_cols = list(node.columns)
            used_manifest_columns = True
            _log(f"  current_cols fallback from manifest: {len(current_cols)} columns")

        _log(f"  base_cols={base_cols}")
        _log(f"  current_cols={current_cols}")

        # A parse failure is recorded for every materialization. It used to be
        # skipped for table and view, on the reasoning that CREATE OR REPLACE is
        # safe whatever the columns are -- true of the model itself, and false of
        # everything reading it. Unknown columns mean cascade cannot see a dropped
        # one, so the run must not exit 0 while the report says SAFE. See #131.
        parse_failed = (
            diff.status == "modified"
            and any(cols is None or "*" in cols for cols in (base_cols, current_cols))
        ) or (diff.status == "added" and (current_cols is None or "*" in current_cols))
        parse_failed = (parse_failed or partial_unknown) and not non_sql
        if parse_failed:
            parse_failures.append(diff.model_name)
            if base_cols == ["*"] or current_cols == ["*"]:
                _log(
                    "  SELECT * detected — cannot diff columns. "
                    "Add explicit column list or use ignore_models in .dbt-plan.yml"
                )

        # Capture the producer's actual resolution outcome before policy or
        # cascade changes. A rule name never establishes SQL provenance.
        unresolved = (
            parse_failed
            or partial_unknown
            or non_sql
            or any(
                cols is None or "*" in cols
                for cols in (
                    ([base_cols] if diff.status != "added" else [])
                    + ([current_cols] if diff.status != "removed" else [])
                )
            )
        )
        path = diff.current_path or diff.base_path
        column_evidence[diff.model_name] = Evidence(
            # A Python model has no compiled SQL file; the manifest's raw_code
            # is the only thing that established the change.
            "manifest" if used_manifest_columns or is_python else "compiled_sql",
            "unknown" if unresolved else "conservative" if used_manifest_columns else "exact",
            "partial_unknown"
            if partial_unknown
            and any(
                d is not None and d.has_unknown and d.columns
                for d in (base_detail, current_detail)
            )
            else "parse_failed"
            if parse_failed
            else "unresolved_input"
            if unresolved
            else "manifest_fallback"
            if used_manifest_columns
            else "column_diff_checked",
            tuple(sorted((set(base_cols or []) | set(current_cols or [])) - {"*"})),
            _compiled_evidence_path(path, project_dir),
        )

        prediction = predict_ddl(
            model_name=diff.model_name,
            materialization=node.materialization,
            on_schema_change=node.on_schema_change,
            base_columns=base_cols,
            current_columns=current_cols,
            status=diff.status,
        )

        if non_sql and diff.status != "removed":
            prediction = _replace(
                prediction,
                safety=Safety.WARNING,
                operations=[
                    DDLOperation(
                        "REVIEW REQUIRED (Python model is not SQL-analyzable)"
                        if is_python
                        else "REVIEW REQUIRED (snapshot changed)"
                    )
                ],
            )

        if diff.status == "added" and parse_failed and prediction.safety == Safety.SAFE:
            prediction = _replace(
                prediction,
                safety=Safety.WARNING,
                operations=[DDLOperation("REVIEW REQUIRED (could not extract columns)")],
            )

        # An enforced contract is checked against the SQL, not against the base
        # revision, so a removed model has nothing left to check.
        if diff.status != "removed":
            # Casts are read only under a contract: everywhere else the declared
            # type is documentation, and this is the one place dbt enforces it.
            contract_casts = None
            if node.contract_enforced and node.column_types:
                contract_casts = (
                    extract_cast_types(
                        current_sql, dialect=dialect, table_columns=current_table_columns
                    )
                    if current_sql
                    else None
                )
            prediction = apply_contract(
                prediction, node, sql_current_cols, contract_casts, dialect
            )

        # Detect materialization or on_schema_change config changes
        if base_node and diff.status == "modified":
            extra_ops: list[DDLOperation] = []
            config_safety = prediction.safety

            base_raw = (base_manifest or {}).get("nodes", {}).get(base_node.node_id, {})
            for field in ("database", "schema", "alias"):
                before = base_raw.get(field, (base_raw.get("config") or {}).get(field))
                after = raw_node.get(field, (raw_node.get("config") or {}).get(field))
                if before != after:
                    extra_ops.append(
                        DDLOperation(
                            f"RELATION CHANGED ({field}): {before} -> {after}; existing incremental history is not moved"
                        )
                    )
                    config_safety = Safety.WARNING

            old_relation = base_raw.get("relation_name")
            new_relation = raw_node.get("relation_name")
            if not extra_ops and old_relation and new_relation and old_relation != new_relation:
                extra_ops.append(
                    DDLOperation(
                        f"RELATION CHANGED (relation_name): {old_relation} -> {new_relation}"
                    )
                )
                config_safety = Safety.WARNING

            if base_node.materialization != node.materialization:
                extra_ops.append(
                    DDLOperation(
                        f"MATERIALIZATION CHANGED: "
                        f"{base_node.materialization} -> {node.materialization}"
                    )
                )
                config_safety = Safety.WARNING
                _log(
                    f"  Config change: materialization "
                    f"{base_node.materialization} -> {node.materialization}"
                )

            base_osc = base_node.on_schema_change or "ignore"
            curr_osc = node.on_schema_change or "ignore"
            if base_osc != curr_osc:
                extra_ops.append(
                    DDLOperation(f"on_schema_change CHANGED: {base_osc} -> {curr_osc}")
                )
                # ignore -> sync_all_columns is especially dangerous
                if curr_osc == "sync_all_columns" and base_osc == "ignore":
                    config_safety = Safety.WARNING
                _log(f"  Config change: on_schema_change {base_osc} -> {curr_osc}")

            if extra_ops:
                # Use the higher severity between config change and DDL prediction
                _severity = {Safety.SAFE: 0, Safety.WARNING: 1, Safety.DESTRUCTIVE: 2}
                final_safety = (
                    config_safety
                    if _severity[config_safety] > _severity[prediction.safety]
                    else prediction.safety
                )
                prediction = _replace(
                    prediction,
                    operations=extra_ops + list(prediction.operations),
                    safety=final_safety,
                )

        # A bare `*` left behind by dbt_utils.star() is not the user's SELECT --
        # it is the macro finding no relation to introspect. Saying so is the
        # difference between "fix your compile target" and "this tool is noisy,
        # add it to ignore_models".
        if prediction.safety == Safety.WARNING and any(
            _star_macro_degraded(text) for text in (current_sql or "", base_sql or "")
        ):
            prediction = _replace(
                prediction,
                operations=[
                    DDLOperation(
                        "SELECT * came from dbt_utils.star() returning nothing -- the "
                        "relation did not exist when this compiled. Compile against an "
                        "environment where it does, or list the columns explicitly."
                    ),
                    *prediction.operations,
                ],
            )

        # A column's type is invisible in compiled SQL unless it is cast
        # explicitly. But when both revisions cast the same column and the two
        # casts differ, that comparison is compiled SQL against compiled SQL --
        # no warehouse involved, which is the objection that kept this out. dbt
        # acts on it: its docs describe sync_all_columns as "inclusive of data
        # type changes". Whether a given change loses data (VARCHAR -> INT) or is
        # a harmless widening (INT -> BIGINT) is not decidable from the SQL, so
        # the verdict is review, never destructive and never safe.
        if diff.status == "modified" and node.materialization not in (
            "table",
            "view",
            "ephemeral",
        ):
            base_casts = (
                extract_cast_types(base_sql, dialect=dialect, table_columns=base_table_columns)
                if base_sql
                else None
            )
            current_casts = (
                extract_cast_types(
                    current_sql, dialect=dialect, table_columns=current_table_columns
                )
                if current_sql
                else None
            )
            if base_casts is not None and current_casts is not None:
                type_ops = [
                    DDLOperation(
                        f"TYPE CHANGED: {base_casts.get(col, 'unknown')} -> {current_casts.get(col, 'unknown')}",
                        col,
                    )
                    for col in sorted(set(base_casts) | set(current_casts))
                    if col in (base_cols or [])
                    and col in (current_cols or [])
                    and base_casts.get(col) != current_casts.get(col)
                ]
                if type_ops:
                    prediction = _replace(
                        prediction,
                        operations=[*type_ops, *prediction.operations],
                        safety=(
                            prediction.safety
                            if prediction.safety == Safety.DESTRUCTIVE
                            else Safety.WARNING
                        ),
                    )
                    _log(f"  Cast type change on {len(type_ops)} column(s)")

        # A clean bill that rests on the manifest fallback is not evidence of
        # safety. schema.yml conventionally documents only the columns you test,
        # and the same incomplete list is substituted on *both* sides -- so an
        # empty diff can equally mean "nothing changed" or "we never looked".
        # Only SAFE is escalated; a real finding still stands on its own. table
        # and view are rebuilt by CREATE OR REPLACE whatever the columns are, so
        # escalating those would be noise with nothing behind it.
        #
        # An enforced contract is the exception, and the reason is the same one
        # read the other way: dbt requires every column to be declared and fails
        # the build otherwise, so the list is not a partial stand-in for the SQL,
        # it is the shape dbt itself checks the SQL against.
        if (
            used_manifest_columns
            and not node.contract_enforced
            and prediction.safety == Safety.SAFE
            and node.materialization not in ("table", "view", "ephemeral")
        ):
            prediction = _replace(
                prediction,
                operations=[
                    DDLOperation("REVIEW REQUIRED (columns came from the manifest, not the SQL)"),
                    *prediction.operations,
                ],
                safety=Safety.WARNING,
            )
            _log("  Verdict rests on manifest columns -- escalated to review required")

        if node.node_id in reenabled_incrementals:
            prediction = _replace(
                prediction,
                safety=worst_safety([prediction.safety, Safety.WARNING]),
                operations=[
                    DDLOperation(
                        "REVIEW REQUIRED (re-enabled incremental model may reuse an existing table)"
                    ),
                    *prediction.operations,
                ],
            )
        predictions.append(prediction)
        model_node_ids[diff.model_name] = node.node_id
        model_cols[diff.model_name] = (base_cols, current_cols)

    # 3b. Batch downstream computation (memoized, avoids redundant BFS)
    cascade_child_map = (
        _cascade_child_map(
            child_map,
            manifest,
            base_manifest,
            node_id_index,
            current_paths,
            manifest_path,
            dialect,
            results,
        )
        if predictions
        else child_map
    )
    all_downstream = find_downstream_batch(list(model_node_ids.values()), cascade_child_map)

    # 3c. A partial compile can leave older test files beside current model SQL.
    # Omit unverified files: cascade then reports data_test_unreadable only when
    # that test's SQL is needed, without blocking unrelated selected models.
    test_sql_index = {f.stem: f for f in iter_non_model_sql(current_compiled, model_dirs)}
    invocation = (manifest.get("metadata") or {}).get("invocation_id")
    for nid, raw in manifest.get("nodes", {}).items():
        if not nid.startswith("test."):
            continue
        name = raw.get("name") or nid.split(".")[-1]
        path = test_sql_index.get(name)
        if path is not None and not _compiled_input_is_current(
            nid, raw, path, manifest_path, invocation, results
        ):
            del test_sql_index[name]

    @cache
    def set_width_mismatch_of(name: str) -> tuple[int, int] | None:
        if name in already_changed or name not in base_paths:
            return None
        try:
            sql = _read_diff_sql(None, current_paths.get(name))
        except OSError:
            return None
        if sql is None:
            return None
        return new_set_width_mismatch(sql, dialect, base_table_columns, current_table_columns)

    def compare_ephemeral_reads_of(
        child_id: str, parent_id: str
    ) -> tuple[list[str] | None, list[str]]:
        from dbt_plan.columns import compare_inline_ephemeral_reads

        if dialect != "duckdb" or base_manifest is None:
            return None, []
        compiled = []
        for revision, index, paths in (
            (base_manifest, base_node_id_index, base_paths),
            (manifest, node_id_index, current_paths),
        ):
            if (revision.get("metadata") or {}).get("adapter_type") != "duckdb":
                return None, []
            parent, child = index.get(parent_id), index.get(child_id)
            if (
                not parent
                or parent.materialization != "ephemeral"
                or not child
                or child.materialization != "incremental"
            ):
                return None, []
            raw = revision["nodes"][child_id]
            ctes = raw.get("extra_ctes")
            if (
                not isinstance(ctes, list)
                or len(ctes) != 1
                or not isinstance(ctes[0], dict)
                or ctes[0].get("id") != parent_id
            ):
                return None, []
            sql = raw.get("compiled_code")
            path = paths.get(child.name)
            if (
                not isinstance(sql, str)
                or path is None
                or _compiled_input_evidence(child_id, raw, path, None, None) is not True
            ):
                return None, []
            compiled.append(sql)
        return compare_inline_ephemeral_reads(*compiled)

    # 3d. Cascade impact analysis (extracted to predictor module)
    predictions, downstream_map = analyze_cascade_impacts(
        predictions=predictions,
        model_node_ids=model_node_ids,
        model_cols=model_cols,
        all_downstream=all_downstream,
        node_index=node_index,
        base_node_index=base_node_index,
        compiled_sql_index=current_paths,
        child_map=cascade_child_map,
        unit_test_index=build_unit_test_index(manifest),
        data_test_index=build_data_test_index(manifest),
        test_sql_index=test_sql_index,
        base_columns_of=base_table_columns.by_model,
        current_columns_of=current_table_columns.by_model,
        set_width_mismatch_of=set_width_mismatch_of,
        compare_ephemeral_reads_of=compare_ephemeral_reads_of,
        columns_read_of=_make_reference_reader(
            current_paths,
            node_index,
            base_table_columns,
            dialect,
            base_relation_index,
            model_columns=base_table_columns.by_model,
        ),
        star_sources_of=_make_star_sources_resolver(
            base_paths,
            current_paths,
            base_relation_index,
            current_relation_index,
            dialect,
        ),
    )

    @cache
    def downstream_contract_impact(nid: str) -> DownstreamImpact | None:
        dependent = node_id_index[nid]
        sql = _read_diff_sql(None, current_paths.get(dependent.name))
        columns = (
            extract_columns(sql, dialect=dialect, table_columns=current_table_columns)
            if sql
            else None
        )
        contract = apply_contract(
            DDLPrediction(
                dependent.name,
                dependent.materialization,
                dependent.on_schema_change,
                Safety.SAFE,
            ),
            dependent,
            columns,
            extract_cast_types(sql, dialect=dialect, table_columns=current_table_columns)
            if sql
            else None,
            dialect,
        )
        if contract.safety == Safety.SAFE:
            return None
        return DownstreamImpact(
            dependent.name,
            dependent.materialization,
            dependent.on_schema_change,
            risk="contract_violation",
            reason="; ".join(op.operation for op in contract.operations),
            waiver_allowed=contract.known_operations,
        )

    # A contract on an unchanged downstream SELECT * can break when upstream
    # columns change. Resolve its SQL independently of its declared contract.
    for pos, prediction in enumerate(predictions):
        impacts = list(prediction.downstream_impacts)
        for nid in all_downstream.get(model_node_ids.get(prediction.model_name), []):
            dependent = node_id_index.get(nid)
            if dependent is None or not dependent.contract_enforced:
                continue
            if impact := downstream_contract_impact(nid):
                impacts.append(impact)
        if len(impacts) != len(prediction.downstream_impacts):
            predictions[pos] = _replace(
                prediction,
                own_safety=prediction.own_verdict,
                downstream_impacts=impacts,
                safety=prediction.safety
                if prediction.safety == Safety.DESTRUCTIVE
                else Safety.WARNING,
            )

    predictions = attach_downstream_exposures(
        predictions=predictions,
        model_node_ids=model_node_ids,
        all_downstream=all_downstream,
        child_map=cascade_child_map,
        exposure_index=build_exposure_index(manifest),
        model_cols=model_cols,
    )
    # Report active models without SQL through the existing input refusal. Keep
    # the file-diff predictions for the legacy gate and its cascade acknowledgements.
    report_predictions = [pred for pred in predictions if pred.model_name not in uncompiled_names]
    for pred in report_predictions:
        if pred.downstream_impacts:
            _log(f"  Cascade impacts for {pred.model_name}: {len(pred.downstream_impacts)}")
        if pred.downstream_exposures:
            _log(f"  Downstream exposures for {pred.model_name}: {len(pred.downstream_exposures)}")

    # 4. Format output
    check_result = CheckResult(
        report_predictions,
        downstream_map,
        parse_failures,
        skipped_models,
        uncompiled_models,
        stale_sources,
        acknowledge_models=config.acknowledge_models,
        baseline_problem=baseline_problem,
        max_cascade_lines=config.max_cascade_lines,
        analysis=analysis,
        ambiguous_resources=_ambiguous_acknowledgement_names(manifest, base_manifest or {}),
        ignored_models=sorted(ignored_models),
        unmatched_ignore_models=unmatched_ignore_models,
    )
    # Some resource rules return before predict_ddl computes column deltas.
    # Enrich only the transport copy with a proven SQL diff, leaving analysis
    # and model policy unchanged. Manifest fallback/partial sets are not proof.
    fact_predictions = []
    for pred in report_predictions:
        before, after = model_cols.get(pred.model_name, (None, None))
        column_origin = column_evidence.get(pred.model_name)
        if (
            column_origin is not None
            and column_origin.state == "exact"
            and before is not None
            and after is not None
        ):
            pred = _replace(
                pred,
                columns_added=sorted(set(after) - set(before)),
                columns_removed=sorted(set(before) - set(after)),
            )
        fact_predictions.append(pred)
    fact_result = _replace(check_result, predictions=fact_predictions)
    initial = findings_from_result(fact_result, manifest, base_manifest=base_manifest)
    evidence = {}
    for fact in initial:
        # Add proven SQL provenance to independent rules too, but keep their
        # exact rule evidence when complete column data is unavailable.
        if (
            fact.rule_code.startswith("ddl.")
            and fact.source is not None
            and fact.source.unique_id is not None
            and fact.source.name in column_evidence
            and (
                fact.evidence.state != "exact"
                or column_evidence[fact.source.name].state == "exact"
            )
        ):
            uid = fact.source.unique_id
            evidence[(uid, uid, fact.rule_code)] = (
                Evidence("manifest", "unknown", "baseline_model_disabled")
                if uid in reenabled_incrementals and fact.rule_code == "ddl.review_required"
                else column_evidence[fact.source.name]
            )
    check_result.findings = findings_from_result(
        fact_result, manifest, base_manifest=base_manifest, evidence=evidence
    )
    _attach_causal_explanations(check_result, manifest, base_manifest)
    if fmt == "json":
        print(format_json(check_result))
    elif fmt == "github":
        print(format_github(check_result))
    else:
        print(format_text(check_result, color=False if no_color else None))

    # 5. Exit code
    policy_result = _replace(check_result, predictions=predictions)
    return _exit_code_for(policy_result, config.warning_exit_code, config.fail_on)


_CI_WORKFLOW = """\
name: dbt-plan
# dbt-plan itself never connects to your warehouse, but `dbt compile` does.
# That compile runs Jinja and macros authored in the pull request, so treat it
# as running untrusted code with credentials attached:
#
#   * Keep the `pull_request` trigger. NEVER change it to `pull_request_target`
#     -- that hands your warehouse secrets to code from any fork.
#   * Give the CI account the least privilege that still compiles: log in plus
#     USAGE on the warehouse. `dbt compile` reads no tables unless your macros
#     introspect (run_query / get_column_values / get_columns_in_relation).
#   * Fork PRs receive no secrets by design; the Preflight step says so plainly
#     instead of failing later with a confusing driver error.
on:
  # Every PR: custom paths, packages and YAML/Jinja settings can change compiled SQL.
  pull_request: {}

concurrency:
  group: dbt-plan-${{ github.event.pull_request.number }}
  cancel-in-progress: true

jobs:
  plan:
    name: DDL Impact Check
    runs-on: ubuntu-latest
    defaults:
      run:
        shell: bash
    # Results go to the step summary, which needs no token scope.
    permissions:
      contents: read
    # Optional: gate secret access behind a protected environment.
    # environment: dbt-plan-ci

    # Credentials for `dbt compile`. profiles.yml should read these via
    # env_var(). Declaring them here -- rather than interpolating
    # ${{ secrets.* }} inside a `run:` block -- keeps the values out of the
    # command line and out of any script the PR could influence.
    # Non-secret settings (account, user, role) are better kept in `vars`.
    env:
      # Uncomment if profiles.yml lives in the repo root rather than ~/.dbt/.
      # DBT_PROFILES_DIR: ${{ github.workspace }}
      SNOWFLAKE_ACCOUNT: ${{ secrets.SNOWFLAKE_ACCOUNT }}
      SNOWFLAKE_USER: ${{ secrets.SNOWFLAKE_USER }}
      # Key-pair auth; prefer it over a password. Paste the full PEM.
      SNOWFLAKE_PRIVATE_KEY: ${{ secrets.SNOWFLAKE_PRIVATE_KEY }}
      SNOWFLAKE_PRIVATE_KEY_PASSPHRASE: ${{ secrets.SNOWFLAKE_PRIVATE_KEY_PASSPHRASE }}
      # Postgres / Redshift replace the SNOWFLAKE_* lines above with just:
      # PGPASSWORD: ${{ secrets.PGPASSWORD }}
      # BigQuery needs no variable here. Add a google-github-actions/auth step
      # for keyless OIDC, which also requires id-token: write on the job.

    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
          ref: ${{ github.event.pull_request.head.sha }}
          # dbt compile runs PR-authored code -- leave no git token on disk.
          persist-credentials: false

      - uses: actions/setup-python@v5
        with: { python-version: '3.12' }

      # Fail fast and legibly. Change the variable below to whichever one your
      # profiles.yml requires -- or drop this step entirely if you authenticate
      # without a secret, as BigQuery OIDC does.
      - name: Preflight
        run: |
          if [ -z "$SNOWFLAKE_PRIVATE_KEY" ]; then
            echo "::error::dbt compile needs warehouse credentials, but none are set."
            echo "Add them under Settings > Secrets and variables > Actions."
            echo "Fork PRs never receive secrets - run this from a branch in this repo."
            exit 1
          fi

      - name: Install
        run: |
          python -m pip install uv
          # Outside the checkout: switching revisions cannot replace this environment.
          export UV_PROJECT_ENVIRONMENT="$RUNNER_TEMP/dbt-plan-venv"
          if [ -f pyproject.toml ]; then
            if [ -f uv.lock ]; then
              uv sync --locked
            else
              uv sync
              # uv created this untracked lock. Do not let it obstruct checkout
              # of a baseline that does track uv.lock; no existing lock is removed.
              rm -f uv.lock
            fi
          elif [ -f requirements.txt ]; then
            uv venv "$UV_PROJECT_ENVIRONMENT"
            uv pip install --python "$UV_PROJECT_ENVIRONMENT/bin/python" -r requirements.txt
          else
            echo "::error::Add pyproject.toml or requirements.txt with your dbt adapter dependencies."
            exit 3
          fi
          uv pip install --python "$UV_PROJECT_ENVIRONMENT/bin/python" dbt-plan
          if [ ! -x "$UV_PROJECT_ENVIRONMENT/bin/dbt" ]; then
            echo "::error::Project dependencies must install dbt and its adapter. Adjust the Install step for optional dependency groups."
            exit 3
          fi
          # All later steps use these installed commands, without uv run re-syncing.
          echo "$UV_PROJECT_ENVIRONMENT/bin" >> "$GITHUB_PATH"

      - name: Snapshot base
        env:
          BASE_REF: ${{ github.event.pull_request.base.sha }}
        run: |
          git checkout --detach "$BASE_REF"
          dbt compile
          dbt-plan snapshot

      - name: Check current
        id: check
        env:
          HEAD_REF: ${{ github.event.pull_request.head.sha }}
        run: |
          git checkout --detach "$HEAD_REF"
          dbt compile
          code=0
          report="$RUNNER_TEMP/dbt-plan-report.json"
          # The wrapper owns the gate and keeps legacy warning opt-out and acknowledgements.
          # Older pinned packages ignore this environment variable (no new CLI flag).
          export DBT_PLAN_FAIL_ON=warning
          if ! warning_code=$(python -c 'from dbt_plan.config import Config; print(Config.load().warning_exit_code)'); then
            echo "::error::Could not resolve dbt-plan warning policy"
            exit 3
          fi
          case "$warning_code" in
            0) export DBT_PLAN_FAIL_ON=destructive ;;
            1) export DBT_PLAN_WARNING_EXIT_CODE=2 ;; # Code 1 identifies active destructive findings.
          esac
          dbt-plan check --format json > "$report" || code=$?
          # Older releases also used codes 1/2 for execution failures. No report
          # means no verdict, regardless of a user-selected warning policy.
          if ! verdict=$(python - "$report" <<'PY'
          import json, sys
          with open(sys.argv[1], encoding="utf-8") as stream:
              data = json.load(stream)
          if not isinstance(data, dict):
              raise ValueError("report must be an object")
          summary, models = data.get("summary"), data.get("models")
          if not isinstance(summary, dict) or not isinstance(models, list):
              raise ValueError("report needs summary and models")
          levels = ("safe", "warning", "destructive")
          for key in ("total", *levels):
              if type(summary.get(key)) is not int or summary[key] < 0:
                  raise ValueError("invalid summary count")
          counts = dict.fromkeys(levels, 0)
          for model in models:
              if not isinstance(model, dict) or model.get("safety") not in levels:
                  raise ValueError("invalid model safety")
              counts[model["safety"]] += 1
          if summary["total"] != len(models) or any(summary[k] != counts[k] for k in levels):
              raise ValueError("summary does not match models")
          uncertain = False
          for key in ("parse_failures", "skipped_models", "uncompiled_models", "stale_sources"):
              values = data.get(key, [])
              if not isinstance(values, list) or any(not isinstance(v, str) for v in values):
                  raise ValueError("invalid uncertainty list")
              uncertain = uncertain or bool(values)
          if "baseline_problem" in data:
              if not isinstance(data["baseline_problem"], str):
                  raise ValueError("invalid baseline problem")
              uncertain = uncertain or bool(data["baseline_problem"])
          nested = set()
          for model in models:
              impacts = model.get("downstream_impacts", [])
              if not isinstance(impacts, list):
                  raise ValueError("invalid downstream impacts")
              for impact in impacts:
                  if not isinstance(impact, dict) or any(
                      not isinstance(impact.get(key), str) for key in ("model_name", "risk", "reason")
                  ):
                      raise ValueError("invalid downstream impact")
                  nested.add("destructive" if impact["risk"] in ("broken_ref", "inherited_drop") else "warning")
          # The validator ships in the base wheel and imports only the stdlib.
          # Old pinned CLIs have no canonical field and need no new module.
          if "findings" in data or "causal_graph" in data:
              from dbt_plan_mcp.report_validation import validate_report, report_severity
              nested.add(report_severity(validate_report(data)))
          print("destructive" if counts["destructive"] or "destructive" in nested else
                "warning" if counts["warning"] or uncertain or "warning" in nested else "safe")
          PY
          ); then
            echo "::error::dbt-plan did not produce a completed JSON report (exit $code)"
            code=3
          fi
          echo "exit-code=$code" >> "$GITHUB_OUTPUT"
          case "$code" in
            0|1|2) echo "verdict=$verdict" >> "$GITHUB_OUTPUT" ;;
          esac

      - name: Report
        continue-on-error: true
        env:
          CODE: ${{ steps.check.outputs.exit-code }}
        run: |
          case "$CODE" in
            0|1|2) ;;
            *) echo "dbt-plan could not complete (exit $CODE). See the Check current logs." >> "$GITHUB_STEP_SUMMARY"; exit 0 ;;
          esac
          rendered=0
          markdown="$RUNNER_TEMP/dbt-plan-report.md"
          # Match the policy used to capture the JSON report.
          # Older pinned packages ignore this environment variable (no new CLI flag).
          export DBT_PLAN_FAIL_ON=warning
          if ! warning_code=$(python -c 'from dbt_plan.config import Config; print(Config.load().warning_exit_code)'); then
            echo "::error::Could not resolve dbt-plan warning policy"
            exit 3
          fi
          case "$warning_code" in
            0) export DBT_PLAN_FAIL_ON=destructive ;;
            1) export DBT_PLAN_WARNING_EXIT_CODE=2 ;;
          esac
          dbt-plan check --format github > "$markdown" || rendered=$?
          case "$rendered" in
            0|1|2)
              if [ -s "$markdown" ]; then
                cat "$markdown" >> "$GITHUB_STEP_SUMMARY"
                exit 0
              fi ;;
          esac
          # Keep the validated report visible if Markdown rendering fails.
          echo 'Markdown unavailable; original JSON report:' >> "$GITHUB_STEP_SUMMARY"
          cat "$RUNNER_TEMP/dbt-plan-report.json" >> "$GITHUB_STEP_SUMMARY"

      - name: Gate
        if: ${{ !cancelled() && steps.check.outcome == 'success' }}
        env:
          CODE: ${{ steps.check.outputs.exit-code }}
          # warning: block warnings too; never: allow findings, but not execution errors.
          FAIL_ON: destructive
        run: |
          case "$CODE" in
            0|1|2) ;;
            *) echo "::error::dbt-plan execution failed (exit $CODE). Fix the error and rerun."; exit 3 ;;
          esac
          case "$FAIL_ON" in
            never) exit 0 ;;
            destructive) [ "$CODE" != "1" ] || exit 1 ;;
            warning) [ "$CODE" = "0" ] || exit 1 ;;
            *) echo "::error::FAIL_ON must be destructive, warning, or never"; exit 3 ;;
          esac
"""


def _do_ci_setup(args: argparse.Namespace) -> None:
    """Generate a GitHub Actions workflow for dbt-plan CI."""
    project_dir = Path(args.project_dir)
    workflows_dir = project_dir / ".github" / "workflows"
    workflow_path = workflows_dir / "dbt-plan.yml"

    if workflow_path.exists():
        print(
            f"Workflow already exists: {workflow_path}\n"
            "Edit it directly, or delete it and re-run 'dbt-plan ci-setup'.",
            file=sys.stderr,
        )
        sys.exit(ERROR_EXIT_CODE)

    workflows_dir.mkdir(parents=True, exist_ok=True)
    workflow_path.write_text(_CI_WORKFLOW, encoding="utf-8")
    print(f"Created {workflow_path}")
    print("Push this file to enable dbt-plan on every PR.")


_AGENTS_MARKER = "<!-- dbt-plan -->"

_AGENTS_GUIDE = """\
<!-- dbt-plan -->
## dbt-plan

This project uses [dbt-plan](https://github.com/PresentJay/dbt-plan) to catch destructive schema
changes before `dbt run` executes them.

### When to run it

After changing any model SQL, materialization, or `on_schema_change` setting, and before
opening or approving a pull request:

```bash
dbt-plan run --against main
```

`--against main` compares with where this branch left `main`. Without it the baseline is
your last commit, so anything you have already committed -- which, by the time you are
opening a pull request, is most of it -- is not compared at all. Replace `main` with
whatever this repository's default branch is called.

That compiles the baseline and the current state, then compares them. It shells out to
`dbt compile`, so it needs the same warehouse credentials `dbt compile` normally needs.
dbt-plan itself never connects to the warehouse and never runs SQL.

### Reading the result

- `0` — no blocking findings under the configured policy.
- `1` — destructive: a column is being dropped, a model removed, or a downstream
  reference broken.
- `2` — review needed: dbt-plan found a possible build/test failure or could not fully
  assess the change. A human has to look.
- `3` — execution failed: invalid input, a compile/recovery failure, or an internal
  error prevented completion. Fix the error and rerun; there is no completed verdict.

A warning is not automatically a blocker; it means "explain this before merging."

Read the messages as well as the exit code: downstream findings can escalate an otherwise
safe model, and configured exit codes or acknowledged findings can change the exit status.
These messages need different responses:

| Message | What it means | What to do |
|---|---|---|
| "review required" | a model's columns could not be extracted | read that model's SQL yourself |
| "columns came from the manifest, not the SQL" | the SQL was `SELECT *`, so documented columns stood in for it — on both sides, which is why the diff came out empty | give the model an explicit column list, or document its columns fully in `schema.yml` |
| "TYPE CHANGED" | an explicit `CAST` on a column changed between revisions | decide whether the new type can hold the existing data |
| "UNKNOWN materialization" | a materialization dbt-plan has no rule for, with no `on_schema_change` explicitly set by you; dbt's injected default does not count | set `on_schema_change` only if your materialization honours it; otherwise review by hand |
| "REVIEW REQUIRED (materialized_view is driven by on_configuration_change, which dbt-plan does not model)" | a materialized view's schema-change behaviour is outside the prediction rules | review the adapter's `on_configuration_change` behaviour; do not add `on_schema_change` just to silence it |
| "UNKNOWN on_schema_change" | the configured schema-change policy has no prediction rule | check the setting and review the materialization's implementation |
| "MATERIALIZATION CHANGED" / "on_schema_change CHANGED" | the model's configuration changed between revisions | review how the new configuration treats the existing relation |
| "BUILD FAILURE" / "BUILD_FAILURE" | schema drift meets `on_schema_change: fail`, on this model or downstream | resolve the schema drift before building |
| "CONTRACT VIOLATION" | produced columns disagree with an enforced contract's names or explicit cast types | reconcile the SQL and the intended contract; do not disable enforcement to pass |
| "BROKEN_REF" | downstream SQL refers to a column being removed | update the downstream reference together with the schema change |
| "INHERITED_DROP" | an unchanged downstream `SELECT *` inherits a destructive column loss | review and coordinate the downstream drop too |
| "INHERITED_CHANGE" | an unchanged downstream `SELECT *` inherits a change that needs review, or its columns cannot be resolved | inspect the downstream schema and materialization; unchanged SQL does not mean unchanged output |
| "DATA_TEST_FAILURE" | a data test names a dropped column in its metadata or SQL | update the test to match the intended schema change |
| "DATA_TEST_UNREADABLE" | a potentially affected data test has no column metadata or readable compiled SQL to inspect | compile the test and inspect its column references; this is not evidence that it passes |
| "UNIT_TEST_FAILURE" | a unit test's `given` or `expect` fixture names a dropped column | update the fixture and expected output to match the intended change |
| "UNIT_TEST_UNREADABLE" | a potentially affected unit test uses SQL or a fixture whose columns dbt-plan cannot inspect | review those fixture columns by hand |
| "EXPOSURE" | a downstream dashboard or other consumer, with its owner when available; not a failure or an independent severity change | coordinate the schema change with the listed owner |
| "SELECT * came from dbt_utils.star() returning nothing" | the macro could not find its relation when compiling | compile where the relation exists, or list the columns explicitly |
| "target/ may be out of date" | model source files are newer than the manifest | recompile before trusting the report |
| "not found in manifest" | the compiled SQL and the manifest disagree | the manifest is stale — recompile |
| "the compile is incomplete" | a model in the manifest produced no compiled SQL | **fix the compile, then rerun** |

Two of these deserve extra care. The dbt Fusion engine keeps compiling the rest of the DAG
after a node fails, so a broken model leaves a partial `target/` behind while every other
model looks fine — dbt-plan cannot judge what it never received. And a verdict built from
manifest columns is not evidence: `schema.yml` usually documents only the columns you test,
and the same partial list is substituted on both sides, so "no difference" can equally mean
"nothing changed" or "nobody looked".

### What not to do

The failure this tool exists to prevent is a column disappearing without anyone noticing.
These edits will silence a real finding, and none of them makes the change safe:

- Adding the model to `ignore_models` in `.dbt-plan.yml`.
- Switching `on_schema_change` from `sync_all_columns` to `ignore`.
- Adding an uncompiled model to `ignore_models` to clear "the compile is incomplete".
  That model is the one nobody has checked. Fix the compile instead.
- Adding columns to `schema.yml` purely to make "columns came from the manifest" go away.
  Documenting the columns is right; documenting *some* of them is what caused the problem.
  Prefer giving the model an explicit column list instead of `SELECT *`.
- Setting `on_schema_change: ignore` on a custom materialization to clear "UNKNOWN
  materialization". dbt-plan takes that setting at its word, so this converts an honest
  "I do not know" into a confident "safe" without changing what the materialization does.

If a destructive change is intentional, say so in the pull request. Do not edit config to
make the warning disappear.

`RELATION CHANGED` warns that database, schema, or alias moved; existing incremental history is not copied.

A downstream `CONTRACT_VIOLATION` means an upstream change breaks an enforced contract, or its produced columns cannot be established.

### Why a change is judged risky

Risk is materialization crossed with `on_schema_change`:

| Config | Result |
|---|---|
| `table` / `view` | `CREATE OR REPLACE TABLE` / `CREATE OR REPLACE VIEW` — safe before downstream and contract checks |
| `incremental` + `ignore` | NO DDL; changed or unknown columns require review |
| `incremental` + `append_new_columns` | ADD COLUMN only — safe |
| `incremental` + `append_new_columns`, column removed | STALE COLUMNS (not populated) — the old columns remain in the table; review their consumers |
| `incremental` + `fail` | BUILD FAILURE on schema drift — warning |
| `incremental` + `sync_all_columns` | ADD COLUMN and DROP COLUMN — destructive if a column was removed; column reordering alone causes no schema DDL |
| `snapshot` | changed SQL/config in the manifest requires review — warning |
| model deleted | MODEL REMOVED — destructive; an ephemeral model has no physical object |

When dbt-plan cannot extract columns it reports "review required" rather than "safe", and
when it never received a model at all it says so rather than staying quiet. False warnings
are acceptable here; a false all-clear is not.
"""


def _do_agent_setup(args: argparse.Namespace) -> None:
    """Write dbt-plan guidance into the project's AGENTS.md for coding agents."""
    project_dir = Path(args.project_dir)
    path = project_dir / getattr(args, "file", "AGENTS.md")
    path.parent.mkdir(parents=True, exist_ok=True)

    if path.exists():
        content = path.read_text(encoding="utf-8")
        if _AGENTS_MARKER in content:
            print(
                f"{path.name} already has a dbt-plan section: {path}\n"
                "Edit it directly, or delete that section and re-run 'dbt-plan agent-setup'.",
                file=sys.stderr,
            )
            sys.exit(ERROR_EXIT_CODE)
        with path.open("a", encoding="utf-8") as f:
            f.write(("" if content.endswith("\n") else "\n") + "\n" + _AGENTS_GUIDE)
        print(f"Appended dbt-plan section to {path}")
    else:
        path.write_text(f"# {path.name}\n\n{_AGENTS_GUIDE}", encoding="utf-8")
        print(f"Created {path}")
    print(f"Coding agents that read {path.name} will pick this up automatically.")


def _do_run(args: argparse.Namespace) -> int:
    """One-command check: compile baseline, compile current, run check.

    Requires dbt to be installed. Uses git to get the baseline state.
    The compile command can be customized via:
      --compile-command flag, DBT_PLAN_COMPILE_COMMAND env var, or
      compile_command in .dbt-plan.yml (default: "dbt compile").
    The dbt output directory can be customized with --target-dir (default: "target").

    Returns:
        Exit code from check (0=safe, 1=destructive, 2=warning, 3=execution error).
    """
    import shlex
    import subprocess

    from dbt_plan.config import Config
    from dbt_plan.stash import (
        CheckoutError,
        HeadRestoreError,
        StashError,
        borrowed_head,
        clean_worktree,
        merge_base,
        worktree_status,
    )

    project_dir = Path(args.project_dir)
    target_dir = getattr(args, "target_dir", "target")
    fmt = getattr(args, "format", None)
    no_color = getattr(args, "no_color", False)
    verbose = getattr(args, "verbose", False)
    dialect = getattr(args, "dialect", None)
    select = getattr(args, "select", None)
    acknowledge = getattr(args, "acknowledge", None)
    max_cascade_lines = getattr(args, "max_cascade_lines", None)
    against = getattr(args, "against", None)

    if select is not None:
        # Validate syntax before running subprocesses or replacing the baseline.
        # Checks against compiled model names still happen in _do_check.
        _, unsupported = _parse_selection(select)
        if unsupported:
            _report_unsupported_selection(unsupported)
            return ERROR_EXIT_CODE

    # Validate the flag before running subprocesses or replacing the baseline:
    # a negative cap is rejected here, not after the compiler has run and the
    # saved snapshot has been replaced (see #411 review).
    if not _validate_max_cascade_lines(max_cascade_lines):
        return ERROR_EXIT_CODE

    # Resolve compile command: CLI flag > config (env + file)
    config = Config.load(project_dir, fail_on=getattr(args, "fail_on", None))
    compile_command = getattr(args, "compile_command", None) or config.compile_command

    def _log(msg: str) -> None:
        print(f"  [dbt-plan run] {msg}", file=sys.stderr)

    # 0. Verify compile command is available
    try:
        compile_argv = shlex.split(compile_command)
    except ValueError as e:
        print(
            f"Error: invalid compile command: {e}\n"
            f"  Command: {compile_command}\n"
            "  Check for unmatched quotes in compile_command.",
            file=sys.stderr,
        )
        return ERROR_EXIT_CODE
    if not compile_argv:
        print(
            "Error: compile command is empty.\n"
            "  Set compile_command in .dbt-plan.yml or DBT_PLAN_COMPILE_COMMAND env var.\n"
            "  Examples: 'dbt compile', 'uv run dbt compile', 'poetry run dbt compile'",
            file=sys.stderr,
        )
        return ERROR_EXIT_CODE
    executable = Path(compile_argv[0])
    if not executable.is_absolute() and executable.name != compile_argv[0]:
        compile_argv[0] = str((project_dir / executable).absolute())
    try:
        result = subprocess.run(
            [compile_argv[0], "--version"], capture_output=True, cwd=str(project_dir)
        )
    except FileNotFoundError:
        result = None
    if result is not None and result.returncode != 0:
        print(
            f"Error: '{compile_argv[0]} --version' exited with status {result.returncode}.",
            file=sys.stderr,
        )
        for output in (result.stdout, result.stderr):
            if isinstance(output, bytes):
                output = output.decode("utf-8", errors="replace")
            if isinstance(output, str) and output.strip():
                print(output.strip(), file=sys.stderr)
        return ERROR_EXIT_CODE
    if result is None:
        print(
            f"Error: '{compile_argv[0]}' not found.\n"
            f"  Compile command: {compile_command}\n"
            "  Set compile_command in .dbt-plan.yml or DBT_PLAN_COMPILE_COMMAND env var.\n"
            "  Examples: 'uv run dbt compile', 'poetry run dbt compile'",
            file=sys.stderr,
        )
        return ERROR_EXIT_CODE

    _log(f"Compile command: {compile_command}")

    # 1. Check for uncommitted changes
    try:
        git_status = worktree_status(project_dir)
    except FileNotFoundError:
        print(
            "Error: git not found. The 'run' command requires git to manage baseline snapshots.\n"
            "Install git or use the manual workflow: dbt compile → dbt-plan snapshot → dbt-plan check",
            file=sys.stderr,
        )
        return ERROR_EXIT_CODE
    if git_status.returncode != 0:
        print(
            "Error: not a git repository. The 'run' command uses git stash for baseline.\n"
            "Use the manual workflow instead: dbt compile → dbt-plan snapshot → dbt-plan check",
            file=sys.stderr,
        )
        return ERROR_EXIT_CODE
    has_changes = bool(git_status.stdout.strip())

    # 2. Say what the baseline is. Without `--against`, it is your last commit --
    # so a change you already committed is not in the comparison at all, and the
    # only way to notice used to be reading the source.
    baseline_ref = None
    if against:
        try:
            baseline_ref = merge_base(project_dir, against)
        except CheckoutError as e:
            print(f"Error: {e}", file=sys.stderr)
            return ERROR_EXIT_CODE
        _log(f"Baseline: where this branch left {against} ({baseline_ref[:12]})")
    else:
        head = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(project_dir),
        )
        head_id = head.stdout.strip() or "HEAD"
        _log(
            f"Baseline: your last commit ({head_id}). Anything already committed on "
            f"this branch is not compared -- pass --against main for that."
        )

    # 3-4. Borrow a clean tree, and HEAD if asked. Both restores are structural,
    # and HEAD comes back before the stash is popped so the work lands on the
    # tree it came from.
    if has_changes:
        _log("Stashing uncommitted changes...")
    try:
        # Order matters, and `with` gives it for free: borrowed_head exits first,
        # so HEAD is back before the stash is popped.
        with (
            clean_worktree(project_dir, has_changes=has_changes) as stash,
            borrowed_head(project_dir, baseline_ref),
        ):
            _log("Compiling baseline...")
            compile_base = subprocess.run(
                compile_argv,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=str(project_dir),
            )
            if compile_base.returncode != 0:
                diagnostic = "\n".join(
                    output for output in (compile_base.stderr, compile_base.stdout) if output
                )
                print(
                    f"Error: compile failed for baseline:\n{diagnostic}",
                    file=sys.stderr,
                )
                return ERROR_EXIT_CODE

            _log("Saving snapshot...")
            _do_snapshot(argparse.Namespace(project_dir=str(project_dir), target_dir=target_dir))
        if stash.stashed and not stash.restore_failed:
            _log("Restored your changes.")
    except HeadRestoreError as e:
        print(f"Error: {e}", file=sys.stderr)
        return ERROR_EXIT_CODE
    except CheckoutError as e:
        print(
            f"Error: could not check out the baseline: {e}\n"
            "  Your working tree and HEAD are where you left them.",
            file=sys.stderr,
        )
        return ERROR_EXIT_CODE
    except StashError as e:
        print(
            f"Error: could not prepare a clean Git baseline:\n{e}\n"
            "  Check git status and any recovery instructions above before retrying, or use\n"
            "  the manual workflow: dbt compile -> dbt-plan snapshot -> dbt-plan check",
            file=sys.stderr,
        )
        return ERROR_EXIT_CODE

    if stash.restore_failed:
        return ERROR_EXIT_CODE

    # 5. Compile current state
    _log("Compiling current state...")
    compile_curr = subprocess.run(
        compile_argv,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(project_dir),
    )
    if compile_curr.returncode != 0:
        diagnostic = "\n".join(
            output for output in (compile_curr.stderr, compile_curr.stdout) if output
        )
        print(
            f"Error: compile failed for current:\n{diagnostic}",
            file=sys.stderr,
        )
        return ERROR_EXIT_CODE

    # 6. Run check
    _log("Checking for DDL risks...")
    check_args = argparse.Namespace(
        project_dir=str(project_dir),
        target_dir=target_dir,
        base_dir=".dbt-plan/base",
        manifest=None,
        format=fmt,
        no_color=no_color,
        verbose=verbose,
        dialect=dialect,
        select=select,
        acknowledge=acknowledge,
        fail_on=config.fail_on,
        max_cascade_lines=max_cascade_lines,
    )
    return _do_check(check_args)


def _main() -> None:
    _configure_output_streams()
    from dbt_plan import __version__
    from dbt_plan.config import FAIL_ON_CHOICES

    parser = _ArgumentParser(
        prog="dbt-plan",
        description="Static analysis tool that warns about risky DDL changes before dbt run",
        epilog=(
            "quick start:\n"
            "  dbt-plan run               # one command: compile + snapshot + check\n"
            "\n"
            "manual workflow:\n"
            "  dbt compile\n"
            "  dbt-plan snapshot          # save baseline\n"
            "  # ... edit models ...\n"
            "  dbt compile\n"
            "  dbt-plan check             # see what changed\n"
            "\n"
            "project setup:\n"
            "  dbt-plan init              # generate .dbt-plan.yml\n"
            "  dbt-plan ci-setup          # generate GitHub Actions workflow\n"
            "  dbt-plan agent-setup       # tell coding agents how to use dbt-plan\n"
            "\n"
            "exit codes:\n"
            "  0  no blocking findings under the configured policy\n"
            "  1  destructive changes detected\n"
            "  2  review needed (SQL uncertainty or potential build failure)\n"
            "  3  execution failed (invalid input, compile failure, internal error)\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command")
    acknowledge_help = (
        "Comma-separated affected resource names to acknowledge. "
        "Findings on other resources still count. "
        "An empty value clears inherited acknowledgements. "
        "Also settable via DBT_PLAN_ACKNOWLEDGE or acknowledge_models in .dbt-plan.yml."
    )

    # snapshot
    snap = subparsers.add_parser("snapshot", help="Save current compiled state as baseline")
    snap.add_argument("--project-dir", default=".", help="dbt project directory (default: .)")
    snap.add_argument(
        "--target-dir", default="target", help="dbt target directory (default: target)"
    )

    # check
    check = subparsers.add_parser(
        "check", help="Analyze compiled SQL changes and warn about risks"
    )
    check.add_argument("--project-dir", default=".", help="dbt project directory (default: .)")
    check.add_argument(
        "--target-dir", default="target", help="dbt target directory (default: target)"
    )
    check.add_argument(
        "--base-dir",
        default=".dbt-plan/base",
        help="Baseline snapshot directory (default: .dbt-plan/base)",
    )
    check.add_argument(
        "--manifest",
        default=None,
        help="Path to manifest.json (default: {target-dir}/manifest.json)",
    )
    check.add_argument(
        "--format",
        choices=["text", "github", "json"],
        default=None,
        help="Output format: text (terminal), github (markdown), json (programmatic)",
    )
    check.add_argument(
        "--max-cascade-lines",
        type=int,
        default=None,
        metavar="N",
        help=(
            "Cascade impacts printed per model in text/github output (default: 10). "
            "0 means no limit; --format json always carries all of them."
        ),
    )
    check.add_argument(
        "--no-color",
        action="store_true",
        default=False,
        help="Disable colored output (auto-disabled when piped)",
    )
    check.add_argument(
        "-s",
        "--select",
        action="append",
        help=(
            "Union of comma-separated or repeated model selections; optional '+' includes upstream "
            "and/or downstream. Use explicit version names (fct_orders_v2). "
            "Unsupported syntax and unknown names exit 3."
        ),
    )
    check.add_argument(
        "--fail-on",
        choices=FAIL_ON_CHOICES,
        default=None,
        help="Exit policy (CLI > DBT_PLAN_FAIL_ON > fail_on config > legacy warning_exit_code)",
    )
    check.add_argument(
        "--acknowledge",
        default=None,
        metavar="MODELS",
        help=acknowledge_help,
    )
    check.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        default=False,
        help="Show detailed processing info on stderr (directories, columns, skips)",
    )
    check.add_argument(
        "--dialect",
        default=None,
        help=(
            "SQL dialect for parsing. Defaults to the manifest's adapter_type, "
            "then snowflake. Supports any sqlglot dialect."
        ),
    )

    # init
    init_cmd = subparsers.add_parser("init", help="Generate a sample .dbt-plan.yml config file")
    init_cmd.add_argument("--project-dir", default=".", help="dbt project directory (default: .)")

    # stats
    stats_cmd = subparsers.add_parser(
        "stats", help="Analyze project: materializations, schema change settings, SELECT * usage"
    )
    stats_cmd.add_argument("--project-dir", default=".", help="dbt project directory (default: .)")
    stats_cmd.add_argument(
        "--target-dir", default="target", help="dbt target directory (default: target)"
    )
    stats_cmd.add_argument(
        "--manifest",
        default=None,
        help="Path to manifest.json (default: {target-dir}/manifest.json)",
    )
    stats_cmd.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="Output format: text (terminal), json (programmatic)",
    )
    stats_cmd.add_argument(
        "--dialect",
        default=None,
        help=(
            "SQL dialect for parsing. Defaults to the manifest's adapter_type, "
            "then snowflake. Supports any sqlglot dialect."
        ),
    )

    # ci-setup
    ci_cmd = subparsers.add_parser(
        "ci-setup", help="Generate GitHub Actions workflow for dbt-plan CI"
    )
    ci_cmd.add_argument("--project-dir", default=".", help="dbt project directory (default: .)")

    # agent-setup
    agent_cmd = subparsers.add_parser(
        "agent-setup", help="Write dbt-plan guidance into AGENTS.md for coding agents"
    )
    agent_cmd.add_argument("--project-dir", default=".", help="dbt project directory (default: .)")

    agent_cmd.add_argument(
        "--file",
        default="AGENTS.md",
        help="Instruction file to append or create (default: AGENTS.md)",
    )

    # run
    run_cmd = subparsers.add_parser(
        "run",
        help="One-command check: compile baseline → compile current → check (requires dbt)",
    )
    run_cmd.add_argument("--project-dir", default=".", help="dbt project directory (default: .)")
    run_cmd.add_argument(
        "--target-dir",
        default="target",
        help="Output directory produced by the compile command (default: target)",
    )
    run_cmd.add_argument(
        "--format",
        choices=["text", "github", "json"],
        default=None,
        help="Output format (default: text)",
    )
    run_cmd.add_argument(
        "--max-cascade-lines",
        type=int,
        default=None,
        metavar="N",
        help=(
            "Cascade impacts printed per model in text/github output (default: 10). "
            "0 means no limit; --format json always carries all of them."
        ),
    )
    run_cmd.add_argument(
        "--no-color",
        action="store_true",
        default=False,
        help="Disable colored output (auto-disabled when piped)",
    )
    run_cmd.add_argument(
        "--against",
        default=None,
        metavar="REF",
        help=(
            "Compare against where this branch left REF, rather than your last commit. "
            "`--against main` is what 'before you push' usually means: without it, "
            "anything you have already committed is not in the comparison."
        ),
    )
    run_cmd.add_argument(
        "-s",
        "--select",
        action="append",
        help=(
            "Union of comma-separated or repeated model selections; optional '+' includes upstream "
            "and/or downstream. Use explicit version names (fct_orders_v2). "
            "Unsupported syntax and unknown names exit 3."
        ),
    )
    run_cmd.add_argument(
        "--fail-on",
        choices=FAIL_ON_CHOICES,
        default=None,
        help="Exit policy (CLI > DBT_PLAN_FAIL_ON > fail_on config > legacy warning_exit_code)",
    )
    run_cmd.add_argument(
        "--acknowledge",
        default=None,
        metavar="MODELS",
        help=acknowledge_help,
    )
    run_cmd.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        default=False,
        help="Show detailed processing info",
    )
    run_cmd.add_argument(
        "--dialect",
        default=None,
        help="SQL dialect for parsing (default: the manifest's adapter_type)",
    )
    run_cmd.add_argument(
        "--compile-command",
        default=None,
        help="Command to compile dbt project (default: 'dbt compile'). "
        "Relative executable paths start in --project-dir.",
    )

    args = parser.parse_args()
    if getattr(args, "select", None) is not None:
        args.select = ",".join(args.select)

    if args.command is None:
        parser.print_help()
        sys.exit(0)

    if args.command == "init":
        _do_init(args)
    elif args.command == "snapshot":
        _do_snapshot(args)
    elif args.command == "check":
        sys.exit(_do_check(args))
    elif args.command == "stats":
        _do_stats(args)
    elif args.command == "agent-setup":
        _do_agent_setup(args)
    elif args.command == "ci-setup":
        _do_ci_setup(args)
    elif args.command == "run":
        sys.exit(_do_run(args))


def main() -> None:
    """Keep operational and unexpected failures outside the verdict code space.

    Exception deliberately excludes SystemExit and KeyboardInterrupt. Context
    managers in run unwind before this boundary, preserving recovery behavior.
    """
    try:
        try:
            _main()
        finally:
            _flush_stdout()
    except ConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(ERROR_EXIT_CODE)
    except Exception as exc:
        print(f"Error: dbt-plan could not complete ({type(exc).__name__}): {exc}", file=sys.stderr)
        sys.exit(ERROR_EXIT_CODE)


if __name__ == "__main__":
    main()
