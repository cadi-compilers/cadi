"""Versioned, advisory cross-project debugger patterns.

Symptoms, causes, fixes and abstractions are retrieval prose; source/evidence
are provenance only. A match is a hypothesis, not proof about this project.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import audit_memory as storage
from .independence import find_target_tokens
from .handoff import _atomic_write_text
from . import memory_search

#: Re-exported so callers can catch a shared-base write failure without
#: reaching into the storage module.
AuditMemoryError = storage.AuditMemoryError

DIRECTORY = "debug-memory"
FILENAME = "memory.json"
BACKUP = "memory.json.bak"
RENDER = "MEMORY.md"
STAGES = ("frontend", "semantic_ir", "lowering", "optimizer", "machine_ir",
          "codegen", "runtime", "interface", "other")
CLASSES = ("pointer_index", "dtype_width", "mask_lane", "phi_scope",
           "control_flow", "memory_lifetime", "operand_typing", "other")
KINDS = ("wrong_result", "compile_error", "timeout", "crash", "other")
STATES = ("candidate", "verified", "rejected")
_ID = re.compile(r"^DM(\d+)$")
#: Project-specific detail to strip before a pattern is shown to another project.
_CODE_SPAN = re.compile(r"`[^`]+`")
_PATH_TOKEN_RE = re.compile(r"(?<![\w])[/~]?[\w.-]+(?:/[\w.-]+)+")
_MODULE_RE = re.compile(r"\b[\w-]+\.(?:py|sh|json|txt|md|cc|cpp|c|h|s)\b")
# Keep generic dtype names (f16/f32) and dotted version labels (v1.2);
# only register-like r0/x0/v0 tokens at a word boundary are scrubbed.
_REGISTER_RE = re.compile(r"(?<![A-Za-z0-9_])[rxv]\d+(?![A-Za-z0-9_.])", re.IGNORECASE)
_HEX_RE = re.compile(r"(?<![A-Za-z0-9_])0x[0-9a-f]+(?![A-Za-z0-9_])", re.IGNORECASE)


def sanitize(text: str, limit: int = 220) -> str:
    """Strip project-specific detail (paths, commands, module names) from a
    pattern before it is injected into another project's prompt.

    The abstraction key is already target-free; the prose is not, and a raw
    project path or a target register name misleads a different compiler.
    """
    out = _CODE_SPAN.sub("<code>", str(text or ""))
    out = _PATH_TOKEN_RE.sub("<path>", out)
    out = _MODULE_RE.sub("<module>", out)
    out = _REGISTER_RE.sub("<register>", out)
    out = _HEX_RE.sub("<address>", out)
    return " ".join(out.split())[:limit]


def _directory(base: Optional[Path | str] = None) -> Path:
    return Path(base).resolve() / DIRECTORY if base else storage.workflow_root() / DIRECTORY


def _entry_valid(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    try:
        _validate(entry)
    except (TypeError, ValueError):
        return False
    return True


def _quarantine(data: dict) -> dict:
    out = dict(data)
    valid = [entry for entry in data.get("entries", []) if _entry_valid(entry)]
    quarantined = len(data.get("entries", [])) - len(valid)
    out["entries"] = valid
    if quarantined:
        out["quarantined_entries"] = quarantined
    return out


def _valid_base(data: object) -> bool:
    return storage._container_valid(data) and all(_entry_valid(entry) for entry in data["entries"])  # type: ignore[index]


def load(base: Optional[Path | str] = None, *, strict: bool = False) -> Dict[str, object]:
    directory = _directory(base)
    path = directory / FILENAME
    data = storage._read_json(path)
    if storage._container_valid(data):
        if strict and not _valid_base(data):
            raise storage.AuditMemoryError(
                f"{path} contains invalid entries; refusing to overwrite them")
        return data if strict else _quarantine(data)

    backup_path = directory / BACKUP
    backup = storage._read_json(backup_path)
    if storage._container_valid(backup):
        if strict and not _valid_base(backup):
            raise storage.AuditMemoryError(
                f"{backup_path} contains invalid entries; refusing to overwrite them")
        recovered = backup if strict else _quarantine(backup)
        return {**recovered, "recovered_from": BACKUP}
    if not path.exists():
        if strict and backup_path.exists():
            raise storage.AuditMemoryError(
                f"{path} is missing and its backup is not usable; refusing to write")
        return {"version": 1, "entries": []}
    if strict:
        raise storage.AuditMemoryError(
            "cross-project debug memory corrupt; refusing to overwrite")
    return {"version": 1, "entries": [], "corrupt": True}


def _validate(entry: dict) -> None:
    key = entry.get("abstraction")
    if not isinstance(key, dict) or not key:
        raise ValueError("debug memory requires an abstraction")
    if find_target_tokens(json.dumps(key, ensure_ascii=False)):
        raise ValueError("debug memory abstraction contains target-specific tokens")
    if any(key.get(field) not in choices for field, choices in
           (("stage", STAGES), ("interface_class", CLASSES), ("failure_kind", KINDS))):
        raise ValueError("debug memory abstraction contains an unknown class")
    if entry.get("outcome") not in STATES:
        raise ValueError("debug memory requires a valid outcome")
    if not all(str(entry.get(k, "")).strip() for k in
               ("source", "evidence", "root_cause", "fix")):
        raise ValueError("debug memory requires source, evidence, cause and fix")


def _write_base(directory: Path, data: dict) -> None:
    """Persist the base, its render and the previous readable copy (caller holds
    the lock)."""
    previous = directory / FILENAME
    # Back up only a *readable* previous base: overwriting a good backup with
    # the corrupt file we just recovered from would destroy the recovery point
    # exactly when it is needed.
    previous_data = storage._read_json(previous)
    if storage._container_valid(previous_data):
        _atomic_write_text(directory / BACKUP, previous.read_text())
    _atomic_write_text(previous, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    _atomic_write_text(directory / RENDER, render_memory(data))


def append(entry: dict, base: Optional[Path | str] = None) -> Tuple[dict, bool]:
    """Validate and append one entry; bump the version.

    Returns ``(item, inserted)``.  An import is idempotent by ``source`` /
    ``evidence`` and never clobbers a later outcome (a candidate a run
    subsequently verified).
    """
    directory = _directory(base)
    with storage._locked(directory):
        data = load(base, strict=True)
        entries = list(data["entries"])
        _validate(entry)
        for old in entries:
            # Publication may replace a private source label by its digest.
            # Reimport must keep the existing id without exposing that label.
            same_source = old["source"] == entry["source"]
            if isinstance(entry["source"], str):
                identity = "source-sha256:" + hashlib.sha256(entry["source"].encode()).hexdigest()
                same_source = same_source or old["source"] == identity
            if same_source and old["evidence"] == entry["evidence"]:
                return old, False
        item = dict(entry)
        item["id"] = next_id(entries, data.get("retired_ids", []))
        entries.append(item)
        data = dict(data)
        data["version"] = int(data["version"]) + 1
        data["entries"] = entries
        _write_base(directory, data)
        return item, True


def set_outcome(pattern_id: str, outcome: str,
                base: Optional[Path | str] = None) -> bool:
    """Promote or demote one pattern's graded outcome; bump the version.

    Runs concurrently against the shared base, so the read-modify-write holds
    the same exclusive lock as an append.  Returns ``True`` when the base
    changed.  A ``rejected`` verdict never overwrites a ``verified`` pattern:
    one project's rejection is not enough to retire a confirmed defect pattern.
    """
    if outcome not in STATES:
        raise ValueError(f"unknown debug memory outcome {outcome!r}")
    directory = _directory(base)
    with storage._locked(directory):
        data = load(base, strict=True)
        entries = list(data["entries"])
        changed = False
        for entry in entries:
            if str(entry.get("id", "")) != str(pattern_id):
                continue
            current = str(entry.get("outcome") or "candidate")
            if current == outcome:
                break
            if outcome == "rejected" and current == "verified":
                break
            entry["outcome"] = outcome
            changed = True
            break
        if not changed:
            return False
        data = {"version": int(data["version"]) + 1, "entries": entries}
        _write_base(directory, data)
        return True


def next_id(entries: List[dict], retired_ids: Optional[List[object]] = None) -> str:
    used = set()
    for entry in entries:
        match = _ID.match(str(entry.get("id", "")))
        if match:
            used.add(int(match.group(1)))
    for retired in retired_ids or []:
        match = _ID.match(str(retired))
        if match:
            used.add(int(match.group(1)))
    n = 1
    while n in used:
        n += 1
    return f"DM{n:04d}"


def render_memory(data: Dict[str, object]) -> str:
    """Human-readable render kept in step with ``memory.json``."""
    entries = [e for e in data.get("entries", []) if isinstance(e, dict)]
    lines = [
        "# Debug memory",
        "",
        "Rendered from `memory.json`.  Advisory only: a match is a hypothesis, not",
        "proof.  Retrieval keys are target-independent; project paths, revisions",
        "and prompts are provenance only.",
        "",
        f"- version: {data.get('version', 1)}",
        f"- entries: {len(entries)}",
        "",
    ]
    if data.get("recovered_from"):
        lines += [f"> **recovered from `{data['recovered_from']}`**", ""]
    if data.get("corrupt"):
        lines += ["> **the base is unreadable and had no usable backup**", ""]
    if data.get("quarantined_entries"):
        count = data["quarantined_entries"]
        noun = "entry" if count == 1 else "entries"
        lines += [f"> **quarantined {count} malformed {noun}**: valid entries remain available; repair the source before the next write.", ""]
    lines += [
        "| ID | Outcome | Stage | Interface class | Failure kind | Features |",
        "|---|---|---|---|---|---|",
    ]
    for e in entries:
        key = e.get("abstraction") or {}
        lines.append(
            f"| {e.get('id')} | {e.get('outcome')} | {key.get('stage', '—')} | "
            f"{key.get('interface_class', '—')} | {key.get('failure_kind', '—')} | "
            f"{', '.join(key.get('semantic_features') or []) or '—'} |")
    if not entries:
        lines.append("| _(none)_ | | | | | |")
    lines += ["", "## Details", ""]
    for e in entries:
        key = e.get("abstraction") or {}
        lines += [
            f"### {e.get('id')} — {str(e.get('symptom', '')).strip()[:120]}",
            "",
            f"- outcome: {e.get('outcome')} · stage: {key.get('stage', '—')} · "
            f"interface: {key.get('interface_class', '—')} · kind: {key.get('failure_kind', '—')}",
            f"- root cause: {e.get('root_cause', '')}",
            f"- fix: {e.get('fix', '')}",
            f"- source: {e.get('source', '')} · evidence: {e.get('evidence', '')}",
            "",
        ]
    # B31: no trailing whitespace and a single final newline.
    return "\n".join(line.rstrip() for line in lines).rstrip() + "\n"


def retrieve(query: dict, base: Optional[Path | str] = None, limit: int = 5) -> List[dict]:
    """BM25 over symptoms, causes, fixes and abstraction; no unrelated fallback.

    When symptoms are available, heuristic fingerprints cannot veto a textual
    match: e.g. a symptom mentioning width may actually be an indexing defect.
    Explicit structural-only queries still search the non-placeholder hints.
    """
    if not query:
        return []
    data = load(base)
    if data.get("corrupt"):
        return []
    entries = data["entries"]
    phrase = str(query.get("symptom", "")).strip() or memory_search.text([
        value for value in query.values() if value not in ("other", "any")])
    relevance = memory_search.scores([
        (str(entry.get("symptom", "")), memory_search.text([
            entry.get("root_cause", ""), entry.get("fix", ""), entry["abstraction"]]))
        for entry in entries], phrase)
    indices = sorted(relevance, key=lambda index: (
        -relevance[index],
        -{"verified": 2, "candidate": 0, "rejected": -2}[entries[index]["outcome"]],
        entries[index]["id"]))
    return [entries[index] for index in indices[:limit]]


def fingerprint(text: str, stage: str = "") -> dict:
    """Conservative, target-independent retrieval hints; never infer a root cause."""
    s = (stage + " " + text).lower()
    patterns = (("pointer_index", ("pointer", "offset", "index_expr", "address")),
                ("mask_lane", ("mask", "lane")),
                ("phi_scope", ("phi", "loop-carried", "carried")),
                ("dtype_width", ("dtype", "width", "signedness")),
                ("memory_lifetime", ("frame-slot", "uninitialized", "lifetime")),
                ("operand_typing", ("operand", "register", "type mismatch")))
    cls = next((name for name, keys in patterns if any(key in s for key in keys)), "other")
    stage_name = next((name for name in STAGES if name in stage.lower().replace(" ", "_")),
                      "other")

    def has(words):
        # Word-bounded: a shell wrapper's "timeout 15" must not read as a
        # timeout failure, and "exchange" must not read as "hang".
        return any(re.search(rf"\b{re.escape(w)}\b", s) for w in words)

    kind = ("timeout" if has(("timed out", "timeout exceeded", "does not terminate",
                              "non-terminating", "hang", "hangs", "hung"))
            else "crash" if has(("crash", "crashed", "segfault", "sigsegv",
                                 "core dumped", "abort", "aborted"))
            else "wrong_result" if has(("incorrect", "wrong result", "wrong value",
                                        "mismatch"))
            else "other")
    features = [x for x in ("broadcast", "loop", "pointer", "mask", "scalar", "reduction") if x in s]
    return {"stage": stage_name, "interface_class": cls, "failure_kind": kind,
            "semantic_features": features, "symptom": text}


def import_project(project: Path | str, base: Optional[Path | str] = None) -> Dict[str, int]:
    """Import a project's curated debug memory without exposing its transcript.

    Every imported pattern enters as a `candidate` unless the project itself
    declares `verified`; the invocation log only records whether a fix was
    *adopted*, which is not proof that it worked, so an explicit rejection is the
    one thing it can demote.  The source path and local entry id preserve
    provenance, and a re-import is idempotent.
    """
    root = Path(project).resolve()
    state = root / "docs" / "compiler-agent"
    memory_path = state / "DEBUG_MEMORY.json"
    if not memory_path.exists():
        return {"imported": 0, "skipped": 0}
    try:
        entries = json.loads(memory_path.read_text())
    except (OSError, ValueError):
        return {"imported": 0, "skipped": 0}
    dispositions = {}
    log_path = state / "DEBUG_LOG.jsonl"
    if log_path.exists():
        for line in log_path.read_text().splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("acceptance") in ("accepted", "rejected"):
                dispositions[row.get("id")] = row["acceptance"]
    counts = {"imported": 0, "skipped": 0}
    for row in entries if isinstance(entries, list) else []:
        if not isinstance(row, dict):
            counts["skipped"] += 1
            continue
        query = fingerprint(
            " ".join(str(row.get(k, "")) for k in ("first_incorrect_stage", "root_cause", "reproduction")),
            row.get("first_incorrect_stage", ""),
        )
        # Outcome honesty: the invocation log records whether a fix was
        # *adopted*, which is not proof that it worked.  Only an explicit
        # ``verified`` declared by the project itself (or a later run's record)
        # earns the verified tier; an adopted-but-unconfirmed fix stays a
        # candidate, and an explicitly rejected one is demoted.
        log_disposition = dispositions.get(row.get("id"))
        declared = str(row.get("outcome", "")).strip().lower()
        if log_disposition == "rejected":
            # The invocation log says the fix was tried and rejected; that wins
            # over the entry's default, so an invalid suggestion is not imported
            # as a plausible candidate (B12).
            status = "rejected"
        elif declared in STATES:
            status = declared
        else:
            status = "candidate"
        item = {
            "abstraction": {k: query[k] for k in ("stage", "interface_class", "failure_kind", "semantic_features")},
            "symptom": str(row.get("reproduction", ""))[:300],
            "root_cause": str(row.get("root_cause", "")),
            "fix": str(row.get("fix", "")),
            "outcome": status,
            "source": f"{root}/docs/compiler-agent/DEBUG_MEMORY.json",
            "evidence": f"local-entry:{row.get('id','unknown')}",
        }
        try:
            _, inserted = append(item, base)
            counts["imported" if inserted else "skipped"] += 1
        except (ValueError, storage.AuditMemoryError):
            counts["skipped"] += 1
    return counts
