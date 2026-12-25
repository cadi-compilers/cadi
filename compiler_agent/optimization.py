"""Optimization-phase evidence: the measured-improvement artifact.

The optimization phase must prove two things at once:

1. the compiler got measurably better on a *metric derived from the project's
   own facts*, and
2. it still passes its correctness suite.

Both are read from a small declarative JSON artifact so gate G9 is **computed
from evidence** rather than asserted by hand (``AGENTS.md`` rule 4).  Nothing
here is target-specific: the metric name, its direction and the correctness
check names all come from the project, and the metric may be any executable
measurement (a deterministic counter, repeated wall-clock medians, ...).

The artifact is written by ``compiler_agent optimize`` (or directly) as:

```json
{
  "schema_version": 1,
  "metric": "<opaque metric name chosen from the environment facts>",
  "direction": "lower_is_better" | "higher_is_better",
  "baseline": 698.9,
  "final": 39.5,
  "goal": "improve" | "hold",
  "checks": [{"name": "<correctness check>", "pass": true}],
  "cross_check": {"name": "<a runtime quantity>", "value": 71.2, "unit": "ms"}
}
```

``cross_check`` is optional but expected: a measured runtime quantity recorded
alongside a static-only metric, so a lower instruction count cannot be mistaken
for faster code without a number behind it.

``workload.evidence`` records the actual benchmark report; the engine stamps
its digest and G9 checks it again. Workload sizing metadata is optional and
does not impose cache or launch-span ratios.

```json
{
  "metric": "bytes_per_second",
  "baseline": 3.1e7,
  "final": 8.2e9,
  "workload": {
    "name": "<the workload the project measured>",
    "evidence": "docs/compiler-agent/benchmark_report.txt"
  }
}
```

Gate G9 requires an actual measured improvement and current full-input
regression. Extra audit objectives and profiling records remain advisory
and cannot force another repair round.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from .evidence import bind_checks

#: The optimization-plan artifact (prose, authored online from the facts).
PLAN_ARTIFACT = "OPTIMIZATION_PLAN.md"
PLAN_HEADING = "# Optimization plan"

#: Scope optional profile integrity diagnostics to the task's original round.
#: A later round may reuse a profile filename without invalidating old tasks.
ROUND_TAG_PREFIX = "optimization-round-"


def optimization_round_tag(round_no: int) -> str:
    return f"{ROUND_TAG_PREFIX}{int(round_no)}"


def resolve_project_artifact(root: Path | str, value: str) -> Optional[Path]:
    """Resolve a project-relative artifact path, refusing to leave the root."""
    root_path = Path(root).resolve()
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = root_path / candidate
    try:
        resolved = candidate.resolve()
    except OSError:
        return None
    try:
        resolved.relative_to(root_path)
    except ValueError:
        return None
    return resolved


def normalize_string_list(value: object) -> List[str]:
    """Coerce a task list field that may be a string into a list of strings.

    A string is one element, never a sequence of characters: the profile-driven
    path once exploded ``acceptance="corpus stays green"`` into 18 one-letter
    criteria because only the first field happened to special-case strings.
    """
    if value is None:
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value).strip()
    return [text] if text else []


#: The measured-result artifact (machine-readable, gate G9 reads it).
METRICS_ARTIFACT = "OPTIMIZATION_METRICS.json"

#: The archived metrics of a finished round, under the project's state directory
#: (`reopen` moves the live artifact here).  The name has exactly one source: the
#: gate compares this round's measured shapes with the previous round's, and a
#: second copy of the string silently pointed at a file that never existed.
def round_archive_name(round_no: int) -> str:
    return f"OPTIMIZATION_METRICS.round-{int(round_no)}.json"


# -- the profiling campaign: how wide its evidence is, and how fresh ---------

#: The keys the engine reads out of the normalized campaign manifest a bundle
#: cites.  It reads three things and nothing else: which workloads were
#: profiled (how *wide* the evidence is), which declared constructs each one
#: exercises (the denominator), and the revision the campaign was collected at
#: (how *fresh* the evidence is).  Every value stays opaque project data -- the
#: workflow counts ids and compares revisions, and interprets neither.
MANIFEST_REQUIRED_KEYS = ("compiler", "workloads")

#: The evidence breadth below which a bundle may not claim to be a *general*
#: transformation.  A transformation derived from one profiled workload is a
#: specialisation of that case however it is labelled, and its honest home is a
#: fastpath with a checked general-path fallback.  Before this, the only
#: computed difference between a targeted bundle and a fastpath was that the
#: fastpath had to name a fallback -- so the cheaper label was the dishonest
#: one, and a one-case specialisation filed as `targeted` kept no general path
#: at all.
GENERAL_TRANSFORMATION_MIN_WORKLOADS = 2


def _plural_items(data: Dict[str, object], plural: str,
                  singular: str) -> List[Dict[str, object]]:
    """Read a declaration that may be one object or a list of them.

    The campaign manifest declared a single ``workload`` and a single
    ``invocation``, and that is what made "profile one case, write one pass"
    the only shape the artifact could express: the authoritative, digest-bound
    evidence of a whole round could describe exactly one case.  Both are lists
    now, and the singular spelling is read as a one-element list so a manifest
    written before the plural form still parses.
    """
    value = data.get(plural)
    if value is None:
        value = data.get(singular)
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def parse_profile_manifest(data: object) -> Dict[str, object]:
    """The three computed facts the engine needs from a campaign manifest.

    Returns ``{"ok", "errors", "workloads", "invocations", "revision",
    "artifact_sha256"}``, where each workload is reduced to the two fields the
    workflow interprets: its opaque ``id`` and the declared ``constructs`` it
    exercises.  No filesystem -- the caller reads the file.
    """
    blank: Dict[str, object] = {
        "ok": False, "errors": [], "workloads": [], "invocations": [],
        "revision": "", "artifact_sha256": "", "campaign_id": ""}
    if not isinstance(data, dict):
        blank["errors"] = ["the cited profile must be a JSON object: the "
                           "engine computes the evidence's width and freshness "
                           "from the normalized campaign manifest"]
        return blank
    errors: List[str] = []
    workloads: List[Dict[str, object]] = []
    seen = set()
    for index, item in enumerate(_plural_items(data, "workloads", "workload")):
        name = str(item.get("id") or "").strip()
        if not name:
            errors.append(f"workloads[{index}].id is required: it is what an "
                          "observation's scope and a recommendation's "
                          "observed_in refer to")
            continue
        if name in seen:
            errors.append(f"workloads[{index}].id {name!r} appears twice")
            continue
        seen.add(name)
        constructs = [str(x).strip() for x in
                      normalize_string_list(item.get("constructs"))
                      if str(x).strip()]
        if not constructs:
            errors.append(
                f"workloads[{index}] ({name}) declares no constructs: name the "
                "declared constructs it exercises, so the campaign's coverage "
                "is counted against the project's own declared surface instead "
                "of against the corpus it happened to run")
        workloads.append({"id": name, "constructs": constructs})
    if not workloads:
        errors.append("the manifest declares no workloads: a campaign that "
                      "profiled nothing cannot justify a bundle")
    compiler = data.get("compiler")
    revision = ""
    artifact_sha = ""
    if not isinstance(compiler, dict):
        errors.append(
            "compiler.revision records the revision the campaign was collected "
            "at; without it nothing can tell whether the evidence still "
            "describes the program that is being changed")
    else:
        revision = str(compiler.get("revision") or "").strip()
        if not revision:
            errors.append("compiler.revision must be a non-empty revision")
        artifact = compiler.get("artifact")
        if isinstance(artifact, dict):
            artifact_sha = str(artifact.get("sha256") or "").strip()
    return {"ok": not errors, "errors": errors, "workloads": workloads,
            "invocations": _plural_items(data, "invocations", "invocation"),
            "revision": revision, "artifact_sha256": artifact_sha,
            "campaign_id": str(data.get("campaign_id") or "").strip()}


#: How to interpret the metric.  The workflow never assumes a direction.
DIRECTIONS = ("lower_is_better", "higher_is_better")

#: ``improve`` requires the metric to move; ``hold`` only forbids a regression.
#: ``hold`` is an explicit, independently reviewed statement that no
#: transformation is profitable for this target, not a silent opt-out.
GOALS = ("improve", "hold")

def load_metrics(root: Path | str) -> Optional[Dict[str, object]]:
    """Read the metrics artifact, or ``None`` when absent/unreadable."""
    path = Path(root) / METRICS_ARTIFACT
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except (ValueError, OSError):
        return None
    return data if isinstance(data, dict) else None


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate_metrics(data: Optional[Dict[str, object]]) -> List[str]:
    """Return a list of schema errors (empty means valid)."""
    if not isinstance(data, dict):
        return ["metrics artifact must be a JSON object"]
    errors: List[str] = []
    if not isinstance(data.get("metric"), str) or not str(data["metric"]).strip():
        errors.append("metric must be a non-empty string")
    if data.get("direction", "lower_is_better") not in DIRECTIONS:
        errors.append(f"direction must be one of {list(DIRECTIONS)}")
    for key in ("baseline", "final"):
        if not _is_number(data.get(key)):
            errors.append(f"{key} must be a number")
    if data.get("goal", "improve") not in GOALS:
        errors.append(f"goal must be one of {list(GOALS)}")
    unit = data.get("unit")
    if unit is not None and (not isinstance(unit, str) or not unit.strip()):
        errors.append("unit must be a non-empty string when present")
    checks = data.get("checks")
    if not isinstance(checks, list) or not checks:
        errors.append("checks must be a non-empty list of {name, pass}")
    else:
        for i, c in enumerate(checks):
            if not isinstance(c, dict) or not isinstance(c.get("name"), str) \
                    or not isinstance(c.get("pass"), bool):
                errors.append(f"checks[{i}] must be {{name: str, pass: bool}}")
                break
            reference = c.get("evidence")
            if reference is not None and (not isinstance(reference, str)
                                          or not reference.strip()):
                errors.append(f"checks[{i}].evidence must be a non-empty path")
                break
            if isinstance(reference, str) and Path(reference.strip()).name == METRICS_ARTIFACT:
                # The digest is stamped before the file is written, so a check
                # citing its own container can never re-verify (AM0231).
                errors.append(
                    f"checks[{i}].evidence cites {METRICS_ARTIFACT} itself: cite an "
                    "independent artifact, because the digest is stamped before this "
                    "file is written and a self-cite can never re-verify")
                break
            if c.get("sha256") is not None and not isinstance(c.get("sha256"), str):
                errors.append(f"checks[{i}].sha256 must be a string")
                break
    revision = data.get("revision")
    if revision is not None and not isinstance(revision, str):
        errors.append("revision must be a string")
    digest = data.get("objective_sha256")
    if digest is not None and not isinstance(digest, str):
        errors.append("objective_sha256 must be a string")
    epoch = data.get("epoch")
    if epoch is not None and (not isinstance(epoch, int) or isinstance(epoch, bool)
                              or epoch < 0):
        errors.append("epoch must be a non-negative integer")
    cross = data.get("cross_check")
    if cross is not None:
        if not isinstance(cross, dict):
            errors.append("cross_check must be an object")
        else:
            if not isinstance(cross.get("name"), str) or not str(cross.get("name")).strip():
                errors.append("cross_check.name must be a non-empty string")
            if not _is_number(cross.get("value")):
                errors.append("cross_check.value must be a number")
            if not isinstance(cross.get("unit"), str):
                errors.append("cross_check.unit must be a string")
    # Shape/profiling metadata is diagnostic. A self-citation cannot establish
    # a benchmark measurement; G9 checks the independent report binding.
    if data.get("workload") is not None:
        block = data.get("workload")
        if isinstance(block, dict) and isinstance(block.get("evidence"), str) \
                and Path(str(block["evidence"]).strip()).name == METRICS_ARTIFACT:
            errors.append(
                f"workload.evidence cites {METRICS_ARTIFACT} itself; cite the "
                "benchmark report the numbers were read from instead")
    return errors


def evaluate_metrics(data: Dict[str, object]) -> Dict[str, object]:
    """Derive the gate outcome from the numbers instead of trusting a flag."""
    direction = data.get("direction", "lower_is_better")
    baseline = float(data.get("baseline", 0.0))  # type: ignore[arg-type]
    final = float(data.get("final", 0.0))  # type: ignore[arg-type]
    goal = data.get("goal", "improve")
    if direction == "higher_is_better":
        improved = final > baseline
        not_worse = final >= baseline
    else:
        improved = final < baseline
        not_worse = final <= baseline
    checks = data.get("checks") or []
    checks_ok = all(bool(c.get("pass")) for c in checks if isinstance(c, dict))
    goal_satisfied = improved if goal == "improve" else not_worse
    delta = ((final - baseline) / baseline) if baseline else 0.0
    return {
        "improved": improved,
        "not_worse": not_worse,
        "checks_ok": checks_ok,
        "goal_satisfied": goal_satisfied,
        "delta_fraction": delta,
        "has_cross_check": isinstance(data.get("cross_check"), dict),
    }


def write_metrics(
    root: Path | str,
    *,
    metric: str,
    direction: str = "lower_is_better",
    baseline: float,
    final: float,
    goal: str = "improve",
    checks: Optional[Sequence[Dict[str, object]]] = None,
    cross_check: Optional[Dict[str, object]] = None,
    workload: Optional[Dict[str, object]] = None,
    unit: str = "",
    revision: str = "",
    epoch: int = 0,
    objective_sha256: str = "",
    profile: Optional[Dict[str, object]] = None,
) -> Dict[str, object]:
    """Validate and write the metrics artifact; raise on an invalid shape.

    Every check may cite an ``evidence`` path; the file's digest is stamped here
    so gate G9 can tell whether the artifact it verified is still the same one
    (see :mod:`compiler_agent.evidence`).
    """
    root_path = Path(root)
    data: Dict[str, object] = {
        "schema_version": 1,
        "metric": metric,
        "direction": direction,
        "baseline": baseline,
        "final": final,
        "goal": goal,
        "checks": bind_checks(root_path, checks),
        "epoch": int(epoch),
    }
    if revision:
        data["revision"] = revision
    # The objective this measurement was taken under.  Stamping its digest makes
    # the order auditable: rewriting the objective after seeing the result is
    # detectable, so a failed round cannot be made to look met by lowering the
    # bar.
    if objective_sha256:
        data["objective_sha256"] = objective_sha256
    if unit:
        data["unit"] = unit
    if cross_check is not None:
        data["cross_check"] = dict(cross_check)
    if workload is not None:
        block = dict(workload)
        evidence = block.get("evidence")
        if isinstance(evidence, str) and evidence.strip():
            # Same rule as every correctness check: a cited artifact is stamped
            # here and recomputed by the gate, so the workload numbers cannot
            # outlive the report they were read from.
            from .evidence import file_digest
            block["sha256"] = file_digest(root_path, evidence.strip())
        data["workload"] = block
    if profile is not None:
        block = dict(profile)
        artifact = block.get("artifact")
        if isinstance(artifact, str) and artifact.strip():
            from .evidence import file_digest
            block["artifact_sha256"] = file_digest(root_path, artifact.strip())
        data["profile"] = block
    errors = validate_metrics(data)
    if errors:
        raise ValueError("invalid optimization metrics: " + "; ".join(errors))
    (root_path / METRICS_ARTIFACT).write_text(json.dumps(data, indent=2) + "\n")
    return data


def outcome_line(data: Dict[str, object]) -> str:
    """A one-line human summary for logs and renderers."""
    outcome = evaluate_metrics(data)
    cross = data.get("cross_check")
    extra = ""
    if isinstance(cross, dict):
        extra = (f", cross-check {cross.get('name')}={cross.get('value')}"
                 f" {cross.get('unit') or ''}".rstrip())
    return (
        f"{data.get('metric')}: {data.get('baseline')} -> {data.get('final')} "
        f"({outcome['delta_fraction'] * 100:+.1f}%, goal={data.get('goal')}, "
        f"met={outcome['goal_satisfied']}, checks_ok={outcome['checks_ok']}{extra})"
    )
