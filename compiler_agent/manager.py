"""One read-only work decision for manager tools and recovery.

The engine applies mechanical actions. The manager chooses diagnostic and
development work; this view exposes the evidence and constraints it needs.
"""
import copy

from . import attack_checks, gates, policy, regression, repair_work
from .scheduler import ready_tasks
from .model import PHASES


_FORWARD_PHASES = [p for p in PHASES if p not in ("DEBUGGING", "REPLANNING", "BLOCKED")]


def advance_target(state):
    """Normal forward progression; recovery destinations are explicit decisions."""
    if state.phase == "REPLANNING":
        return "PLAN_REVIEW"
    if state.phase == "PLAN_REVIEW" and state.gates.get("G3") != "PASS":
        return "PLANNING"
    if state.phase == "INTEGRATION" and policy.correctness_only(state):
        return "FINAL_VALIDATION"
    if state.phase in _FORWARD_PHASES[:-1]:
        return _FORWARD_PHASES[_FORWARD_PHASES.index(state.phase) + 1]
    return ""


def objective_advice(state, ws):
    """Optional advice shared by queries; never writes facts or directs a round."""
    from . import audit_objective
    data = audit_objective.load_objective(ws.root)
    try:
        errors = audit_objective.validate_objective(data)
        evaluation = audit_objective.evaluate_root(ws.root, state.optimization_round)
    except (TypeError, ValueError, OSError) as exc:
        errors = [str(exc)]
        evaluation = {"decision": "invalid", "met": False, "reason": str(exc)}
    return {"objective": data or {}, "errors": errors, "evaluation": evaluation}


def _action(name, instruction, **fields):
    return {"action": name, "task": None, "next_action": instruction, **fields}


def _with_dependencies(state, ids):
    ids = set(ids)
    pending = list(ids)
    while pending:
        task = state.task(pending.pop())
        for dependency in task.dependencies if task else []:
            if dependency not in ids:
                ids.add(dependency)
                pending.append(dependency)
    return ids


def _repair_decision(state, ws):
    work = repair_work.request(state, ws)
    allowance = work["budget"]
    if not state.optimization_round and not work["assignments"] and allowance["rounds_remaining"] == 0:
        return _action("budget_exhausted", "Two repair rounds exhausted. Preserve deliveries and report remaining failed cases.", terminal=True, **{
            k: work[k] for k in ("failed_cases", "evidence", "budget")})
    ids = _with_dependencies(state, (row["task_id"] for row in work["assignments"]))
    active = [t for t in state.tasks if t.id in ids and t.status not in (
        "DONE", "DEFERRED", "NEEDS_VERIFICATION")]
    ready = [t for t in ready_tasks(state) if t.id in ids and t.failure_kind != "implementation"
             and not repair_work.budget_reason(state, t)]
    if ready:
        return _action("delegate", "delegate the ready repair or prerequisite", task=ready[0].to_dict())
    verification = [t.id for t in state.tasks if t.id in ids and t.status == "NEEDS_VERIFICATION"]
    if verification:
        return _action("prepare_verification", "Verify current implementation; do not rewrite for missing records.",
                       dependencies=verification)
    if active:
        return _action("organize_repairs", "Delegate the case-bound task directly to a fresh coding worker; retry the same task ID without consuming another slot. Resolve prerequisites or defer superseded work.",
                       **{k: v for k, v in work.items() if k not in ("action", "task", "instruction")})
    if work["unassigned_cases"]:
        work["next_action"] = work.pop("instruction")
        return work
    return _action("prepare_verification", "Execute the full input regression after repairs.",
                   dependencies=[t.id for t in state.tasks if t.id in ids and t.capability != "debugging"
                                 and t.status != "DEFERRED"])


def _verification_decision(state, preparation):
    ready = [t for t in ready_tasks(state) if "input-regression" in t.tags]
    if ready:
        return _action("delegate", "delegate full input verification", task=ready[0].to_dict())
    blocked = [t for t in state.tasks if "input-regression" in t.tags and t.status == "BLOCKED"]
    if blocked:
        return _action("organize_work", "Resolve the validation prerequisites; preserve unfinished dependencies.",
                       tasks=[t.id for t in blocked])
    subjects = [t.id for t in state.tasks if t.status == "NEEDS_VERIFICATION"]
    preparation["verification_subjects"] = subjects
    preparation["dependencies"] = [d for d in preparation.get("dependencies", []) if d not in subjects]
    preparation["next_action"] += (
        " Manager: submit or amend a validation task through task-submit/task-amend, "
        "using input-regression tags and the full prepared input set. Name verification "
        "subjects in inputs; do not make missing-evidence deliveries completion dependencies. "
        "Preserve ordinary unfinished prerequisites. Verification does not consume repair slots.")
    return preparation


def _decide(state, ws, correctness):
    if state.phase in ("DONE", "BLOCKED"):
        return _action(state.phase.lower(), ("Correctness-only delivery is complete; preserve deliveries. Performance work is outside this scope."
                                            if policy.correctness_only(state) else "Preserve deliveries; reopen explicitly.") if state.phase == "DONE"
                       else "Resolve the recorded external blocker, then explicitly transition to the chosen phase; return_phase is recovery context.", terminal=True)
    running = [t.id for t in state.tasks if t.status == "RUNNING"]
    if running:
        return _action("await_repairs" if state.regression.get("failed_cases") else "await_workers",
                       "Wait for the current worker report or revision; recover only after its owner has ended.",
                       tasks=running)
    if (state.phase in ("IMPLEMENTATION", "INTEGRATION", "DEBUGGING", "OPTIMIZATION", "FINAL_VALIDATION")
            and not gates.contract_review_check(state, ws)["ok"]):
        return _action("review_contract", "The architecture contract needs independent review. "
                       "Use review-input/review-report for the whole batch; preserve deliveries. "
                       "Revise rejected contracts with the planner. A design defect requires a DesignIssue.")
    if correctness["status"] == "PASS" and state.phase in (
            "IMPLEMENTATION", "INTEGRATION", "DEBUGGING", "OPTIMIZATION", "FINAL_VALIDATION"):
        unreached = [c for c in gates.depth_closure_check(state, ws) if not c["ok"]]
        if unreached:
            ready = [t for t in ready_tasks(state) if "depth-lane" in t.tags]
            if ready:
                return _action("delegate", "inputs pass but depth levels are not reached: delegate "
                               "the depth lane", task=ready[0].to_dict())
            return _action("reach_depth",
                           "Inputs pass but declared depth levels are not reached ("
                           + unreached[0]["detail"] + "). Submit depth-lane tasks for the missing "
                           "levels (one level per task) and re-run architecture-check --run after "
                           "they land; correctness alone does not close the run.")
    if (policy.correctness_only(state) and correctness["status"] == "PASS"
            and state.phase in ("IMPLEMENTATION", "INTEGRATION", "DEBUGGING", "OPTIMIZATION", "FINAL_VALIDATION")):
        return _action("complete_correctness", "Complete current full correctness validation; no performance work is required.")
    if correctness["status"] == "PASS" and state.phase in ("IMPLEMENTATION", "INTEGRATION", "DEBUGGING"):
        return _action("enter_optimization", "enter optimization")
    allowance = repair_work.budget(state)
    if (not state.optimization_round and state.regression.get("failed_cases")
            and allowance["rounds_remaining"] == 0 and allowance["current_round"] is None):
        return _repair_decision(state, ws)
    if state.phase in ("PLANNING", "PLAN_REVIEW", "REPLANNING") and state.gates.get("G3") != "PASS":
        candidates = policy.candidates(state, correctness["status"])
        if candidates:
            return _action("delegate", "delegate the plan revision", task=candidates[0].to_dict())
        if state.phase == "PLAN_REVIEW":
            return _action("revise_contract", "advance to PLANNING and delegate the revision; a fresh architecture review is required")
        return _action("organize_work", "Submit planning work from the review evidence, then obtain independent review; do not implement against rejected contracts.")
    work_phases = ("IMPLEMENTATION", "INTEGRATION", "DEBUGGING", "OPTIMIZATION", "FINAL_VALIDATION")
    if state.phase in work_phases and correctness["status"] != "PASS" and state.regression.get("failed_cases"):
        repair = _repair_decision(state, ws)
        if repair["action"] != "prepare_verification":
            return repair
        return _verification_decision(state, repair)
    failures = [t for t in state.tasks if t.failure_kind == "implementation"]
    if failures and correctness["status"] != "PASS":
        repairs = [t for t in state.tasks if t.parent_task in {f.id for f in failures}
                   and t.failure_kind != "implementation" and t.purpose != "advisory"]
        ids = _with_dependencies(state, (t.id for t in repairs))
        ready = [t for t in ready_tasks(state) if t.id in ids
                 and t.failure_kind != "implementation" and t.purpose != "advisory"]
        if ready:
            return _action("delegate", "delegate manager-defined repair", task=ready[0].to_dict())
        if all(any(t.parent_task == f.id and t.status == "DONE" and t.capability != "debugging"
                   for t in repairs) for f in failures):
            return _verification_decision(state, _action("prepare_verification", "Verify the repaired inputs."))
        return _action("organize_work", "Return implementation or task-plan defects to the planner to revise concrete work; architecture defects require a DesignIssue and fresh review. Preserve completed deliveries.",
                       failures=[{"task_id": t.id, "error": t.last_error, "debug_request": t.worker_debug_request}
                                 for t in failures])
    if state.phase in ("INTEGRATION", "FINAL_VALIDATION", "OPTIMIZATION") and correctness["status"] != "PASS":
        return _verification_decision(state, _action(
            "prepare_verification", "Current full execution evidence is missing or stale; verify before accepting a phase result."))
    if state.phase == "PLAN_REVIEW":
        return _action("advance", "Architecture review passed; advance through the guarded transition.")
    candidates = policy.candidates(state, correctness["status"])
    if candidates:
        task = candidates[0]
        return _action("delegate", "delegate the next ready task", task=task.to_dict())
    if (state.phase in work_phases and correctness["status"] != "PASS"
            and any(t.status == "NEEDS_VERIFICATION" for t in state.tasks)):
        return _verification_decision(state, _action(
            "prepare_verification", "Verify preserved deliveries with missing evidence; do not repeat implementation."))
    required = [t for t in state.tasks if t.purpose != "advisory"]
    if state.phase in ("IMPLEMENTATION", "DEBUGGING") and required and all(
            t.status in ("DONE", "DEFERRED", "NEEDS_VERIFICATION") for t in required):
        return _verification_decision(state, _action("prepare_verification", "Verify delivered work on the full input set."))
    detail = ("Use task-submit to delegate the performance gap to one optimization worker with a goal, scope, explicit budget and acceptance criteria; amend unfinished tasks instead of duplicating them. The same worker profiles once, selects compatible passes, implements the batch and verifies its combined result; do not split passes or profiling into separate delegations by default."
              if policy.objective(state) == "optimization" else
              "Use task-submit to define concrete work from current evidence and failing gates; amend unfinished tasks instead of duplicating them. Advance only when exit conditions pass.")
    return _action("organize_work", detail)


def guidance(state, ws):
    """Compute without saving, seeding tasks, or altering the caller's state."""
    state = copy.deepcopy(state)
    results = gates.evaluate_all(state, ws)
    state.gates = {gid: result.status for gid, result in results.items()}
    current = regression.status(state, ws)
    decision = _decide(state, ws, current)
    task = decision.get("task")
    reason = repair_work.budget_reason(state, state.task(task["id"])) if task else ""
    if reason:
        decision = _action("budget_exhausted", reason, reason=reason)
    from . import judgment
    if (state.phase in ("PLANNING", "PLAN_REVIEW", "REPLANNING") and state.gates.get("G3") != "PASS"
            and judgment.review_rounds(state) >= judgment.REVIEW_ROUND_LIMIT):
        decision = _action("review_budget_exhausted",
                           f"{judgment.review_rounds(state)} review rounds requested changes: stop "
                           "revising. Run review-accept-residual with a one-line reason; the open "
                           "findings travel into the implementation tasks.")
    if judgment.paused(state):
        decision = _action("dispatch_paused",
                           "Dispatch is paused by a provider quota stop. When the quota is back, "
                           "run resume-dispatch; nothing failed.", paused=judgment.paused(state))
    # Parallel attempts: other ready coding tasks that can run now in their own
    # worktrees, up to the concurrency cap.
    from . import worktrees
    if decision["action"] in ("delegate", "await_workers", "await_repairs"):
        first = (decision.get("task") or {}).get("id", "") if decision["action"] == "delegate" else ""
        extra = worktrees.parallel_candidates(state, ws, first)
        if extra and decision["action"] != "delegate":
            decision = _action("delegate", "delegate ready work in parallel while others run "
                               "(each in its own worktree)", task=state.task(extra[0]).to_dict(),
                               tasks=decision.get("tasks"))
            extra = extra[1:]
        if extra:
            decision["parallel"] = extra
            decision["note_after"] = (f"; also dispatch {', '.join(extra)} now "
                                      "(workflow_dispatch ids), each runs in its own worktree")
    exit_gate = gates.PHASE_GATE.get(state.phase)
    evidence = {"design_issues": [i.to_dict() for i in state.design_issues[-5:]],
                "task_failures": {t.id: {"kind": t.failure_kind, "error": t.last_error,
                                         "debug_request": t.worker_debug_request}
                                    for t in state.tasks if t.failure_kind}, "phase_exit": results[exit_gate].to_dict() if exit_gate else None, "correctness": current, "regression": {k: state.regression[k] for k in ("run_id", "report", "sha256", "failed_cases", "invalidated") if k in state.regression},
                "optimization": {"status": results["G9"].status,
                                 "required": not policy.correctness_only(state),
                                 "advice": objective_advice(state, ws) if not policy.correctness_only(state) and policy.objective(state) in ("optimization", "done") else None,
                                 "failures": [] if policy.correctness_only(state) else [c["name"] for c in results["G9"].checks if not c["ok"] and not c.get("advisory")]},
                "review": {"status": results["G3"].status,
                           "failures": [c["name"] for c in results["G3"].checks if not c["ok"] and not c.get("advisory")],
                           "latest": next((r.to_dict() for r in reversed(state.reviews) if r.target == "architecture"), None)}}
    points = judgment.open_points(state)
    if points:
        decision["judgment_points"] = [{k: p[k] for k in ("id", "kind", "task", "detail")}
                                       for p in points[:judgment.SHOWN]]
        decision["note_before"] = (f"{len(points)} open judgment point(s): decide each with "
                                   "`judgment --resolve <id> --reason ...` (submit follow-up work if "
                                   "needed). Then: ")
    decision["next_action"] = (decision.pop("note_before", "") + decision["next_action"]
                               + decision.pop("note_after", ""))
    return {**decision, "objective": policy.objective(state), "activity": policy.activity(state),
            **({"attack_checks": attack_checks.status(state)}
               if state.regression.get("failed_cases") else {}),
            "phase": state.phase, "acceptance_scope": state.acceptance_scope,
            "advance_to": advance_target(state), "return_phase": state.return_phase, "budget": repair_work.budget(state), "evidence": evidence,
            "gates": state.gates,
            "work": {"completed": [t.id for t in state.tasks if t.status == "DONE"],
                     "running": [t.id for t in state.tasks if t.status == "RUNNING"],
                     "unresolved": [t.id for t in state.tasks if t.status not in ("DONE", "DEFERRED")],
                     "state_path": "docs/compiler-agent/PROJECT_STATE.json"},
            "constraints": ["Preserve input scope, references and comparison policies.",
                            ("Correctness only: full comparison and required execution evidence; no performance work."
                             if policy.correctness_only(state) else "Only current full execution and comparison allows optimization."),
                            "Before optimization, after a failed full scan: at most two rounds, ten case-bound logical tasks per round; fresh-worker retries do not consume slots.",
                            "Keep completed deliveries; missing records require verification, not rewriting.",
                            "Optimization advice is optional; the manager chooses whether to request another round.",
                            "Change architecture contracts only through revision and independent review."],
            "advance_when": ("The phase exit gate passes; architecture changes require independent review."
                             if policy.objective(state) == "prepare" else
                             "Current full input comparison passes." if current["status"] != "PASS"
                             else "Current full correctness and required execution evidence pass; complete without optimization."
                             if policy.correctness_only(state) else "Measured improvement and current full regression both pass."),
            "allowed_actions": [decision["action"], "inspect_evidence"]}
