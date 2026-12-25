"""Evaluate optional optimization targets for manager and audit advice.

AUDIT_OBJECTIVE.json describes a metric, improvement targets, evidence anchors
and round limits. The evaluator reports met/continue/reopen/exhausted; it never
changes project phase or adds a completion gate. The manager decides whether to
schedule another round. Current measured improvement and full input comparison
remain the engine's acceptance conditions.

Objective digests and measurement bindings preserve the meaning of the advice:
rewriting a target after measuring cannot retroactively satisfy the old target.
Efficiency and noise estimates still require the declared measurement anchors.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from .evidence import file_digest
from .optimization import DIRECTIONS, GOALS, load_metrics

#: The objective artifact (machine-readable; the manager owns it).
OBJECTIVE_ARTIFACT = "AUDIT_OBJECTIVE.json"

#: ``derived_from`` entries name a recorded artifact.  A roofline bound must
#: cite *facts*: an assumed bound (or one back-computed from the measurement it
#: scores) makes the efficiency gate circular — the achieved value can always be
#: made to sit at 99% of a bound chosen after the fact.
_FACT_REF = re.compile(r"^F\d+$")


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def load_objective(root: Path | str) -> Optional[Dict[str, object]]:
    """Read the objective artifact, or ``None`` when absent/unreadable."""
    path = Path(root) / OBJECTIVE_ARTIFACT
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except (ValueError, OSError):
        return None
    return data if isinstance(data, dict) else None


def validate_objective(data: Optional[Dict[str, object]]) -> List[str]:
    """Return a list of schema errors (empty means valid)."""
    if not isinstance(data, dict):
        return ["objective artifact must be a JSON object"]
    errors: List[str] = []
    if not isinstance(data.get("metric"), str) or not str(data["metric"]).strip():
        errors.append("metric must be a non-empty string")
    unit = data.get("unit")
    if unit is not None and (not isinstance(unit, str) or not unit.strip()):
        errors.append("unit must be a non-empty string when present")
    if data.get("direction", "lower_is_better") not in DIRECTIONS:
        errors.append(f"direction must be one of {list(DIRECTIONS)}")
    if data.get("goal", "improve") not in GOALS:
        errors.append(f"goal must be one of {list(GOALS)}")
    metric_class = data.get("metric_class", "")
    if not isinstance(metric_class, str):
        errors.append("metric_class must be a string")
    upper = data.get("upper_bound")
    if upper is not None and (not _is_number(upper) or float(upper) <= 0):
        errors.append("upper_bound must be a positive number or absent")
    min_efficiency = data.get("min_efficiency", 0.0)
    if not _is_number(min_efficiency) or not (0.0 <= float(min_efficiency) <= 1.0):
        errors.append("min_efficiency must be a number in [0, 1]")
    if float(min_efficiency) > 0 and upper is None:
        errors.append("min_efficiency requires an upper_bound (the theoretical best)")
    target = data.get("target")
    if target is not None and not _is_number(target):
        errors.append("target must be a number or absent")
    if not _is_number(data.get("min_improvement", 0.0)) or float(data.get("min_improvement", 0.0)) < 0:
        errors.append("min_improvement must be a non-negative number")
    speedup = data.get("required_speedup", 1.0)
    if not _is_number(speedup) or float(speedup) < 1.0:
        errors.append("required_speedup must be a number >= 1")
    rounds = data.get("max_rounds", 1)
    if not isinstance(rounds, int) or isinstance(rounds, bool) or rounds < 1:
        errors.append("max_rounds must be an integer >= 1")
    noise = data.get("noise_fraction", 0.0)
    if not _is_number(noise) or not (0.0 <= float(noise) < 1.0):
        errors.append("noise_fraction must be a number in [0, 1)")
    elif float(noise) > 0:
        # The floor is what classifies a gain as real; it must come from a
        # recorded measurement spread, not a guess (a per-launch spread of a
        # superseded configuration made real gains read as flat).
        source = data.get("noise_source")
        if not isinstance(source, str) or not _FACT_REF.match(source.strip()):
            errors.append(
                "noise_fraction requires noise_source naming the Fact (F###) that "
                "records the measurement spread the floor was derived from")
    flat = data.get("max_flat_rounds", 1)
    if not isinstance(flat, int) or isinstance(flat, bool) or flat < 1:
        errors.append("max_flat_rounds must be an integer >= 1")
    checks = data.get("checks", [])
    if not isinstance(checks, list) or not all(isinstance(c, str) and c.strip() for c in checks):
        errors.append("checks must be a list of non-empty strings")
    if not isinstance(data.get("rationale", ""), str):
        errors.append("rationale must be a string")
    derived = data.get("derived_from", [])
    if not isinstance(derived, list) or not all(isinstance(d, str) for d in derived):
        errors.append("derived_from must be a list of strings")
    elif _is_number(min_efficiency) and float(min_efficiency) > 0:
        refs = [str(d).strip() for d in derived if str(d).strip()]
        bad = [r for r in refs if not _FACT_REF.match(r)]
        if not refs:
            errors.append(
                "min_efficiency requires derived_from: the bound must be evidenced")
        elif bad:
            errors.append(
                "min_efficiency requires derived_from to name Fact ids (F###): "
                f"{bad} are not facts, so the roofline bound is assumed or "
                "self-measured and the efficiency gate would be circular")
    # The workflow scores one headline metric.  A project that declares
    # per-class floors here is assuming they are enforced; they are not, so the
    # field is a loud error rather than a silently ignored one.
    if "class_floors" in data:
        errors.append(
            "class_floors is not scored: gate G9 tracks one headline metric, so "
            "per-class floors are not enforced — express the objective as a "
            "single metric or remove class_floors")
    if _is_number(min_efficiency) and float(min_efficiency) > 0:
        achievable = data.get("achievable")
        if not _is_number(achievable) or float(achievable) <= 0:
            errors.append(
                "min_efficiency requires achievable: the best value measured to be "
                "reachable on this machine (a required fraction is otherwise a free "
                "parameter a run can lower until its result passes)")
        elif _is_number(upper) and float(achievable) > float(upper):
            errors.append("achievable must not exceed upper_bound")
        source = data.get("achievable_source")
        if not isinstance(source, str) or not _FACT_REF.match(source.strip()):
            errors.append(
                "achievable_source must name the Fact that records the achievable "
                "value (F###)")
    return errors


def evaluate_objective(data: Optional[Dict[str, object]],
                       metrics: Optional[Dict[str, object]],
                       round_no: Optional[int] = None,
                       prior_improvements: Optional[List[float]] = None) -> Dict[str, object]:
    """Derive the objective's outcome from the numbers, not a flag.

    ``metrics`` is the project's measured result (``OPTIMIZATION_METRICS.json``)
    or ``None``.  ``prior_improvements`` are the earlier rounds' per-round
    improvement fractions (oldest first), used for the noise floor and the
    marginal-return rule.  ``decision`` is one of ``continue`` (not measured
    yet), ``met``, ``reopen`` (unmet, rounds remain) or ``exhausted``.
    """
    data = data or {}
    direction = str(data.get("direction", "lower_is_better"))
    goal = str(data.get("goal", "improve"))
    metric_class = str(data.get("metric_class", ""))
    target = data.get("target")
    upper_bound = data.get("upper_bound")
    min_efficiency = float(data.get("min_efficiency", 0.0) or 0.0)
    min_improvement = float(data.get("min_improvement", 0.0) or 0.0)
    # A gain within the measurement noise is not a gain.
    noise_fraction = float(data.get("noise_fraction", 0.0) or 0.0)
    # Stop reopening once the last rounds have all been flat.
    max_flat_rounds = int(data.get("max_flat_rounds", 2) or 2)
    required_speedup = float(data.get("required_speedup", 1.0) or 1.0)
    max_rounds = int(data.get("max_rounds", 1) or 1)
    required_checks = [str(c) for c in (data.get("checks") or [])]
    achievable = data.get("achievable")
    achievable_source = str(data.get("achievable_source") or "").strip()

    baseline = final = None
    if isinstance(metrics, dict) and _is_number(metrics.get("baseline")) \
            and _is_number(metrics.get("final")):
        baseline = float(metrics["baseline"])  # type: ignore[arg-type]
        final = float(metrics["final"])  # type: ignore[arg-type]

    # The objective must be evaluated against the *same* measurement it names.
    # Comparing an objective metric with a different measured metric produced
    # nonsense (a wall-clock value scored against a bandwidth bound), so a
    # metric/direction mismatch makes the objective un-evaluable: it is
    # reported as ``invalid`` and never enforced (option A), never silently
    # scored.
    objective_metric = str(data.get("metric") or "").strip()
    measured_metric = str(metrics.get("metric") or "").strip() if isinstance(metrics, dict) else ""
    measured_direction = str(metrics.get("direction") or "").strip() if isinstance(metrics, dict) else ""
    objective_unit = str(data.get("unit") or "").strip()
    measured_unit = str(metrics.get("unit") or "").strip() if isinstance(metrics, dict) else ""
    metric_mismatch = bool(objective_metric and measured_metric
                           and objective_metric != measured_metric)
    direction_mismatch = bool(measured_direction and measured_direction != direction)
    unit_mismatch = bool(objective_unit and measured_unit and objective_unit != measured_unit)
    mismatch = metric_mismatch or direction_mismatch or unit_mismatch
    reason = ""
    if metric_mismatch:
        reason = (f"the objective metric {objective_metric!r} does not match the "
                  f"measured metric {measured_metric!r}")
    elif direction_mismatch:
        reason = (f"the objective direction {direction!r} does not match the "
                  f"measured direction {measured_direction!r}")
    elif unit_mismatch:
        reason = (f"the objective unit {objective_unit!r} does not match the "
                  f"measured unit {measured_unit!r}")

    measured = baseline is not None and final is not None
    if mismatch:
        # a mismatched objective is not evaluated against these numbers
        measured = False
    improvement = 0.0
    speedup = 0.0
    if measured and baseline:
        if direction == "higher_is_better":
            improvement = (final - baseline) / baseline  # type: ignore[operator]
            speedup = (final / baseline) if baseline else 0.0  # type: ignore[operator]
        else:
            improvement = (baseline - final) / baseline  # type: ignore[operator]
            speedup = (baseline / final) if final else 0.0  # type: ignore[operator]

    if goal == "hold":
        improvement_ok = measured and improvement >= -noise_fraction
    else:
        improvement_ok = (measured and improvement > noise_fraction
                          and improvement >= min_improvement)
        if improvement_ok and target is not None and measured:
            reached = (final >= float(target)) if direction == "higher_is_better" \
                else (final <= float(target))
            improvement_ok = reached
    speedup_ok = (not measured) or speedup >= required_speedup

    # Roofline efficiency: achieved / theoretical best, in the metric's
    # direction.  When the facts name a bound and a required fraction, the
    # objective is anchored to it instead of to a relative gain alone.
    efficiency = 0.0
    efficiency_ok = True
    bound_respected = True
    target_justified = True
    if _is_number(upper_bound) and float(upper_bound) > 0 and min_efficiency > 0:
        if measured:
            ub = float(upper_bound)  # type: ignore[arg-type]
            if direction == "higher_is_better":
                efficiency = (final / ub) if final is not None else 0.0
            else:
                efficiency = (ub / final) if final else 0.0
            # A true theoretical bound cannot be exceeded: exceeding it means
            # the bound was chosen to match the measurement, not derived from
            # the machine, so the efficiency score is not meaningful.
            bound_respected = efficiency <= 1.0 + 1e-9
            efficiency_ok = efficiency >= min_efficiency and bound_respected
            if _is_number(achievable) and float(achievable) > 0 and ub:
                # The bar must sit near what is known to be reachable: not below it
                # (lowered until a disappointing result passes) and not far above
                # it (an unreachable threshold that drives round after round).
                # The allowed stretch above the achievable is the objective's own
                # declared headroom (its required improvement), not a universal
                # constant; the measurement noise is the floor.
                reachable = float(achievable) / ub
                lower = reachable - noise_fraction - 1e-9
                upper = reachable + max(noise_fraction, min_improvement) + 1e-9
                target_justified = lower <= min_efficiency <= upper
                efficiency_ok = efficiency_ok and target_justified
        else:
            efficiency_ok = False

    measured_checks = {}
    if isinstance(metrics, dict):
        for check in metrics.get("checks") or []:
            if isinstance(check, dict) and isinstance(check.get("name"), str):
                measured_checks[str(check["name"])] = bool(check.get("pass"))
    checks_ok = all(measured_checks.get(name) is True for name in required_checks)

    # Marginal return: a round whose gain is within the noise floor is not
    # progress, and once the last rounds have all been flat, reopening again is
    # pointless — stop and change the plan instead.
    sequence = list(prior_improvements or []) + ([improvement] if measured else [])
    flat_streak = 0
    for value in reversed(sequence):
        if value <= noise_fraction:
            flat_streak += 1
        else:
            break
    productive = bool(measured and improvement > noise_fraction)

    met = bool(measured and improvement_ok and speedup_ok and checks_ok and efficiency_ok)
    if mismatch:
        met = False
        decision = "invalid"
    elif not measured:
        decision = "continue"
    elif met:
        decision = "met"
    elif flat_streak >= max_flat_rounds:
        decision = "exhausted"
    elif round_no is not None and round_no < max_rounds:
        decision = "reopen"
    else:
        decision = "exhausted"

    return {
        "metric": data.get("metric", ""),
        "metric_class": metric_class,
        "direction": direction,
        "goal": goal,
        "measured": measured,
        "mismatch": mismatch,
        "metric_matches": not mismatch,
        "measured_metric": measured_metric,
        "reason": reason,
        "improvement": improvement,
        "improvement_ok": improvement_ok,
        "noise_fraction": noise_fraction,
        "productive": productive,
        "flat_streak": flat_streak,
        "max_flat_rounds": max_flat_rounds,
        "speedup": speedup,
        "required_speedup": required_speedup,
        "speedup_ok": speedup_ok,
        "efficiency": efficiency,
        "min_efficiency": min_efficiency,
        "upper_bound": upper_bound if _is_number(upper_bound) else None,
        "achievable": achievable if _is_number(achievable) else None,
        "achievable_source": achievable_source,
        "achievable_efficiency": (
            (float(achievable) / float(upper_bound))
            if _is_number(achievable) and _is_number(upper_bound) and float(upper_bound)
            else 0.0),
        "target_justified": bool(target_justified),
        "efficiency_ok": efficiency_ok,
        "bound_respected": bound_respected,
        "checks_ok": checks_ok,
        "met": met,
        "max_rounds": max_rounds,
        "round_no": round_no,
        "decision": decision,
    }


def write_objective(
    root: Path | str,
    *,
    metric: str,
    direction: str = "lower_is_better",
    goal: str = "improve",
    metric_class: str = "",
    unit: str = "",
    target: Optional[float] = None,
    upper_bound: Optional[float] = None,
    achievable: Optional[float] = None,
    achievable_source: str = "",
    min_efficiency: float = 0.0,
    min_improvement: float = 0.0,
    required_speedup: float = 1.0,
    max_rounds: int = 3,
    noise_fraction: float = 0.0,
    noise_source: str = "",
    max_flat_rounds: int = 2,
    checks: Optional[Sequence[str]] = None,
    rationale: str = "",
    derived_from: Optional[Sequence[str]] = None,
) -> Dict[str, object]:
    """Validate and write the objective artifact; raise on an invalid shape."""
    data: Dict[str, object] = {
        "schema_version": 1,
        "metric": metric,
        "metric_class": metric_class,
        "direction": direction,
        "goal": goal,
        "min_improvement": float(min_improvement),
        "min_efficiency": float(min_efficiency),
        "required_speedup": float(required_speedup),
        "max_rounds": int(max_rounds),
        "noise_fraction": float(noise_fraction),
        "max_flat_rounds": int(max_flat_rounds),
        "checks": [str(c) for c in (checks or [])],
        "rationale": rationale,
        "derived_from": [str(d) for d in (derived_from or [])],
    }
    if unit:
        data["unit"] = unit
    if target is not None:
        data["target"] = float(target)
    if upper_bound is not None:
        data["upper_bound"] = float(upper_bound)
    if achievable is not None:
        data["achievable"] = float(achievable)
    if achievable_source:
        data["achievable_source"] = str(achievable_source)
    if noise_source:
        data["noise_source"] = str(noise_source)
    errors = validate_objective(data)
    if errors:
        raise ValueError("invalid audit objective: " + "; ".join(errors))
    path = Path(root) / OBJECTIVE_ARTIFACT
    path.write_text(json.dumps(data, indent=2) + "\n")
    return data


def prior_round_improvements(root: Path | str) -> List[float]:
    """Per-round improvement fractions of the archived rounds (oldest first).

    Used by the noise-floor / marginal-return rule: a round whose gain is within
    the noise floor is not progress, and a run of flat rounds stops reopening.
    """
    state = Path(root) / "docs" / "compiler-agent"
    rounds: List[tuple] = []
    for path in state.glob("OPTIMIZATION_METRICS.round-*.json"):
        match = re.search(r"round-(\d+)\.json$", path.name)
        order = int(match.group(1)) if match else 0
        try:
            data = json.loads(path.read_text())
        except (ValueError, OSError):
            continue
        baseline, final = data.get("baseline"), data.get("final")
        if not (_is_number(baseline) and _is_number(final)) or not float(baseline):
            continue
        base, end = float(baseline), float(final)  # type: ignore[arg-type]
        gain = ((base - end) / base if str(data.get("direction", "lower_is_better"))
                != "higher_is_better" else (end - base) / base)
        rounds.append((order, gain))
    rounds.sort()
    return [gain for _, gain in rounds]


def binding_status(root: Path | str, data: Optional[Dict[str, object]],
                   metrics: Optional[Dict[str, object]]) -> Dict[str, object]:
    """How the objective and the measurement it scores line up in time.

    The measurement stamps the digest of the objective it was taken under, so
    the ordering is auditable.  A **different** digest means the objective was
    rewritten after the result was seen — the bar can be lowered until it
    passes — and the round is not met.  A **missing** digest means the
    measurement predates the objective: reported, not enforced (authoring the
    objective is a phase task and a run may legitimately do it in either order),
    but the audit sees it.
    """
    if not isinstance(data, dict) or not isinstance(metrics, dict):
        return {"ok": True, "detail": ""}
    recorded = str(metrics.get("objective_sha256") or "").strip()
    current = file_digest(root, OBJECTIVE_ARTIFACT)
    if not recorded:
        return {"ok": True, "warn": True,
                "detail": ("the measurement does not record the objective it was "
                           "taken under: the objective was authored after the "
                           "measurement")}
    if current and recorded != current:
        return {"ok": False,
                "detail": ("the objective changed after the measurement (digest "
                           f"{recorded[:12]}… -> {current[:12]}…): re-measure under "
                           "the current objective")}
    return {"ok": True, "detail": ""}


def binding_error(root: Path | str, data: Optional[Dict[str, object]],
                  metrics: Optional[Dict[str, object]]) -> str:
    """The blocking part of :func:`binding_status` (empty when not blocking)."""
    status = binding_status(root, data, metrics)
    return "" if status.get("ok") else str(status.get("detail") or "")


def evaluate_root(root: Path | str, round_no: Optional[int] = None,
                  prior: Optional[List[float]] = None) -> Dict[str, object]:
    """Convenience: load the objective and the measured result, then evaluate."""
    data = load_objective(root)
    errors = validate_objective(data)
    if errors:
        return {"decision": "continue", "errors": errors, "met": False}
    if prior is None:
        prior = prior_round_improvements(root)
    metrics = load_metrics(root)
    evaluation = evaluate_objective(data, metrics, round_no=round_no,
                                    prior_improvements=prior)
    status = binding_status(root, data, metrics)
    binding = "" if status.get("ok") else str(status.get("detail") or "")
    evaluation["binding_error"] = binding
    evaluation["binding_note"] = str(status.get("detail") or "") if status.get("warn") else ""
    if binding and evaluation.get("measured"):
        # The numbers may not be scored against an objective that appeared or
        # moved after them: another round is the honest action.
        evaluation["met"] = False
        evaluation["decision"] = "reopen"
    return evaluation


def outcome_line(data: Dict[str, object], evaluation: Dict[str, object]) -> str:
    """A one-line human summary for logs and renderers."""
    if evaluation.get("mismatch"):
        return (f"{data.get('metric')}: decision=invalid "
                f"({evaluation.get('reason')})")
    if evaluation.get("binding_error"):
        return (f"{data.get('metric')}: decision={evaluation.get('decision')} "
                f"({evaluation['binding_error']})")
    if evaluation.get("binding_note"):
        eff_note = f" [warning: {evaluation['binding_note']}]"
    else:
        eff_note = ""
    efficiency = evaluation.get("efficiency", 0.0) or 0.0
    eff = (f" efficiency={efficiency * 100:.1f}%/"
           f"{evaluation.get('min_efficiency', 0.0) * 100:.0f}%"
           f" (achievable {evaluation.get('achievable_efficiency', 0.0) * 100:.1f}%)")
    if evaluation.get("metric_matches") is False:
        eff += " metric-mismatch"
    return (
        f"{data.get('metric')}: decision={evaluation.get('decision')} "
        f"improvement={evaluation.get('improvement', 0.0) * 100:+.1f}% "
        f"(noise {evaluation.get('noise_fraction', 0.0) * 100:.1f}%, "
        f"flat {evaluation.get('flat_streak')}/{evaluation.get('max_flat_rounds')}) "
        f"speedup={evaluation.get('speedup', 0.0):.2f}"
        f"/{evaluation.get('required_speedup')}{eff} "
        f"checks_ok={evaluation.get('checks_ok')} "
        f"round={evaluation.get('round_no')}/{evaluation.get('max_rounds')}"
        + eff_note
    )
