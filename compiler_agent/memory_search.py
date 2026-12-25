"""Ephemeral FTS5/BM25 indexes over canonical advisory memory snapshots."""

from __future__ import annotations

import re
import sqlite3
from typing import Dict, Sequence, Tuple

_STOP_WORDS = frozenset(
    "a an and are as at be been but by for from has have in is it its of on or "
    "than that the their this to was were when with".split())
_CJK = re.compile(r"[\u3400-\u9fff]+")
_WORDS = re.compile(r"[^\W_]+")


def text(value: object) -> str:
    """Index field values, without treating schema keys or provenance as prose."""
    if isinstance(value, dict):
        return " ".join(text(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return " ".join(text(v) for v in value)
    return str(value or "")


def _terms(value: str) -> list[str]:
    # unicode61 treats an unspaced Chinese sentence as one token. Overlapping
    # bigrams allow same-language substring matches, including two-character
    # terms. This does not translate Chinese queries into English memories.
    value = _CJK.sub(lambda m: " ".join(
        m[0][i:i + 2] for i in range(max(1, len(m[0]) - 1))), value)
    return [word for word in _WORDS.findall(value.lower()) if word not in _STOP_WORDS]


def scores(documents: Sequence[Tuple[str, str]], query: str) -> Dict[int, float]:
    """Positive matches by document index; higher BM25 relevance comes first.

    A fresh in-memory database avoids stale indexes and shared-file locking.
    Queries are quoted literals, never caller-supplied FTS expressions. Keep
    all distinct terms so a failure at the end of a long log remains usable.
    """
    terms = list(dict.fromkeys(_terms(query)))
    if not documents or not terms:
        return {}
    connection = sqlite3.connect(":memory:")
    try:
        connection.execute("CREATE VIRTUAL TABLE memory USING "
                           "fts5(summary, detail, tokenize='porter unicode61')")
        connection.executemany(
            "INSERT INTO memory(summary, detail) VALUES (?, ?)",
            ((" ".join(_terms(summary)), " ".join(_terms(detail)))
             for summary, detail in documents))
        query = " OR ".join(f'"{term}"' for term in terms)
        return {row - 1: -score for row, score in connection.execute(
            "SELECT rowid, bm25(memory, 3, 1) FROM memory WHERE memory MATCH ?",
            (query,))}
    finally:
        connection.close()


def tokens(value: object) -> frozenset:
    """Distinct normalized terms (the same tokenizer the index uses)."""
    return frozenset(_terms(text(value)))


#: Below this many distinct terms a text is too short to call two entries the
#: same pattern ("pattern 1" vs "pattern 2").
MIN_SIMILARITY_TERMS = 6


def similarity(a: object, b: object) -> float:
    """Jaccard overlap of two texts' terms; 0 when either is too short."""
    left, right = tokens(a), tokens(b)
    if min(len(left), len(right)) < MIN_SIMILARITY_TERMS:
        return 0.0
    return len(left & right) / len(left | right)
