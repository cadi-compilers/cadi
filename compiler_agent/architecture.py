"""Machine-checkable compiler architecture constraints.

The architecture document is explanatory prose.  This artifact is the small
project-authored contract that lets gates check the implementation shape without
knowing a target, language, instruction set or toolchain.  Module/method size
bounds are optional and advisory; the workflow enforces the declared
responsibility layout and never invents a universal size threshold.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import os
import re
import signal
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

ARTIFACT = "ARCHITECTURE_CONSTRAINTS.json"
AGENTS_ARTIFACT = "AGENTS.md"

#: The record of the declared verification being **executed** (see
#: :func:`run_verification`).  The structural checks are static (paths, symbols,
#: sizes); they cannot tell a real CFG/allocator/IR from a declared name, so the
#: contract also declares how its tests run and which behavioural properties
#: hold.  Running them is a separate step from evaluating a gate, because a gate
#: is recomputed on every state save and must stay cheap and side-effect free.
VERIFICATION_ARTIFACT = "ARCHITECTURE_VERIFICATION.json"

#: Phases in which the contract is a *declaration* and nothing it names is
#: expected to exist yet.  Before implementation there is, by construction, no
#: module to find: demanding materialisation here is what makes a planner write
#: the tree it has just declared -- implementation work done before the review,
#: which also pre-satisfies the depth ladder the review is supposed to judge.
#: ``REPLANNING`` is included for the same reason: a replan declares contracts
#: whose modules the following implementation phase produces.
DECLARATION_ONLY_PHASES = frozenset({
    "BOOTSTRAP", "ENVIRONMENT_ANALYSIS", "CHIP_ANALYSIS", "WORKLOAD_ANALYSIS",
    "PLANNING", "PLAN_REVIEW", "REPLANNING",
})


def materialization_required(phase: str) -> bool:
    """Whether ``phase`` is expected to have produced what the contract names."""
    return str(phase or "").strip().upper() not in DECLARATION_ONLY_PHASES


#: A declared command is bounded: a non-returning step is a recorded failure, not
#: something that hangs the run (see `skills/testing`).
DEFAULT_RUN_TIMEOUT = 900

#: The *whole* run is bounded too.  A per-command bound alone leaves the aggregate
#: unbounded (N commands x 900s), which would then be cut by the run launcher's
#: progress rule instead of by us: an attempt that only executes the declared
#: verification writes no project revision for its whole duration, and the
#: launcher ends such an attempt after `WORKFLOW_ATTEMPT_PROGRESS` (default
#: 14400s).  The budget sits below both launcher thresholds (progress 14400s,
#: liveness stall 10800s) so the workflow fails *its own* step, with a recorded
#: reason, before the launcher kills the attempt.  ``0`` disables it.
DEFAULT_TOTAL_TIMEOUT = 3600

#: Behavioural tiers.  ``required`` blocks the architecture gate; ``advisory`` is
#: recorded, shown to the plan review and the audit, and fed to the optimization
#: phase as a candidate — it never blocks.  Structural *existence* is required;
#: how well a responsibility performs is a maturity question, and an early
#: correct compiler legitimately has no frame or spill optimization yet.
TIER_REQUIRED = "required"
TIER_ADVISORY = "advisory"
BEHAVIOUR_TIERS = (TIER_REQUIRED, TIER_ADVISORY)

#: The ``role`` a behaviour entry may claim.  A role is how a project says
#: *which* general requirement an entry answers, so the contract can demand the
#: requirement without the workflow dictating the check: the project writes the
#: command and the witness, the contract says the role is filled.
BEHAVIOUR_ROLE_GENERALITY = "no-operator-name-dispatch"
BEHAVIOUR_ROLES = (BEHAVIOUR_ROLE_GENERALITY,)

#: Truncated command output kept per item: enough to diagnose, never unbounded.
MAX_OUTPUT_CHARS = 1500

#: The generated block is fenced by markers so re-rendering **updates** the
#: contract instead of replacing the file.  `AGENTS.md` is read by the harness
#: in every session and a project (or its template) may carry human instructions
#: above and below the generated part; overwriting the whole file silently
#: deleted them, so a fresh render is a splice, never a rewrite.
AGENTS_BEGIN = "<!-- BEGIN ARCHITECTURE_CONSTRAINTS (generated; do not edit here) -->"
AGENTS_END = "<!-- END ARCHITECTURE_CONSTRAINTS -->"


def load(root: Path | str) -> Optional[Dict[str, Any]]:
    path = Path(root) / ARTIFACT
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def remap_path(data: Dict[str, Any], old: str, new: str) -> tuple:
    """Rename a declared path **everywhere it appears** in the contract.

    A declared path is not only a `modules[].path`: it is also the stage and
    IR tests, the CFG and allocator modules, the validation checks, the depth
    floors' `module_paths`, the forbidden-pattern scopes and -- the reason this
    has to be a substitution rather than a field edit -- the shell commands in
    `behaviour[].check` and `behaviour[].witness`, which name the test they
    run.  Renaming by hand means editing a dozen places and getting one wrong,
    and a half-done rename reads as a semantic change.

    The substitution is performed by the engine, which is what makes it
    trustworthy: a recorded remap is evidence that nothing but the path moved,
    so the architecture review stays bound to the contract it approved.  Both
    spellings are replaced -- the path (`a/b/c.py`) and the dotted module form
    (`a.b.c`) a declared command uses with `python3 -m`.

    Returns ``(new_data, {"paths": n, "modules": n})``.
    """
    old, new = _clean_path(old), _clean_path(new)
    if not _valid_declared_path(old) or not _valid_declared_path(new):
        raise ValueError("both the old and the new path must be declarable "
                         "project-relative paths")
    if old == new:
        raise ValueError("the old and the new path are the same")
    counts = {"paths": 0, "modules": 0}
    # `a/b` must match in `a/b/c.py` (a directory rename) but never in `a/bx`,
    # and never as the tail of `z/a/b`.
    path_re = re.compile(rf"(?<![\w./-]){re.escape(old)}(?![\w.-])")
    old_mod, new_mod = _dotted_module(old), _dotted_module(new)
    mod_re = (re.compile(rf"(?<![\w.]){re.escape(old_mod)}(?!\w)")
              if old_mod and new_mod else None)

    def walk(node: Any) -> Any:
        if isinstance(node, str):
            text, n = path_re.subn(new, node)
            counts["paths"] += n
            if mod_re is not None:
                text, n = mod_re.subn(new_mod, text)
                counts["modules"] += n
            return text
        if isinstance(node, list):
            return [walk(x) for x in node]
        if isinstance(node, dict):
            return {k: walk(v) for k, v in node.items()}
        return node

    return walk(copy.deepcopy(data)), counts


def _dotted_module(path: str) -> str:
    """``a/b/c.py`` -> ``a.b.c``; empty when the path has no module spelling."""
    text = _clean_path(path)
    if not text or text.startswith("."):
        return ""
    if text.endswith(".py"):
        text = text[: -len(".py")]
    if text.endswith("/__init__"):
        text = text[: -len("/__init__")]
    if not text or "." in text:
        return ""                       # not a module spelling we can derive
    return text.replace("/", ".")


def contract_digest(root: Path | str) -> str:
    """SHA-256 of the declared contract, or ``""`` when it cannot be read.

    An architecture review binds to the declaration it examined. Semantic
    revisions require fresh review; recorded path remaps carry their own chain.
    """
    path = Path(root) / ARTIFACT
    if not path.is_file():
        return ""
    try:
        architecture_sha = hashlib.sha256(path.read_bytes()).hexdigest()
        if not (Path(root) / "EXECUTION_RESOURCES.json").is_file():
            return architecture_sha
        from .resource_evidence import required
        from .store import Workspace
        from .evidence import file_digest
        root_path = Path(root)
        if required(Workspace(root_path).load(), root_path):
            subject = {"architecture": architecture_sha, "required_execution": True,
                       "execution_resources": file_digest(root_path, "EXECUTION_RESOURCES.json")}
            return hashlib.sha256(json.dumps(subject, sort_keys=True).encode()).hexdigest()
        return architecture_sha
    except OSError:
        return ""


def _items(data: Any) -> List[Dict[str, Any]]:
    return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []


def _reject_non_objects(data: Any, label: str, errors: List[str]) -> None:
    if isinstance(data, list):
        bad = [str(index) for index, item in enumerate(data)
               if not isinstance(item, dict)]
        if bad:
            errors.append(f"{label} contains non-object entries at indexes {', '.join(bad)}")


def _clean_path(value: Any) -> str:
    text = str(value or "").strip().replace("\\", "/")
    return text.rstrip("/")


def _valid_declared_path(value: Any) -> bool:
    text = _clean_path(value)
    return bool(text and text not in (".", "..") and not text.startswith("/")
                and not text.startswith("../") and "/../" not in f"/{text}/")


def _exists(root: Path, relative: str, *, file_only: bool = False) -> bool:
    if not _valid_declared_path(relative):
        return False
    path = root / relative
    return path.is_file() if file_only else (path.is_file() or path.is_dir())


def _positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def declared_test_paths(data: Dict[str, Any]) -> List[str]:
    """Every test file the contract declares, in declaration order, deduplicated.

    A stage test, an IR round-trip/verification test, a CFG test, a register
    allocation test and a named validation check are all "the project's declared
    verification".  They are what the run is required to *execute*.
    """
    paths: List[str] = []
    for item in _items(data.get("stages")):
        paths += [str(x) for x in (item.get("tests")
                                   or item.get("verification_tests") or [])]
    for item in _items(data.get("ir_levels")):
        paths += [str(x) for x in (item.get("round_trip_tests")
                                   or item.get("verification_tests") or [])]
    cfg = data.get("cfg") if isinstance(data.get("cfg"), dict) else {}
    paths += [str(x) for x in cfg.get("tests") or []]
    reg = data.get("register_allocation") if isinstance(data.get("register_allocation"), dict) else {}
    paths += [str(x) for x in reg.get("tests") or []]
    for item in _items(data.get("validation_checks")):
        if str(item.get("test") or "").strip():
            paths.append(str(item["test"]))
    for item in pass_items(data):
        paths += [str(x) for x in (item.get("tests") or [])]
    out: List[str] = []
    for path in paths:
        cleaned = _clean_path(path)
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return out


def behaviour_items(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    return _items(data.get("behaviour"))


def declared_module_paths(data: Dict[str, Any]) -> List[str]:
    """Every implementation path the contract declares, deduplicated.

    These are what a recorded verification describes: if one changes, the record
    describes a *different program* and has to be re-taken (the same rule the
    final validation and every measured artifact follow).
    """
    paths: List[str] = []
    for item in _items(data.get("modules")):
        paths.append(str(item.get("path") or ""))
    for item in _items(data.get("stages")):
        paths.append(str(item.get("module") or ""))
    # Declared pass and cost model paths participate in evidence freshness.
    for item in pass_items(data):
        paths.append(str(item.get("module") or ""))
    # A cost model term's module is a declared implementation path too: the
    # recorded verification describes it, and a depth component may name it.
    for item in cost_model_items(data):
        paths.append(str(item.get("module") or ""))
    for item in _items(data.get("ir_levels")):
        paths.append(str(item.get("module") or ""))
    cfg = data.get("cfg") if isinstance(data.get("cfg"), dict) else {}
    paths.append(str(cfg.get("module") or ""))
    reg = data.get("register_allocation") if isinstance(data.get("register_allocation"), dict) else {}
    for key in ("mir_module", "allocator_module"):
        paths.append(str(reg.get(key) or ""))
    out: List[str] = []
    for path in paths:
        cleaned = _clean_path(path)
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return out


def stage_items(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The declared pipeline stages (public, for symmetry with the others)."""
    return _items(data.get("stages"))


def pass_items(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Declared optimization passes, with project-selected layout."""
    return _items(data.get("passes"))


def cost_model_items(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Declared cost model terms and historical provenance."""
    return _items(data.get("cost_model"))


def validate(data: Optional[Dict[str, Any]]) -> List[str]:
    if not isinstance(data, dict):
        return [f"missing or invalid {ARTIFACT}"]
    errors: List[str] = []
    version = data.get("schema_version")
    if not _positive_int(version) or version != 1:
        errors.append("schema_version must be integer 1")
    command = data.get("test_command")
    if not isinstance(command, str) or not command.strip():
        errors.append(
            "test_command must declare how the declared tests are run "
            "(the project's own command; `{test}` runs it once per declared "
            "test file), so the declared verification can be executed "
            "instead of only inspected")
    elif "{test}" not in command and "{tests}" in command:
        errors.append("test_command uses {tests}; the supported placeholder is {test}")
    if "behaviour" in data and not isinstance(data.get("behaviour"), list):
        errors.append("behaviour must be a list of property entries (or absent)")
    _reject_non_objects(data.get("behaviour"), "behaviour", errors)
    seen_behaviour: List[str] = []
    for index, item in enumerate(behaviour_items(data)):
        name = str(item.get("name") or "").strip()
        if not name:
            errors.append(f"behaviour[{index}].name is required")
        elif name in seen_behaviour:
            errors.append(f"behaviour[{index}].name is duplicated: {name!r}")
        seen_behaviour.append(name)
        if not str(item.get("command") or "").strip():
            errors.append(f"behaviour[{index}].command is required")
        if item.get("tier", TIER_ADVISORY) not in BEHAVIOUR_TIERS:
            errors.append(f"behaviour[{index}].tier must be one of "
                          f"{list(BEHAVIOUR_TIERS)}")
        if "witness" in item and not str(item.get("witness") or "").strip():
            errors.append(f"behaviour[{index}].witness must be a command when present")
        module = item.get("module")
        if module is not None and not _valid_declared_path(module):
            errors.append(f"behaviour[{index}].module must be a non-root relative path "
                          "when present (the implementation the property is about)")
        role = item.get("role")
        if role is not None and str(role).strip() not in BEHAVIOUR_ROLES:
            errors.append(f"behaviour[{index}].role must be one of "
                          f"{list(BEHAVIOUR_ROLES)} when present")
        elif role is not None:
            if str(item.get("tier") or TIER_ADVISORY) != TIER_REQUIRED:
                errors.append(
                    f"behaviour[{index}] claims role {str(role).strip()!r} but is "
                    "advisory; a role answers a requirement, so it must be "
                    "required")
            if not str(item.get("witness") or "").strip():
                errors.append(
                    f"behaviour[{index}] claims role {str(role).strip()!r} but has "
                    "no witness; the witness is what shows the check can fail "
                    "(for this role: a build with an operator-name branch "
                    "injected must make it fail)")
    modules = data.get("modules")
    stages = data.get("stages")
    ir_levels = data.get("ir_levels")
    module_items, stage_items, ir_items = _items(modules), _items(stages), _items(ir_levels)
    _reject_non_objects(modules, "modules", errors)
    _reject_non_objects(stages, "stages", errors)
    _reject_non_objects(ir_levels, "ir_levels", errors)
    if not isinstance(modules, list) or not module_items:
        errors.append("modules must declare at least one responsibility-owned path")
    if not isinstance(stages, list) or not stage_items:
        errors.append("stages must declare at least one pipeline stage")
    if ir_levels is not None and not isinstance(ir_levels, list):
        errors.append("ir_levels must be a list when declared")
    seen_names = set()
    for index, item in enumerate(module_items):
        if not _valid_declared_path(item.get("path")):
            errors.append(f"modules[{index}].path must be a non-root relative path")
        if not str(item.get("responsibility") or "").strip():
            errors.append(f"modules[{index}].responsibility is required")
    for index, item in enumerate(stage_items):
        name = str(item.get("name") or "").strip()
        if not name or name in seen_names:
            errors.append(f"stages[{index}].name must be unique and non-empty")
        seen_names.add(name)
        if not _valid_declared_path(item.get("module")):
            errors.append(f"stages[{index}].module must be a non-root relative path")
        tests = item.get("tests")
        if not isinstance(tests, list) or not tests or not all(_valid_declared_path(x) for x in tests):
            errors.append(f"stages[{index}].tests must contain non-root test file paths")
    ir_names = set()
    representation_ids = set()
    for index, item in enumerate(ir_items):
        name = str(item.get("name") or "").strip()
        representation = str(item.get("representation_id") or "").strip()
        if not name or name in ir_names or not _valid_declared_path(item.get("module")):
            errors.append(f"ir_levels[{index}] needs a unique name and non-root module path")
        if not representation or representation in representation_ids:
            errors.append(f"ir_levels[{index}].representation_id must uniquely identify "
                          "one data-structure representation; merge optimization states "
                          "into one IR entry")
        ir_names.add(name)
        representation_ids.add(representation)
        passes = item.get("passes", [])
        if not isinstance(passes, list) or not all(str(x).strip() for x in passes):
            errors.append(f"ir_levels[{index}].passes must be a list of pass names")
        properties = item.get("properties")
        if not isinstance(properties, list) or not properties or not all(str(x).strip() for x in properties):
            errors.append(f"ir_levels[{index}].properties must name its distinct semantic/target properties")
        tests = item.get("round_trip_tests") or item.get("verification_tests")
        if not isinstance(tests, list) or not tests or not all(_valid_declared_path(x) for x in tests):
            errors.append(f"ir_levels[{index}] must contain round-trip or verification test file paths")
    cfg = data.get("cfg")
    if cfg is not None:
        if not isinstance(cfg, dict) or not _valid_declared_path(cfg.get("module")):
            errors.append("cfg.module must be a non-root relative path")
        elif not isinstance(cfg.get("tests"), list) or not cfg["tests"] or not all(_valid_declared_path(x) for x in cfg["tests"]):
            errors.append("cfg.tests must contain test file paths")
        if not isinstance(cfg, dict) or not isinstance(cfg.get("required_symbols"), list) \
                or not cfg.get("required_symbols"):
            errors.append("cfg.required_symbols must name the implemented CFG responsibility")
    reg = data.get("register_allocation")
    if reg is not None:
        if not isinstance(reg, dict):
            errors.append("register_allocation is required")
        else:
            for key in ("mir_module", "allocator_module"):
                if not _valid_declared_path(reg.get(key)):
                    errors.append(f"register_allocation.{key} must be a non-root relative path")
            if not isinstance(reg.get("tests"), list) or not reg["tests"] or not all(_valid_declared_path(x) for x in reg["tests"]):
                errors.append("register_allocation.tests must contain test file paths")
            for key in ("mir_required_symbols", "allocator_required_symbols"):
                if not isinstance(reg.get(key), list) or not reg[key] or not all(str(x).strip() for x in reg[key]):
                    errors.append(f"register_allocation.{key} must name implemented responsibilities")
    # Pass layout and profitability policy belong to the reviewed project.
    # Validate declared identities/references without prescribing a module per pass
    # or forcing separate profitability/calibration witnesses.
    stage_names = {str(item.get("name") or "").strip() for item in stage_items}
    names = {}
    for key in ("passes", "cost_model"):
        entries = data.get(key, [])
        if not isinstance(entries, list):
            errors.append(f"{key}, when declared, must be a list")
        _reject_non_objects(entries, key, errors)
        names[key] = set()
        for index, item in enumerate(_items(entries)):
            where = f"{key}[{index}]"
            name = str(item.get("name") or "").strip()
            if not name or name in names[key]:
                errors.append(f"{where}.name must be nonempty and unique")
            names[key].add(name)
            if item.get("module") is not None and not _valid_declared_path(item["module"]):
                errors.append(f"{where}.module must be a non-root relative path")
            if "tests" in item and (not isinstance(item["tests"], list) or
                                   not all(_valid_declared_path(x) for x in item["tests"])):
                errors.append(f"{where}.tests must contain test file paths")
            level = str(item.get("ir") or "")
            if key == "passes" and level and level not in representation_ids:
                errors.append(f"{where}.ir references unknown representation_id {level!r}")
            stage = str(item.get("stage") or "")
            if key == "passes" and stage and stage_names and stage not in stage_names:
                errors.append(f"{where}.stage is not declared")
    for entries, field, targets in ((pass_items(data), "reads", names["cost_model"]),
                                    (cost_model_items(data), "read_by", names["passes"])):
        for item in entries:
            refs = item.get(field, [])
            if not isinstance(refs, list) or not all(isinstance(ref, str) for ref in refs):
                errors.append(f"{item.get('name')!r}.{field} must list declared names")
            elif any(ref not in targets for ref in refs):
                errors.append(f"{item.get('name')!r}.{field} references undeclared names")

    # the stages' input/output references validate against the ir_levels'
    # representation ids regardless of whether any depth component is
    # declared (a contract with none must still reach this check)
    stage_outputs = set(representation_ids)
    for index, item in enumerate(stage_items):
        for key in ("input", "output"):
            value = str(item.get(key) or "").strip()
            if value and value not in stage_outputs and value not in ("source", "artifact"):
                errors.append(f"stages[{index}].{key} references unknown representation_id {value!r}")
    checks = data.get("validation_checks")
    check_items = _items(checks)
    _reject_non_objects(checks, "validation_checks", errors)
    if not isinstance(checks, list) or not check_items:
        errors.append("validation_checks must bind each declared stage test to a named check")
    check_names = set()
    for index, item in enumerate(check_items):
        name = str(item.get("name") or "").strip()
        test = item.get("test")
        if not name or name in check_names or not _valid_declared_path(test):
            errors.append(f"validation_checks[{index}] needs a unique name and test file path")
        check_names.add(name)
    errors.extend(_performance_declaration_errors(data))
    from .depth import validate_ladder
    errors.extend(validate_ladder(data))
    return errors


def _performance_declaration_errors(data: Dict[str, Any]) -> List[str]:
    """``structure_classes`` and ``code_properties``: optional, well-formed.

    The performance census orders the optimization phase's work by the
    structures declared here and reads its violations against the properties
    declared here.  Neither is required -- a contract from before the census
    stays valid -- but a declaration that is present must say what it means.
    """
    errors: List[str] = []
    behaviours = {str(i.get("name") or "").strip() for i in behaviour_items(data)}
    classes = data.get("structure_classes")
    class_names = set()
    if classes is not None:
        if not isinstance(classes, list):
            errors.append("structure_classes must be a list")
            classes = []
        for index, item in enumerate(classes):
            where = f"structure_classes[{index}]"
            if not isinstance(item, dict):
                errors.append(f"{where} must be an object")
                continue
            name = str(item.get("name") or "").strip()
            if not name or name in class_names:
                errors.append(f"{where}.name must be a unique non-empty name")
            class_names.add(name)
            constructs = item.get("constructs")
            if not isinstance(constructs, list) or not constructs:
                errors.append(f"{where}.constructs must list the declared "
                              "constructs the structure is made of")
            regimes = item.get("regimes")
            if regimes is not None and (not isinstance(regimes, list) or not all(
                    isinstance(r, str) and r.strip() for r in regimes)):
                errors.append(f"{where}.regimes, when given, must be a list "
                              "of size-regime names")
    properties = data.get("code_properties")
    seen = set()
    if properties is not None:
        if not isinstance(properties, list):
            errors.append("code_properties must be a list")
            properties = []
        for index, item in enumerate(properties):
            where = f"code_properties[{index}]"
            if not isinstance(item, dict):
                errors.append(f"{where} must be an object")
                continue
            name = str(item.get("name") or "").strip()
            if not name or name in seen:
                errors.append(f"{where}.name must be a unique non-empty name")
            seen.add(name)
            if not str(item.get("statement") or "").strip():
                errors.append(f"{where}.statement must say what the emitted "
                              "code must satisfy")
            applies = item.get("applies_to")
            if not isinstance(applies, list) or not applies:
                errors.append(f"{where}.applies_to must list the structures "
                              "the property is about")
            elif class_names:
                unknown = [a for a in applies if a not in class_names]
                if unknown:
                    errors.append(f"{where}.applies_to names undeclared "
                                  f"structure classes {unknown}")
            behaviour = str(item.get("behaviour") or "").strip()
            if behaviour and behaviour not in behaviours:
                errors.append(f"{where}.behaviour {behaviour!r} names no "
                              "declared behaviour entry")
    return errors


def _source_files(path: Path) -> List[Path]:
    if path.is_file():
        return [path]
    if not path.is_dir():
        return []
    return sorted(child for child in path.rglob("*")
                  if child.is_file() and ".git" not in child.parts)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _short_output(text: str) -> str:
    flat = "\n".join(line.rstrip() for line in (text or "").splitlines())
    if len(flat) <= MAX_OUTPUT_CHARS:
        return flat
    return flat[:MAX_OUTPUT_CHARS - 1] + "…"


def _digest(path: Path) -> str:
    """One digest for a file, or for every source under a directory (sorted)."""
    import hashlib
    if path.is_dir():
        digest = hashlib.sha256()
        for source in _source_files(path):
            digest.update(str(source.relative_to(path)).encode())
            digest.update(_digest(source).encode())
        return digest.hexdigest()
    if not path.is_file():
        return ""
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(65536), b""):
                digest.update(block)
    except OSError:
        return ""
    return digest.hexdigest()


def _execute(command: str, cwd: Path, timeout: int) -> Dict[str, Any]:
    """Run one project-declared command, bounded, with its output recorded.

    The command runs in its **own process group** and the whole group is killed on
    expiry.  A plain ``timeout=`` kills only the shell we started: a declared test
    that spawns a compiler, a runner or a profiler leaves those grandchildren
    alive *and holding the output pipe*, so the caller can block past its own
    bound — exactly the hang the bound exists to prevent (the run launcher learned
    this the same way and kills the group too).
    """
    started = time.monotonic()
    proc: Optional[subprocess.Popen] = None
    try:
        proc = subprocess.Popen(
            command, shell=True, cwd=str(cwd), stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, start_new_session=True)
        try:
            output = proc.communicate(timeout=timeout)[0] or ""
            return {"exit_code": proc.returncode, "timed_out": False,
                    "seconds": round(time.monotonic() - started, 3),
                    "output": _short_output(output)}
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            try:
                output = proc.communicate(timeout=10)[0] or ""
            except (subprocess.TimeoutExpired, OSError, ValueError):
                output = ""
                with contextlib.suppress(OSError):
                    proc.kill()
            return {"exit_code": None, "timed_out": True,
                    "seconds": round(time.monotonic() - started, 3),
                    "output": _short_output(output),
                    "error": f"exceeded the {timeout}s bound (process group killed)"}
    except OSError as exc:
        return {"exit_code": None, "timed_out": False, "seconds": 0.0,
                "output": "", "error": str(exc)}


def _kill_group(proc: subprocess.Popen) -> None:
    """Kill the command's whole process group (its children included)."""
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (OSError, ProcessLookupError):  # already gone
        with contextlib.suppress(OSError):
            proc.kill()


def run_verification(root: Path | str, data: Optional[Dict[str, Any]] = None, *,
                     timeout: int = DEFAULT_RUN_TIMEOUT,
                     total_timeout: int = DEFAULT_TOTAL_TIMEOUT,
                     runner: Optional[Callable[[str, Path, int], Dict[str, Any]]] = None,
                     revision: str = "") -> Dict[str, Any]:
    """Execute the declared verification and write the record.

    Two tiers, deliberately different in force:

    * **required** — every declared test file, run through the project's own
      ``test_command``.  Their outcome is bound to the file digest, so editing a
      declared test invalidates a recorded run.  This asserts nothing about
      quality: it only makes the verification the project already promises
      *happen*, instead of checking that a file exists.
    * **advisory** — declared behavioural properties (with an optional
      ``witness`` command that must *fail*, proving the check can fail).  A
      failed or vacuous advisory item is recorded and surfaced, never blocking.
    """
    root = Path(root)
    data = data if data is not None else load(root)
    if data is None:
        raise ValueError(f"missing or invalid {ARTIFACT}")
    errors = validate(data)
    if errors:
        raise ValueError("invalid architecture constraints: " + "; ".join(errors))
    run = runner or _execute
    template = str(data.get("test_command") or "").strip()
    paths = declared_test_paths(data)
    deadline = (time.monotonic() + total_timeout) if total_timeout > 0 else None

    def remaining() -> int:
        """The per-command bound, shrunk to what is left of the total budget."""
        if deadline is None:
            return timeout
        left = deadline - time.monotonic()
        if left <= 0:
            return 0
        # Round *up*: the caller asked for "at most this much time left", and
        # truncating a 1.9s remainder to 1s would cut the first command short.
        return max(1, min(timeout, int(left) + (1 if left % 1 else 0)))

    def exhausted() -> Dict[str, Any]:
        return {"exit_code": None, "timed_out": False, "skipped": True,
                "seconds": 0.0, "output": "",
                "error": f"the declared verification exceeded its "
                         f"{total_timeout}s total budget"}

    def execute(command: str) -> Dict[str, Any]:
        budget = remaining()
        if budget <= 0:
            return exhausted()
        outcome = run(command, root, budget)
        if outcome.get("timed_out") and budget < timeout:
            # Say which bound actually fired: the per-command one was shrunk to
            # what was left of the run's total budget.
            outcome["error"] = (f"exceeded the {budget}s left of the "
                                f"{total_timeout}s total budget (process group killed)")
        return outcome

    required: List[Dict[str, Any]] = []
    if "{test}" in template:
        for path in paths:
            command = template.replace("{test}", path)
            outcome = execute(command)
            required.append({"name": path, "command": command,
                             "files": {path: _digest(root / path)}, **outcome})
    elif paths:
        outcome = execute(template)
        required.append({"name": "declared tests", "command": template,
                         "files": {path: _digest(root / path) for path in paths},
                         **outcome})

    advisory: List[Dict[str, Any]] = []
    for item in behaviour_items(data):
        command = str(item.get("command") or "").strip()
        outcome = execute(command)
        record: Dict[str, Any] = {
            "name": str(item.get("name") or "").strip(),
            "tier": str(item.get("tier") or TIER_ADVISORY),
            "expect_exit": int(item.get("expect_exit", 0) or 0),
            "command": command,
            "module": str(item.get("module") or ""),
            "digest": (_digest(root / str(item.get("module")))
                       if item.get("module") else ""),
            **outcome,
        }
        witness = str(item.get("witness") or "").strip()
        if witness:
            control = execute(witness)
            record["witness"] = witness
            record.update({f"witness_{key}": value for key, value in control.items()})
            # A witness only proves something by *failing*.  A witness that passes
            # (the check cannot fail) proves nothing, and neither does one that
            # never returned: a timeout is an absent control, not a demonstration.
            exit_code = control.get("exit_code")
            record["witness_failed"] = isinstance(exit_code, int) and exit_code != 0
            record["vacuous"] = not record["witness_failed"]
        else:
            record["vacuous"] = None
        advisory.append(record)

    artifact = {
        "schema_version": 1,
        "at": _now(),
        "revision": revision,
        "command_template": template,
        "timeout_seconds": int(timeout),
        "total_timeout_seconds": int(total_timeout),
        "required": required,
        "advisory": advisory,
        "declared_behaviour": [str(item.get("name") or "") for item in behaviour_items(data)],
        # The implementation the record describes.  A test-file digest alone would
        # let a record outlive the code it verified: change the allocator, leave
        # the tests alone, and the recorded green run still "covers" a program that
        # no longer exists.
        "modules": {path: _digest(root / path)
                    for path in declared_module_paths(data)
                    if (root / path).exists()},
    }
    (root / VERIFICATION_ARTIFACT).write_text(json.dumps(artifact, indent=2) + "\n")
    return artifact


def load_verification(root: Path | str) -> Optional[Dict[str, Any]]:
    path = Path(root) / VERIFICATION_ARTIFACT
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def verification_status(root: Path | str, data: Optional[Dict[str, Any]] = None,
                        artifact: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Compute the two tiers from the record: blocking errors, advisory findings.

    ``ok`` covers only the *required* tier — the declared tests ran and passed
    and nothing they were run against changed since.  Everything about how well a
    responsibility performs is ``advisory``: recorded, surfaced to the plan
    review, the audit input and the optimization phase, and never blocking, so an
    early correct compiler without frame or spill optimization is not failed.
    """
    root = Path(root)
    data = data if data is not None else load(root)
    artifact = artifact if artifact is not None else load_verification(root)
    errors: List[str] = []
    advisory: List[str] = []
    if not isinstance(data, dict):
        return {"ok": False, "errors": [f"missing or invalid {ARTIFACT}"],
                "advisory": [], "behaviour": {}, "summary": {}}
    template = str(data.get("test_command") or "").strip()
    if artifact is None:
        errors.append(f"no {VERIFICATION_ARTIFACT}: run the declared tests "
                      "(architecture-check --run)")
        return {"ok": False, "errors": errors, "advisory": advisory,
                "behaviour": {},
                "summary": {"required": 0, "required_failed": 0}}
    if str(artifact.get("command_template") or "").strip() != template:
        errors.append("the declared test command changed since the recorded run; "
                      "re-run the declared tests")
    required = [item for item in (artifact.get("required") or []) if isinstance(item, dict)]
    expected_paths = declared_test_paths(data)
    if not required:
        errors.append("the recorded run contains no declared test result")
    for item in required:
        name = str(item.get("name") or "?")
        if item.get("skipped"):
            errors.append(f"declared test {name} was not run "
                          f"({item.get('error') or 'budget exhausted'})")
        elif item.get("timed_out"):
            errors.append(f"declared test {name} did not return inside the bound")
        elif item.get("exit_code") not in (0,):
            errors.append(f"declared test {name} failed (exit={item.get('exit_code')})")
        files = item.get("files")
        if not isinstance(files, dict):
            errors.append(f"declared test {name} records no source digest")
            continue
        for path, digest in files.items():
            if _digest(root / str(path)) != digest:
                errors.append(f"{path} changed since the recorded test run; re-run it")
    modules = artifact.get("modules")
    if isinstance(modules, dict):
        changed = [str(path) for path, digest in modules.items()
                   if _digest(root / str(path)) != digest]
        if changed:
            errors.append("the implementation changed since the recorded run "
                          f"({sorted(changed)[:4]}); re-run the declared verification")
        # ... and the *set* matters, not only the recorded entries: a module the
        # contract declares now but that never took part in the recorded run is
        # exactly as unverified as a test filed in aggregate mode after the run.
        covered_modules = {str(path) for path in modules}
        added = [path for path in declared_module_paths(data)
                 if (root / path).exists() and path not in covered_modules]
        if added:
            errors.append("the contract declares modules that were not part of the "
                          f"recorded run: {sorted(added)[:4]}; re-run the declared "
                          "verification")
    recorded_names = {str(item.get("name")) for item in required}
    if "{test}" in template:
        missing = [p for p in expected_paths if p not in recorded_names]
        if missing:
            errors.append(f"declared tests were never executed: {missing}")
    else:
        # Aggregate mode: the record covers every declared test in one item, so
        # the *set of files* has to match, not just the item's name.  Checking the
        # name only let a test added after the recorded run pass unexecuted.
        covered: set = set()
        for item in required:
            files = item.get("files")
            if isinstance(files, dict):
                covered.update(str(path) for path in files)
        missing = [p for p in expected_paths if p not in covered]
        if not required:
            errors.append("declared tests were never executed")
        elif missing:
            errors.append(f"declared tests are not covered by the recorded run: {missing}")

    declared = behaviour_items(data)
    recorded = {str(item.get("name")): item
                for item in (artifact.get("advisory") or []) if isinstance(item, dict)}
    recorded_declared = {str(x) for x in (artifact.get("declared_behaviour") or [])}
    if recorded_declared:
        dropped = [str(item.get("name") or "") for item in declared
                   if str(item.get("name") or "") not in recorded_declared]
        if dropped:
            errors.append("behaviour properties declared after the recorded run were "
                          f"never executed: {dropped}")
    for item in declared:
        name = str(item.get("name") or "?")
        record = recorded.get(name)
        if record is not None and record.get("module"):
            current = _digest(root / str(record["module"]))
            record["module_changed"] = bool(record.get("digest")) and current != record.get("digest")
    # Per-property verdicts, kept so a caller can ask about one property
    # without re-deciding what "passed" means.  The depth ladder reads this:
    # every reason a property does not count (not run, recorded for a
    # different command or witness, timed out, vacuous because its witness
    # also passed, recorded against a module that has since changed) is
    # already decided here, once.
    findings: Dict[str, Dict[str, Any]] = {}
    for item in declared:
        name = str(item.get("name") or "?")
        tier = str(item.get("tier") or TIER_ADVISORY)
        record = recorded.get(name)
        declared_command = str(item.get("command") or "").strip()
        declared_witness = str(item.get("witness") or "").strip()
        if record is None:
            line = f"behaviour {name!r} is declared but was not run (re-run the declared tests)"
        elif str(record.get("command") or "").strip() != declared_command:
            # The recorded outcome belongs to a *different* check: reporting it as
            # current is how stale evidence creeps back in (the run changed the
            # command and the old pass still spoke for the new one).
            line = (f"behaviour {name!r} was recorded for a different command "
                    f"({record.get('command')!r}); re-run the declared tests")
        elif str(record.get("witness") or "").strip() != declared_witness:
            line = (f"behaviour {name!r} was recorded with a different witness "
                    f"({record.get('witness')!r}); re-run the declared tests")
        elif record.get("skipped"):
            line = f"behaviour {name!r} was not run ({record.get('error') or 'budget exhausted'})"
        elif record.get("timed_out"):
            line = f"behaviour {name!r} did not return: {record.get('error') or 'timeout'}"
        elif record.get("exit_code") != int(item.get("expect_exit", 0) or 0):
            line = (f"behaviour {name!r} did not hold "
                    f"(exit={record.get('exit_code')}, expected "
                    f"{int(item.get('expect_exit', 0) or 0)})")
        elif record.get("vacuous") is True:
            why = ("its witness command passed" if record.get("witness_exit_code") == 0
                   else "its witness never returned a failing exit code")
            line = (f"behaviour {name!r} is vacuous: {why}, so the check has not "
                    "been shown able to fail")
        elif not str(item.get("witness") or "").strip():
            line = (f"behaviour {name!r} has no witness: add a command that must "
                    "fail (the mechanism disabled, or a degraded build) to show "
                    "the check is not vacuous")
        elif record.get("module_changed"):
            line = (f"behaviour {name!r} was recorded against a different "
                    f"{record.get('module')!r}; re-run the declared tests")
        else:
            line = ""
        findings[name] = {"ok": not line, "tier": tier, "detail": line,
                          "witness": declared_witness}
        if not line:
            continue
        if tier == TIER_REQUIRED:
            errors.append(line)
        else:
            advisory.append(line)
    families = _behaviour_families(data)
    if not declared and families:
        advisory.append("no behavioural property declared for: " + ", ".join(families)
                        + " (advisory — a property test plus a witness makes a "
                          "structural claim verifiable)")
    summary = {
        "required": len(required),
        "required_failed": sum(1 for item in required if item.get("exit_code") != 0),
        "advisory": len(advisory),
        "behaviour_declared": len(declared),
        "behaviour_run": len(recorded),
        "vacuous": sum(1 for item in recorded.values() if item.get("vacuous") is True),
    }
    return {"ok": not errors, "errors": errors, "advisory": advisory,
            "behaviour": findings, "summary": summary}


def _behaviour_families(data: Dict[str, Any]) -> List[str]:
    """The structural claims that would benefit from a behavioural property."""
    families: List[str] = []
    if isinstance(data.get("cfg"), dict):
        families.append("cfg")
    reg = data.get("register_allocation")
    if isinstance(reg, dict):
        if reg.get("mir_module"):
            families.append("mir")
        if reg.get("allocator_module"):
            families.append("allocator")
    for item in _items(data.get("ir_levels")):
        families.append(f"ir:{item.get('representation_id') or item.get('name')}")
    return families


def _required_symbols(root: Path, item: Dict[str, Any], label: str,
                      errors: List[str]) -> None:
    path = str(item.get("module") or "").strip()
    full = root / path if path else root / "__missing__"
    if not path or not _exists(root, path):
        return
    sources = _source_files(full)
    try:
        text = "\n".join(source.read_text(errors="replace") for source in sources)
    except OSError:
        errors.append(f"{label} {path} could not be read")
        return
    for symbol in item.get("required_symbols") or []:
        if str(symbol) not in text:
            errors.append(f"{label} {path} lacks required symbol {symbol!r}")


def check(root: Path | str, data: Optional[Dict[str, Any]] = None, *,
          require_materialized: bool = True) -> Dict[str, Any]:
    """Validate the declared contract, and — optionally — its materialisation.

    Two different questions share this function, and conflating them cost a
    whole planning phase: *is the declaration well-formed* (no filesystem
    involved) and *does the project it declares exist on disk*.  The gates
    already separate them -- G3 asks the first (`validate` alone), G5 the
    second -- but this entry point always asked both, so a planner that ran it
    could only make it pass by writing the modules it had just declared.  That
    is implementation work, performed before the plan was reviewed, and it
    pre-satisfies the very checks the review exists to judge.

    With ``require_materialized=False`` the paths that do not exist yet are
    reported as ``pending`` instead of ``errors``: the declaration is judged,
    the absence is stated, and nothing is a failure.  Materialisation is still
    enforced -- by gate G5, from the phase that is supposed to produce it.
    """
    root = Path(root)
    data = data if data is not None else load(root)
    errors = validate(data)
    warnings: List[str] = []
    pending: List[str] = []
    if errors:
        return {"ok": False, "errors": errors, "warnings": warnings,
                "pending": pending}

    assert data is not None
    modules = _items(data["modules"])
    stages = _items(data["stages"])
    ir_levels = _items(data.get("ir_levels"))
    paths: List[tuple[str, str]] = []
    for item in modules:
        paths.append(("module", str(item.get("path") or "")))
    for item in stages:
        paths.append(("stage module", str(item.get("module") or "")))
        paths.extend(("stage test", str(x)) for x in item.get("tests") or item.get("verification_tests") or [])
    for item in ir_levels:
        paths.append(("IR module", str(item.get("module") or "")))
        paths.extend(("IR verification test", str(x)) for x in
                     (item.get("round_trip_tests") or item.get("verification_tests") or []))
    cfg = data.get("cfg") or {}
    paths.append(("CFG module", str(cfg.get("module") or "")))
    paths.extend(("CFG test", str(x)) for x in cfg.get("tests") or [])
    reg = data.get("register_allocation") or {}
    for key in ("mir_module", "allocator_module"):
        paths.append((f"register allocation {key}", str(reg.get(key) or "")))
    paths.extend(("register allocation test", str(x)) for x in reg.get("tests") or [])
    checks = data.get("validation_checks") or []
    paths.extend(("validation test", str(x.get("test") or "")) for x in checks if isinstance(x, dict))
    for item in pass_items(data):
        paths.append((f"pass module ({item.get('name')})",
                      str(item.get("module") or "")))
        paths.extend((f"pass test ({item.get('name')})", str(x))
                     for x in item.get("tests") or [])

    for label, relative in paths:
        if relative and not _exists(root, relative, file_only=("test" in label.lower())):
            detail = f"{label} does not exist as a file/path: {relative}"
            (errors if require_materialized else pending).append(detail)

    cfg = data.get("cfg") or {}
    _required_symbols(root, {"module": cfg.get("module"),
                             "required_symbols": cfg.get("required_symbols")},
                      "CFG module", errors)
    reg = data.get("register_allocation") or {}
    _required_symbols(root, {"module": reg.get("mir_module"),
                             "required_symbols": reg.get("mir_required_symbols")},
                      "MIR module", errors)
    _required_symbols(root, {"module": reg.get("allocator_module"),
                             "required_symbols": reg.get("allocator_required_symbols")},
                      "allocator module", errors)
    for item in (data.get("required_symbols") or []):
        if isinstance(item, dict):
            _required_symbols(root, item, "required-symbol module", errors)
    errors.extend(_forbidden_pattern_errors(root, data))

    return {"ok": not errors, "errors": errors, "warnings": warnings,
            "pending": pending}


#: Suffixes a prohibition is evaluated against by default.  ``_source_files``
#: returns *every* file under a directory, including ``__pycache__/*.pyc``,
#: and a compiled module embeds its source strings -- so an unfiltered scan
#: reports a prohibition as violated by the byte-compiled copy of a file that
#: does not violate it, and the fix would be to delete a cache directory.
DEFAULT_PATTERN_SUFFIXES = (".py",)

#: Per-file match cache keyed by ``(path, mtime_ns, size, pattern)``.
#: ``check()`` runs on every ``save()`` and a declared prohibition usually
#: names a *directory*, so an uncached scan re-reads the whole tree on every
#: state mutation.
_PATTERN_MATCH_CACHE: Dict[Tuple[str, int, int, str], bool] = {}


def _pattern_hits(source: Path, pattern: str) -> bool:
    try:
        stat = source.stat()
        key = (str(source), stat.st_mtime_ns, stat.st_size, pattern)
    except OSError:
        return False
    cached = _PATTERN_MATCH_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        hit = bool(re.search(pattern, source.read_text(errors="replace")))
    except OSError:
        hit = False
    if len(_PATTERN_MATCH_CACHE) > 20000:               # pragma: no cover
        _PATTERN_MATCH_CACHE.clear()
    _PATTERN_MATCH_CACHE[key] = hit
    return hit


def _pattern_scan_files(path: Path, suffixes: Sequence[str]) -> List[Path]:
    """The files a prohibition is evaluated against, ``__pycache__`` excluded."""
    if path.is_file():
        return [path]
    out: List[Path] = []
    for source in _source_files(path):
        if "__pycache__" in source.parts:
            continue
        if suffixes and source.suffix not in suffixes:
            continue
        out.append(source)
    return out


def _forbidden_pattern_errors(root: Path, data: Dict[str, Any]) -> List[str]:
    """Evaluate every declared prohibition, directories **included**.

    A prohibition declared on a directory used to be skipped in silence: the
    loop only evaluated ``path.is_file()``, so a contract could forbid a
    construct across a whole tree, the check would report ``ok``, and the
    construct was there.  One real run declared all three of its prohibitions
    on directories and two files underneath violated one of them, with a green
    architecture check the whole way.

    A prohibition on a path that does not exist is now an error too: declaring
    a rule about a tree that is not there is the other way for a prohibition to
    be vacuous, and the planner cannot see the difference from the outside.
    """
    errors: List[str] = []
    for item in (data.get("forbidden_patterns") or []):
        if not isinstance(item, dict):
            continue
        declared = str(item.get("path") or "").strip()
        pattern = str(item.get("pattern") or "")
        if not declared or not pattern:
            continue
        path = root / _clean_path(declared)
        if not path.exists():
            errors.append(
                f"forbidden pattern {pattern!r} is declared on {declared!r}, "
                "which does not exist; a prohibition about an absent path can "
                "never be violated (correct the path or drop the entry)")
            continue
        try:
            re.compile(pattern)
        except re.error as exc:
            errors.append(f"invalid forbidden pattern {pattern!r}: {exc}")
            continue
        suffixes = tuple(str(s) for s in (item.get("suffixes") or
                                          DEFAULT_PATTERN_SUFFIXES))
        hits = [source for source in _pattern_scan_files(path, suffixes)
                if _pattern_hits(source, pattern)]
        if not hits:
            continue
        where = ", ".join(sorted(str(h.relative_to(root)) for h in hits)[:4])
        extra = f" (+{len(hits) - 4} more)" if len(hits) > 4 else ""
        description = str(item.get("description") or
                          f"forbidden pattern {pattern!r} matched")
        errors.append(f"{description}: {where}{extra}")
    return errors


def render_agents(data: Dict[str, Any]) -> str:
    """Render the generated *block* (markers included) from the machine contract.

    Only the fenced region is owned by the workflow: text a project writes
    outside the markers is preserved by :func:`write_agents`.
    """
    lines = [
        AGENTS_BEGIN, "",
        "# Compiler project agent contract", "", 
        "This block is generated from `ARCHITECTURE_CONSTRAINTS.json`.",
        "Do not replace structural checks with prose claims; edit the JSON and",
        "re-render, never this block.", "",
        "## Responsibility layout", "",
    ]
    for item in _items(data.get("modules")):
        lines.append(f"- `{item.get('path')}` — {item.get('responsibility', 'declared responsibility')}")
    lines += ["", "## IR layers (2–3 persistent representations)", ""]
    for index, item in enumerate(_items(data.get("ir_levels")), 1):
        properties = ", ".join(str(x) for x in item.get("properties") or [])
        tests = item.get("round_trip_tests") or item.get("verification_tests") or []
        lines.append(f"{index}. **{item.get('name')}** "
                     f"(`{item.get('representation_id')}`): `{item.get('module')}`; "
                     f"properties: {properties}; passes: "
                     + ", ".join(str(x) for x in item.get("passes") or [])
                     + "; tests: "
                     + ", ".join(f"`{x}`" for x in tests))
    lines += ["", "Further transformations belong to lowering or pass stages; "
              "do not add a fourth persistent IR layer.", "", "## Pipeline verification", ""]
    for item in _items(data.get("stages")):
        tests = item.get("tests") or item.get("verification_tests") or []
        lines.append(f"- **{item.get('name', 'stage')}`**: `{item.get('module')}`; "
                     f"{item.get('input', 'source')} → {item.get('output', 'artifact')}; tests: "
                     + ", ".join(f"`{x}`" for x in tests))
    behaviour = behaviour_items(data)
    if behaviour:
        lines += ["", "## Behaviour properties (run them; a property without a "
                  "witness is recorded as vacuous)", ""]
        for item in behaviour:
            tier = str(item.get("tier") or TIER_ADVISORY)
            module = f"; module: `{item['module']}`" if item.get("module") else ""
            witness = str(item.get("witness") or "").strip()
            witness_line = (f"witness (must fail): `{witness}`" if witness
                            else "witness: none declared (recorded as vacuous)")
            lines.append(f"- **{item.get('name')}** ({tier}) — "
                         f"`{item.get('command')}`{module}; {witness_line}")
    checks = _items(data.get("validation_checks"))
    if checks:
        lines += ["", "## Declared validation checks", ""]
        for item in checks:
            lines.append(f"- **{item.get('name', 'check')}**: `{item.get('test')}`")
    cfg = data.get("cfg") or {}
    reg = data.get("register_allocation") or {}
    if cfg or reg:
        lines += ["", "## CFG and register allocation", ""]
        if cfg:
            lines.append("- CFG: `" + str(cfg.get("module") or "") + "`; tests: "
                         + ", ".join(f"`{x}`" for x in cfg.get("tests") or []))
        if reg:
            lines.append("- register allocation: MIR `"
                         + str(reg.get("mir_module") or "") + "`, allocator `"
                         + str(reg.get("allocator_module") or "") + "`; tests: "
                         + ", ".join(f"`{x}`" for x in reg.get("tests") or []))
    for title, entries in (("Declared optimization passes", pass_items(data)),
                           ("Declared cost model", cost_model_items(data))):
        if entries:
            lines += ["", "## " + title, ""]
        for item in entries:
            lines.append(f"- **{item.get('name')}**")
            for field, value in item.items():
                if field != "name" and value is not None and value != "":
                    lines.append(f"  - {field}: {value}")
    from .depth import component_items as _ladder
    ladder = _ladder(data)
    if ladder:
        lines += ["", "## Declared depth ladder (what each component must be *able to do*, "
                  "and the check that proves it)", "",
                  "A level is reached when its property passes **and** its witness fails. "
                  "Length is never a level. Every level up to the target is due by its gate; "
                  "the run does not close until they are reached.", ""]
        for item in ladder:
            paths = ", ".join(str(p) for p in item.get("modules") or [])
            lines.append(f"- {item.get('component')} ({paths}) — target L{item.get('target_level')}")
            for level in _items(item.get("levels")):
                lines.append(f"  - L{level.get('level')} due at {level.get('required_by')}: "
                             f"{level.get('capability')} [property `{level.get('property')}`]")
    lines += ["", "## Declared verification", "",
              f"- Run it with `architecture-check --run` (test command: "
              f"`{data.get('test_command', '<undeclared>')}`); the record "
              "(`" + VERIFICATION_ARTIFACT + "`) supports optional architecture "
              "diagnostics; each declared test's digest is bound to it.",
              "- A `behaviour` entry marked `advisory` is maturity, not a defect: "
              "it is recorded and offered to the optimization phase. "
              "`required` entries must hold.",
              "- A property without a `witness` (a command that must fail) cannot "
              "be shown able to fail, and is recorded as vacuous.", "",
              "## Input-scoped implementation", "",
              "- Preserve the input semantics and independently compared execution.",
              "- Change semantic contracts through review; metadata does not reopen implementation.",
              "- Current full input regression determines correctness completion.", "",
              AGENTS_END]
    return "\n".join(lines)


def _strip_incomplete_agents_markers(text: str) -> str:
    """Drop marker fragments that cannot form a complete generated region.

    An orphan ``BEGIN`` (no closing ``END`` before the next ``BEGIN`` or the
    end of the file) and a stray ``END`` (no opening ``BEGIN``) are the debris
    of a truncated or hand-mangled render.  The content of an unterminated
    region is stale generated output that lost its terminator, not human
    text, so the fragment (marker included) is removed.  Without this a
    re-render appended a *second* complete region beside the orphan: the file
    then carried two ``BEGIN`` markers, was not current, and the collapse
    loop could never repair a fragment it never matches.
    """
    out: List[str] = []
    rest = text
    while True:
        start = rest.find(AGENTS_BEGIN)
        if start == -1:
            out.append(rest.replace(AGENTS_END, ""))  # stray END markers
            break
        end = rest.find(AGENTS_END, start)
        nxt = rest.find(AGENTS_BEGIN, start + 1)
        if end == -1 or (nxt != -1 and nxt < end):
            # orphan BEGIN: drop the marker and its unterminated content,
            # keeping the human text in front of it
            out.append(rest[:start].replace(AGENTS_END, ""))
            rest = rest[nxt:] if nxt != -1 else ""
            continue
        out.append(rest[:start].replace(AGENTS_END, "")
                   + rest[start:end + len(AGENTS_END)])
        rest = rest[end + len(AGENTS_END):]
    return "".join(out)


def generated_agents_block(text: str) -> str:
    """The region between the markers, or "" when the file does not carry one."""
    start = text.find(AGENTS_BEGIN)
    end = text.find(AGENTS_END)
    if start == -1 or end == -1 or end < start:
        return ""
    return text[start:end + len(AGENTS_END)]


def generated_agents_regions(text: str) -> int:
    """How many generated regions the file carries.

    Exactly one is correct.  A file edited by hand (or produced by an older
    version) can carry a second, stale region; a render must collapse them, and
    the *currency* check must refuse a file with more than one — otherwise the
    block a reader sees depends on which one they scroll to.
    """
    return text.count(AGENTS_BEGIN)


def write_agents(root: Path | str, data: Optional[Dict[str, Any]] = None) -> Path:
    """Splice the generated block into ``AGENTS.md``, preserving everything else.

    A missing file gets the block alone; an existing file keeps its human text,
    whether or not it already carries a generated region (a project template is
    seeded before the planner has rendered anything).  Incomplete marker
    fragments (an orphan ``BEGIN``, a stray ``END``) are stripped first, so a
    mangled file is repaired instead of accumulating a second region.
    """
    root = Path(root)
    data = data if data is not None else load(root)
    errors = validate(data)
    if errors:
        raise ValueError("invalid architecture constraints: " + "; ".join(errors))
    assert data is not None
    block = render_agents(data)
    path = root / AGENTS_ARTIFACT
    existing = _strip_incomplete_agents_markers(
        path.read_text() if path.exists() else "")
    if not existing.strip():
        path.write_text(block + "\n")
        return path
    region = generated_agents_block(existing)
    if region:
        # Collapse every generated region into the first one, keeping the human
        # text around them exactly once.
        parts: List[str] = []
        rest = existing
        first = True
        while True:
            start = rest.find(AGENTS_BEGIN)
            end = rest.find(AGENTS_END)
            if start == -1 or end == -1 or end < start:
                parts.append(rest)
                break
            parts.append(rest[:start])
            parts.append(block if first else "")
            first = False
            rest = rest[end + len(AGENTS_END):]
        path.write_text("".join(parts))
        return path
    spacer = "" if existing.endswith("\n") else "\n"
    path.write_text(f"{existing}{spacer}\n{block}\n")
    return path


def agents_current(root: Path | str, data: Optional[Dict[str, Any]] = None) -> bool:
    root = Path(root)
    data = data if data is not None else load(root)
    if data is None or validate(data):
        return False
    path = root / AGENTS_ARTIFACT
    if not path.exists():
        return False
    text = path.read_text()
    return (generated_agents_regions(text) == 1
            and generated_agents_block(text) == render_agents(data))
