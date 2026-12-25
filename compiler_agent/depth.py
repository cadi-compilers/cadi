"""The depth ladder: what keeps the generated compiler from being thin.

Restored from the pre-simplification workflow (removed with 80f4c72 on
2026-10-31) and adapted to the current gates.  Evidence: every run that
declared ``depth_components`` produced a layered compiler (16k-100k lines with
analysis, pass groups, allocator and tuner); the A100 run without it produced
one pass manager on one IR and a 13k-line lowering file.  Before the ladder
existed, compilers reached ~80% of their final size in the first hours and then
only coverage climbed.

A level is a *capability* proven by a required behaviour property whose
witness must fail (``architecture.verification_status`` decides that).  It is
never a line count: ``depth_floors`` stays observation only.

Policy (user decisions, 2026-11-20):
- the ten components below must be declared (or excluded with a reason);
- every declared component targets at least L3; L3 comes due by G8, so a
  correctness-only run also needs it; autotuner and cost model are required;
- levels come due at G5 / G7 / G8; the closure gate checks all of them;
- a depth level must be landed by a task tagged ``depth:<component>:L<n>``,
  and one task lands at most one level of a component (an umbrella task per
  component is how depth got minimized);
- a coverage completion that passes over a ready depth-lane task counts a
  deferral; three of them open a judgment point.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

LADDER_GATES = ("G5", "G7", "G8")
DEPTH_LANE_TAG = "depth-lane"
STARVATION_ESCALATION = 3
MIN_TARGET_LEVEL = 3
POLICY_KEY = "depth_policy"            # "required" (default) | "declared" (opt-out)

#: The ten components of the original order, with what L1-L3 typically mean.
#: The planner writes the actual capabilities for its target; these hints are
#: shown to it, never used as checks.
REQUIRED_COMPONENTS: Dict[str, Tuple[str, str, str]] = {
    "frontend": ("parses the declared surface into the semantic IR",
                 "rejects unsupported constructs with located diagnostics",
                 "covers the declared surface by specification, not by corpus occurrence"),
    "ir": ("a typed semantic IR with a verifier that rejects malformed modules",
           "a second, lower persistent IR with its own verifier",
           "printer/parser round trip and a mutator the verifier must reject"),
    "analysis": ("dominators, loops and liveness computed on the IR",
                 "analyses consumed by passes and invalidated on change",
                 "dependence analysis decides whether a reordering is legal"),
    "midend-passes": ("a pass manager with switchable, counted passes",
                      "basic rewrites (CSE, DCE, folding, LICM) under their preconditions",
                      "each optional pass refuses itself when unprofitable"),
    "backend": ("instruction selection as a table, not a branch chain",
                "register allocation correct under pressure, with spills",
                "splitting/coalescing/rematerialization reduce spills"),
    "emitter": ("emits assemblable code for the target",
                "thin: no decisions in the emitter, checked",
                "target features (vector/matrix) emitted from selection results"),
    "autotuner": ("a search space of legal configurations",
                  "a search driven by measurements or the cost model",
                  "pruning that a degraded tuner fails to reproduce"),
    "cost-model": ("costs are data, no numeric literal on the decision path",
                   "decisions read the model; a changed model changes the decision",
                   "calibrated against measurements with a recorded error"),
    "verifier": ("a structural verifier per IR",
                 "a mutator generates malformed IR the verifier must reject",
                 "differential checks of passes against a reference interpreter"),
    "runtime-driver": ("a driver that compiles, links and launches one kernel",
                       "multi-worker execution with a serial fallback",
                       "error reporting and argument marshalling checked end to end"),
}

_DEPTH_TAG = re.compile(r"^depth:([a-z0-9][a-z0-9_-]*):l([0-9]+)$", re.I)


def _items(value: Any) -> List[Dict[str, Any]]:
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def _positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def component_items(data: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return _items((data or {}).get("depth_components"))


def policy(state) -> str:
    """``required`` unless the project explicitly opted out (``workload.depth_policy``)."""
    return str(state.workload.get(POLICY_KEY) or "required")


# ---------------------------------------------------------------------------
# contract validation
# ---------------------------------------------------------------------------

def validate_ladder(data: Dict[str, Any]) -> List[str]:
    """Structural errors in a declared ladder (empty when none is declared)."""
    from . import architecture as arch
    errors: List[str] = []
    if "depth_components" in data and not isinstance(data.get("depth_components"), list):
        return ["depth_components, when declared, must be a list of component entries"]
    behaviours = {str(b.get("name") or "").strip(): b for b in arch.behaviour_items(data)}
    declared_paths = set(arch.declared_module_paths(data))
    seen = set()
    owner: Dict[str, str] = {}
    for index, item in enumerate(component_items(data)):
        where = f"depth_components[{index}]"
        component = str(item.get("component") or "").strip()
        if not component:
            errors.append(f"{where}.component is required")
        elif component in seen:
            errors.append(f"{where}.component is duplicated: {component!r}")
        seen.add(component)
        paths = item.get("modules")
        component_paths: List[str] = []
        if not isinstance(paths, list) or not paths:
            errors.append(f"{where}.modules must list at least one declared module path")
        else:
            for path in paths:
                cleaned = arch._clean_path(path)  # noqa: SLF001
                if not arch._valid_declared_path(path):  # noqa: SLF001
                    errors.append(f"{where}.modules entry {path!r} must be a non-root relative path")
                elif cleaned not in declared_paths:
                    errors.append(f"{where}.modules entry {cleaned!r} is not a declared module "
                                  "path; declare it under modules first")
                else:
                    component_paths.append(cleaned)
                    if cleaned in owner and owner[cleaned] != component:
                        errors.append(f"module {cleaned!r} is judged by two depth components "
                                      f"({owner[cleaned]!r} and {component!r}); one owner each")
                    owner.setdefault(cleaned, component)
        levels = item.get("levels")
        if not isinstance(levels, list) or not levels:
            errors.append(f"{where}.levels must declare at least one level")
            continue
        numbers: List[int] = []
        gate_floor = 0
        for position, level in enumerate(_items(levels)):
            at = f"{where}.levels[{position}]"
            number = level.get("level")
            if not _positive_int(number):
                errors.append(f"{at}.level must be a positive integer")
            elif number in numbers or (numbers and number <= numbers[-1]):
                errors.append(f"{at}.level must ascend without repeats")
            else:
                numbers.append(number)
            capability = str(level.get("capability") or "").strip()
            if not capability:
                errors.append(f"{at}.capability must say what this level can do that the "
                              "level below cannot")
            elif re.search(r"\b(more|additional|extra)\s+(passes|patterns|cases|tests|lines)\b",
                           capability, re.I):
                errors.append(f"{at}.capability names an amount; a level names a capability")
            gate = str(level.get("required_by") or "").strip()
            if gate not in LADDER_GATES:
                errors.append(f"{at}.required_by must be one of {list(LADDER_GATES)}")
            else:
                rank = LADDER_GATES.index(gate)
                if rank < gate_floor:
                    errors.append(f"{at}.required_by {gate} comes due before the level below it")
                gate_floor = max(gate_floor, rank)
            name = str(level.get("property") or "").strip()
            behaviour = behaviours.get(name)
            if behaviour is None:
                errors.append(f"{at}.property {name!r} names no declared behaviour entry")
                continue
            if str(behaviour.get("tier") or arch.TIER_ADVISORY) != arch.TIER_REQUIRED:
                errors.append(f"{at}.property {name!r} must be tier required")
            if not str(behaviour.get("witness") or "").strip():
                errors.append(f"{at}.property {name!r} needs a witness that must FAIL")
            module = arch._clean_path(behaviour.get("module") or "")  # noqa: SLF001
            if not module:
                errors.append(f"{at}.property {name!r} names no module")
            elif component_paths and not any(module == p or module.startswith(p.rstrip("/") + "/")
                                             for p in component_paths):
                errors.append(f"{at}.property {name!r} is about {module!r}, outside "
                              f"{component!r}'s modules")
        target = item.get("target_level")
        if not _positive_int(target) or target not in numbers:
            errors.append(f"{where}.target_level must be one of the declared levels {numbers}")
    if component_items(data) and not any(
            str(b.get("role") or "").strip() == arch.BEHAVIOUR_ROLE_GENERALITY
            for b in arch.behaviour_items(data)):
        errors.append(f"a contract with depth_components must declare a required behaviour "
                      f"with role {arch.BEHAVIOUR_ROLE_GENERALITY!r} (nothing below the frontend "
                      "branches on an operator or kernel name) and its witness")
    return errors


def requirement_errors(data: Optional[Dict[str, Any]]) -> List[str]:
    """The required ladder is declared: ten components, each targeting >= L3."""
    if not isinstance(data, dict):
        return ["no architecture contract declares the depth ladder"]
    declared = {str(c.get("component") or "").strip(): c for c in component_items(data)}
    excluded = {str(x.get("component") or "").strip(): str(x.get("reason") or "").strip()
                for x in _items(data.get("excluded_components"))}
    errors: List[str] = []
    for name in REQUIRED_COMPONENTS:
        if name in excluded:
            if not excluded[name]:
                errors.append(f"excluded component {name!r} needs a reason")
            continue
        item = declared.get(name)
        if item is None:
            errors.append(f"depth component {name!r} is not declared (declare L1-L{MIN_TARGET_LEVEL} "
                          "or exclude it with a reason)")
            continue
        target = item.get("target_level")
        if not _positive_int(target) or target < MIN_TARGET_LEVEL:
            errors.append(f"depth component {name!r} targets L{target}; at least "
                          f"L{MIN_TARGET_LEVEL} is required")
        numbers = {l.get("level") for l in _items(item.get("levels"))}
        missing = [n for n in range(1, MIN_TARGET_LEVEL + 1) if n not in numbers]
        if missing:
            errors.append(f"depth component {name!r} declares no level(s) {missing}")
    return errors


# ---------------------------------------------------------------------------
# status against the recorded verification
# ---------------------------------------------------------------------------

def ladder_status(root: Path | str, data: Optional[Dict[str, Any]] = None,
                  status: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """``{"declared", "due": {gate: [rows]}, "errors", "headroom"}``."""
    from . import architecture as arch
    root = Path(root)
    data = data if data is not None else arch.load(root)
    due: Dict[str, List[Dict[str, Any]]] = {gid: [] for gid in LADDER_GATES}
    out = {"declared": False, "due": due, "errors": [], "headroom": []}
    components = component_items(data)
    if not components:
        return out
    out["declared"] = True
    if status is None:
        status = arch.verification_status(root, data)
    verdicts = status.get("behaviour") or {}
    for item in components:
        component = str(item.get("component") or "?")
        target = item.get("target_level") if _positive_int(item.get("target_level")) else 0
        for level in _items(item.get("levels")):
            number = level.get("level") if _positive_int(level.get("level")) else 0
            name = str(level.get("property") or "")
            verdict = verdicts.get(name) or {}
            reached = bool(verdict.get("ok"))
            row = {"component": component, "level": number, "property": name,
                   "capability": str(level.get("capability") or ""),
                   "required_by": str(level.get("required_by") or ""), "ok": reached,
                   "detail": "" if reached else (verdict.get("detail") or
                                                 f"property {name!r} has no recorded result "
                                                 "(run architecture-check --run)")}
            if number > target:
                out["headroom"].append(row)
                continue
            if row["required_by"] in due:
                due[row["required_by"]].append(row)
            if not reached:
                out["errors"].append(f"{component} L{number} ({row['capability'][:60]}) due at "
                                     f"{row['required_by']}: {row['detail']}")
    return out


def due_by(ladder: Dict[str, Any], gate: str) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for gid in LADDER_GATES:
        rows += ladder["due"].get(gid, [])
        if gid == gate:
            break
    return rows


def summary(root: Path | str, data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    ladder = ladder_status(root, data)
    if not ladder["declared"]:
        return {"declared": False}
    return {"declared": True,
            **{gid: f"{sum(r['ok'] for r in rows)}/{len(rows)}" for gid, rows in ladder["due"].items()},
            "unreached": ladder["errors"][:5]}


# ---------------------------------------------------------------------------
# plan: depth levels are landed by bounded tasks
# ---------------------------------------------------------------------------

def task_levels(task) -> List[Tuple[str, int]]:
    out = []
    for tag in task.tags:
        match = _DEPTH_TAG.match(str(tag).strip())
        if match:
            out.append((match.group(1).lower(), int(match.group(2))))
    return out


def plan_errors(state, data: Optional[Dict[str, Any]]) -> List[str]:
    """Every due level has an owning task; no task lands two levels of one component."""
    errors: List[str] = []
    landed = set()
    for task in state.tasks:
        if task.status == "DEFERRED":
            continue
        levels = task_levels(task)
        by_component: Dict[str, List[int]] = {}
        for component, number in levels:
            by_component.setdefault(component, []).append(number)
            landed.add((component, number))
        for component, numbers in by_component.items():
            if len(numbers) > 1:
                errors.append(f"{task.id} lands {component} levels {sorted(numbers)} at once; "
                              "land one level per task (an umbrella component task gets minimized)")
        if levels and DEPTH_LANE_TAG not in [str(t).lower() for t in task.tags]:
            errors.append(f"{task.id} lands a depth level but is not tagged {DEPTH_LANE_TAG!r}")
    for item in component_items(data):
        component = str(item.get("component") or "").strip().lower()
        target = item.get("target_level") if _positive_int(item.get("target_level")) else 0
        for level in _items(item.get("levels")):
            number = level.get("level")
            if _positive_int(number) and number <= target and (component, number) not in landed:
                errors.append(f"depth {component} L{number} is landed by no task "
                              f"(tag one task depth:{component}:L{number})")
    return errors


def record_deferrals(state, completed) -> List[str]:
    """A non-depth task completed while depth lanes were ready: count it."""
    from . import judgment
    if DEPTH_LANE_TAG in [str(t).lower() for t in completed.tags]:
        return []
    escalated = []
    for task in state.tasks:
        if task.status != "READY" or DEPTH_LANE_TAG not in [str(t).lower() for t in task.tags]:
            continue
        task.deferrals = int(getattr(task, "deferrals", 0) or 0) + 1
        if task.deferrals == STARVATION_ESCALATION:
            jp = judgment.add(state, "depth-starvation", task.id,
                              f"depth lane deferred {task.deferrals} times by other work; run it "
                              "next or split it into smaller increments")
            if jp:
                escalated.append(jp)
    return escalated
