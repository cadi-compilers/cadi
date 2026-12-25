"""One attack and at most two scored repairs per manager-authored case group.

The trusted controller calls a private broker. Workers receive neither broker
configuration nor reference output. The broker MUST run beyond worker access;
agent context separation is not a filesystem permission boundary.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess

from . import regression, vcs
from .handoff import _atomic_write_text
from .store import STATE_DIRNAME
from .processes import run_bounded

KEY = "attack_checks"
BROKER_ENV = "COMPILER_WORKFLOW_ATTACK_BROKER"
DEFAULT_ATTACK_SECONDS = 300
DEFAULT_CHECK_SECONDS = 600


#: ``COMPILER_WORKFLOW_ATTACK_CHECKS=off`` makes a project without a saved
#: policy start with attack checks disabled (an experiment without a private
#: broker).  A saved policy always wins, and checks cannot be turned off once a
#: group exists.
ENABLE_ENV = "COMPILER_WORKFLOW_ATTACK_CHECKS"


def default_enabled() -> bool:
    return os.environ.get(ENABLE_ENV, "").strip().lower() not in ("off", "0", "false", "no")


def settings(state):
    """Missing policy, including legacy state, means enabled (unless the env says off). Read-only."""
    saved = state.workload.get(KEY, {})
    config = dict(attack_seconds=DEFAULT_ATTACK_SECONDS,
                  check_seconds=DEFAULT_CHECK_SECONDS, groups={}, enabled=default_enabled())
    config.update(saved)
    if type(config["enabled"]) is not bool:
        raise ValueError("attack enabled must be a boolean")
    if not isinstance(config["groups"], dict):
        raise ValueError("attack groups must be an object")
    if not config["enabled"] and config["groups"]:
        raise ValueError("cannot disable checks after the first attack group")
    for key in ("attack_seconds", "check_seconds"):
        if type(config[key]) is not int or config[key] <= 0:
            raise ValueError("attack and check time limits must be positive integers")
    return config


def status(state):
    config = settings(state)
    return {"enabled": config["enabled"],
            "transport_configured": bool(os.environ.get(BROKER_ENV, "").strip()),
            "attack_seconds": config["attack_seconds"],
            "check_seconds": config["check_seconds"],
            "group_count": len(config["groups"]),
            "pending_checks": pending_checks(state)}


def _probe(check_seconds):
    reply = _broker({"action": "probe"}, check_seconds)
    if reply != {"schema": "attack-broker/v1", "ready": True}:
        raise ValueError("private attack broker is not ready")


def target_count(operator_count):
    return max(10, 2 * min(operator_count, 50))


def configure(engine, attack_seconds=300, check_seconds=600, *, enabled=True):
    if type(enabled) is not bool:
        raise ValueError("attack enabled must be a boolean")
    for value in (attack_seconds, check_seconds):
        if type(value) is not int or value <= 0:
            raise ValueError("attack and check time limits must be positive integers")
    if engine.state.workload.get(KEY, {}).get("groups"):
        raise ValueError("attack configuration is frozen after the first group")
    # Probe the controller's transport now, not after a worker's long repair.
    if enabled:
        _probe(check_seconds)
    engine.state.workload[KEY] = {"attack_seconds": attack_seconds,
                                  "check_seconds": check_seconds, "groups": {},
                                  "enabled": enabled}
    engine.save()
    return {"enabled": enabled, "hidden_fraction": .8, "retry_above": .2,
            "repair_checks": 2}


def _broker(request, timeout):
    command = os.environ.get(BROKER_ENV, "")
    if not command:
        raise ValueError("private attack broker is unavailable to the controller; "
                         "configure the trusted transport before submitting coding repairs "
                         "or explicitly disable attack checks")
    try:
        request = dict(request, budget_s=timeout)
        proc = run_bounded(shlex.split(command), input=json.dumps(request),
                           stdin=subprocess.PIPE, text=True, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=timeout + 5)
        if proc.returncode:
            raise ValueError("private attack broker failed; inspect controller logs")
        reply = json.loads(proc.stdout)
        if not isinstance(reply, dict):
            raise ValueError("invalid broker response")
        return reply
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
        # Never echo private commands, output or credentials into public state.
        raise ValueError("private attack broker failed or timed out") from exc


def groups(state):
    return state.workload.get(KEY, {}).get("groups", {})


def group_for(state, task_id):
    return groups(state).get(task_id)


def attach(engine, assignments, run_id):
    """Challenge case-bound coding repairs at any failed compilation/run stage."""
    config = settings(engine.state)
    if not config["enabled"]:
        return
    new_repairs = [row for row in assignments
                   if row["task_id"] not in config["groups"]
                   and engine.state.task(row["task_id"]).capability == "coding"
                   and engine.state.task(row["task_id"]).status != "DONE"]
    if new_repairs:
        _probe(config["check_seconds"])
    # Persist only an admitted policy. A missing transport leaves the whole
    # submission unchanged, and status reads never seed workload evidence.
    engine.state.workload[KEY] = config
    run = regression._load_run(engine.state, engine.ws, run_id)
    manifest = {c["id"]: c for c in run["cases"]}
    for row in assignments:
        task = engine.state.task(row["task_id"])
        if task.id in config["groups"]:
            if set(row["cases"]) != set(config["groups"][task.id]["cases"]):
                raise ValueError("cannot rebind an attacked repair to another case group")
            continue
        if task.capability != "coding" or task.status == "DONE":
            continue
        operators = set()
        for case in row["cases"]:
            item = manifest[case]
            # A single-case operator may use its case id. Multi-shape corpora
            # should declare operator explicitly; group is a workload tier.
            operator = item.get("operator", item["id"])
            if not isinstance(operator, str) or not operator.strip():
                raise ValueError("manifest operator identity must be nonempty")
            operators.add(operator)
        count = target_count(len(operators))
        # Compilation failures may have no executable or runtime trace. Carry
        # the bound scan report so the attacker can read those diagnostics too.
        inputs = list(task.inputs)
        if engine.state.regression.get("run_id") == run_id:
            report = engine.state.regression.get("report")
            if report and report not in inputs:
                inputs.append(report)
        attack = engine.add_task(
            goal=f"Challenge the shared compiler rule behind repair {task.id}. "
                 f"Cover {min(len(operators), 50)} distinct failing operators, normally "
                 f"two shapes each; target {count} cases, adding shape and boundary "
                 "variations when the group is small. Read the bound scan report "
                 "and implementation. Compilation and build failures require "
                 "challenges even when no executable was produced or run, just "
                 "like runtime and comparison failures. Use only the declared legal "
                 "surface and unchanged comparison policies. Do not use the reference environment. "
                 "Infrastructure validates the questions before the repair sees them. "
                 f"Time box: {config['attack_seconds']} seconds. Return partial work on time.",
            capability="attack", inputs=inputs,
            dependencies=list(task.dependencies),
            acceptance=["Self-contained challenge files and structured attack.cases delivered"],
            tests=["Infrastructure validates every case with the declared reference"],
            tags=["input-repair", "attack-check"], parent_task=task.id,
            persist=False)
        attack.outputs = [f"attacks/{attack.id}"]
        task.dependencies = list(task.dependencies) + [attack.id]
        task.goal += (" Hidden challenge checks follow this repair. You receive only "
                      "admitted visible challenges. Never access the reference service "
                      "or change a challenge, reference, or comparison policy.")
        config["groups"][task.id] = {
            "attack": attack.id, "run_id": run_id, "cases": list(row["cases"]),
            "operators": sorted(operators), "target_cases": count,
            "status": "awaiting_attack", "checks": [], "visible": []}


def _folder(engine, task):
    return engine.ws.root / task.outputs[0]


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_visible(engine, group, payloads):
    if not isinstance(payloads, list):
        raise ValueError("broker visible cases must be a list")
    task = engine.state.task(group["attack"])
    folder = _folder(engine, task)
    folder.mkdir(parents=True, exist_ok=True)
    for row in payloads:
        ident, source = row.get("id"), row.get("source")
        if (not isinstance(ident, str) or not ident.isalnum()
                or not isinstance(source, str)):
            raise ValueError("invalid public challenge payload")
        suffix = row.get("suffix", ".case")
        if not isinstance(suffix, str) or not re.fullmatch(r"\.[A-Za-z0-9]{1,12}", suffix):
            raise ValueError("invalid public challenge suffix")
        path = folder / (ident + suffix)
        if path.is_symlink():
            raise ValueError("visible challenge path is a link")
        _atomic_write_text(path, source)
        relative = str(path.relative_to(engine.ws.root))
        if relative not in group["visible"]:
            group["visible"].append(relative)
        group.setdefault("seals", {})[relative] = _digest(path)
    repair = next(t for t in engine.state.tasks if group_for(engine.state, t.id) is group)
    repair.inputs = list(dict.fromkeys(repair.inputs + group["visible"]))


def seal_attack(engine, task, report):
    group = next(g for g in groups(engine.state).values() if g["attack"] == task.id)
    if group["status"] == "admitting":
        finish_admission(engine, group)
    folder = _folder(engine, task)
    root = engine.ws.root.resolve()
    if folder.is_symlink() or not folder.resolve().is_relative_to(root):
        raise ValueError("attack output escapes the project")
    _check_attack_writes(engine, task)
    if group["status"] != "awaiting_attack":
        _clean_sealed_output(engine, task, group)
        _scrub_report(report, group)
        return
    # Files, helpers and free-form report text can all disclose withheld cases.
    # Admit only standalone files; ship them to the private broker, then remove
    # the whole scratch tree before any public report or engine commit.
    delivered = report.attack.get("cases", []) if report.outcome == "COMPLETED" else []
    if not isinstance(delivered, list):
        raise ValueError("attack.cases must be a list")
    if len(delivered) > 100:
        raise ValueError("at most 100 attack cases may be delivered")
    sources, seen = [], set()
    for row in delivered:
        if not isinstance(row, dict):
            raise ValueError("attack case must be an object")
        path = root / str(row.get("path", ""))
        if (path.is_symlink() or not path.resolve().is_relative_to(folder.resolve())
                or not path.is_file() or path in seen):
            raise ValueError("attack case must be a unique regular file under its output directory")
        if row.get("operator") not in group["operators"] or row.get("shape") in (None, ""):
            raise ValueError("attack case must identify a bound operator and shape")
        seen.add(path)
        sources.append({"source": path.read_text(), "suffix": path.suffix or ".case", "operator": row.get("operator", ""),
                        "shape": row.get("shape", "")})
    config = engine.state.workload[KEY]
    token = regression.digest([str(root), task.id, group["run_id"]])
    before_admission = regression.program_identity(root)
    reply = _broker({"action": "admit", "token": token, "cases": sources,
                     "project": str(root), "hidden_fraction": .8, "originals": group["cases"],
                     "recover": True, "private_report": report.to_dict()}, config["check_seconds"])
    if regression.program_identity(root) != before_admission:
        raise ValueError("program changed during reference validation")
    valid, invalid = reply.get("valid"), reply.get("invalid")
    reused = reply.get("reused", False)
    delivered_count = reply.get("delivered", len(sources))
    if (type(reused) is not bool or type(delivered_count) is not int
            or not 0 <= delivered_count <= 100
            or (not reused and delivered_count != len(sources))
            or type(valid) is not int or type(invalid) is not int or min(valid, invalid) < 0
            or valid + invalid != delivered_count):
        raise ValueError("invalid broker admission counts")
    payloads = reply.get("visible", [])
    if not isinstance(payloads, list):
        raise ValueError("broker visible cases must be a list")
    expected_visible = valid - min(int(valid * .8), max(0, valid - 1))
    if len(payloads) != expected_visible:
        raise ValueError("broker did not retain the expected visible question count")
    # Journal only public questions before removing the scratch directory.
    # A crash during replacement can then recover without asking the attacker
    # for files that have already been removed or exposing any hidden source.
    group.update(token=token, valid=valid, invalid=invalid,
                 shortfall=max(0, group["target_cases"] - valid), status="admitting",
                 admission_visible=payloads)
    _scrub_report(report, group)
    group["pending_report"] = report.to_dict()
    engine.save()
    finish_admission(engine, group)


def _check_attack_writes(engine, task):
    root = engine.ws.root.resolve()
    if vcs.is_repo(root):
        # Reject committed questions: deleting them cannot remove them from history.
        proc = subprocess.run(["git", "log", "--format=%H", f"{task.start_revision}..HEAD",
                               "--", task.outputs[0]], cwd=root, capture_output=True,
                              text=True, check=True, timeout=30)
        if proc.stdout.strip():
            raise ValueError("attack cases were committed; remove those commits before reporting")
        changed = vcs.changed_paths(root, task.start_revision)
        if any(p == vcs.CHANGED_PATHS_UNKNOWN or not (
                p.startswith(task.outputs[0] + "/") or p.startswith(STATE_DIRNAME + "/"))
               for p in changed):
            raise ValueError("attack changed files outside its output directory")


def _clean_sealed_output(engine, task, group):
    """Keep only the immutable public delivery on a restarted attack."""
    expected = group.get("seals", {})
    for relative, digest in expected.items():
        path = engine.ws.root / relative
        if path.is_symlink() or not path.is_file() or _digest(path) != digest:
            raise ValueError("sealed public questions must be restored before reporting")
    folder = _folder(engine, task)
    if folder.exists():
        for path in sorted(folder.rglob("*"), key=lambda p: len(p.parts), reverse=True):
            relative = str(path.relative_to(engine.ws.root))
            if relative in expected:
                continue
            if path.is_symlink() or path.is_file():
                path.unlink()
            elif path.is_dir():
                path.rmdir()


def finish_admission(engine, group):
    """Finish an interrupted scratch-to-visible replacement from public state."""
    if group["status"] != "admitting":
        return
    folder = _folder(engine, engine.state.task(group["attack"]))
    if folder.is_symlink() or not folder.resolve().is_relative_to(engine.ws.root.resolve()):
        raise ValueError("attack output escapes the project")
    if folder.exists():
        shutil.rmtree(folder)
    group["visible"] = []
    group["seals"] = {}
    _write_visible(engine, group, group["admission_visible"])
    group["hidden_count"] = group["valid"] - len(group["visible"])
    group["status"] = "ready"
    group.pop("admission_visible", None)
    engine.save()


def _scrub_report(report, group):
    # Neither attacker prose nor command output belongs in the public record.
    report.attack = {}
    report.summary = f"Challenge admission: {group['valid']} valid, {group['invalid']} invalid"
    report.evidence = report.summary
    for name in ("commands", "tests", "acceptance", "files_changed", "artifacts", "remaining_work"):
        setattr(report, name, [])
    report.design_issue = {}
    report.debug_request = {}
    report.end_revision = ""
    if report.outcome != "EXTERNAL_BLOCKER":
        report.outcome = "COMPLETED"
    else:
        report.summary = "Attack has an external blocker; private details withheld. " + report.summary
        report.evidence = report.summary
    report.failure_kind = "bookkeeping"


def guard(engine, task, *, scoring=False):
    group = group_for(engine.state, task.id)
    if not group:
        return
    if group.get("pending_check") and not scoring:
        raise ValueError("recover the pending challenge check before another repair attempt")
    if group["status"] in ("awaiting_attack", "admitting"):
        raise ValueError("repair must wait for attack admission")
    if len(group["checks"]) >= 2 or group["status"] in ("finished", "unresolved"):
        raise ValueError("local attack repair checks exhausted; verify existing deliveries")
    for relative, seal in group.get("seals", {}).items():
        path = engine.ws.root / relative
        if path.is_symlink() or not path.is_file() or _digest(path) != seal:
            raise ValueError("visible challenge was modified; restore it before repairing")


def score(engine, task, report):
    group = group_for(engine.state, task.id)
    if not group:
        return None
    guard(engine, task, scoring=True)
    pending = group.get("pending_check")
    if pending:
        if pending["report"]["invocation_id"] != report.invocation_id:
            raise ValueError("a previous repair check must be recovered first")
        return recover_check(engine, task, group)
    request = {"action": "check", "token": group["token"],
               "round": len(group["checks"]) + 1,
               "program": regression.program_identity(engine.ws.root),
               "project": str(engine.ws.root)}
    group["pending_check"] = {"request": request, "report": report.to_dict()}
    engine.save()
    reply = _broker(request, engine.state.workload[KEY]["check_seconds"])
    if regression.program_identity(engine.ws.root) != request["program"]:
        raise ValueError("program changed during private challenge checks; recover the recorded check")
    return _record_score(engine, task, group, report, request, reply)


def begin_check(engine, task, report):
    """Journal a repair check without calling the broker (the deferred path).

    The worker's ``task-report`` returns at once; ``resolve_deferred`` runs the
    broker in a background job and records the score.  A worker whose report
    command blocked for the whole check budget (600 s by default) was killed by
    the harness's inactivity limit, and the check was lost with it.
    """
    group = group_for(engine.state, task.id)
    if not group:
        return None
    guard(engine, task, scoring=True)
    pending = group.get("pending_check")
    if pending:
        if pending["report"]["invocation_id"] != report.invocation_id:
            raise ValueError("a previous repair check must be recovered first")
        return pending["request"]
    request = {"action": "check", "token": group["token"],
               "round": len(group["checks"]) + 1,
               "program": regression.program_identity(engine.ws.root),
               "project": str(engine.ws.root)}
    group["pending_check"] = {"request": request, "report": report.to_dict(), "deferred": True}
    engine.save()
    return request


def pending_checks(state):
    """Task ids whose repair check is journaled but not yet scored."""
    return sorted(task_id for task_id, group in groups(state).items() if group.get("pending_check"))


def resolve_deferred(root, task_id):
    """Score a journaled check; the state lock is NOT held while the broker runs.

    Lock, read the request, unlock; ask the broker (check-result first, so a
    check that already ran is never repeated); lock again, re-read the state and
    record the score only if the same request is still pending.
    """
    from .engine import Engine
    from .model import TaskReport
    from .store import Workspace
    ws = Workspace(root)
    with ws.lock():
        engine = Engine(root)
        group = group_for(engine.state, task_id)
        pending = (group or {}).get("pending_check")
        if not pending:
            return {"task_id": task_id, "state": "nothing pending"}
        request = dict(pending["request"])
        budget = engine.state.workload[KEY]["check_seconds"]
    found = _broker(dict(request, action="check-result"), budget)
    if found.get("found") is True:
        if found.get("program") != request["program"]:
            raise ValueError("private check belongs to another program")
        reply = found["reply"]
    elif found.get("found") is False:
        if regression.program_identity(root) != request["program"]:
            raise ValueError("unscored repair changed; preserve the pending check for investigation")
        reply = _broker(request, budget)
    else:
        raise ValueError("invalid private check recovery response")
    with ws.lock():
        engine = Engine(root)
        task = engine.state.task(task_id)
        group = group_for(engine.state, task_id)
        pending = (group or {}).get("pending_check")
        if not pending or pending["request"] != request:
            return {"task_id": task_id, "state": "already recorded"}
        report = TaskReport.from_dict(pending["report"])
        if regression.program_identity(root) != request["program"]:
            report.outcome = "FAILED"  # A changed program cannot inherit this score.
        record = _record_score(engine, task, group, report, request, reply)
        engine._vcs(f"[{task_id}] challenge repair checked", task.evidence)
        return {"task_id": task_id, "state": "recorded", "challenge_check": record,
                "task_status": task.status, "group_status": group["status"]}


def recover_check(engine, task, group):
    """Resolve a durable request before another worker can edit its program."""
    pending = group.get("pending_check")
    if not pending:
        return None
    from .model import TaskReport
    request = pending["request"]
    report = TaskReport.from_dict(pending["report"])
    budget = engine.state.workload[KEY]["check_seconds"]
    found = _broker(dict(request, action="check-result"), budget)
    if found.get("found") is True:
        if found.get("program") != request["program"]:
            raise ValueError("private check belongs to another program")
        reply = found["reply"]
    elif found.get("found") is False:
        if regression.program_identity(engine.ws.root) != request["program"]:
            raise ValueError("unscored repair changed; preserve the pending check for investigation")
        reply = _broker(request, budget)
    else:
        raise ValueError("invalid private check recovery response")
    if regression.program_identity(engine.ws.root) != request["program"]:
        report.outcome = "FAILED"  # Historical results cannot accept a changed program.
    return _record_score(engine, task, group, report, request, reply)


def _record_score(engine, task, group, report, request, reply):
    round_no, program = request["round"], request["program"]
    results = reply.get("counts", {})
    for lane, total in (("hidden", group["hidden_count"]),
                        ("visible", group["valid"] - group["hidden_count"]),
                        ("original", len(group["cases"]))):
        counts = results.get(lane, {})
        if (type(counts.get("total")) is not int or counts["total"] != total
                or type(counts.get("failed")) is not int
                or not 0 <= counts["failed"] <= total):
            raise ValueError("broker check did not cover the complete admitted challenge set")
    hidden = results["hidden"]
    rate = hidden["failed"] / hidden["total"] if hidden["total"] else None
    record = {"round": round_no, "program": program, "counts": results,
              "hidden_error_rate": rate, "independent_hidden": round_no == 1, "invocation_id": report.invocation_id}
    group["checks"].append(record)
    retry = round_no == 1 and ((rate is not None and rate > .2)
                               or results["original"]["failed"] > 0
                               or results["visible"]["failed"] > 0)
    # More than the permitted hidden error rate is a retry trigger, not a
    # correctness gate. Original-input correctness remains the regression gate.
    group["status"] = "retry" if retry else (
        "unresolved" if report.outcome != "COMPLETED"
        or (rate is not None and rate > .2)
        or results["visible"]["failed"] or results["original"]["failed"] else "finished")
    # Once scored, persist the outcome before revealing any question. Recovery
    # must replay this handoff rather than score a now-changed visible tree.
    group["pending_reveal"] = reply.get("reveal", []) if retry else []
    group["pending_report"] = report.to_dict()
    group.pop("pending_check", None)
    engine.state.log("attack-check", f"{task.id}: round {round_no}, hidden error rate {rate}")
    engine.save()
    finish_check(engine, task, group)
    return record


def finish_check(engine, task, group):
    """Resume public feedback delivery after an already-recorded repair check."""
    if "pending_reveal" not in group:
        return
    record = group["checks"][-1]
    retry = group["status"] == "retry"
    if retry:
        _write_visible(engine, group, group["pending_reveal"])
        task.goal += (" Second and final repair round: failed hidden challenges have "
                      "been made visible in inputs. Reuse the previous repair; fix the "
                      "shared rule. Do not generate new questions. Previous report: "
                      f"{STATE_DIRNAME}/TASK_REPORTS/{record['invocation_id']}.json.")
    task.evidence = (f"Challenge check {record['round']}: hidden error rate "
                     f"{record['hidden_error_rate']}; {record['counts']}")
    passed = group["status"] == "finished"
    task.status = "PENDING" if retry else "DONE" if passed else "NEEDS_VERIFICATION"
    task.failure_kind = "" if retry or passed else "verification"
    task.last_error = "" if retry or passed else "Attack checks ended; verify original inputs and retain unresolved challenges"
    task.assignee = ""
    if passed:
        task.end_revision = vcs.head(engine.ws.root) or "working-tree"
    group.pop("pending_reveal")
    engine.save()
