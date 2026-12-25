"""Optional source-bound diagnostics for placement and specialized code paths.

The project supplies resource identities and instruction spellings. This check
correlates runner observations with an artifact and its listing; it does not
replace executed result comparison or certify a runner's honesty.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

from .evidence import file_digest, resolve
from .store import Workspace


def _description(state, root: Path) -> str:
    reference = str(state.inputs.get("chip", "chip.md"))
    if Path(reference).is_absolute():
        try:
            reference = str(Path(reference).resolve().relative_to(root.resolve()))
        except ValueError:
            return ""  # The regression input seal independently refuses escapes.
    path = resolve(root, reference)
    return path.read_text() if path and path.is_file() else ""


def is_a100(state, root: Path) -> bool:
    from .knowledge import _PROFILE_LINE
    match = _PROFILE_LINE.search(_description(state, root))
    return state.inputs.get("target_scope") == "k3-a100" or bool(match and match[1].lower() == "k3-a100")


def pin_scope(state, root: Path) -> None:
    if is_a100(state, root):
        state.inputs["target_scope"] = "k3-a100"


def required(state, root: Path) -> bool:
    """An A100 project's obligations cannot be disabled by deleting a marker."""
    return is_a100(state, root) or bool(re.search(
        r"(?mi)^Required execution evidence:\s*resources\s*$", _description(state, root)))


# Vendor matrix extension v0.6, chapters 4–8; ordinary/vector operations cannot
# stand in for a compute witness. Layout-only instructions are not matrix work.
A100_MATRIX_INSTRUCTIONS = frozenset(
    [f"smt.vmadot{suffix}{form}" for suffix in ("", "u", "su", "us")
     for form in ("", ".sp", ".hp")]
    + [f"smt.vmadot{window}{suffix}" for window in (1, 2, 3) for suffix in ("", "u", "su", "us")]
    + ["smt.vfwmadot"] + [f"smt.vfwmadot{window}" for window in (1, 2, 3)]
)


def _matrix_witness(state, root: Path, patterns) -> None:
    if is_a100(state, root) and (not isinstance(patterns, list) or not any(
            isinstance(p, str) and p in A100_MATRIX_INSTRUCTIONS for p in patterns)):
        raise ValueError("A100 evidence requires a supported IME matrix-compute mnemonic")


def contract(state, root: Path, cases) -> dict:
    if not required(state, root):
        return {}
    from .knowledge import _PROFILE_LINE
    profile = _PROFILE_LINE.search(_description(state, root))
    if state.inputs.get("target_scope") == "k3-a100" and profile and profile[1].lower() != "k3-a100":
        raise ValueError("an A100 project cannot switch to another target profile")
    sha = file_digest(root, "EXECUTION_RESOURCES.json")
    if not sha:
        raise ValueError("required execution resources must be derived before regression preparation")
    data = json.loads((root / "EXECUTION_RESOURCES.json").read_text())
    if not isinstance(data, dict):
        raise ValueError("execution resources must be an object")
    _matrix_witness(state, root, data.get("instruction_patterns"))
    witnesses = [row["id"] for row in cases if row.get("resource_evidence") is True]
    if not witnesses:
        raise ValueError("target requires representative cases with resource_evidence=true")
    return {"path": "EXECUTION_RESOURCES.json", "sha256": sha, "cases": witnesses}


def context(root: Path | None) -> str:
    if root is None or not required(Workspace(root).load(), root):
        return ""
    return ("## Required execution evidence (from target input)\n"
            "Plan and review the eligible resource set, shared groups, configurable multi-worker distribution, "
            "specialized lowering and operand constraints. Derive EXECUTION_RESOURCES.json from sourced facts; "
            "never guess unit identities. Include implementation and validation acceptance in the task DAG.\n"
            "Mark applicable representative manifest cases resource_evidence=true. Their passing report rows "
            "must bind resource evidence to this prepared run, case and artifact. Capture actual instruction_counts "
            "and overlapping useful work on distinct eligible units. A listing alone cannot satisfy this input contract.\n")


def inspect(root: Path, file: str, *, run_id=None, case_id=None,
            artifact_sha256=None, require_execution=False) -> dict:
    errors = []

    def read(reference):
        path = resolve(root, reference)
        if path is None or not path.is_file():
            raise ValueError(f"missing project evidence: {reference}")
        return json.loads(path.read_text())

    try:
        require_execution = require_execution or is_a100(Workspace(root).load(), root)
        requirements = read("EXECUTION_RESOURCES.json")
        report = read(file)
        if not isinstance(requirements, dict) or not isinstance(report, dict):
            raise ValueError("resource requirements and report must be objects")
        allowed = requirements.get("allowed_units")
        minimum = requirements.get("minimum_workers")
        patterns = requirements.get("instruction_patterns")
        if (not isinstance(allowed, list) or not allowed or
                not all(isinstance(unit, str) and unit for unit in allowed)):
            raise ValueError("allowed_units must declare resource identities")
        if type(minimum) is not int or minimum < 2 or minimum > len(set(allowed)):
            raise ValueError("minimum_workers must be between two and the allowed resource count")
        if not isinstance(patterns, list) or not patterns or not all(isinstance(p, str) and p for p in patterns):
            raise ValueError("instruction_patterns must declare literal listing witnesses")
        _matrix_witness(Workspace(root).load(), root, patterns)
        citations = requirements.get("evidence")
        active_facts = {fact.id for fact in Workspace(root).load().facts
                        if fact.status == "active" and fact.source and fact.origin == "input"}
        if (not isinstance(citations, list) or not citations or
                any(not isinstance(ref, str) or ref not in active_facts for ref in citations)):
            raise ValueError("resource requirements must cite project facts")
        groups = requirements.get("shared_resources", [])
        if not isinstance(groups, list):
            raise ValueError("shared_resources must be a list")
        names = set()
        for group in groups:
            if not isinstance(group, dict):
                raise ValueError("invalid shared resource group")
            name, units = group.get("name"), group.get("units")
            if not isinstance(name, str) or not name or name in names or not group.get("scope"):
                raise ValueError("shared resource groups need unique names and a scope")
            names.add(name)
            if not isinstance(units, list) or not units or any(unit not in allowed for unit in units):
                raise ValueError("shared resource group contains undeclared units")
            refs = group.get("evidence")
            if not isinstance(refs, list) or not refs or any(ref not in active_facts for ref in refs):
                raise ValueError("shared resource group must cite active project facts")
        if report.get("requirements_sha256") != file_digest(root, "EXECUTION_RESOURCES.json"):
            errors.append("resource requirements changed since the report")
        for key in ("artifact", "listing", "execution_log"):
            binding = report.get(key)
            if (not isinstance(binding, dict) or not binding.get("path") or
                    not binding.get("sha256") or
                    file_digest(root, binding["path"]) != binding["sha256"]):
                raise ValueError(f"missing or stale {key} binding")
        listing = resolve(root, report["listing"]["path"]).read_text()
        for pattern in patterns:
            if not re.search(r"(?<![\w.])" + re.escape(pattern) + r"(?![\w.])", listing):
                errors.append(f"instruction witness missing: {pattern}")
        log = read(report["execution_log"]["path"])
        if (not isinstance(log, dict) or
                log.get("artifact_sha256") != report["artifact"]["sha256"] or
                not log.get("case_id") or not log.get("variant") or
                log.get("variant") != report.get("variant")):
            raise ValueError("runner must identify the case, artifact and executed variant")
        for name, expected in (("run_id", run_id), ("case_id", case_id), ("artifact_sha256", artifact_sha256)):
            if expected is not None and log.get(name) != expected:
                errors.append(f"resource observation belongs to another {name}")
        if require_execution:
            counts = log.get("instruction_counts")
            if not isinstance(counts, dict) or any(type(counts.get(p)) is not int or counts[p] < 1 for p in patterns):
                errors.append("executed instruction counts are missing or zero")
        workers = log.get("workers")
        if not isinstance(workers, list):
            raise ValueError("runner workers must be a list")
        active, identities, events = set(), set(), []
        for worker in workers:
            if not isinstance(worker, dict):
                raise ValueError("invalid worker observation")
            unit, identity = worker.get("unit"), worker.get("worker")
            if not isinstance(identity, str) or not identity or identity in identities:
                raise ValueError("worker identities must be unique strings")
            identities.add(identity)
            units = worker.get("observed_units", [unit])
            if not isinstance(units, list) or not units or any(u not in allowed for u in units):
                errors.append("worker ran outside the declared resource set")
            elif unit not in units or (require_execution and len(set(units)) != 1):
                errors.append("worker placement is inconsistent or migrated during its work interval")
            if unit not in allowed:
                errors.append("worker placement is outside the declared resource set")
            count = worker.get("completed_units")
            if type(count) is not int or count < 0:
                raise ValueError("completed_units must be a nonnegative integer")
            if count:
                start, end = worker.get("start"), worker.get("end")
                if (any(type(t) not in (float, int) or not math.isfinite(t) for t in (start, end))
                        or end <= start):
                    raise ValueError("active workers need finite ordered timestamps on one shared clock")
                active.add(unit)
                events.extend([(start, 1, identity, unit), (end, -1, identity, unit)])
        running, peak, peak_units = {}, 0, 0
        for _, direction, identity, unit in sorted(events):
            if direction == 1:
                running[identity] = unit
            else:
                running.pop(identity, None)
            peak = max(peak, len(running))
            peak_units = max(peak_units, len(set(running.values())))
        if len(active) < minimum or peak_units < minimum:
            errors.append("insufficient observed resource use or overlapping worker intervals")
        return {"ok": not errors, "errors": errors, "observed_units": sorted(active),
                "peak_workers": peak, "peak_units": peak_units, "case_id": log["case_id"],
                "instruction_listing_verified": not any("instruction witness" in e for e in errors),
                "result_comparison": "use the prepared full execution report",
                "bindings": report}
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return {"ok": False, "errors": [str(exc)]}
