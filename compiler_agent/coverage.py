"""Spec-driven frontend coverage: counted against the specification, not the corpus.

Every coverage number this workflow ever computed was about the **corpus**: how
many of the cases in `ops/` compile and compare.  A compiler that passes every
corpus case is therefore indistinguishable from a general one, and one real run
ended with 4,424 of 4,426 corpus cases green and no evidence of any kind about
a construct the corpus did not happen to use.

That run did author a coverage matrix of its own.  It listed 51 constructs and,
per row, ``{construct, corpus_calls, status}`` -- **no parameters at all**,
while the source language's specification gives one of its load-family calls
six keyword parameters.  A construct marked covered because the corpus calls it
with its defaults is a construct that works for the corpus and refuses the next
caller, and nothing in the matrix could tell the two apart.

So coverage here is counted against the **declared** surface
(``workload["api_spec"]``, recorded by the analysis task from the
specification) **including each construct's parameter surface**.  A construct
may be:

* ``implemented`` -- with evidence, with its covered parameters named, and
  with the **IR construct** that carries it.  The last one is the question the
  matrix could not answer: a construct may be implemented by a code path keyed
  on its own name, and then the row is true about that construct and says
  nothing about the next one.  Naming the IR construct makes the row state
  *where* the support lives, so two constructs that share a language feature
  visibly share one carrier, and a per-construct carrier is visible as such;
* ``declared-unsupported`` -- outside the declared support set, and then the
  refusal must be **loud**: a witness command proving the compiler rejects it
  with a diagnostic that carries a source location, rather than silently
  mis-compiling it.  Declaring something unsupported is a legitimate answer;
  declaring it unsupported and then silently accepting it is the defect this
  rules out.
* ``unimplemented`` -- not done yet.  Honest, and it fails the gate.

Nothing here is a default: a project that records no ``api_spec`` is checked
exactly as before.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

ARTIFACT = "FRONTEND_COVERAGE.json"

STATUS_IMPLEMENTED = "implemented"
STATUS_UNSUPPORTED = "declared-unsupported"
STATUS_UNIMPLEMENTED = "unimplemented"
STATUSES = (STATUS_IMPLEMENTED, STATUS_UNSUPPORTED, STATUS_UNIMPLEMENTED)


def load(root: Path | str) -> Optional[Dict[str, Any]]:
    path = Path(root) / ARTIFACT
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def declared_items(workload: Dict[str, Any]) -> List[Dict[str, Any]]:
    spec = (workload or {}).get("api_spec")
    if not isinstance(spec, dict):
        return []
    return [item for item in (spec.get("items") or []) if isinstance(item, dict)]


def validate(data: Optional[Dict[str, Any]]) -> List[str]:
    """Shape errors in the coverage artifact (empty means well-formed)."""
    if not isinstance(data, dict):
        return [f"{ARTIFACT} must be a JSON object"]
    errors: List[str] = []
    rows = data.get("rows")
    if not isinstance(rows, list) or not rows:
        return [f"{ARTIFACT} needs a non-empty 'rows' list"]
    seen = set()
    for index, row in enumerate(rows):
        where = f"rows[{index}]"
        if not isinstance(row, dict):
            errors.append(f"{where} must be an object")
            continue
        item = str(row.get("item") or "").strip()
        if not item:
            errors.append(f"{where}.item must name a declared construct")
        elif item in seen:
            errors.append(f"{where}.item {item!r} appears twice")
        else:
            seen.add(item)
        status = str(row.get("status") or "").strip()
        if status not in STATUSES:
            errors.append(f"{where}.status must be one of {list(STATUSES)}")
        covered = row.get("parameters_covered")
        if covered is not None and not isinstance(covered, list):
            errors.append(f"{where}.parameters_covered must be a list of "
                          "parameter names")
        if status == STATUS_IMPLEMENTED and not str(row.get("evidence") or "").strip():
            errors.append(f"{where} is {STATUS_IMPLEMENTED} but cites no "
                          "evidence; name the test that exercises it")
        # Symmetric to ``refusal_witness`` below: the status that makes a
        # claim must say what backs the claim.  For ``implemented`` that is
        # the IR construct the support lives in -- the one thing that
        # distinguishes "this construct is carried by a representation" from
        # "this construct has a branch with its name on it".
        if status == STATUS_IMPLEMENTED and not str(row.get("ir_construct") or "").strip():
            errors.append(
                f"{where} is {STATUS_IMPLEMENTED} but names no ir_construct; "
                "name the IR construct (a type, an attribute, an opcode "
                "family) that carries it, so the row says where the support "
                "lives instead of only that it exists -- constructs sharing a "
                "language feature must name one carrier, and a carrier that "
                "exists once per construct is a dispatcher")
        if status == STATUS_UNSUPPORTED and not str(row.get("refusal_witness") or "").strip():
            errors.append(
                f"{where} is {STATUS_UNSUPPORTED} but declares no "
                "refusal_witness; add a command that must FAIL, proving the "
                "compiler refuses the construct with a located diagnostic "
                "instead of mis-compiling it silently")
    return errors


def evaluate(root: Path | str, workload: Dict[str, Any],
             data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Compare the recorded matrix against the declared specification surface.

    Returns ``{"declared": bool, "ok": bool, "errors": [...], "summary": {...}}``.
    ``declared`` is False when the project recorded no ``api_spec``, and then
    nothing is checked.
    """
    items = declared_items(workload)
    if not items:
        return {"declared": False, "ok": True, "errors": [], "summary": {}}
    data = data if data is not None else load(root)
    if data is None:
        return {"declared": False if not items else True, "ok": False,
                "errors": [f"the specification declares {len(items)} construct(s) "
                           f"but there is no {ARTIFACT}; record one row per "
                           "declared construct, with the parameters it covers"],
                "summary": {"declared": len(items)}}
    shape = validate(data)
    if shape:
        return {"declared": True, "ok": False, "errors": shape,
                "summary": {"declared": len(items)}}
    rows = {str(row.get("item")).strip(): row for row in data["rows"]}
    errors: List[str] = []
    carriers: Dict[str, List[str]] = {}
    implemented = unsupported = 0
    for item in items:
        name = str(item.get("name") or "").strip()
        parameters = [str(p) for p in (item.get("parameters") or [])]
        row = rows.get(name)
        if row is None:
            errors.append(
                f"declared construct {name!r} has no coverage row; a construct "
                "the specification declares and the matrix omits is a construct "
                "nobody decided about")
            continue
        status = str(row.get("status") or "").strip()
        if status == STATUS_UNIMPLEMENTED:
            errors.append(
                f"{name!r} is {STATUS_UNIMPLEMENTED}; implement it, or declare "
                "it unsupported with a witness that proves the refusal is loud")
            continue
        if status == STATUS_UNSUPPORTED:
            unsupported += 1
            continue
        implemented += 1
        carrier = str(row.get("ir_construct") or "").strip()
        if carrier:
            carriers.setdefault(carrier, []).append(name)
        covered = {str(p).strip() for p in (row.get("parameters_covered") or [])}
        # The parameter surface is the half the self-authored matrix left out,
        # and it is where "passes the corpus" and "handles the construct"
        # actually diverge: the corpus calls with defaults.
        missing = [p for p in parameters if p not in covered]
        if missing:
            errors.append(
                f"{name!r} is {STATUS_IMPLEMENTED} but its parameters "
                f"{missing} are not covered; the corpus calls it with its "
                "defaults, so an uncovered parameter is a refusal waiting for "
                "the next caller (cover it, or declare the parameter "
                "unsupported in its own row)")
    extra = sorted(set(rows) - {str(i.get("name") or "").strip() for i in items})
    if extra:
        errors.append(
            f"coverage rows name constructs the specification does not declare: "
            f"{extra[:4]}; the matrix is counted against the specification, not "
            "against itself")
    return {
        "declared": True, "ok": not errors, "errors": errors,
        "summary": {"declared": len(items), "implemented": implemented,
                    "declared_unsupported": unsupported,
                    "parameters": sum(len(i.get("parameters") or []) for i in items),
                    # How many distinct IR constructs carry the implemented
                    # rows.  Computed, never judged: one carrier per construct
                    # is the shape of a dispatcher, and the same number is the
                    # honest answer for a language whose constructs genuinely
                    # do not share a feature.  The reviewer decides which.
                    "ir_constructs": len(carriers),
                    "constructs_per_ir_construct": (
                        round(implemented / len(carriers), 2) if carriers else 0)},
    }


def write(root: Path | str, rows: Sequence[Dict[str, Any]], *,
          source: str = "", version: str = "") -> Dict[str, Any]:
    """Validate and write the coverage matrix; raise on a malformed shape."""
    data: Dict[str, Any] = {"schema_version": 1, "rows": [dict(r) for r in rows]}
    if source:
        data["source"] = str(source)
    if version:
        data["version"] = str(version)
    errors = validate(data)
    if errors:
        raise ValueError(f"invalid {ARTIFACT}: " + "; ".join(errors))
    (Path(root) / ARTIFACT).write_text(json.dumps(data, indent=2) + "\n")
    return data
