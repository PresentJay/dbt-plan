"""Borrow a clean working tree from git, and always give it back.

`dbt-plan run` needs a clean tree to compile a baseline, so it stashes the
user's uncommitted work. That work is the most valuable thing the tool ever
touches, and every step between stashing and restoring can fail -- including
by exiting the process, which several helpers in this package do.

Exposing this as a context manager makes the restore structural: there is no
code path through the `with` block that skips it.
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from shlex import join

STASH_LABEL = "dbt-plan-run-temp"

# Everything in the repository except this project's snapshot directory. `:/` is
# the repository root, so a dbt project in a subdirectory still gets the whole
# tree stashed; the exclusion is relative to the project, which is where the
# snapshot lives.
#
# The snapshot has to stay out. When it is not ignored, `--include-untracked`
# would take it -- and then `dbt-plan run` writes a new one before popping, and the pop
# refuses because the untracked files it holds already exist. The user's real
# work is left in the stash by a command that touched nothing of theirs.
_STASH_PATHSPEC = (":/", ":(exclude).dbt-plan")


class StashError(RuntimeError):
    """The tree could not be stashed, so no clean baseline is possible."""


class CheckoutError(RuntimeError):
    """The baseline ref could not be checked out, so it cannot be compiled."""


class HeadRestoreError(CheckoutError):
    """The original checkout could not be restored after compiling the baseline."""


@dataclass
class StashState:
    """Outcome of the borrow. `restore_failed` means the work is still stashed."""

    ref: str | None = None
    restore_failed: bool = False

    @property
    def stashed(self) -> bool:
        return self.ref is not None


def _git(project_dir: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(project_dir),
    )


def worktree_status(project_dir: Path) -> subprocess.CompletedProcess[str]:
    """List changes Git can see, excluding only this project's snapshot."""
    return _git(
        project_dir, "status", "--porcelain", "--untracked-files=normal", "--", *_STASH_PATHSPEC
    )


def _has_git_index(project_dir: Path) -> bool:
    """Return True only if ``project_dir`` lives inside a Git worktree with an index file."""
    resolved = project_dir.resolve()
    for candidate in (resolved, *resolved.parents):
        dot_git = candidate / ".git"
        if dot_git.is_dir():
            return (dot_git / "index").is_file()
        if dot_git.is_file():
            try:
                content = dot_git.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                return False
            if content.startswith("gitdir:"):
                raw_dir = content.split(":", 1)[1].strip()
                git_dir = Path(raw_dir)
                if not git_dir.is_absolute():
                    git_dir = candidate / git_dir
                return (git_dir / "index").is_file()
            return False
    return False


def hidden_modified_files(project_dir: Path, baseline_ref: str = "HEAD") -> list[str]:
    """Return tracked paths whose ``--assume-unchanged`` flag hides changes vs ``baseline_ref``.

    ``git ls-files -v`` marks ``--assume-unchanged`` entries with a lowercase status
    character (e.g. ``h``), while sparse-checkout / ``--skip-worktree`` entries use
    uppercase ``S``. Leaving ``S`` alone avoids flagging or writing into sparse
    paths; only lowercase entries are compared read-only against ``baseline_ref``.
    """
    if not _has_git_index(project_dir):
        return []
    top = _git(project_dir, "rev-parse", "--show-toplevel")
    if top.returncode != 0:
        return []
    repo_root = Path(top.stdout.removesuffix("\n"))
    listed = subprocess.run(
        ["git", "ls-files", "-v", "-z"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",
        cwd=str(repo_root),
    )
    if listed.returncode != 0:
        return []

    hidden: list[str] = []
    for entry in listed.stdout.split("\0"):
        if len(entry) < 3 or entry[1] != " ":
            continue
        tag, rel_path = entry[0], entry[2:]
        if not tag.islower():
            continue
        work_path = repo_root / rel_path
        work_bytes = work_path.read_bytes() if work_path.is_file() else None
        base = subprocess.run(
            ["git", "cat-file", "blob", f"{baseline_ref}:{rel_path}"],
            capture_output=True,
            cwd=str(repo_root),
        )
        if base.returncode == 0:
            if work_bytes is None or work_bytes != base.stdout:
                hidden.append(rel_path)
            continue
        idx = subprocess.run(
            ["git", "cat-file", "blob", f":{rel_path}"],
            capture_output=True,
            cwd=str(repo_root),
        )
        if idx.returncode == 0 and (work_bytes is None or work_bytes != idx.stdout):
            hidden.append(rel_path)
    return hidden


def _check_pending_operation(project_dir: Path) -> None:
    result = _git(project_dir, "rev-parse", "--absolute-git-dir")
    if result.returncode != 0:
        raise StashError(result.stderr.strip() or "could not inspect the working tree's Git state")
    git_dir = Path(result.stdout.removesuffix("\n"))
    for marker, operation in (
        ("MERGE_HEAD", "merge"),
        ("CHERRY_PICK_HEAD", "cherry-pick"),
        ("REVERT_HEAD", "revert"),
        ("rebase-merge", "rebase"),
        ("rebase-apply", "rebase or am"),
        ("sequencer", "cherry-pick or revert"),
    ):
        if (git_dir / marker).exists():
            raise StashError(f"Git {operation} in progress. Finish or abort it before retrying.")


def current_stash_ref(project_dir: Path) -> str | None:
    """Commit id of the stash entry on top, so we can restore that exact one."""
    rev = _git(project_dir, "rev-parse", "stash@{0}")
    return (rev.stdout.strip() or None) if rev.returncode == 0 else None


def _restore(project_dir: Path, ref: str) -> bool:
    """Pop the entry we pushed. Returns True if the user's work is still stashed.

    Popping by position would restore whatever happens to be on top, which may
    be a stash the user made themselves. Verify identity first, and if the pop
    fails, say so loudly with the recovery command -- silence here reads as
    "your changes are gone".
    """
    if current_stash_ref(project_dir) != ref:
        print(
            "Error: the stash entry dbt-plan created is no longer on top, so it "
            "was not restored automatically.\n"
            f"  Your changes are saved as commit {ref[:12]}.\n"
            f"  Recover with: git stash apply --index {ref}",
            file=sys.stderr,
        )
        return True

    pop = _git(project_dir, "stash", "pop", "--index")
    if pop.returncode != 0:
        print(
            "Error: could not restore your stashed changes:\n"
            f"{pop.stderr.strip()}\n"
            "  Your work is NOT lost -- it is still in the stash.\n"
            "  Inspect git status before retrying the restore.\n"
            f"  Recover with: git stash apply --index {ref}",
            file=sys.stderr,
        )
        return True
    return False


@contextmanager
def clean_worktree(project_dir: Path, *, has_changes: bool) -> Iterator[StashState]:
    """Stash uncommitted work for the duration of the block, then restore it.

    Raises StashError if the stash fails, after attempting recovery when a new
    stash was created. Callers must not continue after a failed push: its tree
    cannot be trusted as a clean baseline. Only a newly created entry belongs
    to this operation; a no-op push must never consume the user's prior stash.
    """
    _check_pending_operation(project_dir)
    state = StashState()
    if has_changes:
        # An ignored directory is already excluded by --include-untracked.
        # Adding its exclusion pathspec can make Git save a stash, mutate the
        # index, then fail. Keep :/ so nested projects still borrow the whole repo.
        ignored = _git(project_dir, "check-ignore", "-q", ".dbt-plan/")
        if ignored.returncode not in (0, 1):
            raise StashError(ignored.stderr.strip() or "could not check snapshot ignore rules")
        pathspec = _STASH_PATHSPEC[:1] if ignored.returncode == 0 else _STASH_PATHSPEC
        previous = current_stash_ref(project_dir)
        push = _git(
            project_dir,
            "stash",
            "push",
            "-m",
            STASH_LABEL,
            "--include-untracked",
            "--",
            *pathspec,
        )
        current = current_stash_ref(project_dir)
        if current is not None and current != previous:
            state.ref = current
        if push.returncode != 0:
            # A failed push may already have saved and moved the user's work.
            # Never compile that uncertain tree; attempt to put it back first.
            detail = push.stderr.strip() or push.stdout.strip() or "git stash push failed"
            if state.ref is not None:
                state.restore_failed = _restore(project_dir, state.ref)
                detail += (
                    "\n  A stash was created before the failure; automatic restore failed."
                    if state.restore_failed
                    else "\n  The saved changes and index were restored."
                )
            raise StashError(detail)

    try:
        if has_changes:
            remaining = worktree_status(project_dir)
            if remaining.returncode != 0:
                raise StashError(remaining.stderr.strip() or "could not verify the stashed tree")
            if remaining.stdout.strip():
                raise StashError(
                    "git stash left changes in the working tree:\n" + remaining.stdout.rstrip()
                )
        yield state
    except HeadRestoreError as exc:
        if state.ref is not None:
            state.restore_failed = True
            raise HeadRestoreError(
                f"{exc}\n"
                "  Your changes are still in the stash. After restoring HEAD, run:\n"
                f"  git stash apply --index {state.ref}"
            ) from exc
        raise
    finally:
        if state.ref is not None and not state.restore_failed:
            state.restore_failed = _restore(project_dir, state.ref)


def _current_head(project_dir: Path) -> tuple[str, bool] | None:
    """Return the branch name or commit, and whether HEAD is detached."""
    branch = _git(project_dir, "symbolic-ref", "--quiet", "HEAD")
    if branch.returncode == 0 and (ref := branch.stdout.strip()):
        return ref.removeprefix("refs/heads/"), False
    commit = _git(project_dir, "rev-parse", "HEAD")
    return (commit.stdout.strip(), True) if commit.returncode == 0 else None


def merge_base(project_dir: Path, ref: str) -> str:
    """Where this branch left `ref`, which is the baseline "before you push" means.

    Comparing against the tip of `ref` instead would fold in everything other
    people merged while the branch was open, and report their columns as yours.
    """
    exists = _git(project_dir, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    if exists.returncode != 0:
        raise CheckoutError(
            f"'{ref}' is not a commit in this repository.\n"
            f"  If it is a remote branch, fetch it first: git fetch origin {ref}"
        )
    base = _git(project_dir, "merge-base", "HEAD", ref)
    if base.returncode != 0 or not base.stdout.strip():
        raise CheckoutError(
            f"HEAD and '{ref}' have no common ancestor, so there is no branch point "
            f"to compare against."
        )
    return base.stdout.strip()


@contextmanager
def borrowed_head(project_dir: Path, ref: str | None) -> Iterator[str | None]:
    """Detach at `ref` for the duration of the block, then put HEAD back.

    Same reasoning as `clean_worktree`, one level up: moving someone's HEAD is
    the second most valuable thing this tool touches, and the way back has to be
    structural rather than a line at the end of a function that can be skipped.

    `ref` of None does nothing at all, which is the default `dbt-plan run` path --
    no checkout, no risk, and the caller needs no branch for it.

    Nest this *inside* `clean_worktree`. The order matters: HEAD is restored
    before the stash is popped, so the work lands on the tree it came from.
    """
    if ref is None:
        yield None
        return

    original_head = _current_head(project_dir)
    if original_head is None:
        raise CheckoutError("could not read HEAD, so there is nothing to come back to")
    original, detached = original_head

    try:
        # A branch can have the same name as a commit hash. ^0 asks Git for the commit.
        checkout = _git(
            project_dir,
            "checkout",
            "--detach",
            "--quiet",
            "--no-overwrite-ignore",
            f"{ref}^0",
            "--",
        )
        if checkout.returncode != 0:
            raise CheckoutError(checkout.stderr.strip())
        yield ref
    finally:
        # A failing post-checkout hook can leave HEAD moved even on checkout error.
        if _current_head(project_dir) != original_head:
            restore_args = ("--detach", f"{original}^0") if detached else (original,)
            back = _git(project_dir, "checkout", "--quiet", *restore_args, "--")
            if back.returncode != 0 or _current_head(project_dir) != original_head:
                detail = back.stderr.strip() or "checkout completed at a different HEAD"
                raise HeadRestoreError(
                    f"could not return HEAD to {original}:\n{detail}\n"
                    f"  Recover with: {join(('git', 'checkout', *restore_args, '--'))}"
                )
