"""examples/a100/new-experiment/new_experiment.py on a small synthetic corpus.

The real corpus is large; this one has the same layout (README, suite/dev and
suite/perf operators, a manifest, the harness entry, the manifest rebuild tool,
target/ vendor sources and the input-defect record), so the scaffold, every
template placeholder and the --check rehearsal of KICKOFF section 1 run for real.

Run without pytest:  python -m tests.test_new_experiment
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "examples" / "a100" / "new-experiment" / "new_experiment.py"

REBUILD = '''import json
from pathlib import Path
root = Path(__file__).resolve().parents[2]
ops = sorted(p.relative_to(root).as_posix() for p in (root / "suite").rglob("*.py"))
entries = [{"path": p, "name": Path(p).stem, "lane": Path(p).parent.name, "cases": 2} for p in ops]
(root / "suite" / "manifest.json").write_text(json.dumps(
    {"operators": entries, "cases_total": 2 * len(entries)}))
'''


def make_corpus(root: Path) -> Path:
    corpus = root / "corpus"
    for rel in ("suite/dev", "suite/perf", "harness/tools", "target/sources",
                "docs/compiler-agent"):
        (corpus / rel).mkdir(parents=True)
    (corpus / "README.md").write_text("Operators: suite/dev/*.py and suite/perf/*.py.\n")
    (corpus / "AGENTS.md").write_text("Read README.md.\n")
    (corpus / "docs" / "compiler-agent" / "QEMU_ENVIRONMENT.json").write_text("{}")
    for rel in ("suite/dev/add.py", "suite/dev/bad.py", "suite/perf/gemm.py"):
        (corpus / rel).write_text("import triton\n\n@triton.jit\ndef k(x):\n    pass\n")
    (corpus / "harness" / "run_cases.py").write_text("# corpus runner\n")
    (corpus / "harness" / "tools" / "rebuild_manifest.py").write_text(REBUILD)
    subprocess.run([sys.executable, str(corpus / "harness/tools/rebuild_manifest.py")], check=True)
    for name in ("k3-cpu.md", "ime-v0.6.md"):
        (corpus / "target" / "sources" / name).write_text(f"# {name}\n")
    (corpus / "target" / "sources" / "images").mkdir()
    (corpus / "target" / "SOURCES.json").write_text("{}")
    (corpus / "docs" / "compiler-agent" / "INPUT_DEFECTS.json").write_text(json.dumps(
        {"confirmed": [{"operator": "suite/dev/bad.py", "issue": "reads past the allocation"}]}))
    return corpus


def test_a_new_experiment_is_scaffolded_and_rehearses_its_initialization():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        corpus = make_corpus(tmp)
        env = {k: v for k, v in os.environ.items() if k != "COMPILER_WORKFLOW_SESSION"}
        env["HOME"] = str(tmp / "home")              # --register-plugin writes here
        run = subprocess.run(
            [sys.executable, str(SCRIPT), "--name", "exp-demo", "--corpus", str(corpus),
             "--parent", str(tmp), "--drop-input-defects", "--register-plugin",
             "--prior", "/srv/old-compiler", "--check"],
            capture_output=True, text=True, env=env, timeout=600)
        assert run.returncode == 0, run.stdout[-2000:] + run.stderr[-2000:]
        out = run.stdout
        assert "removed 1 operators" in out and "2 operators (1 dev, 1 perf)" in out
        assert "operator files: 2" in out and "gates passing: G0, G1, G2" in out
        project = tmp / "exp-demo"
        for rel in ("chip.md", "KICKOFF.md", "AGENTS.md", ".env", ".zcode/config.json",
                    "a100_support/native_device.py", "a100_support/host_views.py",
                    "target/sources/k3-cpu.md",
                    "CORPUS_SOURCE.json"):
            assert (project / rel).exists(), rel
        assert not (project / "ops/suite/dev/bad.py").exists()
        for rel in ("chip.md", "KICKOFF.md", "AGENTS.md", ".env", "a100_support/env.sh"):
            text = (project / rel).read_text()
            assert "@" + "PROJECT" not in text and "@WORKFLOW_HOME@" not in text, rel
        kickoff = (project / "KICKOFF.md").read_text()
        assert '"--project", "exp-demo"' in kickoff and "/srv/old-compiler" in kickoff
        assert "Attack checks are **off**" in kickoff
        dotenv = (project / ".env").read_text()
        assert f"COMPILER_PROJECT_ROOT={project.resolve()}" in dotenv
        assert "COMPILER_WORKFLOW_ATTACK_CHECKS=off" in dotenv
        source = json.loads((project / "CORPUS_SOURCE.json").read_text())
        assert source["removed"][0]["reason"] == "reads past the allocation"
        log = subprocess.run(["git", "-C", str(project), "log", "--oneline"],
                             capture_output=True, text=True).stdout
        assert "Initialize exp-demo" in log
        assert not (project / "docs" / "compiler-agent" / "PROJECT_STATE.json").exists()
        config = json.loads((tmp / "home/.zcode/cli/config.json").read_text())
        assert str(REPO) in config["plugins"]["dirs"]


def test_a_selection_keeps_only_the_listed_operators():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        corpus = make_corpus(tmp)
        select = tmp / "selection.txt"
        select.write_text("# example selection\nsuite/perf/gemm.py\n")
        run = subprocess.run([sys.executable, str(SCRIPT), "--name", "exp-sel", "--corpus",
                              str(corpus), "--parent", str(tmp), "--drop-input-defects",
                              "--select", str(select)],
                             capture_output=True, text=True, timeout=300)
        assert run.returncode == 0, run.stdout[-1500:] + run.stderr[-1500:]
        assert "kept the 1 operators of selection.txt" in run.stdout
        project = tmp / "exp-sel"
        assert sorted(p.name for p in (project / "ops" / "suite").rglob("*.py")) == ["gemm.py"]
        source = json.loads((project / "CORPUS_SOURCE.json").read_text())
        assert source["selection"]["kept"] == 1 and source["selection"]["not_selected"] == 1
        assert [r["operator"] for r in source["removed"]] == ["suite/dev/bad.py"]
        assert "keeps the 1 operators of `selection.txt`" in (project / "chip.md").read_text()
        missing = tmp / "missing.txt"
        missing.write_text("suite/dev/nope.py\n")
        bad = subprocess.run([sys.executable, str(SCRIPT), "--name", "exp-bad", "--corpus",
                              str(corpus), "--parent", str(tmp), "--select", str(missing)],
                             capture_output=True, text=True, timeout=300)
        assert bad.returncode != 0 and "does not have" in bad.stderr


def test_the_shipped_example_selection_is_the_200_operator_input():
    path = SCRIPT.parent / "selections" / "ops-k3-a100-200.txt"
    ops = [l for l in path.read_text().splitlines() if l.strip() and not l.startswith("#")]
    assert len(ops) == 200 and len(set(ops)) == 200
    assert sum(o.startswith("suite/dev/") for o in ops) == 155
    assert sum(o.startswith("suite/perf/") for o in ops) == 45


def test_compiler_api_corpus_without_target_or_qemu_env():
    """Public corpus (compiler_api runner, no target/, no QEMU_ENVIRONMENT.json, no rebuild tool)."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        # Simulate a triton2rv checkout containing both a100c/ and ops/
        triton2rv = tmp / "triton2rv"
        (triton2rv / "a100c").mkdir(parents=True)
        corpus = triton2rv / "ops"
        for rel in ("suite/dev", "suite/perf", "harness/compiler_api"):
            (corpus / rel).mkdir(parents=True)
        (corpus / "README.md").write_text("Operators: suite/dev/*.py and suite/perf/*.py.\n")
        for rel in ("suite/dev/add.py", "suite/dev/sub.py", "suite/perf/gemm.py"):
            (corpus / rel).write_text("import triton\n\n@triton.jit\ndef k(x):\n    pass\n")
        (corpus / "harness" / "compiler_api" / "run_cases.py").write_text("# compiler_api runner\n")
        (corpus / "suite" / "manifest.json").write_text(json.dumps({
            "selected": 3, "dev": 2, "perf": 1, "cases_total": 6,
            "operators": [
                {"path": "suite/dev/add.py", "lane": "dev", "cases": 2},
                {"path": "suite/dev/sub.py", "lane": "dev", "cases": 2},
                {"path": "suite/perf/gemm.py", "lane": "perf", "cases": 2},
            ],
        }))
        # Provide target/ under --a100-prefix (as setup_target_docs.sh does)
        prefix = tmp / "a100-prefix"
        (prefix / "target" / "sources" / "images").mkdir(parents=True)
        for name in ("k3-cpu.md", "ime-v0.6.md"):
            (prefix / "target" / "sources" / name).write_text(f"# {name}\n")
        (prefix / "target" / "SOURCES.json").write_text("{}")

        select = tmp / "sel.txt"
        select.write_text("suite/dev/add.py\nsuite/perf/gemm.py\n")
        run = subprocess.run(
            [sys.executable, str(SCRIPT), "--name", "exp-public", "--corpus", str(corpus),
             "--parent", str(tmp), "--a100-prefix", str(prefix),
             "--select", str(select), "--check"],
            capture_output=True, text=True, timeout=600)
        assert run.returncode == 0, run.stdout[-2000:] + run.stderr[-2000:]
        out = run.stdout
        assert "added ops/harness/run_cases.py wrapper" in out
        assert "copied target specifications from" in out
        assert "2 operators (1 dev, 1 perf), 4 cases" in out
        assert "operator files: 2" in out and "gates passing: G0, G1, G2" in out

        project = tmp / "exp-public"
        shim_path = project / "ops" / "harness" / "run_cases.py"
        assert shim_path.is_file()
        # Shim must be importable (for opt_measure) without running main()
        import importlib.util
        spec = importlib.util.spec_from_file_location("_test_shim", shim_path)
        shim_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(shim_mod)
        for attr in ("load_operator", "cases", "audit_case", "stage_case", "compare_case"):
            assert callable(getattr(shim_mod, attr, None)), f"shim missing {attr}"
        assert (project / "target" / "sources" / "k3-cpu.md").is_file()
        assert (project / "target" / "sources" / "ime-v0.6.md").is_file()
        env_sh = (project / "a100_support" / "env.sh").read_text()
        assert str(prefix) in env_sh and "@A100_PREFIX@" not in env_sh
        assert "OPS_CATALOG_READONLY=1" in (project / ".env").read_text()
        manifest = json.loads((project / "ops" / "suite" / "manifest.json").read_text())
        assert manifest["selected"] == 2 and manifest["dev"] == 1 and manifest["perf"] == 1
        assert manifest["cases_total"] == 4
        chip = (project / "chip.md").read_text()
        assert "QEMU_ENVIRONMENT.json" not in chip
        assert "**UNKNOWN** Runtime `vlenb`" in chip
        assert str(triton2rv.resolve()) in (project / "KICKOFF.md").read_text()
        # Writing ops/catalog.json must not perturb evidence.tree_digest("ops")
        sys.path.insert(0, str(REPO))
        from compiler_agent import evidence
        before = evidence.tree_digest(project, "ops")
        (project / "ops" / "catalog.json").write_text('{"schema": "opslib-catalog/1"}\n')
        after = evidence.tree_digest(project, "ops")
        assert before == after


def test_the_shipped_starter_selection_is_20_operators():
    path = SCRIPT.parent / "selections" / "triton-ops-starter-20.txt"
    ops = [l for l in path.read_text().splitlines() if l.strip() and not l.startswith("#")]
    assert len(ops) == 20 and len(set(ops)) == 20
    assert sum(o.startswith("suite/dev/") for o in ops) == 15
    assert sum(o.startswith("suite/perf/") for o in ops) == 5


def test_an_existing_directory_is_refused():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        corpus = make_corpus(tmp)
        (tmp / "exp-demo").mkdir()
        run = subprocess.run([sys.executable, str(SCRIPT), "--name", "exp-demo",
                              "--corpus", str(corpus), "--parent", str(tmp)],
                             capture_output=True, text=True, timeout=120)
        assert run.returncode != 0 and "already exists" in run.stderr


if __name__ == "__main__":
    test_a_new_experiment_is_scaffolded_and_rehearses_its_initialization()
    test_a_selection_keeps_only_the_listed_operators()
    test_the_shipped_example_selection_is_the_200_operator_input()
    test_the_shipped_starter_selection_is_20_operators()
    test_compiler_api_corpus_without_target_or_qemu_env()
    test_an_existing_directory_is_refused()
    print("ok")
