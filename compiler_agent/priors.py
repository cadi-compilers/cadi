"""Cross-project defect priors, delivered to the people who write the code.

The workflow accumulates two cross-project memories: ``audit-memory`` (
abstracted defect patterns with a symptom class, an intervention and an
outcome) and ``debug-memory`` (debugging fingerprints indexed by pipeline
stage and interface class).  Both were already written, ranked and scrubbed --
and both were read by exactly one consumer each: ``audit_memory`` by the audit
agent, ``debug_memory`` by the debug agent.

So the knowledge of how compilers in this workflow actually break was
unavailable to the planner that decides the structure and to the worker that
writes the code, which is where it would have changed the outcome.  This
module is the delivery path, with three rules it never bends:

* a prior is **advisory**.  It is a hypothesis to check first, never a
  conclusion, and never a reason to change a task's contract -- the preamble
  says so in the request itself, because a worker given a confident-sounding
  defect report will otherwise treat it as a finding about *this* code.
* a prior arrives with its ``outcome``.  A pattern nobody has confirmed reads
  very differently from one a verified fix drew on, and a legacy entry with no
  recorded outcome is shown as ``candidate`` rather than silently promoted.
* a prior is scrubbed twice: through ``debug_memory.sanitize`` (paths,
  commands, module names, register-like and address-like tokens) and then
  through target-token redaction, because the prose was written against
  somebody else's target.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from . import audit_memory, memory_search, debug_memory
from .independence import redact_target_tokens

HEADING = "## Defect priors from other projects (advisory)"

#: Said before the first prior, every time.  A prior that reads as a finding
#: is worse than no prior: it invites rewriting a contract to match somebody
#: else's bug.
PREAMBLE = (
    "These are priors from other projects: a hypothesis to check first, never "
    "a conclusion and never a reason to change this task's contract. Each "
    "carries its outcome -- `verified` means a fix in some project drew on it, "
    "`candidate` means nobody has confirmed it, `rejected` means it was tried "
    "and did not hold, and `superseded` means replaced by a later pattern. "
    "Look up AM IDs in audit-memory/memory.json and DM IDs "
    "in debug-memory/memory.json under the workflow checkout "
    "(COMPILER_WORKFLOW_HOME); inspect applicability and source/evidence "
    "before adopting a pattern. List the IDs you actually applied in your "
    "report's `used_memory`; an accepted report verifies them."
)

#: Bounded on purpose.  Ranking already puts the most relevant first, so the
#: cut costs the least relevant pattern; an unbounded prior section would
#: crowd out the task contract, which is not advisory.
PLANNING_LIMIT = 12
CODING_AUDIT_LIMIT = 6
CODING_DEBUG_LIMIT = 6

#: One prior line stays short: it is a pointer to a hypothesis, not the
#: hypothesis's write-up.
SYMPTOM_CHARS = 200
INTERVENTION_CHARS = 240


#: A *path*, not prose with a slash in it.  ``debug_memory.sanitize`` treats
#: every ``a/b`` as a path, which is fine for the short fingerprints it was
#: written for and destructive here: these patterns are prose, and
#: "scalar/tensor/pointer state" or "SSA/state-flow" would be redacted to
#: nothing, leaving a prior that says only "<path>".  A path is recognised by
#: being rooted (``/``, ``./``, ``~/``) or by a segment carrying a file
#: extension -- which is what actually leaks another project's layout.
_PATH_RE = re.compile(
    r"(?<![\w])(?:[/~]|\./)[\w.-]+(?:/[\w.-]+)*"
    r"|(?<![\w])[\w.-]+(?:/[\w.-]+)*/[\w-]+\.[A-Za-z]{1,4}(?![\w])")


def _scrub(text: str, limit: int) -> str:
    """Strip another project's specifics, keep its mechanism.

    Code spans, module file names, register-like and address-like tokens are
    removed exactly as the debug hand-off removes them; paths are matched more
    narrowly (see ``_PATH_RE``); and finally any target token the prose names
    is redacted, because the pattern was written against another target and
    must not arrive here looking like this project's vocabulary.
    """
    out = debug_memory._CODE_SPAN.sub("<code>", str(text or ""))
    out = _PATH_RE.sub("<path>", out)
    out = debug_memory._MODULE_RE.sub("<module>", out)
    out = debug_memory._REGISTER_RE.sub("<register>", out)
    out = debug_memory._HEX_RE.sub("<address>", out)
    out = redact_target_tokens(out)
    return " ".join(out.split())[:limit]


def _clean(text: object, limit: int) -> str:
    return _scrub(str(text or ""), limit)


def _outcome(entry: Dict[str, object]) -> str:
    """A legacy entry with no recorded outcome is a candidate, not a verdict."""
    value = str(entry.get("outcome") or "").strip().lower()
    return value if value in audit_memory.OUTCOMES else "candidate"


#: Near-duplicate lines are dropped from one prior block.
NEAR_DUPLICATE = 0.6


def _distinct(items, signature, limit: int):
    """Keep ranked order, skipping an item too similar to one already kept."""
    kept, seen = [], []
    if limit <= 0:
        return kept
    for item in items:
        sig = signature(item)
        if any(memory_search.similarity(sig, other) >= NEAR_DUPLICATE for other in seen):
            continue
        kept.append(item)
        seen.append(sig)
        if len(kept) >= limit:
            break
    return kept


def audit_lines(entries: Sequence[Dict[str, object]],
                *, text: str = "", limit: int = PLANNING_LIMIT,
                scopes: Optional[Sequence[str]] = None) -> List[str]:
    """The top ``limit`` audit patterns for ``text``, as compact lines.

    ``scopes`` (see ``audit_memory.entry_scope``) keeps workflow-operations and
    performance lessons out of a coding worker's priors.
    """
    if scopes is not None:
        entries = [e for e in entries if audit_memory.entry_scope(e) in scopes]
    ranked = audit_memory.rank_entries(entries, text=text, matches_only=bool(text.strip()))
    ranked = _distinct(ranked, lambda e: f"{e.get('symptom_class', '')} {e.get('intervention', '')}",
                       max(0, limit))
    lines: List[str] = []
    for entry in ranked:
        symptom = _clean(entry.get("symptom_class"), SYMPTOM_CHARS)
        intervention = _clean(entry.get("intervention"), INTERVENTION_CHARS)
        if not symptom and not intervention:
            continue
        severity = str(entry.get("severity") or "unrated").strip() or "unrated"
        abstraction = entry.get("abstraction") or {}
        scope = _clean(" / ".join(str(abstraction.get(k, "")) for k in
                                 ("stage", "interface_class") if abstraction.get(k)), 75) \
            if isinstance(abstraction, dict) else ""
        where = f" ({scope})" if scope else ""
        lines.append(
            f"- {entry.get('id', 'AM?')} [{severity}/{_outcome(entry)}]"
            f"{where} {symptom} → {intervention}")
    return lines


def debug_lines(patterns: Sequence[Dict[str, object]],
                *, limit: int = CODING_DEBUG_LIMIT) -> List[str]:
    """Debugging fingerprints as compact lines, root cause then fix."""
    lines: List[str] = []
    patterns = _distinct(list(patterns), lambda e: f"{e.get('root_cause', '')} {e.get('fix', '')}",
                         max(0, limit))
    for entry in patterns:
        cause = _clean(entry.get("root_cause"), SYMPTOM_CHARS)
        fix = _clean(entry.get("fix"), INTERVENTION_CHARS)
        if not cause and not fix:
            continue
        abstraction = entry.get("abstraction")
        scope = _clean(" / ".join(str(abstraction.get(k, "")) for k in
                                 ("stage", "interface_class") if abstraction.get(k)), 75) \
            if isinstance(abstraction, dict) else ""
        where = f" ({scope})" if scope else ""
        lines.append(
            f"- {entry.get('id', 'DM?')} [{_outcome(entry)}]{where} "
            f"{cause} → {fix}")
    return lines


def render_priors(*, text: str = "", stage: str = "",
                  audit_limit: int = PLANNING_LIMIT,
                  debug_limit: int = 0,
                  base: Optional[Path | str] = None) -> str:
    """The prior block, or ``""`` when there is nothing to say.

    An absent or unreadable memory base is not an error: the priors are
    advisory, so a workflow home without them runs with none.
    """
    sections: List[str] = []
    if audit_limit > 0:
        try:
            entries = audit_memory.load_memory(base)["entries"]
        except Exception:                           # noqa: BLE001
            entries = []
        lines = audit_lines(entries, text=text, limit=audit_limit)
        if lines:
            sections.append("### Defect patterns\n\n" + "\n".join(lines))
    if debug_limit > 0:
        try:
            query = debug_memory.fingerprint(text, stage)
            patterns = debug_memory.retrieve(query, base, limit=debug_limit)
        except Exception:                           # noqa: BLE001
            patterns = []
        lines = debug_lines(patterns, limit=debug_limit)
        if lines:
            sections.append("### Debugging fingerprints\n\n" + "\n".join(lines))
    if not sections:
        return ""
    return "\n\n".join([HEADING, PREAMBLE, *sections])
