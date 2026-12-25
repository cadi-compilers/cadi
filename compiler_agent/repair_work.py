"""Atomic manager task submission, scan bindings and execution budgets."""
import copy
import os

from . import regression


REPAIR_CAPABILITIES = ("planning", "coding", "debugging", "integration", "optimization")


def rounds(state):
    """Derive durable rounds from the one submission ledger, including old state."""
    result = {}
    for item in state.repair_submissions.values():
        if item.get("run_id") and not item.get("optimization", False):
            result.setdefault(item["run_id"], set()).update(
                row["task_id"] for row in item["assignments"])
    return result


#: Tasks the manager may add after the plan is approved and before the first
#: full scan.  A defect a worker reports is fixed by that worker (an adjacent
#: fix), by redispatching it, or by `task-rework` on the task that owns the
#: code; new tasks are for the post-scan repair rounds.  A human direction
#: lifts the limit for one submission (`override`).
PRESCAN_PHASES = ("IMPLEMENTATION", "DEBUGGING", "INTEGRATION")
PRESCAN_KEY = "prescan_added_tasks"


def prescan_limit():
    try:
        return max(0, int(os.environ.get("COMPILER_WORKFLOW_PRESCAN_TASKS", "3")))
    except ValueError:
        return 3


def prescan_budget(state):
    added = state.workload.get(PRESCAN_KEY, [])
    counted = [row for row in added if not row.get("override")]
    return {"limit": prescan_limit(), "used": len(counted),
            "active": state.phase in PRESCAN_PHASES and not state.regression.get("run_id")
            and not state.optimization_round}


def repair_required(state, capability):
    return (not state.optimization_round and bool(state.regression.get("failed_cases"))
            and capability in REPAIR_CAPABILITIES)


def budget(state):
    batches = rounds(state)
    run_id = state.regression.get("run_id")
    current = batches.get(run_id, set())
    return {"unit": "post_scan_repair", "active": repair_required(state, "coding"),
            "round_limit": 2, "task_limit_per_round": 10,
            "rounds_used": len(batches), "rounds_remaining": max(0, 2 - len(batches)),
            "current_round": list(batches).index(run_id) + 1 if run_id in batches else None,
            "tasks_used": len(current),
            "tasks_remaining": max(0, 10 - len(current)) if current or len(batches) < 2 else 0,
            "restart_cost": 0,
            "scope": "correctness repair before optimization; verification is not charged"}


def budget_reason(state, task):
    if repair_required(state, task.capability):
        allowance = budget(state)
        if (allowance["current_round"] or 0) > 2 or allowance["tasks_used"] > 10:
            return "repair budget exhausted by historical submissions; preserve deliveries and verify"
        if task.id not in {row["task_id"] for row in assignments(state)}:
            return "post-scan work must bind to failed cases through task-submit"
        return ""  # A fresh worker continues the same logical task without another slot.
    if task.attempt_limit and task.attempts >= task.attempt_limit:
        return f"task {task.id} attempt budget exhausted"
    return ""


def assignments(state):
    run_id = state.regression.get("run_id")
    return [row for item in state.repair_submissions.values()
            if item["run_id"] == run_id for row in item["assignments"]]


def task_binding(state, task_id):
    return [{"run_id": item["run_id"], "cases": row["cases"]}
            for item in state.repair_submissions.values() if item.get("run_id")
            for row in item["assignments"] if row["task_id"] == task_id]


def request(state, ws):
    failed = state.regression.get("failed_cases", [])
    covered = set()
    for row in assignments(state):
        task = state.task(row["task_id"])
        if task and task.status != "DEFERRED" and not (
                task.capability == "debugging" and task.status == "DONE"):
            covered.update(row["cases"])
    return {"action": "organize_repairs", "task": None,
            "run_id": state.regression.get("run_id", ""),
            "evidence": dict(state.regression),
            "correctness": regression.status(state, ws)["status"],
            "failed_cases": list(failed),
            "unassigned_cases": [case for case in failed if case not in covered],
            "assignments": assignments(state),
            "tasks": [{"id": t.id, "status": t.status, "capability": t.capability,
                       "dependencies": t.dependencies} for t in state.tasks],
            "budget": budget(state),
            "instruction": "Manager: submit evidence-based diagnostic or repair tasks. "
                           "Reproduce stale failures; shared symptoms do not prove a shared cause. "
                           "Before optimization, use at most two repair rounds, ten case-bound tasks per round. "
                           "Delegate concrete failing cases directly to a coding worker; fresh-worker retries are free. "
                           "Send architecture or implementation-plan defects to the planner; "
                           "only a DesignIssue changes architecture contracts. "
                           "Coding repairs use default-on private attack checks. "
                           "If the trusted broker is unavailable, resolve the infrastructure "
                           "requirement; never silently disable checks to admit a repair."}


def submit(engine, data):
    if not isinstance(data, dict) or (set(data) - {"run_id", "submission_id", "tasks", "override"} or not {"submission_id", "tasks"} <= set(data)):
        raise ValueError("task submission needs submission_id and tasks; repairs also need run_id")
    override = str(data.get("override") or "").strip()
    state = engine.state
    run_id, submission_id = data.get("run_id", ""), data["submission_id"]
    if not isinstance(run_id, str):
        raise ValueError("run_id must be a string")
    if not isinstance(submission_id, str) or not submission_id.strip():
        raise ValueError("submission_id must be nonempty")
    if run_id:
        if run_id != state.regression.get("run_id") or not state.regression.get("failed_cases"):
            raise ValueError("repair submission must reference the current failed scan")
        run = regression._load_run(state, engine.ws, run_id)
        if run["inputs"] != regression.input_identity(state, engine.ws.root):
            raise ValueError("input contract changed; scan the current inputs before assigning repairs")
    key = regression.digest([run_id, submission_id])
    digest = regression.digest(data)
    previous = state.repair_submissions.get(key)
    if previous:
        if previous["digest"] != digest:
            raise ValueError("submission identity cannot be rebound")
        return copy.deepcopy(previous)
    rows = data["tasks"]
    if not isinstance(rows, list) or not rows:
        raise ValueError("tasks must be a nonempty list")
    bounded = bool(run_id) and not state.optimization_round
    if not run_id and any(repair_required(state, row.get("capability"))
                          for row in rows if isinstance(row, dict)):
        raise ValueError("post-scan work requires current failed run_id and cases")
    new_rows = [row for row in rows if isinstance(row, dict) and "existing_task" not in row]
    prescan = prescan_budget(state)
    if not run_id and prescan["active"] and new_rows and not override:
        if prescan["used"] + len(new_rows) > prescan["limit"]:
            raise ValueError(
                f"before the first full scan the manager adds at most {prescan['limit']} tasks "
                f"({prescan['used']} used). A defect a worker reported is fixed by that worker "
                "(adjacent fix), by redispatching its task, or by `task-rework --id <owner> "
                "--note ...` on the task that owns the code; anything else waits for the full "
                "scan's repair round. A human direction may lift this once: add \"override\": "
                "\"<the human's words>\" to the submission.")
    batches = rounds(state)
    if bounded and run_id not in batches:
        if len(batches) >= 2:
            raise ValueError("repair budget exhausted: at most two rounds")
        unfinished = [task_id for ids in batches.values() for task_id in ids
                      if state.task(task_id).status in ("PENDING", "READY", "BLOCKED", "RUNNING")]
        if unfinished:
            raise ValueError("finish or defer the previous repair round before opening another")
    snapshot = copy.deepcopy(state)
    accepted = []
    try:
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("invalid task entry")
            cases = row.get("cases", [])
            if not isinstance(cases, list) or (run_id and (not cases or any(
                    case not in state.regression["failed_cases"] for case in cases))):
                raise ValueError("task cases must reference failures in the scan")
            if not run_id and cases:
                raise ValueError("cases require a current failed run_id")
            if "existing_task" in row:
                if set(row) != {"existing_task", "cases"}:
                    raise ValueError("existing_task only accepts cases")
                task = state.task(row["existing_task"])
                if not task or task.purpose != "input" or task.status in ("DEFERRED", "RUNNING"):
                    raise ValueError("cannot associate an unavailable task")
            else:
                allowed = {"task_id", "goal", "capability", "dependencies", "acceptance",
                           "tests", "inputs", "outputs", "conflicts", "cases", "attempt_limit",
                           "gate", "interfaces", "provides", "consumes", "tags", "purpose",
                           "kind", "origin", "parent_task", "optimization_stage", "bundle_passes",
                           "shared_analysis", "rollback_boundary", "fastpath_fallback",
                           "profile_artifact", "bundle_evidence"}
                if set(row) - allowed:
                    raise ValueError("unsupported task fields")
                if run_id and row.get("capability") not in REPAIR_CAPABILITIES:
                    raise ValueError("post-scan tasks require a repair or planning capability")
                if not isinstance(row.get("task_id"), str) or not row["task_id"].strip():
                    raise ValueError("task_id required for stable dependencies")
                if not isinstance(row.get("goal"), str) or not row["goal"].strip():
                    raise ValueError("task goal required")
                for field in ("acceptance", "tests"):
                    if (not isinstance(row.get(field), list) or not row[field]
                            or any(not isinstance(x, str) or not x.strip() for x in row[field])):
                        raise ValueError(f"{field} required")
                limit = row.get("attempt_limit", 0)
                if type(limit) is not int or limit < 0:
                    raise ValueError("attempt_limit must be nonnegative integer")
                fields = {k: v for k, v in row.items() if k not in ("cases", "attempt_limit")}
                if row.get("capability") not in {cap for agent in engine.agents for cap in agent.capabilities}:
                    raise ValueError("unknown task capability")
                if run_id:
                    fields["tags"] = list(fields.get("tags", [])) + ["input-repair"]
                    if fields.get("purpose", "input") != "input":
                        raise ValueError("repair tasks must preserve input purpose")
                origin = fields.pop("origin", "manager")
                if run_id and origin not in ("manager", "planner"):
                    raise ValueError("scan repair ownership belongs to the manager")
                parent = fields.get("parent_task")
                if parent and not state.task(parent):
                    raise ValueError("unknown parent task: " + parent)
                task = engine.add_task(**fields, origin=origin, persist=False)
                task.attempt_limit = 0 if bounded else limit
            accepted.append({"task_id": task.id, "cases": list(cases)})
        validate_dependencies(state, [row["task_id"] for row in accepted])
        if not run_id and prescan["active"] and new_rows:
            state.workload.setdefault(PRESCAN_KEY, []).extend(
                {"task_id": row["task_id"], **({"override": override[:300]} if override else {})}
                for row in accepted if state.task(row["task_id"]) and
                any(isinstance(r, dict) and r.get("task_id") == row["task_id"] for r in new_rows))
        if bounded:
            ids = batches.get(run_id, set()) | {row["task_id"] for row in accepted}
            if len(ids) > 10:
                raise ValueError("repair budget exhausted: at most ten tasks per round")
            for task_id in ids:
                task = state.task(task_id)
                if task.capability not in REPAIR_CAPABILITIES:
                    raise ValueError("case bindings require a repair or planning capability")
                if task.status != "DONE":
                    task.attempt_limit = 0
            validate_repair_dependencies(state, ids)
        result = {"run_id": run_id, "digest": digest, "assignments": accepted,
                  "optimization": bool(state.optimization_round)}
        if run_id and bounded:
            from .attack_checks import attach
            attach(engine, accepted, run_id)
        state.repair_submissions[key] = result
        state.log("task-submission", submission_id)
        engine.save()
        return copy.deepcopy(result)
    except Exception:
        engine.state = snapshot
        raise


def validate_repair_dependencies(state, ids):
    for task_id in ids:
        for dependency in state.task(task_id).dependencies:
            prerequisite = state.task(dependency)
            if (prerequisite.status != "DONE" and prerequisite.capability in REPAIR_CAPABILITIES
                    and dependency not in ids):
                raise ValueError("unfinished repair prerequisites must bind cases in the same round")


def validate_dependencies(state, task_ids):
    """Validate changed dependency subgraphs before committing task definitions."""
    graph = {t.id: t.dependencies for t in state.tasks}
    visiting, visited = set(), set()
    def visit(node):
        if node not in graph:
            raise ValueError("unknown task dependency: " + node)
        if node in visiting:
            raise ValueError("task dependency cycle")
        if node in visited:
            return
        visiting.add(node)
        for dependency in graph[node]:
            visit(dependency)
        visiting.remove(node)
        visited.add(node)
    for task_id in task_ids:
        visit(task_id)
