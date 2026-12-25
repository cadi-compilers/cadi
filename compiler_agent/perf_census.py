"""Validate performance observations and compute bounds and efficiencies.

The manager and optimization agent choose work from this evidence."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

CENSUS_FILE = "PERF_CENSUS.json"

#: Where a measured kernel came from. Probe kernels are project-defined;
#: held-out rows belong only to held-out observations, not development censuses.
SOURCES = ("bench", "probe", "corpus")
HELDOUT_SOURCE = "heldout"

#: A kernel is *behind* when its computed efficiency is below this fraction of
#: its own bound, or when its emitted code violates a declared code property.
#: A default, not a law: a census may declare ``target_efficiency``, and a
#: looser one must cite the facts behind it (``target_efficiency_source``).
TARGET_EFFICIENCY = 0.7


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) \
        and math.isfinite(float(value))


def _names(value: Any) -> List[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return [str(x).strip() for x in value if isinstance(x, str) and x.strip()]


def target_efficiency(data: Mapping[str, Any]) -> Dict[str, object]:
    """The effective target: the census's declared value or the default."""
    value = data.get("target_efficiency") if isinstance(data, Mapping) else None
    ratio = TARGET_EFFICIENCY
    if _number(value) and 0 < float(value) <= 1:
        ratio = float(value)
    return {"ratio": ratio, "default": TARGET_EFFICIENCY,
            "loosened": ratio < TARGET_EFFICIENCY}


def kernel_bound(work: Mapping[str, Any], anchors: Mapping[str, Any]
                 ) -> Tuple[Optional[float], str, List[str]]:
    """``(bound_s, binding_resource, errors)`` for one kernel's work."""
    errors: List[str] = []
    best: Optional[float] = None
    binding = ""
    for resource, amount in sorted(work.items()):
        anchor = anchors.get(resource)
        if not isinstance(anchor, Mapping):
            errors.append(f"resource {resource!r} has no anchor: a bound needs "
                          "the device's measured rate for it")
            continue
        rate = anchor.get("rate")
        if not _number(amount) or float(amount) < 0:
            errors.append(f"work[{resource!r}] must be a non-negative number")
            continue
        if not _number(rate) or float(rate) <= 0:
            continue  # reported once, by the anchor validation
        seconds = float(amount) / float(rate)
        if best is None or seconds > best:
            best, binding = seconds, resource
    return best, binding, errors


def efficiencies(data: Mapping[str, Any]) -> List[Dict[str, object]]:
    """Every kernel with the engine's bound and efficiency, or its errors.

    The census's own ``efficiency`` field, if it has one, is never read.
    """
    anchors = data.get("anchors") if isinstance(data.get("anchors"), Mapping) else {}
    out: List[Dict[str, object]] = []
    for index, row in enumerate(data.get("kernels") or []):
        if not isinstance(row, Mapping):
            out.append({"index": index, "errors": ["must be an object"]})
            continue
        work = row.get("work") if isinstance(row.get("work"), Mapping) else {}
        bound, binding, errors = kernel_bound(work, anchors)
        measured = row.get("measured_s")
        efficiency = None
        if not work:
            errors.append("work is empty: name the resources the kernel uses")
        if not _number(measured) or float(measured) <= 0:
            errors.append("measured_s must be a positive number of seconds")
        elif bound is not None:
            efficiency = min(bound / float(measured), 1.0)
        out.append({
            "index": index, "id": str(row.get("id") or "").strip(),
            "source": str(row.get("source") or "").strip(),
            "structures": _names(row.get("structures")),
            "violations": _names(row.get("violations")),
            "bound_s": bound, "binding": binding,
            "measured_s": measured if _number(measured) else None,
            "efficiency": efficiency, "errors": errors})
    return out


def validate_census(data: Any, *, properties: Optional[Sequence[str]] = None,
                    facts: Optional[Sequence[str]] = None,
                    sources: Sequence[str] = SOURCES) -> Dict[str, object]:
    """Return ``{ok, errors, warnings, kernels, behind, gap_mass, median}``.

    ``properties`` are the code properties the contract declares; a violation
    naming anything else is an error (the census cannot vouch for a rule the
    contract never stated).  ``facts`` are the recorded fact ids; an anchor
    citing none of them is a rate nobody measured.  Either is skipped when
    ``None``.
    """
    errors: List[str] = []
    warnings: List[str] = []
    blank = {"ok": False, "errors": errors, "warnings": warnings, "kernels": 0,
             "behind": 0, "gap_mass": 0.0, "median_efficiency": None}
    if not isinstance(data, dict):
        errors.append("the performance census must be a JSON object")
        return blank
    revision = data.get("revision")
    if not isinstance(revision, str) or not revision.strip():
        errors.append("the census needs the revision it was taken at")
    source = data.get("source")
    if not isinstance(source, str) or not source.strip():
        errors.append(
            "the census needs `source`: the run output its numbers were read "
            "from, so the engine can bind its digest -- a census that cites "
            "nothing is a set of times that vouch for themselves")
    elif source.strip().startswith(("/", "~")) or ".." in source:
        errors.append(f"census source {source!r} must be a path inside the "
                      "project")

    anchors = data.get("anchors")
    if not isinstance(anchors, dict) or not anchors:
        errors.append("anchors must map each resource to {rate, fact}: the "
                      "device's measured rate is what turns work into a bound")
        anchors = {}
    known_facts = set(facts) if facts is not None else None
    for name, anchor in anchors.items():
        where = f"anchors[{name!r}]"
        if not isinstance(anchor, dict):
            errors.append(f"{where} must be an object {{rate, fact}}")
            continue
        if not _number(anchor.get("rate")) or float(anchor["rate"]) <= 0:
            errors.append(f"{where}.rate must be a positive number (amount "
                          "per second)")
        fact = str(anchor.get("fact") or "").strip()
        if not fact:
            errors.append(f"{where}.fact must cite the recorded fact the rate "
                          "was measured as")
        elif known_facts is not None and fact not in known_facts:
            errors.append(f"{where}.fact {fact!r} is not a recorded fact")

    target = target_efficiency(data)
    if target["loosened"] and not str(
            data.get("target_efficiency_source") or "").strip():
        errors.append(
            f"target_efficiency {target['ratio']} is looser than the default "
            f"{target['default']}; cite the recorded facts that justify it in "
            "target_efficiency_source")

    rows = data.get("kernels")
    if not isinstance(rows, list) or not rows:
        errors.append("kernels must be a non-empty list of measured kernels")
        rows = []
    declared = set(properties) if properties is not None else None
    seen: Set[str] = set()
    computed = efficiencies(data)
    for row, result in zip(rows, computed):
        where = f"kernels[{result['index']}]"
        for message in result["errors"]:
            errors.append(f"{where}: {message}")
        if not isinstance(row, dict):
            continue
        name = str(result.get("id") or "")
        if not name:
            errors.append(f"{where}.id must name the kernel")
        elif name in seen:
            errors.append(f"{where}.id {name!r} appears twice")
        seen.add(name)
        if result["source"] not in sources:
            errors.append(f"{where}.source must be one of {list(sources)}")
        if not result["structures"]:
            errors.append(
                f"{where}.structures is empty: name the structures the kernel "
                "contains, because the census orders work by structure and a "
                "kernel in none is a kernel no general fix is aimed at")
        if declared is not None:
            unknown = [v for v in result["violations"] if v not in declared]
            if unknown:
                errors.append(f"{where}.violations name undeclared code "
                              f"properties {unknown}; declare them in the "
                              "contract's code_properties first")
        if "efficiency" in row:
            warnings.append(f"{where}.efficiency is ignored: the engine "
                            "computes it from work, anchors and measured_s")

    summary = summarise(data) if not errors else {
        "behind": 0, "gap_mass": 0.0, "median_efficiency": None}
    by_source = {}
    for result in computed:
        by_source[result["source"]] = by_source.get(result["source"], 0) + 1
    return {"ok": not errors, "errors": errors, "warnings": warnings,
            "kernels": len(rows), "by_source": by_source,
            "target_efficiency": target["ratio"], **summary}


def _gap(efficiency: Optional[float], target: float) -> float:
    if efficiency is None or efficiency <= 0:
        return 0.0
    return max(0.0, math.log(target / efficiency))


def _median(values: Sequence[float]) -> Optional[float]:
    ordered = sorted(values)
    if not ordered:
        return None
    mid = len(ordered) // 2
    return ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2


def summarise(data: Mapping[str, Any]) -> Dict[str, object]:
    """Behind count, total gap mass and the median efficiency of a census."""
    target = float(target_efficiency(data)["ratio"])
    rows = [r for r in efficiencies(data) if not r["errors"]]
    behind = [r for r in rows if r["violations"]
              or (r["efficiency"] is not None and r["efficiency"] < target)]
    return {"behind": len(behind),
            "gap_mass": round(sum(_gap(r["efficiency"], target) for r in rows), 6),
            "median_efficiency": _median([float(r["efficiency"]) for r in rows
                                          if r["efficiency"] is not None])}


def load(path: Path | str) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None
