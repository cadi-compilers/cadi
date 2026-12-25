"""Deterministic single-operator measurement for ``/workflow-optimize``.

K3 A100 work runs on QEMU only (no board), and QEMU wall time does not model
the A100.  The measurement therefore counts dynamically executed guest
instructions with a small TCG plugin (``tools/qemu_plugins/insn_count.c``):
total, vector (RVV) and IME (custom-1, ime-v0.6.md chapter 8), per guest
thread.  The count is deterministic, so one run per configuration is enough
and an improvement threshold needs no noise model.  Wall time is recorded as
an advisory cross-check only.

The metric is ``critical_insns``: the busiest *worker* thread's instruction
count (vCPU 1 and up; vCPU 0 is the process's main thread, which also carries
dynamic loading and bundle I/O) — or vCPU 0 when the program runs on one
thread.  Per operator it is summed over the measured cases, each case taking
its best (lowest) thread configuration, mirroring ``A100-OPERATOR-TIMING``'s
"choose the fastest correct configuration".

This module is executed inside the compiler project's environment (its
``.env``) as a background job:

    python3 -m compiler_agent.opt_measure run --spec <spec.json>

The spec names the project root, the corpus, the plugin and one entry per
operator; each operator is measured in its own child process (bounded
parallelism) and the merged ``result.json`` is written to the spec's ``out``.
Corpus case identities are the corpus runner's own (``run_cases.cases``).
"""
from __future__ import annotations

import argparse
import bisect
import hashlib
import importlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Optional, Sequence

SCHEMA = "opt-measure/v1"
METRIC = "critical_insns"
PLUGIN_SOURCE = Path(__file__).resolve().parents[1] / "tools" / "qemu_plugins" / "insn_count.c"
GLIB_STUB = PLUGIN_SOURCE.parent / "glib_stub"
DEFAULT_CACHE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "compiler-workflow"
DEFAULT_PARALLEL = 4
TOP_N = 15


# --------------------------------------------------------------------------- env


def load_env_file(path: Path | str) -> Dict[str, str]:
    """``KEY=VALUE`` lines of a project ``.env`` (no shell expansion)."""
    values: Dict[str, str] = {}
    try:
        lines = Path(path).read_text().splitlines()
    except OSError:
        return values
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key] = value
    return values


def project_env(project: Path | str, base: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    env = dict(os.environ if base is None else base)
    env.update(load_env_file(Path(project) / ".env"))
    return env


# ------------------------------------------------------------------------ plugin


def qemu_include(env: Dict[str, str]) -> Path:
    qemu = env.get("A100_QEMU", "")
    if not qemu:
        raise RuntimeError("A100_QEMU is not set in the project's .env")
    include = Path(qemu).resolve().parents[1] / "include"
    if not (include / "qemu-plugin.h").is_file():
        raise RuntimeError(f"{include}/qemu-plugin.h not found; this QEMU cannot load plugins")
    return include


def build_plugin(env: Dict[str, str], cache_dir: Path | str = DEFAULT_CACHE) -> Path:
    """Compile the counting plugin once per (source, header) pair; cached outside any project."""
    include = qemu_include(env)
    digest = hashlib.sha256(PLUGIN_SOURCE.read_bytes()
                            + (include / "qemu-plugin.h").read_bytes()).hexdigest()[:12]
    cache = Path(cache_dir)
    target = cache / f"insn_count-{digest}.so"
    if target.is_file():
        return target
    cache.mkdir(parents=True, exist_ok=True)
    compiler = env.get("HOST_CC") or shutil.which("gcc") or shutil.which("cc")
    if not compiler:
        raise RuntimeError("no host C compiler (gcc/cc) to build the QEMU plugin")
    flags = ["-shared", "-fPIC", "-O2", f"-I{include}"]
    if not Path("/usr/include/glib-2.0").is_dir():
        flags.append(f"-I{GLIB_STUB}")
    else:
        flags += subprocess.run(["pkg-config", "--cflags", "glib-2.0"], capture_output=True,
                                text=True).stdout.split()
    tmp = target.with_suffix(".so.tmp")
    result = subprocess.run([compiler, *flags, str(PLUGIN_SOURCE), "-o", str(tmp), "-lpthread"],
                            capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f"building the QEMU plugin failed: {result.stderr[-1500:]}")
    os.replace(tmp, target)
    return target


# ----------------------------------------------------------------------- parsing


def parse_counts(path: Path | str) -> Dict[str, object]:
    vcpus: List[Dict[str, int]] = []
    blocks: List[Dict[str, object]] = []
    for line in Path(path).read_text().splitlines():
        parts = line.split()
        if not parts or parts[0].startswith("#"):
            continue
        if parts[0] == "vcpu" and len(parts) >= 5:
            vcpus.append({"index": int(parts[1]), "total": int(parts[2]),
                          "vector": int(parts[3]), "ime": int(parts[4])})
        elif parts[0] == "tb" and len(parts) >= 7:
            blocks.append({"pc": int(parts[1], 16), "execs": int(parts[2]), "insns": int(parts[3]),
                           "vector": int(parts[4]), "ime": int(parts[5]),
                           "symbol": None if parts[6] == "-" else parts[6]})
    vcpus.sort(key=lambda v: v["index"])
    return {"vcpus": vcpus, "blocks": blocks}


def summarize(parsed: Dict[str, object]) -> Dict[str, object]:
    vcpus = parsed["vcpus"]
    if not vcpus:
        raise RuntimeError("the counting plugin wrote no vCPU totals (did the process exit normally?)")
    workers = [v for v in vcpus if v["index"] >= 1]
    critical = max(workers or vcpus, key=lambda v: v["total"])
    return {"total": sum(v["total"] for v in vcpus),
            "vector": sum(v["vector"] for v in vcpus),
            "ime": sum(v["ime"] for v in vcpus),
            "critical": critical["total"], "critical_vector": critical["vector"],
            "critical_ime": critical["ime"], "main_thread": vcpus[0]["total"],
            "vcpus": [v["total"] for v in vcpus]}


def symbol_table(executable: Path | str, nm: str) -> List[tuple]:
    """Function symbols of the program's own text, sorted by address."""
    try:
        out = subprocess.run([nm, "-n", "--defined-only", str(executable)], capture_output=True,
                             text=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    rows = []
    for line in out.splitlines():
        parts = line.split()
        # Text symbols only: weak data symbols such as ``data_start`` would
        # otherwise swallow every address past the last function.
        if len(parts) >= 3 and parts[1] in "tT":
            try:
                rows.append((int(parts[0], 16), parts[2]))
            except ValueError:
                pass
    return rows


def text_range(executable: Path | str, objdump: str) -> Optional[tuple]:
    """``(start, end)`` of the executable's ``.text`` section, when readable."""
    try:
        out = subprocess.run([objdump, "-h", str(executable)], capture_output=True, text=True,
                             timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[1] == ".text":
            try:
                size, start = int(parts[2], 16), int(parts[3], 16)
            except ValueError:
                return None
            return start, start + size
    return None


OUTSIDE = "[outside the program text: dynamic loader, libc, vdso]"


def symbolize(pc: int, table: Sequence[tuple], text: Optional[tuple] = None) -> str:
    if text and not (text[0] <= pc < text[1]):
        return OUTSIDE
    if not table:
        return "?"
    index = bisect.bisect_right([row[0] for row in table], pc) - 1
    if index < 0:
        return OUTSIDE if text else "?"
    address, name = table[index]
    return f"{name}+0x{pc - address:x}"


# ------------------------------------------------------------------------ runner


def _load_runner(corpus: Path):
    spec = importlib.util.spec_from_file_location("_opt_run_cases", corpus / "harness" / "run_cases.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def _make_device(threads: int):
    os.environ["A100_COMPUTE_THREADS"] = str(threads)
    factory = os.environ.get("A100_QEMU_DEVICE_FACTORY", "a100_support.native_device:make_device")
    module, attr = factory.split(":", 1)
    return getattr(importlib.import_module(module), attr)()


def _bench_cases(module, path: str, shapes: Sequence[Sequence[int]], seed: int):
    for shape in shapes:
        for dtype in module.DTYPES:
            identity = json.dumps(["bench", path, list(shape), str(dtype), seed], separators=(",", ":"))
            try:
                case = module.make_case(shape=tuple(shape), dtype=dtype, seed=seed)
            except Exception as exc:  # the corpus decides which shapes are legal
                case = exc
            yield hashlib.sha256(identity.encode()).hexdigest()[:24], list(shape), dtype, case


def measure_operator(spec: Dict[str, object], item: Dict[str, object]) -> Dict[str, object]:
    """Measure one operator in this process (called in a child per operator)."""
    project = Path(str(spec["project"]))
    corpus = project / str(spec.get("corpus", "ops"))
    for extra in (str(corpus / "harness"), str(project)):
        if extra not in sys.path:
            sys.path.insert(0, extra)
    os.chdir(project)
    runner = _load_runner(corpus)
    seed = int(spec.get("seed", 30))
    path = str(item["path"])
    module = runner.load_operator(corpus / path)
    entry = {"path": path}
    rows = [(i, s, d, c, "case") for i, s, d, c in runner.cases(entry, module, seed)]
    rows += [(i, s, d, c, "bench") for i, s, d, c in
             _bench_cases(module, path, item.get("bench_shapes") or [], seed)]
    raw = Path(str(spec["out"])) / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    slug = path.replace("/", "_").removesuffix(".py")
    plugin = str(spec["plugin"])
    nm = os.environ.get("A100_CROSS_PREFIX", "") + "nm"
    objdump = os.environ.get("A100_CROSS_PREFIX", "") + "objdump"
    cases: List[Dict[str, object]] = []
    for threads in item.get("threads") or [1]:
        device = _make_device(int(threads))
        for identity, shape, dtype, case, kind in rows:
            run: Dict[str, object] = {"threads": int(threads), "passed": False}
            row = next((c for c in cases if c["id"] == identity), None)
            if row is None:
                row = {"id": identity, "kind": kind, "shape": list(shape), "dtype": str(dtype), "runs": []}
                cases.append(row)
            counts_path = raw / f"{slug}-{identity}-t{threads}.txt"
            phase = "case-construction"
            try:
                if isinstance(case, Exception):
                    raise case
                phase = "reference-contract"
                runner.audit_case(case)
                phase = "compile-and-stage"
                staged = runner.stage_case(case, device)
                executable = str(staged.artifact.executable)
                run["artifact"] = executable
                phase = "execute"
                counts_path.unlink(missing_ok=True)
                os.environ["QEMU_PLUGIN"] = f"file={plugin},out={counts_path}"
                started = time.perf_counter()
                try:
                    staged.launch()
                    device.synchronize()
                finally:
                    os.environ.pop("QEMU_PLUGIN", None)
                run["wall_s"] = round(time.perf_counter() - started, 3)
                phase = "download-and-compare"
                runner.compare_case(case, staged.outputs())
                phase = "count"
                parsed = parse_counts(counts_path)
                run.update(summarize(parsed))
                run["counts"] = str(counts_path)
                run["passed"] = True
            except Exception as exc:
                run.update(failure_phase=phase, error=f"{type(exc).__name__}: {exc}"[:600])
            row["runs"].append(run)
    out = {"path": path, "role": item.get("role", "target"), "cases": cases}
    out.update(aggregate(cases, bool(item.get("bench_shapes"))))
    if item.get("profile") and out.get("metric") is not None:
        out["profile"] = profile(cases, out, nm, objdump)
    return out


def aggregate(cases: List[Dict[str, object]], bench_only: bool) -> Dict[str, object]:
    """Per-operator correctness and metric (``None`` unless every run passed)."""
    failures = [{"id": c["id"], "threads": r["threads"], "error": r.get("error", "")}
                for c in cases for r in c["runs"] if not r["passed"]]
    scored = [c for c in cases if c["kind"] == "bench"] if bench_only else list(cases)
    out: Dict[str, object] = {"passed": not failures and bool(cases),
                              "failures": failures[:20], "failure_count": len(failures),
                              "case_count": len(cases), "metric_name": METRIC,
                              "metric_scope": "bench" if bench_only else "all-cases"}
    if failures or not scored:
        out["metric"] = None
        return out
    metric = 0
    by_threads: Dict[str, int] = {}
    best_threads: Dict[str, int] = {}
    vector = ime = 0
    for case in scored:
        best = min(case["runs"], key=lambda r: r["critical"])
        metric += int(best["critical"])
        vector += int(best["critical_vector"])
        ime += int(best["critical_ime"])
        best_threads[case["id"]] = best["threads"]
        for run in case["runs"]:
            key = str(run["threads"])
            by_threads[key] = by_threads.get(key, 0) + int(run["critical"])
    out.update(metric=metric, metric_vector=vector, metric_ime=ime,
               by_threads=by_threads, best_threads=best_threads,
               wall_s=round(sum(r.get("wall_s", 0.0) for c in scored for r in c["runs"]), 3))
    return out


def profile(cases: List[Dict[str, object]], summary: Dict[str, object], nm: str,
            objdump: str = "") -> Dict[str, object]:
    """Hot symbols and blocks over the scored cases at their best thread configuration.

    Translation blocks are not split by thread, so the shares cover every
    thread; code outside the program's own ``.text`` (process start-up in the
    dynamic loader and libc, mostly on the main thread) is folded into one row
    and left out of the block list.
    """
    best = summary.get("best_threads") or {}
    by_symbol: Dict[str, Dict[str, int]] = {}
    blocks: Dict[str, Dict[str, object]] = {}
    artifacts: List[str] = []
    grand = program = 0
    for case in cases:
        if case["id"] not in best:
            continue
        run = next(r for r in case["runs"] if r["threads"] == best[case["id"]])
        artifact = run.get("artifact")
        if artifact and artifact not in artifacts:
            artifacts.append(artifact)
        table = symbol_table(artifact, nm) if artifact else []
        text = text_range(artifact, objdump) if artifact and objdump else None
        for block in parse_counts(run["counts"])["blocks"]:
            weight = block["execs"] * block["insns"]
            grand += weight
            where = symbolize(block["pc"], table, text)
            name = where.split("+", 1)[0]
            agg = by_symbol.setdefault(name, {"insns": 0, "vector": 0, "ime": 0})
            agg["insns"] += weight
            agg["vector"] += block["execs"] * block["vector"]
            agg["ime"] += block["execs"] * block["ime"]
            if where == OUTSIDE:
                continue
            program += weight
            # The same offset in two cases' programs is shown as one row.
            hot = blocks.setdefault(where, {"where": where, "insns": 0, "execs": 0,
                                            "block_insns": block["insns"], "vector": block["vector"],
                                            "ime": block["ime"]})
            hot["insns"] += weight
            hot["execs"] += block["execs"]

    def share(value: int, total: int) -> float:
        return round(100.0 * value / total, 1) if total else 0.0
    symbols = sorted(by_symbol.items(), key=lambda kv: -kv[1]["insns"])[:TOP_N]
    top_blocks = sorted(blocks.values(), key=lambda b: -b["insns"])[:TOP_N]
    return {"all_threads_insns": grand, "program_text_insns": program,
            "symbols": [{"symbol": name, "share_pct": share(v["insns"], grand), **v} for name, v in symbols],
            "blocks": [{**b, "share_of_program_pct": share(b["insns"], program)} for b in top_blocks],
            "artifact_dirs": [str(Path(a).parent) for a in artifacts[:6]]}


def _git_head(root: Path) -> str:
    try:
        return subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True,
                              text=True, timeout=30).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _compiler_revision() -> Optional[str]:
    factory = os.environ.get("A100_COMPILER_FACTORY", "")
    if ":" not in factory:
        return None
    try:
        module = importlib.import_module(factory.split(":", 1)[0])
        revision = getattr(module, "compiler_revision", None)
        return revision() if callable(revision) else None
    except Exception:
        return None


def run(spec_path: Path | str) -> int:
    spec = json.loads(Path(spec_path).read_text())
    out_dir = Path(str(spec["out"]))
    out_dir.mkdir(parents=True, exist_ok=True)
    project = Path(str(spec["project"]))
    items = list(spec.get("operators") or [])
    parallel = max(1, min(int(spec.get("parallel", DEFAULT_PARALLEL)), 8))

    def child(index: int) -> Dict[str, object]:
        target = out_dir / f"op-{index:03d}.json"
        cmd = [sys.executable, "-m", "compiler_agent.opt_measure", "one",
               "--spec", str(spec_path), "--index", str(index), "--result", str(target)]
        log = out_dir / f"op-{index:03d}.log"
        with log.open("wb") as stream:
            code = subprocess.run(cmd, stdout=stream, stderr=subprocess.STDOUT,
                                  timeout=float(spec.get("operator_timeout_s", 4 * 3600))).returncode
        if target.is_file():
            return json.loads(target.read_text())
        return {"path": items[index]["path"], "role": items[index].get("role", "target"),
                "passed": False, "metric": None, "failure_count": 1,
                "failures": [{"error": f"measurement child exited {code}; see {log}"}]}

    started = time.time()
    with ThreadPoolExecutor(max_workers=parallel) as pool:
        operators = list(pool.map(child, range(len(items))))
    result = {"schema": SCHEMA, "label": spec.get("label", ""), "commit": _git_head(project),
              "compiler_revision": _compiler_revision(), "metric": METRIC,
              "environment": "qemu-functional (instruction counts are a proxy, not A100 cycles)",
              "plugin": spec.get("plugin"), "seconds": round(time.time() - started, 1),
              "operators": operators}
    tmp = out_dir / "result.json.tmp"
    tmp.write_text(json.dumps(result, indent=1))
    os.replace(tmp, out_dir / "result.json")
    brief = [{k: o.get(k) for k in ("path", "role", "passed", "metric", "failure_count")} for o in operators]
    print(json.dumps({"label": result["label"], "commit": result["commit"][:12], "operators": brief}))
    return 0


def run_one(spec_path: Path | str, index: int, result_path: Path | str) -> int:
    spec = json.loads(Path(spec_path).read_text())
    item = spec["operators"][index]
    try:
        result = measure_operator(spec, item)
    except Exception as exc:
        result = {"path": item["path"], "role": item.get("role", "target"), "passed": False,
                  "metric": None, "failure_count": 1,
                  "failures": [{"error": f"{type(exc).__name__}: {exc}"[:800]}]}
    Path(result_path).write_text(json.dumps(result, indent=1))
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("run")
    s.add_argument("--spec", required=True)
    s = sub.add_parser("one")
    s.add_argument("--spec", required=True)
    s.add_argument("--index", type=int, required=True)
    s.add_argument("--result", required=True)
    args = parser.parse_args(argv)
    if args.cmd == "run":
        return run(args.spec)
    return run_one(args.spec, args.index, args.result)


if __name__ == "__main__":
    sys.exit(main())
