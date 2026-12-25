"""Validate agent-selected differential campaigns and report observed contradictions.

The manager chooses scope and budget; workers choose cases without consulting
held-out inputs. Campaigns are optional diagnostics, not input-completion gates.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

ARTIFACT = "FUZZ_CAMPAIGN.json"

#: What the project reports per executed case.
#: ``handled`` — compiled, executed, compared equal against the reference.
#: ``refused`` — rejected at compile time with a located diagnostic; compliant
#:   when the construct is `declared-unsupported`, a **contradiction** when the
#:   coverage matrix calls it implemented.
#: ``mismatch`` — compiled and produced a different result from the reference.
#:   This is a defect and is work, never a stop condition.
#: ``generator-defect`` — the project's generator could not produce a valid
#:   case for the row.  Honest, and it means the row carries no evidence.
OUTCOMES = ("handled", "refused", "mismatch", "generator-defect")

#: Rows whose outcome says nothing about the compiler.
_NO_EVIDENCE = ("generator-defect",)

def load(root: Path | str, name: str = ARTIFACT) -> Optional[Dict[str, Any]]:
    path = Path(root) / name
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def validate_campaign(data: Optional[Dict[str, Any]]) -> List[str]:
    if not isinstance(data, dict):
        return [f"{ARTIFACT} must be a JSON object"]
    errors: List[str] = []
    if not str(data.get("generator") or "").strip():
        errors.append(
            "generator must name the project's command that materialised the "
            "selected cases; a campaign with no generator cannot be "
            "re-run and its result cannot be attributed")
    if not str(data.get("reference") or "").strip():
        errors.append(
            "reference must name what each case was compared against (the "
            "corpus's own reference device or report); a differential campaign "
            "with no reference compared nothing")
    results = data.get("results")
    if not isinstance(results, list) or not results:
        return errors + [f"{ARTIFACT} needs a non-empty 'results' list"]
    seen = set()
    for index, row in enumerate(results):
        where = f"results[{index}]"
        if not isinstance(row, dict):
            errors.append(f"{where} must be an object")
            continue
        ident = str(row.get("id") or "").strip()
        if not ident:
            errors.append(f"{where}.id must identify the executed case")
        elif ident in seen:
            errors.append(f"{where}.id {ident!r} appears twice")
        else:
            seen.add(ident)
        if not str(row.get("item") or "").strip():
            errors.append(f"{where}.item must name the declared construct")
        outcome = str(row.get("outcome") or "").strip()
        if outcome not in OUTCOMES:
            errors.append(f"{where}.outcome must be one of {list(OUTCOMES)}")
        if outcome == "refused" and not str(row.get("diagnostic") or "").strip():
            errors.append(
                f"{where} is refused but records no diagnostic; a refusal is "
                "only compliant when it is **located and specific** -- record "
                "the diagnostic text so a silent rejection cannot pass as one")
        if outcome == "mismatch" and not str(row.get("observed") or "").strip():
            errors.append(f"{where} is a mismatch but records nothing observed")
    return errors


def evaluate(root: Path | str, workload: Dict[str, Any],
             coverage: Optional[Dict[str, Any]] = None,
             campaign: Optional[Dict[str, Any]] = None,
             revision: str = "") -> Dict[str, Any]:
    """Check a recorded campaign against the coverage matrix it cross-checks.

    Returns ``{declared, ok, errors, advisory, summary}``.  ``declared`` is
    False when the project recorded no ``api_spec``: there is nothing to
    enumerate and nothing is checked.
    """
    from . import coverage as coverage_mod
    items = coverage_mod.declared_items(workload)
    if not items:
        return {"declared": False, "ok": True, "errors": [], "advisory": [],
                "summary": {}}
    coverage = coverage if coverage is not None else coverage_mod.load(root)
    campaign = campaign if campaign is not None else load(root)
    if campaign is None:
        return {
            "declared": True, "ok": True, "errors": [],
            "advisory": [f"no {ARTIFACT}: the manager may delegate a bounded campaign "
                         "if additional evidence is useful; case selection belongs to the worker"],
            "summary": {"declared": len(items)}}
    shape = validate_campaign(campaign)
    if shape:
        return {"declared": True, "ok": False, "errors": shape, "advisory": [],
                "summary": {"declared": len(items)}}

    errors: List[str] = []
    advisory: List[str] = []
    recorded_revision = str(campaign.get("revision") or "")
    if revision and recorded_revision and recorded_revision != revision:
        advisory.append(
            f"the campaign was recorded at {recorded_revision[:12]}, not at the "
            f"current {revision[:12]}; re-run it to keep the signal current")

    status_by_item = {}
    for row in ((coverage or {}).get("rows") or []):
        if isinstance(row, dict) and str(row.get("item") or "").strip():
            status_by_item[str(row["item"]).strip()] = \
                str(row.get("status") or "").strip()

    counts = {outcome: 0 for outcome in OUTCOMES}
    contradictions: List[str] = []
    mismatches: List[str] = []
    for row in campaign["results"]:
        if not isinstance(row, dict):
            continue
        outcome = str(row.get("outcome") or "").strip()
        counts[outcome] = counts.get(outcome, 0) + 1
        item = str(row.get("item") or "").strip()
        declared = status_by_item.get(item, "")
        ident = str(row.get("id") or "?")
        if outcome == "mismatch":
            # A wrong answer is a defect and defects are work, not findings to
            # record and move past.
            mismatches.append(
                f"{ident} ({item}) mis-compiled: {row.get('observed')}")
        elif outcome == "refused" and declared == coverage_mod.STATUS_IMPLEMENTED:
            # The cross-check: a recorded artifact says implemented and the
            # observed behaviour says refused.  One of the two is false.
            contradictions.append(
                f"{ident} ({item}) is recorded {coverage_mod.STATUS_IMPLEMENTED} "
                f"but the campaign observed a refusal: {row.get('diagnostic')}")
        elif outcome == "handled" and declared == coverage_mod.STATUS_UNSUPPORTED:
            contradictions.append(
                f"{ident} ({item}) is recorded "
                f"{coverage_mod.STATUS_UNSUPPORTED} but the campaign compiled "
                "and ran it; a construct the project declared unsupported must "
                "be refused, not silently accepted")
    if contradictions:
        errors.append(
            "the campaign contradicts FRONTEND_COVERAGE.json: "
            + "; ".join(contradictions[:3])
            + (f" (+{len(contradictions) - 3} more)"
               if len(contradictions) > 3 else "")
            + ". One of the two is false -- correct the matrix or fix the "
              "construct; a coverage claim the project's own campaign refutes "
              "is worse than no claim")
    if mismatches:
        errors.append(
            "the campaign observed a wrong result: " + "; ".join(mismatches[:3])
            + (f" (+{len(mismatches) - 3} more)" if len(mismatches) > 3 else "")
            + ". A mismatch on a declared construct is a defect and is work: "
              "drive it to a fix, or narrow the declared support set and refuse "
              "the construct loudly")
    blind = counts.get("generator-defect", 0)
    if blind:
        advisory.append(
            f"{blind} row(s) carry no evidence (generator-defect): the "
            "generator could not materialise them, so nothing was learned "
            "about those points")
    return {
        "declared": True, "ok": not errors, "errors": errors,
        "advisory": advisory,
        "summary": {"declared": len(items), "results": len(campaign["results"]),
                    **counts},
    }


def write_campaign(root: Path | str, data: Dict[str, Any]) -> Dict[str, Any]:
    errors = validate_campaign(data)
    if errors:
        raise ValueError(f"invalid {ARTIFACT}: " + "; ".join(errors))
    (Path(root) / ARTIFACT).write_text(json.dumps(data, indent=2, default=str) + "\n")
    return data
