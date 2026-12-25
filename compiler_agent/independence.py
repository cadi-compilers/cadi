"""Scrub hardware-specific tokens from reusable defect-memory retrieval keys.

The A100 branch permits sourced concrete hardware requirements in workflow
knowledge. This helper remains for generic defect abstractions and imported
cross-project memory, where an unrelated machine's values must not become an
A100 fact. It no longer defines a repository-wide ban on hardware names.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import List

_TOKENS_PATH = Path(__file__).with_name("forbidden_tokens.json")


def _load_tokens() -> List[str]:
    try:
        data = json.loads(_TOKENS_PATH.read_text())
    except (OSError, ValueError):
        return []
    raw = data.get("tokens") if isinstance(data, dict) else data
    seen: List[str] = []
    for token in raw or []:
        text = str(token).strip()
        if text and text not in seen:
            seen.append(text)
    return seen


#: Lower-cased target tokens that must never appear in workflow knowledge.
FORBIDDEN_TOKENS: List[str] = _load_tokens()

_PATTERN = (
    re.compile(
        "|".join(
            r"(?<![a-z0-9])" + re.escape(token) + r"(?![a-z0-9])"
            for token in FORBIDDEN_TOKENS
        ),
        re.IGNORECASE,
    )
    if FORBIDDEN_TOKENS
    else None
)


def find_target_tokens(text: str) -> List[str]:
    """Return every denylisted token occurring in ``text`` (possibly empty)."""
    if not _PATTERN or not text:
        return []
    return [match.group(0) for match in _PATTERN.finditer(text)]


def is_target_free(text: str) -> bool:
    """True when ``text`` names no target value."""
    return not find_target_tokens(text)


def redact_target_tokens(text: str, replacement: str = "<target>") -> str:
    """Replace every denylisted token in ``text``.

    Cross-project memory is written by other projects, against other targets.
    The abstraction keys are validated target-free when a pattern is stored,
    but the prose is free text: a pattern that names its own target would,
    injected here, present one target's vocabulary as if it were this
    project's.  Redacting is fail-closed -- the prior still carries its
    mechanism, just not somebody else's target name.
    """
    if not _PATTERN or not text:
        return text or ""
    return _PATTERN.sub(replacement, text)
