"""Version control for the *project* workspace.

The workflow repository is target-independent and must never receive project
artifacts (the generated compiler, target facts, corpora or state).  This
adapter commits only inside the project root passed to the engine, and refuses
to commit when that root is the workflow repository itself.

Commits are triggered by the state machine, not by an agent: task start,
task completion, task failure, phase transitions, reviews, replans and final
validation.  Gate passes become tags, so ``gate-G4-pass`` … ``gate-G8-pass``
always name the last known-good commit and a failure can be bisected.

No target knowledge lives here; ``git`` is ordinary tooling.
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import List, Optional, Sequence

from .handoff import _atomic_write_text

#: Deterministic identity so commits do not depend on global configuration.
_IDENTITY: Sequence[str] = (
    "-c", "user.name=compiler-workflow",
    "-c", "user.email=workflow@localhost",
)

def _env_int(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default
    return value if value >= 0 else default


def _env_float(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default
    return value if value >= 0 else default


#: A concurrent writer holds ``.git/index.lock`` for a moment (state writes,
#: task/phase commits and `add_fact` can overlap).  The loser's write must not be
#: dropped: a locked index is retried with a short bounded backoff, then failed.
#: The values are parsed tolerantly: a malformed env var must not stop the CLI
#: from starting (B30).
LOCK_RETRY_ATTEMPTS = _env_int("WORKFLOW_VCS_LOCK_RETRIES", 6)
LOCK_RETRY_DELAY_SECONDS = _env_float("WORKFLOW_VCS_LOCK_DELAY", 0.5)


class VcsError(RuntimeError):
    pass


def available() -> bool:
    """True when a version-control executable is present."""
    return shutil.which("git") is not None


def is_repo(root: Path | str) -> bool:
    return (Path(root) / ".git").exists()


def guard(root: Path | str, workflow_root: Path | str) -> bool:
    """True when commits are allowed for this project root.

    The workflow repository must stay free of project code, so a commit whose
    root is that repository is refused.
    """
    try:
        return Path(root).resolve() != Path(workflow_root).resolve()
    except OSError:  # pragma: no cover - defensive
        return False


def _is_lock_contention(text: str) -> bool:
    """True when git refused because another writer holds the index/lock."""
    lowered = text.lower()
    return ("index.lock" in lowered or "unable to create" in lowered
            or "another git process" in lowered or "file exists" in lowered
            and ".lock" in lowered)


def _git(root: Path | str, args: Sequence[str], check: bool = True):
    """Run one git command, retrying a locked index instead of dropping the write.

    A bare failure here was how concurrent state-mutating tool calls lost their
    recorded state (``index.lock: File exists`` aborted ``git add``).
    """
    last = None
    for attempt in range(LOCK_RETRY_ATTEMPTS + 1):
        last = subprocess.run(
            ["git", *_IDENTITY, *args],
            cwd=str(root), capture_output=True, text=True, check=False, timeout=30,
        )
        if last.returncode == 0:
            return last
        if attempt >= LOCK_RETRY_ATTEMPTS or not _is_lock_contention(last.stdout + last.stderr):
            break
        time.sleep(LOCK_RETRY_DELAY_SECONDS * (attempt + 1))
    if check and last is not None and last.returncode != 0:
        raise subprocess.CalledProcessError(
            last.returncode, last.args, output=last.stdout, stderr=last.stderr)
    return last


def head(root: Path | str) -> Optional[str]:
    if not available() or not is_repo(root):
        return None
    out = _git(root, ["rev-parse", "HEAD"], check=False)
    return (out.stdout.strip() or None) if out.returncode == 0 else None


#: Returned by :func:`changed_paths` when the probe itself failed: unknown
#: evidence is not a clean tree, and callers that filter workflow paths must not
#: mistake this sentinel for a changed program file.
CHANGED_PATHS_UNKNOWN = "<unable to inspect revision or working tree>"


def changed_paths(root: Path | str, revision: str) -> set:
    """Paths changed (committed, staged, unstaged or untracked) since ``revision``.

    Used for task-completion attribution: a task whose declared outputs did not
    change since it started is a warning, not a silent success.  Several git
    views are merged so a path is never missed because it happens to be staged
    or already committed.
    """
    # Unknown evidence is not a clean tree.  A sentinel remains meaningful to
    # all callers (audit, validation, attribution), which filter only known
    # workflow paths.  NUL-delimited names preserve whitespace and renames.
    unknown = {CHANGED_PATHS_UNKNOWN}
    if not revision or not available() or not is_repo(root):
        return unknown
    try:
        resolved = _git(root, ["rev-parse", "--verify", "--end-of-options",
                               f"{revision}^{{commit}}"], check=False)
        if resolved.returncode != 0:
            return unknown
        commit_id = resolved.stdout.strip()
        if not commit_id:
            return unknown
        names = set()
        for args in (["diff", "--no-renames", "--name-only", "-z", commit_id, "--"],
                     ["diff", "--no-renames", "--name-only", "-z", commit_id, "HEAD", "--"],
                     ["diff", "--no-renames", "--cached", "--name-only", "-z", "--"],
                     ["ls-files", "--others", "--exclude-standard", "-z"]):
            out = _git(root, args, check=False)
            if out.returncode != 0:
                return names | unknown
            names.update(name for name in out.stdout.split("\0") if name)
        return names
    except (OSError, subprocess.SubprocessError):
        return unknown


def commit_paths(root: Path | str, title: str, paths: Sequence[str],
                 body: str = "") -> Optional[str]:
    """Commit only the supplied workflow bookkeeping paths.

    Operator/audit bookkeeping must not sweep unrelated compiler WIP into a
    commit.  The normal engine commit remains broad at task boundaries; this
    narrow variant is for commands that promise to record only workflow state.
    """
    if not available() or not is_repo(root):
        return None
    clean = [str(path) for path in paths if str(path).strip()]
    if not clean:
        return head(root)
    # Do not use a normal `git commit` here: the index may contain compiler
    # WIP deliberately staged by an agent.  `commit --only` keeps that WIP in
    # the index and commits only the bookkeeping paths requested by the caller.
    _git(root, ["add", "--", *clean])
    staged = _git(root, ["diff", "--cached", "--name-only", "--", *clean],
                  check=False).stdout.strip()
    working = _git(root, ["diff", "--name-only", "--", *clean],
                   check=False).stdout.strip()
    untracked = _git(root, ["ls-files", "--others", "--exclude-standard", "--", *clean],
                     check=False).stdout.strip()
    if not staged and not working and not untracked:
        return head(root)
    args = ["commit", "--only", "-m", title, "--", *clean]
    if body:
        # git accepts message options before the path separator only.
        args = ["commit", "--only", "-m", title, "-m", body, "--", *clean]
    proc = _git(root, args, check=False)
    if proc.returncode != 0:
        text = proc.stdout + proc.stderr
        if "nothing to commit" in text:
            return head(root)
        raise VcsError(text.strip() or "version-control commit failed")
    return head(root)


#: Never staged by the engine's task-boundary commit, wherever they appear.
#: The working tree keeps them; only the history stays free of them.  A run
#: committed 3038 files (70 MB) of evidence dumps, scan outputs, worker bundles,
#: object files and logs next to 133 files of compiler code.
SKIP_DIR_PARTS = frozenset({".workflow", "__pycache__", ".pytest_cache", ".mypy_cache",
                            "build", "cache", "node_modules", "runs", "out", "tmp", "scratch"})
SKIP_SUFFIXES = frozenset({".o", ".obj", ".so", ".a", ".bin", ".elf", ".exe", ".out",
                           ".log", ".pyc", ".pyo", ".tar", ".gz", ".tgz", ".zip", ".xz",
                           ".core", ".dump", ".tmp", ".swp"})
SKIP_NAMES = frozenset({".env", "core", ".gitignore.lock"})
#: One-off scripts dropped at the project root (repro_*.py, probe.sh, t.c) are
#: scratch; a test worth keeping belongs under tests/.
ROOT_SCRATCH_SUFFIXES = frozenset({".py", ".sh", ".c", ".cc", ".cpp", ".s", ".S", ".ll"})
MAX_STAGE_BYTES = 1_000_000
#: Workflow state files at the top of docs/compiler-agent/ stay committable at
#: any size; its subdirectories follow the same rules as everything else.
STATE_PREFIX = "docs/compiler-agent/"
SKIPPED_RECORD = "docs/compiler-agent/UNCOMMITTED.json"


def _status_entries(root: Path | str) -> List[tuple]:
    """(code, path) for every change git reports, untracked files expanded."""
    proc = _git(root, ["status", "--porcelain", "-z", "--untracked-files=all"], check=False)
    fields = proc.stdout.split("\0")
    out, i = [], 0
    while i < len(fields):
        entry = fields[i]
        i += 1
        if len(entry) < 4:
            continue
        code, path = entry[:2], entry[3:]
        if code[0] in "RC":          # rename/copy: the next field is the source
            i += 1
        out.append((code, path))
    return out


def skip_reason(root: Path | str, rel: str, code: str = "??") -> str:
    """Why the engine commit leaves ``rel`` out; ``""`` when it is committable."""
    path = Path(rel)
    full = Path(root) / rel
    if "D" in code or not full.exists():
        return ""                    # deletions are always recorded
    if path.name in SKIP_NAMES or path.name.startswith(("core.", "vgcore.")):
        return "runtime file"
    if any(part in SKIP_DIR_PARTS for part in path.parts[:-1]):
        return "generated directory"
    if path.suffix.lower() in SKIP_SUFFIXES:
        return "build output, log or archive"
    if code == "??" and len(path.parts) == 1 and path.suffix in ROOT_SCRATCH_SUFFIXES:
        return "root-level scratch script (keep tests under tests/)"
    state_file = rel.startswith(STATE_PREFIX) and "/" not in rel[len(STATE_PREFIX):]
    try:
        size = full.stat().st_size
    except OSError:
        return ""
    if size > MAX_STAGE_BYTES and not state_file:
        return f"larger than {MAX_STAGE_BYTES // 1_000_000} MB"
    try:
        with full.open("rb") as handle:
            if b"\0" in handle.read(8192):
                return "binary"
    except OSError:
        return ""
    return ""


def commit(root: Path | str, title: str, body: str = "") -> Optional[str]:
    """Stage what belongs in history and commit; return the new commit id.

    Not ``git add -A``: generated directories, build outputs, logs, archives,
    binaries, files over 1 MB and root-level scratch scripts stay in the working
    tree but out of the commit.  They are listed in
    ``docs/compiler-agent/UNCOMMITTED.json`` so the manager can see them; nothing
    is refused or deleted.  Returns ``None`` when there is no repository.
    """
    if not available() or not is_repo(root):
        return None
    stage, skipped = [], []
    for code, rel in _status_entries(root):
        if rel == SKIPPED_RECORD:
            continue
        reason = skip_reason(root, rel, code)
        if reason:
            try:
                size = (Path(root) / rel).stat().st_size
            except OSError:
                size = 0
            skipped.append({"path": rel, "reason": reason, "bytes": size})
        else:
            stage.append(rel)
    _record_skipped(root, skipped)
    record = Path(root) / SKIPPED_RECORD
    if record.exists():
        stage.append(SKIPPED_RECORD)
    for start in range(0, len(stage), 200):
        _git(root, ["add", "-A", "--", *stage[start:start + 200]])
    staged = _git(root, ["diff", "--cached", "--name-only"], check=False).stdout.strip()
    if not staged:
        return head(root)
    args = ["commit", "-m", title]
    if body:
        args += ["-m", body]
    proc = _git(root, args, check=False)
    if proc.returncode != 0:
        text = (proc.stdout + proc.stderr)
        if "nothing to commit" in text:
            return head(root)
        raise VcsError(text.strip() or "version-control commit failed")
    return head(root)


def _record_skipped(root: Path | str, skipped: List[dict]) -> None:
    path = Path(root) / SKIPPED_RECORD
    if not skipped and not path.exists():
        return
    skipped.sort(key=lambda row: -row["bytes"])
    data = {"count": len(skipped), "bytes": sum(r["bytes"] for r in skipped),
            "largest": skipped[:3], "paths": [r["path"] for r in skipped[:200]]}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(path, json.dumps(data, indent=1) + "\n")
    except OSError:
        pass


def uncommitted_summary(root: Path | str) -> dict:
    try:
        data = json.loads((Path(root) / SKIPPED_RECORD).read_text())
    except (OSError, ValueError):
        return {"count": 0}
    return {"count": data.get("count", 0), "largest": data.get("largest", [])}


def tag(root: Path | str, name: str) -> None:
    """Force a tag at the current commit (name a known-good state)."""
    if available() and is_repo(root):
        _git(root, ["tag", "-f", name], check=False)


#: Generated crash artifacts a project must never commit (a 72 MiB core dump was
#: once tracked because the ignore list had no crash pattern).  The patterns are
#: anchored or digit-suffixed so they cannot swallow legitimate source such as
#: ``compiler/core.py`` or ``tests/core.json`` (B27).  Workflow locks are
#: runtime sidecars and must not be committed: ``.gitignore.lock`` is the lock
#: ``ensure_ignores`` takes, and leaving it unignored let it be committed.
DEFAULT_IGNORES: Sequence[str] = ("/core", "/core.[0-9]*", "vgcore.[0-9]*",
                                  "/.gitignore.lock",
                                  "docs/compiler-agent/state.lock",
                                  "docs/compiler-agent/DEBUG_MEMORY.lock",
                                  # runtime output: jobs, scratch, caches, builds, logs
                                  "/.workflow/", "__pycache__/", "*.py[cod]", ".pytest_cache/",
                                  "build/", "*.o", "*.so", "*.a", "*.log", "/.env",
                                  # regenerable workflow bulk (bundles, evidence dumps, scans)
                                  "docs/compiler-agent/TASK_INPUTS/",
                                  "docs/compiler-agent/TASK_EVIDENCE/",
                                  "docs/compiler-agent/SCAN_*/",
                                  "docs/compiler-agent/target-material/sources/",
                                  "docs/compiler-agent/optimizations/**/evidence/")

#: Crash artifacts removed from the project root at phase boundaries.  Anchored
#: on the root or digit-suffixed, so a source file like ``compiler/core.py`` is
#: never a match.
CRASH_ARTIFACTS: Sequence[str] = ("core", "core.[0-9]*", "vgcore.[0-9]*")


def remove_crash_artifacts(root: Path | str) -> List[str]:
    """Delete generated crash dumps at the project root; never a source file.

    Crash artifacts are git-ignored but not bounded: a run left two 629 MB
    ``vgcore.*`` files in the tree.  Only the root is scanned, only files are
    removed, and the patterns cannot match ``compiler/core.py``.
    """
    base = Path(root)
    removed: List[str] = []
    for pattern in CRASH_ARTIFACTS:
        for path in base.glob(pattern):
            if not path.is_file():
                continue
            try:
                path.unlink()
                removed.append(path.name)
            except OSError:
                continue
    return removed


def ensure_ignores(root: Path | str, patterns: Sequence[str] = DEFAULT_IGNORES) -> List[str]:
    """Ensure the project ignores generated crash artifacts; return added patterns.

    Idempotent, and it never rewrites a project's own ignore rules: only the
    missing crash patterns are appended, under a comment that says why.  The
    read-modify-write runs under an exclusive lock and replaces the file
    atomically, so two launchers cannot lose each other's append (B22).
    """
    path = Path(root) / ".gitignore"
    lock_path = Path(root) / ".gitignore.lock"
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return []
    try:
        with lock_path.open("a+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                return _ensure_ignores_locked(path, patterns)
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        return []


def _ensure_ignores_locked(path: Path, patterns: Sequence[str]) -> List[str]:
    try:
        text = path.read_text() if path.exists() else ""
    except OSError:
        return []
    have = {line.strip() for line in text.splitlines()}
    missing = [pattern for pattern in patterns if pattern not in have]
    if not missing:
        return []
    if text and not text.endswith("\n"):
        text += "\n"
    text += ("# generated by the workflow: crash dumps, runtime output and regenerable bulk\n"
             + "\n".join(missing) + "\n")
    _atomic_write_text(path, text)
    return missing
