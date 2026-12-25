"""Validate failure classifications and case evidence for manager-authored repairs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

CENSUS_FILE = "FAILURE_CENSUS.json"

#: Bucket names that mean "not classified".  Matched case-insensitively,
#: because a census is authored by hand and the same bucket shows up spelled
#: four ways across real runs.
UNCLASSIFIED_BUCKETS = ("unclassified", "unknown", "other", "misc",
                        "uncategorized", "uncategorised")


def _blocker_map(raw: Any, errors: List[str]) -> Dict[str, List[str]]:
    """``operators`` as ``{op: [class, ...]}``; malformed entries are errors."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        errors.append("operators must map each failing operator to the list "
                      "of classes that block it")
        return {}
    out: Dict[str, List[str]] = {}
    for op, chain in raw.items():
        if not isinstance(chain, list) or not chain or not all(
                isinstance(c, str) and c.strip() for c in chain):
            errors.append(f"operators[{op!r}] must be a non-empty list of "
                          "class names, first blocker first")
            continue
        names = [c.strip() for c in chain]
        if len(set(names)) != len(names):
            errors.append(f"operators[{op!r}] names a class twice")
            continue
        out[str(op)] = names
    return out


def validate_census(data: Any) -> Dict[str, object]:
    """Return ``{ok, errors, warnings, classes, total, declared_total}``."""
    errors: List[str] = []
    warnings: List[str] = []
    if not isinstance(data, dict):
        return {"ok": False, "errors": ["census must be a JSON object"],
                "warnings": [], "classes": 0, "total": 0, "declared_total": None}

    revision = data.get("revision")
    if not isinstance(revision, str) or not revision.strip():
        errors.append("census needs the revision it was taken at")

    # The counts have to come from somewhere other than the agent's memory.
    # Every other measured claim in this workflow cites the artifact it was
    # read from and the engine binds that artifact's digest (an optimization
    # metric's `name=true@path`, a parallel-evidence check, the architecture
    # verification record).  The census was the exception: a class batch's
    # acceptance is a count, and the count was typed into the same file the
    # batch cited as proof.  `source` is the run output the classification was
    # computed from; `Engine.record_census` resolves it and binds both digests.
    #
    # What this buys, exactly: the artifact exists, it is the project's own,
    # and neither it nor the census has changed since the binding was taken.
    # It does **not** re-derive the counts -- the workflow cannot read a
    # project's runner output -- which is the same strength the rest of the
    # recorded evidence has, and the reason the bound is still the project's
    # declaration rather than a number the workflow checks.
    source = data.get("source")
    if not isinstance(source, str) or not source.strip():
        errors.append(
            "census needs `source`: the path of the run output the "
            "classification was computed from. A census with no cited artifact "
            "is a count that vouches for itself, and the batch that closes "
            "against it has no evidence but its own report")
    elif str(source).strip().startswith(("/", "~")) or ".." in str(source):
        errors.append(
            f"census source {source!r} must be a path inside the project; "
            "evidence is the project's own artifact")

    declared = data.get("total_failures")
    converged = isinstance(declared, int) and not isinstance(declared, bool) \
        and declared == 0
    classes = data.get("classes")
    if not isinstance(classes, list) or (not classes and not converged):
        # An empty census is meaningful exactly once: the sweep found nothing
        # left to fix.  It has to say so (``total_failures: 0``); an empty
        # list with no total is a census nobody filled in.
        errors.append("census needs a non-empty 'classes' list (or "
                      "total_failures: 0 for a sweep with nothing failing)")
        classes = []

    blockers = _blocker_map(data.get("operators"), errors)
    masked = {name for chain in blockers.values() for name in chain[1:]}
    first_of: Dict[str, int] = {}
    for chain in blockers.values():
        if chain:
            first_of[chain[0]] = first_of.get(chain[0], 0) + 1
    scope = data.get("scope_groups")
    if scope is not None and (
            not isinstance(scope, list)
            or not all(isinstance(g, str) and g.strip() for g in scope)):
        errors.append("scope_groups must be a list of group names: the "
                      "groups this sweep actually ran")

    total = 0
    seen = set()
    for index, item in enumerate(classes):
        where = f"classes[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{where} must be an object")
            continue
        name = item.get("feature_class")
        stage = item.get("first_stage")
        count = item.get("count")
        if not isinstance(name, str) or not name.strip():
            errors.append(f"{where}.feature_class must be a non-empty string")
        elif name.strip() in seen:
            errors.append(f"{where}.feature_class {name!r} is duplicated")
        else:
            seen.add(name.strip())
        if not isinstance(stage, str) or not stage.strip():
            errors.append(f"{where}.first_stage must be a non-empty string")
        # ``family`` names the construct family the class belongs to; classes
        # of one family failing at one stage are batched together.
        family = item.get("family")
        if family is not None and (not isinstance(family, str)
                                   or not family.strip()):
            errors.append(f"{where}.family, when given, must be a non-empty "
                          "string naming the construct family")
        # ``count`` is the number of failing cases whose *first* blocker is
        # this class, so the counts still partition the total.  A class that
        # is only ever masked -- it shows up behind another class in
        # ``operators`` and never first -- legitimately has none.
        named = name.strip() if isinstance(name, str) else ""
        floor = 0 if named in masked and named not in first_of else 1
        if not isinstance(count, int) or isinstance(count, bool) \
                or count < floor:
            errors.append(f"{where}.count must be a positive integer"
                          + (" (0 only for a class that is never an "
                             "operator's first blocker)" if floor else ""))
        else:
            total += count
            if count < first_of.get(named, 0):
                errors.append(
                    f"{where}: {first_of[named]} operator(s) name "
                    f"{named!r} as their first blocker but its count is "
                    f"{count}; every such operator has at least one case in it")

    # The unclassified bucket is where the "one general path per class"
    # discipline quietly stops applying: a class is what a general fix is
    # aimed at, so failures that are in no class are failures nobody is
    # generalising over.  In one real run 102 of 115 core failures and 443 of
    # 1041 corpus failures sat in that bucket while the census reported
    # itself valid.
    #
    # The workflow does not invent the acceptable fraction -- it is a property
    # of the project, like ``reason_if_below`` and ``noise_source``.  What it
    # requires is a **declared** bound and the reason, and then holds the
    # census to the project's own declaration.
    unclassified = sum(
        int(item.get("count") or 0) for item in classes
        if isinstance(item, dict)
        and str(item.get("feature_class") or "").strip().lower()
        in UNCLASSIFIED_BUCKETS)
    if unclassified > 0:
        bound = data.get("unclassified_bound")
        reason = data.get("unclassified_reason")
        if bound is None or not (isinstance(reason, str) and reason.strip()):
            errors.append(
                f"{unclassified} failure(s) are in an unclassified bucket; "
                "declare unclassified_bound (a fraction of the total, or an "
                "absolute count) and unclassified_reason. A failure in no "
                "class is a failure no general fix is aimed at, so the bound "
                "is the project's statement of how much it is willing not to "
                "have generalised -- the workflow does not pick it")
        elif isinstance(bound, bool) or not isinstance(bound, (int, float)) \
                or bound < 0:
            errors.append("unclassified_bound must be a non-negative number: a "
                          "fraction of the total (<= 1) or an absolute count")
        else:
            allowed = (bound * total) if 0 <= bound <= 1 else bound
            if unclassified > allowed:
                errors.append(
                    f"{unclassified} unclassified failure(s) exceed the "
                    f"declared bound of {bound} ({allowed:.0f} of {total}); "
                    "classify them, or state a bound the project actually "
                    "stands behind and why")

    unknown = sorted({name for chain in blockers.values() for name in chain}
                     - seen)
    if unknown:
        errors.append("operators name blocker class(es) the census does not "
                      "declare: " + ", ".join(unknown[:5]))

    if declared is None:
        warnings.append("record total_failures so the census total is checkable")
    elif not isinstance(declared, int) or isinstance(declared, bool) or declared < 0:
        errors.append("total_failures must be a non-negative integer")
    elif declared != total:
        errors.append(
            f"total_failures ({declared}) must equal the class sum ({total}); "
            "the classes must partition every failure")

    return {"ok": not errors, "errors": errors, "warnings": warnings,
            "unclassified": unclassified, "operators": len(blockers),
            "classes": len(classes), "total": total, "declared_total": declared}


def load_census(path: Path | str) -> Dict[str, object]:
    """Validate the census file at ``path``; an unreadable file is invalid."""
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError) as exc:
        return {"ok": False, "errors": [f"cannot read {path}: {exc}"],
                "warnings": [], "classes": 0, "total": 0, "declared_total": None}
    return validate_census(data)
