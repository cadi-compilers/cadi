"""Parallel profile collection on explicitly selected A100 core sets.

Use --cores only after target-side identification and enablement. This helper
runs on the target; collection throughput is not generated-code parallelism.
Do not co-run latency measurements unless their interference is intentional.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Sequence


def _parse_cases(path: str | None, inline: str | None) -> list[str]:
    if path:
        return [line.strip() for line in Path(path).read_text().splitlines() if line.strip()]
    if inline:
        return [item.strip() for item in inline.split(",") if item.strip()]
    raise SystemExit("provide --cases FILE or --cases-list a,b,c")


def _shard_round_robin(cases: Sequence[str], shards: int) -> list[list[str]]:
    return [list(cases[index::shards]) for index in range(shards)]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cases", help="file with one case id per line")
    parser.add_argument("--cases-list", help="comma-joined case ids")
    parser.add_argument("--cores", nargs="+", required=True,
                        help="verified A100 core sets, one collection child per set")
    parser.add_argument("--cmd", required=True,
                        help="collection command template; placeholders {cases} {shard} "
                             "{out_dir} {cores}")
    parser.add_argument("--out-dir", required=True,
                        help="directory the children write into (created; also receives "
                             "shard logs and SHARD_RESULT.json)")
    args = parser.parse_args(argv)

    cases = _parse_cases(args.cases, args.cases_list)
    if not cases:
        raise SystemExit("no cases to shard")
    devices = list(args.cores)
    shards = _shard_round_robin(cases, len(devices))
    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    children = []
    for index, (device, subset) in enumerate(zip(devices, shards)):
        if not subset:
            continue
        rendered = (args.cmd
                    .replace("{cases}", ",".join(subset))
                    .replace("{shard}", str(index))
                    .replace("{out_dir}", str(out_dir))
                    .replace("{cores}", device))
        env = dict(os.environ)
        argv_child = ["taskset", "-c", device, "/bin/sh", "-c", rendered]
        log = open(out_dir / f"shard{index}.log", "w")
        children.append({
            "index": index, "device": device, "cases": subset,
            "proc": subprocess.Popen(argv_child, env=env, stdout=log,
                                     stderr=subprocess.STDOUT, close_fds=True),
        })

    results, failed = [], 0
    for child in children:
        started = time.time()
        rc = child["proc"].wait()
        results.append({
            "shard": child["index"],
            "device": child["device"],
            "cases": child["cases"],
            "case_count": len(child["cases"]),
            "exit_code": rc,
            "seconds": round(time.time() - started, 1),
        })
        failed += 1 if rc != 0 else 0

    summary = {
        "mode": "cores",
        "devices": devices,
        "total_cases": len(cases),
        "shards": results,
        "failed_shards": failed,
    }
    (out_dir / "SHARD_RESULT.json").write_text(json.dumps(summary, indent=1))
    print(f"sharded campaign: {len(cases)} cases over {len(children)} "
          f"core-sets -> {out_dir} "
          f"({failed} failed shard(s))")
    if failed:
        print(json.dumps([r for r in results if r["exit_code"] != 0]), file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
