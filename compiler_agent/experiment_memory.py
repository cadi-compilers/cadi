"""Read-only, explicitly enabled layered experiment memory.

Experiment memory is advisory input owned by a caller outside this workflow
repository. This module never writes the memory root and never turns a memory
row into a compiler Fact automatically.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


SCOPES = ("run", "target", "family", "shared")
STATUSES = {"candidate", "verified", "rejected", "superseded"}


@dataclass(frozen=True)
class MemoryEntry:
    id: str
    scope: str
    status: str
    lesson: str
    recommended_action: str
    avoid_action: str
    conditions: Tuple[str, ...]
    source: Dict[str, Any]
    family_key: str = ""
    target_fingerprint: str = ""
    kind: str = ""
    created_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id, "scope": self.scope, "status": self.status,
            "lesson": self.lesson, "recommended_action": self.recommended_action,
            "avoid_action": self.avoid_action, "conditions": list(self.conditions),
            "source": self.source, "family_key": self.family_key,
            "target_fingerprint": self.target_fingerprint, "kind": self.kind,
            "created_at": self.created_at,
        }


def _memory_root() -> Optional[Path]:
    value = os.environ.get("COMPILER_EXPERIMENT_MEMORY_ROOT", "").strip()
    return Path(value).expanduser() if value else None


def _json_entries(path: Path) -> List[Dict[str, Any]]:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError, TypeError):
        return []
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict) and isinstance(data.get("entries"), list):
        rows = data["entries"]
    else:
        return []
    return [row for row in rows if isinstance(row, dict)]


def _provenance(source: Any) -> bool:
    if not isinstance(source, dict):
        return False
    if not isinstance(source.get("experiment"), str) or not source["experiment"].strip():
        return False
    if not isinstance(source.get("revision"), str) or not source["revision"].strip():
        return False
    evidence = source.get("evidence")
    return isinstance(evidence, list) and bool(evidence) and all(
        isinstance(item, str) and item.strip() for item in evidence)


def _parse(row: Dict[str, Any], expected_scope: str) -> Optional[MemoryEntry]:
    if row.get("scope") != expected_scope:
        return None
    required = ("id", "lesson", "recommended_action")
    if any(not isinstance(row.get(key), str) or not row[key].strip() for key in required):
        return None
    if row.get("status") not in STATUSES or not _provenance(row.get("source")):
        return None
    conditions = row.get("conditions", [])
    if not isinstance(conditions, list) or not all(isinstance(x, str) for x in conditions):
        return None
    return MemoryEntry(
        id=row["id"], scope=expected_scope, status=row["status"],
        lesson=row["lesson"], recommended_action=row["recommended_action"],
        avoid_action=str(row.get("avoid_action", "")), conditions=tuple(conditions),
        source=dict(row["source"]), family_key=str(row.get("family_key", "")),
        target_fingerprint=str(row.get("target_fingerprint", "")),
        kind=str(row.get("kind", "")), created_at=str(row.get("created_at", "")),
    )


def _selectors() -> Dict[str, str]:
    # These are explicit caller inputs. Directory names are never interpreted.
    return {
        "family": os.environ.get("COMPILER_EXPERIMENT_FAMILY", "").strip(),
        "target": os.environ.get("COMPILER_EXPERIMENT_TARGET", "").strip(),
        "run": os.environ.get("COMPILER_EXPERIMENT_RUN", "").strip(),
    }


#: A selector names one file under its scope directory; it is never a path.
_SELECTOR = re.compile(r"^[A-Za-z0-9._-]+$")


def _safe_selector(selector: str) -> str:
    """Return a selector usable as one path component, or ``""``.

    The selector comes from the caller's environment, so it is untrusted: a
    value containing a separator or ``..`` must not let the loader read a file
    outside the memory root.
    """
    value = selector.strip()
    if not value or value in (".", "..") or not _SELECTOR.fullmatch(value):
        return ""
    return value


def _path_for(root: Path, scope: str, selector: str) -> Optional[Path]:
    if scope == "shared":
        return root / "shared.json"
    safe = _safe_selector(selector)
    return root / scope / f"{safe}.json" if safe else None


def load_memory(root: Optional[Path] = None, *, limit: int = 24) -> List[MemoryEntry]:
    """Load usable rows, most-specific first, without any write side effect."""
    root = Path(root).expanduser() if root else _memory_root()
    if root is None or not root.is_dir():
        return []
    selectors = _selectors()
    found: List[MemoryEntry] = []
    seen = set()
    for scope in SCOPES:
        path = _path_for(root, scope, selectors.get(scope, ""))
        if path is None:
            continue
        for row in _json_entries(path):
            entry = _parse(row, scope)
            if entry is None or entry.id in seen:
                continue
            # A selected family/target/run file must identify the same explicit
            # selector; otherwise it is an ambiguous row, not a match.
            if scope == "family" and entry.family_key != selectors["family"]:
                continue
            if scope == "target" and entry.target_fingerprint != selectors["target"]:
                continue
            if scope == "run" and entry.source.get("experiment") != selectors["run"]:
                continue
            found.append(entry)
            seen.add(entry.id)
    return found[: max(0, limit)]


def render_memory(entries: Iterable[MemoryEntry]) -> str:
    rows = list(entries)
    if not rows:
        return "_No explicitly enabled experiment memory was available._"
    lines = [
        "Experiment memory is advisory only. It does not change gate status, "
        "task status or workflow state; record any adopted item as a current "
        "Fact, Decision or Task reference.", "",
    ]
    for entry in rows:
        lines += [f"### {entry.id} [{entry.scope}/{entry.status}]", "",
                  f"- lesson: {entry.lesson}",
                  f"- recommended action: {entry.recommended_action}"]
        if entry.avoid_action:
            lines.append(f"- avoid action: {entry.avoid_action}")
        if entry.conditions:
            lines.append(f"- conditions: {'; '.join(entry.conditions)}")
        source = entry.source
        lines.append(
            f"- source: experiment={source.get('experiment')}; "
            f"revision={source.get('revision')}; evidence={', '.join(source.get('evidence', []))}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
