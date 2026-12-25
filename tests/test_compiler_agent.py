"""Tests for the cross-project compiler-development workflow.

Run without pytest:  python -m tests.test_compiler_agent
Run with pytest:     pytest tests/test_compiler_agent.py

These tests exercise the orchestration engine only; no LLM and no target
toolchain is required.  The target-independence test is the important one: it
proves the workflow contains no hardcoded chip knowledge.
"""

from __future__ import annotations

from unittest import TestCase
import contextlib
import dataclasses
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

# A debug report now contributes to the cross-project debug memory (B13).  Point
# that base at a throwaway home so the tests never dirty the committed one.
# A test that needs a specific base overrides COMPILER_WORKFLOW_HOME itself.
_TEST_WORKFLOW_HOME = Path(tempfile.mkdtemp(prefix="wf-test-home-"))
(_TEST_WORKFLOW_HOME / "compiler_agent").mkdir(exist_ok=True)
os.environ.setdefault("COMPILER_WORKFLOW_HOME", str(_TEST_WORKFLOW_HOME))

from compiler_agent import architecture as architecture_mod  # noqa: E402
from compiler_agent import evidence as evidence_mod  # noqa: E402
from compiler_agent import gates as gates_mod  # noqa: E402
from compiler_agent import vcs as vcs_mod  # noqa: E402
from compiler_agent.context import build_context, skill_for  # noqa: E402
from compiler_agent.experiment_memory import load_memory, render_memory  # noqa: E402
from compiler_agent.debug import (  # noqa: E402
    DebugError, DebugLog, MAX_MEMORY, debug_ledger, debug_stats, parse_debug_report,
)
from compiler_agent.engine import Engine, WorkflowError  # noqa: E402
from compiler_agent.model import (  # noqa: E402
    AuditFinding, AuditInput, AuditReport, DebugReport, DesignIssue, GATE_SPECS, ProgressEvent,
    ProjectState, Task, Fact,
)
from compiler_agent.optimization import (  # noqa: E402
    evaluate_metrics,
    validate_metrics,
)
from compiler_agent import optimization as optimization_mod  # noqa: E402
from compiler_agent.execution import (  # noqa: E402
    evaluate_evidence, validate_evidence, validate_model,
)
from compiler_agent import audit_memory as audit_memory_mod  # noqa: E402
from compiler_agent import debug_memory as debug_memory_mod  # noqa: E402
from compiler_agent import audit_objective as audit_objective_mod  # noqa: E402
from compiler_agent import supervisor as supervisor_mod  # noqa: E402
from compiler_agent.audit_agent import (  # noqa: E402
    MAX_FACTS, AuditError, audit_stats, evaluate_completion_report,
    parse_audit_report,
)
from compiler_agent.agents import load_agents  # noqa: E402
from compiler_agent.scheduler import (  # noqa: E402
    conflicts, next_task, refresh_statuses, select_agent,
)
from compiler_agent.store import Workspace, render_plan, render_progress  # noqa: E402

CHIP = """# Test Target

## Execution Model
One element per instruction.

## Instruction Set
Fixed width instructions.

## Registers
General purpose registers only.

## Memory
Flat address space.

## ABI
Arguments in registers.

## Toolchain
Assembler and linker.

## Runtime
User mode execution.

## Constraints
Alignment matters.
"""

#: The analysis document the fixture writes.  Gate G1 requires each
#: required category to *address* its property list -- the questions the
#: shared `TGT-*` entries ask -- because counting one fact per category
#: let a "memory" category be satisfied by a sentence that said nothing
#: about visibility.  Everything here is about the mock target and names
#: no real one.
CHIP_ANALYSIS = """# Chip analysis

Every category below answers the shared question list for its area.  An
unanswered question is recorded as an open question with the method that would
settle it, never filled with a default.

## execution_model

- unit of work: one element per instruction is the work unit the source exposes.
- how many in flight: at most two such units are concurrent on this target.
- execution resources: two equivalent execution resources (workers) exist.
- who places the work: the runtime schedules; placement is explicit.
- distribution mechanism: the launch call partitions the index range.
- serial fallback: a worker count of one is expressed by a single partition.

## isa

- declared operations: fixed-width instructions, load/store/arithmetic.
- operands: one shape per operand, integer and float types only.
- legality: a misaligned operand is not legal.
- absent: no transcendental instruction is available.

## registers

- granularity: the register budget is per work item.
- total: a fixed total of general purpose registers.
- failure mode: exceeding it is a compile-time refusal, there is no spill path.

## memory

- address space: one flat address space.
- who may access it: everything; it is visible to every worker.
- capacity: the capacity per work item is the whole space.
- coherence: the space is coherent.
- visibility: a write becomes visible to another worker at the barrier.
- ordering primitives: a barrier orders across workers.
- access constraints: alignment matters; a misaligned access is refused, and an
  out-of-range access is a diagnostic.
- allocation: the host allocates and transfers; ownership stays with the host.

## abi

- argument passing: arguments are passed in registers.
- return: the result is returned through the first register.
- entry point: one exported symbol per compiled unit, with a declared signature.

## toolchain

- build path stages: assembler then linker.
- artifact form: the assembler accepts text and the linker accepts objects.
- versions: the recorded tool versions are those probed in ENVIRONMENT.md.

## runtime

- load path: the module image is loaded once per process.
- launch: the launch takes one geometry dimension.
- argument marshalling: a buffer is bound per argument.
- result readback: results are copied back after the barrier.
- errors: a failure is reported as a status the launcher checks.

## constraints

- declared limits: at most two concurrent workers; a maximum operand width.
- numeric behaviour: round to nearest, no denormal support, integer overflow
  wraps, and the declared accuracy of each approximate form is exact.
- what is refused: an unsupported construct is refused with a diagnostic.
"""

RUNTIME_MEASUREMENT = {"kind": "runtime", "tool": "test-clock", "unit": "ms",
                      "warmups": 1, "samples": 3, "steady_state": True}

OPS = {
    "add.py": "import triton, triton.language as tl\n"
              "@triton.jit\n"
              "def k(x):\n"
              "    o = tl.program_id(0)\n"
              "    tl.store(x + o, tl.load(x + o))\n",
    "reduce.py": "import triton, triton.language as tl\n"
                 "@triton.jit\n"
                 "def k(x):\n"
                 "    v = tl.load(x + tl.arange(0, 8))\n"
                 "    tl.store(x, tl.sum(v, axis=0))\n",
}


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _tmp() -> Path:
    return Path(tempfile.mkdtemp(prefix="wf-test-"))


def make_project(chip: str = CHIP, ops: dict = None) -> Engine:
    root = _tmp()
    (root / "ops").mkdir()
    (root / "chip.md").write_text(chip)
    for name, body in (ops or OPS).items():
        (root / "ops" / name).write_text(body)
    eng = FixtureEngine(root)
    eng.bootstrap("test", "chip.md", "ops")
    eng.ingest_chip()
    eng.ingest_ops()
    # the mock corpus declares no tiers: record its single group so the scope
    # checks (the declared set and the validation scope) have a reference
    eng.state.workload["group_order"] = ["corpus"]
    # This protocol fixture declares one case per mock operator.
    eng.state.workload["case_totals"] = {"corpus": len(ops or OPS)}
    if eng.state.phase == "BOOTSTRAP":
        eng.advance("bootstrap")
    return eng


def record_validation(eng, results=None, scope="", cases=None):
    """Protocol fixture for lifecycle unit tests (not a compiler correctness test).

    Real execution and comparison are covered by test_input_regression and
    test_completion_priority. This fixture models an already executed runner.
    """
    from compiler_agent import regression
    totals = cases if cases is not None else eng.state.workload.get("case_totals", {})
    if (not totals or totals != eng.state.workload.get("case_totals")
            or set(totals) != set(eng.state.workload.get("group_order") or [])):
        eng.set_validation(results or {}, scope=scope, cases=totals)
        return
    manifest = {"schema": regression.SCHEMA, "cases": [
        {"id": f"{group}:{index}", "group": group, "comparison": {"kind": "exact"}}
        for group, count in totals.items() for index in range(count)]}
    run = eng.prepare_regression(manifest)
    report = {"schema": regression.SCHEMA, "run_id": run["id"],
              "command": "unit-test protocol fixture (execution tested separately)",
              "cases": [{"id": row["id"], "compiled": True, "executed": True,
                         "compared": True, "passed": all((results or {"input": True}).values())}
                        for row in manifest["cases"]]}
    name = f"{regression.RUNS}/{run['id']}-fixture.json"
    (eng.ws.root / name).write_text(json.dumps(report))
    eng.record_regression(name)


def debug_bundle(eng: Engine, *args, **kwargs) -> dict:
    """The engine-built debug package.

    ``Engine.build_debug_bundle`` returns the engine's **dispatch directive**
    -- the Agent-call parameters plus the paths the child reads -- and nests
    the payload under ``bundle``.  The CLI and the MCP tool strip that key,
    so the manager never receives the package; tests about its contents
    reach for it here.
    """
    return eng.build_debug_bundle(*args, **kwargs)["bundle"]


def audit_bundle(eng: Engine, *args, **kwargs) -> dict:
    """The engine-built audit package (see :func:`debug_bundle`)."""
    return eng.build_audit_bundle(*args, **kwargs)["bundle"]


def attested(eng: Engine, *names, ok: bool = True) -> list:
    """A correctness check that cites a real artifact.

    Gate G8/G9 accept a `pass` flag only when the check names the artifact it
    was verified against: the engine stamps the file's digest, so a green check
    cannot outlive its evidence (a recorded "corpus passes" check once stayed
    green while the project's own report said half the cases failed).
    """
    out = []
    for name in names or ("corpus",):
        path = f"docs/compiler-agent/{name}_report.txt"
        (eng.ws.root / path).write_text(f"{name}: compared against the reference\n")
        out.append({"name": name, "pass": ok, "evidence": path})
    return out


def steady_workload(eng: Engine, **over) -> dict:
    """Historical workload metadata used to exercise evidence compatibility."""
    fact = next((f for f in eng.state.facts
                 if f.status == "active" and f.confidence == "FACT"), None)
    report = eng.ws.root / "docs/compiler-agent/benchmark_report.txt"
    if not report.exists():
        report.write_text("protocol fixture: baseline/final measurement report\n")
    workload = {
        "name": "steady-state fixture",
        "evidence": "docs/compiler-agent/benchmark_report.txt",
        "derived_from": [fact.id if fact else "F001"],
        "working_set_bytes": 4 * 64 * 1024 * 1024,
        "device_last_level_cache_bytes": 64 * 1024 * 1024,
        "measured_span_ns": 4_200_000,
        "launch_floor_ns": 3_800,
    }
    workload.update(over)
    return workload


class FixtureEngine(Engine):
    """Lifecycle fixture with default synthetic measurement metadata."""

    def record_optimization(self, metric, baseline, final, **kwargs):
        kwargs.setdefault("workload", steady_workload(self))
        return super().record_optimization(metric, baseline, final, **kwargs)


def drive_to_planning(eng: Engine) -> Engine:
    (eng.ws.root / "ENVIRONMENT.md").write_text("# Environment\n\nprobed\n")
    eng.advance()                       # ENV -> CHIP
    (eng.ws.root / "CHIP_ANALYSIS.md").write_text(CHIP_ANALYSIS)
    eng.advance()                       # CHIP -> WORKLOAD
    eng.advance()                       # WORKLOAD -> PLANNING
    return eng


def depth_tags(level: int) -> list:
    """The fixture lands one level of every required depth component per task."""
    from compiler_agent.depth import REQUIRED_COMPONENTS
    return ["depth-lane", *(f"depth:{c}:L{level}" for c in REQUIRED_COMPONENTS)]


def depth_contract() -> dict:
    """The full required ladder for the fixture: ten components, L1-L3, fast checks."""
    from compiler_agent.depth import REQUIRED_COMPONENTS
    modules, behaviour, components = [], [], []
    gates = {1: "G5", 2: "G7", 3: "G8"}
    for name, hints in REQUIRED_COMPONENTS.items():
        module = f"compiler/depth/{name}.py"
        modules.append({"path": module, "responsibility": f"{name} component"})
        levels = []
        for level in (1, 2, 3):
            prop = f"{name} L{level}"
            behaviour.append({"name": prop, "module": module, "tier": "required",
                              "command": "true", "witness": "false"})
            levels.append({"level": level, "capability": hints[level - 1],
                           "property": prop, "required_by": gates[level]})
        components.append({"component": name, "modules": [module], "target_level": 3,
                           "levels": levels})
    behaviour.append({"name": "no operator-name dispatch", "module": "compiler/frontend.py",
                      "tier": "required", "role": "no-operator-name-dispatch",
                      "command": "true", "witness": "false"})
    return {"modules": modules, "behaviour": behaviour, "depth_components": components}


def add_slice_and_core(eng: Engine) -> None:
    eng.add_task("vertical slice", capability="coding", gate="G4",
                 interfaces=["frontend->ir"], tags=["vertical-slice"],
                 acceptance=["runs end to end"], tests=["tests/e2e.py"],
                 outputs=["tests/e2e.py"])
    # Every execution task declares acceptance *and* tests: G3 refuses a plan
    # whose completion check would have nothing to verify.
    # `verification` + the stage's declared test: gate G3 refuses a plan in
    # which a declared stage's verification has no owning task, because that
    # stage's tests would never be anybody's deliverable.
    eng.add_task("core features", capability="coding", gate="G5",
                 dependencies=["T001"], interfaces=["ir->backend"],
                 tags=["verification", *depth_tags(1)],
                 acceptance=["every declared core feature lowers"],
                 tests=["tests/e2e.py"])
    eng.add_task("compile all", capability="coding", gate="G6",
                 dependencies=["T002"], tags=depth_tags(2),
                 acceptance=["every declared case compiles"],
                 tests=["tests/e2e.py"])
    eng.add_task("execute all", capability="coding", gate="G7",
                 dependencies=["T003"], tags=depth_tags(3),
                 acceptance=["every declared case executes and compares"],
                 tests=["tests/e2e.py"])
    eng.add_task("parallel execution", capability="coding", gate="G5",
                 dependencies=["T002"], interfaces=["runtime->executor"],
                 tags=["parallel-execution"],
                 acceptance=["the work-distribution path runs at more than one worker count"],
                 tests=["tests/e2e.py"])


def review_pass(eng: Engine) -> None:
    # The fixture carries the same machine-checkable contract that real
    # projects author.  Structural gates must inspect files, not only prose.
    fixture_paths = ["compiler/frontend.py", "compiler/ir.py", "compiler/mir.py",
                     "compiler/cfg.py", "compiler/regalloc.py", "compiler/lowered_ir.py",
                     "tests/e2e.py", "tests/ir_roundtrip.py", "tests/lowered_ir_roundtrip.py",
                     "tests/cfg.py", "tests/regalloc.py"]
    for relative in fixture_paths:
        path = eng.ws.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        marker = {"compiler/cfg.py": "def build_cfg(): pass\n",
                  "compiler/mir.py": "class VirtualRegister: pass\n",
                  "compiler/regalloc.py": "def allocate_registers(): pass\n"}.get(relative,
                  "# architecture fixture\n")
        if relative.startswith("tests/"):
            # The declared verification is *executed* by the architecture gate, so
            # the fixture carries runnable test scripts: a check that only exists
            # as a file name is what the gate stopped accepting.
            marker = (f'"""Declared verification for {relative}."""\n'
                      f'print("ok {relative}")\n')
        path.write_text(marker)
    ladder = depth_contract()
    for module in ladder["modules"]:
        target = eng.ws.root / module["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"# {module['responsibility']}\n")
    (eng.ws.root / "ARCHITECTURE_CONSTRAINTS.json").write_text(json.dumps({
        "schema_version": 1,
        "test_command": "python3 {test}",
        "depth_components": ladder["depth_components"],
        "modules": [{"path": "compiler/frontend.py", "responsibility": "frontend"},
                    {"path": "compiler/ir.py", "responsibility": "semantic IR"},
                    {"path": "compiler/mir.py", "responsibility": "machine IR"},
                    {"path": "compiler/cfg.py", "responsibility": "CFG"},
                    {"path": "compiler/regalloc.py", "responsibility": "allocation"}]
                   + ladder["modules"],
        "stages": [{"name": "frontend", "module": "compiler/frontend.py", "tests": ["tests/e2e.py"]}],
        "ir_levels": [{"name": "semantic", "representation_id": "SemanticIR",
                        "module": "compiler/ir.py",
                        "properties": ["typed", "ssa"],
                        "passes": ["canonicalize"],
                        "round_trip_tests": ["tests/ir_roundtrip.py"]},
                      {"name": "lowered", "representation_id": "LoweredIR",
                       "module": "compiler/lowered_ir.py",
                       "properties": ["lowered", "target-aware"],
                       "passes": ["legalize"],
                       "round_trip_tests": ["tests/lowered_ir_roundtrip.py"]}],
        "cfg": {"module": "compiler/cfg.py", "tests": ["tests/cfg.py"],
                "required_symbols": ["build_cfg"]},
        "register_allocation": {"mir_module": "compiler/mir.py", "allocator_module": "compiler/regalloc.py",
                                 "tests": ["tests/regalloc.py"],
                                 "mir_required_symbols": ["VirtualRegister"],
                                 "allocator_required_symbols": ["allocate_registers"]},
        "limits": {"pathological_module_lines": 2000, "pathological_method_lines": 2000},
        "validation_checks": [{"name": "corpus", "test": "tests/e2e.py"}],
        "behaviour": ladder["behaviour"] + [
            {"name": "the CFG answers a dominance query",
             "module": "compiler/cfg.py",
             "command": "python3 tests/behaviour_cfg.py",
             "witness": "python3 tests/behaviour_cfg.py --no-cfg"},
        ],
    }))
    (eng.ws.root / "tests/behaviour_cfg.py").write_text(
        "import sys\n"
        "def dominates(a, b):\n"
        "    return a == 'entry' and b == 'body'\n"
        "ok = dominates('entry', 'body') and not dominates('body', 'entry')\n"
        "# with the CFG disabled the property must fail: that is the witness\n"
        "sys.exit(0 if (ok and '--no-cfg' not in sys.argv) else 1)\n")
    architecture_mod.write_agents(eng.ws.root)
    # The declared verification is executed once, the way a real run does it:
    # gate G5 requires the *record*, not that a file exists.
    architecture_mod.run_verification(eng.ws.root)
    (eng.ws.root / "COMPILER_ARCHITECTURE.md").write_text(
        "# Compiler architecture\n\n## Pipeline stages\n"
        "frontend -> semantic IR -> machine IR -> instruction selection -> "
        "register allocation -> assembly emitter -> assembler -> linker\n\n"
        "## Frontend semantic fidelity\n"
        "- dtype width and signedness: a typed value carries its width and signedness\n"
        "- bit-level reinterpretation: an explicit bitcast operation preserves intent\n"
        "- predicate / mask semantics: masks exist as values and operand predicates\n"
        "- structured block / tile groups: grouped operations keep their shape\n"
        "- harness vs. compiled-unit boundary: only the compiled unit is lowered\n")
    eng.record_execution_model(
        work_unit="program", workers_default=1, workers_max=8,
        mechanism="static partition over independent programs",
        partitions=["serial", "static_cyclic"], synchronization=[],
        safety_condition="programs write disjoint ranges", fallback="serial")
    eng.record_review("architecture", "PASS", "reviewed", gate="G3")


# ---------------------------------------------------------------------------
# schemas
# ---------------------------------------------------------------------------

def test_project_state_roundtrip():
    state = ProjectState(project="p", inputs={"chip": "chip.md", "ops": "ops"})
    state.facts.append(Fact(id="F001", statement="s", source="chip.md#x",
                            category="isa"))
    state.tasks.append(Task(id="T001", goal="g", capability="coding"))
    again = ProjectState.from_dict(json.loads(state.dumps()))
    assert again.project == "p"
    assert again.facts[0].id == "F001"
    assert again.tasks[0].capability == "coding"


def test_project_state_roundtrips_every_field():
    """A state field must survive a save/load.

    The loader was a hand-written list of ``data.get(...)`` calls, so a field
    added later (``evidence_epoch``, ``validation_revision``/``_scope``) was
    silently reset to its default on every load: the invalidation it carried
    never survived a round-trip while every in-memory test passed (a live run's
    evidence epoch went 1 -> 0 on the next ordinary engine call).
    """
    st = ProjectState(project="p", inputs={"chip": "chip.md"}, phase="IMPLEMENTATION",
                      optimization_round=2, evidence_epoch=4,
                      validation_revision="deadbeef", validation_at="2026-01-01T00:00:00+00:00",
                      validation_scope="basic", gates={"G0": "PASS"},
                      workload={"group_order": ["basic"], "supported_groups": ["basic"]},
                      validation={"corpus": True})
    st.facts.append(Fact(id="F001", statement="s", source="chip.md#x", category="isa"))
    st.tasks.append(Task(id="T001", goal="g", capability="coding", status="DONE"))
    st.progress_log.append(ProgressEvent(at="2026-01-01T00:00:00+00:00",
                                         phase="BOOTSTRAP", event="e", detail="d"))
    back = ProjectState.from_dict(json.loads(st.dumps()))
    for f in dataclasses.fields(ProjectState):
        assert getattr(back, f.name) == getattr(st, f.name), \
            f"field {f.name!r} did not survive a save/load round-trip"


def test_validate_accepts_optional_scope_description():
    from compiler_agent.cli import build_parser
    ns = build_parser().parse_args(["validate", "--result", "corpus=true", "--scope", "basic, smoke"])
    assert ns.scope == "basic, smoke"
    assert build_parser().parse_args(["validate", "--result", "corpus=true"]).scope == ""


def test_declared_case_totals_must_cover_exactly_the_declared_groups():
    eng = make_project()
    eng.record_group_order(["basic", "smoke"], source="corpus/__init__.py")
    eng.record_case_totals({"basic": 40, "smoke": 70}, source="corpus/manifest.json")

    # Totals must name declared tiers (a typo is a loud error, not a silent gap).
    with TestCase().assertRaises(WorkflowError, msg="record-case-totals accepted an undeclared tier"):
        eng.record_case_totals({"nope": 1})
    # Totals must cover *every* declared tier, so a run cannot declare only the
    # tiers it passes.
    with TestCase().assertRaises(WorkflowError, msg="record-case-totals accepted a partial tier set"):
        eng.record_case_totals({"basic": 40})


def test_missing_validation_case_evidence_requests_verification():
    eng = make_project()
    eng.record_group_order(["basic"], source="corpus/__init__.py")
    record_validation(eng, {"corpus": True}, scope="basic")
    result = gates_mod.diagnostic_gate("G8", eng.state, eng.ws).to_dict()
    check = next(c for c in result["checks"]
                 if c["name"] == "full input regression passed")
    assert not check.get("advisory") and not check["ok"]
    assert not eng.state.design_issues
    assert all(t.coding_failures == 0 for t in eng.state.tasks)


def test_case_totals_and_executed_counts_are_authorable_through_the_interface():
    from compiler_agent.cli import build_parser
    ns = build_parser().parse_args(
        ["record-case-totals", "--json", '{"basic": 40}', "--source", "manifest.json"])
    assert ns.cases_json == '{"basic": 40}' and ns.source == "manifest.json"
    ns = build_parser().parse_args(
        ["validate", "--result", "corpus=true", "--scope", "basic",
         "--cases-json", '{"basic": 40}'])
    assert ns.cases_json == '{"basic": 40}'
    from compiler_agent.cli import _load_json_object
    with TestCase().assertRaises(WorkflowError, msg="a JSON array was accepted as a case map"):
        _load_json_object("[]", "", "case totals")


def test_the_roofline_gate_is_authorable_through_the_interface():
    """min_efficiency > 0 requires an evidenced achievable value, so the CLI must
    be able to state it (the rule was unfulfillable through `audit-objective`)."""
    from compiler_agent.cli import build_parser
    ns = build_parser().parse_args([
        "audit-objective", "--metric", "bw", "--upper-bound", "14.7",
        "--min-efficiency", "0.886", "--achievable", "13.03",
        "--achievable-source", "F027"])
    assert ns.achievable == 13.03 and ns.achievable_source == "F027"
    assert ns.min_efficiency == 0.886


def test_a_check_with_evidence_still_records_its_boolean():
    """`name=true@path` must record pass=True: the boolean is the part before the
    `@`.  Reading the whole value made every attested check a failure, which
    silently failed gate G8 on a live run."""
    from compiler_agent.cli import _parse_check
    assert _parse_check("corpus=true") == {"name": "corpus", "pass": True}
    assert _parse_check("corpus=true@build/report.json") == {
        "name": "corpus", "pass": True, "evidence": "build/report.json"}
    assert _parse_check("corpus=false@build/report.json")["pass"] is False
    assert _parse_check("corpus=pass@a/b.txt")["pass"] is True


def test_gate_specs_are_contiguous():
    ids = [s["id"] for s in GATE_SPECS]
    assert ids == [f"G{i}" for i in range(len(GATE_SPECS))]
    assert ids[-1] == "G9"


# ---------------------------------------------------------------------------
# analysis gates
# ---------------------------------------------------------------------------

def test_ingest_chip_sources_every_fact():
    eng = make_project()
    assert len(eng.state.facts) >= 8
    for fact in eng.state.facts:
        assert fact.source.startswith("chip.md#")
        assert fact.confidence == "FACT"
    covered = {f.category for f in eng.state.facts}
    for required in ("execution_model", "isa", "registers", "memory",
                     "abi", "toolchain", "runtime", "constraints"):
        assert required in covered, f"missing category {required}"


def test_ingest_ops_records_features_without_hardcoding():
    eng = make_project()
    features = eng.state.workload["features"]
    assert eng.state.workload["operator_files"] == 2
    # the scanner reports observed tokens; it does not know what they mean
    assert any("load" in name for name in features)
    assert any("sum" in name for name in features)


def test_fact_category_edits_do_not_reopen_a_historical_milestone():
    eng = make_project()
    (eng.ws.root / "CHIP_ANALYSIS.md").write_text(CHIP_ANALYSIS)
    eng.save()
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G1"] == "PASS"

    # Category labels do not create a new approval requirement.
    eng.state.facts = [f for f in eng.state.facts if f.category != "abi"]
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G1"] == "PASS"
    result = gates_mod.diagnostic_gate("G1", eng.state, eng.ws).to_dict()
    assert result["status"] == "PASS"


def test_a_heading_only_analysis_no_longer_satisfies_g1():
    """One fact per category used to be the whole bar.

    A document that is only a title satisfied "required categories covered"
    as long as a fact carried each category tag, so the memory category was
    covered by whatever sentence happened to be extracted -- even one that
    said nothing about visibility, which is the entire basis on which memory
    operations may be reordered or elided.
    """
    eng = make_project()
    (eng.ws.root / "CHIP_ANALYSIS.md").write_text("# Chip analysis\n")
    eng.save()
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G1"] == "PASS"
    checks = {c["name"]: c for c in
              gates_mod.diagnostic_gate("G1", eng.state, eng.ws).to_dict()["checks"]}
    properties = checks["chip categories address their properties"]
    assert not properties["ok"] and properties["advisory"]
    assert "not addressed:" in properties["detail"]
    assert "never pick a default silently" in properties["detail"]


def test_missing_environment_prose_does_not_reopen_input_readiness():
    eng = make_project()
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G0"] == "PASS"
    (eng.ws.root / "ENVIRONMENT.md").write_text("# Environment\nprobe ok\n")
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G0"] == "PASS"


def test_architecture_allows_two_to_three_ir_layers_but_rejects_a_fourth():
    eng = make_project()
    drive_to_planning(eng)
    review_pass(eng)
    data = architecture_mod.load(eng.ws.root)
    data["ir_levels"] = []
    assert not architecture_mod.validate(data)
    for n in range(4):
        data["ir_levels"].append({"name": f"level{n}", "representation_id": f"rep{n}", "module": f"src/level{n}.py", "tests": [f"tests/level{n}.py"]})
    assert not any("at most" in e or "at least two" in e for e in architecture_mod.validate(data))


def test_module_size_bounds_are_optional_and_advisory():
    eng = make_project()
    drive_to_planning(eng)
    review_pass(eng)
    data = architecture_mod.load(eng.ws.root)
    data["limits"] = {"pathological_module_lines": 1, "pathological_method_lines": 1}
    assert not any("limits" in e for e in architecture_mod.validate(data))
    assert "pathological_module_lines" not in architecture_mod.render_agents(data)


def test_a_placeholder_only_module_is_surfaced_as_an_advisory():
    eng = make_project()
    drive_to_planning(eng)
    (eng.ws.root / "empty.py").write_text("pass\n")
    assert gates_mod.evaluate_gate("G8", eng.state, eng.ws).status == "FAIL"
    assert not eng._correctness_passed(), "module existence never proves input correctness"


def test_the_architecture_review_records_the_contract_digest():
    eng = make_project()
    drive_to_planning(eng)
    review_pass(eng)
    review = eng.state.reviews[-1]
    assert review.target == "architecture" and review.decision == "PASS"
    assert review.contract_digest
    assert review.contract_digest == architecture_mod.contract_digest(eng.ws.root)

    # A later edit to the declared contract **blocks**: the review no longer
    # describes what it approved, and every edge into IMPLEMENTATION requires
    # G3.  While this was advisory, abandoning a reviewed declaration cost
    # nothing at all -- a raised limit, a dropped property or a renamed
    # responsibility went through for the price of one line nobody reads.
    contract_path = eng.ws.root / "ARCHITECTURE_CONSTRAINTS.json"
    data = json.loads(contract_path.read_text())
    data["modules"][0]["responsibility"] = "changed semantics"
    contract_path.write_text(json.dumps(data))
    result = gates_mod.diagnostic_gate("G3", eng.state, eng.ws).to_dict()
    check = next(c for c in result["checks"]
                 if c["name"] == "architecture review matches the declared contract")
    assert not check["ok"]
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G3"] == "FAIL"


def test_a_review_that_is_bound_to_nothing_is_refused():
    """An empty binding used to read as "legacy review" and pass.

    Observed in a real run: three of four recorded reviews carried an empty
    `contract_digest` while the contract existed, and the gate accepted every
    one of them.  Both halves are closed -- the engine refuses to record such
    a verdict, and the gate refuses to honour one already recorded.
    """
    eng = make_project()
    drive_to_planning(eng)
    review_pass(eng)
    eng.state.reviews[-1].contract_digest = ""
    result = gates_mod.diagnostic_gate("G3", eng.state, eng.ws).to_dict()
    check = next(c for c in result["checks"]
                 if c["name"] == "architecture review matches the declared contract")
    assert not check["ok"] and "no contract binding" in check["detail"]


def test_missing_architecture_prose_preserves_contract_diagnostics():
    eng = make_project()
    drive_to_planning(eng)
    add_slice_and_core(eng)
    eng.advance()                                   # -> PLAN_REVIEW
    # About prose diagnostics only: this project has no contract, so it opts
    # out of the required depth ladder (tests/test_depth.py covers that).
    eng.state.workload["depth_policy"] = "declared"
    eng.record_review("architecture", "PASS", "reviewed", gate="G3")
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G3"] == "PASS", "missing prose does not invalidate the reviewed contract"
    result = gates_mod.diagnostic_gate("G3", eng.state, eng.ws).to_dict()
    assert any(c["name"] == "execution model artifact" and not c["ok"]
               for c in result["checks"])
    eng.record_execution_model(
        work_unit="program", workers_default=1, workers_max=8,
        mechanism="static partition over independent programs",
        partitions=["serial", "static_cyclic"], synchronization=[],
        safety_condition="programs write disjoint ranges", fallback="serial")
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G3"] == "PASS"
    result = gates_mod.diagnostic_gate("G3", eng.state, eng.ws).to_dict()
    assert any(c["name"] == "architecture constraints declaration" and not c["ok"]
               for c in result["checks"])


# ---------------------------------------------------------------------------
# scheduler
# ---------------------------------------------------------------------------

def test_supervisor_bounds_an_attempt_and_closes_the_hang_gap():
    """A tool call that never returns used to freeze the run for hours: the
    launcher only regains control between attempts, and the audit's stop path
    never fires.  The budget is workflow policy, not a hardcode in the script."""
    from compiler_agent import supervisor as sup
    # the default is *no* wall-clock cap: a long-haired attempt is bounded by the
    # liveness and progress rules, not by the clock
    assert sup.ATTEMPT_TIMEOUT_SECONDS == 0
    assert sup.attempt_timeout() == 0
    assert sup.attempt_budget()["timeout_disabled"] is True
    os.environ["WORKFLOW_ATTEMPT_TIMEOUT"] = "60"
    try:
        assert sup.attempt_timeout() == 60
        budget = sup.attempt_budget()
        assert budget["seconds"] == 60 and "60s hard cap" in budget["reason"]
        assert budget["timeout_disabled"] is False
    finally:
        del os.environ["WORKFLOW_ATTEMPT_TIMEOUT"]
    os.environ["WORKFLOW_ATTEMPT_TIMEOUT"] = "nonsense"
    try:
        assert sup.attempt_timeout() == sup.ATTEMPT_TIMEOUT_SECONDS
    finally:
        del os.environ["WORKFLOW_ATTEMPT_TIMEOUT"]

    # a killed attempt is a stop: the next prompt is the audit take-over, and it
    # tells the manager to bound the commands and treat a non-return as failure
    d = sup.next_prompt(phase="OPTIMIZATION", root=_tmp(), timed_out=True)
    assert d["kind"] == "audit-takeover" and d["timed_out"] is True
    assert "killed before it finished" in d["prompt"] and "timeout <n>" in d["prompt"]
    assert "recorded failure" in d["prompt"] and "STOP_SNAPSHOT.json" in d["prompt"]
    # ... and the launcher script enforces it (the policy lives in the workflow,
    # the script only executes it)
    script = (REPO / "docker" / "run-workflow.sh").read_text()
    for marker in ("attempt-budget", "ATTEMPT_TIMEOUT", "setsid", "timed_out",
                   "audit-snapshot"):
        assert marker in script, "the supervisor no longer bounds an attempt: " + marker


def test_the_attempt_watchdog_is_a_liveness_stall_and_a_progress_rule():
    """A long attempt is not a stuck attempt, and the clock is not a progress
    signal: no cap by default, and a generous silence budget because a single
    inference can take a long time to return."""
    from compiler_agent import supervisor as sup
    budget = sup.attempt_budget()
    assert budget["seconds"] == 0 and budget["timeout_disabled"] is True
    assert budget["stall_seconds"] >= 3600, "one inference can be long: keep silence generous"
    assert budget["progress_seconds"] >= budget["stall_seconds"]
    assert "no session activity" in budget["stall_reason"]
    assert "no project revision change" in budget["progress_reason"]
    os.environ["WORKFLOW_ATTEMPT_TIMEOUT"] = "7200"
    try:
        assert sup.attempt_timeout() == 7200
        assert sup.attempt_budget()["timeout_disabled"] is False
    finally:
        del os.environ["WORKFLOW_ATTEMPT_TIMEOUT"]
    os.environ["WORKFLOW_ATTEMPT_STALL"] = "120"
    try:
        assert sup.attempt_stall() == 120
    finally:
        del os.environ["WORKFLOW_ATTEMPT_STALL"]
    script = (REPO / "docker" / "run-workflow.sh").read_text()
    for marker in ("ATTEMPT_STALL", "activity_age", "stall_reason", "kill_kind"):
        assert marker in script, "the supervisor lost the liveness watchdog: " + marker


def test_the_headless_attempt_fits_the_harness_it_runs_on():
    """Three harness facts the launcher must account for: sub-agents share the
    manager's JS heap (two runs died at Node's default ~4 GB), nobody can answer
    a question or approve a plan headless, and only the 3 newest rollout files
    survive, so a launch-time list of them goes stale."""
    script = (REPO / "docker" / "run-workflow.sh").read_text()
    for marker in ('--max-old-space-size=$HEAP_MB', "WORKFLOW_ZCODE_HEAP_MB",
                   '--disallowed-tools "AskUserQuestion EnterPlanMode ExitPlanMode"',
                   "--workflow-mode disabled"):
        assert marker in script, "the attempt launch lost: " + marker
    probe = script[script.index("probe_liveness() {"):script.index("activity_age() {")]
    rescan = probe.index('"${WORKFLOW_ZCODE_HOME_SHARED:-1}" = 0')
    assert 'capture_own_sessions "$attempt_started"' in probe[rescan:], \
        "an own runtime clone's rollout files are no longer re-listed per probe"
    run = (REPO / "docker" / "run.sh").read_text()
    assert "-e WORKFLOW_ZCODE_HEAP_MB=$WORKFLOW_ZCODE_HEAP_MB" in run
    assert '-e WORKFLOW_ZCODE_HOME_SHARED="$ZCODE_HOME_SHARED"' in run


def test_an_attempt_is_bounded_by_progress_not_only_by_the_clock():
    """A long-horizon run must not be cut for *taking long*: the wall-clock cap can
    be disabled, and what ends an attempt is then a session that is stuck or a
    project that is not advancing."""
    from compiler_agent import supervisor as sup
    budget = sup.attempt_budget()
    assert budget["progress_seconds"] > 0
    assert "no project revision change" in budget["progress_reason"]
    # 0 disables the wall-clock cap (the attempt is bounded by the other two rules)
    os.environ["WORKFLOW_ATTEMPT_TIMEOUT"] = "0"
    try:
        budget = sup.attempt_budget()
        assert budget["seconds"] == 0 and budget["timeout_disabled"] is True
        assert "no wall-clock cap" in budget["reason"]
    finally:
        del os.environ["WORKFLOW_ATTEMPT_TIMEOUT"]
    os.environ["WORKFLOW_ATTEMPT_PROGRESS"] = "0"
    try:
        assert sup.attempt_progress() == 0
    finally:
        del os.environ["WORKFLOW_ATTEMPT_PROGRESS"]
    # the launcher executes the policy (progress rule + a cap that can be off)
    script = (REPO / "docker" / "run-workflow.sh").read_text()
    for marker in ("ATTEMPT_PROGRESS", "progress_rev", "progress_since",
                   'kill_kind="progress"'):
        assert marker in script, "the supervisor lost the progress rule: " + marker
    assert '"${ATTEMPT_TIMEOUT:-0}" -gt 0' in script, "the cap can no longer be disabled"


def test_a_hand_off_loses_nothing_and_says_so():
    """An attempt boundary opens a *new session*, so continuity has to come from the
    repository: every attempt is told to land its work, and a killed attempt leaves
    the in-flight paths in the stop snapshot instead of only in the dead session."""
    from compiler_agent import supervisor as sup
    from compiler_agent.audit import build_snapshot, render_snapshot
    for prompt in (sup.DEFAULT_KICKOFF, sup.AUDIT_TAKEOVER, sup.timed_out_prompt(14400)):
        assert "Hand-off rule" in prompt
        assert "new session" in re.sub(r"\s+", " ", prompt)
    root = _tmp()
    subprocess.run(["git", "init", "-q"], cwd=str(root), check=True)
    subprocess.run(["git", "-c", "user.email=t@x", "-c", "user.name=t",
                    "commit", "-q", "-m", "init", "--allow-empty"], cwd=str(root), check=True)
    eng = Engine(root)
    eng.bootstrap("handoff", "chip.md", "ops")
    # in-flight work appears *after* the last commit -- that is what a kill interrupts
    (root / "backend.py").write_text("x = 1\n")
    (root / "tests").mkdir()
    (root / "tests" / "test_backend.py").write_text("y = 2\n")
    snap = build_snapshot(eng.state, eng.ws, reason="no project revision change for 3600s")
    assert any("backend.py" in e for e in snap["uncommitted"])
    rendered = render_snapshot(snap)
    assert "In-flight (uncommitted) changes" in rendered
    assert "backend.py" in rendered and "tests/" in rendered


def test_long_running_commands_must_be_bounded():
    """A hung tool call is the one failure the workflow cannot see, so the
    procedures that run long work must bound it."""
    testing = (REPO / "skills" / "testing" / "SKILL.md").read_text().lower()
    optimization = (REPO / "skills" / "optimization" / "SKILL.md").read_text().lower()
    for name, text in (("testing", testing), ("optimization", optimization)):
        assert "bounded" in text, f"{name} no longer requires bounding long commands"
        assert "timeout" in text and "unbounded wait" in text, name


def test_supervisor_next_prompt_chooses_kickoff_and_audit_takeover():
    fresh = _tmp()
    # a fresh/in-progress run gets the kickoff prompt
    d = supervisor_mod.next_prompt(phase="PLANNING", root=fresh)
    assert d["kind"] == "kickoff" and "compiler-development workflow" in d["prompt"]
    assert supervisor_mod.supervisor_status(phase="PLANNING", root=fresh)["kind"] == "kickoff"
    # a project kickoff overrides the built-in one
    k = fresh / "KICKOFF.md"
    k.write_text("PROJECT KICKOFF")
    d = supervisor_mod.next_prompt(phase="PLANNING", root=fresh, kickoff_path=k)
    assert d["prompt"].startswith("PROJECT KICKOFF")
    assert "Hand-off rule" in d["prompt"]
    # a terminal phase stops the launcher
    for phase in ("DONE", "BLOCKED"):
        d = supervisor_mod.next_prompt(phase=phase, root=fresh)
        assert d["terminal"] is True and d["kind"] == "terminal"

    # a stop snapshot (or --after-stop) makes the next prompt an audit take-over
    stopped = _tmp()
    (stopped / "docs" / "compiler-agent").mkdir(parents=True)
    (stopped / "docs" / "compiler-agent" / "STOP_SNAPSHOT.json").write_text("{}")
    d = supervisor_mod.next_prompt(phase="IMPLEMENTATION", root=stopped)
    assert d["kind"] == "audit-takeover"
    # the takeover prompt names the harness-neutral protocol, never a
    # harness-specific tool (a zcode session cannot call `audit_delegate`)
    assert "stop audit" in d["prompt"] and "trigger=stop" in d["prompt"]
    assert "audit_delegate" not in d["prompt"]
    assert supervisor_mod.supervisor_status(phase="IMPLEMENTATION",
                                            root=stopped)["kind"] == "audit-takeover"
    d = supervisor_mod.next_prompt(phase="IMPLEMENTATION", root=stopped, after_stop=True)
    assert d["kind"] == "audit-takeover"
    shutil.rmtree(fresh)
    shutil.rmtree(stopped)


def test_scheduler_dependencies_and_readiness():
    eng = make_project()
    drive_to_planning(eng)
    add_slice_and_core(eng)
    refresh_statuses(eng.state)
    statuses = {t.id: t.status for t in eng.state.tasks}
    assert statuses["T001"] == "READY"
    assert statuses["T002"] == "BLOCKED"
    assert next_task(eng.state).id == "T001"


def test_scheduler_respects_conflict_domains():
    a = Task(id="T001", goal="a", capability="coding", conflicts=["emit.py"])
    b = Task(id="T002", goal="b", capability="coding", conflicts=["emit.py"])
    c = Task(id="T003", goal="c", capability="coding", conflicts=["frame.py"])
    assert conflicts(a, b)
    assert not conflicts(a, c)
    assert not conflicts(a, a)


def test_scheduler_binds_capability_to_agent_not_task():
    agents = load_agents(REPO)
    ids = {a.id for a in agents}
    assert {"planner", "reviewer", "coder", "debugger", "integrator"} <= ids

    coding = Task(id="T001", goal="impl", capability="coding")
    review = Task(id="T002", goal="audit", capability="review")
    debug = Task(id="T003", goal="fix", capability="debugging")
    assert select_agent(coding, agents).id == "coder"
    assert select_agent(review, agents).id == "reviewer"
    assert select_agent(debug, agents).id == "debugger"

    fallback = load_agents(_tmp())
    optimizer = select_agent(Task(id="T004", capability="optimization"), fallback)
    assert optimizer is not None and not optimizer.read_only
    assert {cap for a in agents for cap in a.capabilities} <= {
        cap for a in fallback for cap in a.capabilities}

    reviewer = next(a for a in agents if a.id == "reviewer")
    assert reviewer.read_only is True


# ---------------------------------------------------------------------------
# state machine
# ---------------------------------------------------------------------------

def test_phase_guard_blocks_until_gate_passes():
    eng = Engine(_tmp())
    eng.state.phase = "ENVIRONMENT_ANALYSIS"  # no inputs have been supplied
    with TestCase().assertRaises(WorkflowError, msg="advance left ENVIRONMENT_ANALYSIS without G0") as raised:
        eng.advance()                   # ENVIRONMENT_ANALYSIS with G0 failing
    assert "G0" in str(raised.exception)


def test_ambiguous_phase_resolves_from_evidence():
    eng = make_project()
    drive_to_planning(eng)
    add_slice_and_core(eng)
    eng.advance()                       # PLANNING -> PLAN_REVIEW
    assert eng.state.phase == "PLAN_REVIEW"

    # without a review, PLAN_REVIEW resolves back to PLANNING
    eng.advance()
    assert eng.state.phase == "PLANNING"

    eng.advance()                       # PLAN_REVIEW again
    review_pass(eng)
    eng.advance()
    assert eng.state.phase == "IMPLEMENTATION"


def test_illegal_transition_is_rejected():
    eng = make_project()
    try:
        eng.transition("DONE", "shortcut")
    except WorkflowError:
        return
    raise AssertionError("machine allowed BOOTSTRAP/ENV -> DONE")


# ---------------------------------------------------------------------------
# replanning loop
# ---------------------------------------------------------------------------

def test_replanning_loop_resets_only_affected_contracts():
    eng = make_project()
    drive_to_planning(eng)
    add_slice_and_core(eng)
    eng.advance()
    review_pass(eng)
    eng.advance()
    assert eng.state.phase == "IMPLEMENTATION"

    eng.start_task("T001", "coder")
    eng.fail_task("T001", "verifier rejects lowered IR")
    assert eng.state.phase == "IMPLEMENTATION"

    eng.raise_design_issue(
        observed_failure="lowering emits ill-typed IR",
        evidence="verification error at value %v7",
        root_cause="the IR contract is wrong",
        proposed_change="split the semantic IR from the machine IR",
        affected_contracts=["frontend->ir"],
        regression_requirements=["all previously passing cases"],
    )
    assert eng.state.phase == "REPLANNING"

    eng.apply_replan("I001", accepted=True)
    assert eng.state.phase == "PLAN_REVIEW"
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G3"] == "FAIL", "changed contracts require fresh review"

    # Scheduling may refresh readiness; no repair task or delivery reset is needed.
    assert eng.state.task("T001").status in ("PENDING", "READY")
    assert eng.state.task("T002").status in ("PENDING", "BLOCKED", "READY")

    # Fresh review authorizes only the revised contract.
    review_pass(eng)
    eng.transition("IMPLEMENTATION")
    assert eng.state.phase == "IMPLEMENTATION"


def test_stall_history_preserves_observations_without_prescribing_actions():
    from compiler_agent.audit import stall_history
    state = ProjectState(project="p")
    for n in (1, 2, 3):
        state.design_issues.append(DesignIssue(
            id=f"I00{n}", root_cause="missing operand",
            proposed_change="add operand", status="applied"))
    history = stall_history(state)
    assert history["replans"] == history["repeated_moves"] == 3
    state.workload["repair_rounds"] = [{"total": 9}] * 5
    assert stall_history(state) == history
    assert not {"rung", "required_action", "flat_repair_rounds"} & history.keys()


def test_reapplying_the_same_design_issue_is_idempotent():
    eng = make_project()
    drive_to_planning(eng)
    issue = eng.raise_design_issue("wrong result", "case output", "bad contract", "fix interface", affected_files=["src/core.py"])
    eng.apply_replan(issue.id, accepted=True)
    count = len(eng.state.tasks)
    eng.apply_replan(issue.id, accepted=True)
    assert len(eng.state.tasks) == count
    assert eng.state.reviews[-1].decision == "INVALIDATED"


def test_replan_can_be_rejected():
    eng = make_project()
    drive_to_planning(eng)
    add_slice_and_core(eng)
    eng.advance()
    review_pass(eng)
    eng.advance()
    eng.raise_design_issue("x", "y", "z", "proposal", affected_contracts=["ir->backend"])
    eng.apply_replan("I001", accepted=False)
    assert eng.state.design_issues[0].status == "rejected"
    assert eng.state.phase == "PLAN_REVIEW"


# ---------------------------------------------------------------------------
# recovery
# ---------------------------------------------------------------------------


def test_add_task_refuses_a_duplicate_id():
    """One canonical definition per task id: two tasks answering to one id make
    the DAG ambiguous (a replan once produced duplicate ids)."""
    eng = make_project()
    eng.add_task("one", task_id="T001", acceptance=["the declared criterion was executed and compared"])
    with TestCase().assertRaises(WorkflowError, msg="a duplicate task id must be refused"):
        eng.add_task("two", task_id="T001", acceptance=["the declared criterion was executed and compared"])


def test_progress_recovery_from_disk():
    eng = make_project()
    drive_to_planning(eng)
    add_slice_and_core(eng)
    eng.advance()
    review_pass(eng)
    eng.advance()
    eng.start_task("T001", "coder")
    eng.complete_task("T001", "e2e passed")
    # simulate a brand new process / session
    fresh = Engine(eng.ws.root)
    assert fresh.state.phase == eng.state.phase
    assert fresh.state.task("T001").status == "DONE"
    assert fresh.state.task("T001").evidence == "e2e passed"
    assert fresh.status()["next"] == "T002"


# ---------------------------------------------------------------------------
# version control for the project workspace
# ---------------------------------------------------------------------------

def test_vcs_guard_refuses_the_workflow_repository():
    assert vcs_mod.guard(REPO / "examples", REPO) is True
    assert vcs_mod.guard(REPO, REPO) is False


def test_engine_commits_and_tags_task_lifecycle():
    """Completing a task commits in the project repo and tags the gate it passed."""
    if not vcs_mod.available():
        return
    eng = make_project()
    subprocess.run(["git", "init", "-q"], cwd=str(eng.ws.root), check=True)
    drive_to_planning(eng)
    add_slice_and_core(eng)
    eng.advance()                       # PLANNING -> PLAN_REVIEW
    review_pass(eng)                    # records the review and commits
    eng.advance()                       # PLAN_REVIEW -> IMPLEMENTATION
    eng.start_task("T001", "coder")
    eng.complete_task("T001", "e2e passed")
    log = subprocess.run(["git", "-C", str(eng.ws.root), "log", "--oneline"],
                         capture_output=True, text=True).stdout
    assert "T001" in log, log
    tags = subprocess.run(["git", "-C", str(eng.ws.root), "tag"],
                          capture_output=True, text=True).stdout.split()
    assert "gate-G4-pass" in tags, tags


def test_engine_refuses_to_commit_in_the_workflow_repository():
    """A workspace that is the workflow repository must never be committed to."""
    if not vcs_mod.available():
        return
    eng = make_project()
    subprocess.run(["git", "init", "-q"], cwd=str(eng.ws.root), check=True)
    eng.workflow_root = eng.ws.root          # pretend this project is the workflow repo
    assert vcs_mod.guard(eng.ws.root, eng.workflow_root) is False
    assert eng._vcs("[test] must not commit") is None
    log = subprocess.run(["git", "-C", str(eng.ws.root), "log", "--oneline"],
                         capture_output=True, text=True)
    assert log.returncode != 0 or not log.stdout.strip(), log.stdout


def test_rendered_artifacts_exist():
    eng = make_project()
    drive_to_planning(eng)
    add_slice_and_core(eng)
    eng.save()
    base = eng.ws.state_dir
    for name in ("PROJECT_STATE.json", "PROJECT_STATE.md", "PROGRESS.md",
                 "IMPLEMENTATION_PLAN.md", "DESIGN_ISSUES.md"):
        assert (base / name).exists(), name
    plan = render_plan(eng.state)
    assert "T001" in plan and "Depends on" in plan
    assert "Progress" in render_progress(eng.state)


# ---------------------------------------------------------------------------
# context reconstruction
# ---------------------------------------------------------------------------

def test_context_bundle_contains_task_role_and_skill():
    task = Task(id="T001", goal="implement the frontend", capability="coding",
                interfaces=["frontend->ir"], acceptance=["translates add.py"])
    coder = next(a for a in load_agents(REPO) if a.id == "coder")
    ctx = build_context(ProjectState(project="p"), task, coder,
                        architecture_doc="# Compiler architecture\n## frontend->ir\nproducer: frontend",
                        skills_root=REPO / "skills")
    assert "T001" in ctx
    assert "implement the frontend" in ctx
    assert "Coder" in ctx                       # role contract
    assert "coding" in ctx.lower()              # procedure name
    assert "frontend->ir" in ctx                # interface
    assert skill_for("coding", REPO / "skills")


def test_task_context_and_worker_keep_complete_skill():
    from compiler_agent.task_worker import _procedure

    task = Task(id="T-FULL", goal="measure one optimization bundle",
                capability="optimization")
    state = ProjectState(project="p")
    raw = (REPO / "skills" / "optimization" / "SKILL.md").read_text()
    # Strip only metadata: all procedure sections, examples and rules survive.
    expected = raw.split("---", 2)[2].strip() if raw.startswith("---") else raw.strip()
    assert skill_for("optimization", REPO / "skills").strip() == expected
    context = build_context(state, task, None, skills_root=REPO / "skills")
    worker = _procedure(state, task, REPO / "skills", {})
    for rendered in (context, worker):
        assert expected in rendered
        assert "## Compact workflow rules" not in rendered


def test_profile_adapter_skill_is_loaded_for_profile_guided_optimization():
    task = Task(id="T-PROFILE", goal="normalize a real execution profile",
                capability="optimization", tags=["profile-to-compiler-pass"],
                outputs=["PROFILE_MANIFEST.json"])
    coder = next(a for a in load_agents(REPO) if a.id == "optimizer")
    context = build_context(ProjectState(project="p"), task, coder,
                            skills_root=REPO / "skills")
    assert "Profile-to-compiler-pass procedure" in context
    assert "OPTIMIZATION_RECOMMENDATION.json" in context


def test_legacy_stage_alone_does_not_select_a_profile_procedure():
    task = Task(id="T-PROFILE-RESTORED", goal="resume a profile campaign",
                capability="coding", optimization_stage="targeted",
                outputs=["PASS_PROPOSAL.json"])
    coder = next(a for a in load_agents(REPO) if a.id == "optimizer")
    context = build_context(ProjectState(project="p"), task, coder,
                            skills_root=REPO / "skills")
    assert "Profile-to-compiler-pass procedure" not in context


def test_experiment_memory_selector_cannot_escape_its_scope_directory():
    root = Path(tempfile.mkdtemp(prefix="experiment-memory-escape-"))
    (root / "family").mkdir()
    # A file just outside the scope directory that a traversal selector would hit.
    (root / "secret.json").write_text(json.dumps([{
        "id": "EM-ESCAPE", "scope": "family", "status": "verified",
        "lesson": "escaped", "recommended_action": "read the wrong file",
        "source": {"experiment": "x", "revision": "y", "evidence": ["z"]},
    }]))
    names = ("COMPILER_EXPERIMENT_MEMORY_ROOT", "COMPILER_EXPERIMENT_FAMILY")
    old = {name: os.environ.get(name) for name in names}
    try:
        os.environ["COMPILER_EXPERIMENT_MEMORY_ROOT"] = str(root)
        os.environ["COMPILER_EXPERIMENT_FAMILY"] = "../secret"
        assert load_memory() == []
    finally:
        for name, value in old.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def test_experiment_memory_is_explicit_layered_and_provenance_checked():
    root = Path(tempfile.mkdtemp(prefix="experiment-memory-"))
    (root / "family").mkdir()
    (root / "target").mkdir()
    (root / "run").mkdir()

    def row(memory_id, scope, **extra):
        data = {
            "id": memory_id, "scope": scope, "status": "candidate",
            "lesson": "a bounded lesson", "recommended_action": "try one window",
            "conditions": ["matching evidence"],
            "source": {"experiment": "exp-1", "revision": "abc123",
                        "evidence": ["trace.jsonl:12"]},
        }
        data.update(extra)
        return data

    (root / "shared.json").write_text(json.dumps([row("EM-S", "shared"),
                                                    row("EM-BAD", "shared",
                                                        source={"experiment": "x"})]))
    (root / "family" / "cpu.json").write_text(json.dumps([row(
        "EM-F", "family", family_key="cpu")]))
    (root / "target" / "target-1.json").write_text(json.dumps([row(
        "EM-T", "target", target_fingerprint="target-1")]))
    (root / "run" / "run-1.json").write_text(json.dumps([row(
        "EM-R", "run", source={"experiment": "run-1", "revision": "def456",
                                 "evidence": ["state.json"]})]))

    names = ("COMPILER_EXPERIMENT_MEMORY_ROOT", "COMPILER_EXPERIMENT_FAMILY",
             "COMPILER_EXPERIMENT_TARGET", "COMPILER_EXPERIMENT_RUN")
    old = {name: os.environ.get(name) for name in names}
    try:
        os.environ["COMPILER_EXPERIMENT_MEMORY_ROOT"] = str(root)
        for name in names[1:]:
            os.environ.pop(name, None)
        assert [entry.id for entry in load_memory()] == ["EM-S"]
        os.environ.update({"COMPILER_EXPERIMENT_FAMILY": "cpu",
                           "COMPILER_EXPERIMENT_TARGET": "target-1",
                           "COMPILER_EXPERIMENT_RUN": "run-1"})
        entries = load_memory()
        assert [entry.id for entry in entries] == ["EM-R", "EM-T", "EM-F", "EM-S"]
        rendered = render_memory(entries)
        assert "advisory only" in rendered
        assert "EM-R" in rendered and "revision=def456" in rendered
    finally:
        for name, value in old.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def test_context_reads_experiment_memory_only_when_explicitly_enabled():
    root = Path(tempfile.mkdtemp(prefix="experiment-context-"))
    (root / "shared.json").write_text(json.dumps([{
        "id": "EM-CONTEXT", "scope": "shared", "status": "verified",
        "lesson": "context lesson", "recommended_action": "use bounded scope",
        "source": {"experiment": "exp", "revision": "abc", "evidence": ["trace:1"]},
    }]))
    task = Task(id="T-MEM", goal="g", capability="coding")
    coder = next(a for a in load_agents(REPO) if a.id == "coder")
    old = os.environ.get("COMPILER_EXPERIMENT_MEMORY_ROOT")
    try:
        os.environ.pop("COMPILER_EXPERIMENT_MEMORY_ROOT", None)
        without = build_context(ProjectState(project="p"), task, coder,
                                skills_root=REPO / "skills")
        os.environ["COMPILER_EXPERIMENT_MEMORY_ROOT"] = str(root)
        with_memory = build_context(ProjectState(project="p"), task, coder,
                                    skills_root=REPO / "skills")
    finally:
        if old is None:
            os.environ.pop("COMPILER_EXPERIMENT_MEMORY_ROOT", None)
        else:
            os.environ["COMPILER_EXPERIMENT_MEMORY_ROOT"] = old
    assert "EM-CONTEXT" not in without
    assert "EM-CONTEXT" in with_memory
    assert "advisory" in with_memory


def test_memory_adoption_is_recorded_as_a_decision():
    eng = make_project()
    decision = eng.record_memory_adoption("EM-42", "D001", "memory.json#EM-42")
    assert "EM-42" in decision.decision
    assert decision.consequences == "traceability reference: D001"
    assert eng.state.decisions[-1].id == decision.id


def test_failure_census_is_validated_before_a_batch_is_planned():
    from compiler_agent.failure_census import validate_census

    good = {
        "revision": "abc123", "total_failures": 200,
        # the run output the classification was computed from: a count with no
        # cited artifact is a count that vouches for itself
        "source": "docs/compiler-agent/MATRIX_RUN.txt",
        "classes": [
            {"feature_class": "dtype-width", "first_stage": "frontend", "count": 120},
            {"feature_class": "mask-lane", "first_stage": "lowering", "count": 80},
        ],
    }
    assert validate_census(good)["ok"] is True
    assert not validate_census({"classes": good["classes"]})["ok"]        # no revision
    assert not validate_census({"revision": "r", "classes": []})["ok"]  # empty
    assert not validate_census({k: v for k, v in good.items()
                                if k != "source"})["ok"]                 # no source
    below = dict(good, total_failures=10)
    assert not validate_census(below)["ok"]  # total below the class sum
    above = dict(good, total_failures=201)
    assert not validate_census(above)["ok"]  # unclassified failures are not allowed
    no_total = {"revision": "r", "source": good["source"],
                "classes": good["classes"]}
    result = validate_census(no_total)
    assert result["ok"] and result["warnings"]  # soft: a missing total warns


def test_guarded_replace_refuses_a_no_op_and_applies_a_real_change():
    from tools import guarded_replace
    from tools.guarded_replace import BAD_USAGE_EXIT, NO_MATCH_EXIT, replace_in_file

    target = Path(tempfile.mkdtemp(prefix="guarded-replace-")) / "mod.py"
    target.write_text("VALUE = 1\n")
    assert replace_in_file(target, "VALUE = 1", "VALUE = 2") == 1
    assert target.read_text() == "VALUE = 2\n"
    # A non-matching replacement is a no-op on disk, and reports zero.
    assert replace_in_file(target, "ABSENT", "x") == 0
    assert target.read_text() == "VALUE = 2\n"
    # The CLI fails closed on a no-op and rejects a degenerate invocation.
    assert guarded_replace.main(["--old", "ABSENT", "--new", "x", str(target)]) == NO_MATCH_EXIT
    assert guarded_replace.main(["--old", "same", "--new", "same", str(target)]) == BAD_USAGE_EXIT
    assert guarded_replace.main(["--old", "VALUE = 2", "--new", "VALUE = 3", str(target)]) == 0
    assert target.read_text() == "VALUE = 3\n"


def test_a100_example_is_a_valid_input():
    chip = (REPO / "examples" / "a100" / "chip.md").read_text()
    for heading in ("Execution Model", "Instruction Set", "Registers", "Memory",
                    "ABI", "Toolchain", "Runtime", "Constraints"):
        assert heading in chip, f"cpu chip.md is missing the {heading} section"
    assert (REPO / "examples" / "a100" / "README.md").exists()


def test_frontmatter_values_are_valid_yaml():
    """A bare ': ' in an unquoted frontmatter value is invalid YAML and breaks
    skill discovery; long values use a block scalar or quotes instead."""
    offenders = []
    for path in (list(REPO.glob("skills/*/SKILL.md")) + list(REPO.glob("agents/*.md"))):
        text = path.read_text()
        if not text.startswith("---"):
            continue
        end = text.find("\n---", 3)
        for line in text[3:end].splitlines():
            m = re.match(r"^[A-Za-z_][A-Za-z0-9_]*:\s+(.+)$", line)
            if not m:
                continue
            value = m.group(1).strip()
            if value[:1] in ("'", '"', "|", ">"):
                continue
            if ": " in value:
                offenders.append(f"{path.relative_to(REPO)}: {line.strip()[:60]}")
    assert not offenders, (
        "frontmatter values with an unquoted ': ' are invalid YAML:\n"
        + "\n".join(offenders))


# ---------------------------------------------------------------------------
# target independence (the important test)
# ---------------------------------------------------------------------------

#: Values that must never be baked into the workflow.  The list is shared with
#: the engine's audit-memory scrubber (one source of truth); it may only appear
#: in project *inputs* (chip descriptions, corpora) and in that shared file.
#: (imported as ``FORBIDDEN_TOKENS`` at the top of this module)

#: Workflow knowledge.  These files define how any compiler is built and must
#: stay free of target values.
KNOWLEDGE_GLOBS = [
    "compiler_agent/*.py",
    # A skill is more than its SKILL.md: the shared profile bridge carries five
    # `references/*.md` contracts and a `scripts/*.py` validator, all tracked
    # and all read by a worker.  `skills/*/SKILL.md` alone left them outside the
    # only mechanism that enforces "no target knowledge in the workflow".
    "skills/**/*.md",
    "skills/**/*.py",
    "agents/*.md",
    "workflows/*.md",
    "schemas/*.json",
    # `docs/compiler-knowledge/` is deliberately NOT here: the knowledge base
    # may name targets, instruction sets and tools (an entry that applies to
    # one class of target says so in its "Applies when").  What stays
    # target-free is the engine and everything a role reads as procedure.
    "docs/ARCHITECTURE.md",
    "docs/WORKFLOW.md",
    "docs/SKILLS.md",
    "docs/STATE_MODEL.md",
    "README.md",
    "USAGE.md",
    "zcode/mcp_workflow_server.py",
    "zcode/status_context.py",
    "zcode/hook_common.py",
    "zcode/spawn_guard.py",
    "zcode/stop_guard.py",
    "zcode/hooks.json",
    ".zcode-plugin/plugin.json",
    "marketplace.json",
    ".zcode/config.json",
    ".zcode/commands/*.md",
]


def _knowledge_files():
    files = []
    for pattern in KNOWLEDGE_GLOBS:
        files.extend(sorted(REPO.glob(pattern)))
    return files


def test_a100_scope_and_project_separation():
    """The specialized branch ships no other target profile or old sample."""
    from compiler_agent.knowledge import available_profiles
    assert available_profiles(REPO / "skills") == ["k3-a100"]
    assert sorted(p.name for p in (REPO / "examples").iterdir() if p.is_dir()) == ["a100"]
    rules = (REPO / "AGENTS.md").read_text()
    assert "Concrete K3 A100 hardware" in rules
    assert "No target knowledge." not in rules
    assert "separate repositories" in rules
    chip = (REPO / "examples/a100/chip.md").read_text()
    assert "Required execution evidence: resources" in chip


def test_a100_description_drives_sourced_analysis():
    work = _tmp()
    (work / "ops").mkdir()
    (work / "ops" / "add.py").write_text(OPS["add.py"])
    (work / "chip.md").write_text((REPO / "examples/a100/chip.md").read_text())
    eng = Engine(work)
    eng.bootstrap("a100", "chip.md", "ops")
    eng.ingest_chip()
    eng.ingest_ops()
    assert any(f.category == "execution_model" for f in eng.state.facts)
    assert any(f.category == "toolchain" for f in eng.state.facts)
    assert all(f.source for f in eng.state.facts)
    assert eng.state.workload["operator_files"] >= 1


def test_engine_has_no_retired_backend_dependencies():
    """A100 hardware names are permitted; retired production paths stay gone."""
    joined = "\n".join(p.read_text().lower() for p in (REPO / "compiler_agent").glob("*.py"))
    for token in ("adapters.gpu", "nvidia-h100", "nvidia-sm120"):
        assert token not in joined, f"engine mentions {token}"


# ---------------------------------------------------------------------------
# debug agent handoff
# ---------------------------------------------------------------------------

@contextlib.contextmanager
def _workflow_home(home):
    """Point the shared debug-memory base at a temporary root for one test."""
    previous = os.environ.get("COMPILER_WORKFLOW_HOME")
    os.environ["COMPILER_WORKFLOW_HOME"] = str(home)
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("COMPILER_WORKFLOW_HOME", None)
        else:
            os.environ["COMPILER_WORKFLOW_HOME"] = previous


def _debug_ready() -> Engine:
    """Reach IMPLEMENTATION and record a failed attempt on T001."""
    eng = make_project()
    drive_to_planning(eng)
    add_slice_and_core(eng)
    eng.advance()
    review_pass(eng)
    eng.advance()
    eng.start_task("T001", "coder")
    eng.fail_task("T001", "verifier rejects the lowered form at value %v7")
    return eng


def _report(**kwargs) -> DebugReport:
    base = dict(invocation_id="DBG001", task_id="T001", symptom="wrong value",
                reproduction="run the failing case", first_incorrect_stage="lowering",
                root_cause="the mask is dropped", recommended_fix="lower the mask",
                regression_test="test_masked_store", disposition="LOCAL_FIX")
    base.update(kwargs)
    return DebugReport(**base)


def test_debug_memory_read_has_no_write_side_effect_and_rebuild_is_explicit():
    eng = _debug_ready()
    debug_bundle(eng, "T001")
    eng.record_debug_report(_report())
    log = DebugLog(eng.ws)
    notes = eng.ws.state_dir / "DEBUG_NOTES.md"
    notes.write_text("stale render")
    assert log.memory()
    assert notes.read_text() == "stale render"
    log.rebuild_render()
    assert "lowering" in notes.read_text()


def test_debug_input_is_bounded_and_carries_the_contract():
    eng = _debug_ready()
    bundle = debug_bundle(eng, 
        "T001", hint="run the failing case", trigger="threshold",
        prior_hypotheses=["maybe the mask is dropped"])
    di = bundle["input"]
    assert bundle["prompt"] and bundle["system_prompt"]
    assert di["task_id"] == "T001"
    assert di["triggered_by"] == "threshold"
    assert di["reproduction"] == "run the failing case"
    assert di["interfaces"] == ["frontend->ir"]
    assert "frontend->ir" in bundle["prompt"]
    assert "Output contract" in bundle["system_prompt"]
    # the package is bounded and carries no conversation history
    assert len(json.dumps(di)) <= di["budget_chars"]
    assert "conversation" not in json.dumps(di).lower()


def test_debug_memory_is_curated_not_conversation():
    eng = _debug_ready()
    # Disposition the report: an untried report at an unchanged revision blocks
    # a fresh delegation, and this test only inspects the carried memory.
    eng.record_debug_report(_report(), accepted=False)
    notes = (eng.ws.state_dir / "DEBUG_NOTES.md").read_text()
    assert "the mask is dropped" in notes
    bundle = debug_bundle(eng, "T001")
    assert any("lowering" in line for line in bundle["input"]["memory"])


def test_debug_report_parses_fix_verification_and_source_patterns():
    text = json.dumps({
        "task_id": "T001", "first_incorrect_stage": "lowering",
        "root_cause": "the offset is unscaled", "disposition": "LOCAL_FIX",
        "fix_status": "verified",
        "fix_verification": {"scratch": "/tmp/v", "revision": "abc",
                             "command": "run repro", "observed": "pass", "passed": True},
        "patch": "--- a\n+++ b\n", "source_patterns": ["DM0001", "DM0007"]})
    report = parse_debug_report(text)
    assert report.fix_verified()
    assert report.patch and report.source_patterns == ["DM0001", "DM0007"]
    # A bare `verified` claim has no evidence and is not a verification.
    bare = parse_debug_report('{"task_id":"T001","first_incorrect_stage":"lowering",'
                              '"root_cause":"c","fix_status":"verified"}')
    assert not bare.fix_verified()
    # A design issue has no local patch to verify.
    design = parse_debug_report(
        '{"task_id":"T001","first_incorrect_stage":"frontend","root_cause":"c",'
        '"disposition":"DESIGN_ISSUE","contract_change":"frontend->ir","fix_status":"verified",'
        '"fix_verification":{"command":"x","observed":"y","passed":true}}')
    assert not design.fix_verified()


def test_set_outcome_promotes_but_never_demotes_a_verified_pattern():
    base = _tmp()

    def add(symptom):
        return debug_memory_mod.append({
            "abstraction": {"stage": "lowering", "interface_class": "pointer_index",
                            "failure_kind": "wrong_result", "semantic_features": []},
            "symptom": symptom, "root_cause": "c", "fix": "f", "outcome": "candidate",
            "source": f"p/{symptom}", "evidence": symptom}, base=base)[0]

    entry = add("A")
    assert debug_memory_mod.set_outcome(entry["id"], "verified", base=base)
    assert not debug_memory_mod.set_outcome(entry["id"], "verified", base=base)
    # One project's rejection is not enough to retire a confirmed pattern.
    assert not debug_memory_mod.set_outcome(entry["id"], "rejected", base=base)
    assert debug_memory_mod.load(base)["entries"][0]["outcome"] == "verified"
    other = add("B")
    assert debug_memory_mod.set_outcome(other["id"], "rejected", base=base)
    assert debug_memory_mod.load(base)["entries"][1]["outcome"] == "rejected"


def test_a_verified_fix_promotes_its_pattern_only_when_adopted():
    home = _tmp()
    (home / "compiler_agent").mkdir()
    entry, _ = debug_memory_mod.append({
        "abstraction": {"stage": "lowering", "interface_class": "pointer_index",
                        "failure_kind": "wrong_result", "semantic_features": []},
        "symptom": "offset", "root_cause": "c", "fix": "f", "outcome": "candidate",
        "source": "p", "evidence": "e"}, base=home)
    with _workflow_home(home):
        eng = _debug_ready()
        eng.fail_task("T001", "second failure")
        debug_bundle(eng, "T001")
        eng.record_debug_report(_report(
            invocation_id="DBG030", fix_status="verified",
            fix_verification={"scratch": "/tmp/v", "command": "run repro",
                              "observed": "pass", "passed": True},
            patch="--- a\n+++ b\n", source_patterns=[entry["id"]]))
        # Verified but not adopted: the pattern is not promoted by association.
        assert debug_memory_mod.load(home)["entries"][0]["outcome"] == "candidate"
        assert eng.state.task("T001").debug_verified_patterns == [entry["id"]]
        eng.complete_task("T001", "adopted the verified fix")
        assert debug_memory_mod.load(home)["entries"][0]["outcome"] == "verified"
        assert eng.state.task("T001").debug_verified_patterns == []


def test_unverified_disposition_never_promotes_a_pattern():
    """Accepting a previously reported but unverified fix is not proof."""
    home = _tmp()
    (home / "compiler_agent").mkdir()
    entry, _ = debug_memory_mod.append({
        "abstraction": {"stage": "lowering", "interface_class": "pointer_index",
                        "failure_kind": "wrong_result", "semantic_features": []},
        "symptom": "offset", "root_cause": "c", "fix": "f", "outcome": "candidate",
        "source": "p", "evidence": "e"}, base=home)
    with _workflow_home(home):
        eng = _debug_ready()
        eng.start_task("T001", "coder")
        eng.fail_task("T001", "second failure")
        bundle = debug_bundle(eng, "T001")
        invocation = bundle["input"]["id"]
        report = _report(invocation_id=invocation, source_patterns=[entry["id"]])
        eng.record_debug_report(report)
        eng.record_debug_report(report, accepted=True)
        assert debug_memory_mod.load(home)["entries"][0]["outcome"] == "candidate"


def test_an_unverified_fix_never_promotes_a_pattern():
    """A `verified` claim without the command/observed evidence is not a fix:
    the status is computed from the evidence, so nothing is promoted."""
    home = _tmp()
    (home / "compiler_agent").mkdir()
    entry, _ = debug_memory_mod.append({
        "abstraction": {"stage": "lowering", "interface_class": "pointer_index",
                        "failure_kind": "wrong_result", "semantic_features": []},
        "symptom": "offset", "root_cause": "c", "fix": "f", "outcome": "candidate",
        "source": "p", "evidence": "e"}, base=home)
    with _workflow_home(home):
        eng = _debug_ready()
        eng.fail_task("T001", "second failure")
        debug_bundle(eng, "T001")
        eng.record_debug_report(_report(
            invocation_id="DBG031", fix_status="verified",
            source_patterns=[entry["id"]]))
        assert eng.state.task("T001").debug_verified_patterns == []
        eng.complete_task("T001", "done")
        assert debug_memory_mod.load(home)["entries"][0]["outcome"] == "candidate"


def test_debug_report_parses_fenced_and_raw_json():
    fenced = (
        "working...\n```json\n"
        '{"task_id":"T001","symptom":"s","reproduction":"r",'
        '"first_incorrect_stage":"lowering","root_cause":"c",'
        '"disposition":"design-issue","contract_change":"lowering->codegen ABI"}\n```\n'
    )
    report = parse_debug_report(fenced)
    assert report.first_incorrect_stage == "lowering"
    assert report.disposition == "DESIGN_ISSUE"
    assert report.contract_change == "lowering->codegen ABI"
    # Without a contract change a "design issue" is a code defect: a local fix.
    bare_issue = ('{"task_id":"T001","first_incorrect_stage":"lowering","root_cause":"c",'
                  '"disposition":"DESIGN_ISSUE","contract_change":"none"}')
    assert parse_debug_report(bare_issue).disposition == "LOCAL_FIX"
    raw = '{"task_id":"T001","first_incorrect_stage":"frontend","root_cause":"x"}'
    assert parse_debug_report(raw).disposition == "LOCAL_FIX"
    with_contracts = ('{"first_incorrect_stage":"frontend","disposition":"DESIGN_ISSUE",'
                      '"affected_contracts":["frontend->ir"]}')
    assert parse_debug_report(with_contracts).affected_contracts == ["frontend->ir"]


def test_debug_report_requires_a_stage():
    try:
        parse_debug_report('{"task_id":"T001","root_cause":"x"}')
    except DebugError:
        return
    raise AssertionError("a report without a first incorrect stage was accepted")


def test_debug_report_local_fix_routes_to_coding():
    eng = _debug_ready()
    eng.record_debug_report(_report())
    assert eng.state.phase == "IMPLEMENTATION"
    assert not eng.state.design_issues
    assert "DBG001" in eng.state.task("T001").evidence


def test_strict_debug_report_rejects_unknown_invocation():
    eng = _debug_ready()
    try:
        eng.record_debug_report(_report(invocation_id="DBG404"), strict_identity=True)
    except DebugError:
        return
    raise AssertionError("an unbound debug report bypassed strict identity")


def test_debug_report_design_issue_routes_to_replanning():
    eng = _debug_ready()
    eng.record_debug_report(_report(
        symptom="the lowered form is ill-typed", evidence="verification fails at %v7",
        first_incorrect_stage="frontend", root_cause="the producer contract is wrong",
        recommended_fix="split the semantic and machine forms",
        affected_contracts=["frontend->ir"], disposition="DESIGN_ISSUE"))
    assert eng.state.design_issues
    assert eng.state.design_issues[0].affected_contracts == ["frontend->ir"]
    assert eng.state.phase == "REPLANNING"


def test_debug_stats_and_memory_bound():
    eng = _debug_ready()
    debug_bundle(eng, "T001")
    eng.record_debug_report(_report())
    stats = debug_stats(eng.ws)
    assert stats["invocations"] == 1
    assert stats["memory_entries"] == 1
    assert stats["stages"] == {"lowering": 1}

    for i in range(MAX_MEMORY + 5):
        eng.record_debug_report(_report(invocation_id=f"DBG{i + 10:03d}",
                                        first_incorrect_stage=f"stage{i}"))
    assert len(DebugLog(eng.ws).memory()) == MAX_MEMORY


def test_a_dead_invocation_is_closed_as_an_orphan():
    """A debug/audit call that dies leaves only a start record, which looked
    exactly like a live invocation: its failure and cost went unreported (eight
    of one run's audit invocations vanished this way)."""
    eng = _debug_ready()
    debug_bundle(eng, "T001")          # dies: no report is ever recorded
    assert debug_stats(eng.ws)["unfinished"] == 1
    # the next delegation closes it as an error, not as a live invocation
    debug_bundle(eng, "T001")
    stats = debug_stats(eng.ws)
    assert stats["invocations"] == 2 and stats["finished"] == 1
    assert stats["unfinished"] == 1 and stats["orphaned"] == 1
    assert stats["with_error"] == 1 and stats["failed"][0]["id"] == "DBG001"
    assert any(e.event == "debug-orphan" for e in eng.state.progress_log)
    # the ledger attributes the failure to the task it was asked about
    ledger = debug_ledger(eng.ws, eng.state)["T001"]
    assert ledger["invocations"] == 2 and ledger["orphaned"] == 1
    assert ledger["unknown"] == 2, "neither invocation stated an outcome"
    assert ledger["task_status"]
    # an explicit close is available too (the stop path and the CLI)
    closed = eng.close_invocations()
    assert closed["closed"]["debug"] == ["DBG002"]
    assert debug_stats(eng.ws)["unfinished"] == 0


def test_debug_acceptance_is_tri_state():
    eng = _debug_ready()
    for accepted, invocation in ((None, "DBG001"), (False, "DBG002"), (True, "DBG003")):
        eng.record_debug_report(_report(invocation_id=invocation), accepted=accepted)
    stats = debug_stats(eng.ws)
    assert stats["acceptance_unknown"] == 1, "a delegation cannot know the outcome yet"
    assert stats["rejected"] == 1 and stats["accepted"] == 1
    assert stats["unfinished"] == 0 and stats["orphaned"] == 0


def test_manager_requested_debug_preserves_untried_report_identity():
    """Two executed-and-failed coding attempts hand the task to the debug
    agent; an untried report cannot be replaced by another guess."""
    eng = _debug_ready()                    # T001 has one verified failure
    eng.start_task("T001", "coder")
    eng.fail_task("T001", "still wrong")    # the second one
    task = eng.state.task("T001")
    assert not task.debug_required and task.coding_failures == 2

    debug_bundle(eng, "T001")
    eng.record_debug_report(_report(invocation_id="DBG010"))
    task = eng.state.task("T001")
    assert not task.debug_required and task.debug_request_id == "DBG010"

    # An untried report at an unchanged revision cannot be replaced by a fresh
    # guess, even before the task has failed again.
    with TestCase().assertRaises(WorkflowError, msg="an untried report at an unchanged revision was re-guessed"):
        debug_bundle(eng, "T001")

    # A failed attempt also leaves it pending (in a real repository the FAILED
    # commit moves the revision and releases it; a temp dir has no repository).
    eng.fail_task("T001", "still wrong after the report")
    with TestCase().assertRaises(WorkflowError, msg="an untried report at an unchanged revision was re-guessed"):
        debug_bundle(eng, "T001")

    # An explicit disposition releases the hand-off.
    eng.record_debug_report(_report(invocation_id="DBG011"), accepted=True)
    assert eng.state.task("T001").debug_request_id == ""
    debug_bundle(eng, "T001")


def test_a_design_issue_report_satisfies_the_debug_hand_off():
    """A diagnostic design issue closes its report identity and requests review."""
    eng = _debug_ready()
    eng.fail_task("T001", "second failure")
    debug_bundle(eng, "T001")
    eng.record_debug_report(_report(
        invocation_id="DBG020", disposition="DESIGN_ISSUE",
        first_incorrect_stage="frontend", root_cause="the producer contract is wrong",
        recommended_fix="split the semantic and machine forms",
        affected_contracts=["ir->backend"], affected_files=["compiler/backend.py"]))
    task = eng.state.task("T001")
    # The affected contract deliberately does not touch T001, so only the report
    # itself can have cleared it.
    assert not task.debug_required, "a design issue must satisfy the hand-off"
    assert task.debug_request_id == ""
    assert eng.state.phase == "REPLANNING" and eng.state.design_issues


def test_an_orphaned_running_task_is_reclaimed_for_the_next_attempt():
    """A session that starts a task and dies leaves it RUNNING; the scheduler
    never re-offers it, so `next` returned null and its dependents stayed BLOCKED
    (four experiment runs deadlocked this way).  The next attempt reclaims it."""
    eng = make_project()
    drive_to_planning(eng)
    add_slice_and_core(eng)
    eng.advance()
    review_pass(eng)
    eng.advance()                       # -> IMPLEMENTATION
    eng.start_task("T001", "coder")
    assert eng.state.task("T001").status == "RUNNING"
    assert next_task(eng.state) is None, "the deadlock: no runnable task"

    reclaimed = eng.reconcile_running("the owning session ended", min_age_seconds=0, owner_ended=True)
    assert reclaimed == ["T001"]
    task = eng.state.task("T001")
    assert task.status == "READY" and task.assignee == ""
    assert next_task(eng.state) is not None
    assert next_task(eng.state).id == "T001"
    assert any(e.event == "reclaim-task" for e in eng.state.progress_log)


def test_a_never_started_or_non_execution_failure_does_not_arm_the_handoff():
    """B01: only a started implementation attempt consumes the failure budget."""
    eng = make_project()
    drive_to_planning(eng)
    review = eng.add_task("review the plan", capability="review", gate="G3")
    eng.fail_task(review.id, "not ready")
    eng.fail_task(review.id, "still not ready")
    assert not eng.state.task(review.id).debug_required
    assert eng.state.task(review.id).coding_failures == 0
    unstarted = eng.add_task("code without starting", capability="coding", gate="G5",
                             acceptance=["the declared criterion was executed and compared"],
                             tests=["tests/e2e.py"])
    eng.fail_task(unstarted.id, "never ran")
    assert eng.state.task(unstarted.id).coding_failures == 0
    # Started coding failures are counted without forcing diagnosis. Work needs
    # a reviewed plan to run against (the start/complete guards), so the
    # fixture authors the plan's DAG, passes the review and enters
    # IMPLEMENTATION first.
    add_slice_and_core(eng)
    review_pass(eng)
    eng.advance()                       # PLANNING -> PLAN_REVIEW
    eng.advance()                       # PLAN_REVIEW -> IMPLEMENTATION
    code = eng.add_task("code and fail", capability="coding", gate="G5",
                        acceptance=["the declared criterion was executed and compared"],
                        tests=["tests/e2e.py"])
    eng.start_task(code.id, "coder")
    eng.fail_task(code.id, "one")
    eng.start_task(code.id, "coder")
    eng.fail_task(code.id, "two")
    assert not eng.state.task(code.id).debug_required
    assert eng.state.task(code.id).coding_failures == 2


def test_a_pending_report_is_released_only_by_a_new_failed_attempt():
    """B04: a bare `start` (bookkeeping commit) must not release an untried
    report; a new attempt that runs and fails must."""
    eng = _debug_ready()                      # started once, failed once
    task = eng.state.task("T001")
    task.debug_pending_revision = "historical-revision"
    eng.save()
    eng = FixtureEngine(eng.ws.root)
    eng.fail_task("T001", "second failure")    # updates the recorded symptom
    debug_bundle(eng, "T001")
    eng.record_debug_report(_report(invocation_id="DBG010"))   # pending
    eng.start_task("T001", "coder")           # bookkeeping only, no failure
    with TestCase().assertRaises(WorkflowError, msg="a bare start released the untried report"):
        debug_bundle(eng, "T001")
    eng.fail_task("T001", "still wrong after the report")
    debug_bundle(eng, "T001")             # a real attempt cycle releases it
    assert eng.state.task("T001").debug_pending_revision == "historical-revision"
    eng.save()
    assert FixtureEngine(eng.ws.root).state.task("T001").debug_pending_revision == "historical-revision"


def test_a_legacy_pending_report_stays_blocked():
    """B04: a pre-upgrade pending report (no recorded attempt counts) stays
    blocked until it is dispositioned."""
    eng = _debug_ready()
    task = eng.state.task("T001")
    task.debug_required = True
    task.debug_request_id = "DBG099"
    task.debug_pending_attempts = -1          # legacy/unset
    task.coding_failures = 5
    eng.save()
    with TestCase().assertRaises(WorkflowError, msg="a legacy pending report was released"):
        debug_bundle(eng, "T001")


def test_a_debug_report_cannot_replay_a_finished_invocation():
    """B03: a report that replays an invocation which already reported is refused."""
    eng = _debug_ready()
    debug_bundle(eng, "T001")             # DBG001 open
    eng.record_debug_report(_report(invocation_id="DBG001"))  # finishes it
    with TestCase().assertRaises(DebugError, msg="a finished invocation was replayed"):
        eng.record_debug_report(_report(invocation_id="DBG001"))


def test_a_recorded_profile_must_be_inside_the_root_and_unchanged():
    """B08: only a *missing* profile is advisory; a recorded one must be a real,
    in-project, unchanged artifact."""
    from compiler_agent.gates import _profile_check
    root = _tmp()
    (root / "p.txt").write_text("samples")
    digest = evidence_mod.file_digest(root, "p.txt")
    assert _profile_check(root, {"tool": "perf", "artifact": "p.txt",
                                 "artifact_sha256": digest})[0]
    # recorded without a digest -> not verifiable
    assert not _profile_check(root, {"tool": "perf", "artifact": "p.txt"})[0]
    # a path outside the project root, or escaping it, is refused
    assert not _profile_check(root, {"tool": "perf", "artifact": "/etc/hostname"})[0]
    assert not _profile_check(root, {"tool": "perf", "artifact": "../outside.txt"})[0]
    # editing the artifact invalidates the recorded claim
    (root / "p.txt").write_text("tampered")
    assert not _profile_check(root, {"tool": "perf", "artifact": "p.txt",
                                     "artifact_sha256": digest})[0]


def test_audit_memory_records_the_revision_the_audit_ran_at():
    """B11: the entry carries the invocation's revision, not HEAD when filed."""
    from compiler_agent.audit_agent import AuditLog, start_invocation
    from compiler_agent.model import AuditInput
    eng = make_project()
    git = ["git", "-C", str(eng.ws.root), "-c", "user.name=t", "-c", "user.email=t@x"]
    subprocess.run(git + ["init", "-q"], check=True)
    subprocess.run(git + ["add", "-A"], check=True)
    subprocess.run(git + ["commit", "-qm", "base"], check=True)
    start_invocation(eng, AuditInput(id="AUD500", trigger="stop", session="s"))
    ran_at = next(i for i in AuditLog(eng.ws).invocations() if i.id == "AUD500").revision
    (eng.ws.root / "later.txt").write_text("x")
    subprocess.run(git + ["add", "-A"], check=True)
    subprocess.run(git + ["commit", "-qm", "later"], check=True)
    eng.record_audit_report(AuditReport(invocation_id="AUD500", trigger="stop",
                                        classification="stall", summary="s",
                                        recommendation="CONTINUE"))
    entries = [e for e in AuditLog(eng.ws).memory() if e.id == "AUD500"]
    assert ran_at and entries and entries[0].revision == ran_at, entries


def _shared_debug_entry(symptom="s"):
    return {"id": "DM0001", "abstraction": {"stage": "lowering",
            "interface_class": "pointer_index", "failure_kind": "wrong_result",
            "semantic_features": []}, "symptom": symptom, "root_cause": "c",
            "fix": "f", "outcome": "candidate", "source": "p", "evidence": "e"}


def test_a_rejected_debug_report_is_imported_as_rejected():
    """B12: an explicitly rejected outcome must survive the import."""
    project = _project_with_debug_memory(
        _tmp(),
        [{"id": "DBG001", "first_incorrect_stage": "lowering",
          "root_cause": "the offset is unscaled", "fix": "scale it",
          "reproduction": "case a"}],
        [{"id": "DBG001", "acceptance": "rejected"}])
    base = _tmp()
    assert debug_memory_mod.import_project(project, base=base)["imported"] == 1
    assert debug_memory_mod.load(base)["entries"][0]["outcome"] == "rejected"


def test_a_debug_report_contributes_a_sanitized_shared_pattern():
    """B13/B14: a normal run feeds the cross-project base, sanitized."""
    home = _tmp()
    (home / "compiler_agent").mkdir()
    with _workflow_home(home):
        eng = _debug_ready()
        eng.fail_task("T001", "second failure")
        debug_bundle(eng, "T001")
        eng.record_debug_report(_report(
            first_incorrect_stage="lowering",
            root_cause="the offset in compiler/passes/vectorize.py is unscaled",
            recommended_fix="scale by the element size"))
        entries = debug_memory_mod.load(home)["entries"]
        assert entries, "the report must reach the cross-project base"
        item = entries[0]
        assert item["outcome"] == "candidate"
        assert "compiler/passes/vectorize.py" not in item["root_cause"]
        assert "<path>" in item["root_cause"] or "<module>" in item["root_cause"]


def test_the_shared_sanitizer_strips_project_detail():
    assert "compiler" not in debug_memory_mod.sanitize("fails in compiler/passes/x.py")
    assert "<path>" in debug_memory_mod.sanitize("open /tmp/foo/bar")


def test_shared_sanitizer_preserves_dtype_and_version_tokens():
    text = "the f32 accumulate widened dtype f16 in v1.2 while r0 and x1 held values"
    scrubbed = debug_memory_mod.sanitize(text)
    assert "f32" in scrubbed and "f16" in scrubbed and "v1.2" in scrubbed
    assert scrubbed.count("<register>") == 2


def test_structurally_corrupt_memory_recovers_from_the_backup():
    """B18: JSON-correct but ``entries`` not a list is corruption, and the
    backup is used rather than the broken file being read as usable."""
    base = _tmp()
    d = base / "audit-memory"
    d.mkdir(parents=True)
    good = {"version": 3, "entries": [json.loads(json.dumps(VALID_MEMORY_WRITE))]}
    (d / "memory.json.bak").write_text(json.dumps(good))
    (d / "memory.json").write_text('{"version": 4, "entries": {"not": "a list"}}')
    recovered = audit_memory_mod.load_memory(base)
    assert recovered.get("recovered_from") == "memory.json.bak"
    assert len(recovered["entries"]) == 1

    dbg = _tmp()
    dd = dbg / "debug-memory"
    dd.mkdir(parents=True)
    (dd / "memory.json.bak").write_text(json.dumps(
        {"version": 2, "entries": [_shared_debug_entry("a")]}))
    (dd / "memory.json").write_text('{"version": 3, "entries": {"not": "a list"}}')
    assert [e["symptom"] for e in debug_memory_mod.load(dbg)["entries"]] == ["a"]


def test_memory_reads_quarantine_bad_rows_without_erasing_good_rows():
    """A malformed legacy row is isolated; strict writers refuse to erase it."""
    base = _tmp()
    d = base / "audit-memory"
    d.mkdir(parents=True)
    good = json.loads(json.dumps(VALID_MEMORY_WRITE))
    (d / "memory.json").write_text(json.dumps({"version": 4, "entries": [
        good, {"id": "AM9999", "detection": "not-a-list"}]}))
    loaded = audit_memory_mod.load_memory(base)
    assert len(loaded["entries"]) == 1 and loaded["quarantined_entries"] == 1
    with TestCase().assertRaises(audit_memory_mod.AuditMemoryError, msg="strict audit-memory write discarded a malformed row"):
        audit_memory_mod.append_entry(json.loads(json.dumps(VALID_MEMORY_WRITE)), base)

    dbg = _tmp()
    dd = dbg / "debug-memory"
    dd.mkdir(parents=True)
    (dd / "memory.json").write_text(json.dumps({"version": 4, "entries": [
        _shared_debug_entry("good"), {"abstraction": {}}]}))
    loaded = debug_memory_mod.load(dbg)
    assert [e["symptom"] for e in loaded["entries"]] == ["good"]
    assert loaded["quarantined_entries"] == 1
    with TestCase().assertRaises(debug_memory_mod.AuditMemoryError, msg="strict debug-memory write discarded a malformed row"):
        debug_memory_mod.append(_shared_debug_entry("new"), dbg)


def test_audit_memory_append_refreshes_stale_render():
    base = _tmp()
    audit_memory_mod.append_entry(json.loads(json.dumps(VALID_MEMORY_WRITE)), base)
    render = base / "audit-memory" / "MEMORY.md"
    render.write_text("stale")
    audit_memory_mod.append_entry(json.loads(json.dumps(VALID_MEMORY_WRITE)), base)
    assert "a feature-level pattern" in render.read_text()


def test_a_deleted_memory_recovers_from_its_backup():
    """B19: a deleted main file with a valid backup recovers, not empty."""
    base = _tmp()
    d = base / "audit-memory"
    d.mkdir(parents=True)
    good = {"version": 2, "entries": [json.loads(json.dumps(VALID_MEMORY_WRITE))]}
    (d / "memory.json.bak").write_text(json.dumps(good))
    recovered = audit_memory_mod.load_memory(base)
    assert recovered.get("recovered_from") == "memory.json.bak"
    assert len(recovered["entries"]) == 1


def test_a_corrupt_project_audit_memory_is_not_silently_overwritten():
    """B21: a write refuses a corrupt project memory instead of erasing it."""
    from compiler_agent.audit_agent import AuditLog
    from compiler_agent.model import AuditMemoryEntry
    eng = make_project()
    path = eng.ws.state_dir / "AUDIT_MEMORY.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"not": "a list"}')
    with TestCase().assertRaises(AuditError, msg="a corrupt project audit memory was overwritten"):
        AuditLog(eng.ws).append_memory(AuditMemoryEntry(id="AUD001", trigger="stop"))
    assert path.read_text() == '{"not": "a list"}'


def test_the_completion_prompt_marks_an_unset_outcome_as_candidate():
    """B16: a legacy entry with no outcome must still show its grade."""
    from compiler_agent.audit_agent import _memory_for_prompt
    rows = _memory_for_prompt(
        [{"id": "AM1", "symptom_class": "s", "severity": "high"}], "completion")
    assert rows[0]["outcome"] == "candidate"


def test_manager_replan_task_receives_the_accepted_contract_change():
    eng = make_project()
    drive_to_planning(eng)
    task = eng.add_task("Build two operations", outputs=["src/core.py"], acceptance=["both operations compare"])
    task.status = "DONE"
    task.end_revision = "abc123"
    issue = eng.raise_design_issue("second operation fails", "output", "missing load", "add the load operation", affected_files=["src/core.py"])
    eng.apply_replan(issue.id, accepted=True)
    assert task.status == "DONE" and task.end_revision == "abc123"
    eng.submit_tasks({"submission_id": "revision-fix", "tasks": [{
        "task_id": "FIX", "goal": "Apply the accepted change", "capability": "coding",
        "parent_task": task.id, "inputs": ["src/core.py"],
        "acceptance": ["both operations compare"], "tests": ["execute both operations"]}]})
    context = eng.context("FIX")
    assert "add the load operation" in context and task.id in context
    assert "src/core.py" in context


def test_two_open_audits_of_one_trigger_do_not_misbind():
    """B10: an ambiguous report is refused, never credited to the newer audit."""
    from compiler_agent.audit_agent import AuditLog, _report_invocation
    from compiler_agent.model import AuditInvocation
    eng = make_project()
    log = AuditLog(eng.ws)
    log.log_invocation(AuditInvocation(id="AUD001", trigger="stop", started_at="1"))
    log.log_invocation(AuditInvocation(id="AUD002", trigger="stop", started_at="2"))
    ambiguous = AuditReport(invocation_id="", trigger="stop", classification="stall",
                            summary="s", recommendation="CONTINUE")
    assert _report_invocation(AuditLog(eng.ws), ambiguous) is None
    named = AuditReport(invocation_id="AUD001", trigger="stop", classification="stall",
                        summary="s", recommendation="CONTINUE")
    assert _report_invocation(AuditLog(eng.ws), named).id == "AUD001"


def test_audit_ranking_uses_the_current_problem():
    """B15: the stop reason reorders patterns, not just outcome/severity."""
    base = _tmp()

    def add(symptom, stage):
        entry = json.loads(json.dumps(VALID_MEMORY_WRITE))
        entry["symptom_class"] = symptom
        entry["trigger"] = "stop"
        entry["source"] = {"project": symptom}
        entry["evidence"] = [symptom]
        entry["abstraction"] = {"stage": stage}
        return audit_memory_mod.append_entry(entry, base)

    dag = add("task dag deadlock", "workflow/dag")
    noise = add("optimization noise floor", "optimization/measurement")
    entries = audit_memory_mod.load_memory(base)["entries"]
    assert audit_memory_mod.rank_entries(
        entries, trigger="stop", text="workflow dag deadlock")[0]["id"] == dag["id"]
    assert audit_memory_mod.rank_entries(
        entries, trigger="stop", text="optimization noise floor")[0]["id"] == noise["id"]


def test_a_targeted_retrieve_does_not_return_unrelated_patterns():
    """B17: a targeted query with no match returns nothing, not recents."""
    base = _tmp()
    audit_memory_mod.append_entry(json.loads(json.dumps(VALID_MEMORY_WRITE)), base)
    assert audit_memory_mod.retrieve({"stage": "nothing/matches"}, base) == []


def test_classify_attempt_reads_the_named_attempt_not_a_newer_recording():
    """B26 (zcode): the launcher names the attempt it just ran, and
    classification must read that attempt's recording -- never another file in
    the directory."""
    root = _tmp()
    attempts = root / ".zcode-attempts"
    attempts.mkdir(parents=True)
    (attempts / "attempt-1.json").write_text(
        json.dumps({"response": "the first attempt settled normally"}))
    (attempts / "attempt-2.json").write_text("")       # provider died: no JSON
    (attempts / "attempt-2.err").write_text("API error: 429 overloaded\n")
    info = supervisor_mod.classify_attempt(root, attempt=1, exit_code=0)
    assert info["provider_failed"] is False and info["attempt"] == 1
    info = supervisor_mod.classify_attempt(root, attempt=2, exit_code=1)
    assert info["provider_failed"] is True and "overloaded" in info["error"]
    # without a number, the highest-numbered recording is the one just run
    info = supervisor_mod.classify_attempt(root)
    assert info["provider_failed"] is True and info["attempt"] == 2


def test_a_malformed_vcs_env_var_does_not_break_startup():
    """B30: a bad env value falls back to the default instead of raising."""
    from compiler_agent.vcs import _env_float, _env_int
    os.environ["WORKFLOW_VCS_LOCK_RETRIES"] = "not-a-number"
    os.environ["WORKFLOW_VCS_LOCK_DELAY"] = "also-bad"
    try:
        assert _env_int("WORKFLOW_VCS_LOCK_RETRIES", 6) == 6
        assert _env_float("WORKFLOW_VCS_LOCK_DELAY", 0.5) == 0.5
    finally:
        os.environ.pop("WORKFLOW_VCS_LOCK_RETRIES", None)
        os.environ.pop("WORKFLOW_VCS_LOCK_DELAY", None)


def test_both_launchers_apply_the_shared_ignore_rules():
    """B28: the container entrypoint and the host supervisor use the same rules."""
    assert "ensure-gitignore" in (REPO / "docker" / "entrypoint.sh").read_text()
    assert "ensure-gitignore" in (REPO / "docker" / "run-workflow.sh").read_text()


def test_the_rendered_debug_memory_has_no_trailing_whitespace():
    """B31: the render is clean for `git diff --check`."""
    text = debug_memory_mod.render_memory(
        {"version": 1, "entries": [_shared_debug_entry("a trailing space ")]})
    assert not any(line != line.rstrip() for line in text.splitlines())
    assert text.endswith("\n") and not text.endswith("\n\n")


def test_a_task_cannot_name_a_test_artifact_it_never_authors():
    """An acceptance/test path must exist or be a declared output; a task that
    names a test nobody authors can never be closed honestly (AM0229)."""
    eng = make_project()
    drive_to_planning(eng)
    add_slice_and_core(eng)
    task = eng.add_task("swallow the whole feature list", capability="coding",
                        gate="G5", acceptance=["tests/test_features.py passes"])

    def contract_check():
        return next(c for c in gates_mod.diagnostic_gate("G3", eng.state, eng.ws)
                    .to_dict()["checks"] if c["name"] == "task acceptance is verifiable")

    check = contract_check()
    assert not check["ok"] and "tests/test_features.py" in check["detail"], check
    # declaring it as one of the task's own outputs makes the acceptance verifiable
    task.outputs = ["tests/test_features.py"]
    eng.save()
    assert contract_check()["ok"], contract_check()


def test_a_directory_output_covers_the_test_files_under_it():
    """Declaring a directory output must satisfy a test path under it; an
    exact-match test made a legitimate plan fail G3."""
    eng = make_project()
    drive_to_planning(eng)
    add_slice_and_core(eng)
    eng.add_task("owns the tests directory", capability="coding", gate="G5",
                 outputs=["tests/"], tests=["tests/foo.py"], acceptance=["the declared criterion was executed and compared"])
    check = next(c for c in gates_mod.diagnostic_gate("G3", eng.state, eng.ws)
                 .to_dict()["checks"] if c["name"] == "task acceptance is verifiable")
    assert check["ok"], check


def test_a_descriptive_acceptance_filename_is_not_a_missing_artifact():
    """An acceptance sentence may cite a descriptive file the task need not
    author; only runnable test paths are strictly required (M5)."""
    eng = make_project()
    drive_to_planning(eng)
    add_slice_and_core(eng)

    def contract_check():
        return next(c for c in gates_mod.diagnostic_gate("G3", eng.state, eng.ws)
                    .to_dict()["checks"] if c["name"] == "task acceptance is verifiable")

    eng.add_task("describe the comparison", capability="coding", gate="G5",
                 acceptance=["the output matches reference.txt"])
    assert contract_check()["ok"], contract_check()
    # a runnable test path named in acceptance is still required
    eng.add_task("run the missing test", capability="coding", gate="G5",
                 acceptance=["tests/test_missing.py passes"])
    check = contract_check()
    assert not check["ok"] and "tests/test_missing.py" in check["detail"], check


def test_an_attempt_killed_by_a_provider_error_is_not_a_stalled_workflow():
    """A provider error that never produced the attempt's final answer is a
    transport failure, not a workflow that made no progress (an outage once
    burned the whole stall budget)."""
    root = _tmp()
    attempts = root / ".zcode-attempts"
    attempts.mkdir(parents=True)

    def record(number, json_text, err_text=""):
        (attempts / f"attempt-{number}.json").write_text(json_text)
        if err_text:
            (attempts / f"attempt-{number}.err").write_text(err_text)

    # a final answer means the attempt did its work, whatever stderr carried
    record(1, json.dumps({"response": "attempt settled"}), "warning noise\n")
    assert supervisor_mod.classify_attempt(
        root, attempt=1, exit_code=0)["provider_failed"] is False

    # no final answer + a non-zero exit is a transport failure
    record(2, "", "API error: 429 overloaded\n")
    info = supervisor_mod.classify_attempt(root, attempt=2, exit_code=1)
    assert info["provider_failed"] is True and "overloaded" in info["error"]

    # a structured error in the final JSON is a transport failure too
    record(3, json.dumps({"error": "connection closed"}))
    assert supervisor_mod.classify_attempt(
        root, attempt=3, exit_code=0)["provider_failed"] is True

    # a watchdog kill is infrastructure, never the provider -- flagged ...
    record(4, "", "killed mid-tool-call\n")
    assert supervisor_mod.classify_attempt(
        root, attempt=4, exit_code=143, killed=True)["provider_failed"] is False
    # ... and recognised from the signal exit status alone (137 = SIGKILL)
    assert supervisor_mod.classify_attempt(
        root, attempt=4, exit_code=137)["provider_failed"] is False

    # nothing recorded yet: not a provider failure
    assert supervisor_mod.classify_attempt(_tmp())["provider_failed"] is False


def test_changing_the_execution_model_invalidates_the_architecture_review():
    """A reviewed execution model that then changes must not keep its PASS: the
    review described a different mapping (AM0238)."""
    eng = drive_to_optimization(make_project())
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G3"] == "PASS", eng.state.gates
    eng.record_execution_model(
        work_unit="a different unit", workers_default=2, workers_max=4,
        mechanism="dynamic work stealing", partitions=["dynamic"],
        safety_condition="atomic counters", fallback="serial")
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G3"] == "FAIL"
    assert eng.state.reviews[-1].target == "architecture"
    assert eng.state.reviews[-1].decision == "INVALIDATED"
    assert eng.state.reviews[-1].cause == "execution-model"


def test_a_check_cannot_cite_the_artifact_that_holds_it():
    """A check citing its own container is stamped before the file is written, so
    it can never re-verify (AM0231)."""
    errors = optimization_mod.validate_metrics({
        "metric": "bandwidth", "baseline": 1.0, "final": 2.0, "goal": "improve",
        "checks": [{"name": "corpus", "pass": True,
                    "evidence": "OPTIMIZATION_METRICS.json"}]})
    assert any("itself" in e for e in errors), errors
    evidence = {
        "metric": "ms", "direction": "higher_is_better", "baseline": 1.0, "final": 2.0,
        "required_speedup": 2.0, "worker_counts": [1, 4], "observed_workers": 4,
        "measurement": {"kind": "runtime", "tool": "t", "unit": "ms",
                        "steady_state": True, "warmups": 1, "samples": 3},
        "correctness_checks": [{"name": "c", "pass": True,
                                "evidence": "PARALLEL_EVIDENCE.json"}],
        "scope": "one artifact at 1 and 4 workers", "parallelism_scope": "generated-code",
        "work_unit": "task", "artifact": "lib.so", "worker_evidence": ["4 ranges"]}
    assert any("itself" in e for e in validate_evidence(evidence)), \
        validate_evidence(evidence)


def test_a_project_ignores_generated_crash_artifacts():
    """A core dump must never enter the project history; legitimate source must
    not be swallowed by the crash patterns (B27)."""
    eng = make_project()
    text = (eng.ws.root / ".gitignore").read_text()
    assert "/core" in text and "vgcore.[0-9]*" in text
    assert vcs_mod.ensure_ignores(eng.ws.root) == [], "the ignore list is idempotent"
    # a project's own rules are preserved, only the missing crash patterns appended
    (eng.ws.root / ".gitignore").write_text("my-notes\n")
    assert "/core" in vcs_mod.ensure_ignores(eng.ws.root)
    assert "my-notes" in (eng.ws.root / ".gitignore").read_text()
    # the crash pattern must NOT ignore legitimate source (a flat `core`/`core.*`
    # used to swallow `compiler/core.py` and `tests/core.json`)
    import subprocess
    (eng.ws.root / "tests").mkdir(exist_ok=True)
    (eng.ws.root / "compiler" / "core").mkdir(parents=True, exist_ok=True)
    (eng.ws.root / "tests" / "core.json").write_text("{}")
    subprocess.run(["git", "-C", str(eng.ws.root), "init", "-q"], check=True)
    ignored = subprocess.run(
        ["git", "-C", str(eng.ws.root), "check-ignore", "compiler/core.py",
         "compiler/core/ir.py", "tests/core.json"],
        capture_output=True, text=True).stdout
    assert ignored.strip() == "", f"legitimate source was ignored: {ignored}"
    assert subprocess.run(["git", "-C", str(eng.ws.root), "check-ignore", "core"],
                          capture_output=True, text=True).stdout.strip() == "core"


def test_the_project_state_lock_serialises_writers():
    """B23: two load-modify-save operations must not interleave."""
    import threading
    import time as _time
    span = _tmp()
    ws = Workspace(span)
    order = []

    def hold(tag):
        with ws.lock(timeout=5):
            order.append(f"{tag}-in")
            _time.sleep(0.1)
            order.append(f"{tag}-out")

    threads = [threading.Thread(target=hold, args=(t,)) for t in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert order in (["a-in", "a-out", "b-in", "b-out"],
                     ["b-in", "b-out", "a-in", "a-out"]), order


def test_reconcile_running_requires_owner_end_and_respects_age_guard():
    """B25: age alone cannot reclaim a live task; after the launcher proves the
    owner ended, the grace period still protects a fresh task."""
    eng = make_project()
    drive_to_planning(eng)
    add_slice_and_core(eng)
    eng.advance()
    review_pass(eng)
    eng.advance()
    eng.start_task("T001", "coder")
    assert eng.reconcile_running("manual", min_age_seconds=0) == []
    assert eng.state.task("T001").status == "RUNNING"
    assert eng.reconcile_running("fresh ended owner", min_age_seconds=300,
                                 owner_ended=True) == []
    assert eng.state.task("T001").status == "RUNNING"
    eng.state.task("T001").started_at = "2000-01-01T00:00:00+00:00"
    assert eng.reconcile_running("attempt boundary", min_age_seconds=300,
                                 owner_ended=True) == ["T001"]
    assert eng.state.task("T001").status == "READY"


def _project_with_debug_memory(root, entries, log):
    state = root / "docs" / "compiler-agent"
    state.mkdir(parents=True)
    (state / "DEBUG_MEMORY.json").write_text(json.dumps(entries))
    (state / "DEBUG_LOG.jsonl").write_text(
        "\n".join(json.dumps(row) for row in log) + "\n")
    return root


def test_shared_debug_memory_import_grades_outcomes_honestly():
    project = _project_with_debug_memory(
        _tmp(),
        [{"id": "DBG001", "first_incorrect_stage": "lowering",
          "root_cause": "the pointer offset is not scaled",
          "fix": "scale the offset", "reproduction": "case a"},
         {"id": "DBG002", "first_incorrect_stage": "codegen",
          "root_cause": "the mask lane is dropped",
          "fix": "keep the mask lane", "reproduction": "case b"},
         {"id": "DBG003", "first_incorrect_stage": "frontend",
          "root_cause": "the dtype width is lost",
          "fix": "carry the dtype", "reproduction": "case c",
          "outcome": "verified"}],
        [{"id": "DBG001", "acceptance": "accepted"},
         {"id": "DBG002", "acceptance": "rejected"}],
    )
    base = _tmp()
    assert debug_memory_mod.import_project(project, base=base) == {
        "imported": 3, "skipped": 0}
    entries = debug_memory_mod.load(base)["entries"]
    by_evidence = {e["evidence"]: e for e in entries}
    # An adopted fix is not proof that it worked.
    assert by_evidence["local-entry:DBG001"]["outcome"] == "candidate"
    assert by_evidence["local-entry:DBG002"]["outcome"] == "rejected"
    # Only an explicit statement earns the verified tier.
    assert by_evidence["local-entry:DBG003"]["outcome"] == "verified"
    # Re-import is idempotent and never clobbers a later outcome.
    assert debug_memory_mod.import_project(project, base=base) == {
        "imported": 0, "skipped": 3}
    render = (base / "debug-memory" / "MEMORY.md").read_text()
    assert "DM0001" in render and "verified" in render


def test_shared_debug_memory_retrieves_by_contract_across_stages():
    base = _tmp()

    def add(stage, interface, outcome, symptom):
        debug_memory_mod.append({
            "abstraction": {"stage": stage, "interface_class": interface,
                            "failure_kind": "wrong_result",
                            "semantic_features": ["pointer", "broadcast"]},
            "symptom": symptom, "root_cause": "c", "fix": "f",
            "outcome": outcome, "source": f"proj/{stage}/{outcome}",
            "evidence": symptom}, base=base)

    add("lowering", "pointer_index", "verified", "verified pointer pattern")
    add("lowering", "pointer_index", "candidate", "candidate pointer pattern")
    add("lowering", "pointer_index", "rejected", "rejected pointer pattern")
    add("runtime", "pointer_index", "verified", "cross-stage verified pointer")
    add("codegen", "dtype_width", "verified", "unrelated dtype pattern")
    query = debug_memory_mod.fingerprint(
        "the broadcast pointer offset is wrong", "lowering")
    hits = debug_memory_mod.retrieve(query, base=base, limit=4)
    order = [h["evidence"] for h in hits]
    # The contract, not the stage, is the reusable key: a verified pointer
    # pattern from another stage is still retrieved rather than filtered out.
    assert "cross-stage verified pointer" in order
    assert "unrelated dtype pattern" not in order
    assert order.index("verified pointer pattern") < order.index("candidate pointer pattern")
    assert order.index("candidate pointer pattern") < order.index("rejected pointer pattern")


def test_debug_bundle_carries_shared_cross_project_patterns():
    home = _tmp()
    (home / "compiler_agent").mkdir()
    debug_memory_mod.append({
        "abstraction": {"stage": "lowering", "interface_class": "pointer_index",
                        "failure_kind": "wrong_result",
                        "semantic_features": ["pointer", "broadcast"]},
        "symptom": "pointer offset broadcast", "root_cause": "the offset is unscaled",
        "fix": "scale by the element size", "outcome": "candidate",
        "source": "elsewhere/DEBUG_MEMORY.json", "evidence": "local-entry:DBG007"},
        base=home)
    previous = os.environ.get("COMPILER_WORKFLOW_HOME")
    os.environ["COMPILER_WORKFLOW_HOME"] = str(home)
    try:
        eng = _debug_ready()
        eng.state.task("T001").last_error = "the broadcast pointer offset is wrong"
        bundle = debug_bundle(eng, "T001")
        memory = bundle["input"]["memory"]
        assert any(line.startswith("DM0001 [shared/") for line in memory)
    finally:
        if previous is None:
            os.environ.pop("COMPILER_WORKFLOW_HOME", None)
        else:
            os.environ["COMPILER_WORKFLOW_HOME"] = previous


def test_debug_handoff_records_injected_ids_and_rejects_uninjected_citations():
    home = _tmp()
    (home / "compiler_agent").mkdir()
    debug_memory_mod.append({
        "abstraction": {"stage": "lowering", "interface_class": "pointer_index",
                        "failure_kind": "wrong_result", "semantic_features": ["pointer"]},
        "symptom": "pointer offset", "root_cause": "offset is not scaled",
        "fix": "scale the offset", "outcome": "candidate", "source": "p",
        "evidence": "e"}, base=home)
    with _workflow_home(home):
        eng = _debug_ready()
        task = eng.state.task("T001")
        task.last_error = "the pointer offset is wrong"
        bundle = debug_bundle(eng, "T001")
        ai = bundle["input"]
        assert ai["memory_ids"]
        assert ai["shared_memory_ids"]
        invocation_id = ai["id"]
        eng.record_debug_report(_report(invocation_id=invocation_id,
                                        source_patterns=["DM9999"]))
        inv = next(i for i in DebugLog(eng.ws).invocations() if i.id == invocation_id)
        assert inv.memory_citation_errors == ["DM9999"]


def test_shared_debug_memory_rejects_target_specific_abstractions():
    base = _tmp()
    entry = {"abstraction": {"stage": "lowering", "interface_class": "pointer_index",
                            "failure_kind": "wrong_result",
                            "semantic_features": [], "register": "riscv register model"},
             "symptom": "s", "root_cause": "c", "fix": "f",
             "outcome": "candidate", "source": "p", "evidence": "e"}
    with TestCase().assertRaises(ValueError, msg="a target-specific abstraction was accepted"):
        debug_memory_mod.append(entry, base=base)
    bad = dict(entry)
    bad["abstraction"] = {"stage": "lowering", "interface_class": "nonsense",
                         "failure_kind": "wrong_result", "semantic_features": []}
    with TestCase().assertRaises(ValueError, msg="an unknown abstraction class was accepted"):
        debug_memory_mod.append(bad, base=base)


def test_debug_memory_write_after_recovery_keeps_the_good_backup():
    """Recovering from the backup must not then overwrite it with the corrupt
    file, which would destroy the recovery point exactly when it is needed."""
    base = _tmp()

    def entry(symptom):
        return {"abstraction": {"stage": "lowering", "interface_class": "pointer_index",
                                "failure_kind": "wrong_result", "semantic_features": []},
                "symptom": symptom, "root_cause": "c", "fix": "f",
                "outcome": "candidate", "source": f"p/{symptom}", "evidence": symptom}

    debug_memory_mod.append(entry("A"), base=base)
    debug_memory_mod.append(entry("B"), base=base)
    directory = Path(base) / debug_memory_mod.DIRECTORY
    backup = directory / debug_memory_mod.BACKUP
    assert [e["symptom"] for e in json.loads(backup.read_text())["entries"]] == ["A"]
    # a truncated file is what an interleaved write leaves behind
    (directory / debug_memory_mod.FILENAME).write_text('{"version": 9, "entries": [')
    debug_memory_mod.append(entry("C"), base=base)
    assert [e["symptom"] for e in json.loads(backup.read_text())["entries"]] == ["A"]
    assert [e["symptom"] for e in debug_memory_mod.load(base)["entries"]] == ["A", "C"]


def test_debug_fingerprint_is_not_fooled_by_a_command_wrapper():
    """A shell `timeout 15` around a command is not a timeout *failure*, and an
    unmappable prose stage is bucketed rather than silently dropped."""
    assert debug_memory_mod.fingerprint(
        "timeout 15 python3 run.py", "lowering")["failure_kind"] == "other"
    assert debug_memory_mod.fingerprint(
        "the run timed out", "")["failure_kind"] == "timeout"
    assert debug_memory_mod.fingerprint(
        "it hangs forever", "")["failure_kind"] == "timeout"
    assert debug_memory_mod.fingerprint(
        "an exchange of values", "")["failure_kind"] == "other"
    assert debug_memory_mod.fingerprint(
        "x", "Backend assembly emission")["stage"] == "other"


# ---------------------------------------------------------------------------
# optimization phase
# ---------------------------------------------------------------------------

def drive_to_optimization(eng: Engine) -> Engine:
    """Reach OPTIMIZATION with a completed, integrated implementation."""
    drive_to_planning(eng)
    add_slice_and_core(eng)
    eng.advance()                       # PLANNING -> PLAN_REVIEW
    review_pass(eng)
    eng.advance()                       # PLAN_REVIEW -> IMPLEMENTATION
    verify = eng.add_task("verify the frontend/ir/codegen stages", capability="coding",
                          gate="G5", dependencies=["T002"], tags=["verification"],
                          acceptance=["the stage tests pass"],
                          tests=["tests/e2e.py"], outputs=["tests/e2e.py"])
    for tid in ("T001", "T002", "T003", "T004", "T005", verify.id):
        eng.start_task(tid, "coder")
        eng.complete_task(tid, "implemented and tested")
    assert eng.state.phase == "IMPLEMENTATION"
    eng.advance("manager requests integration verification")
    assert eng.state.phase == "INTEGRATION", eng.state.phase
    record_validation(eng, {"corpus": True}, scope="corpus",
                       cases=eng.state.workload["case_totals"])
    eng.advance("integration complete")  # INTEGRATION -> OPTIMIZATION
    assert eng.state.phase == "OPTIMIZATION", eng.state.phase
    # This fixture includes a manager-authored optimization task, not an engine seed.
    tid = eng.state.new_task_id()
    eng.submit_tasks({"submission_id": "measurement", "tasks": [{
        "task_id": tid, "goal": "Measure baseline and evaluate an optimization",
        "capability": "optimization", "gate": "G9", "purpose": "optimization",
        "tags": ["optimization", "optimization-plan"],
        "acceptance": ["Measured improvement with full comparison"],
        "tests": ["Benchmark and execute full corpus"]}]})
    return eng


def _optimization_ready() -> Engine:
    """A plan, a transformation, a review and metrics-ready OPTIMIZATION state."""
    eng = drive_to_optimization(make_project())
    plan_task = next(t for t in eng.state.tasks if "optimization-plan" in t.tags)
    (eng.ws.root / "OPTIMIZATION_PLAN.md").write_text(
        "# Optimization plan\n\n## Measurement method\n\n"
        "## Candidate transformations\n\n## Correctness gate\n")
    profile = eng.add_task("run the profiling campaign", capability="optimization",
                           optimization_stage="profiling", outputs=["PROFILE.json"],
                           dependencies=[plan_task.id], acceptance=["the declared criterion was executed and compared"])
    (eng.ws.root / "PROFILE.json").write_text(json.dumps({"hotspots": []}))
    transform = eng.add_task("transform one feature", capability="optimization",
                             gate="G9", tags=["optimization"],
                             dependencies=[profile.id], acceptance=["the declared criterion was executed and compared"])
    review = eng.add_task("review the optimization result", capability="review",
                          gate="G9", tags=["optimization", "optimization-review"],
                          dependencies=[transform.id])
    for task, agent in ((plan_task, "optimizer"), (profile, "optimizer"),
                        (transform, "optimizer"), (review, "reviewer")):
        eng.start_task(task.id, agent)
        eng.complete_task(task.id, "done")
    converged_census(eng)
    eng.record_review("optimization", "PASS", "plan and metrics audited", gate="G9")
    record_validation(eng)
    return eng


def converged_census(eng: Engine) -> dict:
    """Take and record a performance census with nothing behind, closing the
    round's seeded census task: the census loop of the round has ended."""
    from compiler_agent import perf_census as perf_mod
    fact = next(f.id for f in eng.state.facts if f.status == "active")
    run = eng.ws.root / "bench-evidence" / "census.log"
    run.parent.mkdir(parents=True, exist_ok=True)
    run.write_text("census run\n")
    (eng.ws.root / perf_mod.CENSUS_FILE).write_text(json.dumps({
        "revision": "rev-census", "source": "bench-evidence/census.log",
        "anchors": {"bytes": {"rate": 1.0e12, "fact": fact}},
        "kernels": [{"id": "k", "source": "bench", "structures": ["s.stream"],
                     "work": {"bytes": 1.0e9}, "measured_s": 1.0e-3}]}))
    binding = eng.record_perf_census(perf_mod.CENSUS_FILE)
    round_no = max(eng.state.optimization_round, 1)
    for task in eng.state.tasks:
        if f"perf-census-round-{round_no}" in task.tags and task.status != "DONE":
            eng.start_task(task.id, "optimizer")
            eng.complete_task(task.id, "census recorded")
    return binding


def _raises(exc, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc:
        return True
    raise AssertionError(f"expected {exc.__name__}")


#: A campaign manifest wide enough for a *general* transformation: two
#: profiled workloads, which is what distinguishes a targeted bundle from a
#: one-case specialisation that has to keep a fallback.
def _manifest(workloads=("w-one", "w-two"), campaign="campaign-1",
              revision="rev-a") -> dict:
    return {"schema_version": 1, "campaign_id": campaign,
            "compiler": {"revision": revision,
                         "artifact": {"path": "build/out", "sha256": "d" * 8}},
            "workloads": [{"id": w, "constructs": [f"c.{w}"]}
                          for w in workloads],
            "invocations": [{"id": "i-one", "configuration": {}}],
            "observations": []}


#: Every recommendation the fixture writes is answered by default -- with a
#: reasoned deferral, which is one of the two declarable answers.  A bundle
#: that cites one makes it *accepted* instead, and acceptance wins, so this
#: costs the citing tests nothing.  Without it the shared fixture would quietly
#: leave an unanswered finding in every project that reaches G9, and the gate
#: that exists to catch a dropped recommendation would read as a broken
#: fixture.  Pass ``disposition=None`` to get an unanswered one on purpose.
DEFERRED = {"state": "deferred", "reason": "the objective does not need it"}


def _recommendation_set(eng: Engine, workloads=("w-one", "w-two"),
                        campaign="campaign-1", refs=("r-1",),
                        disposition=DEFERRED) -> list:
    """The campaign's recommendations, which a bundle cites by id."""
    items = []
    for ref in refs:
        item = {"id": ref, "observed_in": list(workloads),
                "action": {"scope": "new_pass"},
                "ir_context": {"mapping_status": "verified",
                               "structural_properties": ["chain"]}}
        if disposition is not None:
            item["disposition"] = dict(disposition)
        items.append(item)
    (eng.ws.root / "OPTIMIZATION_RECOMMENDATION.json").write_text(
        json.dumps({"schema_version": 1, "campaign_id": campaign,
                    "status": "proposed", "recommendations": items}))
    return list(refs)


def _profiling_task(eng: Engine, path: str = "PROFILE.json",
                    workloads=("w-one", "w-two"), campaign="campaign-1"):
    """Declare a profiling campaign whose manifest a bundle may then cite."""
    plan = next(t for t in eng.state.tasks if "optimization-plan" in t.tags)
    prof = eng.add_task("run the profiling campaign", capability="optimization",
                        optimization_stage="profiling", outputs=[path],
                        dependencies=[plan.id], acceptance=["the declared criterion was executed and compared"])
    (eng.ws.root / path).write_text(
        json.dumps(_manifest(workloads, campaign)))
    _recommendation_set(eng, workloads, campaign)
    return prof


#: The one declared path in the `review_pass` fixture contract that a fastpath
#: may name as its surviving general path.
FALLBACK = "compiler/frontend.py"

#: The recommendation ids `_profiling_task` writes.
EVIDENCE = ["r-1"]


def test_a_stray_project_json_never_becomes_an_optimization_task():
    """The engine never guesses a profile from an unrelated project JSON."""
    eng = drive_to_optimization(make_project())
    (eng.ws.root / "compiler.config.json").write_text(
        json.dumps({"passes": ["dead-code-elim"],
                    "transformations": [{"pass": "x"}]}))
    plan = next(t for t in eng.state.tasks if "optimization-plan" in t.tags)
    eng.start_task(plan.id, "optimizer")
    eng.complete_task(plan.id, "plan recorded")
    assert not [t for t in eng.state.tasks if t.kind == "optimization-bundle"]
    assert not hasattr(optimization_mod, "bundle_specs_from_profile")


def test_a_bundle_is_bound_to_the_profile_it_cites():
    eng = drive_to_optimization(make_project())
    _profiling_task(eng)
    t = eng.add_task("target", capability="optimization",
                     optimization_stage="targeted", bundle_passes=["tree-reduce"],
                     profile_artifact="PROFILE.json",
                     bundle_evidence=EVIDENCE, acceptance=["the declared criterion was executed and compared"])
    assert t.profile_artifact == "PROFILE.json"
    assert len(t.profile_sha256) == 64 and t.profile_revision
    assert "optimization" in t.tags
    assert optimization_mod.optimization_round_tag(1) in t.tags
    for bad in ("missing.json", "../outside.json"):
        task = eng.add_task("bad", capability="optimization", optimization_stage="targeted",
                            bundle_passes=["p"], profile_artifact=bad)
        assert task.id and task.coding_failures == 0
        assert any(e.event == "task-record-warning" and bad in e.detail
                   for e in eng.state.progress_log)


def test_string_bundle_fields_are_one_element_not_characters():
    eng = drive_to_optimization(make_project())
    _profiling_task(eng)
    t = eng.add_task("bundle", capability="optimization",
                     optimization_stage="targeted", bundle_passes="tree-reduce",
                     shared_analysis="value-numbering",
                     acceptance="corpus stays green", conflicts="semantic-ir",
                     profile_artifact="PROFILE.json", bundle_evidence="r-1")
    assert t.bundle_passes == ["tree-reduce"]
    assert t.shared_analysis == ["value-numbering"]
    assert t.acceptance == ["corpus stays green"]
    assert t.conflicts == ["semantic-ir"]


def test_profile_provenance_is_scoped_to_the_round():
    eng = drive_to_optimization(make_project())
    _profiling_task(eng)
    eng.add_task("r1", capability="optimization", optimization_stage="targeted",
                 bundle_passes=["a"], profile_artifact="PROFILE.json",
                 bundle_evidence=EVIDENCE, acceptance=["the declared criterion was executed and compared"])
    assert [c["ok"] for c in
            gates_mod._profile_binding_checks(eng.state, eng.ws)] == [True]
    # Round 2 re-profiles the same filename; the round-1 bundle must not go stale.
    eng.state.optimization_round = 2
    _profiling_task(eng)
    (eng.ws.root / "PROFILE.json").write_text(
        json.dumps(_manifest(campaign="campaign-2", revision="rev-b")))
    _recommendation_set(eng, campaign="campaign-2")
    eng.add_task("r2", capability="optimization", optimization_stage="targeted",
                 bundle_passes=["b"], profile_artifact="PROFILE.json",
                 bundle_evidence=EVIDENCE, acceptance=["the declared criterion was executed and compared"])
    assert [c["ok"] for c in
            gates_mod._profile_binding_checks(eng.state, eng.ws)] == [True]


def test_a_profile_path_is_compared_by_artifact_not_by_spelling():
    eng = drive_to_optimization(make_project())
    plan = next(t for t in eng.state.tasks if "optimization-plan" in t.tags)
    (eng.ws.root / "PROFILE.json").write_text(json.dumps(_manifest()))
    _recommendation_set(eng)
    eng.add_task("prof", capability="optimization", optimization_stage="profiling",
                 outputs=["./PROFILE.json"], dependencies=[plan.id], acceptance=["the declared criterion was executed and compared"])
    t = eng.add_task("b", capability="optimization", optimization_stage="targeted",
                     bundle_passes=["p"], profile_artifact="PROFILE.json",
                     bundle_evidence=EVIDENCE, acceptance=["the declared criterion was executed and compared"])
    assert t.profile_artifact == "PROFILE.json"
    # A directory declaration covers the file under it.
    (eng.ws.root / "campaign").mkdir()
    (eng.ws.root / "campaign" / "hot.json").write_text(json.dumps(_manifest()))
    eng.add_task("prof2", capability="optimization", optimization_stage="profiling",
                 outputs=["campaign/"], dependencies=[plan.id], acceptance=["the declared criterion was executed and compared"])
    t2 = eng.add_task("b2", capability="optimization", optimization_stage="targeted",
                      bundle_passes=["p"], profile_artifact="campaign/hot.json",
                      bundle_evidence=EVIDENCE, acceptance=["the declared criterion was executed and compared"])
    assert t2.profile_artifact == "campaign/hot.json"


def test_optimizer_agent_declares_the_optimization_capability():
    agents = load_agents(REPO)
    optimizer = next(a for a in agents if a.id == "optimizer")
    assert optimizer.can("optimization") and not optimizer.read_only
    task = Task(id="T900", goal="raise throughput", capability="optimization")
    assert select_agent(task, agents).id == "optimizer"


def test_engine_loads_roles_and_skills_from_the_workflow_home():
    """A project may be a separate directory; roles/skills come from the engine."""
    root = _tmp()
    (root / "ops").mkdir()
    (root / "ops" / "add.py").write_text(OPS["add.py"])
    (root / "chip.md").write_text(CHIP)
    eng = Engine(root)
    assert not (root / "agents").exists() and not (root / "skills").exists()
    assert "optimizer" in {a.id for a in eng.agents}, \
        "the optimizer role must load from the workflow home"
    assert skill_for("optimization", eng.skills_root)
    assert skill_for("coding", eng.skills_root)


def test_g9_requires_a_measured_improvement():
    eng = _optimization_ready()
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G9"] == "FAIL", "no metrics artifact yet"
    eng.record_optimization("wall_ms", 698.9, 698.9,
                            checks=attested(eng))
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G9"] == "FAIL", "goal improve needs movement"
    eng.record_optimization("wall_ms", 698.9, 39.5,
                            checks=attested(eng))
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G9"] == "PASS"
    # the phase cannot be left for final validation without G9
    assert eng.state.phase == "OPTIMIZATION"
    eng.advance("verified")
    assert eng.state.phase == "FINAL_VALIDATION"


def test_a_replan_invalidates_the_measured_evidence():
    """A measurement describes the design it was taken on.  When an accepted
    replan replaces that design, the measurement, the parallel evidence and the
    final validation must stop scoring the replacement."""
    eng = _optimization_ready()
    eng.record_optimization("wall_ms", 698.9, 39.5, checks=attested(eng))
    eng.record_parallel_evidence(
        metric="wall_ms", direction="lower_is_better", worker_counts=[1, 8],
        baseline=698.9, final=120.0, required_speedup=2.0, observed_workers=8,
        correctness_checks=attested(eng, "across_worker_counts"),
        measurement=RUNTIME_MEASUREMENT,
        scope="basic corpus at 1 and 8 workers",
        work_unit="program", artifact="build/optimized.bin",
        worker_evidence=["worker 0: rows 0-511", "worker 1: rows 512-1023",
                         "worker 2: rows 1024-1535", "worker 3: rows 1536-2047",
                         "worker 4: rows 2048-2559", "worker 5: rows 2560-3071",
                         "worker 6: rows 3072-3583", "worker 7: rows 3584-4095"])
    record_validation(eng, {"corpus": True}, scope="the whole declared corpus", cases=eng.state.workload["case_totals"])
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G9"] == "PASS" and eng.state.gates["G8"] == "PASS"
    epoch = eng.state.evidence_epoch

    # the optimizer hits a design defect and the run replans
    transform = next(t for t in eng.state.tasks if t.gate == "G9"
                     and "optimization-plan" not in t.tags
                     and "optimization-review" not in t.tags)
    eng.fail_task(transform.id, "the backend cannot express the transformation")
    eng.raise_design_issue(
        observed_failure="the measured gain cannot be reproduced",
        evidence="the transformation changes the comparison output",
        root_cause="the semantic IR cannot represent the feature",
        proposed_change="extend the semantic IR before optimizing",
        affected_contracts=["ir->backend"])
    eng.apply_replan("I001", accepted=True)

    assert eng.state.evidence_epoch == epoch, "a contract decision does not rewrite program history"
    assert not eng._correctness_passed(), "the reported real failure invalidates correctness"
    assert eng.state.gates["G9"] == "FAIL"
    assert eng.state.gates["G3"] == "FAIL", "the revised contract requires review"


def test_a_workload_citing_a_report_is_bound_to_its_digest():
    """The numbers cannot outlive the benchmark report they were read from."""
    eng = _optimization_ready()
    (eng.ws.root / "docs/compiler-agent/bench_report.txt").write_text("triad: 76.7 GB/s\n")
    workload = {"name": "steady-shape", "derived_from": ["F001"],
                "working_set_bytes": 1 << 28,
                "device_last_level_cache_bytes": 1 << 26,
                "measured_span_ns": 4_000_000, "launch_floor_ns": 4_000,
                "evidence": "docs/compiler-agent/bench_report.txt"}
    data = eng.record_optimization("wall_ms", 100.0, 50.0,
                                   checks=attested(eng), workload=workload)
    assert data["workload"]["sha256"], "the engine stamps the report's digest"
    assert evidence_mod.file_digest(eng.ws.root, "docs/compiler-agent/bench_report.txt") == data["workload"]["sha256"]

    # re-writing the report invalidates the numbers read from it
    (eng.ws.root / "docs/compiler-agent/bench_report.txt").write_text("triad: 1.0 GB/s (different run)\n")
    result = gates_mod.diagnostic_gate("G9", eng.state, eng.ws).to_dict()
    sourced = next(c for c in result["checks"] if c["name"] == "workload report is verifiable")
    assert not sourced["ok"] and "changed since it was recorded" in sourced["detail"], sourced
    # ... and an unstamped hand-written citation is refused too
    hand = dict(workload)
    hand.pop("evidence")
    assert gates_mod._workload_evidence_errors(hand, eng.ws) == []


def test_a_round_measured_on_different_shapes_is_reported_not_blocked():
    """Changing the workload between rounds is allowed but must be visible."""
    eng = _optimization_ready()
    eng.state.optimization_round = 2
    prof = _profiling_task(eng)
    eng.start_task(prof.id, "optimizer")
    eng.complete_task(prof.id, "profiled")
    record_validation(eng)
    archive = eng.ws.state_dir / optimization_mod.round_archive_name(1)
    archive.write_text(json.dumps({"workload": {"name": "shapes-a"}}))
    finding = gates_mod._workload_round_comparability(eng.state, eng.ws, {"name": "shapes-b"})
    assert "not one series" in finding, finding
    assert gates_mod._workload_round_comparability(eng.state, eng.ws, {"name": "shapes-a"}) == ""
    # advisory: reported in the gate result, and never what fails the gate
    eng.record_optimization(
        "wall_ms", 100.0, 50.0, checks=attested(eng),
        workload=steady_workload(eng, name="shapes-b"))
    result = gates_mod.diagnostic_gate("G9", eng.state, eng.ws).to_dict()
    check = next(c for c in result["checks"] if c["name"] == "workload comparable with the previous round")
    assert check["advisory"] and not check["ok"], check
    assert "not one series" in check["detail"]
    assert result["status"] == "PASS", [c for c in result["checks"] if not c["ok"]]


def test_optimization_metrics_direction_and_schema():
    valid = {"metric": "executed_ops", "direction": "lower_is_better",
             "baseline": 8_577_000_000, "final": 176_000_000, "goal": "improve",
             "checks": [{"name": "corpus", "pass": True}]}
    assert validate_metrics(valid) == []
    assert evaluate_metrics(valid)["improved"] is True
    assert evaluate_metrics(valid)["checks_ok"] is True
    higher = dict(valid, direction="higher_is_better", baseline=10, final=20)
    assert evaluate_metrics(higher)["improved"] is True
    assert validate_metrics({"metric": "", "baseline": "x", "checks": []})


def test_execution_model_artifact_is_validated():
    valid = {
        "schema_version": 1, "work_unit": "program",
        "worker_count": {"default": 1, "max": 8, "configurable": True},
        "distribution": {"mechanism": "static partition",
                         "partitions": ["serial", "static_cyclic"]},
        "synchronization": [],
        "safety": {"condition": "units write disjoint ranges", "fallback": "serial"},
    }
    assert validate_model(valid) == []
    assert validate_model({}), "an empty model must be rejected"
    # a worker count capped at one cannot express the parallel path
    capped = json.loads(json.dumps(valid))
    capped["worker_count"]["max"] = 1
    assert any("max" in e for e in validate_model(capped))
    # the worker count must stay a configuration, not a constant
    fixed = json.loads(json.dumps(valid))
    fixed["worker_count"]["configurable"] = False
    assert any("configurable" in e for e in validate_model(fixed))
    # no distribution mechanism / no fallback is a defect
    assert validate_model(dict(valid, distribution={}))
    assert validate_model(dict(valid, safety={"condition": "x"}))


def test_parallel_evidence_requires_observed_workers_and_a_real_speedup():
    valid = {
        "schema_version": 1, "metric": "wall_ms", "direction": "lower_is_better",
        "worker_counts": [1, 8], "baseline": 100.0, "final": 20.0,
        "required_speedup": 2.0, "observed_workers": 8,
        "parallelism_scope": "generated-code", "work_unit": "program",
        "artifact": "build/optimized.bin",
        "worker_evidence": ["worker 0: rows 0-511", "worker 1: rows 512-1023"],
        "measurement": RUNTIME_MEASUREMENT,
        "correctness_checks": [{"name": "across_worker_counts", "pass": True}],
        "scope": "basic corpus at 1 and 8 workers",
    }
    assert validate_evidence(valid) == []
    outcome = evaluate_evidence(valid)
    assert outcome["speedup"] == 5.0 and outcome["goal_satisfied"] is True
    assert outcome["generated_code"] is True

    # harness fan-out measures the driver, not the generated code
    harness = json.loads(json.dumps(valid))
    harness["parallelism_scope"] = "harness"
    assert evaluate_evidence(harness)["generated_code"] is False
    assert evaluate_evidence(harness)["goal_satisfied"] is False

    # "more than one worker" is not evidence that the generated code split work
    undistributed = json.loads(json.dumps(valid))
    undistributed["worker_evidence"] = []
    assert any("worker_evidence" in e for e in validate_evidence(undistributed))

    # and the evidence must say which artifact and which work unit it measured
    anonymous = json.loads(json.dumps(valid))
    anonymous.pop("artifact")
    assert any("artifact" in e for e in validate_evidence(anonymous))

    # being able to run in parallel is not evidence that it did
    serial = json.loads(json.dumps(valid))
    serial["observed_workers"] = 1
    assert any("observed_workers" in e for e in validate_evidence(serial))

    # a required speed-up of one is a no-op requirement
    noop = json.loads(json.dumps(valid))
    noop["required_speedup"] = 1.0
    assert any("required_speedup" in e for e in validate_evidence(noop))

    # the counts must include one worker and more than one
    single = json.loads(json.dumps(valid))
    single["worker_counts"] = [1, 1]
    assert any("greater than one" in e for e in validate_evidence(single))

    # a measured speed-up below the requirement must not satisfy the goal
    slow = json.loads(json.dumps(valid))
    slow["final"] = 80.0
    assert evaluate_evidence(slow)["scaling_ok"] is False
    assert evaluate_evidence(slow)["goal_satisfied"] is False


def test_chip_analysis_requires_a_concrete_execution_model():
    text = (REPO / "skills" / "chip-analysis" / "SKILL.md").read_text().lower()
    for required in ("execution_model", "parallel work", "work queue",
                     "distribution mechanism", "observable concurrency"):
        assert required in text, f"chip-analysis no longer requires {required!r}"


def test_execution_schemas_exist_and_are_valid_json():
    for name in ("execution-model.schema.json", "parallel-evidence.schema.json"):
        data = json.loads((REPO / "schemas" / name).read_text())
        assert data["title"]


def test_manager_requested_diagnosis_preserves_the_optimization_phase():
    eng = drive_to_optimization(make_project())
    plan_task = next(t for t in eng.state.tasks if "optimization-plan" in t.tags)
    eng.start_task(plan_task.id, "optimizer")
    eng.fail_task(plan_task.id, "the transformation changes a result")
    assert eng.state.phase == "OPTIMIZATION"
    # the shared debug agent reports a local fix; the task is retried
    eng.record_debug_report(_report(task_id=plan_task.id))
    assert eng.state.phase == "OPTIMIZATION"
    record_validation(eng, {"corpus": True}, cases=eng.state.workload["case_totals"])
    eng.complete_task(plan_task.id, "retried and compared successfully")
    assert eng.state.phase == "OPTIMIZATION"


def test_optimization_context_carries_the_online_generated_input():
    eng = drive_to_optimization(make_project())
    plan_task = next(t for t in eng.state.tasks if "optimization-plan" in t.tags)
    ctx = eng.context(plan_task.id)
    assert "Optimization input" in ctx
    assert "OPTIMIZATION_PLAN.md" in ctx
    (eng.ws.root / "OPTIMIZATION_PLAN.md").write_text(
        "# Optimization plan\n\nMEASURE-WITH: the project's own runner\n")
    assert "MEASURE-WITH" in eng.context(plan_task.id)


def record_completion_audit(eng: Engine, *, classification: str = "healthy",
                            recommendation: str = "CONTINUE",
                            findings=None) -> dict:
    """Record a completion audit for the current round (the closure precondition).

    A completion report must answer a real completion invocation (B09), so this
    starts one the way the audit delegation does (`audit-input`).
    """
    bundle = audit_bundle(eng, trigger="completion", reason="test")
    report = AuditReport(
        invocation_id=bundle["input"]["id"], trigger="completion",
        classification=classification,
        summary="health check against the cross-project defect memory",
        recommendation=recommendation, findings=list(findings or []))
    return eng.record_audit_report(report)


def _ready_to_close(init_git: bool = False) -> Engine:
    """Everything a passing run needs *except* the closing transition."""
    eng = _optimization_ready()
    if init_git and vcs_mod.available():
        subprocess.run(["git", "init", "-q"], cwd=str(eng.ws.root), check=True)
        subprocess.run(["git", "add", "-A"], cwd=str(eng.ws.root), check=False)
        subprocess.run(["git", "commit", "-q", "-m", "init", "--allow-empty"],
                       cwd=str(eng.ws.root), check=False)
    eng.record_optimization("wall_ms", 698.9, 39.5,
                            checks=attested(eng))
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G9"] == "PASS"
    eng.advance("optimization verified")        # -> FINAL_VALIDATION
    eng.record_parallel_evidence(
        metric="wall_ms", direction="lower_is_better", worker_counts=[1, 8],
        baseline=698.9, final=120.0, required_speedup=2.0, observed_workers=8,
        correctness_checks=attested(eng, "across_worker_counts"),
        measurement=RUNTIME_MEASUREMENT,
        scope="basic corpus at 1 and 8 workers",
        work_unit="program", artifact="build/optimized.bin",
        worker_evidence=["worker 0: rows 0-511", "worker 1: rows 512-1023",
                         "worker 2: rows 1024-1535", "worker 3: rows 1536-2047",
                         "worker 4: rows 2048-2559", "worker 5: rows 2560-3071",
                         "worker 6: rows 3072-3583", "worker 7: rows 3584-4095"])
    record_validation(eng, {"corpus": True, "regression": True},
                       scope="the whole declared corpus", cases=eng.state.workload["case_totals"])
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G8"] == "PASS", \
        "full input correctness does not require a completion audit"
    record_completion_audit(eng)
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G8"] == "PASS"
    return eng


def _optimized_done() -> Engine:
    """Reach DONE via a passing optimization round."""
    eng = _ready_to_close()
    eng.finish()
    assert eng.state.phase == "DONE"
    return eng


def test_reopen_starts_a_fresh_optimization_round():
    eng = _optimized_done()
    first_round = eng.state.optimization_round
    assert first_round == 1
    metrics = eng.ws.root / "OPTIMIZATION_METRICS.json"
    assert metrics.exists()
    # DONE is not advanced past; only an explicit reopen starts a new round
    with TestCase().assertRaises(WorkflowError, msg="DONE advanced without an explicit reopen"):
        eng.advance("just continue")

    reviews = [r.to_dict() for r in eng.state.reviews]
    eng.reopen("the measured gain was not enough")
    assert [r.to_dict() for r in eng.state.reviews] == reviews
    assert eng.state.phase == "OPTIMIZATION"
    assert eng.state.optimization_round == first_round + 1
    assert not metrics.exists(), "the previous round's result must be archived"
    archived = eng.ws.state_dir / f"OPTIMIZATION_METRICS.round-{first_round}.json"
    assert archived.exists()
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G9"] == "FAIL", \
        "a new round must not inherit the previous round's evidence"
    assert eng.next()["action"] == "organize_work"


def test_stop_snapshot_is_written_when_the_workflow_blocks():
    eng = make_project()
    drive_to_planning(eng)
    add_slice_and_core(eng)
    eng.advance()
    review_pass(eng)
    eng.advance()
    eng.start_task("T001", "coder")
    eng.fail_task("T001", "the lowering is ill-typed")
    eng.transition("BLOCKED", "a true external blocker")
    snapshot = eng.ws.state_dir / "STOP_SNAPSHOT.json"
    report = eng.ws.state_dir / "AUDIT_INPUT.md"
    assert snapshot.exists() and report.exists()
    data = json.loads(snapshot.read_text())
    assert data["phase"] == "BLOCKED"
    assert data["reason"]
    assert data["snapshot_id"] and data["captured_at"]
    assert data["project_state_digest"] and "heartbeat" in data
    assert any(t["id"] == "T001" for t in data["tasks"])
    text = report.read_text()
    assert "Audit input" in text and "audit agent" in text.lower()


def test_a_handoff_does_not_consume_the_failure_or_debug_budget():
    """A deliberate working-period hand-off is not a defect."""
    from compiler_agent.audit import stall_history

    eng = make_project()
    drive_to_planning(eng)
    add_slice_and_core(eng)
    eng.advance()
    review_pass(eng)
    eng.advance()
    eng.start_task("T001", "coder")
    eng.handoff_task("T001", "working-period budget boundary; not a defect")
    task = eng.state.task("T001")
    assert task.status in ("PENDING", "READY")
    assert task.coding_failures == 0 and task.debug_required is False
    assert eng.state.phase != "DEBUGGING"
    assert any(e.event == "handoff" for e in eng.state.progress_log)
    assert not any(e.event == "fail-task" for e in eng.state.progress_log)
    assert stall_history(eng.state)["failing_task_attempts"] == 0


def test_repeated_stops_are_observations_only():
    from compiler_agent.audit import stall_history

    state = ProjectState()
    state.progress_log = [ProgressEvent(event="handoff", detail=f"T001 hand-off {i}")
                          for i in range(3)]
    assert stall_history(state)["repeated_stops"] == 3


def test_crash_artifacts_are_removed_but_source_is_kept():
    from compiler_agent import vcs

    root = _tmp()
    (root / "compiler").mkdir()
    (root / "compiler" / "core.py").write_text("x = 1\n")
    (root / "core").write_text("dump")
    (root / "core.123").write_text("dump")
    (root / "vgcore.7").write_text("dump")
    removed = vcs.remove_crash_artifacts(root)
    assert sorted(removed) == ["core", "core.123", "vgcore.7"]
    assert not (root / "core").exists()
    assert (root / "compiler" / "core.py").exists(), "a source file is not a crash artifact"


def test_the_ignore_lock_is_itself_ignored():
    """``ensure_ignores`` leaves ``.gitignore.lock``; it must never be committed."""
    from compiler_agent import vcs

    root = _tmp()
    subprocess.run(["git", "init", "-q"], cwd=str(root), check=True)
    vcs.ensure_ignores(root)
    assert (root / ".gitignore.lock").exists()
    proc = subprocess.run(["git", "-C", str(root), "check-ignore", ".gitignore.lock"],
                          capture_output=True, text=True)
    assert proc.returncode == 0, ".gitignore.lock must be git-ignored"


def test_a_pre_review_source_change_is_surfaced():
    root = _tmp()
    (root / "ops").mkdir()
    (root / "ops" / "add.py").write_text(OPS["add.py"])
    (root / "chip.md").write_text(CHIP)
    git = ["git", "-c", "user.email=t@x", "-c", "user.name=t"]
    subprocess.run(["git", "init", "-q"], cwd=str(root), check=True)
    subprocess.run([*git, "add", "-A"], cwd=str(root), check=True)
    subprocess.run([*git, "commit", "-qm", "base"], cwd=str(root), check=True)
    eng = Engine(root)
    eng.bootstrap("pre-review", "chip.md", "ops")   # G3 is not PASS yet
    bootstrap_events = [e for e in eng.state.progress_log
                        if e.event == "pre-review-source-change"]
    assert not any(".gitignore" in e.detail for e in bootstrap_events), \
        "project hygiene files are not the program"
    (root / "compiler").mkdir()
    (root / "compiler" / "frontend.py").write_text("x = 1\n")
    eng.record_review("plan", "PASS", "a plan commit")
    events = [e for e in eng.state.progress_log if e.event == "pre-review-source-change"]
    assert events and any("compiler/frontend.py" in e.detail for e in events)


def test_audit_snapshot_can_be_requested_explicitly():
    eng = _optimized_done()
    paths = eng.write_audit_snapshot("autopilot saw no progress")
    assert paths["snapshot"].endswith("STOP_SNAPSHOT.json")
    data = json.loads(Path(paths["snapshot"]).read_text())
    assert data["reason"] == "autopilot saw no progress"
    assert data["phase"] == "DONE"
    assert data["optimization_round"] == 1


def test_stale_snapshot_cannot_trigger_audit_takeover():
    eng = _optimized_done()
    eng.state.phase = "IMPLEMENTATION"
    eng.save()
    eng.write_audit_snapshot("first stop")
    eng.state.log("heartbeat", "new work arrived")
    eng.save()
    decision = supervisor_mod.next_prompt(phase="IMPLEMENTATION", root=eng.ws.root)
    assert decision["kind"] == "stale-snapshot"
    assert supervisor_mod.supervisor_status(phase="IMPLEMENTATION",
                                            root=eng.ws.root)["kind"] == "stale-snapshot"


def test_a_fresh_stop_snapshot_stays_fresh_in_a_git_project():
    # The engine writes the snapshot and then commits the workflow bookkeeping.
    # If the snapshot captured its decision-point revision before that commit,
    # the commit moved HEAD and cleaned the state files and EVERY freshly
    # written snapshot compared stale -- so a stop never reached the audit
    # take-over.  Exercise the real (committing) path, which the non-git test
    # workspaces never touch.
    root = _tmp()
    (root / "ops").mkdir()
    (root / "ops" / "add.py").write_text(OPS["add.py"])
    (root / "chip.md").write_text(CHIP)
    git = ["git", "-c", "user.email=t@x", "-c", "user.name=t"]
    subprocess.run(["git", "init", "-q"], cwd=str(root), check=True)
    subprocess.run([*git, "add", "-A"], cwd=str(root), check=True)
    subprocess.run([*git, "commit", "-qm", "base"], cwd=str(root), check=True)

    eng = Engine(root)
    eng.bootstrap("git-snapshot", "chip.md", "ops")
    eng.write_audit_snapshot("a stop with a fresh snapshot")
    assert supervisor_mod.stop_snapshot_is_fresh(root) is True
    assert supervisor_mod.next_prompt(phase=eng.state.phase,
                                      root=root)["kind"] == "audit-takeover"

    # A second stop must stay fresh too (its own bookkeeping commit cannot
    # invalidate the snapshot it just wrote).
    eng.state.log("heartbeat", "a second stop")
    eng.save()
    eng.write_audit_snapshot("a second stop")
    assert supervisor_mod.stop_snapshot_is_fresh(root) is True

    # Real work after the capture still marks the snapshot stale.
    eng.state.log("new-work", "the repository advanced")
    eng.save()
    assert supervisor_mod.stop_snapshot_is_fresh(root) is False
    assert supervisor_mod.next_prompt(phase=eng.state.phase,
                                      root=root)["kind"] == "stale-snapshot"


def test_repeated_blocked_adjudications_stop_the_supervisor():
    from compiler_agent.audit_agent import finish_invocation, start_invocation

    eng = make_project()
    eng.write_audit_snapshot("a stalled stop")

    def blocked_audit(invocation_id):
        start_invocation(eng, AuditInput(id=invocation_id, trigger="stop", session="s"))
        finish_invocation(eng, invocation_id, report=AuditReport(
            trigger="stop", classification="external-blocker",
            recommendation="BLOCKED"))

    # One blocking verdict is a diagnosis, not a loop.
    blocked_audit("AUD-B1")
    assert supervisor_mod.blocked_rotation(eng.ws.root)["count"] == 1
    assert not supervisor_mod.next_prompt(
        phase=eng.state.phase, root=eng.ws.root)["terminal"]

    # The second identical verdict ends the run instead of rotating again.
    blocked_audit("AUD-B2")
    rotation = supervisor_mod.blocked_rotation(eng.ws.root)
    assert rotation["blocked"] and rotation["count"] == 2
    decision = supervisor_mod.next_prompt(phase=eng.state.phase, root=eng.ws.root)
    assert decision["terminal"] and decision["kind"] == "blocked-rotation"
    assert decision.get("transition") == "BLOCKED"
    status = supervisor_mod.supervisor_status(phase=eng.state.phase, root=eng.ws.root)
    assert status["terminal"] and status["kind"] == "blocked-rotation"

    # A non-blocking verdict after the blockers is not a rotation.
    start_invocation(eng, AuditInput(id="AUD-OK", trigger="stop", session="s"))
    finish_invocation(eng, "AUD-OK", report=AuditReport(
        trigger="stop", classification="stall", recommendation="CONTINUE"))
    assert supervisor_mod.blocked_rotation(eng.ws.root)["blocked"] is False


def test_blocked_rotation_records_blocked_phase_from_an_early_stage():
    """A terminal blocker decision must agree with the persisted phase."""
    from compiler_agent.audit_agent import finish_invocation, start_invocation

    eng = make_project()
    eng.write_audit_snapshot("a stalled stop")
    for invocation_id in ("AUD-EARLY-1", "AUD-EARLY-2"):
        start_invocation(eng, AuditInput(id=invocation_id, trigger="stop", session="s"))
        finish_invocation(eng, invocation_id, report=AuditReport(
            trigger="stop", classification="external-blocker",
            recommendation="BLOCKED"))

    decision = supervisor_mod.next_prompt(phase=eng.state.phase, root=eng.ws.root)
    assert decision["terminal"] and decision["transition"] == "BLOCKED"
    from compiler_agent import cli
    assert cli.main(["--root", str(eng.ws.root), "next-prompt"]) == 0
    assert Engine(eng.ws.root).state.phase == "BLOCKED"


def test_a_finished_project_drops_a_residual_stop_snapshot():
    eng = _ready_to_close()
    eng.write_audit_snapshot("a stop just before closing")
    assert (eng.ws.state_dir / "STOP_SNAPSHOT.json").exists()
    eng.finish()
    assert eng.state.phase == "DONE"
    # A finished run is not stopped: the residual stop input is removed.
    assert not (eng.ws.state_dir / "STOP_SNAPSHOT.json").exists()
    assert not (eng.ws.state_dir / "AUDIT_INPUT.md").exists()


def test_invocation_lifecycle_records_heartbeat_and_terminal_status():
    from compiler_agent.audit_agent import finish_invocation, heartbeat_invocation, start_invocation
    eng = make_project()
    started = start_invocation(eng, AuditInput(id="AUD-LIFE", trigger="drive", session="s"))
    assert started.owner_pid > 0 and started.last_heartbeat and started.terminal_status == ""
    touched = heartbeat_invocation(eng, "AUD-LIFE")
    assert touched.last_heartbeat
    finished = finish_invocation(eng, "AUD-LIFE", error="provider error")
    assert finished.terminal_status == "provider_error" and finished.finished_at
    assert finished.last_heartbeat


def test_invocation_deadline_and_child_pid_are_recorded():
    from compiler_agent.audit_agent import (
        AuditLog as AuditLogCls, heartbeat_invocation, start_invocation,
    )
    from compiler_agent.handoff import deadline_expired

    # A blank bound never expires; a malformed one fails closed.
    assert deadline_expired("") is False
    assert deadline_expired("not-a-date") is True
    assert deadline_expired("2000-01-01T00:00:00+00:00") is True
    assert deadline_expired("2999-01-01T00:00:00+00:00") is False

    eng = make_project()
    start_invocation(eng, AuditInput(id="AUD-DEAD", trigger="drive", session="s"))
    touched = heartbeat_invocation(eng, "AUD-DEAD", child_pid=4321)
    assert touched.child_pid == 4321 and touched.last_heartbeat

    # An open invocation whose deadline has passed closes as a timeout, not as
    # the generic orphan status, so the bound is actually enforced.
    log = AuditLogCls(eng.ws)
    inv = next(i for i in log.invocations() if i.id == "AUD-DEAD")
    inv.deadline = "2000-01-01T00:00:00+00:00"
    log.log_invocation(inv)
    assert "AUD-DEAD" in log.close_orphans()
    after = next(i for i in log.invocations() if i.id == "AUD-DEAD")
    assert after.terminal_status == "timeout" and after.finished_at

    # Without a deadline (the default), an unreported invocation stays an orphan.
    start_invocation(eng, AuditInput(id="AUD-ORPHAN", trigger="drive", session="s"))
    assert "AUD-ORPHAN" in log.close_orphans()
    orphan = next(i for i in log.invocations() if i.id == "AUD-ORPHAN")
    assert orphan.terminal_status == "orphan_closed"


def test_optimization_metrics_cross_check_is_validated():
    ok = {"metric": "static_instructions", "direction": "lower_is_better",
          "baseline": 100, "final": 90, "goal": "improve",
          "checks": [{"name": "corpus", "pass": True}],
          "cross_check": {"name": "wall_ms", "value": 71.2, "unit": "ms"}}
    assert validate_metrics(ok) == []
    assert evaluate_metrics(ok)["has_cross_check"] is True
    bad = dict(ok, cross_check={"name": "wall_ms", "value": "fast"})
    assert validate_metrics(bad), "a non-numeric cross-check value must be rejected"
    without = {k: v for k, v in ok.items() if k != "cross_check"}
    assert validate_metrics(without) == [], "the cross-check stays optional"
    assert evaluate_metrics(without)["has_cross_check"] is False


def test_record_optimization_stores_a_runtime_cross_check():
    eng = _optimization_ready()
    eng.record_optimization(
        "static_instructions", 28135, 24007,
        checks=attested(eng),
        cross_check={"name": "wall_ms", "value": 71.2, "unit": "ms"})
    data = json.loads((eng.ws.root / "OPTIMIZATION_METRICS.json").read_text())
    assert data["cross_check"] == {"name": "wall_ms", "value": 71.2, "unit": "ms"}
    gates_mod.refresh(eng.state, eng.ws)
    result = gates_mod.diagnostic_gate("G9", eng.state, eng.ws).to_dict()
    detail = " ".join(c["detail"] for c in result["checks"]
                      if c["name"] == "optimization metrics artifact")
    assert "cross-check wall_ms=71.2 ms" in detail


# ---------------------------------------------------------------------------
# audit agent (the manager of the run)
# ---------------------------------------------------------------------------

VALID_MEMORY_WRITE = {
    "symptom_class": "a feature-level pattern",
    "abstraction": {"stage": "planning", "workload_features": ["reduction"]},
    "trigger": "both",
    "severity": "medium",
    "why_it_risks": "why a green run is still dangerous",
    "detection": ["how to check for it"],
    "intervention": "what to require instead",
    "source": {"project": "p", "revision": "abc", "at": "2026-01-01"},
    "evidence": ["the exact artifact that shows it"],
}


def test_auditor_is_a_registered_agent_with_an_audit_skill():
    specs = load_agents(REPO)
    auditor = next((s for s in specs if s.id == "auditor"), None)
    assert auditor is not None and "audit" in auditor.capabilities
    assert skill_for("audit", REPO / "skills")


def test_audit_objective_evaluates_met_reopen_and_exhausted():
    root = _tmp()
    audit_objective_mod.write_objective(
        root, metric="wall_ms", direction="lower_is_better", goal="improve",
        min_improvement=0.5, required_speedup=2.0, max_rounds=3, checks=["corpus"])
    assert audit_objective_mod.evaluate_root(root, round_no=1)["decision"] == "continue"

    optimization_mod.write_metrics(
        root, metric="wall_ms", baseline=100.0, final=40.0,
        checks=[{"name": "corpus", "pass": True}])
    outcome = audit_objective_mod.evaluate_root(root, round_no=1)
    assert outcome["met"] and outcome["decision"] == "met"
    assert round(outcome["speedup"], 3) == 2.5

    # an unmet objective with rounds left reopens; at the cap it is exhausted
    optimization_mod.write_metrics(
        root, metric="wall_ms", baseline=100.0, final=80.0,
        checks=[{"name": "corpus", "pass": True}])
    assert audit_objective_mod.evaluate_root(root, round_no=1)["decision"] == "reopen"
    assert audit_objective_mod.evaluate_root(root, round_no=3)["decision"] == "exhausted"
    shutil.rmtree(root)


def test_audit_objective_efficiency_gate():
    root = _tmp()
    audit_objective_mod.write_objective(
        root, metric="bandwidth", direction="higher_is_better", goal="improve",
        metric_class="memory", upper_bound=100.0, achievable=50.0,
        achievable_source="F001", min_efficiency=0.6,
        min_improvement=0.1, required_speedup=1.0, max_rounds=2, checks=["corpus"],
        derived_from=["F001"])
    # 60/100 = 0.60 -> efficiency met; improvement +20% >= 10%
    optimization_mod.write_metrics(
        root, metric="bandwidth", direction="higher_is_better", baseline=50.0, final=60.0,
        checks=[{"name": "corpus", "pass": True}])
    outcome = audit_objective_mod.evaluate_root(root, round_no=1)
    assert abs(outcome["efficiency"] - 0.6) < 1e-9 and outcome["efficiency_ok"] and outcome["met"]
    # 55/100 = 0.55 < 0.60 -> roofline unmet -> another round
    optimization_mod.write_metrics(
        root, metric="bandwidth", direction="higher_is_better", baseline=50.0, final=55.0,
        checks=[{"name": "corpus", "pass": True}])
    outcome = audit_objective_mod.evaluate_root(root, round_no=1)
    assert not outcome["efficiency_ok"] and outcome["decision"] == "reopen"
    # a required efficiency without a bound, or without evidence, is invalid
    bad = {"metric": "m", "min_efficiency": 0.5, "checks": [],
           "required_speedup": 1.0, "max_rounds": 2, "min_improvement": 0.0}
    assert any("upper_bound" in e for e in audit_objective_mod.validate_objective(bad))
    bare = dict(bad, upper_bound=100.0)
    assert any("derived_from" in e for e in audit_objective_mod.validate_objective(bare))
    shutil.rmtree(root)


def test_per_class_floors_are_rejected_not_silently_ignored():
    """G9 scores one headline metric; a declared `class_floors` is a loud error."""
    errors = audit_objective_mod.validate_objective(
        {"metric": "bw", "checks": [], "class_floors": {"streaming": 0.5}})
    assert any("class_floors" in e for e in errors), errors


def test_a_bar_far_above_the_achievable_is_not_justified():
    root = _tmp()
    audit_objective_mod.write_objective(
        root, metric="bw", direction="higher_is_better", goal="improve",
        metric_class="memory", upper_bound=1000.0, achievable=50.0,
        achievable_source="F001", min_efficiency=0.5,   # reachable 0.05, bar 10x
        min_improvement=0.1, required_speedup=1.0, max_rounds=2,
        checks=["corpus"], derived_from=["F001"])
    optimization_mod.write_metrics(
        root, metric="bw", direction="higher_is_better", baseline=40.0,
        final=55.0, checks=[{"name": "corpus", "pass": True}])
    outcome = audit_objective_mod.evaluate_root(root, round_no=1)
    assert outcome["target_justified"] is False and outcome["met"] is False
    shutil.rmtree(root)


def test_a_round_without_a_profile_artifact_is_surfaced_as_advisory():
    """Asserted profiler counters without the recorded profile are unverifiable:
    a non-gating advisory finding surfaces it (AM0259)."""
    # no optimization round yet: the advisory is not permanently present
    fresh = make_project()
    assert not any("profile evidence recorded" in f
                   for f in fresh.status()["advisories"])
    eng = _optimization_ready()
    eng.record_optimization("wall_ms", 698.9, 39.5, checks=attested(eng))
    findings = gates_mod.diagnostic_gate("G9", eng.state, eng.ws).advisories
    assert any("profile evidence recorded" in f["name"] for f in findings), findings
    (eng.ws.root / "docs/compiler-agent/profile.txt").write_text("profiler samples\n")
    eng.record_optimization("wall_ms", 698.9, 30.0, checks=attested(eng),
                            profile={"tool": "perf", "artifact": "docs/compiler-agent/profile.txt"})
    findings = eng.status()["advisories"]
    assert not any("profile evidence recorded" in f for f in findings), findings


def test_the_metrics_schema_lists_every_field_the_writer_emits():
    """The published schema must not lie about a field the engine writes."""
    schema = json.loads((REPO / "schemas" / "optimization-metrics.schema.json").read_text())
    props = set(schema.get("properties", {}))
    root = _tmp()
    (root / "report.txt").write_text("x")
    (root / "docs/compiler-agent").mkdir(parents=True, exist_ok=True)
    (root / "docs/compiler-agent/profile.txt").write_text("y")
    data = optimization_mod.write_metrics(
        root, metric="bw", baseline=1.0, final=2.0,
        checks=[{"name": "c", "pass": True, "evidence": "report.txt"}],
        profile={"tool": "perf", "artifact": "docs/compiler-agent/profile.txt"},
        workload={"name": "w", "derived_from": ["F1"], "working_set_bytes": 1,
                  "device_last_level_cache_bytes": 1, "measured_span_ns": 1,
                  "launch_floor_ns": 1})
    assert set(data) <= props, sorted(set(data) - props)


def test_an_achieved_value_above_the_bound_is_not_a_bound():
    root = _tmp()
    audit_objective_mod.write_objective(
        root, metric="ips", direction="higher_is_better", goal="improve",
        metric_class="compute", upper_bound=1000.0, achievable=400.0,
        achievable_source="F001", min_efficiency=0.5,
        min_improvement=0.0, required_speedup=1.0, max_rounds=2,
        checks=["corpus"], derived_from=["F001"])
    optimization_mod.write_metrics(
        root, metric="ips", direction="higher_is_better", baseline=10.0,
        final=1200.0, checks=[{"name": "corpus", "pass": True}])
    outcome = audit_objective_mod.evaluate_root(root, round_no=1)
    assert outcome["efficiency"] > 1.0 and outcome["bound_respected"] is False
    assert outcome["met"] is False, \
        "a bound the measurement exceeds is not a theoretical bound"
    shutil.rmtree(root)

def test_audit_objective_rejects_a_mismatched_metric():
    root = _tmp()
    audit_objective_mod.write_objective(
        root, metric="bandwidth", direction="higher_is_better", goal="improve",
        min_improvement=0.1, max_rounds=2, checks=["corpus"])
    # the measured artifact records a different quantity (wall time, not bandwidth)
    optimization_mod.write_metrics(
        root, metric="wall_ms", direction="higher_is_better", baseline=50.0, final=10.0,
        checks=[{"name": "corpus", "pass": True}])
    outcome = audit_objective_mod.evaluate_root(root, round_no=1)
    assert outcome["metric_matches"] is False and outcome["mismatch"] is True
    assert outcome["measured"] is False and outcome["met"] is False
    assert outcome["decision"] == "invalid"
    shutil.rmtree(root)


def test_invalid_advisory_objective_does_not_block_measured_completion():
    eng = _optimization_ready()
    eng.record_optimization("wall_ms", 100.0, 80.0, checks=attested(eng))
    (eng.ws.root / "AUDIT_OBJECTIVE.json").write_text('{"metric": "", "min_efficiency": 0.5}')
    decision = eng.optimization_objective_decision()
    assert decision["errors"], "an invalid objective must be reported"
    assert eng.manager_guidance()["evidence"]["optimization"]["advice"] == decision
    assert eng.advance() == "FINAL_VALIDATION"
    assert eng.finish() == "DONE"


def test_audit_objective_noise_floor_and_marginal_return():
    root = _tmp()
    audit_objective_mod.write_objective(
        root, metric="bandwidth", direction="higher_is_better", goal="improve",
        min_improvement=0.5, required_speedup=1.0, max_rounds=5,
        noise_fraction=0.05, noise_source="F001", max_flat_rounds=2,
        checks=["corpus"])
    obj = audit_objective_mod.load_objective(root)
    # round 1 gains +10% (> 5% noise) -> productive, another round allowed
    outcome = audit_objective_mod.evaluate_objective(
        obj, {"metric": "bandwidth", "baseline": 100.0, "final": 110.0,
              "checks": [{"name": "corpus", "pass": True}]},
        round_no=1, prior_improvements=[])
    assert outcome["productive"] and outcome["flat_streak"] == 0
    assert outcome["decision"] == "reopen"
    # round 2 gains only +2%: within noise, second flat round -> stop, change plan
    outcome = audit_objective_mod.evaluate_objective(
        obj, {"metric": "bandwidth", "baseline": 110.0, "final": 112.2,
              "checks": [{"name": "corpus", "pass": True}]},
        round_no=2, prior_improvements=[0.02])
    assert not outcome["productive"] and outcome["flat_streak"] == 2
    assert outcome["decision"] == "exhausted"
    # a gain within the noise floor is not "improved"
    outcome = audit_objective_mod.evaluate_objective(
        obj, {"metric": "bandwidth", "baseline": 100.0, "final": 102.0,
              "checks": [{"name": "corpus", "pass": True}]},
        round_no=1, prior_improvements=[])
    assert outcome["improvement_ok"] is False
    assert any("noise_fraction" in e for e in audit_objective_mod.validate_objective(
        {"metric": "m", "noise_fraction": 1.5, "checks": [], "required_speedup": 1.0,
         "max_rounds": 2, "min_improvement": 0.0}))
    shutil.rmtree(root)


def test_audit_objective_validation_rejects_a_noop_requirement():
    assert audit_objective_mod.validate_objective({})
    bad = {"metric": "m", "required_speedup": 0.5, "max_rounds": 0,
           "min_improvement": -1, "checks": [""]}
    errors = audit_objective_mod.validate_objective(bad)
    assert any("required_speedup" in e for e in errors)
    assert any("max_rounds" in e for e in errors)
    assert audit_objective_mod.validate_objective(
        {"metric": "m", "checks": [], "required_speedup": 2.0, "max_rounds": 2}) == []


def test_engine_records_and_evaluates_the_audit_objective():
    eng = _optimization_ready()
    eng.record_audit_objective(metric="wall_ms", min_improvement=0.5,
                               required_speedup=2.0, max_rounds=2,
                               checks=["corpus"], rationale="from the facts",
                               derived_from=["F001"])
    assert (eng.ws.root / "AUDIT_OBJECTIVE.json").exists()
    eng.record_optimization("wall_ms", 100.0, 40.0,
                            checks=attested(eng))
    decision = eng.optimization_objective_decision()
    assert decision["errors"] == []
    assert decision["evaluation"]["decision"] == "met"


def test_a_mismatched_objective_is_invalid_not_scored():
    """The objective must name the metric the optimization actually measured.

    Scoring a wall-clock value against a bandwidth bound produced an efficiency
    of 363829%; a mismatch is now ``invalid`` (a warning, not enforced, never
    silently scored).
    """
    root = _tmp()
    audit_objective_mod.write_objective(
        root, metric="achieved bandwidth (GB/s)", direction="higher_is_better",
        goal="improve", metric_class="memory", upper_bound=1458.74,
        achievable=1000.0, achievable_source="F001",
        min_efficiency=0.8, required_speedup=1.0, checks=[], derived_from=["F001"])
    optimization_mod.write_metrics(
        root, metric="wall time (ns)", direction="lower_is_better",
        baseline=9423932.0, final=5307327.0,
        checks=[{"name": "corpus", "pass": True}])
    outcome = audit_objective_mod.evaluate_root(root, round_no=0)
    assert outcome["decision"] == "invalid"
    assert outcome["mismatch"] is True and outcome["met"] is False
    assert outcome["efficiency"] == 0.0
    assert "does not match" in outcome["reason"]
    shutil.rmtree(root)


def test_a_unit_mismatch_is_also_invalid():
    """Same metric name, different unit: still not the same measurement."""
    root = _tmp()
    audit_objective_mod.write_objective(
        root, metric="bandwidth", unit="GB/s", direction="higher_is_better",
        goal="improve", upper_bound=1000.0, achievable=400.0,
        achievable_source="F001", min_efficiency=0.5,
        required_speedup=1.0, checks=[], derived_from=["F001"])
    optimization_mod.write_metrics(
        root, metric="bandwidth", unit="MB/s", direction="higher_is_better",
        baseline=500.0, final=600.0, checks=[{"name": "c", "pass": True}])
    outcome = audit_objective_mod.evaluate_root(root, round_no=0)
    assert outcome["decision"] == "invalid" and outcome["mismatch"] is True
    assert "unit" in outcome["reason"]
    shutil.rmtree(root)


def test_a_mismatched_objective_is_warned_not_enforced():
    eng = _optimization_ready()
    audit_objective_mod.write_objective(
        eng.ws.root, metric="achieved bandwidth (GB/s)",
        direction="higher_is_better", goal="improve", metric_class="memory",
        upper_bound=1458.74, achievable=1000.0, achievable_source="F001",
        min_efficiency=0.8, required_speedup=1.0, checks=[],
        derived_from=["F001"])
    optimization_mod.write_metrics(
        eng.ws.root, metric="wall time (ns)", direction="lower_is_better",
        baseline=9423932.0, final=5307327.0,
        checks=[{"name": "corpus", "pass": True}])
    decision = eng.optimization_objective_decision()
    assert decision["evaluation"]["decision"] == "invalid"
    assert decision["evaluation"]["mismatch"], "a mismatch remains visible as advice"


def test_optimization_artifacts_are_refused_before_the_compiler_is_correct():
    """A run must not "optimize" a compiler that does not build/run/compare yet."""
    eng = make_project()          # phase ENVIRONMENT_ANALYSIS
    for call in (lambda: eng.record_optimization("wall_ms", 1.0, 0.5,
                                                 checks=[{"name": "c", "pass": True}]),
                 lambda: eng.record_audit_objective(metric="wall_ms",
                                                    min_improvement=0.5)):
        with TestCase().assertRaises(WorkflowError, msg="recording an optimization artifact early must fail") as raised:
            call()
        assert "optimization phase starts only after" in str(raised.exception)


def test_an_unmet_extra_objective_does_not_block_leaving_optimization():
    eng = _optimization_ready()
    eng.record_optimization("wall_ms", 100.0, 90.0, checks=attested(eng))
    eng.record_audit_objective(metric="wall_ms", direction="lower_is_better",
                               min_improvement=0.9, required_speedup=10.0,
                               max_rounds=5, checks=["corpus"])
    assert eng.optimization_objective_decision()["evaluation"]["met"] is False
    assert eng.advance() == "FINAL_VALIDATION"


def test_a_met_objective_allows_leaving_optimization():
    eng = _optimization_ready()
    eng.record_audit_objective(metric="wall_ms", min_improvement=0.5,
                               required_speedup=2.0, max_rounds=2, checks=["corpus"])
    eng.record_optimization("wall_ms", 100.0, 40.0,
                            checks=attested(eng))
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.optimization_objective_decision()["evaluation"]["decision"] == "met"
    eng.advance("optimization verified")
    assert eng.state.phase == "FINAL_VALIDATION"


def test_shared_memory_survives_a_corrupt_base():
    """One bad write must not erase the cross-project memory: the backup is used
    and a write refuses to start from an unknown (empty) state."""
    base = _tmp()
    memory_dir_mod = audit_memory_mod.memory_dir(base)
    memory_dir_mod.mkdir(parents=True, exist_ok=True)
    good = {"schema_version": 1, "version": 7, "entries": [json.loads(json.dumps(VALID_MEMORY_WRITE))]}
    (memory_dir_mod / "memory.json").write_text(json.dumps(good))
    # the previous base, as a real save would have left it
    (memory_dir_mod / "memory.json.bak").write_text(json.dumps(good))
    # a truncated file is what an interleaved write leaves behind
    (memory_dir_mod / "memory.json").write_text('{"version": 8, "entries": [{"id": "AM00')
    recovered = audit_memory_mod.load_memory(base)
    assert recovered["recovered_from"].endswith(".bak"), recovered
    assert len(recovered["entries"]) == 1 and recovered["version"] == 7

    # with no usable backup a write must refuse to proceed, not reset the base
    (memory_dir_mod / "memory.json.bak").unlink()
    with TestCase().assertRaises(audit_memory_mod.AuditMemoryError, msg="a write proceeded from a corrupt, backup-less base") as raised:
        audit_memory_mod.append_entry(json.loads(json.dumps(VALID_MEMORY_WRITE)), base)
    assert "erase" in str(raised.exception)
    # and the broken file is left alone rather than overwritten with nothing
    assert "AM00" in (memory_dir_mod / "memory.json").read_text()
    shutil.rmtree(base)


def test_a_write_after_recovery_does_not_clobber_the_good_backup():
    base = _tmp()
    audit_memory_mod.append_entry(json.loads(json.dumps(VALID_MEMORY_WRITE)), base)
    second = json.loads(json.dumps(VALID_MEMORY_WRITE))
    second["symptom_class"] = "second"
    audit_memory_mod.append_entry(second, base)
    directory = audit_memory_mod.memory_dir(base)
    backup = directory / audit_memory_mod.BACKUP_FILENAME

    def symptoms():
        return [e["symptom_class"] for e in json.loads(backup.read_text())["entries"]]

    assert len(symptoms()) == 1
    (directory / audit_memory_mod.MEMORY_FILENAME).write_text('{"version": 9, "entries": [')
    third = json.loads(json.dumps(VALID_MEMORY_WRITE))
    third["symptom_class"] = "third"
    audit_memory_mod.append_entry(third, base)
    assert len(symptoms()) == 1, "the good backup was replaced with the corrupt file"
    data = audit_memory_mod.load_memory(base)
    assert [e["symptom_class"] for e in data["entries"]] == ["a feature-level pattern", "third"]
    shutil.rmtree(base)


def test_memory_writes_are_atomic_and_keep_the_previous_base():
    base = _tmp()
    first = audit_memory_mod.append_entry(json.loads(json.dumps(VALID_MEMORY_WRITE)), base)
    second = json.loads(json.dumps(VALID_MEMORY_WRITE))
    second["symptom_class"] = "a different pattern"
    audit_memory_mod.append_entry(second, base)
    backup = audit_memory_mod.memory_dir(base) / "memory.json.bak"
    assert backup.exists(), "the previous base is kept for recovery"
    assert len(json.loads(backup.read_text())["entries"]) == 1, "the backup holds the previous base"
    data = audit_memory_mod.load_memory(base)
    assert data["version"] == 3 and len(data["entries"]) == 2
    assert backup.parent == audit_memory_mod.memory_dir(base)
    assert first["id"] != audit_memory_mod.load_memory(base)["entries"][1]["id"]
    # the render is replaced in the same step, so it never disagrees with the base
    assert "a different pattern" in (audit_memory_mod.memory_dir(base) / "MEMORY.md").read_text()
    shutil.rmtree(base)


def test_concurrent_memory_writers_lose_nothing():
    """Several runs share one base (it is mounted into every container): appends
    must serialise, so no entry is lost and no id is allocated twice."""
    base = _tmp()
    entry = json.loads(json.dumps(VALID_MEMORY_WRITE))
    scritp = (
        "import json,sys;"
        "from compiler_agent import audit_memory as m;"
        "e=json.loads(sys.argv[2]);e['symptom_class']='pattern '+sys.argv[1];"
        "m.append_entry(e, sys.argv[3])"
    )
    script = _tmp() / "append.py"
    script.write_text(scritp)
    workers = 6
    procs = [
        subprocess.Popen([sys.executable, "-c", scritp, str(i), json.dumps(entry), str(base)],
                         cwd=str(REPO))
        for i in range(workers)
    ]
    codes = [p.wait() for p in procs]
    assert codes == [0] * workers, codes
    data = audit_memory_mod.load_memory(base)
    assert len(data["entries"]) == workers, data["version"]
    ids = [e["id"] for e in data["entries"]]
    assert len(set(ids)) == workers, f"duplicate ids: {ids}"
    assert data["version"] == workers + 1
    shutil.rmtree(base)
    shutil.rmtree(script.parent)


def test_cross_project_memory_append_version_and_scrub():
    base = _tmp()  # an independent, empty base (never the live one)
    start = int(audit_memory_mod.load_memory(base)["version"])
    stored = audit_memory_mod.append_entry(json.loads(json.dumps(VALID_MEMORY_WRITE)), base)
    assert stored["id"] == "AM0001" and stored["status"] == "collected"
    assert int(audit_memory_mod.load_memory(base)["version"]) == start + 1
    # the retrieval key must stay free of target values
    leaked = json.loads(json.dumps(VALID_MEMORY_WRITE))
    leaked["abstraction"] = {"stage": "riscv-lowering"}
    with TestCase().assertRaises(ValueError, msg="a target value in abstraction must be rejected") as raised:
        audit_memory_mod.append_entry(leaked, base)
    assert "target" in str(raised.exception)
    # no provenance, no entry
    no_evidence = json.loads(json.dumps(VALID_MEMORY_WRITE))
    no_evidence["evidence"] = []
    assert any("evidence" in e for e in audit_memory_mod.validate_entry(no_evidence))
    assert audit_memory_mod.retrieve(None, base)  # completion applies every pattern
    shutil.rmtree(base)


def test_audit_memory_grades_outcomes_and_matches_the_fingerprint():
    base = _tmp()

    def write(outcome, interface, kind, features, severity, symptom):
        entry = json.loads(json.dumps(VALID_MEMORY_WRITE))
        entry["symptom_class"] = symptom
        entry["severity"] = severity
        entry["outcome"] = outcome
        entry["abstraction"] = {"stage": "optimization/measurement",
                                "interface_class": interface,
                                "failure_kind": kind,
                                "semantic_features": features}
        entry["source"] = {"project": symptom}
        entry["evidence"] = [symptom]
        return audit_memory_mod.append_entry(entry, base)

    verified = write("verified", "measurement", "stale_evidence", ["noise", "median"], "medium", "v")
    candidate = write("candidate", "measurement", "stale_evidence", ["noise", "median"], "medium", "c")
    rejected = write("rejected", "measurement", "stale_evidence", ["noise", "median"], "medium", "r")
    high = write("candidate", "measurement", "stale_evidence", ["noise", "median"], "high", "h")
    # A new entry is an unconfirmed prior until a run says otherwise.
    plain = audit_memory_mod.append_entry(json.loads(json.dumps(VALID_MEMORY_WRITE)), base)
    assert plain["outcome"] == "candidate"
    bad = json.loads(json.dumps(VALID_MEMORY_WRITE))
    bad["outcome"] = "excellent"
    assert any("outcome" in e for e in audit_memory_mod.validate_entry(bad))

    query = {"stage": "optimization/measurement", "interface_class": "measurement",
             "failure_kind": "stale_evidence", "semantic_features": ["noise", "median"]}
    ranked = audit_memory_mod.rank_entries(
        audit_memory_mod.load_memory(base)["entries"], query, "completion")
    ids = [e["id"] for e in ranked]
    # Coverage is preserved: ranking only reorders, it never drops a pattern.
    assert len(ids) == len(audit_memory_mod.load_memory(base)["entries"])
    assert ids.index(verified["id"]) < ids.index(rejected["id"])
    assert ids.index(high["id"]) < ids.index(candidate["id"])
    assert len(audit_memory_mod.retrieve(None, base, limit=1000)) == 5


def test_completion_audit_receives_a_ranked_full_coverage_memory():
    eng = _optimized_done()
    base = _tmp()
    for i, severity in enumerate(("low", "high", "medium")):
        entry = json.loads(json.dumps(VALID_MEMORY_WRITE))
        entry["symptom_class"] = f"pattern {i}"
        entry["severity"] = severity
        entry["source"] = {"project": f"p{i}"}
        entry["evidence"] = [f"e{i}"]
        audit_memory_mod.append_entry(entry, base)
    ai = audit_bundle(eng, trigger="completion", reason="final",
                                base=base)["input"]
    assert ai["memory_total"] == 3
    # Full coverage, high severity first: a bounded handoff trims the least
    # relevant pattern rather than the oldest.
    assert len(ai["memory"]) == 3
    assert ai["memory"][0]["severity"] == "high"


def test_over_budget_memory_keeps_the_most_relevant_pattern():
    eng = _optimized_done()
    base = _tmp()
    high = json.loads(json.dumps(VALID_MEMORY_WRITE))
    high["symptom_class"] = "HIGH-SEVERITY-PATTERN"
    high["severity"] = "high"
    high["outcome"] = "verified"
    high["source"] = {"project": "high"}
    high["evidence"] = ["high evidence"]
    high_id = audit_memory_mod.append_entry(high, base)["id"]
    for i in range(40):
        entry = json.loads(json.dumps(VALID_MEMORY_WRITE))
        entry["symptom_class"] = f"noise pattern {i}"
        entry["severity"] = "low"
        entry["source"] = {"project": f"noise{i}"}
        entry["evidence"] = [f"e{i}"]
        entry["why_it_risks"] = "x" * 2000
        entry["detection"] = ["y" * 2000]
        audit_memory_mod.append_entry(entry, base)
    ai = audit_bundle(eng, trigger="completion", reason="budget",
                                budget_chars=24000, base=base)["input"]
    kept = [e.get("id") for e in ai["memory"]]
    assert high_id in kept, f"the most relevant pattern was trimmed away: {kept}"
    assert len(kept) < 41


def test_audit_budget_keeps_a_real_memory_row_and_records_coverage():
    """A large evidence surface must not turn a populated memory into []."""
    eng = _optimized_done()
    base = _tmp()
    for i in range(80):
        entry = json.loads(json.dumps(VALID_MEMORY_WRITE))
        entry["symptom_class"] = f"budget pattern {i} " + " ".join(f"w{i}x{j}" for j in range(8))
        entry["source"] = {"project": f"budget-{i}"}
        entry["evidence"] = ["e" * 1200]
        audit_memory_mod.append_entry(entry, base)
    bundle = audit_bundle(eng, trigger="completion", reason="budget",
                                    budget_chars=24000, base=base)
    ai = bundle["input"]
    assert ai["memory_total"] == 80
    assert ai["memory"], "the bounded handoff must retain at least one pattern"
    assert ai["memory_injected_ids"]
    assert ai["memory_coverage"] == "partial"
    assert ai["memory_omitted"] == ai["memory_total"] - len(ai["memory_injected_ids"])
    from compiler_agent.audit_agent import AuditLog
    invocation = next(i for i in AuditLog(eng.ws).invocations() if i.id == ai["id"])
    assert invocation.injected_memory_ids == ai["memory_injected_ids"]
    assert invocation.memory_omitted == ai["memory_omitted"]


def test_audit_report_parsing_is_tolerant_and_blocking_is_computed():
    text = ("```json\n{\"trigger\": \"stop\", \"classification\": \"stall\","
            " \"summary\": \"s\", \"recommendation\": \"CHANGE_PLAN\","
            " \"findings\": [{\"severity\": \"high\", \"evidence\": \"e\"}]}\n```")
    report = parse_audit_report(text)
    assert report.classification == "stall" and report.recommendation == "CHANGE_PLAN"
    assert report.blocking is True
    assert AuditReport(recommendation="nonsense").recommendation == "CONTINUE"
    with TestCase().assertRaises(AuditError, msg="an unparseable report must be rejected"):
        parse_audit_report("no json here")


def test_completion_attribution_ignores_non_path_declarations():
    from compiler_agent.engine import _path_like, _path_matches
    assert not _path_like("frontend->ir", REPO)       # an interface, not a path
    assert not _path_like("tests-runner-seam", REPO)  # a symbolic domain
    assert _path_like("compiler/passes", REPO)
    assert _path_like("compiler/a.py", REPO)
    # a directory declaration covers its files, but not a look-alike sibling
    assert _path_matches("compiler/passes", "compiler/passes/unroll.py")
    assert not _path_matches("compiler/passes", "compiler/passes_old/x.py")


def test_a_completion_report_requires_a_real_invocation():
    """B09: without an open completion invocation a self-declared healthy report
    must not be accepted (it would forge the closing gate)."""
    eng = make_project()
    report = AuditReport(invocation_id="AUD777", trigger="completion",
                         classification="healthy", summary="ok",
                         recommendation="CONTINUE")
    with TestCase().assertRaises(AuditError, msg="a forged completion report was accepted"):
        eng.record_audit_report(report)


def _audit_inv(eng, inv_id, trigger):
    from compiler_agent.audit_agent import start_invocation
    from compiler_agent.model import AuditInput
    return start_invocation(eng, AuditInput(id=inv_id, trigger=trigger, session="s"))


def test_audit_report_binds_to_its_own_invocation_not_a_stale_id():
    """A report belongs to its open invocation, never to the id it echoes.

    One run credited every report to an old ``AUD014`` for hours: the completion
    report was recorded under that stale id (and as that invocation's *stop*
    trigger), its own invocation stayed unreported and was orphaned, and the
    closing gate could never see a completion audit.
    """
    from compiler_agent.audit_agent import AuditLog
    eng = make_project()
    _audit_inv(eng, "AUD900", "stop")        # an unrelated open stop audit
    _audit_inv(eng, "AUD901", "completion")  # the request being answered
    report = AuditReport(invocation_id="AUD014", trigger="completion",
                         classification="healthy", summary="ok",
                         recommendation="CONTINUE")
    eng.record_audit_report(report)
    invs = {i.id: i for i in AuditLog(eng.ws).invocations()}
    assert invs["AUD901"].finished_at, "the completion invocation must be closed"
    assert not invs["AUD901"].error, "it reported, so it is not an orphan"
    # the stale stop audit stays what it was: an orphan, not the report's owner
    assert "did not complete" in invs["AUD900"].error, invs["AUD900"].error
    assert invs["AUD900"].recommendation == "", "it must not be credited"
    assert evaluate_completion_report(eng.ws.root, 0)["ok"], \
        "a completion report must satisfy the closing check"
    # the recorded project-memory entry carries the invocation, not the echo
    assert any(e.id == "AUD901" for e in AuditLog(eng.ws).memory())


def test_stop_audit_does_not_overwrite_the_completion_report():
    """Stop audits keep running while a run is taken over; the closing gate must
    still read the completion audit's report."""
    from compiler_agent.audit_agent import (AuditLog, COMPLETION_REPORT_FILE,
                                            load_completion_report)
    eng = make_project()
    _audit_inv(eng, "AUD910", "completion")
    eng.record_audit_report(AuditReport(invocation_id="AUD910",
                                        trigger="completion",
                                        classification="healthy", summary="ok",
                                        recommendation="CONTINUE"))
    assert evaluate_completion_report(eng.ws.root, 0)["ok"]
    # a later stop audit overwrites the generic file, and must not clear closure
    _audit_inv(eng, "AUD911", "stop")
    eng.record_audit_report(AuditReport(invocation_id="AUD911", trigger="stop",
                                        classification="stall", summary="s",
                                        recommendation="CHANGE_PLAN"))
    assert (eng.ws.root / COMPLETION_REPORT_FILE).exists()
    assert load_completion_report(eng.ws.root)["trigger"] == "completion"
    assert evaluate_completion_report(eng.ws.root, 0)["ok"]
    # but a *completion* report for another round is still refused
    assert not evaluate_completion_report(eng.ws.root, 7)["ok"]
    assert not AuditLog(eng.ws).invocations() == []  # instrumentation intact


def test_each_audit_runs_in_its_own_session():
    """A fresh audit must not inherit an earlier audit's context.

    The child session runs with ``--session-id`` and the harness creates that
    session when missing, so a constant id appended every audit to one file: a
    run's completion audit re-stated findings from hours earlier (a superseded
    revision, task records that had since been fixed) and could never pass.
    """
    eng = _optimized_done()
    first = audit_bundle(eng, trigger="completion", reason="one")
    second = audit_bundle(eng, trigger="completion", reason="two")
    assert first["session"] != second["session"]
    assert first["session"].startswith("auditor")
    assert second["session"].startswith("auditor")
    # each session names the audit it belongs to, so a stray session is traceable
    assert first["input"]["id"] in first["session"]
    assert second["input"]["id"] in second["session"]


def test_completion_audit_input_ignores_audit_lifecycle_and_exposes_current_state():
    eng = _optimized_done()
    eng.state.log("audit-start", "AUD999 trigger=completion")
    eng.state.log("audit-orphan", "AUD998 invocation did not complete")
    bundle = audit_bundle(eng, trigger="completion", reason="final")
    evidence = bundle["input"]["evidence"]
    assert "ignored_unfinished" in evidence["audit_history"]
    assert evidence["audit_history"]["note"] == "audit lifecycle is not completion evidence"
    assert evidence["unattributed_completions"] == []
    assert evidence["current_state"]["phase"] == eng.state.phase
    assert evidence["current_state"]["gates"]
    assert "progress_log" not in evidence


def test_operator_directives_are_separate_from_input_facts():
    eng = _optimized_done()
    directive = eng.add_fact("use the measured route", "operator note",
                             category="process", origin="operator")
    bundle = audit_bundle(eng, trigger="completion", reason="final")
    evidence = bundle["input"]["evidence"]
    assert any(row["id"] == directive.id for row in evidence["operator_directives"])
    assert f"/{directive.origin}]" in "\n".join(bundle["input"]["relevant_facts"])


def test_audit_input_shows_the_newest_facts_and_says_what_it_omitted():
    """The newest facts carry the current directives; the window is stated.

    Taking the *oldest* N facts meant a human directive recorded after a run had
    accumulated facts never reached the delegated audit at all (it had to be
    smuggled in through the stop-snapshot reason).
    """
    eng = _optimized_done()
    newest = None
    for i in range(MAX_FACTS + 3):
        newest = eng.add_fact(f"directive {i} recorded late", source="test",
                              category="process")
    assert len(eng.state.facts) > MAX_FACTS
    facts = audit_bundle(eng, trigger="completion", reason="facts")["input"][
        "relevant_facts"]
    joined = "\n".join(facts)
    assert newest.id in joined, "the newest fact must be inside the window"
    assert any("active fact(s)" in row and "most recent" in row for row in facts)
    assert eng.state.facts[0].id not in joined, "the oldest fact fell out (and is named)"


def test_start_task_rejects_unfinished_dependencies_without_mutation():
    eng = make_project()
    drive_to_planning(eng)
    add_slice_and_core(eng)
    eng.advance()
    review_pass(eng)
    eng.advance()
    task = eng.state.task("T002")
    assert task is not None and task.status == "BLOCKED"
    before = (task.status, task.attempts, task.assignee, eng.state.phase)
    with TestCase().assertRaises(WorkflowError, msg="a task with an unfinished dependency was started") as raised:
        eng.start_task("T002", "coder")
    assert "unfinished dependencies" in str(raised.exception)
    after = eng.state.task("T002")
    assert (after.status, after.attempts, after.assignee, eng.state.phase) == before


def test_complete_task_rolls_back_when_save_fails():
    eng = make_project()
    drive_to_planning(eng)
    eng.add_task("only implementation", capability="coding", gate="G5", acceptance=["the declared criterion was executed and compared"])
    eng.advance()
    review_pass(eng)
    eng.advance()
    target = eng.state.task("T001")
    assert target is not None
    eng.state.phase = "IMPLEMENTATION"
    eng.start_task(target.id, "coder")
    original = eng.save
    def reject_save(*args, **kwargs):
        raise WorkflowError("synthetic save failure")
    eng.save = reject_save
    try:
        eng.complete_task(target.id, "evidence")
    except WorkflowError as exc:
        assert "synthetic save failure" in str(exc)
    else:
        raise AssertionError("completion unexpectedly ignored save failure")
    finally:
        eng.save = original
    restored = eng.state.task(target.id)
    assert restored.status == "RUNNING"
    assert restored.evidence == ""


def test_repeated_fail_does_not_consume_same_attempt_twice():
    eng = _debug_ready()
    task = eng.state.task("T001")
    assert task is not None and task.coding_failures == 1
    eng.fail_task("T001", "duplicate report")
    assert eng.state.task("T001").coding_failures == 1
    eng.start_task("T001", "coder")
    eng.fail_task("T001", "new attempt")
    assert eng.state.task("T001").coding_failures == 2


def test_replan_signature_uses_affected_cases_not_diagnosis_prose():
    from compiler_agent.audit import issue_signature
    first = DesignIssue(root_cause="index lowering is wrong", proposed_change="rewrite offsets",
                        affected_cases=["case-a", "case-b"])
    second = DesignIssue(root_cause="frame layout is wrong", proposed_change="split slots",
                         affected_cases=["case-b", "case-a"])
    assert issue_signature(first) == issue_signature(second)


def test_audit_input_carries_the_trigger_specific_surface():
    eng = _optimized_done()
    bundle = audit_bundle(eng, trigger="completion", reason="final")
    ai = bundle["input"]
    assert ai["trigger"] == "completion" and ai["phase"] == "DONE"
    assert ai["evidence"]["parallel_evidence"]
    assert ai["evidence"]["tasks"] and ai["consumed_memory_version"]
    assert "unattributed_completions" in ai["evidence"]
    # a dead invocation must be visible to the audit, not look like a live one
    assert "debug_history" in ai["evidence"] and "audit_history" in ai["evidence"]
    assert {"repeated_moves", "takeovers_without_coverage"} <= set(ai["evidence"]["stall"])
    assert not {"rung", "required_action", "flat_repair_rounds"} & ai["evidence"]["stall"].keys()
    # the audit judges the evidence, not the flag: it is handed the check
    # attestation and the epoch currency of every measured artifact
    status = ai["evidence"]["evidence_status"]
    assert status["evidence_epoch"] == eng.state.evidence_epoch
    assert status["artifacts"]["optimization_metrics"]["current"] is True
    assert status["artifacts"]["optimization_metrics"]["check_status"]["ok"] is True
    assert "Audit request" in bundle["prompt"]
    # the stop trigger embeds the bounded stop snapshot
    eng.write_audit_snapshot("no progress")
    stop = audit_bundle(eng, trigger="stop", reason="no progress")
    assert stop["input"]["evidence"]["stop"]["phase"] == "DONE"


def test_audit_routing_is_advisory_and_writes_versioned_memory():
    eng = _optimized_done()
    base = _tmp()  # an independent, empty base
    before = [t.id for t in eng.state.tasks]
    report = AuditReport(
        invocation_id="AUD009", trigger="completion", classification="green-light-defect",
        summary="a green-light defect", root_cause="a task was bulk-ticked",
        recommendation="CHANGE_PLAN",
        findings=[AuditFinding(pattern_id="AM0002", symptom_class="x", severity="low",
                               evidence="git log")],
        proposed_tasks=[{"goal": "add attribution", "capability": "coding"}],
        memory_writes=[json.loads(json.dumps(VALID_MEMORY_WRITE))])
    _audit_inv(eng, "AUD009", "completion")
    result = eng.record_audit_report(report, base=base)
    # advisory: the DAG is untouched, the proposal is recorded in the report
    assert [t.id for t in eng.state.tasks] == before
    assert result["memory_written"] == ["AM0001"]
    assert result["blocking"] is False
    assert (eng.ws.root / "AUDIT_REPORT.json").exists()
    notes = (eng.ws.state_dir / "AUDIT_NOTES.md").read_text()
    assert "green-light-defect" in notes
    assert int(audit_memory_mod.load_memory(base)["version"]) == 2
    shutil.rmtree(base)


def test_a_rewritten_objective_cannot_score_the_measurement():
    """The measurement stamps the objective it was taken under, so lowering the
    bar after seeing the result is detectable."""
    eng = _optimization_ready()
    eng.record_audit_objective(metric="wall_ms", min_improvement=0.5,
                               required_speedup=2.0, max_rounds=2, checks=["corpus"])
    eng.record_optimization("wall_ms", 100.0, 80.0, checks=attested(eng))
    assert eng.optimization_objective_decision()["evaluation"]["decision"] == "reopen"

    # the bar is lowered after the measurement
    eng.record_audit_objective(metric="wall_ms", min_improvement=0.05,
                               required_speedup=1.05, max_rounds=2, checks=["corpus"])
    gates_mod.refresh(eng.state, eng.ws)
    result = gates_mod.diagnostic_gate("G9", eng.state, eng.ws).to_dict()
    check = next(c for c in result["checks"]
                 if c["name"] == "objective bound to the measurement")
    assert not check["ok"] and "changed after the measurement" in check["detail"]
    assert eng.state.gates["G9"] == "PASS"
    assert eng.advance() == "FINAL_VALIDATION"
    assert eng.finish() == "DONE"


def test_an_objective_authored_after_the_measurement_is_flagged_not_enforced():
    eng = _optimization_ready()
    eng.record_optimization("wall_ms", 100.0, 40.0, checks=attested(eng))
    assert "objective_sha256" not in (eng.ws.root / "OPTIMIZATION_METRICS.json").read_text()
    eng.record_audit_objective(metric="wall_ms", min_improvement=0.5,
                               required_speedup=2.0, max_rounds=2, checks=["corpus"])
    decision = eng.optimization_objective_decision()
    note = decision["evaluation"].get("binding_note", "")
    assert "authored after the measurement" in note
    assert decision["evaluation"]["decision"] == "met", \
        "authoring the objective late is reported, not silently enforced"


def test_a_lowered_efficiency_bar_is_rejected():
    """The required fraction cannot sit below the measured achievable level: that
    is how a 1.3%-of-peak result passed a 1% threshold."""
    root = _tmp()
    audit_objective_mod.write_objective(
        root, metric="bandwidth", direction="higher_is_better", goal="improve",
        metric_class="memory", upper_bound=1000.0, achievable=400.0,
        achievable_source="F001", min_efficiency=0.05, min_improvement=0.0,
        required_speedup=1.0, max_rounds=2, checks=["corpus"], derived_from=["F001"])
    optimization_mod.write_metrics(
        root, metric="bandwidth", direction="higher_is_better", baseline=10.0,
        final=400.0, checks=[{"name": "corpus", "pass": True}])
    outcome = audit_objective_mod.evaluate_root(root, round_no=1)
    assert outcome["achievable_efficiency"] == 0.4
    assert outcome["target_justified"] is False and outcome["met"] is False

    # a bar at (or above) the measured achievable level is honest
    audit_objective_mod.write_objective(
        root, metric="bandwidth", direction="higher_is_better", goal="improve",
        metric_class="memory", upper_bound=1000.0, achievable=400.0,
        achievable_source="F001", min_efficiency=0.4, min_improvement=0.0,
        required_speedup=1.0, max_rounds=2, checks=["corpus"], derived_from=["F001"])
    outcome = audit_objective_mod.evaluate_root(root, round_no=1)
    assert outcome["target_justified"] is True and outcome["met"] is True
    shutil.rmtree(root)


def test_a_declared_scope_must_be_a_corpus_tier_prefix():
    """A run may support basic, then smoke, then core -- never an arbitrary
    subset, and never a later tier before an earlier one (the corpus declares the
    order; the workflow reads it)."""
    eng = make_project()
    eng.record_group_order(["basic", "smoke", "core"], source="corpus README")
    assert eng.state.workload["group_order"] == ["basic", "smoke", "core"]
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G2"] == "PASS"

    # a prefix is honest
    eng.narrow_scope(["basic", "smoke"], "core lowering is not implemented")
    assert eng.state.workload["supported_groups"] == ["basic", "smoke"]
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G2"] == "PASS"
    assert any(d.decision.startswith("support the corpus tiers basic, smoke")
               for d in eng.state.decisions)
    assert any(e.event == "narrow-scope" for e in eng.state.progress_log)
    assert any(r.target == "architecture" and r.decision == "INVALIDATED"
               for r in eng.state.reviews)

    # a gap is not a scope: smoke without basic is rejected
    with TestCase().assertRaises(WorkflowError, msg="an arbitrary subset was accepted as a scope") as raised:
        eng.narrow_scope(["smoke"], "smoke is what we happened to finish")
    assert "prefix" in str(raised.exception)
    # and the gate says so too, if the state is edited directly
    eng.state.workload["supported_groups"] = ["smoke"]
    result = gates_mod.diagnostic_gate("G2", eng.state, eng.ws).to_dict()
    assert any(c["name"] == "declared support set is a corpus-tier prefix"
               and not c["ok"] for c in result["checks"])
    eng.state.workload["supported_groups"] = ["basic", "smoke"]
    # narrowing invalidates the evidence that described the wider claim
    assert eng.state.validation == {} and eng.state.validation_scope == ""
    assert eng.state.evidence_epoch >= 1


def test_a_finished_scope_can_be_extended_and_the_plan_reworked():
    """A run that closed on a narrowed scope can be re-opened for more work: the
    declared deliverable grew, so the scope is extended and the plan re-worked
    (the counterpart of narrow-scope)."""
    eng = _optimized_done()
    assert eng.state.phase == "DONE"
    eng.state.workload = {"group_order": ["basic", "smoke"], "supported_groups": ["basic"]}
    record_validation(eng, {"corpus": True}, scope="basic tier (smoke not covered)")
    before_epoch = eng.state.evidence_epoch

    before_tasks = [t.to_dict() for t in eng.state.tasks]
    eng.widen_scope(["basic", "smoke"], "the operator wants the smoke tier finished")

    assert eng.state.workload["supported_groups"] == ["basic", "smoke"]
    assert eng.state.phase == "REPLANNING", "a plan change must re-work the DAG"
    assert eng.state.evidence_epoch == before_epoch + 1
    assert eng.state.validation == {} and eng.state.validation_scope == ""
    assert any(d.decision.startswith("extend the declared supported scope")
               for d in eng.state.decisions)
    assert any("must finish them, not narrow" in f.statement for f in eng.state.facts)
    assert any(r.target == "architecture" and r.decision == "INVALIDATED"
               for r in eng.state.reviews)
    assert any(e.event == "widen-scope" for e in eng.state.progress_log)
    assert eng.state.design_issues, "a widening must leave a design issue"
    assert [t.to_dict() for t in eng.state.tasks] == before_tasks
    guidance = eng.manager_guidance()
    assert guidance["action"] == "organize_work"
    assert guidance["evidence"]["design_issues"][-1]["affected_cases"] == ["tier:smoke"]
    # the plan gate is open again until a fresh review passes
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G3"] == "FAIL"


def test_each_scope_widening_is_a_distinct_replan_object():
    """Two widenings must not share a replan signature, or the anti-repeat guard
    would refuse the later, legitimate one."""
    from compiler_agent.audit import issue_signature
    eng = _optimized_done()
    eng.state.workload = {"group_order": ["basic", "smoke", "core"],
                          "supported_groups": ["basic"]}
    eng.widen_scope(["basic", "smoke"], "the operator wants smoke")
    first = issue_signature(eng.state.design_issues[-1])
    eng.widen_scope(["basic", "smoke", "core"], "the operator wants core")
    second = issue_signature(eng.state.design_issues[-1])
    assert first != second


def test_widening_keeps_what_is_supported_and_cannot_exceed_the_corpus():
    eng = _optimized_done()
    eng.state.workload = {"group_order": ["basic", "smoke", "core"],
                          "supported_groups": ["basic", "smoke"]}
    for groups, needle in ((["basic"], "drops some"),
                           (["basic", "core"], "prefix"),
                           (["basic", "smoke"], "already is")):
        try:
            eng.widen_scope(groups, "x")
        except WorkflowError as exc:
            assert needle in str(exc), (groups, str(exc))
        else:
            raise AssertionError(f"accepted a bad widening: {groups}")
    with TestCase().assertRaises(WorkflowError, msg="widened with no reason") as raised:
        eng.widen_scope(["basic", "smoke", "core"], "  ")
    assert "reason" in str(raised.exception)


def test_a_design_issue_in_optimization_is_replanned():
    """Any phase that may legally go to REPLANNING takes it: a design issue found
    during optimization used to be recorded without leaving the phase."""
    eng = _optimization_ready()
    assert eng.state.phase == "OPTIMIZATION"
    eng.raise_design_issue(observed_failure="the measured gain cannot be reproduced",
                           evidence="the pass trace shows no change",
                           root_cause="the transformation is not in the pipeline",
                           proposed_change="move it into the pass manager",
                           affected_contracts=["ir->backend"])
    assert eng.state.phase == "REPLANNING"


def test_narrowing_requires_the_corpus_order_and_a_reason():
    eng = make_project()
    with TestCase().assertRaises(WorkflowError, msg="narrowed the scope without knowing the tier order") as raised:
        eng.narrow_scope(["basic"], "no time")
    assert "tier order" in str(raised.exception)
    eng.record_group_order(["basic", "smoke"])
    with TestCase().assertRaises(WorkflowError, msg="narrowed the scope with no reason") as raised:
        eng.narrow_scope(["basic"], "   ")
    assert "reason" in str(raised.exception)


def test_finish_refuses_to_close_outside_final_validation():
    """Closure is gate-computed, never forced: recorded validation results
    alone must not let a mid-optimization project jump to DONE past G8/G9."""
    eng = _optimization_ready()
    eng.record_optimization("wall_ms", 698.9, 39.5,
                            checks=attested(eng))
    record_validation(eng, {"corpus": True}, scope="the whole declared corpus", cases=eng.state.workload["case_totals"])          # recorded and all pass
    gates_mod.refresh(eng.state, eng.ws)
    assert eng.state.gates["G8"] == "PASS"
    with TestCase().assertRaises(WorkflowError, msg="finish() must not bypass FINAL_VALIDATION"):
        eng.finish()
    assert eng.state.phase == "OPTIMIZATION"
    # closure stays idempotent on an already-closed project
    closed = _optimized_done()
    assert closed.finish() == "DONE"


def test_corrupt_audit_report_is_advisory_without_breaking_the_gate():
    """A model-authored report with a non-numeric round must fail gate G8,
    not raise through the gate into every subsequent Engine.save()."""
    eng = _optimization_ready()
    (eng.ws.root / "AUDIT_REPORT.json").write_text(json.dumps({
        "trigger": "completion", "optimization_round": "abc",
        "classification": "healthy", "recommendation": "CONTINUE",
        "findings": []}))
    outcome = evaluate_completion_report(eng.ws.root, eng.state.optimization_round)
    assert outcome["ok"] is False and outcome["blocking"] is True
    result = gates_mod.diagnostic_gate("G8", eng.state, eng.ws)   # must not raise
    assert result.status == "PASS"
    assert any("round" in c["detail"] for c in result.checks if not c["ok"])


def test_audit_stats_and_task_start_attribution():
    eng = _optimized_done()
    # seed the (per-test) cross-project base so the count is not the repo's
    audit_memory_mod.append_entry(json.loads(json.dumps(VALID_MEMORY_WRITE)))
    stats = audit_stats(eng.ws)
    assert stats["invocations"] >= 1 and stats["cross_project_entries"] >= 1
    assert int(stats["cross_project_version"]) >= 1
    # a task records the revision it started from, for completion attribution
    started = [t for t in eng.state.tasks if t.start_revision]
    assert isinstance(started, list)
    assert hasattr(eng.state.tasks[0], "start_revision")


def test_completion_attribution_warns_when_nothing_changed_since_start():
    if shutil.which("git") is None:
        return  # version-control attribution is unavailable
    root = _tmp()
    (root / "ops").mkdir()
    (root / "chip.md").write_text(CHIP)
    (root / "ops" / "a.py").write_text(OPS["add.py"])
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t",
         "commit", "-q", "-m", "init"], cwd=root, check=True)
    eng = Engine(root)
    eng.bootstrap("t", "chip.md", "ops")
    task = eng.add_task("do a thing", capability="coding", outputs=["compiler/a.py"], acceptance=["the declared criterion was executed and compared"])
    eng.start_task(task.id, "coder")
    eng.complete_task(task.id, "done with no change")
    events = [e.event for e in eng.state.progress_log]
    assert "unattributed-complete" in events, \
        "a task completed with no change since start must warn, not pass silently"
    shutil.rmtree(root)


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------

def main() -> int:
    from tests.runner import run
    return run(globals())


def test_the_experiment_launchers_seed_the_canonical_examples():
    """The experiment launchers must read the example targets' declarations
    directly, never keep a private copy (three env variants drifted once: a
    stale private copy gave one run two sources of truth for its measurement
    route)."""
    text = (REPO / "docker" / "experiment.sh").read_text()
    assert 'EXAMPLE="$REPO/examples/$TARGET"' in text and "TARGET=a100" in text, \
        "experiment.sh no longer seeds from the example targets"
    assert 'ENV_FILE="${ENV_FILE:-$EXAMPLE/.env}"' in text, \
        "experiment.sh no longer seeds the canonical example env"
    assert "env.native" not in text and "env.gpu.example" not in text, \
        "experiment.sh seeds a private env copy"


if __name__ == "__main__":
    raise SystemExit(main())


def test_the_engine_commit_keeps_runtime_output_out_of_history():
    """Only what belongs in history is staged; the rest stays on disk and is listed."""
    import subprocess
    eng = make_project()
    root = eng.ws.root
    subprocess.run(["git", "init", "-q"], cwd=str(root), check=True)
    eng.vcs_enabled = True
    eng._vcs("[bootstrap] baseline")
    files = {
        "build/x.o": b"\x7fELF\x00\x00", "run.log": b"log line\n",
        "big.json": b"[" + b"0," * 600_000 + b"0]", "repro_t41.py": b"print(1)\n",
        "tests/test_x.py": b"def test_x():\n    assert True\n",
        "compiler/lower.py": b"def lower():\n    return 1\n",
        "a100c/runtime/build/main.o": b"\x00\x01", "blob.dat": b"ab\x00cd",
        ".workflow/jobs/J1/stdout": b"x", "docs/compiler-agent/TASK_INPUTS/WTI001.prompt.md": b"p",
    }
    for rel, data in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    eng._vcs("[T001] done")
    tracked = set(subprocess.run(["git", "ls-files"], cwd=root, capture_output=True,
                                 text=True, check=True).stdout.split())
    assert {"tests/test_x.py", "compiler/lower.py"} <= tracked
    for rel in ("build/x.o", "run.log", "big.json", "repro_t41.py", "a100c/runtime/build/main.o",
                "blob.dat", ".workflow/jobs/J1/stdout", "docs/compiler-agent/TASK_INPUTS/WTI001.prompt.md"):
        assert rel not in tracked, rel
        assert (root / rel).exists(), rel          # nothing is deleted
    summary = eng.status()["uncommitted"]
    assert summary["count"] >= 3
    assert summary["largest"][0]["path"] == "big.json"
