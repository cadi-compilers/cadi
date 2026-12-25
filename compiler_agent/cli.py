"""Scriptable interface to the workflow engine.

The harness adapter that drives the workflow (the zcode MCP server) is a thin
adapter over this CLI, and the tests use it directly.  Keeping the
orchestration logic out of the adapter means it can be unit-tested without an
LLM.
"""

from __future__ import annotations

import argparse
import atexit
import json
import os
import sys
from pathlib import Path
from typing import List, Optional

from . import gates as gates_mod
from .debug import (
    DebugError, DebugLog, debug_stats, finish_invocation, parse_debug_report,
)
from .audit_agent import (
    AuditError, AuditLog as AuditLogCls, finish_invocation as audit_finish,
    parse_audit_report,
)
from .task_worker import (
    TaskWorkerError,
    parse_task_report,
)
from .review_agent import ReviewDelegationError, parse_review_report
from . import audit_memory as audit_memory_mod
from . import debug_memory as debug_memory_mod
from .engine import Engine, WorkflowError
from .store import Workspace
from . import target_material


def _split(values: Optional[List[str]]) -> List[str]:
    if not values:
        return []
    out: List[str] = []
    for v in values:
        out.extend([p for p in v.split(",") if p])
    return out


def _lines(values: Optional[List[str]]) -> List[str]:
    """Prose values: one flag, one element -- never split on commas.

    An acceptance criterion is a sentence; splitting it on its own commas
    turned "a row exists, and it accounts for its parameters" into the
    fragment "and it accounts for its parameters" -- a "criterion" the worker
    must then evidence and the gate counts as satisfied (a recorded run's
    manager noticed the engine doing to its acceptance exactly what the
    review was criticising).  Id-like fields (``_split``) contain no commas
    and keep the old behaviour.
    """
    if not values:
        return []
    return [v.strip() for v in values if v and v.strip()]


def _print(obj) -> None:
    if isinstance(obj, str):
        print(obj)
    else:
        print(json.dumps(obj, indent=2, default=str))


def _parse_check(spec: str) -> dict:
    """Parse a ``--check name=true|false[@evidence-path]`` argument.

    The optional ``@path`` cites the artifact the check was verified against;
    the engine hashes it so the gate can tell whether the artifact is still the
    one that passed.
    """
    name, _, value = spec.partition("=")
    # the value may carry the evidence suffix (`name=true@path`): the boolean is
    # the part BEFORE the `@`, otherwise every attested check was recorded as a
    # failure (a live run reproduced exactly that and reported it as a fact)
    value, _, reference = value.partition("@")
    truthy = value.strip().lower() in ("1", "true", "yes", "pass", "ok")
    check = {"name": name.strip(), "pass": truthy}
    if reference.strip():
        check["evidence"] = reference.strip()
    return check


def _handle_only(result: dict, args) -> dict:
    """Strip a delegation's payload unless it was explicitly asked for.

    The caller gets the engine's Agent-call directive and the paths the child
    reads; the bundle itself stays on disk.  That is the whole point of the
    directive: the manager used to receive up to ~96,000 characters (a task)
    or ~120,000 (a review) and then re-emit them verbatim as the Agent-tool
    argument, for material only the child can use.  ``--payload`` keeps the
    old shape for a human inspecting a bundle by hand.
    """
    if isinstance(result, dict) and not getattr(args, "payload", False):
        result.pop("bundle", None)
    return result


def _load_json_list(text: str, path: str, what: str) -> list:
    """Load a JSON list from an inline string or a file; fail loudly."""
    raw = text
    if path:
        try:
            raw = Path(path).read_text()
        except OSError as exc:
            raise WorkflowError(f"cannot read {what} file: {exc}") from exc
    if not raw.strip():
        return []
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise WorkflowError(f"{what} must be valid JSON: {exc}") from exc
    if not isinstance(data, list):
        raise WorkflowError(f"{what} must be a JSON list")
    return data


def _load_json_object(text: str, path: str, what: str) -> dict:
    """Load a JSON object from an inline string or a file; fail loudly."""
    raw = text
    if path:
        try:
            raw = Path(path).read_text()
        except OSError as exc:
            raise WorkflowError(f"cannot read {what} file: {exc}") from exc
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise WorkflowError(f"{what} must be valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise WorkflowError(f"{what} must be a JSON object")
    return data


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="compiler_agent",
                                description="Cross-project compiler-development workflow.")
    p.add_argument("--root", default=os.getcwd(),
                   help="project root (defaults to cwd)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="bootstrap the workflow for this project")
    s.add_argument("--project", default="")
    s.add_argument("--chip", default="chip.md")
    s.add_argument("--ops", default="ops")

    sub.add_parser("ingest-chip", help="extract sourced facts from the chip input")

    for command in ("target-fetch", "target-import"):
        s = sub.add_parser(command, help="archive and declare a versioned project source")
        s.add_argument("--url" if command == "target-fetch" else "--file", required=True)
        if command == "target-import":
            s.add_argument("--source", default="", help="original source for a local import")
        s.add_argument("--name", default="")
        s.add_argument("--version", required=True)
        s.add_argument("--category", required=True)
        s.add_argument("--applies-when", required=True)
        s.add_argument("--title", default="")
        s.add_argument("--parent", default="", help="source id for a referenced attachment")
    s = sub.add_parser("target-search", help="search declared archived sources with citations")
    s.add_argument("--query", required=True)
    s.add_argument("--category", default="")
    s.add_argument("--limit", type=int, default=8)
    sub.add_parser("target-material-status", help="verify archived source integrity")
    s = sub.add_parser("target-source", help="inspect a source version and its attachments")
    s.add_argument("--id", required=True)
    s = sub.add_parser("resource-evidence-check", help="check optional placement and instruction evidence")
    s.add_argument("--file", default="RESOURCE_EVIDENCE.json")
    sub.add_parser("ingest-ops", help="scan the operator corpus into a feature matrix")
    s = sub.add_parser("architecture-check",
                       help="validate ARCHITECTURE_CONSTRAINTS.json against the project")
    s.add_argument("--run", action="store_true",
                   help="also execute the declared verification (the project's own "
                        "test command and the declared behaviour properties) and "
                        "record it for the architecture gate")
    s.add_argument("--declaration-only", action="store_true",
                   help="judge the declaration alone: a declared path that does not "
                        "exist yet is reported as pending, not as a failure (the "
                        "default before implementation, where nothing it names "
                        "exists yet; gate G5 enforces materialisation)")
    s.add_argument("--require-materialized", action="store_true",
                   help="require every declared path to exist, whatever the phase")
    s.add_argument("--timeout", type=int, default=0,
                   help="bound in seconds for each declared command (a command that "
                        "does not return is a recorded failure)")
    s.add_argument("--total-timeout", type=int, default=0,
                   help="bound in seconds for the whole run (0 uses the workflow "
                        "default); commands left after it are recorded as not run")
    sub.add_parser("render-agents", help="render project AGENTS.md from architecture constraints")

    s = sub.add_parser("remap-path",
                       help="rename a declared path in the contract (the engine "
                            "performs the substitution, so the architecture "
                            "review stays bound)")
    s.add_argument("--from", dest="from_path", required=True,
                   help="the declared path as the contract names it today")
    s.add_argument("--to", dest="to_path", required=True,
                   help="the path it moves to")
    s.add_argument("--reason", required=True,
                   help="why the name changed (recorded as a Decision)")

    s = sub.add_parser("fact", help="record a fact")
    s.add_argument("--statement", required=True)
    s.add_argument("--source", required=True)
    s.add_argument("--category", default="general")
    s.add_argument("--confidence", default="FACT", choices=["FACT", "ASSUMPTION", "UNKNOWN",
                                                           "RUNTIME_PROBE", "EMPIRICAL"])
    s.add_argument("--origin", default="operator", choices=["operator", "input", "system"],
                   help="operator directives are shown separately and never treated as compiler evidence")

    s = sub.add_parser("assume", help="record an assumption")
    s.add_argument("--statement", required=True)
    s.add_argument("--why", required=True)
    s.add_argument("--method", required=True)
    s.add_argument("--risk", default="medium")

    s = sub.add_parser("memory-adopt", help="record explicit adoption of advisory experiment memory")
    s.add_argument("--id", required=True, help="memory entry id")
    s.add_argument("--reference", required=True,
                   help="current Fact, Decision or Task reference")
    s.add_argument("--evidence", default="", help="source/evidence path or note")

    s = sub.add_parser("task", help="add a task to the DAG")
    s.add_argument("--id", default="")
    s.add_argument("--attempt-limit", type=int, default=0)
    s.add_argument("--goal", required=True)
    s.add_argument("--capability", default="coding")
    s.add_argument("--gate", default="")
    s.add_argument("--depends", action="append")
    s.add_argument("--interface", action="append")
    s.add_argument("--input", action="append")
    s.add_argument("--output", action="append")
    s.add_argument("--accept", action="append",
                   help="an acceptance criterion (repeatable); one flag is "
                        "one criterion, commas are part of the sentence")
    s.add_argument("--test", action="append",
                   help="a declared test (repeatable); one flag is one test")
    s.add_argument("--conflict", action="append")
    s.add_argument("--provides", action="append",
                   help="an interface id this task publishes (repeatable); the "
                        "plan check orders every declared consumer after it")
    s.add_argument("--consumes", action="append",
                   help="an interface id this task is written against "
                        "(repeatable); it must have exactly one producer, and "
                        "this task must be ordered after it")
    s.add_argument("--tag", action="append")
    s.add_argument("--origin", default="planner",
                   choices=["planner", "optimizer", "replanner", "manager"])
    s.add_argument("--parent", default="", help="task that produced this one")
    s.add_argument("--stage", default="",
                   help="optional agent-chosen optimization activity label")
    s.add_argument("--pass", action="append", dest="bundle_pass",
                   help="a pass packaged by an optimization bundle (repeatable)")
    s.add_argument("--shared-analysis", action="append",
                   help="analysis shared across a bundle's passes (repeatable)")
    s.add_argument("--rollback", default="", help="atomic rollback boundary")
    s.add_argument("--fallback", default="",
                   help="general path a fastpath bundle falls back to")
    s.add_argument("--profile", default="",
                   help="project-relative profiling artifact the bundle derives from")
    s.add_argument("--evidence", action="append",
                   help="a recommendation id supporting this batch of passes (repeatable)")

    s.add_argument("--purpose", choices=["input", "optimization", "advisory"], default="input")

    s = sub.add_parser(
        "task-rework",
        help="send a task back for a defect found in its code (contract unchanged): the "
             "note reaches its next attempt; the alternative to adding a task before the "
             "first full scan")
    s.add_argument("--id", required=True)
    s.add_argument("--note", required=True,
                   help="the defect and where it shows (a report, a reproduction command)")

    s = sub.add_parser(
        "task-amend",
        help="amend an existing task's contract (goal, acceptance, tests, "
             "tags, dependencies, interfaces, provides/consumes, "
             "inputs/outputs). The review locates its findings by task id "
             "and a second definition of an id is refused, so amending is "
             "the legal way to change an existing task; a standing "
             "architecture PASS is invalidated because the reviewed plan "
             "changed")
    s.add_argument("--id", required=True)
    s.add_argument("--reason", required=True,
                   help="why the contract changed (recorded as a Decision)")
    s.add_argument("--force", action="store_true",
                   help="allow amending a DONE/RUNNING task (recorded)")
    s.add_argument("--goal",
                   help="the amended goal (omit to leave unchanged)")
    s.add_argument("--accept", action="append",
                   help="an acceptance criterion (repeatable); one flag is "
                        "one criterion, commas are part of the sentence")
    s.add_argument("--test", action="append",
                   help="a declared test (repeatable); one flag is one test")
    s.add_argument("--tag", action="append")
    s.add_argument("--depends", action="append")
    s.add_argument("--interface", action="append")
    s.add_argument("--provides", action="append")
    s.add_argument("--consumes", action="append")
    s.add_argument("--input", action="append")
    s.add_argument("--output", action="append")

    s = sub.add_parser("review", help="record a review decision")
    s.add_argument("--target", default="architecture")
    s.add_argument("--decision", required=True, choices=["PASS", "REQUEST_CHANGES", "BLOCKED"])
    s.add_argument("--evidence", default="")
    s.add_argument("--gate", default="")

    s = sub.add_parser("next", help="show the next ready task (a handle)")
    s.add_argument("--context", action="store_true",
                   help="also reconstruct the full worker context (large; for "
                        "inspecting a task by hand -- the delegation builds it "
                        "for the child, so the manager never needs it)")
    s = sub.add_parser("start", help="start a task")
    s.add_argument("--id", required=True)
    s.add_argument("--agent", default="")

    s = sub.add_parser("complete", help="mark a task done")
    s.add_argument("--id", required=True)
    s.add_argument("--evidence", default="")

    s = sub.add_parser("fail", help="record an implementation failure or request tests/records")
    s.add_argument("--failure-kind", choices=["implementation", "verification", "bookkeeping"],
                   default="implementation")
    s.add_argument("--id", required=True)
    s.add_argument("--error", default="")

    s = sub.add_parser("handoff",
                       help="end a working period without a verdict (re-dispatch; "
                            "does not consume the failure/debug budgets)")
    s.add_argument("--id", required=True)
    s.add_argument("--reason", required=True,
                   help="why the period ended (recorded, not a failure)")

    s = sub.add_parser("task-dispatch", aliases=["task-input"],
                       help="start a task attempt and return the engine's "
                            "complete Agent-call directive (the bundle itself "
                            "is written to docs/compiler-agent/TASK_INPUTS/)")
    s.add_argument("--id", default="",
                   help="the task to delegate (default: the next ready task)")
    s.add_argument("--budget-chars", type=int, default=0)
    s.add_argument("--payload", action="store_true",
                   help="also return the bundle inline (large; the child reads "
                        "it from disk, so a caller normally wants the handle)")

    s = sub.add_parser("task-report",
                       help="verify a worker's TaskReport and route it "
                            "(complete / fail / design issue / external blocker)")
    s.add_argument("--json", dest="json_text", default="",
                   help="the report as JSON text")
    s.add_argument("--file", default="", help="a file containing the report")
    s.add_argument("--usage", default="",
                   help="child instrumentation as JSON text (usage counters)")
    s.add_argument("--agent-id", default="",
                   help="the child agent id returned by the Agent tool")
    s.add_argument("--child-session-id", default="",
                   help="the child session id, when the harness reports one")
    s.add_argument("--error", default="",
                   help="an execution error to record (child crash / provider error)")

    sub.add_parser("brief",
                   help="the manager's brief: next action, judgment points, open loops, "
                        "recent decisions and budgets (read-only; the hooks inject it)")
    s = sub.add_parser("decision",
                       help="record a manager decision with its one-line reason")
    s.add_argument("--reason", required=True)
    s.add_argument("--intent", default="", help="what the manager will do next because of it")
    sub.add_parser("link-sessions",
                   help="copy session id, duration and token usage of each task attempt "
                        "from the zcode database (read-only) into the invocation ledger")
    s = sub.add_parser("judgment",
                       help="list open judgment points, or resolve one with a one-line reason")
    s.add_argument("--resolve", default="", help="the judgment point id (JP###)")
    s.add_argument("--reason", default="")
    sub.add_parser("resume-dispatch",
                   help="lift the dispatch pause a provider quota stop set")
    s = sub.add_parser("review-accept-residual",
                       help="after 3 REQUEST_CHANGES rounds, proceed with the findings carried")
    s.add_argument("--reason", required=True)
    s = sub.add_parser("merge-queue",
                       help="land queued worktree branches now (also runs at dispatch and report)")

    s = sub.add_parser("verify-task",
                       help="re-run a finished task's declared tests with the contract's "
                            "test_command (run as a background job by task-report)")
    s.add_argument("--task", required=True)

    s = sub.add_parser("attack-score",
                       help="score a journaled grouped-repair challenge check (run as a "
                            "background job by task-report; safe to rerun)")
    s.add_argument("--task", required=True, help="the repair task whose check is pending")
    sub.add_parser("task-stats",
                   help="summarise delegated task attempts and their outcomes")

    s = sub.add_parser("review-input",
                       help="build the bounded architecture-review package for a "
                            "fresh read-only reviewer child (gate G3)")
    s.add_argument("--budget-chars", type=int, default=0)
    s.add_argument("--payload", action="store_true",
                   help="also return the bundle inline (large; the child "
                        "reads it from disk, so a caller normally wants "
                        "the handle)")

    s = sub.add_parser("review-report",
                       help="record a delegated reviewer's verdict verbatim "
                            "(PASS / REQUEST_CHANGES / BLOCKED, gate G3)")
    s.add_argument("--json", dest="json_text", default="",
                   help="the report as JSON text")
    s.add_argument("--file", default="", help="a file containing the report")
    s.add_argument("--agent-id", default="",
                   help="the reviewer child's agent id returned by the Agent tool")

    s = sub.add_parser("issue", help="raise a design issue (triggers replanning)")
    s.add_argument("--observed", required=True)
    s.add_argument("--evidence", default="")
    s.add_argument("--root-cause", default="")
    s.add_argument("--proposed", required=True)
    s.add_argument("--contract", action="append")
    s.add_argument("--case", action="append", help="affected case/object identifier")
    s.add_argument("--file", action="append", help="affected source/module path")
    s.add_argument("--migration", action="append")
    s.add_argument("--regression", action="append")

    s = sub.add_parser("replan", help="apply or reject a design issue")
    s.add_argument("--id", required=True)
    s.add_argument("--reject", action="store_true")
    s.add_argument("--evidence", default="")

    s = sub.add_parser("advance", help="advance exactly one phase")
    s.add_argument("--reason", default="")

    s = sub.add_parser("transition", help="explicitly set the next phase")
    s.add_argument("phase")
    s.add_argument("--reason", default="")

    s = sub.add_parser("regression-prepare", help="seal the full case manifest before execution")
    s.add_argument("--manifest", required=True)
    s = sub.add_parser("regression-record", help="bind the executed per-case report")
    s.add_argument("--file", required=True)
    s = sub.add_parser("attack-checks", help="configure default-on private challenge checks for grouped repairs")
    s.add_argument("--disable", action="store_true", help="explicitly disable checks before the first group")
    s.add_argument("--attack-seconds", type=int, default=300)
    s.add_argument("--check-seconds", type=int, default=600)
    s = sub.add_parser("task-submit", help="atomically submit manager-authored tasks; bind repairs to run_id")
    s.add_argument("--file", required=True)
    sub.add_parser("migration-preview", help="read-only regression migration assessment")

    s = sub.add_parser("validate", help="record final validation results")
    s.add_argument("--result", action="append", default=[],
                   help="name=true|false (repeatable)")
    s.add_argument("--scope", default="",
                   help="optional description of the validation; completion requires all input groups")
    s.add_argument("--cases-json", dest="cases_json", default="",
                   help="executed case count per tier as JSON (tier -> integer); "
                        "gate G8 compares it to the declared case totals")
    s.add_argument("--cases-file", default="",
                   help="a file holding that JSON object")

    s = sub.add_parser("optimize", help="record the measured optimization result (gate G9)")
    s.add_argument("--metric", required=True,
                   help="the measured quantity, named from the project's facts")
    s.add_argument("--unit", default="",
                   help="the metric's unit; must match the objective's unit")
    s.add_argument("--direction", default="lower_is_better",
                   choices=["lower_is_better", "higher_is_better"])
    s.add_argument("--baseline", type=float, required=True)
    s.add_argument("--final", type=float, required=True)
    s.add_argument("--goal", default="improve", choices=["improve", "hold"])
    s.add_argument("--check", action="append", default=[],
                   help="a correctness check, name=true|false[@evidence-path] "
                        "(repeatable); the cited artifact is hashed so the check "
                        "cannot outlive its evidence")
    s.add_argument("--cross-check", default="",
                   help="a runtime cross-check, name=value (recorded alongside a static metric)")
    s.add_argument("--cross-check-unit", default="",
                   help="unit for --cross-check")
    s.add_argument("--workload-json", default="",
                   help="optional measured workload metadata as JSON (name, evidence)")
    s.add_argument("--profile-json", default="",
                   help="the real profiler artifact for the round as JSON "
                        "{tool, artifact}; recorded so asserted counters are "
                        "verifiable (an advisory finding if absent)")

    s = sub.add_parser("group-order",
                       help="record the corpus's own tier order (gate G2 checks "
                            "declared support sets against it)")
    s.add_argument("--group", action="append", default=[],
                   help="a group name, in the corpus's declared order (repeatable)")
    s.add_argument("--source", default="",
                   help="the corpus file that declares the order")

    s = sub.add_parser("operator-set",
                       help="record which corpus files are operators; no flag shows the current scope")
    s.add_argument("--glob", default="",
                   help="one or more comma-separated patterns relative to "
                        "the corpus root, e.g. '*/operators/*.py' or "
                        "'basic/*.py,bench/*.py'")
    s.add_argument("--source", default="",
                   help="the corpus file or layout the pattern was read from")

    s = sub.add_parser("record-case-totals",
                       help="record the corpus's declared case count per tier "
                            "(gate G8 compares the executed count to it)")
    s.add_argument("--json", dest="cases_json", default="",
                   help="a JSON object of tier -> positive integer")
    s.add_argument("--file", default="", help="a file holding that JSON object")
    s.add_argument("--source", default="",
                   help="the corpus file that declares the totals")

    s = sub.add_parser("api-spec",
                       help="record the source language's declared surface, "
                            "read from its specification (gate G5 counts "
                            "coverage against this, not against the corpus)")
    s.add_argument("--json", dest="api_json", default="",
                   help="a JSON list of {name, parameters, tier, corpus_calls, "
                        "out_of_scope}; parameters is required -- the corpus "
                        "calls constructs with their defaults, so an "
                        "unrecorded parameter surface is a refusal waiting for "
                        "the next caller; corpus_calls > 0 makes the construct "
                        "one the plan must own before the census")
    s.add_argument("--file", default="", help="a file holding that JSON list")
    s.add_argument("--source", default="",
                   help="the specification the surface was read from")
    s.add_argument("--version", default="",
                   help="the version of that specification")

    s = sub.add_parser("frontend-coverage",
                       help="record the coverage matrix against the declared "
                            "surface (one row per declared construct)")
    s.add_argument("--json", dest="coverage_json", default="",
                   help="a JSON list of {item, status, parameters_covered, "
                        "evidence, ir_construct, refusal_witness}")
    s.add_argument("--file", default="", help="a file holding that JSON list")
    s.add_argument("--source", default="")
    s.add_argument("--version", default="")

    s = sub.add_parser("fuzz-campaign",
                       help="record optional campaign outcomes for coverage diagnostics")
    s.add_argument("--generator", required=True,
                   help="the project's command that generated the selected cases")
    s.add_argument("--reference", required=True,
                   help="what each case was compared against")
    s.add_argument("--json", dest="campaign_json", default="",
                   help="a JSON list of {id, item, outcome, diagnostic, observed}")
    s.add_argument("--file", default="", help="a file holding that JSON list")
    s.add_argument("--seed", default="")
    s.add_argument("--plan-digest", default="")

    s = sub.add_parser("heldout",
                       help="declare the held-out (outer-ring) set the agent "
                            "never develops against; it must live outside the "
                            "scanned corpus root")
    s.add_argument("--path", required=True,
                   help="project-relative path, outside the corpus root")
    s.add_argument("--json", dest="heldout_json", default="",
                   help="a JSON object of tier -> positive case count")
    s.add_argument("--file", default="", help="a file holding that JSON object")
    s.add_argument("--sealed-digest", default="",
                   help="the digest sealing the set; recomputed at G8")
    s.add_argument("--taxonomy", action="append", default=[],
                   help="a failure category, declared BEFORE the run "
                        "(repeatable; all three of declared-unsupported, "
                        "in-spec-defect, corpus-defect are required)")

    s = sub.add_parser("heldout-result",
                       help="record the one execution of the held-out set "
                            "(final validation)")
    s.add_argument("--json", dest="result_json", default="",
                   help="a JSON object of tier -> executed case count")
    s.add_argument("--file", default="", help="a file holding that JSON object")
    s.add_argument("--failures", default="",
                   help="a JSON object of declared category -> failure count")
    s.add_argument("--evidence", default="",
                   help="the report the counts were read from")

    s = sub.add_parser("narrow-scope",
                       help="declare a smaller supported set: a prefix of the "
                            "corpus tier order (the honest outcome when a class "
                            "cannot be implemented)")
    s.add_argument("--group", action="append", default=[],
                   help="a supported group, in tier order (repeatable)")
    s.add_argument("--reason", required=True, help="why the scope is narrowed")

    s = sub.add_parser("widen-scope",
                       help="extend the declared supported set (still a prefix of "
                            "the corpus tier order) and re-plan for the added tiers")
    s.add_argument("--group", action="append", default=[],
                   help="a supported group, in tier order (repeatable)")
    s.add_argument("--reason", required=True, help="why the deliverable grew")

    s = sub.add_parser("execution-model",
                       help="record the execution-model mapping (gate G3)")
    s.add_argument("--work-unit", required=True,
                   help="the parallel unit of work, named from the project's facts")
    s.add_argument("--workers-default", type=int, required=True)
    s.add_argument("--workers-max", type=int, required=True)
    s.add_argument("--mechanism", required=True,
                   help="the work distribution mechanism")
    s.add_argument("--partition", action="append", default=[],
                   help="a partition policy (repeatable)")
    s.add_argument("--synchronization", action="append", default=[],
                   help="a synchronization requirement (repeatable, may be empty)")
    s.add_argument("--safety", default="",
                   help="the condition under which concurrent workers are valid")
    s.add_argument("--fallback", default="",
                   help="the behaviour when that condition does not hold")
    s.add_argument("--evidence", action="append", default=[],
                   help="where a value came from: cite the recorded fact "
                        "(F###) it was read from (repeatable)")

    s = sub.add_parser("parallel-evidence",
                       help="record the measured parallel evidence (gate G8)")
    s.add_argument("--metric", required=True)
    s.add_argument("--direction", default="lower_is_better",
                   choices=["lower_is_better", "higher_is_better"])
    s.add_argument("--workers", action="append", type=int, default=[],
                   help="a measured worker count (repeatable)")
    s.add_argument("--baseline", type=float, required=True)
    s.add_argument("--final", type=float, required=True)
    s.add_argument("--required-speedup", type=float, required=True)
    s.add_argument("--observed-workers", type=int, required=True)
    s.add_argument("--parallelism-scope", default="generated-code",
                   choices=["generated-code", "harness"],
                   help="what the measured parallelism belongs to; only generated-code "
                        "can close the project")
    s.add_argument("--work-unit", default="",
                   help="the parallel unit the artifact executes (must match EXECUTION_MODEL)")
    s.add_argument("--artifact", default="",
                   help="the single compiled artifact run at every worker count")
    s.add_argument("--worker-evidence", action="append", default=[],
                   help="how the work was split inside the artifact, one entry per "
                        "worker (repeatable)")
    s.add_argument("--check", action="append", default=[],
                   help="a correctness check, name=true|false[@evidence-path] "
                        "(repeatable)")
    s.add_argument("--scope", required=True,
                   help="which workload and worker counts were measured")
    s.add_argument("--measurement-tool", required=True,
                   help="the declared runtime timing tool")
    s.add_argument("--measurement-unit", required=True)
    s.add_argument("--measurement-warmups", type=int, default=1)
    s.add_argument("--measurement-samples", type=int, default=3)

    s = sub.add_parser("finish", help="close the project (requires G8)")

    s = sub.add_parser("reopen",
                       help="start another optimization round from a DONE project")
    s.add_argument("--reason", default="")

    s = sub.add_parser("audit-snapshot",
                       help="write the stop snapshot the audit agent consumes")
    s.add_argument("--reason", default="")

    sub.add_parser("attempt-budget",
                   help="the launcher's bounded-attempt policy "
                        "(seconds + the reason to record when it expires)")

    s = sub.add_parser("attempt-outcome",
                       help="classify a finished attempt from the launcher's "
                            "recording (a provider error that produced no "
                            "final answer is not progress)")
    s.add_argument("--attempt", type=int, default=None,
                   help="the attempt number whose recording to classify "
                        "(default: the highest-numbered attempt file)")
    s.add_argument("--exit-code", type=int, default=None,
                   help="the harness process's exit status (0 = clean)")
    s.add_argument("--timed-out", action="store_true",
                   help="the attempt was killed by the watchdog, not the provider")

    s = sub.add_parser("next-prompt",
                       help="print the next supervisor prompt (workflow policy)")
    s.add_argument("--after-stop", action="store_true",
                   help="this attempt follows a run that stopped before DONE")
    s.add_argument("--timed-out", action="store_true",
                   help="the previous attempt was killed for exceeding its budget")
    s.add_argument("--kill-kind", default="", choices=["", "hard", "stall", "progress"],
                   help="why the previous attempt was killed")
    s.add_argument("--kickoff", default="",
                   help="a project kickoff file to use for a fresh run")
    s.add_argument("--resumed", action="store_true",
                   help="the launcher continues the previous manager session")
    s.add_argument("--plain", action="store_true",
                   help="print only the prompt text")

    s = sub.add_parser("supervisor-status",
                       help="is the run terminal, and what should a launcher do next")
    s.add_argument("--after-stop", action="store_true")

    sub.add_parser("status", help="show phase, gates, tasks (JSON)")
    s = sub.add_parser("gates", help="evaluate core gates")
    s.add_argument("--diagnostics", action="store_true", help="also evaluate optional historical diagnostics")
    sub.add_parser("tasks", help="list tasks (JSON)")
    s = sub.add_parser(
        "knowledge",
        help="inspect the shared compiler knowledge a capability is served (read-only)")
    s.add_argument("--capability", default="",
                   help="planning | review | coding | integration | optimization | debugging")
    s.add_argument("--tag", action="append",
                   help="a task tag, to resolve the declared component files (repeatable)")
    s.add_argument("--text", action="store_true",
                   help="print the assembled knowledge text instead of the summary")
    s = sub.add_parser("failure-census",
                       help="validate a failure census, or bind it to the run "
                            "output it was computed from (--record)")
    s.add_argument("--file", required=True, help="path to FAILURE_CENSUS.json")
    s.add_argument("--record", action="store_true",
                   help="have the engine take the binding: it resolves the "
                        "census's cited `source`, digests both files and "
                        "records them, so a class batch can close against a "
                        "count that cites an artifact instead of itself")
    s = sub.add_parser("perf-census",
                       help="validate a performance census, or bind it "
                            "(--record); the engine computes every kernel's "
                            "efficiency from its work and the recorded anchors")
    s.add_argument("--file", default="PERF_CENSUS.json",
                   help="path to the census (default PERF_CENSUS.json)")
    s.add_argument("--record", action="store_true",
                   help="bind the census and its cited run output by digest; "
                        "recording does not create tasks or prescribe iterations")
    s = sub.add_parser("heldout-perf",
                       help="record the held-out set's efficiency (a census "
                            "whose kernels all have source heldout) as an "
                            "observation; it never blocks a gate")
    s.add_argument("--file", required=True,
                   help="path to the held-out performance census")
    s = sub.add_parser("context", help="reconstruct context for one task")
    s.add_argument("--id", required=True)

    s = sub.add_parser("debug-input", help="build the bounded debug package for a task")
    s.add_argument("--id", required=True)
    s.add_argument("--hint", default="", help="a reproduction command or observed failure")
    s.add_argument("--trigger", default="explicit",
                   choices=["explicit", "threshold", "manual"])
    s.add_argument("--hypothesis", action="append", default=[],
                   help="a hypothesis already tried (repeatable)")
    s.add_argument("--budget-chars", type=int, default=16000)
    s.add_argument("--session", default="")
    s.add_argument("--payload", action="store_true",
                   help="also return the bundle inline (large; the child "
                        "reads it from disk, so a caller normally wants "
                        "the handle)")

    s = sub.add_parser("debug-report", help="record a debug report and route it")
    s.add_argument("--manual", action="store_true",
                   help="allow an unbound report (operator-authored compatibility record)")
    s.add_argument("--json", dest="json_text", default="", help="the report as JSON text")
    s.add_argument("--file", default="", help="a file containing the report")
    s.add_argument("--usage", default="", help="instrumentation as JSON text")
    s.add_argument("--accepted", action="store_true",
                   help="the caller adopted the reported fix")
    s.add_argument("--rejected", action="store_true",
                   help="the caller considered and rejected the reported fix "
                        "(neither flag records `unknown`)")
    s.add_argument("--error", default="", help="an execution error to record")

    sub.add_parser("debug-stats", help="summarise debug-agent invocations and memory")
    sub.add_parser("debug-notes", help="print the curated debug memory")
    s = sub.add_parser("debug-memory", help="inspect or import shared cross-project debug memory")
    s.add_argument("action", choices=["stats", "retrieve", "import"])
    s.add_argument("--project", default="", help="project root to import")
    s.add_argument("--query", default="", help="text to fingerprint for retrieval")

    s = sub.add_parser("close-invocations",
                       help="terminate debug/audit invocations that never reported")
    s.add_argument("--error", default="",
                   help="the terminal error to record (default: did not complete)")
    s = sub.add_parser("invocation-heartbeat",
                       help="update an open debug/audit/task invocation heartbeat")
    s.add_argument("--kind", choices=["debug", "audit", "task"], required=True)
    s.add_argument("--id", required=True)
    s.add_argument("--child-pid", type=int, default=None,
                   help="the spawned child session pid, recorded with the heartbeat")

    s = sub.add_parser("reconcile-running",
                       help="reclaim tasks only when the owning session is confirmed ended")
    s.add_argument("--reason", default="", help="why the RUNNING task(s) are orphaned")
    s.add_argument("--force", action="store_true",
                   help="confirm the owning session ended; only safe at a serialized attempt boundary")
    s.add_argument("--min-age", type=float, default=300.0,
                   help="additional age guard after --force confirms the owner ended "
                        "(default 300 seconds)")

    sub.add_parser("ensure-gitignore",
                   help="ensure the project ignores generated crash artifacts "
                        "(a core dump must never enter the history)")

    # -- audit agent (the manager of the run) ------------------------------
    s = sub.add_parser("audit-input",
                       help="build the bounded audit package for a trigger")
    s.add_argument("--trigger", default="drive",
                   choices=["drive", "stop", "completion"])
    s.add_argument("--reason", default="")
    s.add_argument("--budget-chars", type=int, default=0)
    s.add_argument("--session", default="")
    s.add_argument("--base", default="",
                   help="workflow root that owns the cross-project memory base")
    s.add_argument("--payload", action="store_true",
                   help="also return the bundle inline (large; the child "
                        "reads it from disk, so a caller normally wants "
                        "the handle)")

    s = sub.add_parser("audit-report", help="record an audit report and route it")
    s.add_argument("--json", dest="json_text", default="", help="the report as JSON text")
    s.add_argument("--file", default="", help="a file containing the report")
    s.add_argument("--usage", default="", help="instrumentation as JSON text")
    s.add_argument("--error", default="", help="an execution error to record")
    s.add_argument("--base", default="")

    sub.add_parser("audit-stats", help="summarise audit-agent invocations and memory")
    sub.add_parser("audit-notes", help="print the project audit memory")

    s = sub.add_parser("audit-objective",
                       help="write the optimization objective the audit agent owns")
    s.add_argument("--metric", required=True)
    s.add_argument("--unit", default="",
                   help="the metric's unit; a mismatch with the measurement is invalid")
    s.add_argument("--direction", default="lower_is_better",
                   choices=["lower_is_better", "higher_is_better"])
    s.add_argument("--goal", default="improve", choices=["improve", "hold"])
    s.add_argument("--metric-class", default="",
                   help="memory | compute | time | cycles | other (opaque label)")
    s.add_argument("--target", type=float, default=None)
    s.add_argument("--upper-bound", type=float, default=None,
                   help="theoretical best value of the metric (roofline)")
    s.add_argument("--min-efficiency", type=float, default=0.0,
                   help="required achieved/theoretical fraction in [0,1]")
    s.add_argument("--achievable", type=float, default=None,
                   help="the best value MEASURED to be reachable on this machine "
                        "(required when --min-efficiency > 0: a required fraction is "
                        "otherwise a free parameter a run can lower until it passes)")
    s.add_argument("--achievable-source", default="",
                   help="the Fact id (F###) that records the achievable value")
    s.add_argument("--min-improvement", type=float, default=0.0)
    s.add_argument("--required-speedup", type=float, default=1.0)
    s.add_argument("--max-rounds", type=int, default=3)
    s.add_argument("--noise-fraction", type=float, default=0.0,
                   help="measurement noise floor in [0,1); a gain at or below it is not a gain")
    s.add_argument("--noise-source", default="",
                   help="the Fact id (F###) recording the measurement spread the noise "
                        "floor was derived from (required when --noise-fraction > 0)")
    s.add_argument("--max-flat-rounds", type=int, default=2,
                   help="stop reopening after this many flat rounds")
    s.add_argument("--check", action="append", default=[])
    s.add_argument("--rationale", default="")
    s.add_argument("--derived-from", action="append", default=[])

    s = sub.add_parser("audit-objective-status",
                       help="evaluate the objective against the measured result")

    s = sub.add_parser("audit-memory", help="inspect/validate the cross-project base")
    s.add_argument("--base", default="")
    s.add_argument("--validate", action="store_true")

    s = sub.add_parser(
        "liveness",
        help="seconds since this attempt last showed life: the project tree "
             "(excluding .git and .zcode-attempts) plus the session files "
             "passed with --session. The launcher records this attempt's own "
             "session files and passes exactly those; a shared session "
             "directory is never globbed, because another run's activity "
             "must not keep a stuck attempt alive")
    s.add_argument("--session", action="append", default=[],
                   help="a session/rollout file this attempt owns (repeatable)")
    _add_opt_parsers(sub)
    return p


def _add_opt_parsers(sub) -> None:
    """``opt-*``: single-operator optimization campaigns (``/workflow-optimize``).

    They never take the engine's state lock or touch PROJECT_STATE.json, so a
    campaign can run beside a workflow run (see ``compiler_agent/opt_campaign.py``).
    """
    s = sub.add_parser("opt-start", help="start (or resume) an optimization campaign for one operator")
    s.add_argument("--op", required=True, help="corpus operator: name, file stem or suite path")
    s.add_argument("--base", default="", help="commit to optimize from (default: the project HEAD)")
    s.add_argument("--rounds", type=int, default=3, help="candidate budget")
    s.add_argument("--threshold", type=float, default=2.0,
                   help="minimum improvement (and maximum guard regression), percent")
    s.add_argument("--threads", default="1,2,4,8", help="thread counts to measure the target at")
    s.add_argument("--bench-shape", action="append", default=[],
                   help="extra steady-state shape, e.g. 1,8,256,64 (repeatable); when given, the "
                        "metric is taken over these shapes only")
    s.add_argument("--guard", type=int, default=8, help="number of neighbouring guard operators")
    s.add_argument("--worktree", default="", help="worktree path (default: <project>-opt-<op>)")
    s.add_argument("--parallel", type=int, default=4, help="operators measured at once (max 8)")
    sub.add_parser("opt-brief", help="the optimization session's short state text (hooks)")
    for name, text in (("opt-status", "campaign state and the next action"),
                       ("opt-check", "lint and measure the committed candidate"),
                       ("opt-profile", "hot symbols and blocks of the latest measurement"),
                       ("opt-wait", "wait (bounded) for the running measurement"),
                       ("opt-remeasure", "repeat a failed measurement"),
                       ("opt-accept", "keep the measured candidate"),
                       ("opt-reject", "reset the worktree to the best result"),
                       ("opt-finish", "write the record and run the final regression"),
                       ("opt-close", "close the campaign")):
        s = sub.add_parser(name, help=text)
        s.add_argument("--op", default="", help="campaign operator (default: the only open one)")
        if name in ("opt-accept", "opt-reject"):
            s.add_argument("--reason", default="")
        if name == "opt-wait":
            s.add_argument("--timeout", type=float, default=240.0)
        if name == "opt-profile":
            s.add_argument("--label", default="", help="measurement label (default: the latest)")
        if name == "opt-finish":
            s.add_argument("--scope", default="full", choices=["full", "family", "guard"])
        if name == "opt-close":
            s.add_argument("--remove-worktree", action="store_true")


def _run_opt(args, root: Path) -> int:
    from . import opt_campaign as oc
    try:
        if args.cmd == "opt-brief":
            print(oc.brief(root))
            return 0
        if args.cmd == "opt-start":
            shapes = [[int(x) for x in shape.replace("x", ",").split(",") if x.strip()]
                      for shape in args.bench_shape]
            threads = [int(t) for t in str(args.threads).split(",") if t.strip()]
            result = oc.start(root, args.op, base=args.base, rounds=args.rounds,
                              threshold_pct=args.threshold, threads=threads, bench_shapes=shapes,
                              guard_limit=args.guard, worktree=args.worktree, parallel=args.parallel)
        elif args.cmd == "opt-status":
            result = oc.status(root, args.op)
        elif args.cmd == "opt-check":
            result = oc.check(root, args.op)
        elif args.cmd == "opt-profile":
            result = oc.profile(root, args.op, args.label)
        elif args.cmd == "opt-wait":
            result = oc.wait(root, args.op, args.timeout)
        elif args.cmd == "opt-remeasure":
            result = oc.remeasure(root, args.op)
        elif args.cmd == "opt-accept":
            result = oc.accept(root, args.op, args.reason)
        elif args.cmd == "opt-reject":
            result = oc.reject(root, args.op, args.reason)
        elif args.cmd == "opt-finish":
            result = oc.finish(root, args.op, scope=args.scope)
        else:
            result = oc.close(root, args.op, args.remove_worktree)
    except (oc.CampaignError, RuntimeError, ValueError) as exc:
        _print({"error": str(exc)})
        return 1
    _print(result)
    return 0


#: Commands that move the run or change other tasks.  The manager runs them
#: through the MCP adapter (which sets COMPILER_AGENT_MANAGER=1); a worker's
#: Bash reaches the same CLI, and a recorded worker once raised and rejected
#: its own design issue mid-attempt.
MANAGER_COMMANDS = frozenset({
    "task", "task-submit", "task-amend", "task-dispatch", "task-input", "start", "complete",
    "fail", "handoff", "issue", "replan", "advance", "transition", "reopen", "finish",
    "review-input", "debug-input", "audit-input", "close-invocations", "reconcile-running",
    "regression-prepare", "regression-record", "attack-checks", "narrow-scope",
    "widen-scope", "validate", "init", "judgment", "resume-dispatch",
    "review-accept-residual", "merge-queue", "decision", "task-rework",
})

#: Roles that run as delegated workers.  A worker's Bash may export this, and a
#: worker attempt's own worktree lives under ``.workflow/wt/``.
WORKER_ROLES = frozenset({"coder", "breaker", "reviewer", "debugger", "auditor",
                          "integrator", "worker"})


def _worker_context(root: Path) -> bool:
    if os.environ.get("COMPILER_AGENT_ROLE", "").strip().lower() in WORKER_ROLES:
        return True
    try:
        cwd = Path.cwd().resolve()
    except OSError:
        return False
    worktrees = (root / ".workflow" / "wt").resolve()
    return cwd == worktrees or worktrees in cwd.parents


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.root).resolve()
    if args.cmd == "verify-task":
        from .verify_task import run as verify_run
        try:
            _print(verify_run(root, args.task))
            return 0
        except (ValueError, WorkflowError) as exc:
            _print({"error": str(exc), "task_id": args.task})
            return 1
    if args.cmd.startswith("opt-"):
        # No engine state lock: a campaign runs beside a workflow run.
        return _run_opt(args, root)
    if args.cmd == "attack-score":
        # Takes the state lock itself, and never while the broker runs.
        from .attack_checks import resolve_deferred
        try:
            _print(resolve_deferred(root, args.task))
            return 0
        except (ValueError, WorkflowError) as exc:
            _print({"error": str(exc), "task_id": args.task})
            return 1
    # B23: serialise the whole load-modify-save operation.  Two tool calls issued
    # in parallel are separate processes; without this they load the same state
    # and one overwrites the other's change.  The lock is released at exit (the
    # process is one command and short-lived).
    _lock = Workspace(root).lock()
    _lock.__enter__()
    atexit.register(lambda: _lock.__exit__(None, None, None))
    eng = Engine(root)
    out = args.json

    try:
        manager = os.environ.get("COMPILER_AGENT_MANAGER") == "1"
        if not manager and args.cmd in MANAGER_COMMANDS and _worker_context(root):
            raise WorkflowError(
                f"`{args.cmd}` is a manager command; a worker files only its own report "
                "(task-report / review-report / debug-report / audit-report) and records "
                "(fact, assume). Put follow-up work in the report's remaining_work.")
        if args.cmd in eng.PHASE_COMMANDS and not manager:
            eng.refuse_while_delegated(args.cmd)
        if args.cmd == "init":
            from .model import ProjectState
            from .resource_evidence import is_a100
            if not is_a100(ProjectState(inputs={"chip": args.chip}), root):
                raise WorkflowError("this branch requires a target description declaring Knowledge profile: k3-a100")
            eng.bootstrap(args.project or root.name, args.chip, args.ops)
            # A fresh bootstrap immediately enters environment analysis.
            if eng.state.phase == "BOOTSTRAP":
                eng.advance("bootstrap")
            result = eng.status()

        elif args.cmd == "ingest-chip":
            facts = eng.ingest_chip()
            result = {"facts_added": len(facts), "ids": [f.id for f in facts]}

        elif args.cmd in ("target-fetch", "target-import"):
            metadata = dict(version=args.version, category=args.category,
                            applies_when=args.applies_when, title=args.title, parent=args.parent)
            if args.cmd == "target-fetch":
                result = target_material.fetch(root, args.url, name=args.name, **metadata)
            else:
                path = target_material._inside(root, args.file)
                result = target_material.archive(root, path.read_bytes(),
                            name=args.name or path.name, source=args.source or args.file, **metadata)
            eng.state.inputs["target_pack"] = target_material.declared(root)
            eng.state.log(args.cmd, result["id"])
            eng.save()

        elif args.cmd == "target-search":
            result = target_material.search(root, args.query, category=args.category, limit=args.limit)

        elif args.cmd == "target-material-status":
            result = target_material.verify(root)

        elif args.cmd == "target-source":
            result = target_material.source(root, args.id)

        elif args.cmd == "resource-evidence-check":
            from .resource_evidence import inspect
            result = inspect(root, args.file)
            if not result["ok"]:
                raise WorkflowError("resource evidence failed: " + "; ".join(result["errors"]))

        elif args.cmd == "ingest-ops":
            result = eng.ingest_ops()

        elif args.cmd == "architecture-check":
            from . import architecture as architecture_mod
            from . import vcs as vcs_mod
            if args.declaration_only and args.require_materialized:
                raise WorkflowError("--declaration-only and --require-materialized "
                                    "are mutually exclusive")
            # Derived from the recorded phase, not from a prompt: before
            # implementation the contract is a declaration and nothing it names
            # exists yet, so demanding the tree is what pushes a planner into
            # writing it.  The gates are unchanged -- G5 still requires the
            # materialisation, from the phase that owes it.
            materialize = architecture_mod.materialization_required(eng.state.phase)
            if args.declaration_only:
                materialize = False
            elif args.require_materialized:
                materialize = True
            result = architecture_mod.check(root, require_materialized=materialize)
            result["materialization_required"] = materialize
            if not result["ok"]:
                raise WorkflowError("architecture constraints failed: " + "; ".join(result["errors"]))
            if not materialize and args.run:
                raise WorkflowError(
                    "the declared verification cannot run before the contract is "
                    f"materialised (phase {eng.state.phase}): "
                    f"{len(result['pending'])} declared path(s) do not exist yet. "
                    "Executing it is implementation work; pass "
                    "--require-materialized only once the tree exists")
            if result.get("ok"):
                # Report the recorded verification *without* running it: the
                # advisory findings have to be visible where a planner looks for
                # them, and a stale/absent record is a blocking finding.
                result["verification_status"] = architecture_mod.verification_status(root)
            if args.run:
                timeout = args.timeout or architecture_mod.DEFAULT_RUN_TIMEOUT
                record = architecture_mod.run_verification(
                    root, timeout=timeout,
                    total_timeout=(args.total_timeout
                                   or architecture_mod.DEFAULT_TOTAL_TIMEOUT),
                    revision=vcs_mod.head(root) or "")
                status = architecture_mod.verification_status(root, artifact=record)
                result.update({"verification": record, "verification_status": status})
                if not status["ok"]:
                    # A declared test that failed, or a test file that changed since
                    # the recorded run, is a real failure — not a maturity one.
                    raise WorkflowError(
                        "declared verification failed: " + "; ".join(status["errors"][:6]))

        elif args.cmd == "remap-path":
            result = eng.remap_contract_path(args.from_path, args.to_path,
                                             args.reason)

        elif args.cmd == "render-agents":
            from . import architecture as architecture_mod
            result = {"path": str(architecture_mod.write_agents(root))}

        elif args.cmd == "fact":
            f = eng.add_fact(args.statement, args.source, args.category, args.confidence,
                             origin=args.origin)
            result = f.to_dict()

        elif args.cmd == "assume":
            a = eng.add_assumption(args.statement, args.why, args.method, args.risk)
            result = a.to_dict()

        elif args.cmd == "memory-adopt":
            result = eng.record_memory_adoption(args.id, args.reference,
                                                args.evidence).to_dict()

        elif args.cmd == "task":
            fields = dict(
                purpose=args.purpose,
                goal=args.goal, capability=args.capability, gate=args.gate,
                inputs=_split(args.input), outputs=_split(args.output),
                dependencies=_split(args.depends), interfaces=_split(args.interface),
                acceptance=_lines(args.accept), tests=_lines(args.test),
                conflicts=_split(args.conflict),
                provides=_split(args.provides), consumes=_split(args.consumes),
                tags=_split(args.tag), task_id=args.id or eng.state.new_task_id(),
                origin=args.origin, parent_task=args.parent,
                optimization_stage=args.stage,
                bundle_passes=_split(args.bundle_pass),
                shared_analysis=_split(args.shared_analysis),
                rollback_boundary=args.rollback,
                fastpath_fallback=args.fallback,
                profile_artifact=args.profile,
                bundle_evidence=args.evidence)
            fields["attempt_limit"] = args.attempt_limit
            eng.submit_tasks({"submission_id": "task:" + fields["task_id"], "tasks": [fields]})
            result = eng.state.task(fields["task_id"]).to_dict()

        elif args.cmd == "task-rework":
            result = eng.rework_task(args.id, args.note).to_dict()

        elif args.cmd == "task-amend":
            # `None` (the flag never appeared) means "leave the field alone";
            # an explicit list replaces it.  Only contract fields are
            # reachable -- lifecycle (status, attempts, evidence, ...) has no
            # flag here at all.
            kwargs = {}
            if args.goal is not None:
                kwargs["goal"] = args.goal
            for flag, field, parse in (
                    ("accept", "acceptance", _lines),
                    ("test", "tests", _lines),
                    ("tag", "tags", _split),
                    ("depends", "dependencies", _split),
                    ("interface", "interfaces", _split),
                    ("provides", "provides", _split),
                    ("consumes", "consumes", _split),
                    ("input", "inputs", _split),
                    ("output", "outputs", _split)):
                values = getattr(args, flag)
                if values is not None:
                    kwargs[field] = parse(values)
            t = eng.amend_task(args.id, reason=args.reason,
                               force=args.force, **kwargs)
            result = t.to_dict()

        elif args.cmd == "review":
            r = eng.record_review(args.target, args.decision, args.evidence, args.gate)
            result = r.to_dict()

        elif args.cmd == "next":
            result = (eng.next(with_context=args.context)
                      or {"task": None, "reason": "no ready task"})

        elif args.cmd == "start":
            result = eng.start_task(args.id, args.agent).to_dict()

        elif args.cmd == "complete":
            result = eng.complete_task(args.id, args.evidence).to_dict()

        elif args.cmd == "fail":
            result = eng.fail_task(args.id, args.error, failure_kind=args.failure_kind).to_dict()

        elif args.cmd == "handoff":
            result = eng.handoff_task(args.id, args.reason).to_dict()

        elif args.cmd in ("task-dispatch", "task-input"):
            result = _handle_only(
                eng.build_task_input(args.id or "",
                                     budget_chars=args.budget_chars), args)

        elif args.cmd == "task-report":
            text = args.json_text
            if args.file:
                text = Path(args.file).read_text()
            if not text:
                text = sys.stdin.read()
            usage = json.loads(args.usage) if args.usage else None
            try:
                report = parse_task_report(text)
            except TaskWorkerError:
                # Preserve the attempt and raw report for supplementation.
                # A formatting error is not an executed compiler failure.
                if not any(t.capability == "attack" and t.status == "RUNNING" for t in eng.state.tasks):
                    (eng.ws.state_dir / "task-report-unparsed.txt").write_text(text)
                eng.state.log("task-record-warning", "supplement unparseable report; invocation remains open")
                eng.save()
                raise
            task = eng.state.task(report.task_id)
            if args.file and task and task.capability == "attack":
                source_path = Path(args.file).resolve()
                if (source_path.is_relative_to(root.resolve())
                        and not source_path.is_relative_to((root / task.outputs[0]).resolve())):
                    raise TaskWorkerError("write attack report files only inside the attack output directory")
            defer = os.environ.get("COMPILER_AGENT_SYNC_ATTACK") != "1"
            result = eng.record_task_report(
                report, usage=usage, agent_id=args.agent_id,
                child_session_id=args.child_session_id, error=args.error,
                defer_checks=defer)
            check = result.get("challenge_check") or {}
            if check.get("deferred"):
                from . import jobs
                check["job_id"] = jobs.start(
                    root, [sys.executable, "-m", "compiler_agent", "--root", str(root), "--json",
                           "attack-score", "--task", report.task_id],
                    kind="attack-score", label=f"attack-score {report.task_id}")
            landed = (result.get("worktree") or {}).get("state") in (None, "merged")
            task_now = eng.state.task(report.task_id)
            if (result.get("outcome") == "COMPLETED" and landed and task_now is not None
                    and task_now.status == "DONE"):
                from .verify_task import plan as verify_plan
                if verify_plan(eng, task_now):
                    from . import jobs
                    result["verification_job"] = jobs.start(
                        root, [sys.executable, "-m", "compiler_agent", "--root", str(root), "--json",
                               "verify-task", "--task", report.task_id],
                        kind="verify-task", label=f"verify-task {report.task_id}")
            try:
                from .zcode_link import link as link_sessions
                link_sessions(eng, [report.invocation_id or ""])
            except Exception:                       # noqa: BLE001 - observability only
                pass
            # A short receipt: echoing the whole task made workers think the
            # report had not landed and file it again (33 sessions).
            task_view = result.get("task") or {}
            result["task"] = {k: task_view.get(k) for k in ("id", "status", "attempts")
                              if k in task_view}

        elif args.cmd == "task-stats":
            result = eng.task_stats()

        elif args.cmd == "brief":
            from . import brief as brief_mod
            result = brief_mod.build(eng)
            result["text"] = brief_mod.render(result)

        elif args.cmd == "decision":
            if not args.reason.strip():
                raise WorkflowError("a decision needs its one-line reason")
            detail = args.reason.strip()[:300] + (f" -> {args.intent.strip()[:200]}" if args.intent.strip() else "")
            eng.state.log("decision", detail)
            eng.save()
            result = {"recorded": detail}

        elif args.cmd == "link-sessions":
            from .zcode_link import link as link_sessions
            linked = link_sessions(eng)
            result = {"linked": len(linked), "rows": linked[:20]}

        elif args.cmd == "judgment":
            from . import judgment
            if args.resolve:
                try:
                    result = judgment.resolve(eng.state, args.resolve, args.reason)
                except ValueError as exc:
                    raise WorkflowError(str(exc)) from exc
                eng.save()
            else:
                result = judgment.view(eng.state)

        elif args.cmd == "resume-dispatch":
            result = {"was_paused": eng.state.workload.pop("dispatch_paused", None)}
            eng.state.log("dispatch-resumed", "")
            eng.save()

        elif args.cmd == "review-accept-residual":
            result = eng.accept_review_residual(args.reason).to_dict()

        elif args.cmd == "merge-queue":
            from . import worktrees
            result = {"merges": worktrees.process_queue(eng) if worktrees.available(eng) else [],
                      "queue": worktrees.queue(eng.state)}

        elif args.cmd == "review-input":
            result = _handle_only(
                eng.build_review_bundle(budget_chars=args.budget_chars), args)

        elif args.cmd == "review-report":
            text = args.json_text
            if args.file:
                text = Path(args.file).read_text()
            if not text:
                text = sys.stdin.read()
            report = parse_review_report(text)
            result = eng.record_review_report(report, agent_id=args.agent_id)

        elif args.cmd == "issue":
            issue = eng.raise_design_issue(
                args.observed, args.evidence, args.root_cause, args.proposed,
                affected_contracts=_split(args.contract),
                affected_cases=_lines(args.case),
                affected_files=_split(args.file),
                migrations=_lines(args.migration),
                regression_requirements=_lines(args.regression))
            result = issue.to_dict()

        elif args.cmd == "replan":
            issue = eng.apply_replan(args.id, accepted=not args.reject, evidence=args.evidence)
            result = issue.to_dict()

        elif args.cmd == "advance":
            result = {"phase": eng.advance(args.reason)}

        elif args.cmd == "transition":
            result = {"phase": eng.transition(args.phase, args.reason)}

        elif args.cmd == "regression-prepare":
            result = eng.prepare_regression(json.loads((root / args.manifest).read_text()))

        elif args.cmd == "regression-record":
            result = eng.record_regression(args.file)

        elif args.cmd == "attack-checks":
            result = eng.configure_attack_checks(args.attack_seconds, args.check_seconds,
                                                  enabled=not args.disable)

        elif args.cmd == "task-submit":
            result = eng.submit_tasks(json.loads((root / args.file).read_text()))

        elif args.cmd == "migration-preview":
            from . import regression
            result = regression.migration_preview(eng.state, eng.ws)

        elif args.cmd == "validate":
            results = {}
            for item in args.result:
                name, _, value = item.partition("=")
                results[name] = value.lower() in ("1", "true", "yes", "pass", "ok")
            eng.set_validation(results, scope=args.scope,
                               cases=_load_json_object(args.cases_json,
                                                       args.cases_file,
                                                       "executed case counts"))
            result = {"validation": eng.state.validation, "gates": eng.status()["gates"]}

        elif args.cmd == "optimize":
            checks = [_parse_check(item) for item in args.check]
            cross = None
            if args.cross_check:
                name, _, value = args.cross_check.partition("=")
                try:
                    cross = {"name": name, "value": float(value),
                             "unit": args.cross_check_unit}
                except ValueError as exc:
                    raise WorkflowError(
                        f"--cross-check must be name=<number>: {exc}") from exc
            workload = None
            if args.workload_json:
                try:
                    workload = json.loads(args.workload_json)
                except ValueError as exc:
                    raise WorkflowError(
                        f"--workload-json must be a JSON object: {exc}") from exc
                if not isinstance(workload, dict):
                    raise WorkflowError("--workload-json must be a JSON object")
            profile = None
            if args.profile_json:
                try:
                    profile = json.loads(args.profile_json)
                except ValueError as exc:
                    raise WorkflowError(
                        f"--profile-json must be a JSON object: {exc}") from exc
                if not isinstance(profile, dict):
                    raise WorkflowError("--profile-json must be a JSON object")
            result = eng.record_optimization(
                args.metric, args.baseline, args.final, direction=args.direction,
                goal=args.goal, checks=checks, cross_check=cross,
                workload=workload, unit=args.unit, profile=profile)

        elif args.cmd == "group-order":
            result = eng.record_group_order(args.group, source=args.source)

        elif args.cmd == "operator-set":
            if args.glob:
                result = eng.record_operator_glob(args.glob, source=args.source)
            else:
                result = {"operator_glob": eng.state.workload.get("operator_glob"),
                          "operators": len(eng._operator_paths())}

        elif args.cmd == "record-case-totals":
            result = eng.record_case_totals(
                _load_json_object(args.cases_json, args.file, "case totals"),
                source=args.source)

        elif args.cmd == "api-spec":
            result = eng.record_api_spec(
                _load_json_list(args.api_json, args.file, "api spec"),
                source=args.source, version=args.version)

        elif args.cmd == "frontend-coverage":
            result = eng.record_frontend_coverage(
                _load_json_list(args.coverage_json, args.file,
                                "frontend coverage"),
                source=args.source, version=args.version)

        elif args.cmd == "fuzz-campaign":
            result = eng.record_fuzz_campaign(
                generator=args.generator, reference=args.reference,
                results=_load_json_list(args.campaign_json, args.file,
                                        "campaign results"),
                seed=args.seed, plan_digest=args.plan_digest)

        elif args.cmd == "heldout":
            result = eng.record_heldout(
                path=args.path,
                case_totals=_load_json_object(args.heldout_json, args.file,
                                              "held-out case totals"),
                sealed_digest=args.sealed_digest,
                failure_taxonomy=args.taxonomy)

        elif args.cmd == "heldout-result":
            failures = {}
            if args.failures.strip():
                failures = _load_json_object(args.failures, "",
                                             "held-out failures")
            result = eng.record_heldout_result(
                cases=_load_json_object(args.result_json, args.file,
                                        "held-out result"),
                failures=failures, evidence=args.evidence)

        elif args.cmd == "narrow-scope":
            result = eng.narrow_scope(args.group, args.reason)

        elif args.cmd == "widen-scope":
            result = eng.widen_scope(args.group, args.reason)

        elif args.cmd == "execution-model":
            result = eng.record_execution_model(
                work_unit=args.work_unit, workers_default=args.workers_default,
                workers_max=args.workers_max, mechanism=args.mechanism,
                partitions=args.partition, synchronization=args.synchronization,
                safety_condition=args.safety, fallback=args.fallback,
                evidence=args.evidence)

        elif args.cmd == "parallel-evidence":
            checks = [_parse_check(item) for item in args.check]
            result = eng.record_parallel_evidence(
                metric=args.metric, direction=args.direction,
                worker_counts=args.workers, baseline=args.baseline, final=args.final,
                required_speedup=args.required_speedup,
                observed_workers=args.observed_workers,
                correctness_checks=checks, scope=args.scope,
                measurement={"kind": "runtime", "tool": args.measurement_tool,
                             "unit": args.measurement_unit,
                             "warmups": args.measurement_warmups,
                             "samples": args.measurement_samples,
                             "steady_state": True},
                parallelism_scope=args.parallelism_scope,
                work_unit=args.work_unit, artifact=args.artifact,
                worker_evidence=args.worker_evidence)

        elif args.cmd == "finish":
            result = {"phase": eng.finish()}

        elif args.cmd == "reopen":
            result = {"phase": eng.reopen(args.reason),
                      "optimization_round": eng.state.optimization_round}

        elif args.cmd == "audit-snapshot":
            result = eng.write_audit_snapshot(args.reason)

        elif args.cmd == "attempt-budget":
            from . import supervisor as supervisor_mod
            result = supervisor_mod.attempt_budget()

        elif args.cmd == "liveness":
            from . import liveness as liveness_mod
            # An integer on purpose: the launcher compares this against its
            # budgets with shell integer tests, and a JSON float ("123.0")
            # makes every such test error out and silently never fire.
            result = {"activity_age_s": int(
                liveness_mod.activity_age(root, session_paths=args.session))}

        elif args.cmd == "attempt-outcome":
            from . import supervisor as supervisor_mod
            result = supervisor_mod.classify_attempt(
                eng.ws.root, attempt=args.attempt,
                exit_code=args.exit_code, killed=args.timed_out)

        elif args.cmd == "next-prompt":
            from . import supervisor as supervisor_mod
            decision = supervisor_mod.next_prompt(
                phase=eng.state.phase, root=eng.ws.root,
                after_stop=args.after_stop,
                timed_out=getattr(args, "timed_out", False),
                kill_kind=getattr(args, "kill_kind", ""),
                kickoff_path=(args.kickoff or None),
                resumed=args.resumed)
            if decision.get("transition") and eng.state.phase != decision["transition"]:
                # A repeated external-blocker adjudication ends the run: record the
                # terminal verdict in the state, so `status` agrees and a launcher's
                # own phase check stops too (not only the `terminal` flag).
                eng.transition(str(decision["transition"]),
                               str(decision.get("reason", "")))
            result = decision["prompt"] if args.plain else decision

        elif args.cmd == "supervisor-status":
            from . import supervisor as supervisor_mod
            result = supervisor_mod.supervisor_status(
                phase=eng.state.phase, root=eng.ws.root,
                after_stop=args.after_stop)

        elif args.cmd == "status":
            result = eng.status()

        elif args.cmd == "gates":
            result = (dict((spec["id"], gates_mod.diagnostic_gate(spec["id"], eng.state, eng.ws))
                           for spec in gates_mod.GATE_SPECS) if args.diagnostics
                      else gates_mod.evaluate_all(eng.state, eng.ws))
            result = {gid: r.to_dict() for gid, r in result.items()}

        elif args.cmd == "tasks":
            result = [t.to_dict() for t in eng.state.tasks]

        elif args.cmd == "knowledge":
            # Read-only: what the model will actually be served, and whether the
            # directory assembles.  An operator can check delivery without
            # starting a delegation.
            from . import knowledge as knowledge_mod
            tags = list(args.tag or [])
            caps = ([args.capability] if args.capability
                    else sorted(knowledge_mod.ROUTES))
            profile = knowledge_mod.target_profile(eng.ws.root)
            if args.text:
                print(knowledge_mod.render_knowledge(
                    caps[0], eng.skills_root, tags, profile=profile))
                return 0
            result = {
                "directory": str(knowledge_mod.knowledge_dir(eng.skills_root)),
                "problems": knowledge_mod.preflight_knowledge(eng.skills_root),
                "profile": profile,
                "available_profiles": knowledge_mod.available_profiles(eng.skills_root),
                "capabilities": {
                    cap: {
                        "files": [{"file": name, "tier": tier}
                                  for name, tier in knowledge_mod.selection(cap, tags)],
                        "chars": len(knowledge_mod.render_knowledge(
                            cap, eng.skills_root, tags, profile=profile)),
                    } for cap in caps},
                "declared_components": knowledge_mod.declared_components(tags),
            }

        elif args.cmd == "failure-census":
            if args.record:
                result = eng.record_census(args.file)
            else:
                from .failure_census import load_census
                result = load_census(args.file)

        elif args.cmd == "perf-census":
            from . import perf_census as perf_mod
            path = Path(args.file)
            if not path.is_absolute():
                path = eng.ws.root / path
            if args.record:
                result = eng.record_perf_census(args.file)
            else:
                properties, facts = eng._perf_census_context()
                result = perf_mod.validate_census(
                    perf_mod.load(path), properties=properties, facts=facts)

        elif args.cmd == "heldout-perf":
            result = eng.record_heldout_perf(args.file)

        elif args.cmd == "context":
            result = eng.context(args.id)

        elif args.cmd == "debug-input":
            result = _handle_only(eng.build_debug_bundle(
                args.id, hint=args.hint, trigger=args.trigger,
                prior_hypotheses=args.hypothesis,
                budget_chars=args.budget_chars, session=args.session), args)

        elif args.cmd == "debug-report":
            text = args.json_text
            if args.file:
                text = Path(args.file).read_text()
            if not text:
                text = sys.stdin.read()
            usage = json.loads(args.usage) if args.usage else None
            try:
                report = parse_debug_report(text)
            except DebugError:
                # Record the failed invocation so instrumentation is not lost,
                # then report the parse failure to the caller.
                log = DebugLog(eng.ws)
                open_inv = next(
                    (i for i in reversed(log.invocations()) if not i.finished_at), None)
                if open_inv is not None:
                    finish_invocation(eng, open_inv.id, usage=usage,
                                      error=args.error or "unparseable debug report")
                    eng.save()
                raise
            accepted = True if args.accepted else (False if args.rejected else None)
            eng.record_debug_report(report, usage=usage, accepted=accepted,
                                    error=args.error, strict_identity=not args.manual)
            result = report.to_dict()

        elif args.cmd == "debug-stats":
            result = debug_stats(eng.ws)

        elif args.cmd == "close-invocations":
            result = eng.close_invocations(args.error)

        elif args.cmd == "invocation-heartbeat":
            if args.kind == "debug":
                from .debug import heartbeat_invocation
            elif args.kind == "audit":
                from .audit_agent import heartbeat_invocation
            else:
                from .task_worker import heartbeat_invocation
            result = heartbeat_invocation(eng, args.id,
                                          child_pid=args.child_pid).to_dict()

        elif args.cmd == "reconcile-running":
            age = 0.0 if args.force else abs(float(args.min_age))
            result = {"reclaimed": eng.reconcile_running(
                args.reason, min_age_seconds=age, owner_ended=args.force)}

        elif args.cmd == "ensure-gitignore":
            from . import vcs as vcs_mod
            result = {"added": vcs_mod.ensure_ignores(eng.ws.root)}

        elif args.cmd == "debug-notes":
            notes = eng.ws.state_dir / "DEBUG_NOTES.md"
            result = notes.read_text() if notes.exists() else "# Debug memory\n\n_(none)_\n"

        elif args.cmd == "debug-memory":
            if args.action == "import":
                if not args.project:
                    raise WorkflowError("debug-memory import requires --project")
                result = debug_memory_mod.import_project(args.project)
            elif args.action == "stats":
                data = debug_memory_mod.load()
                result = {"version": data.get("version", 1),
                          "entries": len(data.get("entries", [])),
                          "recovered_from": data.get("recovered_from", "")}
            else:
                result = debug_memory_mod.retrieve(
                    debug_memory_mod.fingerprint(args.query), limit=8)

        elif args.cmd == "audit-input":
            result = _handle_only(eng.build_audit_bundle(
                trigger=args.trigger, reason=args.reason,
                budget_chars=args.budget_chars, session=args.session,
                base=args.base or None), args)

        elif args.cmd == "audit-report":
            text = args.json_text
            if args.file:
                text = Path(args.file).read_text()
            if not text:
                text = sys.stdin.read()
            usage = json.loads(args.usage) if args.usage else None
            try:
                report = parse_audit_report(text)
            except AuditError:
                log = AuditLogCls(eng.ws)
                open_inv = next(
                    (i for i in reversed(log.invocations()) if not i.finished_at), None)
                if open_inv is not None:
                    audit_finish(eng, open_inv.id, usage=usage,
                                 error=args.error or "unparseable audit report")
                    eng.save()
                raise
            result = eng.record_audit_report(report, usage=usage, error=args.error,
                                             base=args.base or None)

        elif args.cmd == "audit-stats":
            result = eng.audit_stats()

        elif args.cmd == "audit-notes":
            notes = eng.ws.state_dir / "AUDIT_NOTES.md"
            result = notes.read_text() if notes.exists() else "# Audit memory (project)\n\n_(none)_\n"

        elif args.cmd == "audit-objective":
            result = eng.record_audit_objective(
                metric=args.metric, direction=args.direction, goal=args.goal,
                metric_class=args.metric_class, unit=args.unit, target=args.target,
                upper_bound=args.upper_bound, min_efficiency=args.min_efficiency,
                achievable=args.achievable, achievable_source=args.achievable_source,
                min_improvement=args.min_improvement,
                required_speedup=args.required_speedup, max_rounds=args.max_rounds,
                noise_fraction=args.noise_fraction, max_flat_rounds=args.max_flat_rounds,
                noise_source=args.noise_source,
                checks=args.check, rationale=args.rationale,
                derived_from=args.derived_from)

        elif args.cmd == "audit-objective-status":
            result = eng.optimization_objective_decision()

        elif args.cmd == "audit-memory":
            base = args.base or None
            data = audit_memory_mod.load_memory(base)
            if args.validate:
                errors = []
                for entry in data.get("entries", []):
                    errs = audit_memory_mod.validate_entry(entry)
                    if errs:
                        errors.append({"id": entry.get("id"), "errors": errs})
                result = {"version": data.get("version"),
                          "entries": len(data.get("entries", [])),
                          "invalid": errors}
            else:
                result = {"version": data.get("version"),
                          "scope": data.get("scope"),
                          "entries": [
                              {"id": e.get("id"), "stage": (e.get("abstraction") or {}).get("stage"),
                               "symptom_class": e.get("symptom_class"),
                               "trigger": e.get("trigger"), "severity": e.get("severity"),
                               "status": e.get("status")}
                              for e in data.get("entries", [])]}

        else:  # pragma: no cover
            raise WorkflowError(f"unhandled command {args.cmd}")

    except (WorkflowError, DebugError, AuditError, TaskWorkerError,
            ReviewDelegationError, target_material.MaterialError) as exc:
        if out:
            _print({"error": str(exc)})
        else:
            print(f"workflow error: {exc}", file=sys.stderr)
        return 2

    if args.cmd == "context":
        print(result)
    elif out:
        _print(result)
    else:
        _print_text(args.cmd, result)
    return 0


def _print_text(cmd: str, result) -> None:
    if cmd == "status":
        print(f"project : {result['project']}")
        print(f"phase   : {result['phase']}")
        print("gates   : " + " ".join(f"{k}={v}" for k, v in result["gates"].items()))
        if result["tasks"]:
            print("tasks   : " + " ".join(f"{k}={v}" for k, v in result["tasks"].items()))
        print(f"next    : {result['next']}")
        return
    if cmd == "attempt-budget" and isinstance(result, dict):
        # the launcher wants the number, not JSON
        print(result.get("seconds", ""))
        return
    if cmd == "next" and isinstance(result, dict) and result.get("context"):
        print(result["context"])
        return
    if cmd == "debug-input" and isinstance(result, dict) and result.get("prompt"):
        print(result["prompt"])
        return
    if cmd == "audit-input" and isinstance(result, dict) and result.get("prompt"):
        print(result["prompt"])
        return
    if cmd in ("task-dispatch", "task-input") and isinstance(result, dict) \
            and isinstance(result.get("bundle"), dict) \
            and result["bundle"].get("prompt"):
        print(result["bundle"]["prompt"])
        return
    if cmd == "review-input" and isinstance(result, dict) and result.get("prompt"):
        print(result["prompt"])
        return
    if isinstance(result, (dict, list)):
        _print(result)
    else:
        print(result)


if __name__ == "__main__":
    raise SystemExit(main())
