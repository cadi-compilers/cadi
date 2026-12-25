"""The cross-project audit memory: a versioned, advisory defect knowledge base.

The audit agent does not only diagnose one project; it accumulates **defect
patterns** that passed every gate, so the next project can avoid them.  That
base is separate from a project's own artifacts and is *versioned*: a run
records which version it consumed, so the audit stays reproducible.

Everything here is data, not workflow procedure: the engine reads the base only
to build an audit input.  Two rules are enforced on every write:

1. **No provenance, no entry** — an entry must carry a ``source`` and
   ``evidence``.
2. **The retrieval key stays generic** — the ``abstraction`` field (what
   matching uses) must name no target value.  ``source`` and ``evidence`` are
   opaque citations and may name exact files and commits.

The base lives at ``<workflow-root>/audit-memory/`` (``memory.json`` plus its
rendered ``MEMORY.md``).

**Several runs share it at once** (it is mounted read-write into every
container), so a write is a *concurrent* critical section, not a private one:

- every mutation holds an exclusive :func:`_locked` lock over the base and
  re-reads it inside the lock, so two runs cannot both append from the same
  version and lose one of the entries, nor allocate the same id;
- both files are replaced **atomically** (temp file + ``os.replace``), so a
  crash or an interleaved reader never sees a truncated file;
- the previous file is kept as ``memory.json.bak``, and a corrupt base is
  **never** read as "no memory yet" — that is how one bad write would silently
  erase the whole cross-project knowledge base.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import time
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Sequence

from .independence import find_target_tokens
from .handoff import _atomic_write_text
from . import memory_search

MEMORY_DIRNAME = "audit-memory"
MEMORY_FILENAME = "memory.json"
RENDER_FILENAME = "MEMORY.md"

#: The previous base, kept so a corrupt write can be recovered instead of
#: reading as an empty memory.
BACKUP_FILENAME = "memory.json.bak"

#: Serialises concurrent writers (one lock file, exclusive, bounded wait).
LOCK_FILENAME = "memory.lock"
LOCK_TIMEOUT_SECONDS = 60.0


class AuditMemoryError(RuntimeError):
    """The base cannot be written safely: it is corrupt with no usable backup,
    or another writer held the lock for longer than the bounded wait."""

#: A bounded base: entries are cheap to keep, but not unbounded.
MAX_ENTRIES = 500

_TRIGGERS = ("stop", "completion", "both")
_SEVERITIES = ("high", "medium", "low")
_STATUSES = ("collected", "applied", "rejected")
#: Graded validity of a pattern, independent of its lifecycle ``status``: a
#: ``verified`` pattern was re-confirmed against a real defect, a ``candidate``
#: is a plausible but unconfirmed prior, ``rejected`` was tried and did not hold,
#: and ``superseded`` has been replaced by a more precise entry.
OUTCOMES = ("candidate", "verified", "rejected", "superseded")
_ID_PATTERN = re.compile(r"^AM[0-9]+$")
_DEFAULT_SCOPE = "cross-project audit memory (advisory)"


# ---------------------------------------------------------------------------
# locating the base
# ---------------------------------------------------------------------------

def workflow_root() -> Path:
    """The workflow checkout that owns the cross-project base.

    ``COMPILER_WORKFLOW_HOME`` wins when set (the engine may live in a separate
    checkout from the project); otherwise the package's own repository.
    """
    env = os.environ.get("COMPILER_WORKFLOW_HOME")
    if env and (Path(env) / "compiler_agent").is_dir():
        return Path(env).resolve()
    return Path(__file__).resolve().parents[1]


def memory_dir(base: Optional[Path | str] = None) -> Path:
    return Path(base).resolve() / MEMORY_DIRNAME if base else workflow_root() / MEMORY_DIRNAME


# ---------------------------------------------------------------------------
# load / save
# ---------------------------------------------------------------------------

def load_memory(base: Optional[Path | str] = None,
                strict: bool = False) -> Dict[str, object]:
    """Load the base while quarantining malformed individual entries.

    Container corruption (invalid JSON or a non-list ``entries`` field) uses a
    usable backup. A valid container with a few malformed rows keeps its valid
    rows for readers and reports ``quarantined_entries``; strict writers refuse
    that data instead of silently discarding the bad rows.
    """
    directory = memory_dir(base)
    path = directory / MEMORY_FILENAME
    data = _read_json(path)
    if _container_valid(data):
        if strict and not _valid_base(data):
            raise AuditMemoryError(
                f"{path} contains invalid entries; refusing to overwrite them")
        return _defaults(data if strict else _quarantine(data))

    backup_path = directory / BACKUP_FILENAME
    backup = _read_json(backup_path)
    if _container_valid(backup):
        if strict and not _valid_base(backup):
            raise AuditMemoryError(
                f"{backup_path} contains invalid entries; refusing to overwrite them")
        recovered = _defaults(backup if strict else _quarantine(backup))
        recovered["recovered_from"] = BACKUP_FILENAME
        return recovered
    if data is None and not path.exists():
        if strict and backup_path.exists():
            raise AuditMemoryError(
                f"{path} is missing and its backup is not usable; refusing to write")
        return _defaults()
    if strict:
        raise AuditMemoryError(
            f"{path} is unreadable and no usable {BACKUP_FILENAME} exists; "
            "refusing to write, because an empty base would erase the "
            "cross-project memory")
    broken = _defaults()
    broken["corrupt"] = True
    return broken


def _container_valid(data: object) -> bool:
    return isinstance(data, dict) and isinstance(data.get("entries", []), list)


def _entry_valid(entry: object) -> bool:
    """Accept legacy rows while rejecting malformed fields at the boundary."""
    if (not isinstance(entry, dict) or "abstraction" not in entry
            or not isinstance(entry["abstraction"], dict)):
        return False
    if "id" in entry and (not isinstance(entry["id"], str) or not entry["id"]):
        return False
    if "status" in entry and entry["status"] not in _STATUSES:
        return False
    if "outcome" in entry and entry["outcome"] not in (None, "") and entry["outcome"] not in OUTCOMES:
        return False
    for field in ("detection", "evidence"):
        if field in entry and (not isinstance(entry[field], list)
                               or not all(isinstance(item, str) for item in entry[field])):
            return False
    return not ("source" in entry and not isinstance(entry["source"], dict))


def _quarantine(data: Dict[str, object]) -> Dict[str, object]:
    out = dict(data)
    valid: List[Dict[str, object]] = []
    quarantined = 0
    for entry in data.get("entries", []):
        if _entry_valid(entry):
            valid.append(entry)  # type: ignore[arg-type]
        else:
            quarantined += 1
    out["entries"] = valid
    if quarantined:
        out["quarantined_entries"] = quarantined
    return out


def _valid_base(data: object) -> bool:
    """Strict write-boundary validation for the whole base."""
    return _container_valid(data) and all(_entry_valid(entry) for entry in data["entries"])  # type: ignore[index]


def _read_json(path: Path) -> Optional[Dict[str, object]]:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except (ValueError, OSError):
        return None
    return data if isinstance(data, dict) else None


def _defaults(data: Optional[Dict[str, object]] = None) -> Dict[str, object]:
    out: Dict[str, object] = dict(data) if data else {}
    out.setdefault("schema_version", 1)
    out.setdefault("scope", _DEFAULT_SCOPE)
    out.setdefault("version", 1)
    out.setdefault("entries", [])
    out.setdefault("note", "")
    if not isinstance(out.get("entries"), list):
        out["entries"] = []
    return out


@contextlib.contextmanager
def _locked(directory: Path, timeout: float = LOCK_TIMEOUT_SECONDS) -> Iterator[None]:
    """Exclusive, bounded-wait lock over one base (serialises concurrent runs)."""
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / LOCK_FILENAME).open("a+") as handle:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise AuditMemoryError(
                        f"another writer held {directory / LOCK_FILENAME} for "
                        f"{timeout:.0f}s; not appending blindly")
                time.sleep(0.02)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _save_memory_unlocked(data: Dict[str, object], directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / MEMORY_FILENAME
    if target.exists() and _container_valid(_read_json(target)):
        _atomic_write_text(directory / BACKUP_FILENAME, target.read_text())
    _atomic_write_text(target, json.dumps(data, indent=2) + "\n")
    _atomic_write_text(directory / RENDER_FILENAME, render_memory(data))
    return target


# ---------------------------------------------------------------------------
# validation
# ---------------------------------------------------------------------------

def validate_entry(entry: object) -> List[str]:
    """Return schema/contract errors for one entry (empty means valid)."""
    if not isinstance(entry, dict):
        return ["entry must be a JSON object"]
    errors: List[str] = []
    entry_id = entry.get("id")
    if not isinstance(entry_id, str) or not _ID_PATTERN.match(entry_id):
        errors.append("id must match AM<digits>")
    if not _nonempty(entry.get("symptom_class")):
        errors.append("symptom_class must be a non-empty string")
    if entry.get("trigger") not in _TRIGGERS:
        errors.append(f"trigger must be one of {list(_TRIGGERS)}")
    if entry.get("severity") not in _SEVERITIES:
        errors.append(f"severity must be one of {list(_SEVERITIES)}")
    if entry.get("status") not in _STATUSES:
        errors.append(f"status must be one of {list(_STATUSES)}")
    for key in ("why_it_risks", "intervention"):
        if not _nonempty(entry.get(key)):
            errors.append(f"{key} must be a non-empty string")
    for key in ("detection", "evidence"):
        value = entry.get(key)
        if not isinstance(value, list) or not value or \
                not all(_nonempty(v) for v in value):
            errors.append(f"{key} must be a non-empty list of non-empty strings")
    source = entry.get("source")
    if not isinstance(source, dict) or not _nonempty(source.get("project")):
        errors.append("source.project is required (no provenance, no entry)")
    abstraction = entry.get("abstraction")
    if not isinstance(abstraction, dict) or not _nonempty(abstraction.get("stage")):
        errors.append("abstraction.stage is required")
    else:
        leaked = find_target_tokens(json.dumps(abstraction, sort_keys=True))
        if leaked:
            errors.append(
                "abstraction must stay free of target values (found "
                + ", ".join(sorted(set(leaked))) + ")")
    outcome = entry.get("outcome")
    if outcome not in (None, "") and outcome not in OUTCOMES:
        errors.append(f"outcome must be one of {list(OUTCOMES)} when present")
    return errors


def _nonempty(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def next_entry_id(entries: Sequence[Dict[str, object]],
                  retired_ids: Optional[Sequence[object]] = None) -> str:
    used = set()
    for entry in entries:
        match = _ID_PATTERN.match(str(entry.get("id", "")))
        if match:
            used.add(int(str(entry["id"])[2:]))
    for retired in retired_ids or ():
        match = _ID_PATTERN.match(str(retired))
        if match:
            used.add(int(str(retired)[2:]))
    n = 1
    while n in used:
        n += 1
    return f"AM{n:04d}"


def normalize_entry(entry: Dict[str, object],
                    entries: Sequence[Dict[str, object]],
                    retired_ids: Optional[Sequence[object]] = None) -> Dict[str, object]:
    """Fill the defaults a report's ``memory_write`` legitimately omits.

    A caller-provided id is kept only when it is unused; an imported entry whose
    id collides is re-allocated, so the base never has two entries with the same
    id.
    """
    stored = dict(entry)
    existing = {str(e.get("id")) for e in entries}
    retired = {str(value) for value in (retired_ids or ())}
    if (not stored.get("id") or str(stored["id"]) in existing
            or str(stored["id"]) in retired):
        stored["id"] = next_entry_id(entries, retired)
    stored.setdefault("status", "collected")
    # A new entry is a plausible prior until a run confirms it; ``status`` is its
    # lifecycle, ``outcome`` its graded validity.  An explicit empty outcome is
    # normalized too, so a stored entry is never left with a blank grade.
    if not stored.get("outcome"):
        stored["outcome"] = "candidate"
    if isinstance(stored.get("abstraction"), dict):
        stored["abstraction"] = dict(stored["abstraction"])  # type: ignore[arg-type]
    return stored


# ---------------------------------------------------------------------------
# append / retrieve
# ---------------------------------------------------------------------------

#: Two entries whose symptom + intervention share this fraction of their terms
#: describe the same pattern (measured: 4 of the 6 priors injected into one
#: task were the same "sweep output outside the versioned tree" lesson).
DUPLICATE_SIMILARITY = 0.7

#: Where an entry applies.  Explicit ``scope`` wins; legacy entries are
#: classified from their stage and symptom text.
SCOPES = ("compiler-defect", "workflow-ops", "perf")
_WORKFLOW_WORDS = ("workflow", "run-control", "handoff", "hand-off", "manager", "supervisor",
                   "session", "launcher", "dag", "bookkeeping", "delegat", "invocation",
                   "working-period", "orchestrat", "resume", "restart")
_PERF_WORDS = ("optimization", "optimisation", "performance", "speedup", "timing", "profil",
               "measurement", "benchmark", "perf ")


def entry_scope(entry: Dict[str, object]) -> str:
    declared = str(entry.get("scope") or "").strip()
    if declared in SCOPES:
        return declared
    abstraction = entry.get("abstraction") if isinstance(entry.get("abstraction"), dict) else {}
    stage = str(abstraction.get("stage", "")).lower()
    if any(word in stage for word in _WORKFLOW_WORDS):
        return "workflow-ops"
    if any(word in stage for word in _PERF_WORDS):
        return "perf"
    return "compiler-defect"


def _signature(entry: Dict[str, object]) -> str:
    return f"{entry.get('symptom_class', '')} {entry.get('intervention', '')}"


def find_duplicate(entries: Sequence[Dict[str, object]],
                   entry: Dict[str, object]) -> Optional[Dict[str, object]]:
    """The live entry that already says what ``entry`` says, if any."""
    best, best_score = None, 0.0
    for old in entries:
        if str(old.get("outcome") or "candidate") in ("rejected", "superseded"):
            continue
        score = memory_search.similarity(_signature(old), _signature(entry))
        if score > best_score:
            best, best_score = old, score
    return best if best_score >= DUPLICATE_SIMILARITY else None


def append_entry(entry: Dict[str, object],
                 base: Optional[Path | str] = None) -> Dict[str, object]:
    """Validate and append one entry; bump the version.  Raises on an invalid entry.

    A near-duplicate of a live entry is merged into it (its project is added to
    ``seen_in`` and new evidence appended) instead of becoming a new entry.

    The whole read-modify-write runs under an exclusive lock: two runs appending
    at the same moment must not both start from the same version (which loses
    one entry) nor allocate the same id.
    """
    directory = memory_dir(base)
    with _locked(directory):
        data = load_memory(base, strict=True)
        entries = list(data.get("entries", []))
        stored = normalize_entry(entry, entries, data.get("retired_ids", []))
        errors = validate_entry(stored)
        if errors:
            raise ValueError("invalid audit-memory entry: " + "; ".join(errors))
        duplicate = find_duplicate(entries, stored)
        if duplicate is not None:
            project = str((stored.get("source") or {}).get("project", ""))
            seen = [str(x) for x in duplicate.get("seen_in", []) if str(x)]
            if project and project not in seen:
                seen.append(project)
            duplicate["seen_in"] = seen
            evidence = [str(x) for x in duplicate.get("evidence", [])]
            for item in stored.get("evidence", []):
                if item not in evidence and len(evidence) < 12:
                    evidence.append(item)
            duplicate["evidence"] = evidence
            data["entries"] = entries
            data["version"] = int(data.get("version", 1) or 1) + 1
            _save_memory_unlocked(data, directory)
            return dict(duplicate, merged_into=duplicate.get("id"))
        entries.append(stored)
        if len(entries) > MAX_ENTRIES:
            entries = entries[-MAX_ENTRIES:]
        data["entries"] = entries
        data["version"] = int(data.get("version", 1) or 1) + 1
        _save_memory_unlocked(data, directory)
    return stored


def record_use(ids: Sequence[str], *, success: bool,
               base: Optional[Path | str] = None) -> List[str]:
    """Count the use of cited entries; a successful use verifies a candidate.

    The worker cites the priors it actually applied (``used_memory`` in its
    report).  When the engine accepted that report as COMPLETED, each cited
    candidate is promoted to ``verified``.  Returns the promoted ids.
    """
    wanted = {str(x) for x in ids if _ID_PATTERN.match(str(x))}
    if not wanted:
        return []
    directory = memory_dir(base)
    promoted: List[str] = []
    with _locked(directory):
        data = load_memory(base, strict=True)
        changed = False
        for entry in data.get("entries", []):
            if str(entry.get("id")) not in wanted:
                continue
            entry["uses"] = int(entry.get("uses", 0) or 0) + 1
            if success:
                entry["successful_uses"] = int(entry.get("successful_uses", 0) or 0) + 1
                if str(entry.get("outcome") or "candidate") == "candidate":
                    entry["outcome"] = "verified"
                    promoted.append(str(entry["id"]))
            changed = True
        if changed:
            data["version"] = int(data.get("version", 1) or 1) + 1
            _save_memory_unlocked(data, directory)
    return promoted


def retrieve(abstraction: Optional[Dict[str, object]],
             base: Optional[Path | str] = None,
             limit: int = 8,
             trigger: str = "") -> List[Dict[str, object]]:
    """Rank entries by how well their ``abstraction`` matches the query.

    An empty/absent query returns the whole (bounded) base: a completion
    health-check must apply *every* known pattern, not a lucky subset.  When a
    query is given, matches come first (verified and high-severity ahead of
    unconfirmed and low-severity), which is what a targeted stop audit reads.
    """
    entries = load_memory(base)["entries"]
    if not abstraction:
        return entries[-limit:] if len(entries) > limit else entries
    return rank_entries(entries, abstraction, trigger, matches_only=True)[:limit]


def _outcome_weight(entry: Dict[str, object]) -> int:
    outcome = entry.get("outcome") or "candidate"
    return {"verified": 2, "candidate": 0, "rejected": -2, "superseded": -2}.get(
        str(outcome), 0)


def _severity_weight(entry: Dict[str, object]) -> int:
    return {"high": 2, "medium": 1, "low": 0}.get(str(entry.get("severity")), 0)


def rank_entries(entries: Sequence[Dict[str, object]],
                 abstraction: Optional[Dict[str, object]] = None,
                 trigger: str = "",
                 text: str = "", *,
                 matches_only: bool = False) -> List[Dict[str, object]]:
    """Rank by BM25, then outcome/severity/trigger, with stable ID ties.

    Audit coverage is unchanged by default: unmatched entries remain at the
    end. Ordinary task priors request matches_only to avoid unrelated advice.
    Provenance and execution evidence are never indexed as retrieval prose.
    """
    relevance = memory_search.scores([
        (str(entry.get("symptom_class", "")), memory_search.text([
            entry.get(field, "") for field in
            ("abstraction", "why_it_risks", "detection", "intervention")]))
        for entry in entries], text + " " + memory_search.text(abstraction))

    def key(index: int):
        entry = entries[index]
        quality = _outcome_weight(entry) + _severity_weight(entry)
        if trigger:
            declared = str(entry.get("trigger", ""))
            if declared == "both" or trigger == declared:
                quality += 3
        return (-relevance.get(index, 0), -quality, str(entry.get("id", "")))

    indices = relevance if matches_only else range(len(entries))
    return [entries[index] for index in sorted(indices, key=key)]


# ---------------------------------------------------------------------------
# rendering
# ---------------------------------------------------------------------------

def render_memory(data: Dict[str, object]) -> str:
    entries = [e for e in data.get("entries", []) if isinstance(e, dict)]
    lines = [
        "# Audit memory",
        "",
        "Rendered from `memory.json`.  Advisory only; every entry carries a source",
        "and evidence.  See `README.md` for the contract.",
        "",
        f"- version: {data.get('version', 1)}",
        f"- entries: {len(entries)}",
        f"- scope: {data.get('scope', _DEFAULT_SCOPE)}",
        "",
        "| ID | Stage | Symptom class | Trigger | Severity | Status | Outcome |",
        "|---|---|---|---|---|---|---|",
    ]
    if data.get("recovered_from"):
        lines.insert(4, f"> **recovered from `{data['recovered_from']}`**: the base "
                        "was unreadable and the backup was used.")
        lines.insert(5, "")
    if data.get("corrupt"):
        lines.insert(4, "> **the base is unreadable and had no usable backup**: this "
                        "render shows no entries; a write is refused until it is "
                        "repaired from a backup or a repository copy.")
        lines.insert(5, "")
    if data.get("quarantined_entries"):
        count = data["quarantined_entries"]
        noun = "entry" if count == 1 else "entries"
        lines.insert(4, f"> **quarantined {count} malformed {noun}**: valid entries remain available; repair the source before the next write.")
        lines.insert(5, "")
    for e in entries:
        abstraction = e.get("abstraction") or {}
        stage = abstraction.get("stage", "—") if isinstance(abstraction, dict) else "—"
        lines.append(
            f"| {e.get('id')} | {_cell(stage)} | {_cell(e.get('symptom_class'))} | "
            f"{e.get('trigger')} | {e.get('severity')} | {e.get('status')} | "
            f"{e.get('outcome') or 'candidate'} |")
    if not entries:
        lines.append("| _(none)_ | | | | | | |")
    lines += ["", "## Details", ""]
    for e in entries:
        source = e.get("source") or {}
        lines += [
            f"### {e.get('id')} — {_cell(e.get('symptom_class'))}",
            "",
            f"- stage: {_cell((e.get('abstraction') or {}).get('stage'))}",
            f"- trigger: {e.get('trigger')} · severity: {e.get('severity')} · "
            f"status: {e.get('status')}",
            f"- why it risks: {_cell(e.get('why_it_risks'))}",
        ]
        for item in e.get("detection") or []:
            lines.append(f"- detect: {_cell(item)}")
        lines.append(f"- intervention: {_cell(e.get('intervention'))}")
        for item in e.get("evidence") or []:
            lines.append(f"- evidence: {item}")
        if isinstance(source, dict):
            lines.append(
                f"- source: {source.get('project', '—')} "
                f"{source.get('revision', '')} {source.get('at', '')}".rstrip())
        if e.get("outcome"):
            lines.append(f"- outcome: {e['outcome']}")
        lines.append("")
    notes = data.get("notes")
    if isinstance(notes, str) and notes.strip():
        lines += [notes.rstrip(), ""]
    return "\n".join(lines) + "\n"


def _cell(value: object) -> str:
    text = " ".join(str(value or "").split())
    return text.replace("|", "\\|")
