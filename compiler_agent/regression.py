"""A single, target-independent record of executed input comparisons.

The project runner enumerates cases and emits rows. The engine freezes that
manifest and the input/program identity BEFORE execution, then verifies exact
coverage and binds the resulting report. Summaries and task statuses are never
substitutes for this record. No runner-specific output parser lives here.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from uuid import uuid4

from . import evidence, vcs
from .model import _now
from .store import STATE_DIRNAME, WORKFLOW_ROOT_ARTIFACTS

SCHEMA = "input-regression/v1"
RUNS = STATE_DIRNAME + "/REGRESSION_RUNS"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()


def program_identity(root):
    """Hash actual working files, including unstaged and nonignored new files.

    State, human documentation and runtime logs are not executable inputs. Corpus and target
    inputs are sealed separately, including their documentation. A failed file
    listing or an escaping link is unknown evidence, never a clean program.
    """
    root = Path(root).resolve()
    if vcs.is_repo(root):
        proc = subprocess.run(["git", "ls-files", "-z", "--cached", "--others",
                               "--exclude-standard"], cwd=root, capture_output=True,
                              timeout=30, check=True)
        names = sorted(set(os.fsdecode(p) for p in proc.stdout.split(b"\0") if p))
    else:
        names = sorted(str(p.relative_to(root)) for p in root.rglob("*")
                       if p.is_file() or p.is_symlink())
    rows = []
    for name in names:
        path = Path(name)
        if (name.startswith(STATE_DIRNAME + "/") or name in WORKFLOW_ROOT_ARTIFACTS
                or name in (".gitignore", ".gitignore.lock")
                or path.suffix.lower() in (".md", ".rst", ".log")
                or any(x in path.parts for x in (".git", "__pycache__", ".pytest_cache", ".workflow"))):
            continue
        full = root / name
        if not full.exists() and not full.is_symlink():
            rows.append([name, "deleted"])
            continue
        value = evidence.file_digest(root, name)
        if not value:
            raise ValueError(f"cannot fingerprint program input: {name}")
        rows.append([name, value, full.stat().st_mode & 0o111])
    return digest(rows)


def source_identity(state, root):
    rows = {}
    for key in ("chip", "ops"):
        ref = str(state.inputs.get(key) or "")
        path = Path(ref)
        if path.is_absolute():
            try:
                ref = str(path.resolve().relative_to(Path(root).resolve()))
            except ValueError as exc:
                raise ValueError("regression inputs must be inside the project") from exc
        value = evidence.tree_digest(root, ref) if ref else ""
        if not value:
            raise ValueError(f"cannot seal input {key}")
        rows[key] = {"path": ref, "sha256": value}
    from .target_material import subject
    material = subject(Path(root))
    if material:
        rows["target_material"] = material
    return digest(rows)


def input_identity(state, root):
    return digest({"sources": source_identity(state, root),
                   "groups": state.workload.get("group_order") or [],
                   "case_totals": state.workload.get("case_totals") or {}})


def validate_manifest(state, data):
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValueError(f"manifest schema must be {SCHEMA}")
    cases = data.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("manifest must enumerate all input cases")
    ids, totals = set(), {}
    for row in cases:
        if not isinstance(row, dict):
            raise ValueError("case must be an object")
        key, group = row.get("id"), row.get("group")
        if not isinstance(key, str) or not key.strip() or key in ids:
            raise ValueError("case identifiers must be nonempty and unique")
        if not isinstance(group, str) or not group.strip():
            raise ValueError("every case must name its input group")
        if not isinstance(row.get("comparison"), dict) or not row["comparison"]:
            raise ValueError("every case must retain its declared comparison policy")
        if "operator" in row and (not isinstance(row["operator"], str) or not row["operator"].strip()):
            raise ValueError("manifest operator identity must be nonempty")
        if "resource_evidence" in row and type(row["resource_evidence"]) is not bool:
            raise ValueError("manifest resource_evidence must be a boolean")
        ids.add(key)
        totals[group] = totals.get(group, 0) + 1
    declared = state.workload.get("case_totals") or {}
    groups = state.workload.get("group_order") or []
    if (not groups or set(totals) != set(groups) or totals != declared
            or any(type(n) is not int or n < 1 for n in declared.values())):
        raise ValueError("manifest does not cover the complete declared input groups and totals")
    return sorted(cases, key=lambda row: row["id"])


def prepare(state, ws, manifest):
    cases = validate_manifest(state, manifest)
    from . import resource_evidence
    resources = resource_evidence.contract(state, ws.root, cases)
    inputs = input_identity(state, ws.root)
    # A runner cannot replace the enumeration under an unchanged input seal.
    contract = state.workload.get("regression_manifest") or {}
    manifest_digest = digest(cases)
    sources = source_identity(state, ws.root)
    if (contract.get("sources") == sources or contract.get("inputs") == inputs) and contract.get("sha256") != manifest_digest:
        raise ValueError("case enumeration or comparison changed under unchanged inputs")
    run = {"schema": SCHEMA, "id": uuid4().hex, "started_at": _now(),
           "sequence": len(state.regression_runs) + 1,
           "inputs": inputs, "program": program_identity(ws.root),
           "manifest_sha256": manifest_digest, "cases": cases,
           "revision": vcs.head(ws.root) or ""}
    if resources:
        run["execution_resources"] = resources
    relative = f"{RUNS}/{run['id']}.json"
    path = ws.root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(run, indent=2) + "\n")
    run_ref = {"path": relative, "sha256": evidence.file_digest(ws.root, relative)}
    state.regression_runs[run["id"]] = run_ref
    state.workload["regression_manifest"] = {"inputs": inputs, "sources": sources, "sha256": manifest_digest}
    return run


def _load_run(state, ws, run_id):
    ref = state.regression_runs.get(run_id) or {}
    path = evidence.resolve(ws.root, ref.get("path", ""))
    if (not ref.get("sha256") or path is None
            or evidence.file_digest(ws.root, ref.get("path", "")) != ref["sha256"]):
        raise ValueError("unknown or changed regression invocation; prepare before executing")
    return json.loads(path.read_text())


def check_report(run, report):
    if not isinstance(report, dict) or report.get("schema") != SCHEMA:
        raise ValueError(f"report schema must be {SCHEMA}")
    if report.get("run_id") != run["id"]:
        raise ValueError("report belongs to another regression invocation")
    if not isinstance(report.get("command"), str) or not report["command"].strip():
        raise ValueError("report must record the executed runner command")
    rows = report.get("cases")
    if not isinstance(rows, list):
        raise ValueError("report must contain per-case execution results")
    expected = {r["id"] for r in run["cases"]}
    seen, failures = set(), []
    for row in rows:
        if not isinstance(row, dict) or row.get("id") not in expected or row["id"] in seen:
            raise ValueError("report contains unknown or duplicate case identifiers")
        seen.add(row["id"])
        for key in ("compiled", "executed", "compared", "passed"):
            if type(row.get(key)) is not bool:
                raise ValueError(f"case {row['id']}: {key} must be a boolean")
        if row["passed"] and not all(row[k] for k in ("compiled", "executed", "compared")):
            raise ValueError("a passing case must have been compiled, executed and compared")
        if not row["passed"]:
            failures.append(row)
    if seen != expected:
        raise ValueError("report is partial: missing declared input cases")
    return failures


def check_resources(state, ws, run, report):
    """Input-required observations are part of the same executed case report."""
    from . import resource_evidence
    expected = resource_evidence.contract(state, ws.root, run["cases"])
    if expected != (run.get("execution_resources") or {}):
        raise ValueError("execution resource contract changed since preparation")
    if not expected:
        return
    rows = {row["id"]: row for row in report["cases"]}
    for case_id in expected["cases"]:
        row = rows[case_id]
        if not row["passed"]:
            continue  # Preserve real failures without inventing successful observations.
        binding = row.get("resource_evidence")
        if (not isinstance(binding, dict) or not binding.get("path") or not binding.get("sha256")
                or evidence.file_digest(ws.root, binding["path"]) != binding["sha256"]):
            raise ValueError(f"case {case_id}: missing or stale required resource evidence")
        artifact = row.get("artifact_sha256")
        if not isinstance(artifact, str) or not artifact:
            raise ValueError(f"case {case_id}: executed artifact identity is required")
        result = resource_evidence.inspect(ws.root, binding["path"], run_id=run["id"],
                                          case_id=case_id, artifact_sha256=artifact,
                                          require_execution=True)
        if not result["ok"]:
            raise ValueError(f"case {case_id}: " + "; ".join(result["errors"]))


def record(state, ws, relative):
    path = evidence.resolve(ws.root, relative)
    if path is None or not path.is_file():
        raise ValueError("regression report must exist inside the project")
    report = json.loads(path.read_text())
    run = _load_run(state, ws, report.get("run_id"))
    failures = check_report(run, report)
    check_resources(state, ws, run, report)
    current_id = state.regression.get("run_id")
    if current_id and current_id != run["id"]:
        current = _load_run(state, ws, current_id)
        if run.get("sequence", 0) <= current.get("sequence", 0):
            raise ValueError("an older invocation cannot supersede a newer result")
    if run["inputs"] != input_identity(state, ws.root) or run["program"] != program_identity(ws.root):
        raise ValueError("program or inputs changed since regression preparation; execute a fresh run")
    sha = evidence.file_digest(ws.root, relative)
    if state.regression.get("run_id") == run["id"] and state.regression.get("invalidated"):
        raise ValueError("a known failure requires a fresh regression invocation")
    previous = state.regression_runs[run["id"]].get("report_sha256")
    if previous and previous != sha:
        raise ValueError("a completed invocation cannot be rebound to another report")
    binding = {"run_id": run["id"], "report": relative, "sha256": sha,
               "recorded_at": _now(), "failed_cases": [r["id"] for r in failures]}
    state.regression_runs[run["id"]]["report_sha256"] = sha
    state.regression = binding
    state.validation = {r["id"]: r["passed"] for r in report["cases"]}
    state.validation_cases = {}
    for case in run["cases"]:
        group = case["group"]
        state.validation_cases[group] = state.validation_cases.get(group, 0) + 1
    state.validation_scope = ", ".join(state.validation_cases)
    return binding


def status(state, ws):
    binding = state.regression
    if not binding:
        return {"status": "UNVERIFIED", "detail": "prepare and record a full input regression; legacy booleans are not execution evidence"}
    try:
        if binding.get("invalidated"):
            raise ValueError(str(binding["invalidated"]))
        run = _load_run(state, ws, binding.get("run_id"))
        path = evidence.resolve(ws.root, binding.get("report", ""))
        if (not binding.get("sha256") or path is None
                or evidence.file_digest(ws.root, binding.get("report", "")) != binding["sha256"]):
            raise ValueError("recorded execution report is missing or changed")
        report = json.loads(path.read_text())
        failures = check_report(run, report)
        check_resources(state, ws, run, report)
        if run["inputs"] != input_identity(state, ws.root) or run["program"] != program_identity(ws.root):
            raise ValueError("input or program identity changed; rerun verification")
        return {"status": "FAIL" if failures else "PASS", "run_id": run["id"],
                "detail": f"{len(run['cases']) - len(failures)}/{len(run['cases'])} input cases passed",
                "failed_cases": [r["id"] for r in failures]}
    except (ValueError, OSError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        return {"status": "UNVERIFIED", "detail": str(exc)}


def migration_preview(state, ws):
    """Read-only assessment. No task completion or invocation is fabricated."""
    result = status(state, ws)
    running = [t.id for t in state.tasks if t.status == "RUNNING"]
    from .manager import guidance
    view = guidance(state, ws)
    proposed = [view["task"]["id"]] if view.get("task") else []
    return {"schema": SCHEMA, "phase": state.phase, "correctness": result,
            "preserved_deliveries": [t.id for t in state.tasks if t.status == "DONE"],
            "ready_work": proposed,
            "excluded_process_work": [t.id for t in state.tasks
                                      if t.status != "DONE" and t.id not in running
                                      and (t.purpose == "advisory" or (
                                          result["status"] == "PASS" and t.capability not in ("optimization", "validation")
                                          and "optimization" not in t.tags))],
            "running_tasks": running,
            "next_action": view["next_action"], "guidance": view,
            "mutates": False}
