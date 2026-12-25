"""Stage gates G0..G9.

Core gates compute input readiness, reviewed contracts, current full execution
and measured improvement. Earlier gates retain achieved development milestones.
Optional diagnostics inspect declared contracts and evidence without adding
conditions to those verdicts. Target claims come from sourced project facts.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Dict, List, Optional

from . import audit_agent as audit_mod
from . import architecture as architecture_mod
from . import audit_objective as objective_mod
from . import evidence as evidence_mod
from . import execution as execution_mod
from . import optimization as optimization_mod
from . import vcs as vcs_mod
from .model import GATE_SPECS, ProjectState
from .store import STATE_DIRNAME, Workspace

#: What each required chip category has to *address*, as generic property
#: labels plus the spellings that count as addressing one.  The labels are the
#: question lists of the shared ``TGT-*`` properties, which the planner and the
#: analyst receive in full in the same request, so the skill points at an
#: entry instead of copying it.  No label and no spelling names a target
#: value: these are the questions, never the answers.
#:
#: The gate used to count *categories*: one fact tagged ``memory`` satisfied
#: the memory category even when it said nothing about **visibility** -- and
#: the visibility rule is the whole basis on which memory operations may be
#: reordered, cached or elided.  So the category was "covered" by a sentence
#: that happened to be extracted.
#:
#: The verdict is "**addressed**", not "answered in the affirmative":
#: ``visibility: UNKNOWN (A003)`` counts, because recording an open question
#: with a verification method is the honest answer and the existing "no
#: blocking unknowns" check is what decides whether an open question may
#: stand.  Demanding a positive answer here would reward a confident guess
#: over a recorded unknown.
CHIP_PROPERTY_CHECKS: Dict[str, Dict[str, tuple]] = {
    # TGT-EXECUTION-RESOURCES
    "execution_model": {
        "unit of parallel work": ("unit of work", "work unit", "work item",
                                  "unit of parallel"),
        "how many in flight": ("in flight", "concurrent", "simultaneous",
                               "how many"),
        "execution resources": ("execution resource", "resources that",
                                "worker", "resource class"),
        "who schedules": ("schedul", "placement", "placed by", "who places"),
        "distribution mechanism": ("distribut", "mechanism that places",
                                   "partition"),
        "serial expression": ("serial", "worker count of one", "single worker"),
    },
    # TGT-MEMORY-MODEL
    "memory": {
        "address spaces": ("address space", "address spaces", "memory space"),
        "access scope": ("who may access", "access scope", "visible to",
                         "accessible by"),
        "capacity": ("capacity", "size per", "bytes per"),
        "coherence": ("coherent", "coherence"),
        "visibility rule": ("visibility", "becomes visible", "visible after"),
        "ordering primitives": ("barrier", "fence", "ordering primitive"),
        "access constraints": ("alignment", "aligned", "access constraint",
                               "misaligned", "out-of-range", "out of range"),
        "allocation model": ("allocation", "transfer", "ownership", "allocate"),
    },
    # TGT-RESOURCE-BUDGET
    "registers": {
        "granularity": ("per work item", "per group", "per resource",
                        "granularity"),
        "total": ("total", "budget of", "available count", "how many"),
        "failure mode when exceeded": ("spill", "exceed", "refus", "when it "
                                       "runs out", "failure mode"),
    },
    # TGT-INSTRUCTION-REPERTOIRE
    "isa": {
        "declared operations": ("operation", "instruction", "repertoire"),
        "operand shapes and types": ("operand", "shape", "type"),
        "legality constraints": ("legal", "constraint", "restriction"),
        "absences": ("absent", "not available", "no instruction", "missing",
                     "unsupported"),
    },
    # TGT-TOOLCHAIN-AND-BUILD-PATH
    "toolchain": {
        "build path stages": ("stage", "build path", "pipeline", "step"),
        "artifact form per stage": ("artifact", "input form", "output form",
                                    "accepts"),
        "tool versions": ("version",),
    },
    # TGT-TOOLCHAIN-AND-BUILD-PATH (the calling side of the same path)
    "abi": {
        "argument passing": ("argument", "parameter", "passed in"),
        "return and result path": ("return", "result"),
        "entry point form": ("entry point", "symbol", "signature", "name"),
    },
    # TGT-EXECUTION-RESOURCES + TGT-TOOLCHAIN-AND-BUILD-PATH (the launch side)
    "runtime": {
        "load path": ("load", "module", "image"),
        "launch and geometry": ("launch", "geometry", "dimension", "invoke"),
        "argument marshalling": ("marshal", "argument", "buffer", "binding"),
        "result readback": ("readback", "read back", "copy back", "result"),
        "error reporting": ("error", "status", "failure"),
    },
    # TGT-MEMORY-MODEL + TGT-RESOURCE-BUDGET + TGT-NUMERIC-BEHAVIOUR
    "constraints": {
        "declared limits": ("limit", "maximum", "bound", "at most"),
        "numeric behaviour": ("round", "denormal", "overflow", "precision",
                              "accuracy", "numeric"),
        "what is refused": ("refus", "reject", "unsupported", "diagnostic",
                            "not allowed"),
    },
}

#: The ``TGT-*`` entry whose question list each category answers, named in the
#: failure detail so the analyst is pointed at the questions rather than told
#: a label is missing.
CHIP_CATEGORY_SOURCE = {
    "execution_model": "TGT-EXECUTION-RESOURCES",
    "memory": "TGT-MEMORY-MODEL",
    "registers": "TGT-RESOURCE-BUDGET",
    "isa": "TGT-INSTRUCTION-REPERTOIRE",
    "toolchain": "TGT-TOOLCHAIN-AND-BUILD-PATH",
    "abi": "TGT-TOOLCHAIN-AND-BUILD-PATH",
    "runtime": "TGT-EXECUTION-RESOURCES",
    "constraints": "TGT-MEMORY-MODEL + TGT-RESOURCE-BUDGET + TGT-NUMERIC-BEHAVIOUR",
}

#: Default closure depends on current correctness and measured improvement.
#: A declared correctness-only project uses closure_gates(state) instead.
#: Earlier gates record development milestones and remain passed once achieved.
CLOSURE_GATES = ("G8", "G9")


def closure_gates(state):
    from .policy import correctness_only
    return ("G8",) if correctness_only(state) else CLOSURE_GATES

class GateResult:
    def __init__(self, gid: str, checks: List[dict]):
        self.gid = gid
        self.checks = checks

    @property
    def status(self) -> str:
        # An *advisory* check is computed and recorded but never fails the gate.
        # It is how a maturity finding (a behavioural property not declared, a
        # vacuous check, an optimisation that has not happened yet) stays visible
        # to the plan review, the audit input and the optimization phase without
        # failing a correct-but-unoptimised compiler.  Advisory is *not* "not
        # checked": the check runs, it just does not gate.
        if any(not c["ok"] and not c.get("advisory") for c in self.checks):
            return "FAIL"
        return "PASS"

    @property
    def advisories(self) -> List[dict]:
        return [c for c in self.checks if c.get("advisory") and not c["ok"]]

    def to_dict(self) -> dict:
        return {"id": self.gid, "status": self.status, "checks": self.checks}


def _check(name: str, ok: bool, detail: str = "", *, advisory: bool = False) -> dict:
    check = {"name": name, "ok": bool(ok), "detail": detail}
    if advisory:
        check["advisory"] = True
    return check


def _section_body(text: str, heading: str) -> str:
    """Body of `heading` up to the next heading of the same level (or EOF)."""
    low, needle = text.lower(), heading.lower()
    idx = low.find(needle)
    if idx < 0:
        return ""
    rest = text[idx + len(heading):]
    level = len(heading) - len(heading.lstrip("#"))
    marker = "\n" + "#" * level + " "
    end = rest.find(marker)
    return rest if end < 0 else rest[:end]


def _currency_check(label: str, artifact: Dict[str, object],
                    state: ProjectState) -> dict:
    """An evidence artifact must not outlive the contract it measured.

    Recording an optimization result or parallel evidence stamps the project's
    *evidence epoch*; an accepted replan that resets tasks bumps the epoch, so a
    measurement taken against the replaced design can no longer be scored.
    """
    current = int(getattr(state, "evidence_epoch", 0) or 0)
    recorded = artifact.get("epoch")
    if recorded is None:
        # Artifacts written before the epoch existed are only current while the
        # project has never invalidated evidence.
        return _check(label, current == 0,
                      f"no recorded epoch; project evidence epoch={current}")
    return _check(label, int(recorded) == current,
                  f"recorded at epoch={recorded}, project evidence epoch={current}"
                  " (evidence predates a replan that changed the compiler)")


def _workload_evidence_errors(workload: object, ws: Workspace) -> list:
    """Verify an optional workload report without prescribing measurement shapes."""
    if not isinstance(workload, dict):
        return ["workload must be an object"]
    out: list = []
    evidence = str(workload.get("evidence") or "").strip()
    if evidence:
        recorded = str(workload.get("sha256") or "")
        current = evidence_mod.file_digest(ws.root, evidence)
        if not recorded:
            out.append(f"workload.evidence {evidence!r} was never stamped with a "
                       "digest (record the measurement through the engine)")
        elif current != recorded:
            out.append(f"the workload's report {evidence!r} changed since it was "
                       "recorded; re-measure and re-record")
    return out


def _workload_round_comparability(state: ProjectState, ws: Workspace,
                                  workload: object) -> str:
    """Whether this round measured the same shapes as the previous one.

    Advisory: a changed workload is legitimate (the old shapes may have been too
    small), but then the rounds are not directly comparable and the objective's
    per-round gains must not be read as one series.  The finding is recorded so
    the plan review and the audit can judge it; it never blocks.
    """
    if not isinstance(workload, dict):
        return ""
    name = str(workload.get("name") or "").strip()
    if not name:
        return ""
    previous_round = int(getattr(state, "optimization_round", 0) or 0) - 1
    if previous_round < 1:
        return ""
    archive = ws.state_dir / optimization_mod.round_archive_name(previous_round)
    if not archive.exists():
        return ""
    try:
        previous = json.loads(archive.read_text())
    except (OSError, ValueError):
        return ""
    previous_name = ""
    block = previous.get("workload")
    if isinstance(block, dict):
        previous_name = str(block.get("name") or "").strip()
    if not previous_name:
        return (f"round {previous_round} recorded no workload name, so this "
                f"round's numbers ({name!r}) are not comparable with it")
    if previous_name != name:
        return (f"the measured workload changed since round {previous_round} "
                f"({previous_name!r} -> {name!r}): the per-round numbers are not "
                "one series, so re-baseline before treating them as progress")
    return ""


def _tier_structure_check(state: ProjectState) -> dict:
    """The corpus's group structure must be recorded for the scope checks to mean anything.

    Without the corpus's own group order, "a declared supported set" and "the
    scope the validation covered" have nothing to be checked against — the checks
    degrade to "a non-empty string", and a run that validated one tier while
    declaring the whole corpus closes green (which is what happened on a
    device-target run).
    """
    order = [str(g) for g in (state.workload.get("group_order") or [])]
    if order:
        return _check("corpus tier structure recorded", True, ", ".join(order))
    return _check("corpus tier structure recorded", False,
                  "record the corpus's declared group order (`group-order --group ...`): "
                  "without it a declared supported set and the validation scope cannot be "
                  "checked, so a subset pass could read as full coverage (a corpus that "
                  "declares no tiers records its single group name)")


def _group_prefix_error(state: ProjectState) -> str:
    """Whether the declared supported set is a prefix of the corpus tier order.

    The corpus declares the order (the workflow reads it, never invents it); a
    run may support a *prefix* of it — basic, then smoke, then core — but never
    an arbitrary subset, and never claim a later tier before an earlier one.
    """
    order = [str(g) for g in (state.workload.get("group_order") or [])]
    supported = [str(g) for g in (state.workload.get("supported_groups") or [])]
    if not supported:
        return ""
    if not order:
        return ("a supported set is declared but the corpus tier order was never "
                "recorded: record it (group-order) so the prefix rule can be checked")
    if supported != order[:len(supported)]:
        return (f"the supported set {supported} is not a prefix of the corpus tier "
                f"order {order}: implement the earlier tier first")
    return ""


def closure_result(state: ProjectState, ws: Workspace) -> Dict[str, object]:
    """Whether the current evidence meets the project's acceptance scope.

    Recomputed from the artifacts, never read from stored statuses.
    """
    refresh(state, ws)
    failing = {gid: state.gates.get(gid, "PENDING") for gid in closure_gates(state)
               if state.gates.get(gid) != "PASS"}
    return {
        "ok": not failing,
        "failing": failing,
        "detail": ("all gates PASS" if not failing else
                   "unmet gates: " + ", ".join(f"{k}={v}" for k, v in failing.items())),
    }


def correctness_result(state: ProjectState, ws: Workspace) -> GateResult:
    from . import regression
    outcome = regression.status(state, ws)
    return GateResult("G8", [_check("full input regression passed",
                                    outcome["status"] == "PASS", outcome["detail"])])


#: A test/acceptance entry that names an artifact: an extension-bearing token
#: (``tests/test_features.py``), or a slash-containing path with no spaces.
_PATH_TOKEN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]*\.(?:py|sh|json|txt|md)")


def _path_tokens(value: str) -> List[str]:
    tokens = _PATH_TOKEN.findall(value)
    if not tokens and "/" in value and "://" not in value and " " not in value.strip():
        tokens = [value.strip()]
    return tokens


def _required_path_tokens(value: str, *, strict: bool) -> List[str]:
    """The tokens the declaration actually requires to exist.

    A task's `tests` field names test artifacts, so every path-like token is
    required.  An acceptance *sentence* may cite a descriptive file ("matches
    reference.txt") that the task need not author: there, only runnable
    test/command paths (``.py``/``.sh`` or a bare slash path) are required, so a
    descriptive reference cannot churn the plan through G3.
    """
    tokens = _path_tokens(value)
    if strict:
        return tokens
    return [ref for ref in tokens
            if ref.endswith((".py", ".sh")) or _PATH_TOKEN.match(ref) is None]


def _covered_by(ref: str, declared: List[str], produced: set) -> bool:
    """True when a declared output (file or **directory**) covers ``ref``.

    A directory output (``tests/``) covers the files under it; an exact-match
    test made a legitimate plan fail G3 for declaring the directory instead of
    each file.
    """
    clean = ref.rstrip("/")
    for root in [*declared, *produced]:
        base = str(root).strip().rstrip("/")
        if base and (clean == base or clean.startswith(base + "/")):
            return True
    return False


#: Capabilities whose task *executes* something: it writes code, integrates,
#: debugs or optimises, and its completion is supposed to be backed by an
#: executed-and-compared criterion.  ``planning`` and ``review`` produce
#: documents and judgements, which the gates check as artifacts instead.
EXECUTION_CAPABILITIES = ("coding", "integration", "optimization", "debugging")


def _unverifiable_tasks(state: ProjectState) -> List[str]:
    """Execution tasks that declare neither acceptance nor tests.

    ``task_worker._coverage_error`` requires an executed command with a
    non-zero-free exit code and an observation for every *declared* criterion.
    That is a strong check with one hole: a task that declares nothing
    satisfies it trivially, so "every acceptance criterion was executed and
    compared" was true of a task whose acceptance list was empty.  One real
    run completed 88 tasks of which 87 declared no acceptance at all.

    Already-DONE tasks are not reported: history cannot be re-declared, and a
    gate that goes red over finished work would make the project unclosable.
    """
    missing: List[str] = []
    for task in state.tasks:
        if task.status == "DONE":
            continue
        if task.capability not in EXECUTION_CAPABILITIES:
            continue
        gaps = []
        if not [a for a in (task.acceptance or []) if str(a).strip()]:
            gaps.append("acceptance")
        if not [t for t in (task.tests or []) if str(t).strip()]:
            gaps.append("tests")
        if gaps:
            missing.append(
                f"{task.id} declares no {' and no '.join(gaps)}; move the "
                "countable criterion out of the goal into the structured "
                "field, or the completion check has nothing to verify")
    return missing


def _spec_coverage_check(state: ProjectState, ws: Workspace) -> List[dict]:
    """Coverage against the **declared** surface, when one is declared.

    Every coverage number this workflow computed was about the corpus, so a
    compiler that passed every corpus case was indistinguishable from a general
    one.  Inert until the project records an ``api_spec``: the declared surface
    is read from the language's specification by the analysis task, and the
    workflow neither parses it nor invents it.
    """
    from . import coverage as coverage_mod
    result = coverage_mod.evaluate(ws.root, state.workload)
    if not result["declared"]:
        return []
    summary = result["summary"]
    return [_check(
        "declared API surface is covered", bool(result["ok"]),
        "; ".join(result["errors"][:3]) if result["errors"] else
        f"{summary.get('implemented', 0)} implemented, "
        f"{summary.get('declared_unsupported', 0)} declared-unsupported of "
        f"{summary.get('declared', 0)} declared construct(s), "
        f"{summary.get('parameters', 0)} parameter(s) accounted for; "
        # Where the IR's generality is readable: constructs sharing a language
        # feature must name the same carrier, so one carrier per construct is a
        # dispatcher with a coverage table in front of it.  Computed, never
        # judged -- and it has to be *printed*, or the instruction telling a
        # reviewer to read it points at a number nobody can see.
        f"{summary.get('ir_constructs', 0)} IR construct(s) carry them "
        f"({summary.get('constructs_per_ir_construct', 0)} construct(s) per "
        f"carrier)")]


def _spec_fuzz_checks(state: ProjectState, ws: Workspace) -> List[dict]:
    """The specification-driven campaign's cross-check against the matrix.

    The held-out ring can be spent once, so during development the only
    continuous and leak-free evidence about a construct the corpus never calls
    is a campaign enumerated from the declared surface.  Its absence is
    advisory — it is a signal, not a contract.  What is **not** advisory is a
    contradiction: a construct the coverage matrix calls implemented that the
    project's own campaign observed refusing, or one declared unsupported that
    compiled anyway.  One of the two recorded statements is then false.

    Inert unless the project declared an ``api_spec``.
    """
    from . import spec_fuzz as fuzz_mod
    result = fuzz_mod.evaluate(ws.root, state.workload,
                               revision=vcs_mod.head(ws.root) or "")
    if not result["declared"]:
        return []
    checks: List[dict] = []
    if result["errors"]:
        checks.append(_check("specification campaign agrees with the coverage "
                             "matrix", False, "; ".join(result["errors"][:2])))
    else:
        summary = result["summary"]
        checks.append(_check(
            "specification campaign agrees with the coverage matrix", True,
            f"{summary.get('results', 0)} row(s): "
            f"{summary.get('handled', 0)} handled, "
            f"{summary.get('refused', 0)} refused as declared"
            if summary.get("results") else "no campaign recorded"))
    if result["advisory"]:
        checks.append(_check("specification campaign is current (advisory)",
                             False, "; ".join(result["advisory"][:2]),
                             advisory=True))
    return checks


def _heldout_perf_observation(state: ProjectState) -> List[dict]:
    """The held-out set's efficiency against development's -- never blocking.

    The workflow picks no acceptable ratio: whether a shortfall means the
    optimization fitted the operators it could see is a judgement for the
    audit and the review, so the number is surfaced as an observation.
    """
    record = (state.workload or {}).get("heldout_perf")
    if not isinstance(record, dict):
        return []
    ratio = record.get("ratio")
    return [_check(
        "held-out efficiency observed", True,
        f"{record.get('kernels')} held-out kernel(s): median efficiency "
        f"{record.get('median_efficiency')} vs development "
        f"{record.get('development_median_efficiency')} (ratio {ratio})",
        advisory=True)]


def _heldout_checks(state: ProjectState, ws: Workspace) -> List[dict]:
    """The outer ring, when one is declared.

    Passing the corpus proves the compiler handles the corpus.  A held-out set
    the agent never developed against is the only evidence that separates a
    general compiler from one fitted to the cases it could see -- and it is
    only evidence while it stays sealed, so the leak probe is **fail-closed**:
    a probe that cannot run is a failure, exactly as the validation-currency
    check treats an unreadable revision.
    """
    spec = (state.workload or {}).get("heldout")
    if not isinstance(spec, dict) or not spec.get("path"):
        return []
    reference = str(spec.get("path"))
    checks: List[dict] = []

    # (a) an execution record at the current revision
    executed = state.workload.get("heldout_result")
    revision = vcs_mod.head(ws.root) or ""
    if not isinstance(executed, dict):
        checks.append(_check(
            "held-out set executed", False,
            f"the project declared a held-out set at {reference!r} but recorded "
            "no run of it; the final validation executes it once, and the "
            "result is what distinguishes a general compiler from one fitted "
            "to the corpus it could see"))
    elif revision and str(executed.get("revision") or "") != revision:
        checks.append(_check(
            "held-out set executed", False,
            f"the held-out result was recorded at "
            f"{str(executed.get('revision'))[:12]!r}, not at the current "
            f"{revision[:12]!r}; re-run it against what is being closed"))
    else:
        total = sum(int(v) for v in (executed.get("cases") or {}).values()
                    if isinstance(v, int))
        declared = sum(int(v) for v in (spec.get("case_totals") or {}).values()
                       if isinstance(v, int))
        covered = total >= declared > 0
        runs = [r for r in (state.workload.get("heldout_runs") or [])
                if isinstance(r, dict)] or [executed]
        checks.append(_check(
            "held-out set executed", covered,
            f"{total} of {declared} declared held-out case(s) executed"
            if not covered else
            f"{total} case(s) executed at {revision[:12]}; the exam set has "
            f"been run {len(runs)} time(s)"))
        checks.extend(_heldout_history_checks(runs))
        # (c) every failure classified by the taxonomy declared beforehand
        taxonomy = [str(x) for x in (spec.get("failure_taxonomy") or [])]
        classified = executed.get("failures")
        if isinstance(classified, dict):
            unknown = sorted(k for k in classified if str(k) not in taxonomy)
            checks.append(_check(
                "held-out failures use the pre-declared taxonomy",
                not unknown,
                f"failures classified as {unknown} were not in the taxonomy "
                f"declared before the run ({taxonomy}); a category invented "
                "after the results lets every failure become whichever one is "
                "cheapest" if unknown else
                f"{sum(int(v) for v in classified.values() if isinstance(v, int))} "
                f"failure(s) across {len(classified)} declared category(ies)"))

    # (b) the seal, and the leak probe -- fail-closed
    sealed = str(spec.get("sealed_digest") or "").strip()
    if sealed:
        current = evidence_mod.tree_digest(ws.root, reference)
        checks.append(_check(
            "held-out set is still sealed", bool(current) and current == sealed,
            f"the held-out set at {reference!r} changed since it was sealed "
            "(or could not be read); a set that moved while the compiler was "
            "being written is not held out" if current != sealed
            else f"sealed {sealed[:12]}"))
    leak = _heldout_leak(ws, reference)
    checks.append(_check(
        "held-out set did not leak into the compiler", not leak,
        "; ".join(leak[:3]) if leak else
        f"{reference!r} is not named by the project's own sources"))
    return checks


def _heldout_history_checks(runs: List[dict]) -> List[dict]:
    """How much the compiler improved *after* it was shown the exam set.

    The first execution is the measurement: nothing after it was written
    without knowledge of the set.  Every later execution is at a revision the
    set itself helped produce, so the difference between the first and the
    closing failure count is the amount of fitting -- quantified, rather than
    hidden by a single record being overwritten.

    Deliberately an **observation with no threshold.**  There is no fraction
    the workflow could pick: a project that fixed two corpus defects the exam
    exposed and one that fitted itself to the exam look the same from here, and
    only the reader of the three failure categories can tell them apart.  The
    same stance as the unclassified bound and the noise floor -- the number is
    computed and surfaced, and the judgement stays with the auditor.

    Refusing the second execution was the other option and it is worse: the
    only way to close a project would be "the exam passed first time", so a
    run would stop declaring a held-out set at all and the measurement would
    disappear instead of improving.
    """
    if len(runs) < 2:
        return []

    def failures(run: dict) -> int:
        return sum(int(v) for v in (run.get("failures") or {}).values()
                   if isinstance(v, int) and not isinstance(v, bool))

    first, last = runs[0], runs[-1]
    before, after = failures(first), failures(last)
    fixed = before - after
    return [_check(
        "the exam set was spent more than once (advisory)", False,
        f"{len(runs)} executions: the first at "
        f"{str(first.get('revision') or '?')[:12]} found {before} failure(s), "
        f"the closing one at {str(last.get('revision') or '?')[:12]} found "
        f"{after}"
        + (f"; {fixed} failure(s) were fixed after the compiler had been shown "
           "the exam set, so the closing number is not an unbiased measurement "
           "of generality -- the first one is"
           if fixed > 0 else
           "; nothing the set exposed was fixed between them, so the closing "
           "number is still the first measurement")
        + ". Read the failure categories to decide which: a `corpus-defect` "
          "fixed between runs does not fit the compiler to the set, an "
          "`in-spec-defect` does",
        advisory=True)]


#: Where a held-out reference must not appear.  Naming the exam set inside the
#: compiler -- a path, a case file name, a special case keyed on it -- is how a
#: sealed set stops measuring generality without anyone editing the set.
_LEAK_SCAN_SUFFIXES = (".py", ".json", ".md", ".txt", ".cfg", ".toml")


def _heldout_leak(ws: Workspace, reference: str) -> List[str]:
    """Does the project's own source name the held-out set?

    Fail-closed: a scan that cannot run reports a failure rather than silence,
    because "we could not check" and "it is clean" are not the same claim.
    """
    root = Path(ws.root)
    target = evidence_mod.resolve(root, reference)
    if target is None:
        return [f"the held-out reference {reference!r} does not resolve inside "
                "the project; the leak check cannot be performed"]
    names = {reference, Path(reference).name}
    if target.is_dir():
        try:
            names.update(child.name for child in target.iterdir())
        except OSError as exc:
            return [f"the held-out set at {reference!r} could not be listed "
                    f"({exc}); the leak check could not be performed"]
    names = {n for n in names if len(n) > 2}
    if not names:
        return []
    # Whole tokens only.  A substring search on a short directory name matches
    # "example" and "examine", and the project's own documents legitimately
    # discuss the methodology -- so the scan is over the *compiler*: the module
    # and test paths the architecture contract declares.  A prose note about
    # held-out methodology is not a leak; a module that knows a case file's
    # name is.
    needle = re.compile(
        "|".join(r"(?<![\w/.-])" + re.escape(n) + r"(?![\w-])"
                 for n in sorted(names)))
    data = architecture_mod.load(root)
    declared: List[str] = []
    if isinstance(data, dict):
        declared = list(architecture_mod.declared_module_paths(data)) + \
            list(architecture_mod.declared_test_paths(data))
    if not declared:
        return ["the architecture contract declares no modules or tests, so "
                "there is nothing to scan for a leak; a check that could not "
                "run is not a pass"]
    hits: List[str] = []
    skip = {".git", "__pycache__", STATE_DIRNAME}
    for relative in sorted(set(declared)):
        declared_path = root / relative
        if not declared_path.exists():
            continue
        sources = [declared_path] if declared_path.is_file() else \
            sorted(c for c in declared_path.rglob("*") if c.is_file())
        for source in sources:
            if set(source.parts) & skip:
                continue
            if source.suffix not in _LEAK_SCAN_SUFFIXES:
                continue
            try:
                source.relative_to(target)
            except ValueError:
                pass
            else:
                continue                    # the set itself
            try:
                body = source.read_text(errors="replace")
            except OSError as exc:
                return [f"{source.relative_to(root)} could not be read "
                        f"({exc}); the leak scan did not complete, and a check "
                        "that could not run is not a pass"]
            found = sorted({m.group(0) for m in needle.finditer(body)})
            if found:
                hits.append(
                    f"{source.relative_to(root)} names the held-out set "
                    f"({found[:3]}); a compiler that knows the exam set's "
                    "names is no longer being measured on it")
    return hits


def _task_contract_errors(state: ProjectState, ws: Workspace) -> List[str]:
    """Declared test/acceptance artifacts must exist or be somebody's output.

    A task whose acceptance names a test artifact it never authors (and no task
    produces) can never be closed honestly: the acceptance command fails on a
    missing file and the task stays RUNNING, blocking the DAG (AM0229).
    """
    produced = {str(o).strip().rstrip("/") for t in state.tasks
                for o in (t.outputs or []) if str(o).strip()}
    errors: List[str] = []
    for task in state.tasks:
        if task.status == "DONE":
            continue
        declared = [str(o).strip() for o in (task.outputs or []) if str(o).strip()]
        for kind, entries, strict in (("test", task.tests or [], True),
                                      ("acceptance", task.acceptance or [], False)):
            for entry in entries:
                for ref in _required_path_tokens(str(entry), strict=strict):
                    if _covered_by(ref, declared, produced) or (ws.root / ref).exists():
                        continue
                    errors.append(
                        f"{task.id} {kind} `{ref}` neither exists nor is a declared output")
    return errors


def _profile_check(root, profile) -> tuple:
    """A *recorded* profile claim must be verifiable: inside the root and unchanged.

    Only a missing profile block is advisory; a recorded one whose artifact is
    absent, outside the project, or whose digest does not match the file is a
    failure -- otherwise any path on the machine satisfies the check.
    """
    from .evidence import file_digest, resolve
    if not isinstance(profile, dict):
        return False, "profile must be an object {tool, artifact}"
    artifact = str(profile.get("artifact") or "").strip()
    if not artifact:
        return False, "profile.artifact must be a non-empty path"
    if resolve(root, artifact) is None:
        return False, f"profile artifact `{artifact}` must live inside the project root"
    if not (Path(root) / artifact).is_file():
        return False, f"profile artifact `{artifact}` is missing"
    recorded = str(profile.get("artifact_sha256") or "").strip()
    current = file_digest(root, artifact)
    if not recorded or recorded != current:
        return False, (f"profile artifact `{artifact}` changed since it was recorded "
                       "(or was recorded without a digest)")
    return True, f"profile {profile.get('tool') or ''}: {artifact}".strip()


def _chip_property_check(state: ProjectState, ws: Workspace) -> dict:
    """Each required chip category must *address* its property list.

    The subject is the analysis document plus the recorded facts of that
    category: an analyst may answer a question in the prose, in a fact
    statement, or by recording it as an open question with a verification
    method -- all three count as addressing it.  What does not count is
    silence, which is what "one fact per category" accepted.

    Inert until there is an analysis document to read, so a project before
    ingestion is not failed for a document it has not written yet.
    """
    document = ws.read_artifact("CHIP_ANALYSIS.md")
    if not document.strip():
        return _check("chip categories address their properties", False,
                      "no CHIP_ANALYSIS.md to read; extract the target facts "
                      "first")
    by_category: Dict[str, List[str]] = {}
    for fact in state.facts:
        if fact.status != "active":
            continue
        by_category.setdefault(str(fact.category), []).append(
            f"{fact.statement} {fact.source}")
    missing: List[str] = []
    for category, labels in CHIP_PROPERTY_CHECKS.items():
        # The category's own section when there is one, the whole document
        # otherwise: an analyst who organises by property rather than by
        # category is not penalised for the layout.
        section = _section_body(document, f"## {category}")             or _section_body(document, f"### {category}")
        haystack = " ".join(
            [section or document] + by_category.get(category, [])).lower()
        for label, spellings in labels.items():
            if not any(spelling in haystack for spelling in spellings):
                missing.append(f"{category}/{label}")
    if not missing:
        return _check("chip categories address their properties", True,
                      f"{len(CHIP_PROPERTY_CHECKS)} categories, every property "
                      "addressed")
    sources = sorted({CHIP_CATEGORY_SOURCE.get(item.split("/", 1)[0], "")
                      for item in missing} - {""})
    return _check(
        "chip categories address their properties", False,
        f"not addressed: {missing[:6]}"
        + (f" (+{len(missing) - 6} more)" if len(missing) > 6 else "")
        + f"; answer each one from the target material, or record it as an "
          f"Assumption with the method that would verify it -- never pick a "
          f"default silently. The question lists are {', '.join(sources)}")


def _profile_binding_checks(state: ProjectState, ws: Workspace) -> List[dict]:
    """Check cited profile integrity for current-round tasks, regardless of kind.

    Sharing an unchanged profile across compatible passes is valid. This checks
    file integrity, not whether a previous pass consumed the campaign.
    """
    round_tag = optimization_mod.optimization_round_tag(
        max(getattr(state, "optimization_round", 1) or 1, 1))
    bundles = [t for t in state.tasks
               if t.profile_artifact
               and (round_tag in t.tags
                    or not any(x.startswith(optimization_mod.ROUND_TAG_PREFIX)
                               for x in t.tags))]
    if not bundles:
        return []
    stale = []
    for task in bundles:
        current = evidence_mod.file_digest(ws.root, task.profile_artifact)
        if not current or not task.profile_sha256 or current != task.profile_sha256:
            stale.append(task.id)
    return [_check("profile provenance current", not stale,
                   "profile digest matches task provenance" if not stale
                   else f"stale or missing profile digest: {stale}")]


def _review_binding(latest_review, state: ProjectState,
                    current_contract: str) -> tuple:
    """Is the latest architecture review still bound to the declared contract?

    A review approves the contract it read.  Three outcomes, and the middle one
    used to be a silent pass:

    * the digests agree, directly or through the engine's recorded path-only
      remaps -- the review stands;
    * the review carries **no** digest while a contract exists -- it is bound to
      nothing, so it cannot vouch for anything.  Accepting this as a "legacy
      review" let an unbindable verdict stand as an approval (observed: three
      of four recorded reviews in one run carried an empty binding);
    * the digests differ -- record the declaration change. A design defect
      requires separate evidence; declaration changes alone do not prove one.
    """
    if not latest_review:
        return False, "no architecture review recorded"
    if not current_contract:
        # No contract to bind to; the declaration check carries that failure.
        return True, "no contract declared"
    bound = str(latest_review.contract_digest or "")
    if not bound:
        return False, ("the review carries no contract binding while "
                       "ARCHITECTURE_CONSTRAINTS.json exists; re-run the "
                       "architecture review so the verdict is bound to what "
                       "it approved")
    if bound == current_contract:
        return True, current_contract[:12]
    chain = _remap_chain(state, bound, current_contract)
    if chain is not None:
        return True, _chain_detail(chain)
    return False, ("the declared contract changed since the review approved it; "
                   "supplement declaration records if useful; current input "
                   "regression determines correctness (`remap-path` records renames)")


def contract_review_check(state: ProjectState, ws: Workspace) -> dict:
    """Check semantic approval without reviving historical task/milestone gates."""
    latest = next((r for r in reversed(state.reviews) if r.target == "architecture"), None)
    if not (ws.root / architecture_mod.ARTIFACT).is_file():
        missing = bool(latest and latest.contract_digest)
        return _check("current architecture reviewed", not missing,
                      "reviewed architecture contract is missing" if missing else "no architecture contract declared")
    current = architecture_mod.contract_digest(ws.root)
    bound, detail = _review_binding(latest, state, current)
    approved = latest is not None and latest.decision in ("PASS", "ACCEPTED")
    return _check("current architecture reviewed", bool(current) and approved and bound,
                  detail if approved else "independent architecture review is missing or rejected")


def _chain_detail(chain) -> str:
    """How the review stays bound, naming what each engine-made link did.

    Three kinds, and conflating them would be a lie about the guard: a path
    rename commits to nothing, while a promoted pass or cost model term is an
    *addition* to the declaration -- additive, engine-performed, and carrying
    the proposal's own review reference.  All three are evidence only because
    the engine, not an agent, made the edit.
    """
    renames = [link for link in chain
               if str(link.get("kind") or "path-remap") == "path-remap"]
    promotions = [link for link in chain
                  if str(link.get("kind") or "") == "pass-promotion"]
    terms = [link for link in chain
             if str(link.get("kind") or "") == "cost-model-promotion"]
    parts = []
    if renames:
        detail = ", ".join(f"{link.get('from')} -> {link.get('to')}"
                           for link in renames[:3])
        parts.append(f"{len(renames)} recorded path remap(s) ({detail}): the "
                     "declared responsibilities, symbols and properties are "
                     "unchanged")
    if promotions:
        promoted = [str(name) for link in promotions
                    for name in (link.get("passes")
                                 or [link.get("pass") or ""]) if str(name)]
        detail = ", ".join(
            f"{link.get('pass')} (review {link.get('review') or '<none>'})"
            for link in promotions[:3])
        # Count the *passes*, not the links: a batch promotion is one link, and
        # an iteration that read its campaign properly promotes several at once
        # -- reporting that as "1 promotion" would hide the thing the batch
        # exists to make cheap.
        parts.append(f"{len(promoted)} engine-performed pass promotion(s) in "
                     f"{len(promotions)} link(s) ({detail}): additive, and "
                     "each one carries the proposal's review")
    if terms:
        detail = ", ".join(
            f"{link.get('term')} (review {link.get('review') or '<none>'})"
            for link in terms[:3])
        parts.append(f"{len(terms)} engine-performed cost model promotion(s) "
                     f"({detail}): additive, each one calibrated by a property "
                     "whose witness must fail")
    other = len(chain) - len(renames) - len(promotions) - len(terms)
    if other:
        parts.append(f"{other} recorded engine edit(s) of an unknown kind")
    return ("bound through " + "; ".join(parts)) if parts else "bound"


def _remap_chain(state: ProjectState, start: str, end: str):
    """The recorded path-remap links leading from ``start`` to ``end``.

    Each link was written by the engine after *it* performed the substitution,
    so a link is evidence that nothing but a declared path changed.  Returns
    ``None`` when the chain does not connect the two digests, which is the
    normal case for an ordinary contract edit.
    """
    links = [l for l in (state.contract_remaps or []) if isinstance(l, dict)]
    by_before = {}
    for link in links:
        before = str(link.get("before") or "")
        if before:
            by_before.setdefault(before, link)
    path = []
    cursor = start
    while cursor != end:
        link = by_before.get(cursor)
        if link is None or len(path) > len(links):
            return None
        path.append(link)
        cursor = str(link.get("after") or "")
        if not cursor:
            return None
    return path


def _tasks_with_gate(state: ProjectState, gid: str):
    return [t for t in state.tasks if t.gate == gid]


def _all_done(tasks) -> bool:
    return bool(tasks) and all(t.status == "DONE" for t in tasks)


def diagnostic_gate(gid: str, state: ProjectState, ws: Workspace, *,
                  defer_completion: bool = False) -> GateResult:
    checks: List[dict] = []

    if gid == "G1":
        checks.append(_chip_property_check(state, ws))
        checks.append(_check("no blocking unknowns",
                             not [f for f in state.facts
                                  if f.confidence == "UNKNOWN" and f.status == "active"]))
    elif gid == "G2":
        checks.append(_tier_structure_check(state))
        prefix_error = _group_prefix_error(state)
        checks.append(_check("declared support set is a corpus-tier prefix",
                             not prefix_error, prefix_error or "declared scope"))
    elif gid == "G3":
        model = execution_mod.load_model(ws.root)
        model_errors = execution_mod.validate_model(model)
        if model_errors:
            model_detail = "; ".join(model_errors)
        elif model is not None:
            model_detail = execution_mod.model_line(model)
        else:
            model_detail = execution_mod.MODEL_ARTIFACT
        checks.append(_check("execution model artifact",
                             model is not None and not model_errors, model_detail))
        # Target claims must resolve to recorded facts in optional diagnostics.
        if model is not None and not model_errors:
            cited = execution_mod.cited_facts(model)
            active = {f.id for f in state.facts if f.status == "active"}
            resolved = [ref for ref in cited if ref in active]
            checks.append(_check(
                "execution model cites a recorded fact",
                bool(resolved),
                f"cites {', '.join(resolved)}" if resolved else
                ("execution model cites no recorded fact"
                 + (f" (unresolved: {cited})" if cited else
                    "; add evidence naming the facts the worker count, the "
                    "distribution mechanism and the safety condition were read "
                    "from")),
                advisory=True))
        architecture = architecture_mod.load(ws.root)
        declaration_errors = architecture_mod.validate(architecture)
        checks.append(_check("architecture constraints declaration",
                             not declaration_errors,
                             "; ".join(declaration_errors)
                             if declaration_errors else "contract declaration verified"))
        contract_errors = _task_contract_errors(state, ws)
        checks.append(_check("task acceptance is verifiable", not contract_errors,
                             "; ".join(contract_errors[:3])
                             if contract_errors else "every declared artifact exists or is owned"))
        # Check declared criteria, leaving their quality to independent review.
        empty = _unverifiable_tasks(state)
        checks.append(_check("execution tasks declare acceptance and tests",
                             not empty, "; ".join(empty[:3]) if empty
                             else "every execution task declares both"))
    elif gid == "G5":
        architecture = architecture_mod.load(ws.root)
        if architecture is not None and not architecture_mod.validate(architecture):
            structural = architecture_mod.check(ws.root, architecture)
            checks.append(_check("architecture implementation structure",
                                 bool(structural["ok"]),
                                 "; ".join(structural["errors"])
                                 if structural["errors"] else "declared paths verified"))
            if structural.get("warnings"):
                checks.append(_check("architecture advisories", False,
                                     "; ".join(structural["warnings"][:3]),
                                     advisory=True))
            # The declared tests must actually run.  Static checks (a path exists,
            # a symbol appears in a file) cannot tell a real CFG or allocator from
            # a declared name, and a test file that asserts nothing cannot be
            # distinguished from one that does — only executing it can.
            ver_status = architecture_mod.verification_status(ws.root, architecture)
            summary = ver_status["summary"]
            errors = ver_status["errors"]
            checks.append(_check(
                "declared verification executed", not errors,
                "; ".join(errors[:6]) if errors else
                f"{summary.get('required', 0)} declared test command(s) passed"))
            # Maturity is advisory: never blocking, always recorded (and surfaced
            # to the plan review, the audit input and the optimization phase).
            findings = ver_status["advisory"]
            checks.append(_check(
                "behavioural properties (advisory)",
                not findings,
                "; ".join(findings[:6]) if findings
                else f"{summary.get('behaviour_declared', 0)} declared property "
                     f"check(s) hold",
                advisory=True))
        checks.extend(_spec_coverage_check(state, ws))
        checks.extend(_spec_fuzz_checks(state, ws))
        checks.extend(_depth_due_checks("G5", ws))
    elif gid == "G8":
        # Optional project-requested attribution, never a new correctness gate.
        if (ws.root / "RESOURCE_EVIDENCE.json").is_file():
            from .resource_evidence import inspect as inspect_resources
            resource_result = inspect_resources(ws.root, "RESOURCE_EVIDENCE.json")
            checks.append(_check("resource placement and instruction evidence",
                                 resource_result["ok"],
                                 "; ".join(resource_result["errors"]) or
                                 "artifact, placement and instruction witnesses agree"))
        checks.extend(_heldout_checks(state, ws))
        checks.extend(_heldout_perf_observation(state))
        architecture = architecture_mod.load(ws.root)
        if architecture is not None and not architecture_mod.validate(architecture):
            required_checks = [str(item.get("name")) for item in
                               (architecture.get("validation_checks") or [])
                               if isinstance(item, dict)]
            missing = [name for name in required_checks if name not in state.validation]
            checks.append(_check("declared architecture checks recorded",
                                 not missing,
                                 f"missing validation entries: {missing}" if missing
                                 else ", ".join(required_checks)))
        evidence = execution_mod.load_evidence(ws.root)
        ev_errors = execution_mod.validate_evidence(evidence)
        if ev_errors:
            ev_detail = "; ".join(ev_errors)
        elif evidence is not None:
            ev_detail = execution_mod.outcome_line(evidence)
        else:
            ev_detail = execution_mod.EVIDENCE_ARTIFACT
        checks.append(_check("parallel evidence artifact",
                             evidence is not None and not ev_errors, ev_detail))
        if evidence is not None and not ev_errors:
            outcome = execution_mod.evaluate_evidence(evidence)
            status = evidence_mod.check_status(
                ws.root, evidence.get("correctness_checks"))
            checks.append(_check("parallel correctness preserved",
                                 bool(outcome["checks_ok"]) and bool(status["ok"]),
                                 evidence_mod.status_line(status)))
            checks.append(_currency_check("parallel evidence current", evidence,
                                          state))
            model = execution_mod.load_model(ws.root)
            model_unit = str((model or {}).get("work_unit") or "").strip()
            measured_unit = str(evidence.get("work_unit") or "").strip()
            checks.append(_check(
                "work unit matches the execution model",
                bool(measured_unit) and (not model_unit or measured_unit == model_unit),
                f"evidence={measured_unit!r} model={model_unit!r}"))
            checks.append(_check(
                "parallelism is in the generated code",
                bool(outcome["generated_code"]) and bool(outcome["distribution_recorded"]),
                f"scope={evidence.get('parallelism_scope')!r}, "
                f"worker_evidence={'present' if outcome['distribution_recorded'] else 'missing'}"
                " — a driver fanning independent cases over processes measures the "
                "driver, not the compiler"))
            checks.append(_check("multiple workers observed", bool(outcome["multi_worker_observed"]),
                                 f"observed_workers={evidence.get('observed_workers')} "
                                 f"worker_counts={evidence.get('worker_counts')}"))
            checks.append(_check("parallel speedup met", bool(outcome["scaling_ok"]),
                                 f"speedup={outcome['speedup']:.2f} "
                                 f"required={outcome['required_speedup']}"))
        if not defer_completion:
            completion = audit_mod.evaluate_completion_report(ws.root,
                                                              state.optimization_round)
            checks.append(_check("completion audit passed", bool(completion["ok"]),
                                 str(completion["detail"])))
    elif gid == "G9":
        checks.extend(_profile_binding_checks(state, ws))
        metrics = optimization_mod.load_metrics(ws.root)
        errors = optimization_mod.validate_metrics(metrics)
        if isinstance(metrics, dict):
            # Only once a round was measured: an advisory that is always present
            # (including before any optimization) is one readers learn to ignore.
            profile = metrics.get("profile")
            if profile is not None:
                ok, detail = _profile_check(ws.root, profile)
                checks.append(_check("profile evidence is verifiable", ok, detail))
            else:
                checks.append(_check(
                    "profile evidence recorded", False,
                    "no profile artifact for the round: a plan that asserts profiler "
                    "counters without recording the profile is unverifiable",
                    advisory=True))
        workload = (metrics or {}).get("workload") if isinstance(metrics, dict) else None
        if workload is not None:
            errors_workload = _workload_evidence_errors(workload, ws)
            checks.append(_check("workload report is verifiable", not errors_workload,
                                 "; ".join(errors_workload) or "report unchanged"))
        comparability = _workload_round_comparability(state, ws, workload)
        checks.append(_check("workload comparable with the previous round",
                             not comparability,
                             comparability or "same measured shapes as the "
                             "previous round", advisory=True))
        if metrics is not None and not errors:
            outcome = optimization_mod.evaluate_metrics(metrics)
            status = evidence_mod.check_status(ws.root, metrics.get("checks"))
            checks.append(_check("correctness preserved",
                                 bool(outcome["checks_ok"]) and bool(status["ok"]),
                                 evidence_mod.status_line(status)))
            checks.append(_currency_check("optimization evidence current", metrics,
                                          state))
            objective = objective_mod.load_objective(ws.root)
            if objective is not None:
                binding = objective_mod.binding_error(ws.root, objective, metrics)
                checks.append(_check("objective bound to the measurement",
                                     not binding,
                                     binding or "the measurement records the "
                                     "objective it was taken under"))

    # This expensive surface is explicitly requested diagnostic output only.
    # It cannot add conditions to the core verdict or generate tasks.
    for check in checks:
        check["advisory"] = True
    core = evaluate_gate(gid, state, ws).checks
    core_names = {c["name"] for c in core}
    checks = [c for c in checks if c["name"] not in core_names] + core
    return GateResult(gid, checks)


def _depth_due_checks(gid: str, ws: Workspace) -> List[dict]:
    """Diagnostic view: the levels due at ``gid`` and whether they are reached."""
    from . import depth
    data = architecture_mod.load(ws.root)
    if not depth.component_items(data):
        return []
    rows = depth.ladder_status(ws.root, data)["due"].get(gid) or []
    failing = [r for r in rows if not r["ok"]]
    return [_check(f"depth levels due at {gid} reached", not failing,
                   "; ".join(f"{r['component']} L{r['level']}: {r['detail']}" for r in failing[:3])
                   if failing else f"{len(rows)} level(s)")] if rows else []


def _depth_plan_checks(state: ProjectState, ws: Workspace) -> List[dict]:
    """G3: the depth ladder is declared (when required) and every due level has a task."""
    from . import depth
    data = architecture_mod.load(ws.root)
    if depth.policy(state) != "required" and not depth.component_items(data):
        return []
    checks = []
    if depth.policy(state) == "required":
        missing = depth.requirement_errors(data)
        checks.append(_check("depth ladder declared (ten components, each to L3)", not missing,
                             "; ".join(missing[:4]) if missing else "declared"))
    plan = depth.plan_errors(state, data)
    checks.append(_check("every due depth level is landed by one bounded task", not plan,
                         "; ".join(plan[:4]) if plan else "owned"))
    return checks


def depth_closure_check(state: ProjectState, ws: Workspace) -> List[dict]:
    """Closure: every declared level due by G8 is reached (L3 included)."""
    from . import depth
    data = architecture_mod.load(ws.root)
    if not depth.component_items(data):
        if depth.policy(state) == "required":
            return [_check("depth ladder reached", False, "no depth ladder is declared")]
        return []
    ladder = depth.ladder_status(ws.root, data)
    rows = depth.due_by(ladder, "G8")
    failing = [r for r in rows if not r["ok"]]
    return [_check("declared depth levels reached", not failing,
                   "; ".join(f"{r['component']} L{r['level']}: {r['detail']}" for r in failing[:3])
                   if failing else f"{len(rows)} level(s) reached")]


def _with_depth(result: GateResult, state: ProjectState, ws: Workspace) -> GateResult:
    extra = depth_closure_check(state, ws)
    return GateResult(result.gid, list(result.checks) + extra) if extra else result


def evaluate_gate(gid: str, state: ProjectState, ws: Workspace, *,
                  correctness: Optional[GateResult] = None) -> GateResult:
    """Only input readiness, review and current execution/measurement govern work."""
    if gid == "G8":
        return _with_depth(correctness_result(state, ws), state, ws)
    if gid == "G9":
        from . import regression
        metrics = optimization_mod.load_metrics(ws.root)
        errors = optimization_mod.validate_metrics(metrics)
        checks = [_check("optimization metrics artifact", metrics is not None and not errors,
                         "; ".join(errors) if errors else optimization_mod.outcome_line(metrics))]
        if metrics is not None and not errors:
            outcome = optimization_mod.evaluate_metrics(metrics)
            checks.append(_check("measured goal met", bool(outcome["improved"]),
                                 optimization_mod.outcome_line(metrics)))
            checks.append(_check("measurement checks passed", bool(outcome["checks_ok"]),
                                 "all reported measurement correctness checks must pass"))
            workload = metrics.get("workload") or {}
            reference = workload.get("evidence", "") if isinstance(workload, dict) else ""
            sha = evidence_mod.file_digest(ws.root, reference)
            checks.append(_check("measurement evidence current",
                                 bool(sha) and sha == workload.get("sha256"), reference))
            try:
                current = regression.program_identity(ws.root)
            except (ValueError, OSError):
                current = ""
            checks.append(_check("measured compiler is current",
                                 bool(current) and current == metrics.get("program_identity"),
                                 "measure the current program; legacy measurements need verification"))
        checks.append(contract_review_check(state, ws))
        checks.extend((correctness or correctness_result(state, ws)).checks)
        return GateResult(gid, checks)
    if gid == "G3":
        from . import plan_check
        reviews = [r for r in state.reviews if r.target == "architecture"]
        latest = reviews[-1] if reviews else None
        approved = latest.decision in ("PASS", "ACCEPTED") if latest else state.gates.get(gid) == "PASS"
        errors = plan_check.check(state)["errors"]
        checks = [_check("architecture reviewed", bool(latest) or approved),
                  _check("latest review passed", approved),
                  _check("plan is structurally executable", not errors, "; ".join(errors))]
        if latest and architecture_mod.contract_digest(ws.root):
            valid, detail = _review_binding(latest, state, architecture_mod.contract_digest(ws.root))
            checks.append(_check("architecture review matches the declared contract", valid, detail))
        checks.extend(_depth_plan_checks(state, ws))
        return GateResult(gid, checks)
    if gid not in {item["id"] for item in GATE_SPECS}:
        return GateResult(gid, [_check("known gate", False, gid)])
    if state.gates.get(gid) == "PASS":
        return GateResult(gid, [_check("historical milestone", True)])
    if gid == "G0":
        checks = [_check("inputs recorded", bool(state.inputs.get("chip")) and bool(state.inputs.get("ops")))]
    elif gid == "G1":
        checks = [_check("facts present", bool(state.facts)),
                  _check("all facts sourced", all(f.source for f in state.facts))]
    elif gid == "G2":
        checks = [_check("workload recorded", bool(state.workload))]
    else:
        tasks = ([t for t in state.tasks if "vertical-slice" in t.tags] if gid == "G4"
                 else _tasks_with_gate(state, gid))
        checks = [_check("development milestone", _all_done(tasks),
                         "historical progress only; current regression determines completion")]
    return GateResult(gid, checks)


def evaluate_all(state: ProjectState, ws: Workspace) -> Dict[str, GateResult]:
    correctness = correctness_result(state, ws)
    closure = _with_depth(correctness, state, ws)
    return {spec["id"]: (closure if spec["id"] == "G8" else
                         evaluate_gate(spec["id"], state, ws,
                                       correctness=correctness))
            for spec in GATE_SPECS}


def refresh(state: ProjectState, ws: Workspace) -> Dict[str, str]:
    """Keep achieved milestones; recompute current regression gates."""
    for spec in GATE_SPECS:
        gid = spec["id"]
        if gid not in (*CLOSURE_GATES, "G3") and state.gates.get(gid) == "PASS":
            continue
        state.gates[gid] = evaluate_gate(gid, state, ws).status
    return {spec["id"]: state.gates[spec["id"]] for spec in GATE_SPECS}


#: Which gate must be PASS before a *single-exit* phase may complete.
#: Multi-exit phases use ``TRANSITION_GATES`` instead so the failure direction
#: stays legal: leaving ``PLAN_REVIEW`` back to ``PLANNING`` must not require
#: G3, but entering implementation from it must.
PHASE_GATE = {
    "ENVIRONMENT_ANALYSIS": "G0",
    "CHIP_ANALYSIS": "G1",
    "WORKLOAD_ANALYSIS": "G2",
}

#: Gate required for one specific transition.  The optimization phase uses a
#: transition guard rather than a phase gate so that a failed transformation
#: can still leave ``OPTIMIZATION`` for ``DEBUGGING``: only the transition to
#: final validation requires G9.
#: Correctness gates are exit guards too.  A run may debug/replan while these
#: are red, but it cannot enter optimization and measure a
#: compiler without a current full execution-and-comparison result.
TRANSITION_GATES = {
    # Entering implementation means writing code against the plan, so the plan
    # must be reviewed *from every phase that can enter it*.  A guard only on
    # the PLAN_REVIEW edge let `BLOCKED -> IMPLEMENTATION` (and the DEBUGGING /
    # INTEGRATION returns) resume coding with G3 red -- after a replan had
    # invalidated the review, or when the run had never been reviewed at all.
    ("PLAN_REVIEW", "IMPLEMENTATION"): ("G3",),
    ("BLOCKED", "IMPLEMENTATION"): ("G3",),
    ("DEBUGGING", "IMPLEMENTATION"): ("G3",),
    ("INTEGRATION", "IMPLEMENTATION"): ("G3",),
    ("IMPLEMENTATION", "INTEGRATION"): (),
    ("DEBUGGING", "INTEGRATION"): (),
    ("INTEGRATION", "OPTIMIZATION"): ("G8",),
    ("DEBUGGING", "OPTIMIZATION"): ("G8",),
    ("BLOCKED", "INTEGRATION"): (),
    ("BLOCKED", "OPTIMIZATION"): ("G8",),
    ("DONE", "OPTIMIZATION"): ("G8",),
    ("OPTIMIZATION", "FINAL_VALIDATION"): ("G9",),
    ("FINAL_VALIDATION", "DONE"): ("G8",),
}
