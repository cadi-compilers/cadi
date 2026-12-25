"""Single-operator optimization campaigns (``/workflow-optimize <operator>``).

A campaign optimizes one corpus operator in a session of its own, beside —
never inside — a running workflow:

* it does not read or write ``PROJECT_STATE.json``, take the engine's state
  lock, schedule tasks or touch gates;
* the compiler is changed in a separate git worktree of the project
  (``<project>-opt-<slug>``, branch ``opt/<slug>``); the main tree stays the
  manager's;
* its state lives in the main project's git-ignored
  ``.workflow/opt/<slug>/campaign.json``; the worktree carries a pointer
  (``.workflow/OPT_CAMPAIGN.json``) so commands and hooks run from either tree
  find it.

Loop: ``start`` (worktree + baseline measurement, refused unless every case of
the operator is correct at the base) -> the agent commits one candidate ->
``check`` (lint + measurement of target and guard operators) -> ``accept`` or
``reject`` (reset to the best commit; the candidate stays reachable under
``refs/opt/<slug>/``) -> ... -> ``finish`` (record + full corpus regression in
the worktree, failures re-run at the base so only new failures count).

Acceptance is computed (``decide``): the target stays correct, the metric
improves by at least ``threshold_pct`` over the best accepted result, guard
operators (tag/family neighbours) stay correct and regress by no more than the
threshold, and nothing under the corpus or device adapter changed.  Lint hits
(operator names, bench-shape literals, reference imports in compiler code)
become a judgment the agent must answer with a reason, not a refusal.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Sequence

from . import jobs
from . import opt_measure

CAMPAIGN_DIR = Path(".workflow") / "opt"
POINTER = Path(".workflow") / "OPT_CAMPAIGN.json"
BRANCH_PREFIX = "opt/"
REF_PREFIX = "refs/opt/"
DEFAULT_ROUNDS = 3
DEFAULT_THRESHOLD_PCT = 2.0
DEFAULT_THREADS = (1, 2, 4, 8)
DEFAULT_GUARD_LIMIT = 8
MAX_WAIT_S = 240
#: Paths a candidate must never change: the corpus (cases, references,
#: tolerances) and the shipped device adapter.
PROTECTED_PREFIXES = ("ops/", "a100_support/")
#: Compiler-side diffs only; tests and records may name the operator freely.
LINT_EXCLUDES = ("tests/", "docs/", "ops/", "tools/")
REFERENCE_PATTERNS = (r"\bmathref\b", r"\bopslib\b", r"\brun_cases\b", r"\[['\"]expected['\"]\]",
                      r"\boracle_args\b")
RECORD_PATH = "docs/compiler-agent/optimizations/{slug}/RECORD.md"
INDEX_PATH = "docs/compiler-agent/optimizations/INDEX.md"


class CampaignError(RuntimeError):
    pass


# ------------------------------------------------------------------ locations


def project_of(root: Path | str) -> Path:
    """The main project for ``root`` (itself, or the one a worktree points to)."""
    root = Path(root).resolve()
    pointer = root / POINTER
    if pointer.is_file():
        try:
            return Path(json.loads(pointer.read_text())["project"]).resolve()
        except (OSError, ValueError, KeyError):
            pass
    return root


def campaign_dir(project: Path, slug: str) -> Path:
    return Path(project) / CAMPAIGN_DIR / slug


def campaign_path(project: Path, slug: str) -> Path:
    return campaign_dir(project, slug) / "campaign.json"


def slug_for(op_path: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", Path(op_path).stem)


def list_campaigns(project: Path | str) -> List[Dict[str, object]]:
    base = Path(project) / CAMPAIGN_DIR
    rows = []
    if base.is_dir():
        for path in sorted(base.glob("*/campaign.json")):
            try:
                rows.append(json.loads(path.read_text()))
            except (OSError, ValueError):
                continue
    return rows


def find(root: Path | str, op: str = "") -> Dict[str, object]:
    """The campaign named by ``op`` (slug, name or path), else the only open one."""
    root = Path(root).resolve()
    project = project_of(root)
    pointer = root / POINTER
    if not op and pointer.is_file():
        try:
            op = json.loads(pointer.read_text())["slug"]
        except (OSError, ValueError, KeyError):
            pass
    rows = list_campaigns(project)
    if op:
        wanted = slug_for(op)
        rows = [r for r in rows if r.get("slug") == wanted or r.get("operator") == op]
    else:
        rows = [r for r in rows if r.get("status") not in ("merge-ready", "closed")] or rows
    if not rows:
        raise CampaignError(f"no optimization campaign{' for ' + op if op else ''}; "
                            "start one with opt-start --op <operator>")
    if len(rows) > 1:
        raise CampaignError("several campaigns are open: name one with --op ("
                            + ", ".join(str(r["slug"]) for r in rows) + ")")
    return rows[0]


@contextmanager
def _locked(project: Path, slug: str) -> Iterator[None]:
    directory = campaign_dir(project, slug)
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "campaign.lock").open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _save(campaign: Dict[str, object]) -> None:
    path = campaign_path(Path(str(campaign["project"])), str(campaign["slug"]))
    campaign["updated"] = _now()
    tmp = path.with_name("campaign.json.tmp")
    tmp.write_text(json.dumps(campaign, indent=1))
    os.replace(tmp, path)


def _load(project: Path, slug: str) -> Dict[str, object]:
    return json.loads(campaign_path(project, slug).read_text())


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _git(root: Path | str, *args: str, check: bool = True) -> str:
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    if check and result.returncode:
        raise CampaignError(f"git {' '.join(args)}: {result.stderr.strip()[-600:]}")
    return result.stdout.strip()


def _event(campaign: Dict[str, object], text: str) -> None:
    log = campaign.setdefault("log", [])
    log.append(f"{_now()} {text}")
    del log[:-40]


# -------------------------------------------------------------------- corpus


def load_manifest(project: Path, corpus: str = "ops") -> Dict[str, object]:
    path = Path(project) / corpus / "suite" / "manifest.json"
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise CampaignError(f"cannot read the corpus manifest {path}: {exc}")


def resolve_operator(manifest: Dict[str, object], op: str) -> Dict[str, object]:
    entries = list(manifest.get("operators") or [])
    stem = Path(op).stem
    for key in ("path", "name", "filename"):
        hits = [e for e in entries if e.get(key) == op]
        if len(hits) == 1:
            return hits[0]
    hits = [e for e in entries if Path(str(e.get("path", ""))).stem == stem]
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        raise CampaignError(f"`{op}` is ambiguous: " + ", ".join(e["path"] for e in hits)
                            + "; pass the corpus path")
    close = [e["path"] for e in entries if stem.lower() in str(e.get("path", "")).lower()][:8]
    raise CampaignError(f"no corpus operator `{op}`" + (f"; similar: {', '.join(close)}" if close else ""))


def guard_set(manifest: Dict[str, object], target: Dict[str, object],
              limit: int = DEFAULT_GUARD_LIMIT) -> List[str]:
    """Operators most likely to be hit by a change made for ``target``.

    Ranked by pattern-tag overlap (Jaccard), plus a bonus for the same family;
    on ties, perf-lane operators first (their metrics are tracked), then the
    cheaper ones (the manifest's ``cost``), since every candidate re-measures
    the whole guard set.
    """
    tags = set(target.get("tags") or [])
    family = target.get("family")
    scored = []
    for entry in manifest.get("operators") or []:
        if entry.get("path") == target.get("path"):
            continue
        other = set(entry.get("tags") or [])
        union = tags | other
        score = (len(tags & other) / len(union)) if union else 0.0
        if family and entry.get("family") == family:
            score += 0.5
        if score > 0:
            scored.append((-round(score, 6), 0 if entry.get("lane") == "perf" else 1,
                           int(entry.get("cost") or entry.get("cases") or 0), entry["path"]))
    scored.sort()
    return [row[3] for row in scored[:max(0, int(limit))]]


# ------------------------------------------------------------------- startup


def _rewrite_env(project: Path, worktree: Path) -> None:
    source = project / ".env"
    if not source.is_file():
        return
    text = source.read_text()
    # The project may be spelled through a symlink in .env (its declared
    # COMPILER_PROJECT_ROOT); rewrite every spelling that resolves to it.
    spellings = {str(project)}
    declared = opt_measure.load_env_file(source).get("COMPILER_PROJECT_ROOT", "")
    if declared and Path(declared).resolve() == Path(project).resolve():
        spellings.add(declared.rstrip("/"))
    for old in sorted(spellings, key=len, reverse=True):
        # Only whole path components: /x/proj must not rewrite /x/proj-opt-...
        text = re.sub(re.escape(old) + r"(?=[/:\s\"']|$)", str(worktree), text, flags=re.M)
    (worktree / ".env").write_text(text)


def start(root: Path | str, op: str, *, base: str = "", rounds: int = DEFAULT_ROUNDS,
          threshold_pct: float = DEFAULT_THRESHOLD_PCT,
          threads: Sequence[int] = DEFAULT_THREADS, bench_shapes: Sequence[Sequence[int]] = (),
          guard_limit: int = DEFAULT_GUARD_LIMIT, worktree: str = "", corpus: str = "ops",
          parallel: int = opt_measure.DEFAULT_PARALLEL, measure: bool = True) -> Dict[str, object]:
    project = project_of(root)
    if not (project / ".git").exists():
        raise CampaignError(f"{project} is not a git repository")
    manifest = load_manifest(project, corpus)
    entry = resolve_operator(manifest, op)
    slug = slug_for(entry["path"])
    if campaign_path(project, slug).is_file():
        existing = _load(project, slug)
        if existing.get("status") != "closed":
            return {"resumed": True, **status(project, slug)}
    bad = [t for t in threads if int(t) not in (1, 2, 4, 8)]
    if bad:
        raise CampaignError("threads must be among 1, 2, 4, 8")
    base_commit = _git(project, "rev-parse", base or "HEAD")
    tree = Path(worktree).resolve() if worktree else project.parent / f"{project.name}-opt-{slug}"
    branch = BRANCH_PREFIX + slug
    if tree.exists():
        raise CampaignError(f"{tree} already exists; remove it or pass --worktree")
    if _git(project, "branch", "--list", branch):
        raise CampaignError(f"branch {branch} already exists; delete it or close the old campaign")
    _git(project, "worktree", "add", "-b", branch, str(tree), base_commit)
    _rewrite_env(project, tree)
    (tree / POINTER).parent.mkdir(parents=True, exist_ok=True)
    (tree / POINTER).write_text(json.dumps({"project": str(project), "slug": slug}))
    campaign: Dict[str, object] = {
        "schema": "opt-campaign/v1", "slug": slug, "operator": entry["path"],
        "operator_name": entry.get("name"), "kernels": entry.get("kernels") or [],
        "project": str(project), "corpus": corpus, "worktree": str(tree), "branch": branch,
        "base": base_commit, "rounds": int(rounds), "threshold_pct": float(threshold_pct),
        "threads": [int(t) for t in threads], "bench_shapes": [list(map(int, s)) for s in bench_shapes],
        "guard": guard_set(manifest, entry, guard_limit), "parallel": int(parallel),
        "status": "measuring-baseline", "best": None, "guard_baseline": {},
        "candidates": [], "jobs": [], "created": _now(), "log": []}
    with _locked(project, slug):
        _event(campaign, f"started at {base_commit[:12]} in {tree}")
        _save(campaign)
    if measure:
        with _locked(project, slug):
            campaign = _load(project, slug)
            _start_measure(campaign, "baseline", kind="baseline")
            _save(campaign)
    return status(project, slug)


# ---------------------------------------------------------------- measurement


def _spec(campaign: Dict[str, object], label: str, with_guard: bool) -> Dict[str, object]:
    out = campaign_dir(Path(str(campaign["project"])), str(campaign["slug"])) / "measure" / label
    operators = [{"path": campaign["operator"], "role": "target", "threads": campaign["threads"],
                  "bench_shapes": campaign["bench_shapes"], "profile": True}]
    if with_guard:
        operators += [{"path": p, "role": "guard", "threads": [1]} for p in campaign["guard"]]
    return {"project": campaign["worktree"], "corpus": campaign["corpus"], "label": label,
            "out": str(out), "operators": operators, "parallel": campaign.get("parallel", 4)}


def _start_measure(campaign: Dict[str, object], label: str, *, kind: str,
                   with_guard: bool = True) -> str:
    tree = Path(str(campaign["worktree"]))
    env = opt_measure.project_env(tree)
    spec = _spec(campaign, label, with_guard)
    spec["plugin"] = str(opt_measure.build_plugin(env))
    out = Path(spec["out"])
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    spec_path = out / "spec.json"
    spec_path.write_text(json.dumps(spec, indent=1))
    job = jobs.start(campaign["project"], [sys.executable, "-m", "compiler_agent.opt_measure", "run",
                                           "--spec", str(spec_path)],
                     kind="opt-measure", cwd=tree, env=env, label=f"opt {campaign['slug']} {label}")
    campaign["jobs"].append({"id": job, "kind": kind, "label": label, "out": str(out),
                             "started": _now(), "state": "running"})
    _event(campaign, f"{kind} measurement {label} started as job {job}")
    return job


def _pending(campaign: Dict[str, object]) -> List[Dict[str, object]]:
    return [j for j in campaign.get("jobs") or [] if j.get("state") == "running"]


def ingest(campaign: Dict[str, object]) -> List[str]:
    """Fold finished jobs into the campaign; returns one line per change."""
    changes = []
    project = campaign["project"]
    for job in _pending(campaign):
        row = jobs.status(project, job["id"], tail=1500)
        if row.get("state") == "running":
            continue
        job["state"] = "done" if row.get("state") == "done" else "lost"
        job["exit"] = row.get("exit")
        result_file = Path(job["out"]) / ("result.json" if job["kind"] != "finish" else "final.json")
        result = None
        if result_file.is_file():
            try:
                result = json.loads(result_file.read_text())
            except ValueError:
                result = None
        if result is None:
            job["error"] = (row.get("stderr") or row.get("stdout") or row.get("note") or "")[-800:]
            campaign["status"] = "measurement-failed"
            changes.append(f"job {job['id']} ({job['label']}) produced no result: {job['error'][:200]}")
            _event(campaign, changes[-1])
            continue
        handler = {"baseline": _ingest_baseline, "check": _ingest_check,
                   "finish": _ingest_finish}[job["kind"]]
        changes.append(handler(campaign, job, result))
        _event(campaign, changes[-1])
    return changes


def _by_role(result: Dict[str, object]) -> tuple:
    target = next((o for o in result["operators"] if o.get("role") == "target"), None)
    guards = {o["path"]: o for o in result["operators"] if o.get("role") == "guard"}
    return target, guards


def _ingest_baseline(campaign, job, result) -> str:
    target, guards = _by_role(result)
    campaign["baseline"] = {"label": job["label"], "commit": result.get("commit"),
                            "metric": target and target.get("metric"), "out": job["out"]}
    campaign["guard_baseline"] = {p: {"passed": g.get("passed"), "metric": g.get("metric")}
                                  for p, g in guards.items()}
    if not target or not target.get("passed") or target.get("metric") is None:
        campaign["status"] = "blocked-correctness"
        failures = (target or {}).get("failures") or []
        campaign["blocked"] = failures[:10]
        return (f"baseline: {campaign['operator']} is not correct at {campaign['base'][:12]} "
                f"({(target or {}).get('failure_count', '?')} failing runs); correctness belongs to "
                "the workflow run, not to this campaign")
    campaign["best"] = {"commit": result.get("commit"), "metric": target["metric"],
                        "label": job["label"], "out": job["out"]}
    campaign["status"] = "ready"
    broken = [p for p, g in guards.items() if not g.get("passed")]
    note = f"; {len(broken)} guard operator(s) already failing at the base (tolerated)" if broken else ""
    return f"baseline {target['metric']:,} {target.get('metric_name')} at {campaign['base'][:12]}{note}"


def decide(campaign: Dict[str, object], candidate: Dict[str, object],
           result: Dict[str, object]) -> Dict[str, object]:
    """Computed verdict for one candidate measurement."""
    target, guards = _by_role(result)
    reasons: List[str] = []
    threshold = float(campaign["threshold_pct"])
    # A repair of a final-regression failure only has to keep the gain over
    # the baseline; a regular candidate has to beat the best accepted result.
    reference = (campaign.get("baseline") or {}).get("metric") if candidate.get("repair") else None
    best = int(reference or campaign["best"]["metric"])
    improvement = None
    if candidate.get("protected"):
        reasons.append("the candidate changes protected paths: " + ", ".join(candidate["protected"][:5]))
    if not target or not target.get("passed"):
        reasons.append(f"target incorrect: {(target or {}).get('failure_count', '?')} failing runs")
    elif target.get("metric") is not None:
        improvement = round(100.0 * (best - int(target["metric"])) / best, 2) if best else 0.0
        if improvement < threshold:
            reasons.append(f"improvement {improvement}% is below the {threshold}% threshold")
    regressions = []
    for path, guard in guards.items():
        before = (campaign.get("guard_baseline") or {}).get(path) or {}
        if not guard.get("passed"):
            if before.get("passed"):
                regressions.append(f"{path} became incorrect")
            continue
        if before.get("metric") and guard.get("metric") is not None:
            delta = 100.0 * (int(guard["metric"]) - int(before["metric"])) / int(before["metric"])
            if delta > threshold:
                regressions.append(f"{path} +{delta:.1f}%")
    if regressions:
        reasons.append("guard regressions: " + "; ".join(regressions[:6]))
    if reasons:
        verdict = "reject"
    elif candidate.get("lint"):
        verdict = "judgment"
        reasons.append("lint findings need an answer (accept --reason, or rework): "
                       + "; ".join(candidate["lint"][:4]))
    else:
        verdict = "accept-ready"
    return {"verdict": verdict, "reasons": reasons, "improvement_pct": improvement,
            "metric": target and target.get("metric"), "best_before": best}


def _ingest_check(campaign, job, result) -> str:
    candidate = next(c for c in campaign["candidates"] if c.get("job") == job["id"])
    candidate["result"] = {"out": job["out"], "commit": result.get("commit")}
    target, guards = _by_role(result)
    candidate["guard_metrics"] = {p: {"passed": g.get("passed"), "metric": g.get("metric")}
                                  for p, g in guards.items()}
    candidate["decision"] = decide(campaign, candidate, result)
    campaign["status"] = "decide"
    d = candidate["decision"]
    return (f"candidate {candidate['n']} ({candidate['head'][:12]}): {d['verdict']}"
            + (f", {d['improvement_pct']}%" if d.get("improvement_pct") is not None else "")
            + (f" — {'; '.join(d['reasons'])}" if d["reasons"] else ""))


# --------------------------------------------------------------- candidates


def lint(campaign: Dict[str, object], since: str) -> Dict[str, List[str]]:
    tree = campaign["worktree"]
    changed = [p for p in _git(tree, "diff", "--name-only", f"{since}..HEAD").splitlines() if p]
    protected = [p for p in changed if p.startswith(PROTECTED_PREFIXES)]
    excludes = [f":(exclude){p}" for p in LINT_EXCLUDES]
    diff = _git(tree, "diff", "--unified=0", f"{since}..HEAD", "--", ".", *excludes)
    added = []
    current = ""
    for line in diff.splitlines():
        if line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else line[4:]
        elif line.startswith("+") and not line.startswith("+++"):
            added.append((current, line[1:]))
    names = {str(campaign.get("operator_name") or ""), Path(str(campaign["operator"])).stem,
             *[str(k).lstrip("_") for k in campaign.get("kernels") or []]}
    names = {n for n in names if len(n) >= 4}
    patterns = [(re.compile(r"\b_?" + re.escape(n) + r"\b", re.I), f"operator name `{n}`") for n in names]
    for shape in campaign.get("bench_shapes") or []:
        if len(shape) >= 2:
            body = r"\s*,\s*".join(str(int(x)) for x in shape)
            patterns.append((re.compile(r"[\(\[]\s*" + body + r"\s*,?\s*[\)\]]"),
                             f"bench shape literal {tuple(shape)}"))
    patterns += [(re.compile(p), "reference/oracle access") for p in REFERENCE_PATTERNS]
    findings = []
    for path, text in added:
        for regex, what in patterns:
            if regex.search(text):
                findings.append(f"{what} in {path}: {text.strip()[:100]}")
                break
    return {"changed": changed, "protected": protected, "findings": findings[:20]}


def check(root: Path | str, op: str = "") -> Dict[str, object]:
    campaign = find(root, op)
    project, slug = Path(str(campaign["project"])), str(campaign["slug"])
    with _locked(project, slug):
        campaign = _load(project, slug)
        ingest(campaign)
        repairing = campaign["status"] == "regressions"
        if campaign["status"] not in ("ready", "regressions"):
            _save(campaign)
            raise CampaignError(f"campaign is `{campaign['status']}`; {next_action(campaign)}")
        if len(campaign["candidates"]) >= int(campaign["rounds"]) and not repairing:
            raise CampaignError("the candidate budget is spent; run opt-finish")
        tree = campaign["worktree"]
        if _git(tree, "status", "--porcelain", "--untracked-files=no"):
            raise CampaignError(f"uncommitted changes in {tree}: commit the candidate first "
                                "(one candidate = the commits since the best result)")
        head = _git(tree, "rev-parse", "HEAD")
        best = campaign["best"]["commit"]
        if head == best:
            raise CampaignError("no new commit since the best result; commit the candidate first")
        if subprocess.run(["git", "-C", tree, "merge-base", "--is-ancestor", best, head],
                          capture_output=True).returncode:
            raise CampaignError("the candidate does not descend from the best commit; rebase it onto "
                                f"{best[:12]}")
        found = lint(campaign, best)
        n = len(campaign["candidates"]) + 1
        candidate = {"n": n, "head": head, "parent": best, "subject": _git(tree, "log", "-1", "--format=%s"),
                     "changed": found["changed"][:40], "protected": found["protected"],
                     "lint": found["findings"], "decision": None, "started": _now(),
                     "repair": repairing}
        campaign["candidates"].append(candidate)
        candidate["job"] = _start_measure(campaign, f"candidate-{n}", kind="check")
        campaign["status"] = "measuring-candidate"
        _save(campaign)
    return status(project, slug)


def _last_candidate(campaign: Dict[str, object]) -> Dict[str, object]:
    if not campaign["candidates"] or campaign["status"] != "decide":
        raise CampaignError(f"nothing to decide (campaign is `{campaign['status']}`)")
    return campaign["candidates"][-1]


def accept(root: Path | str, op: str = "", reason: str = "") -> Dict[str, object]:
    campaign = find(root, op)
    project, slug = Path(str(campaign["project"])), str(campaign["slug"])
    with _locked(project, slug):
        campaign = _load(project, slug)
        candidate = _last_candidate(campaign)
        verdict = candidate["decision"]["verdict"]
        if verdict == "reject":
            raise CampaignError("the measurement rejected this candidate: "
                                + "; ".join(candidate["decision"]["reasons"]) + " — run opt-reject")
        if verdict == "judgment" and not reason.strip():
            raise CampaignError("lint findings need --reason explaining why the change is structural")
        tree = campaign["worktree"]
        if _git(tree, "rev-parse", "HEAD") != candidate["head"]:
            raise CampaignError("the worktree moved since opt-check; check the new head instead")
        _git(tree, "update-ref", f"{REF_PREFIX}{slug}/accepted-{candidate['n']}", candidate["head"])
        candidate["accepted"] = {"at": _now(), "reason": reason.strip()}
        campaign["best"] = {"commit": candidate["head"], "metric": candidate["decision"]["metric"],
                            "label": f"candidate-{candidate['n']}", "out": candidate["result"]["out"]}
        for path, row in (candidate.get("guard_metrics") or {}).items():
            if row.get("passed"):
                campaign["guard_baseline"][path] = row
        campaign["status"] = "ready"
        _event(campaign, f"accepted candidate {candidate['n']}: {candidate['decision']['improvement_pct']}%"
               + (f" ({reason.strip()[:120]})" if reason.strip() else ""))
        _save(campaign)
    return status(project, slug)


def reject(root: Path | str, op: str = "", reason: str = "") -> Dict[str, object]:
    campaign = find(root, op)
    project, slug = Path(str(campaign["project"])), str(campaign["slug"])
    with _locked(project, slug):
        campaign = _load(project, slug)
        candidate = _last_candidate(campaign)
        tree = campaign["worktree"]
        _git(tree, "update-ref", f"{REF_PREFIX}{slug}/rejected-{candidate['n']}", candidate["head"])
        _git(tree, "reset", "--hard", campaign["best"]["commit"])
        candidate["rejected"] = {"at": _now(), "reason": reason.strip()
                                 or "; ".join(candidate["decision"]["reasons"])}
        campaign["status"] = "ready"
        _event(campaign, f"rejected candidate {candidate['n']} (kept at {REF_PREFIX}{slug}/rejected-"
               f"{candidate['n']})")
        _save(campaign)
    return status(project, slug)


# -------------------------------------------------------------------- finish


def _record(campaign: Dict[str, object]) -> str:
    best = campaign.get("best") or {}
    base = (campaign.get("baseline") or {}).get("metric")
    lines = [f"# Optimization record: {campaign['operator']}", "",
             f"- Campaign: `/workflow-optimize`, branch `{campaign['branch']}`, base `{campaign['base'][:12]}`",
             f"- Metric: `{opt_measure.METRIC}` — busiest worker thread's dynamic instruction count "
             "under QEMU (a deterministic proxy, not A100 cycles); per case the best of threads "
             f"{campaign['threads']}" + (f", bench shapes {campaign['bench_shapes']}" if campaign["bench_shapes"] else ""),
             f"- Baseline: {base:,}" if isinstance(base, int) else "- Baseline: n/a",
             f"- Final: {best.get('metric'):,} at `{str(best.get('commit', ''))[:12]}`"
             if isinstance(best.get("metric"), int) else "- Final: n/a"]
    if isinstance(base, int) and isinstance(best.get("metric"), int) and base:
        lines.append(f"- Change: {100.0 * (base - best['metric']) / base:.1f}% fewer instructions")
    lines += [f"- Guard operators: {', '.join(campaign['guard']) or 'none'}", "", "## Candidates", ""]
    for c in campaign["candidates"]:
        d = c.get("decision") or {}
        outcome = "accepted" if c.get("accepted") else "rejected" if c.get("rejected") else "undecided"
        lines.append(f"- {c['n']}. `{c['head'][:12]}` {c.get('subject', '')} — {outcome}"
                     + (f", {d.get('improvement_pct')}%" if d.get("improvement_pct") is not None else "")
                     + (f"; {'; '.join(d.get('reasons') or [])}" if d.get("reasons") else "")
                     + (f"; reason: {c['accepted']['reason']}" if c.get("accepted", {}).get("reason") else ""))
    lines += ["", "## Notes", "", "<!-- the agent adds: bottleneck evidence, the mechanism, why it is "
              "general, what did not work, lessons for the compiler design -->", ""]
    return "\n".join(lines)


def _update_index(index: Path, campaign: Dict[str, object]) -> None:
    """One line per campaign in the optimization record index (record guide)."""
    slug = str(campaign["slug"])
    base = (campaign.get("baseline") or {}).get("metric")
    best = (campaign.get("best") or {}).get("metric")
    change = (f"{100.0 * (base - best) / base:.1f}% fewer {opt_measure.METRIC}"
              if isinstance(base, int) and isinstance(best, int) and base else "no measured change")
    accepted = sum(1 for c in campaign["candidates"] if c.get("accepted"))
    line = (f"- [{campaign['operator']}]({slug}/RECORD.md) — {change}; "
            f"{accepted}/{len(campaign['candidates'])} candidates accepted; branch `{campaign['branch']}`")
    rows = []
    if index.is_file():
        rows = [r for r in index.read_text().splitlines()
                if r.startswith("- ") and f"]({slug}/RECORD.md)" not in r]
    rows.append(line)
    index.parent.mkdir(parents=True, exist_ok=True)
    index.write_text("# Optimization records\n\n" + "\n".join(sorted(rows)) + "\n")


def finish(root: Path | str, op: str = "", *, scope: str = "full", commit_record: bool = True) -> Dict[str, object]:
    campaign = find(root, op)
    project, slug = Path(str(campaign["project"])), str(campaign["slug"])
    with _locked(project, slug):
        campaign = _load(project, slug)
        ingest(campaign)
        if _pending(campaign):
            raise CampaignError("a measurement is still running; wait for it (opt-wait)")
        if campaign["status"] == "decide":
            raise CampaignError("the last candidate is undecided; opt-accept or opt-reject it first")
        if not campaign.get("best"):
            raise CampaignError("there is no baseline; nothing to finish")
        tree = Path(str(campaign["worktree"]))
        record = tree / RECORD_PATH.format(slug=slug)
        if commit_record:
            record.parent.mkdir(parents=True, exist_ok=True)
            if not record.is_file():
                record.write_text(_record(campaign))
            else:
                # Refresh the generated summary; keep the agent's notes.
                text = record.read_text()
                notes = text.split("## Notes", 1)[1] if "## Notes" in text else ""
                fresh = _record(campaign)
                if notes.strip() and "<!-- the agent adds" not in notes:
                    fresh = fresh.split("## Notes", 1)[0] + "## Notes" + notes
                record.write_text(fresh)
            index = tree / INDEX_PATH
            _update_index(index, campaign)
            _git(tree, "add", str(record.relative_to(tree)), str(index.relative_to(tree)))
            if _git(tree, "diff", "--cached", "--name-only"):
                _git(tree, "commit", "-m", f"[opt/{slug}] optimization record")
        out = campaign_dir(project, slug) / "final"
        out.mkdir(parents=True, exist_ok=True)
        env = opt_measure.project_env(tree)
        job = jobs.start(str(project), [sys.executable, "-m", "compiler_agent.opt_campaign", "regress",
                                        "--campaign", str(campaign_path(project, slug)),
                                        "--scope", scope],
                         kind="opt-finish", cwd=tree, env=env, label=f"opt {slug} final regression")
        campaign["jobs"].append({"id": job, "kind": "finish", "label": f"final-{scope}", "out": str(out),
                                 "started": _now(), "state": "running"})
        campaign["status"] = "final-regression"
        campaign["final_head"] = _git(tree, "rev-parse", "HEAD")
        _event(campaign, f"final {scope} regression started as job {job}")
        _save(campaign)
    return status(project, slug)


def _normalize_operator_report(raw: object) -> Dict[str, object]:
    """Accept both dict-form reports (ops-k3-a100) and row-list reports (compiler_api)."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, list):
        cases = []
        for idx, row in enumerate(raw):
            if not isinstance(row, dict):
                continue
            cid = row.get("id")
            if not cid:
                cid = f"{row.get('operator', '')}:{row.get('shape', '')}:{row.get('dtype', '')}:{idx}"
            passed = bool(row.get("passed")) if "passed" in row else (row.get("status") == "PASS")
            cases.append({"id": str(cid), "passed": passed, "status": row.get("status", ""),
                          "detail": row.get("detail", "")})
        return {"total": len(cases), "passed": sum(1 for c in cases if c["passed"]), "cases": cases}
    return {"total": 0, "passed": 0, "cases": [], "error": f"unexpected report type: {type(raw).__name__}"}


def _run_operator(tree: Path, corpus: str, path: str, out: Path, env: Dict[str, str]) -> Dict[str, object]:
    report = out / (path.replace("/", "_") + ".json")
    if report.is_file():
        try:
            return _normalize_operator_report(json.loads(report.read_text()))
        except ValueError:
            pass
    cmd = [sys.executable, str(tree / corpus / "harness" / "run_cases.py"), "--device", "qemu",
           "--operator", path, "--report", str(report)]
    proc = subprocess.run(cmd, cwd=str(tree), env=env, capture_output=True, text=True,
                          timeout=4 * 3600)
    if report.is_file():
        return _normalize_operator_report(json.loads(report.read_text()))
    return {"total": 0, "passed": 0, "cases": [], "error": (proc.stderr or proc.stdout)[-600:]}


def regress(campaign_file: Path | str, scope: str = "full") -> int:
    """Job body: corpus regression at the final head, failures re-run at the base."""
    from concurrent.futures import ThreadPoolExecutor
    campaign = json.loads(Path(campaign_file).read_text())
    project, tree = Path(campaign["project"]), Path(campaign["worktree"])
    manifest = load_manifest(tree, campaign["corpus"])
    paths = [e["path"] for e in manifest["operators"]]
    if scope == "guard":
        paths = [campaign["operator"], *campaign["guard"]]
    elif scope == "family":
        entry = resolve_operator(manifest, campaign["operator"])
        paths = [e["path"] for e in manifest["operators"] if e.get("family") == entry.get("family")]
    out = campaign_dir(project, campaign["slug"]) / "final"
    head = _git(tree, "rev-parse", "HEAD")
    cand_out = out / f"head-{head[:12]}"
    cand_out.mkdir(parents=True, exist_ok=True)
    env = opt_measure.project_env(tree)
    parallel = max(1, min(int(campaign.get("parallel", 4)), 8))
    with ThreadPoolExecutor(max_workers=parallel) as pool:
        reports = dict(zip(paths, pool.map(lambda p: _run_operator(tree, campaign["corpus"], p, cand_out, env),
                                           paths)))
    failing = {p: sorted(c["id"] for c in r.get("cases", []) if not c.get("passed"))
               for p, r in reports.items()}
    failing = {p: ids or ["<runner error>"] for p, ids in failing.items()
               if ids or not reports[p].get("total")}
    new_failures: Dict[str, List[str]] = {}
    if failing:
        base_tree = campaign_dir(project, campaign["slug"]) / "base-tree"
        if not base_tree.exists():
            _git(project, "worktree", "add", "--detach", str(base_tree), campaign["base"])
            _rewrite_env(project, base_tree)
        base_env = opt_measure.project_env(base_tree)
        base_out = out / f"base-{campaign['base'][:12]}"
        base_out.mkdir(parents=True, exist_ok=True)
        with ThreadPoolExecutor(max_workers=parallel) as pool:
            base_reports = dict(zip(failing, pool.map(
                lambda p: _run_operator(base_tree, campaign["corpus"], p, base_out, base_env), failing)))
        for path, ids in failing.items():
            base_report = base_reports[path]
            before = {c["id"]: c.get("passed") for c in base_report.get("cases", [])}
            fresh = []
            for case_id in ids:
                if case_id == "<runner error>":
                    # The runner itself failed at the head; new unless it fails at the base too.
                    if base_report.get("total"):
                        fresh.append(case_id)
                elif before.get(case_id, True):
                    # Passed at the base (or did not exist there): a new failure.
                    fresh.append(case_id)
            if fresh:
                new_failures[path] = fresh
    total = sum(int(r.get("total") or 0) for r in reports.values())
    passed = sum(int(r.get("passed") or 0) for r in reports.values())
    final = {"schema": "opt-final/v1", "scope": scope, "head": head, "base": campaign["base"],
             "operators": len(paths), "total": total, "passed": passed,
             "preexisting_failures": {p: ids for p, ids in failing.items() if p not in new_failures},
             "new_failures": new_failures, "reports": str(cand_out), "recorded": _now()}
    tmp = out / "final.json.tmp"
    tmp.write_text(json.dumps(final, indent=1))
    os.replace(tmp, out / "final.json")
    print(json.dumps({k: final[k] for k in ("scope", "operators", "total", "passed")}
                     | {"new_failures": len(new_failures)}))
    return 0


def _ingest_finish(campaign, job, result) -> str:
    campaign["final"] = {k: result.get(k) for k in ("scope", "head", "operators", "total", "passed",
                                                     "new_failures", "reports")}
    campaign["final"]["preexisting_failure_operators"] = len(result.get("preexisting_failures") or {})
    if result.get("head") != campaign.get("final_head"):
        campaign["status"] = "ready"
        return "final regression measured a different head; run opt-finish again"
    if result.get("new_failures"):
        campaign["status"] = "regressions"
        return (f"final regression: new failures in {len(result['new_failures'])} operator(s): "
                + ", ".join(list(result["new_failures"])[:6]))
    improved = campaign["best"]["commit"] != campaign["base"]
    campaign["status"] = "merge-ready" if improved else "no-improvement"
    return (f"final {result.get('scope')} regression: {result.get('passed')}/{result.get('total')} passed, "
            f"no new failures; " + (f"branch {campaign['branch']} is ready to merge" if improved
                                    else "no candidate was accepted"))


# ---------------------------------------------------------------------- views


def next_action(campaign: Dict[str, object]) -> str:
    s = campaign.get("status")
    used, budget = len(campaign.get("candidates") or []), int(campaign.get("rounds") or 0)
    tree = campaign.get("worktree")
    if _pending(campaign):
        return "a measurement job is running: opt-wait (bounded) until it finishes"
    if s == "ready":
        if used >= budget:
            return "the candidate budget is spent: run opt-finish"
        return (f"profile (opt-profile), implement ONE general candidate in {tree}, commit it, "
                f"then opt-check ({budget - used} candidate(s) left)")
    if s == "decide":
        d = campaign["candidates"][-1]["decision"]
        return {"accept-ready": "opt-accept", "reject": "opt-reject (or rework and re-check after reject)",
                "judgment": "answer the lint findings: opt-accept --reason '<why it is structural>' "
                            "or opt-reject"}[d["verdict"]]
    if s == "blocked-correctness":
        return "stop: the operator is not correct at the base; fix it in the workflow run first"
    if s == "measurement-failed":
        return "read the failed job's output (opt-status --verbose), fix the environment, then opt-remeasure"
    if s == "regressions":
        return ("fix the new failures: commit a repair candidate in the worktree and opt-check it "
                "(allowed beyond the budget), then opt-finish again")
    if s == "merge-ready":
        return f"done: report branch {campaign['branch']} and the record to the human; do not merge"
    if s == "no-improvement":
        return "done: report that no candidate met the threshold, with the record"
    return "opt-status"


def view(campaign: Dict[str, object]) -> Dict[str, object]:
    best = campaign.get("best") or {}
    base = (campaign.get("baseline") or {}).get("metric")
    out = {"operator": campaign["operator"], "status": campaign["status"],
           "worktree": campaign["worktree"], "branch": campaign["branch"], "base": campaign["base"][:12],
           "baseline_metric": base, "best_metric": best.get("metric"),
           "best_commit": str(best.get("commit", ""))[:12],
           "candidates_used": f"{len(campaign['candidates'])}/{campaign['rounds']}",
           "threshold_pct": campaign["threshold_pct"], "guard": campaign["guard"],
           "running_jobs": [j["id"] for j in _pending(campaign)],
           "next_action": next_action(campaign)}
    if campaign["candidates"]:
        last = campaign["candidates"][-1]
        out["last_candidate"] = {"n": last["n"], "head": last["head"][:12], "subject": last.get("subject"),
                                 "decision": last.get("decision"), "lint": last.get("lint")}
    if campaign.get("blocked"):
        out["blocked"] = campaign["blocked"][:5]
    if campaign.get("final"):
        out["final"] = campaign["final"]
    out["recent"] = (campaign.get("log") or [])[-5:]
    return out


def status(root: Path | str, op: str = "") -> Dict[str, object]:
    campaign = find(root, op)
    project, slug = Path(str(campaign["project"])), str(campaign["slug"])
    with _locked(project, slug):
        campaign = _load(project, slug)
        if ingest(campaign):
            _save(campaign)
    return view(campaign)


def brief(root: Path | str) -> str:
    """At most ~2 KB of campaign state for the session hook (compaction recovery)."""
    project = project_of(root)
    rows = [c for c in list_campaigns(project) if c.get("status") != "closed"]
    if not rows:
        return ""
    lines = ["## Operator optimization session (/workflow-optimize)",
             "Not the workflow manager: never call workflow_* tools; use the opt-* CLI commands."]
    for campaign in rows[:3]:
        v = view(campaign)
        metrics = (f"; baseline {v['baseline_metric']:,} -> best {v['best_metric']:,} ({v['best_commit']})"
                   if isinstance(v["baseline_metric"], int) and isinstance(v["best_metric"], int) else "")
        lines.append(f"- {v['operator']}: {v['status']}{metrics}; candidates {v['candidates_used']}; "
                     f"worktree {v['worktree']}")
        if v.get("last_candidate", {}).get("decision"):
            d = v["last_candidate"]["decision"]
            lines.append(f"  last candidate {v['last_candidate']['n']}: {d['verdict']} "
                         + "; ".join(d.get("reasons") or [])[:300])
        lines.append(f"  next: {v['next_action']}")
    return "\n".join(lines)[:2000]


def profile(root: Path | str, op: str = "", label: str = "") -> Dict[str, object]:
    """The hot symbols/blocks of the best (or named) measurement, plus artifact paths."""
    campaign = find(root, op)
    project, slug = Path(str(campaign["project"])), str(campaign["slug"])
    with _locked(project, slug):
        campaign = _load(project, slug)
        if ingest(campaign):
            _save(campaign)
    chosen = None
    if label:
        chosen = campaign_dir(project, slug) / "measure" / label / "result.json"
    else:
        last = campaign["candidates"][-1] if campaign["candidates"] else None
        if last and last.get("result"):
            chosen = Path(last["result"]["out"]) / "result.json"
        elif campaign.get("best"):
            chosen = Path(campaign["best"]["out"]) / "result.json"
    if not chosen or not chosen.is_file():
        raise CampaignError("no finished measurement to profile yet")
    result = json.loads(chosen.read_text())
    target, _ = _by_role(result)
    return {"measurement": str(chosen.parent.name), "commit": str(result.get("commit", ""))[:12],
            "metric": target.get("metric"), "metric_vector": target.get("metric_vector"),
            "metric_ime": target.get("metric_ime"), "by_threads": target.get("by_threads"),
            "profile": target.get("profile"),
            "hint": "artifact_dirs hold program.s and the compiler's IR dumps for these cases"}


def wait(root: Path | str, op: str = "", timeout_s: float = MAX_WAIT_S) -> Dict[str, object]:
    """Wait (bounded, at most 240 s) for the campaign's running job, then report."""
    campaign = find(root, op)
    project = Path(str(campaign["project"]))
    deadline = time.monotonic() + max(0.0, min(float(timeout_s), MAX_WAIT_S))
    for job in _pending(campaign):
        while time.monotonic() < deadline:
            row = jobs.wait(project, job["id"], min(jobs.MAX_WAIT_S, deadline - time.monotonic()), tail=0)
            if row.get("state") != "running":
                break
    out = status(project, str(campaign["slug"]))
    if out["running_jobs"]:
        out["note"] = "still running; call opt-wait again (each wait is bounded)"
    return out


def remeasure(root: Path | str, op: str = "") -> Dict[str, object]:
    """Repeat the baseline after a failed measurement (environment fixed)."""
    campaign = find(root, op)
    project, slug = Path(str(campaign["project"])), str(campaign["slug"])
    with _locked(project, slug):
        campaign = _load(project, slug)
        ingest(campaign)
        if _pending(campaign):
            raise CampaignError("a measurement is still running")
        if campaign.get("best") and campaign["status"] != "measurement-failed":
            raise CampaignError("the baseline exists; use opt-check for candidates")
        if campaign["candidates"] and not campaign["candidates"][-1].get("decision"):
            last = campaign["candidates"][-1]
            last["job"] = _start_measure(campaign, f"candidate-{last['n']}", kind="check")
            campaign["status"] = "measuring-candidate"
        else:
            _start_measure(campaign, "baseline", kind="baseline")
            campaign["status"] = "measuring-baseline"
        _save(campaign)
    return status(project, slug)


def close(root: Path | str, op: str = "", remove_worktree: bool = False) -> Dict[str, object]:
    campaign = find(root, op)
    project, slug = Path(str(campaign["project"])), str(campaign["slug"])
    with _locked(project, slug):
        campaign = _load(project, slug)
        if _pending(campaign):
            raise CampaignError("a measurement is still running")
        campaign["status"] = "closed"
        for tree in (campaign_dir(project, slug) / "base-tree",
                     *( [Path(campaign["worktree"])] if remove_worktree else [])):
            if Path(tree).exists():
                _git(project, "worktree", "remove", "--force", str(tree), check=False)
        _event(campaign, "closed" + (" (worktree removed; branch kept)" if remove_worktree else ""))
        _save(campaign)
    return view(campaign)


def main(argv: Optional[Sequence[str]] = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description="opt campaign job bodies")
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("regress")
    s.add_argument("--campaign", required=True)
    s.add_argument("--scope", default="full", choices=["full", "family", "guard"])
    args = parser.parse_args(argv)
    return regress(args.campaign, args.scope)


if __name__ == "__main__":
    sys.exit(main())
