"""A100 launch preparation preserves archives and execution requirements."""
import json
import os
import re
import subprocess
from pathlib import Path

from compiler_agent import target_material
from compiler_agent import audit_memory, debug_memory
from tests.test_target_material import archive

REPO = Path(__file__).resolve().parents[1]


def test_only_a100_templates_and_adapter_ship():
    assert [p.name for p in (REPO / "examples").iterdir() if p.is_dir()] == ["a100"]
    assert not (REPO / "adapters/gpu").exists()
    assert not (REPO / "adapters/cpu").exists()
    assert (REPO / "adapters/a100/adapter.py").is_file()
    assert "Required execution evidence: resources" in (REPO / "examples/a100/chip.md").read_text()


def test_shipped_knowledge_has_no_unrelated_backend_content():
    backend = re.compile(
        r"gpu|cuda|ptx|nvidia|simt|warp|\b(?:ncu|nsys|nvcc|cubin|wgmma|wmma|"
        r"mma|rocm|amdgpu|nvptx|cublas|cudnn|ctas?)\b|cuCtx|cuModule|cuMem|"
        r"sm_\d+|dram__|sm__|l1tex", re.IGNORECASE)
    directories = ("docs/compiler-knowledge", "skills", "agents", "workflows",
                   "adapters", "audit-memory", "debug-memory")
    for directory in directories:
        for path in (REPO / directory).rglob("*"):
            if path.is_file() and path.suffix in (".md", ".json", ".py"):
                match = backend.search(path.read_text())
                assert match is None, f"{path.relative_to(REPO)}: {match.group() if match else ''}"


def test_scope_cleanup_preserves_generic_memory_and_provenance():
    audit = audit_memory.load_memory(REPO, strict=True)
    debug = debug_memory.load(REPO, strict=True)
    entries = {entry["id"]: entry for entry in audit["entries"]}
    removed = {"AM0271", "AM0279", "AM0304", "AM0319", "AM0513"}
    assert removed.isdisjoint(entries)
    assert removed <= set(audit["retired_ids"])
    # Identity, legality, liveness, attribution and measurement lessons survive.
    assert {"AM0002", "AM0259", "AM0282", "AM0311", "AM0502"} <= entries.keys()
    assert "signed" in entries["AM0282"]["symptom_class"]
    assert re.fullmatch(r"git:[0-9a-f]{40}:audit-memory/memory.json",
                        audit["scope_cleanup"]["archive"])
    for entry in entries.values():
        source = entry["source"]
        assert not audit_memory.validate_entry(entry)
        if source["project"].startswith("project-sha256:"):
            assert re.fullmatch(r"project-sha256:[0-9a-f]{64}", source["project"])
            assert source["archive"] == audit["scope_cleanup"]["archive"] + "#" + entry["id"]
            assert entry["evidence"] == [source["archive"]]
    aliases = json.loads((REPO / "audit-memory/aliases.json").read_text())
    assert aliases == {key: audit[key] for key in ("version", "aliases", "retired_ids")}
    assert (REPO / "audit-memory/MEMORY.md").read_text() == audit_memory.render_memory(audit)
    assert (REPO / "debug-memory/MEMORY.md").read_text() == debug_memory.render_memory(debug)
    partial = next(entry for entry in debug["entries"] if entry["id"] == "DM0020")
    assert "operation-specific" in partial["fix"]
    assert re.fullmatch(r"git:[0-9a-f]{40}:debug-memory/memory.json#DM0020", partial["source"])


def test_project_preparation_copies_declared_searchable_pack(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "chip.md").write_text("# A100\nKnowledge profile: k3-a100\nRequired execution evidence: resources\n")
    row = archive(source)
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "README.md").write_text("Test corpus")
    (corpus / "add.py").write_text("result = 2 + 3\n")
    runtime = tmp_path / "runtime"
    executable = runtime / "server/agents/glm/zcode-agent"
    executable.parent.mkdir(parents=True)
    executable.write_text("#!/bin/sh\nexit 0\n")
    executable.chmod(0o755)
    project = tmp_path / "project"
    env = dict(os.environ, OPS=str(corpus), CHIP=str(source / "chip.md"),
               ZCODE_HOME=str(runtime), PREPARE_ONLY="1", PREPARE="",
               ENV_FILE=str(REPO / "examples/a100/.env"))
    result = subprocess.run(["bash", str(REPO / "docker/experiment.sh"), "a100", str(project)],
                            env=env, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Required execution evidence: resources" in (project / "chip.md").read_text()
    assert target_material.verify(project)["ok"]
    assert target_material.search(project, "destination overlap")[0]["id"] == row["id"]
    assert (project / "ops/add.py").read_text() == "result = 2 + 3\n"


def test_launcher_uses_a100_image_without_other_target_mounts(tmp_path):
    (tmp_path / ".env").write_text("CC=/verified/tool\n")
    command = 'source docker/lib.sh; REPO="$PWD"; workflow_read_project_env "$1"; workflow_image_tag; echo "args=$PROJECT_DEVICE_ARGS"'
    result = subprocess.run(["bash", "-c", command, "a100-test", str(tmp_path)], cwd=REPO,
                            capture_output=True, text=True, check=True)
    assert result.stdout.startswith("compiler-workflow-a100:")
    assert "args=\n" in result.stdout


def test_collection_sharding_has_no_device_backend():
    result = subprocess.run(["python3", "-m", "adapters.shard", "--help"], cwd=REPO,
                            capture_output=True, text=True, check=True)
    assert "--cores" in result.stdout
    assert "--gpus" not in result.stdout


def test_direct_launcher_rejects_an_unrelated_project_before_runtime_access(tmp_path):
    (tmp_path / "chip.md").write_text("# Other target\nKnowledge profile: other-target\n")
    (tmp_path / "ops").mkdir()
    result = subprocess.run(["bash", str(REPO / "docker/run.sh"), str(tmp_path)],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode != 0
    assert "k3-a100 profile" in result.stderr


def test_prepare_only_rejects_wrong_target_before_force_can_replace_project(tmp_path):
    source = tmp_path / "other.md"
    source.write_text("# Other\nKnowledge profile: unrelated\n")
    destination = tmp_path / "keep-project"
    destination.mkdir()
    sentinel = destination / "keep.txt"
    sentinel.write_text("existing delivery")
    env = dict(os.environ, CHIP=str(source), ENV_FILE=str(REPO / "examples/a100/.env"),
               OPS=str(tmp_path), PREPARE_ONLY="1", FORCE="1", ZCODE_HOME=str(tmp_path / "no-runtime"))
    result = subprocess.run(["bash", str(REPO / "docker/experiment.sh"), "a100", str(destination)],
                            env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode != 0
    assert "k3-a100 profile" in result.stderr
    assert sentinel.read_text() == "existing delivery"


def test_cli_init_has_the_same_target_scope_guard_as_launchers(tmp_path):
    import sys
    (tmp_path / "chip.md").write_text("# Other target\n")
    result = subprocess.run([sys.executable, "-m", "compiler_agent", "--root", str(tmp_path),
                             "--json", "init"], cwd=REPO, capture_output=True, text=True, timeout=10)
    assert result.returncode == 2
    assert "k3-a100" in result.stdout
    assert not (tmp_path / "docs/compiler-agent/PROJECT_STATE.json").exists()


def test_headless_launcher_finds_this_checkout_and_rejects_other_targets(tmp_path):
    (tmp_path / "chip.md").write_text("# Other target\n")
    env = {key: value for key, value in os.environ.items()
           if key not in ("COMPILER_WORKFLOW_HOME", "CHIP")}
    result = subprocess.run(["bash", str(REPO / "docker/run-workflow.sh"), str(tmp_path)],
                            env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode != 0
    assert "k3-a100 profile" in result.stderr
    assert "ModuleNotFoundError" not in result.stderr


def test_slash_command_states_a100_execution_and_retrieval_contract():
    text = (REPO / ".zcode/commands/compile-project.md").read_text()
    assert "k3-a100" in text
    assert "multi-core" in text
    assert "dynamic matrix-compute" in text
    assert "retrieval tools" in text
    assert "reused for other" not in text
