#!/usr/bin/env python3
"""Replay fixed historical failure queries against a workflow implementation.

Run before/after with --implementation pointing to independent source snapshots.
Only query text is supplied to retrieval; source IDs are used solely for scoring.
The output goes to stdout and neither memory base is written.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]


def evaluate(implementation: Path, corpus: Path, cases_path: Path) -> dict:
    sys.path.insert(0, str(implementation))
    from compiler_agent import audit_memory, debug_memory, priors

    cases = json.loads(cases_path.read_text())["cases"]
    audit = audit_memory.load_memory(corpus)["entries"]
    debug = debug_memory.load(corpus)["entries"]
    by_id = {entry["id"]: entry for entry in audit + debug}
    rows = []
    for case in cases:
        if case["kind"] == "audit":
            lines = priors.audit_lines(audit, text=case["query"], limit=5)
            ids = [re.match(r"- (\S+)", line).group(1) for line in lines]
        else:
            entries = debug_memory.retrieve(
                debug_memory.fingerprint(case["query"]), corpus, limit=5)
            ids = [entry["id"] for entry in entries]
        relevant = case["relevant"]
        sources = {key: by_id[key] for key in relevant}
        rank = next((i for i, key in enumerate(ids, 1) if key in relevant), None)
        rows.append({
            **case, "retrieved": ids, "rank": rank,
            "source_sha256": hashlib.sha256(
                json.dumps(sources, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
        })

    def metrics(rows):
        positives = [r for r in rows if r["relevant"]]
        negatives = [r for r in rows if not r["relevant"]]
        return {
            "episodes": len(positives),
            "hit_at_5": sum(r["rank"] is not None for r in positives) / len(positives),
            "mrr_at_5": sum(1 / r["rank"] for r in positives if r["rank"]) / len(positives),
            "negative_queries": len(negatives),
            "negative_queries_with_hits": sum(bool(r["retrieved"]) for r in negatives),
        }

    return {
        "implementation": str(implementation),
        "corpus_sha256": hashlib.sha256(json.dumps(
            audit + debug, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
        "cases_sha256": hashlib.sha256(cases_path.read_bytes()).hexdigest(),
        "audit_entries": len(audit), "debug_entries": len(debug),
        "metrics": {kind: metrics([r for r in rows if r["kind"] == kind])
                    for kind in ("audit", "debug")},
        "results": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--implementation", type=Path, default=ROOT)
    parser.add_argument("--corpus", type=Path, default=ROOT)
    parser.add_argument("--cases", type=Path,
                        default=ROOT / "tests/fixtures/memory_retrieval.json")
    args = parser.parse_args()
    print(json.dumps(evaluate(args.implementation.resolve(), args.corpus.resolve(),
                              args.cases.resolve()), ensure_ascii=False, indent=2))
