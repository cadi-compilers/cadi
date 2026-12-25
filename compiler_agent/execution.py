"""Execution-model evidence: the multi-worker execution contract.

The workflow requires every generated compiler to expose a **configurable**
parallel execution path (a worker count that can be set to one) and to prove
that the path actually runs more than one worker, not merely that it could.
Two small declarative JSON artifacts turn that into a *computed* gate check
rather than a prose promise (``AGENTS.md`` rule 4):

- ``EXECUTION_MODEL.json`` — authored by planning, checked by gate G3.  It
  records how the language's unit of parallel work maps onto the target's
  execution resources: the work unit, a configurable worker count, the work
  distribution mechanism and its partition policies, the synchronization
  requirements, the safety condition under which concurrent workers are valid,
  and the serial fallback.
- ``PARALLEL_EVIDENCE.json`` — authored by validation, checked by gate G8.  It
  records the *measured* proof: the same workload compared across worker counts
  (equivalence), the number of workers observed to have done work, and the
  metric at one worker versus many with a required speed-up.

Nothing here is target-specific.  The mechanism name, the partition names, the
metric, the direction and the correctness-check names are all supplied by the
project; the workflow only checks that they are present, consistent and met.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from .evidence import bind_checks

#: The execution-model mapping authored by planning (gate G3 reads it).
MODEL_ARTIFACT = "EXECUTION_MODEL.json"

#: The measured parallel-execution evidence authored by validation (gate G8).
EVIDENCE_ARTIFACT = "PARALLEL_EVIDENCE.json"

#: The task tag that marks the task owning the work-distribution path.  Gate G5
#: requires at least one such task, and that it is ``DONE``.
EXECUTION_TAG = "parallel-execution"

#: How to interpret the metric.  The workflow never assumes a direction.
DIRECTIONS = ("lower_is_better", "higher_is_better")

#: What the measured parallelism belongs to.  ``generated-code`` is the
#: compiler's own parallel execution path — one compiled artifact whose work the
#: declared execution resources share — and is the only scope that can close a
#: project.  ``harness`` is a driver fanning independent compilations or cases
#: over processes: a throughput property of the toolchain, not of the generated
#: code, and it is satisfied by *any* serial compiler.
PARALLELISM_SCOPES = ("generated-code", "harness")


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _non_empty_str(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _load(root: Path | str, name: str) -> Optional[Dict[str, object]]:
    path = Path(root) / name
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except (ValueError, OSError):
        return None
    return data if isinstance(data, dict) else None


# ---------------------------------------------------------------------------
# EXECUTION_MODEL.json
# ---------------------------------------------------------------------------

def load_model(root: Path | str) -> Optional[Dict[str, object]]:
    """Read the execution-model artifact, or ``None`` when absent/unreadable."""
    return _load(root, MODEL_ARTIFACT)


def validate_model(data: Optional[Dict[str, object]]) -> List[str]:
    """Return a list of schema errors (empty means valid)."""
    if not isinstance(data, dict):
        return ["execution-model artifact must be a JSON object"]
    errors: List[str] = []
    if not _non_empty_str(data.get("work_unit")):
        errors.append("work_unit must be a non-empty string naming the parallel unit")

    workers = data.get("worker_count")
    if not isinstance(workers, dict):
        errors.append("worker_count must be an object with default/max/configurable")
    else:
        default = workers.get("default")
        maximum = workers.get("max")
        if not _is_int(default) or default < 1:
            errors.append("worker_count.default must be an integer >= 1")
        if not _is_int(maximum) or maximum < 2:
            errors.append("worker_count.max must be an integer >= 2 "
                          "(the parallel path must be reachable)")
        if (isinstance(default, int) and isinstance(maximum, int)
                and default > maximum):
            errors.append("worker_count.default must not exceed worker_count.max")
        if workers.get("configurable") is not True:
            errors.append("worker_count.configurable must be true "
                          "(a worker count of one is a valid configuration)")

    distribution = data.get("distribution")
    if not isinstance(distribution, dict):
        errors.append("distribution must be an object with mechanism and partitions")
    else:
        if not _non_empty_str(distribution.get("mechanism")):
            errors.append("distribution.mechanism must be a non-empty string")
        partitions = distribution.get("partitions")
        if not isinstance(partitions, list) or not partitions:
            errors.append("distribution.partitions must be a non-empty list of policies")
        elif not all(_non_empty_str(p) for p in partitions):
            errors.append("distribution.partitions entries must be non-empty strings")

    sync = data.get("synchronization")
    if sync is not None and (not isinstance(sync, list)
                             or not all(_non_empty_str(s) for s in sync)):
        errors.append("synchronization must be a list of strings (may be empty)")

    safety = data.get("safety")
    if not isinstance(safety, dict):
        errors.append("safety must be an object with condition and fallback")
    else:
        if not _non_empty_str(safety.get("condition")):
            errors.append("safety.condition must state when concurrent workers are valid")
        if not _non_empty_str(safety.get("fallback")):
            errors.append("safety.fallback must state the behaviour when it is not")
    evidence = data.get("evidence")
    if evidence is not None and (not isinstance(evidence, list)
                                 or not all(_non_empty_str(e) for e in evidence)):
        errors.append("evidence must be a list of strings, each citing the "
                      "recorded fact (F###) the value was read from")
    return errors


#: Fact references inside a free-text citation.  The execution model is a set
#: of *target* claims -- how many resources run at once, how work reaches them,
#: when concurrent workers preserve the result -- and a plan that states them
#: without naming where they came from is indistinguishable from a plan that
#: guessed.  The requirement starts advisory (the repository hardened the
#: optimisation objective's ``derived_from`` the same way: surfaced for a round
#: before it blocked).
FACT_REFERENCE = re.compile(r"\bF\d+\b")


def cited_facts(data: Optional[Dict[str, object]]) -> List[str]:
    """The fact ids the execution model cites, deduplicated, in order."""
    if not isinstance(data, dict):
        return []
    found: List[str] = []
    for item in data.get("evidence") or []:
        for match in FACT_REFERENCE.findall(str(item)):
            if match not in found:
                found.append(match)
    return found


def write_model(
    root: Path | str,
    *,
    work_unit: str,
    workers_default: int,
    workers_max: int,
    mechanism: str,
    partitions: Sequence[str],
    synchronization: Optional[Sequence[str]] = None,
    safety_condition: str = "",
    fallback: str = "",
    evidence: Optional[Sequence[str]] = None,
) -> Dict[str, object]:
    """Validate and write the execution-model artifact; raise on an invalid shape."""
    data: Dict[str, object] = {
        "schema_version": 1,
        "work_unit": work_unit,
        "worker_count": {"default": workers_default, "max": workers_max,
                         "configurable": True},
        "distribution": {"mechanism": mechanism, "partitions": [str(p) for p in partitions]},
        "synchronization": [str(s) for s in (synchronization or [])],
        "safety": {"condition": safety_condition, "fallback": fallback},
    }
    if evidence:
        data["evidence"] = [str(e) for e in evidence]
    errors = validate_model(data)
    if errors:
        raise ValueError("invalid execution model: " + "; ".join(errors))
    (Path(root) / MODEL_ARTIFACT).write_text(json.dumps(data, indent=2) + "\n")
    return data


def model_line(data: Dict[str, object]) -> str:
    """A one-line human summary for logs and renderers."""
    workers = data.get("worker_count") or {}
    distribution = data.get("distribution") or {}
    return (
        f"work_unit={data.get('work_unit')}, workers="
        f"{workers.get('default')}..{workers.get('max')} "
        f"configurable={workers.get('configurable')}, "
        f"distribution={distribution.get('mechanism')} "
        f"partitions={distribution.get('partitions')}"
    )


# ---------------------------------------------------------------------------
# PARALLEL_EVIDENCE.json
# ---------------------------------------------------------------------------

def load_evidence(root: Path | str) -> Optional[Dict[str, object]]:
    """Read the parallel-execution evidence, or ``None`` when absent/unreadable."""
    return _load(root, EVIDENCE_ARTIFACT)


def validate_evidence(data: Optional[Dict[str, object]]) -> List[str]:
    """Return a list of schema errors (empty means valid)."""
    if not isinstance(data, dict):
        return ["parallel evidence artifact must be a JSON object"]
    errors: List[str] = []
    if not _non_empty_str(data.get("metric")):
        errors.append("metric must be a non-empty string")
    measurement = data.get("measurement")
    if not isinstance(measurement, dict):
        errors.append("measurement must describe a real runtime timing measurement")
    else:
        if measurement.get("kind") != "runtime":
            errors.append("measurement.kind must be runtime, not a static proxy")
        for key in ("tool", "unit"):
            if not _non_empty_str(measurement.get(key)):
                errors.append(f"measurement.{key} must be declared")
        if measurement.get("steady_state") is not True:
            errors.append("measurement.steady_state must be true")
        for key in ("warmups", "samples"):
            if not _is_int(measurement.get(key)) or int(measurement[key]) < (1 if key == "warmups" else 3):
                errors.append(f"measurement.{key} does not contain enough runtime measurements")
    if data.get("direction", "lower_is_better") not in DIRECTIONS:
        errors.append(f"direction must be one of {list(DIRECTIONS)}")
    for key in ("baseline", "final", "required_speedup"):
        if not _is_number(data.get(key)):
            errors.append(f"{key} must be a number")
    required = data.get("required_speedup")
    if _is_number(required) and float(required) <= 1.0:  # type: ignore[arg-type]
        errors.append("required_speedup must be greater than 1.0")
    counts = data.get("worker_counts")
    if not isinstance(counts, list) or len(counts) < 2 \
            or not all(_is_int(c) and c >= 1 for c in counts):
        errors.append("worker_counts must be a list of at least two integers >= 1")
    elif not any(c == 1 for c in counts) or not any(c > 1 for c in counts):
        errors.append("worker_counts must include one worker and at least one "
                      "count greater than one")
    observed = data.get("observed_workers")
    if not _is_int(observed) or observed < 1:
        errors.append("observed_workers must be an integer >= 1")
    elif observed < 2:
        errors.append("observed_workers must be greater than one: the parallel "
                      "path must be observed to run, not merely be reachable")
    checks = data.get("correctness_checks")
    if not isinstance(checks, list) or not checks:
        errors.append("correctness_checks must be a non-empty list of {name, pass}")
    else:
        for i, c in enumerate(checks):
            if not isinstance(c, dict) or not _non_empty_str(c.get("name")) \
                    or not isinstance(c.get("pass"), bool):
                errors.append(f"correctness_checks[{i}] must be {{name: str, pass: bool}}")
                break
            reference = c.get("evidence")
            if reference is not None and (not isinstance(reference, str)
                                          or not reference.strip()):
                errors.append(
                    f"correctness_checks[{i}].evidence must be a non-empty path")
                break
            if isinstance(reference, str) and Path(reference.strip()).name == EVIDENCE_ARTIFACT:
                # A check citing the artifact that holds it can never re-verify:
                # the digest is stamped before the file is written (AM0231).
                errors.append(
                    f"correctness_checks[{i}].evidence cites {EVIDENCE_ARTIFACT} "
                    "itself: cite the per-worker log, output digest or raw result "
                    "instead")
                break
            if c.get("sha256") is not None and not isinstance(c.get("sha256"), str):
                errors.append(f"correctness_checks[{i}].sha256 must be a string")
                break
    if not _non_empty_str(data.get("scope")):
        errors.append("scope must state which workload and worker counts were measured")
    scope_class = data.get("parallelism_scope")
    if not _non_empty_str(scope_class) or scope_class not in PARALLELISM_SCOPES:
        errors.append("parallelism_scope must be one of " + str(list(PARALLELISM_SCOPES)))
    if not _non_empty_str(data.get("work_unit")):
        errors.append("work_unit must name the parallel unit the artifact executes "
                      "(and match the execution model)")
    if not _non_empty_str(data.get("artifact")):
        errors.append("artifact must name the single compiled artifact that was run")
    evidence = data.get("worker_evidence")
    if not isinstance(evidence, list) or not evidence \
            or not all(_non_empty_str(e) for e in evidence):
        errors.append("worker_evidence must be a non-empty list of strings: how the "
                      "work was split inside the artifact (ranges, counts, owners)")
    harness = data.get("harness_throughput")
    if harness is not None:
        if not isinstance(harness, dict):
            errors.append("harness_throughput must be an object when present")
        else:
            if not _non_empty_str(harness.get("metric")):
                errors.append("harness_throughput.metric must be a non-empty string")
            for key in ("baseline", "final"):
                if not _is_number(harness.get(key)):
                    errors.append(f"harness_throughput.{key} must be a number")
            counts = harness.get("worker_counts")
            if not isinstance(counts, list) or not all(_is_int(c) and c >= 1
                                                       for c in counts):
                errors.append("harness_throughput.worker_counts must be a list of integers")
    revision = data.get("revision")
    if revision is not None and not isinstance(revision, str):
        errors.append("revision must be a string")
    epoch = data.get("epoch")
    if epoch is not None and (not _is_int(epoch) or epoch < 0):
        errors.append("epoch must be a non-negative integer")
    return errors


def evaluate_evidence(data: Dict[str, object]) -> Dict[str, object]:
    """Derive the gate outcome from the numbers instead of trusting a flag."""
    direction = data.get("direction", "lower_is_better")
    baseline = float(data.get("baseline", 0.0))  # type: ignore[arg-type]
    final = float(data.get("final", 0.0))  # type: ignore[arg-type]
    required = float(data.get("required_speedup", 1.0))  # type: ignore[arg-type]
    if direction == "higher_is_better":
        speedup = (final / baseline) if baseline else 0.0
    else:
        speedup = (baseline / final) if final else 0.0
    counts = data.get("worker_counts") or []
    observed = data.get("observed_workers", 0)
    multi_worker = (any(_is_int(c) and c > 1 for c in counts)
                    and _is_int(observed) and observed > 1)
    checks = data.get("correctness_checks") or []
    checks_ok = all(bool(c.get("pass")) for c in checks if isinstance(c, dict))
    scaling_ok = speedup >= required
    # One compiled artifact whose work several execution resources shared, with
    # the split recorded, is evidence about the compiler.  A driver fanning
    # independent cases over processes is evidence about the driver.
    scope_class = str(data.get("parallelism_scope") or "")
    generated_code = scope_class == "generated-code"
    distribution_recorded = bool(data.get("worker_evidence"))
    return {
        "speedup": speedup,
        "required_speedup": required,
        "scaling_ok": scaling_ok,
        "checks_ok": checks_ok,
        "multi_worker_observed": multi_worker,
        "parallelism_scope": scope_class,
        "generated_code": generated_code,
        "distribution_recorded": distribution_recorded,
        "goal_satisfied": (scaling_ok and checks_ok and multi_worker
                           and generated_code and distribution_recorded),
    }


def write_evidence(
    root: Path | str,
    *,
    metric: str,
    direction: str,
    worker_counts: Sequence[int],
    baseline: float,
    final: float,
    required_speedup: float,
    observed_workers: int,
    correctness_checks: Sequence[Dict[str, object]],
    scope: str,
    measurement: Optional[Dict[str, object]] = None,
    parallelism_scope: str = "generated-code",
    work_unit: str = "",
    artifact: str = "",
    worker_evidence: Optional[Sequence[str]] = None,
    harness_throughput: Optional[Dict[str, object]] = None,
    revision: str = "",
    epoch: int = 0,
) -> Dict[str, object]:
    """Validate and write the parallel evidence; raise on an invalid shape.

    The evidence is about the **generated code**: one compiled artifact whose
    work the declared execution resources shared, with the split recorded.  A
    driver fanning independent compilations over processes belongs in
    ``harness_throughput``, because it says nothing about the compiler (any
    serial compiler scales that way).

    A correctness check may cite an ``evidence`` path; its digest is stamped here
    so gate G8 can tell whether the artifact it verified is still the same one.
    """
    root_path = Path(root)
    data: Dict[str, object] = {
        "schema_version": 1,
        "metric": metric,
        "direction": direction,
        "worker_counts": [int(c) for c in worker_counts],
        "baseline": baseline,
        "final": final,
        "required_speedup": required_speedup,
        "observed_workers": int(observed_workers),
        "parallelism_scope": parallelism_scope,
        "measurement": dict(measurement or {}),
        "work_unit": work_unit,
        "artifact": artifact,
        "worker_evidence": [str(e) for e in (worker_evidence or [])],
        "correctness_checks": bind_checks(root_path, correctness_checks),
        "scope": scope,
        "epoch": int(epoch),
    }
    if harness_throughput is not None:
        data["harness_throughput"] = dict(harness_throughput)
    if revision:
        data["revision"] = revision
    errors = validate_evidence(data)
    if errors:
        raise ValueError("invalid parallel evidence: " + "; ".join(errors))
    (root_path / EVIDENCE_ARTIFACT).write_text(json.dumps(data, indent=2) + "\n")
    return data


def outcome_line(data: Dict[str, object]) -> str:
    """A one-line human summary for logs and renderers."""
    outcome = evaluate_evidence(data)
    return (
        f"{data.get('metric')} at {data.get('worker_counts')} workers "
        f"[{data.get('parallelism_scope')}] on {data.get('artifact')!r}: "
        f"{data.get('baseline')} -> {data.get('final')} "
        f"(speedup={outcome['speedup']:.2f} required={outcome['required_speedup']}, "
        f"observed_workers={data.get('observed_workers')}, "
        f"generated_code={outcome['generated_code']}, "
        f"checks_ok={outcome['checks_ok']}, met={outcome['goal_satisfied']})"
    )
