"""Shared architecture artifact fixtures for behavioral checks."""
import json

from compiler_agent import architecture as architecture_mod, gates as gates_mod
from compiler_agent.engine import Engine


def _constraints(eng: Engine) -> dict:
    return json.loads((eng.ws.root / architecture_mod.ARTIFACT).read_text())


def _write_constraints(eng: Engine, data: dict) -> None:
    (eng.ws.root / architecture_mod.ARTIFACT).write_text(json.dumps(data))


def _g3_check(eng: Engine, name: str) -> dict:
    gates_mod.refresh(eng.state, eng.ws)
    for check in gates_mod.diagnostic_gate("G3", eng.state, eng.ws).checks:
        if check["name"] == name:
            return check
    raise AssertionError(f"G3 has no check named {name!r}")
