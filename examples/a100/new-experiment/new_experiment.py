#!/usr/bin/env python3
"""Create a new K3 A100 compiler experiment from a corpus.

    python3 examples/a100/new-experiment/new_experiment.py \
        --name compiler-a100-experiment-003 --corpus /path/to/ops-k3-a100 --check

The experiment is a fresh git repository next to the workflow checkout (or under
``--parent``) holding the two inputs and what the run needs to start:

    chip.md          the target description (from template/chip.md)
    KICKOFF.md       the manager's order for the whole run
    AGENTS.md        project instructions every session reads
    ops/             a copy of the corpus (read-only input)
    target/          the corpus's vendor sources, at the paths chip.md cites
    a100_support/    the device adapter and QEMU runner the corpus harness uses
    .env             tool paths and workflow switches (git-ignored)
    .zcode/config.json  enables this workflow as the inline zcode plugin
    CORPUS_SOURCE.json  where ops/ came from and what was removed

It does not initialize the workflow state: the manager does that when you start
the run (KICKOFF.md section 1). ``--check`` rehearses that initialization on a
throwaway copy and reports what the engine sees. Standard library only.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE / "template"
WORKFLOW = HERE.parents[2]
OPERATOR_GLOB = "suite/dev/*.py,suite/perf/*.py"
ZCODE_CONFIG = Path.home() / ".zcode" / "cli" / "config.json"


def fail(message: str) -> None:
    print(f"error: {message}", file=sys.stderr)
    sys.exit(2)


def note(message: str) -> None:
    print(f"- {message}")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(cmd, cwd=None, env=None, check=True) -> subprocess.CompletedProcess:
    result = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    if check and result.returncode:
        fail(f"{' '.join(map(str, cmd))} failed:\n{result.stdout[-1500:]}{result.stderr[-1500:]}")
    return result


# ------------------------------------------------------------------ preflight


def preflight(prefix: Path) -> list:
    """Warnings about the machine; none of them stops the scaffold."""
    warnings = []
    if sys.version_info < (3, 10):
        warnings.append(f"python3 is {sys.version.split()[0]}; the workflow needs 3.10+")
    if not shutil.which("git"):
        fail("git is required")
    tools = {"cross compiler": prefix / "toolchain-1.1.2/bin/riscv64-unknown-linux-gnu-gcc",
             "sysroot": prefix / "toolchain-1.1.2/sysroot",
             "QEMU": prefix / "jdsk-qemu-10.0.2/bin/qemu-riscv64",
             "LLVM": prefix / "llvm-spacemit-f6ded0be"}
    missing = [f"{name} ({path})" for name, path in tools.items() if not path.exists()]
    if missing:
        warnings.append("not installed: " + ", ".join(missing)
                        + " - run examples/a100/setup_toolchain.sh")
    probe = run([sys.executable, "-c", "import numpy, triton"], check=False)
    if probe.returncode:
        warnings.append("python3 cannot import numpy and triton - activate a venv and run "
                        "python3 -m pip install -r examples/a100/requirements-corpus.txt")
    if not shutil.which("zcode") and not (Path.home() / ".zcode/server/bin/zcode").exists():
        warnings.append("zcode is not on PATH - install and log in before starting the run")
    return warnings


# --------------------------------------------------------------------- corpus


RUN_CASES_SHIM = '''#!/usr/bin/env python3
"""Thin wrapper mapping --device qemu to A100_QEMU_DEVICE_FACTORY and exposing opt_measure hooks."""
from __future__ import annotations

import hashlib
import json
import os
import runpy
import sys
from pathlib import Path

HARNESS = Path(__file__).resolve().parent
CORPUS_ROOT = HARNESS.parent
TARGET = HARNESS / "compiler_api" / "run_cases.py"
DEFAULT_QEMU = "a100_support.native_device:make_device"


def _ensure_harness() -> None:
    if str(HARNESS) not in sys.path:
        sys.path.insert(0, str(HARNESS))


def _to_list(value):
    if isinstance(value, (list, tuple)):
        return [_to_list(item) for item in value]
    return int(value)


def load_operator(path):
    _ensure_harness()
    from opslib import runner
    return runner.load_operator(path)


def cases(entry, module, seed=30):
    _ensure_harness()
    from opslib import golden
    rel_path = str(entry.get("path") or getattr(module, "__file__", ""))
    op_path = Path(rel_path)
    if not op_path.is_absolute():
        op_path = CORPUS_ROOT / op_path
    for shape in getattr(module, "SHAPES", ()):
        shape_list = _to_list(shape) if isinstance(shape, (list, tuple)) else [int(shape)]
        for dtype in getattr(module, "DTYPES", ()):
            key = json.dumps([rel_path, shape_list, str(dtype), int(seed)], separators=(",", ":"))
            case_id = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
            case = golden.load_or_build(module, op_path, shape=shape, dtype=dtype, seed=seed)
            yield case_id, shape_list, dtype, case


def audit_case(case):
    _ensure_harness()
    from opslib.compare import _validate_case_buffers
    _validate_case_buffers(case)


def stage_case(case, device, kernel=None):
    _ensure_harness()
    from opslib.device import stage_case as _stage_case
    return _stage_case(case, device, kernel=kernel)


def compare_case(case, actual, expected=None, *, rtol=None, atol=None):
    _ensure_harness()
    from opslib.compare import compare_case as _compare_case
    return _compare_case(case, actual, expected, rtol=rtol, atol=atol)


def _rewrite_argv(argv):
    qemu_dev = os.environ.get("A100_QEMU_DEVICE_FACTORY") or DEFAULT_QEMU
    out = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--device" and i + 1 < len(argv) and argv[i + 1] == "qemu":
            out.extend(["--device", qemu_dev])
            i += 2
            continue
        if arg == "--device=qemu":
            out.append(f"--device={qemu_dev}")
            i += 1
            continue
        out.append(arg)
        i += 1
    return out


def main():
    _ensure_harness()
    sys.argv = [str(TARGET), *_rewrite_argv(sys.argv[1:])]
    runpy.run_path(str(TARGET), run_name="__main__")


if __name__ == "__main__":
    main()
'''


def copy_corpus(corpus: Path, ops: Path) -> bool:
    """Copy the corpus into ops/. Returns True if a run_cases.py shim was added."""
    ops.mkdir(parents=True)
    if corpus.is_file():
        with tempfile.TemporaryDirectory() as tmp:
            run(["tar", "-xf", str(corpus), "-C", tmp])
            entries = list(Path(tmp).iterdir())
            source = entries[0] if len(entries) == 1 and entries[0].is_dir() else Path(tmp)
            copy_tree(source, ops)
    else:
        copy_tree(corpus, ops)
    for required in ("README.md", "suite/manifest.json"):
        if not (ops / required).exists():
            fail(f"the corpus has no {required}; expected README.md, suite/manifest.json "
                 "and harness/run_cases.py (or harness/compiler_api/run_cases.py)")
    shim_added = False
    if not (ops / "harness/run_cases.py").exists():
        if (ops / "harness/compiler_api/run_cases.py").is_file():
            shim = ops / "harness/run_cases.py"
            shim.write_text(RUN_CASES_SHIM)
            shim.chmod(0o755)
            shim_added = True
        else:
            fail("the corpus has no harness/run_cases.py or harness/compiler_api/run_cases.py")
    return shim_added


def copy_tree(source: Path, dest: Path) -> None:
    ignore = shutil.ignore_patterns(".git", "__pycache__", "*.pyc", ".pytest_cache")
    for item in source.iterdir():
        if item.name in (".git", "__pycache__"):
            continue
        target = dest / item.name
        if item.is_dir():
            shutil.copytree(item, target, ignore=ignore, symlinks=True)
        else:
            shutil.copy2(item, target)


def remove_operators(ops: Path, paths: list, reasons: dict) -> list:
    removed = []
    for rel in paths:
        path = ops / rel
        if not path.is_file():
            fail(f"--exclude names {rel}, which is not in the corpus")
        removed.append({"operator": rel, "sha256": sha256(path),
                        "reason": reasons.get(rel, "excluded when the experiment was created")})
        path.unlink()
    if removed:
        tool = ops / "harness" / "tools" / "rebuild_manifest.py"
        if tool.is_file():
            run([sys.executable, str(tool)], cwd=ops)
        else:
            _rebuild_manifest_inline(ops)
    return removed


def _rebuild_manifest_inline(ops: Path) -> None:
    """Fallback manifest filter when a corpus does not ship rebuild_manifest.py."""
    manifest_path = ops / "suite" / "manifest.json"
    data = json.loads(manifest_path.read_text())
    present = {p.relative_to(ops).as_posix() for p in (ops / "suite").rglob("*.py") if p.is_file()}
    kept = [row for row in data.get("operators", []) if row.get("path") in present]
    lanes = {}
    for row in kept:
        lane = row.get("lane") or Path(row["path"]).parent.name
        lanes[lane] = lanes.get(lane, 0) + 1
    data["operators"] = kept
    if "selected" in data:
        data["selected"] = len(kept)
    if "dev" in data:
        data["dev"] = lanes.get("dev", 0)
    if "perf" in data:
        data["perf"] = lanes.get("perf", 0)
    data["cases_total"] = sum(int(row.get("cases", row.get("case_count", 0))) for row in kept)
    manifest_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def lane_counts(ops: Path) -> dict:
    manifest = json.loads((ops / "suite" / "manifest.json").read_text())
    counts = {}
    for entry in manifest.get("operators", []):
        lane = entry.get("lane") or Path(entry["path"]).parent.name
        counts[lane] = counts.get(lane, 0) + 1
    return {"operators": sum(counts.values()), "lanes": counts,
            "cases": manifest.get("cases_total")}


# ------------------------------------------------------------------ templates


def render(name: str, values: dict) -> str:
    text = (TEMPLATE / name).read_text()
    for key, value in values.items():
        text = text.replace(f"@{key}@", value)
    leftover = sorted(set(re.findall(r"@[A-Z][A-Z0-9_]+@", text)))
    if leftover:
        fail(f"template {name} has unfilled placeholders: {', '.join(leftover)}")
    return text


def target_pack(project: Path, material: Path | None) -> str:
    if material is None:
        return ""
    dest = project / "docs" / "compiler-agent" / "target-material"
    shutil.copytree(material, dest, symlinks=True)
    files = sorted(p.relative_to(project).as_posix() for p in dest.rglob("*")
                   if p.is_file() and "/sources/" in p.as_posix())
    lines = ["", "A larger searchable knowledge pack (K3 manuals, IME, instruction and Triton",
             "references) is indexed under `docs/compiler-agent/target-material/` (search it",
             "with `target-search`, read hits with `target-source`).", "",
             "Archived knowledge pack files (`docs/compiler-agent/target-material`; "
             "source, version and digest of each are in its manifest):", ""]
    lines += [f"- `{f}`" for f in files]
    return "\n".join(lines)


def register_plugin(workflow: Path) -> str:
    """Add the workflow checkout to zcode's plugin directories (user config)."""
    config = {}
    if ZCODE_CONFIG.is_file():
        config = json.loads(ZCODE_CONFIG.read_text())
        shutil.copy2(ZCODE_CONFIG, ZCODE_CONFIG.with_suffix(".json.bak"))
    plugins = config.setdefault("plugins", {})
    dirs = plugins.setdefault("dirs", [])
    if str(workflow) in dirs:
        return "already registered"
    dirs.append(str(workflow))
    ZCODE_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    ZCODE_CONFIG.write_text(json.dumps(config, indent=2) + "\n")
    return f"added to {ZCODE_CONFIG} (backup: {ZCODE_CONFIG.with_suffix('.json.bak').name})"


# ---------------------------------------------------------------------- check


def rehearse(project: Path, workflow: Path) -> None:
    """Run KICKOFF section 1 on a throwaway copy and show what the engine sees."""
    with tempfile.TemporaryDirectory(prefix="new-experiment-check-") as tmp:
        copy = Path(tmp) / project.name
        shutil.copytree(project, copy, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        run(["git", "init", "-q"], cwd=copy)
        env = dict(os.environ, PYTHONPATH=str(workflow), COMPILER_AGENT_MANAGER="1",
                   COMPILER_WORKFLOW_HOME=str(workflow))
        env.pop("COMPILER_WORKFLOW_SESSION", None)
        cli = [sys.executable, "-m", "compiler_agent", "--root", str(copy)]
        run(cli + ["init", "--project", project.name, "--chip", "chip.md", "--ops", "ops"],
            env=env)
        run(cli + ["operator-set", "--glob", OPERATOR_GLOB, "--source", "ops/README.md"], env=env)
        chip = run(cli + ["--json", "ingest-chip"], env=env)
        ops = run(cli + ["--json", "ingest-ops"], env=env)
        status = json.loads(run(cli + ["--json", "status"], env=env).stdout)
        try:
            facts = json.loads(chip.stdout)
            ingested = json.loads(ops.stdout)
        except ValueError:
            facts, ingested = {}, {}
        print("\nRehearsal of KICKOFF section 1 (on a copy; this project is untouched):")
        note(f"phase {status.get('phase')}, acceptance {status.get('acceptance_scope') or status.get('scope')}")
        if isinstance(facts, dict):
            note(f"facts extracted from chip.md: {facts.get('facts_added', '?')}")
        if isinstance(ingested, dict):
            note(f"operator files: {ingested.get('operator_files')}, scope {ingested.get('operator_scope')}")
        try:
            gates = json.loads(run(cli + ["--json", "gates"], env=env, check=False).stdout)
            passed = [gid for gid, row in sorted(gates.items())
                      if isinstance(row, dict) and row.get("status") == "PASS"]
            note(f"gates passing: {', '.join(passed) or 'none'} (G3 onwards come from the run)")
        except (ValueError, AttributeError):
            pass


# ----------------------------------------------------------------------- main


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--name", required=True, help="experiment directory and project name")
    parser.add_argument("--corpus", required=True, help="corpus directory or .tar.gz")
    parser.add_argument("--parent", default=str(WORKFLOW.parent),
                        help="directory to create the experiment in (default: next to the workflow)")
    parser.add_argument("--exclude", default="",
                        help="file listing operator paths (suite/...py) to remove, one per line")
    parser.add_argument("--select", default="",
                        help="file listing the operators to keep (suite/...py, one per line); "
                             "selections/ops-k3-a100-200.txt is the 200-operator example")
    parser.add_argument("--drop-input-defects", action="store_true",
                        help="remove the operators the corpus confirms as input defects "
                             "(docs/compiler-agent/INPUT_DEFECTS.json)")
    parser.add_argument("--target-material", default="",
                        help="an indexed knowledge pack to copy to docs/compiler-agent/target-material")
    parser.add_argument("--attack-checks", choices=["on", "off"], default="off",
                        help="private attack broker (default off: on needs a configured broker)")
    parser.add_argument("--prior", action="append", default=[],
                        help="a previous compiler project the run must not read (repeatable)")
    parser.add_argument("--a100-prefix", default=os.environ.get("A100_PREFIX",
                                                                str(Path.home() / ".local/opt/a100")))
    parser.add_argument("--register-plugin", action="store_true",
                        help=f"add the workflow checkout to plugins.dirs in {ZCODE_CONFIG}")
    parser.add_argument("--check", action="store_true",
                        help="rehearse the run's initialization on a throwaway copy")
    parser.add_argument("--no-commit", action="store_true", help="leave the initial files uncommitted")
    args = parser.parse_args(argv)

    project = Path(args.parent).expanduser().resolve() / args.name
    corpus = Path(args.corpus).expanduser().resolve()
    prefix = Path(args.a100_prefix).expanduser()
    if project.exists():
        fail(f"{project} already exists")
    if not corpus.exists():
        fail(f"corpus not found: {corpus}")
    if (WORKFLOW / "compiler_agent").is_dir() is False:
        fail(f"{WORKFLOW} is not the workflow checkout")

    print(f"Creating {project}")
    for warning in preflight(prefix):
        print(f"  warning: {warning}")

    project.mkdir(parents=True)
    ops = project / "ops"
    shim_added = copy_corpus(corpus, ops)
    note(f"copied the corpus from {corpus}")
    if shim_added:
        note("added ops/harness/run_cases.py wrapper forwarding to harness/compiler_api/run_cases.py")

    exclude, reasons = [], {}
    if args.exclude:
        exclude += [line.strip() for line in Path(args.exclude).read_text().splitlines()
                    if line.strip() and not line.startswith("#")]
    if args.drop_input_defects:
        record = ops / "docs" / "compiler-agent" / "INPUT_DEFECTS.json"
        if not record.is_file():
            fail("--drop-input-defects: the corpus has no docs/compiler-agent/INPUT_DEFECTS.json")
        for row in json.loads(record.read_text()).get("confirmed", []):
            exclude.append(row["operator"])
            reasons[row["operator"]] = row.get("issue", "confirmed input defect")
    selection = None
    if args.select:
        select_file = Path(args.select).expanduser().resolve()
        keep = {line.strip() for line in select_file.read_text().splitlines()
                if line.strip() and not line.lstrip().startswith("#")}
        present = {p.relative_to(ops).as_posix() for p in (ops / "suite").rglob("*.py")}
        unknown = sorted(keep - present - set(exclude))
        if unknown:
            fail(f"--select lists {len(unknown)} operators the corpus does not have, e.g. {unknown[0]}")
        outside = sorted(present - keep - set(exclude))
        selection = {"file": select_file.name, "sha256": sha256(select_file),
                     "kept": len(keep - set(exclude)), "not_selected": len(outside)}
        exclude += outside
        for rel in outside:
            reasons[rel] = "not in the experiment selection"
    removed = remove_operators(ops, sorted(set(exclude)), reasons)
    if removed:
        note(f"removed {len(removed)} operators and rebuilt the manifest")
    if selection:
        note(f"kept the {selection['kept']} operators of {selection['file']}")
    counts = lane_counts(ops)
    lanes = ", ".join(f"{n} {lane}" for lane, n in sorted(counts["lanes"].items()))
    note(f"corpus: {counts['operators']} operators ({lanes}), {counts['cases']} cases")

    if (ops / "target").is_dir():
        shutil.copytree(ops / "target", project / "target", symlinks=True)
    elif (prefix / "target").is_dir():
        shutil.copytree(prefix / "target", project / "target", symlinks=True)
        note(f"copied target specifications from {prefix / 'target'}")
    else:
        print("  warning: neither the corpus nor A100_PREFIX has target/; "
              "run examples/a100/setup_target_docs.sh before initializing")

    prior = list(args.prior) if args.prior else [
        str(p) for p in sorted(project.parent.glob("compiler-a100-experiment-*")) if p != project
    ]
    if corpus.is_dir() and corpus.name == "ops" and (corpus.parent / "a100c").is_dir():
        parent_str = str(corpus.parent)
        if parent_str not in prior:
            prior.append(parent_str)
    prior_text = ", ".join(f"`{p}`" for p in prior) or "earlier experiments on this host"
    has_qemu_env = (ops / "docs" / "compiler-agent" / "QEMU_ENVIRONMENT.json").is_file()
    qemu_probes_fact = (
        "**FACT** Under the pinned QEMU, `vlenb` reads 128 (VLEN 1024) and the int8, int4\n"
        "and FP16 IME probes pass (`ops/docs/compiler-agent/QEMU_ENVIRONMENT.json`,\n"
        "`environment_probes`)."
        if has_qemu_env else
        "**UNKNOWN** Runtime `vlenb` and int8/int4/FP16/BF16 IME execution support under\n"
        "the installed QEMU must be probed and recorded during `ENVIRONMENT_ANALYSIS`\n"
        "before planning assumes them."
    )
    toolchain_fact = (
        "**FACT** Installed tools (`a100_support/lock.json`,\n"
        "`ops/docs/compiler-agent/QEMU_ENVIRONMENT.json`; paths in `.env`):"
        if has_qemu_env else
        "**FACT** Declared tool versions (`a100_support/lock.json`; paths in `.env`,\n"
        "verify binaries during `ENVIRONMENT_ANALYSIS`):"
    )
    bf16_gap_fact = (
        "**FACT / UNKNOWN** The pinned QEMU's BF16 IME format-control probe fails\n"
        "(`ops/docs/compiler-agent/QEMU_ENVIRONMENT.json`). Keep every BF16 case: a BF16\n"
        "case may still pass through another legal instruction path, but FP16 or vector\n"
        "success is never evidence of BF16 IME execution, and the BF16 IME gap is recorded\n"
        "separately."
        if has_qemu_env else
        "**UNKNOWN** Whether the installed QEMU supports BF16 IME format control must be\n"
        "probed in `ENVIRONMENT_ANALYSIS`. Keep every BF16 case: if BF16 IME is\n"
        "unsupported, a BF16 case may pass through another legal instruction path, but\n"
        "FP16 or vector success is never evidence of BF16 IME execution, and any BF16 IME\n"
        "gap must be recorded separately."
    )
    defects = [r for r in removed if r["reason"] != "not in the experiment selection"]
    removed_text = ""
    if defects:
        removed_text += (f" {len(defects)} documented input defects were removed "
                         "(`CORPUS_SOURCE.json` lists them with their reasons).")
    if selection:
        removed_text += (f" The experiment keeps the {selection['kept']} operators of "
                         f"`{selection['file']}`, selected before compiler development; "
                         "retained cases are unchanged.")
    values = {
        "PROJECT_NAME": args.name, "PROJECT_ROOT": str(project), "WORKFLOW_HOME": str(WORKFLOW),
        "A100_PREFIX": str(prefix), "OPERATOR_GLOB": OPERATOR_GLOB,
        "ATTACK_CHECKS": args.attack_checks, "PRIOR_COMPILERS": prior_text,
        "ATTACK_CHECKS_NOTE": (
            "Attack checks are **off** for this experiment (`COMPILER_WORKFLOW_ATTACK_CHECKS=off` "
            "in `.env`); repair tasks are verified by the regression and the engine's own re-runs, "
            "with no breaker task." if args.attack_checks == "off" else
            "Attack checks are **on**: every grouped repair is attacked by a breaker task first, "
            "and the private broker scores it."),
        "CORPUS_FACT": (f"**FACT** `ops/` holds {counts['operators']} operators ({lanes}) and "
                        f"{counts['cases']} cases per its manifest.{removed_text} Retained operator "
                        "files keep their original contents."),
        "CORPUS_BULLET": (f"**This experiment's corpus** has {counts['operators']} operators "
                          f"({lanes}).{removed_text} `CORPUS_SOURCE.json` records the source and "
                          "manifest hash. Every case must pass."),
        "QEMU_PROBES_FACT": qemu_probes_fact,
        "TOOLCHAIN_FACT": toolchain_fact,
        "BF16_GAP_FACT": bf16_gap_fact,
        "TARGET_PACK_EXTRA": target_pack(project, Path(args.target_material).resolve())
        if args.target_material else "",
    }
    (project / "chip.md").write_text(render("chip.md", values))
    (project / "KICKOFF.md").write_text(render("KICKOFF.md", values))
    (project / "AGENTS.md").write_text(render("AGENTS.md", values))
    (project / ".env").write_text(render("dot-env", values))
    (project / ".gitignore").write_text(render("gitignore", values))
    (project / ".gitattributes").write_text(render("gitattributes", values))
    (project / ".zcode").mkdir()
    (project / ".zcode" / "config.json").write_text(render("zcode-config.json", values))
    support = project / "a100_support"
    shutil.copytree(TEMPLATE / "a100_support", support)
    (support / "env.sh").write_text(render("a100_support/env.sh", values))
    note("wrote chip.md, KICKOFF.md, AGENTS.md, .env, .zcode/config.json and a100_support/")

    source = {"source": str(corpus), "kind": "archive" if corpus.is_file() else "directory",
              "source_manifest_sha256": (sha256(corpus / "suite" / "manifest.json")
                                         if corpus.is_dir() else sha256(corpus)),
              "manifest_sha256": sha256(ops / "suite" / "manifest.json"),
              "copied_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
              "operators": counts,
              "removed": [r for r in removed if r["reason"] != "not in the experiment selection"]}
    if selection:
        source["selection"] = selection
    (project / "CORPUS_SOURCE.json").write_text(json.dumps(source, indent=2) + "\n")

    if args.register_plugin:
        note("zcode plugin directory: " + register_plugin(WORKFLOW))

    run(["git", "init", "-q"], cwd=project)
    if not args.no_commit:
        run(["git", "add", "-A"], cwd=project)
        identity = run(["git", "config", "user.email"], cwd=project, check=False).stdout.strip()
        commit = ["git", "commit", "-q", "-m", f"Initialize {args.name} with its corpus and target"]
        if not identity:
            commit[1:1] = ["-c", "user.name=experiment", "-c", "user.email=experiment@localhost"]
        run(commit, cwd=project)
        note("committed the initial files")

    if args.check:
        rehearse(project, WORKFLOW)

    print(f"""
Next:
  1. Check .env (tool paths) and read KICKOFF.md once.
  2. Start the manager session:
       cd {project} && zcode
  3. In zcode, confirm the six workflow_* tools are listed, then send:
       Read KICKOFF.md and AGENTS.md, then start the run (/workflow-run).
""")
    return 0


if __name__ == "__main__":
    sys.exit(main())
