#!/usr/bin/env python3
"""Exercise documented CLI initialization in a temporary K3 A100 project."""
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    with tempfile.TemporaryDirectory(prefix='compiler-workflow-smoke-') as directory:
        project = Path(directory)
        (project / 'chip.md').write_text((ROOT / 'examples/a100/chip.md').read_text())
        shutil.copytree(ROOT / 'examples/a100/quickstart/ops', project / 'ops',
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        env = dict(os.environ, COMPILER_WORKFLOW_HOME=str(ROOT),
                   PYTHONPATH=str(ROOT))
        def run(*arguments):
            result = subprocess.run([sys.executable, '-m', 'compiler_agent', '--root',
                                     str(project), '--json', *arguments], cwd=project,
                                    env=env, capture_output=True, text=True, check=True)
            return json.loads(result.stdout)
        subprocess.run([sys.executable, 'ops/reference.py', '--self-check'],
                       cwd=project, env=env, check=True, timeout=30)
        manifest = subprocess.run([sys.executable, 'ops/reference.py', '--manifest'],
                                  cwd=project, env=env, capture_output=True,
                                  text=True, check=True, timeout=30)
        assert len(json.loads(manifest.stdout)['cases']) == 5
        run('init', '--project', 'smoke', '--chip', 'chip.md', '--ops', 'ops')
        run('operator-set', '--glob', 'kernels/*.py', '--source', 'ops/README.md')
        run('ingest-chip')
        run('ingest-ops')
        run('status')
        run('next')
        state = json.loads((project / 'docs/compiler-agent/PROJECT_STATE.json').read_text())
        assert state['inputs']['target_scope'] == 'k3-a100'
        assert state['acceptance_scope'] == 'correctness_only'
        assert state['workload']['operator_files'] == 2
        assert state['workload']['operator_scope'] == 'declared'
        assert state['phase'] != 'DONE'
        assert not (project / 'compiler_agent').exists()
        print('CLI smoke passed: reference, init, operator-set, ingest-chip, ingest-ops, status, next')
        print('No model, generated compiler or target execution was used')


if __name__ == '__main__':
    main()
