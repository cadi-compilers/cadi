"""Bind a self-asserted check to the artifact it claims.

Gate G9 and G8 judge a project from a small declarative artifact whose
``checks`` are, by themselves, booleans the project asserts.  That is exactly
the claim that outlived its evidence: a recorded ``corpus passes`` check stayed
green while the project's own report said half the cases failed, and a
measurement taken before a redesign kept gating the phase that replaced it.

A check may therefore **cite** an artifact (``"evidence": "<path>"``).  The
engine stamps the cited file's content digest when the artifact is recorded
(:func:`bind_checks`), and the gate recomputes it (:func:`check_status`), so a
green check is green only while the artifact it names is byte-for-byte the one
that was verified.  An unattested check is not accepted: "executed and
compared" means the comparison has a file behind it.

Nothing here is target-specific: a path is opaque to the workflow.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Dict, List, Optional, Sequence

#: Read in chunks so a large captured log does not have to fit in memory.
_CHUNK = 1 << 20


def is_attested(check: object) -> bool:
    return (isinstance(check, dict)
            and isinstance(check.get("evidence"), str)
            and bool(str(check["evidence"]).strip()))


def resolve(root: Path | str, reference: str) -> Optional[Path]:
    """Resolve an evidence reference against the project root.

    Absolute paths and paths escaping the project root are refused: evidence is
    the project's own artifact, not an arbitrary file on the machine.
    """
    root_path = Path(root).resolve()
    raw = str(reference).strip()
    # A home-relative reference is a *host* path wearing relative clothing:
    # ``Path("~/x")`` is not absolute, so it used to resolve to ``<root>/~/x``
    # and pass the containment check -- the reference said "the user's home"
    # and the workflow silently answered with a different file (or, in a tree
    # that happens to contain a `~` directory, with a real one).
    if raw.startswith("~"):
        return None
    candidate = Path(raw)
    if candidate.is_absolute():
        return None
    full = (root_path / candidate).resolve()
    try:
        full.relative_to(root_path)
    except ValueError:
        return None
    return full


def file_digest(root: Path | str, reference: str) -> str:
    """SHA-256 of the cited artifact, or ``""`` when it cannot be read."""
    path = resolve(root, reference)
    if path is None or not path.is_file():
        return ""
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while True:
                block = handle.read(_CHUNK)
                if not block:
                    break
                digest.update(block)
    except OSError:
        return ""
    return digest.hexdigest()


def tree_digest(root: Path | str, reference: str) -> str:
    """SHA-256 over a file, or over every file under a directory (sorted).

    Used to seal a set of cases: the digest covers the relative path *and* the
    content of each file, so adding, removing or renaming a case changes it.
    Returns ``""`` when the reference cannot be read -- a caller that treats
    that as "unchanged" would turn an unreadable seal into a pass, so every
    caller here treats it as a failure.
    """
    path = resolve(root, reference)
    if path is None or not path.exists():
        return ""
    if path.is_file():
        return file_digest(root, reference)
    digest = hashlib.sha256()
    try:
        children = sorted(child for child in path.rglob("*") if child.is_file())
    except OSError:
        return ""
    for child in children:
        if any(part in ("__pycache__", ".pytest_cache") for part in child.parts):
            continue
        if child.suffix == ".pyc" or (child.parent == path and child.name == "catalog.json"):
            continue
        digest.update(str(child.relative_to(path)).encode("utf-8"))
        digest.update(b"\0")
        try:
            with child.open("rb") as handle:
                while True:
                    block = handle.read(_CHUNK)
                    if not block:
                        break
                    digest.update(block)
        except OSError:
            return ""
    return digest.hexdigest()


def bind_checks(root: Path | str,
                checks: Optional[Sequence[Dict[str, object]]]) -> List[Dict[str, object]]:
    """Return the checks with ``sha256`` stamped for each cited artifact."""
    bound: List[Dict[str, object]] = []
    for check in checks or []:
        entry = dict(check)
        if is_attested(entry):
            reference = str(entry["evidence"]).strip()
            entry["evidence"] = reference
            entry["sha256"] = file_digest(root, reference)
        else:
            entry.pop("sha256", None)
        bound.append(entry)
    return bound


def check_status(root: Path | str,
                 checks: Optional[Sequence[Dict[str, object]]]) -> Dict[str, object]:
    """Summarise whether every check is attested, passing and still current."""
    unattested: List[str] = []
    missing: List[str] = []
    stale: List[str] = []
    failing: List[str] = []
    for check in checks or []:
        if not isinstance(check, dict):
            continue
        name = str(check.get("name") or "?")
        if not bool(check.get("pass")):
            failing.append(name)
            continue
        if not is_attested(check):
            unattested.append(name)
            continue
        reference = str(check["evidence"]).strip()
        current = file_digest(root, reference)
        if not current:
            missing.append(f"{name}:{reference}")
            continue
        recorded = str(check.get("sha256") or "").strip()
        if not recorded or recorded != current:
            stale.append(f"{name}:{reference}")
    ok = not (unattested or missing or stale or failing)
    return {
        "ok": ok,
        "unattested": unattested,
        "missing": missing,
        "stale": stale,
        "failing": failing,
        "count": len(list(checks or [])),
    }


def status_line(status: Dict[str, object]) -> str:
    """A one-line human summary for a gate check's detail field."""
    parts = [f"{status.get('count', 0)} checks"]
    for key, label in (("failing", "failing"), ("unattested", "no evidence"),
                       ("missing", "evidence missing"), ("stale", "evidence changed")):
        values = status.get(key) or []
        if values:
            parts.append(f"{label}={values}")
    if status.get("ok"):
        parts.append("all attested and unchanged")
    return "; ".join(parts)


def review_line(root: Path | str, checks: Optional[Sequence[Dict[str, object]]],
                label: str) -> List[str]:
    """Human-readable findings for a check set (used by the audit handoff)."""
    status = check_status(root, checks)
    findings: List[str] = []
    if status.get("unattested"):
        findings.append(
            f"{label}: unattested check(s) {status['unattested']} — a pass flag "
            "with no cited artifact cannot be re-verified")
    if status.get("missing"):
        findings.append(
            f"{label}: cited evidence is unreadable {status['missing']}")
    if status.get("stale"):
        findings.append(
            f"{label}: evidence changed since the check was recorded "
            f"{status['stale']} — the recorded pass describes a different file")
    return findings
