"""An experiment's inputs: the corpus is named, the kickoff is generic.

A new experiment once took its corpus from a default directory that held a
different corpus (923 operators instead of the 500 the run was meant for),
and the kickoff it copied carried a second, hand-written copy of the corpus's
paths and counts that had gone stale for the next corpus.  The launcher now
requires the corpus, records where it came from, and assembles the kickoff
from the canonical order plus the target's addendum; the canonical order names
no corpus file.

Run without pytest:  python -m tests.test_experiment_inputs
Run with pytest:     pytest tests/test_experiment_inputs.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

TARGETS = ("a100",)


def test_the_corpus_is_required_and_recorded():
    script = (REPO / "docker" / "experiment.sh").read_text()
    assert '"$HOME/ops"' not in script and "$HOME/ops}" not in script, \
        "experiment.sh guesses the corpus again"
    assert 'OPS="${OPS:-}"' in script and "OPS is required" in script
    assert "CORPUS_SOURCE.json" in script, "the corpus source is not recorded"
    assert "exactly one top-level directory" in script, "archives are not checked"


def test_the_kickoff_is_the_order_plus_the_target_addendum():
    script = (REPO / "docker" / "experiment.sh").read_text()
    assert 'KICKOFF_TARGET="${KICKOFF_TARGET-$EXAMPLE/KICKOFF.target.md}"' in script
    assert 'cat "$KICKOFF_TARGET"' in script
    for target in TARGETS:
        addendum = REPO / "examples" / target / "KICKOFF.target.md"
        assert addendum.is_file(), f"{target} has no kickoff addendum"
        assert "### The bar" in addendum.read_text(), f"{target}'s addendum sets no bar"
    assert (REPO / "docker" / "KICKOFF_FULL.md").read_text().rstrip().endswith(
        "and this corpus release."), "the order no longer ends at the addendum seam"


def test_the_canonical_kickoff_names_no_corpus_file_or_count():
    text = (REPO / "docker" / "KICKOFF_FULL.md").read_text()
    paths = re.findall(r"`ops/[A-Za-z_][^`]*`", text)
    assert not paths, f"the kickoff names corpus files: {paths[:5]}"
    for stale in ("manifest.json", "API_INVENTORY", "workload.json", "bench/"):
        assert stale not in text, f"the kickoff names a corpus artifact: {stale}"


def test_a100_template_avoids_unverified_host_preparation():
    script = (REPO / "docker/experiment.sh").read_text()
    assert '"$EXAMPLE/prepare-project.sh"' in script
    chip = (REPO / "examples/a100/chip.md").read_text()
    assert "UNKNOWN" in chip
    assert "Required execution evidence: resources" in chip
    assert not (REPO / "examples/a100/prepare-project.sh").exists()


def test_an_experiment_gets_its_own_runtime_and_model():
    script = (REPO / "docker" / "experiment.sh").read_text()
    assert 'OWN_RUNTIME="$HOME/zcode-runtimes/$(basename "$PROJECT")"' in script
    assert 'ZCODE_MODEL="${ZCODE_MODEL-GLM-5.3\\$max}"' in script
    for launcher in ("run.sh", "resume.sh"):
        text = (REPO / "docker" / launcher).read_text()
        assert '"$HOME/zcode-runtimes/$(basename "$PROJECT")"' in text, \
            f"{launcher} no longer finds the project's own runtime"
    entry = (REPO / "docker" / "entrypoint.sh").read_text()
    assert 'elif [ -f "$SIDE" ]; then' in entry, "the model choice is not sticky"


def test_the_model_selection_lands_where_the_runtime_reads_it():
    import json, subprocess, tempfile
    tmp = Path(tempfile.mkdtemp(prefix="wf-model-"))
    src, side = tmp / "provider_config.json", tmp / "side.json"
    src.write_text(json.dumps({"config": {"providerOrder": ["bigmodel-api"]}}))
    subprocess.run([sys.executable, str(REPO / "docker" / "model_selection.py"),
                    str(src), str(side), "GLM-5.3$max"], check=True)
    cfg = json.loads(side.read_text())
    want = {"providerId": "bigmodel-api", "modelId": "GLM-5.3",
            "options": {"reasoningLevel": "max"}}
    assert cfg["config"]["defaultModelSelection"] == want
    # A top-level copy makes the provider runtime fail model creation.
    assert "defaultModelSelection" not in cfg


def test_a_project_keeps_the_image_it_started_on():
    run = (REPO / "docker" / "run.sh").read_text()
    assert 'IMAGE_RECORD="$PROJECT/.zcode-attempts/workflow-image"' in run
    assert "WORKFLOW_UPGRADE" in run and "export WORKFLOW_ALLOW_STALE_IMAGE=1" in run
    resume = (REPO / "docker" / "resume.sh").read_text()
    assert 'export WORKFLOW_IMAGE="${WORKFLOW_IMAGE:-$(workflow_image_tag)}"' not in resume, \
        "resume.sh pins the tree's tag again and bypasses the project's record"
    lib = (REPO / "docker" / "lib.sh").read_text()
    assert "rev-parse --abbrev-ref HEAD" in lib, "the image tag no longer follows the branch"


def test_resume_uses_supervisor_defaults_and_preserves_explicit_budgets(tmp_path):
    import os
    import subprocess
    from compiler_agent import supervisor
    root = tmp_path / "project"
    (root / "docs/compiler-agent").mkdir(parents=True)
    (root / "docs/compiler-agent/PROJECT_STATE.json").write_text("{}")
    (root / "ops").mkdir()
    runtime = tmp_path / "runtime"
    executable = runtime / "server/agents/glm/zcode-agent"
    executable.parent.mkdir(parents=True)
    executable.write_text("#!/bin/sh\nexit 0\n")
    executable.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith("WORKFLOW_ATTEMPT_")}
    env.update(DRY_RUN="1", ZCODE_HOME=str(runtime))
    command = ["bash", str(REPO / "docker/resume.sh"), str(root)]
    default = subprocess.run(command, env=env, text=True, capture_output=True, check=True)
    assert f"timeout={supervisor.ATTEMPT_TIMEOUT_SECONDS}" in default.stdout
    assert f"stall={supervisor.ATTEMPT_STALL_SECONDS}" in default.stdout
    assert f"progress={supervisor.ATTEMPT_PROGRESS_SECONDS}" in default.stdout
    env.update(WORKFLOW_ATTEMPT_TIMEOUT="123", WORKFLOW_ATTEMPT_STALL="456",
               WORKFLOW_ATTEMPT_PROGRESS="0")
    explicit = subprocess.run(command, env=env, text=True, capture_output=True, check=True)
    assert "timeout=123 stall=456 progress=0" in explicit.stdout


def main() -> int:
    from tests.runner import run
    return run(globals())


if __name__ == "__main__":
    raise SystemExit(main())
