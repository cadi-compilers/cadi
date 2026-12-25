"""Agent registry.

Agents are role *contracts* (``agents/*.md``) plus a capability declaration.
The registry is intentionally separate from task definitions: the scheduler
binds a task to any agent that advertises the required capability, which is what
makes tasks reusable across agents, models and retries.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

from .scheduler import AgentSpec

DEFAULT_AGENTS: List[Dict[str, object]] = [
    {"id": "breaker", "capabilities": ["attack"], "read_only": False,
     "description": "Writes legal challenges for one grouped repair."},
    {"id": "planner", "capabilities": ["planning"], "read_only": False,
     "description": "Designs the compiler architecture, owns the plan and the replan loop."},
    {"id": "reviewer", "capabilities": ["review"], "read_only": True,
     "description": "Independently audits facts, plan, interfaces and acceptance criteria."},
    {"id": "coder", "capabilities": ["coding"], "read_only": False,
     "description": "Implements exactly one task, tests it, reports evidence."},
    {"id": "debugger", "capabilities": ["debugging"], "read_only": False,
     "description": "Reproduces a failure, finds the first incorrect stage, reports root cause."},
    {"id": "integrator", "capabilities": ["integration", "validation"], "read_only": False,
     "description": "Merges results, runs regression, detects interface drift."},
    {"id": "optimizer", "capabilities": ["optimization"], "read_only": False,
     "description": "Owns a delegated performance gap from diagnosis and implementation "
                    "through comparable measurement and full input regression."},
    {"id": "auditor", "capabilities": ["audit"], "read_only": False,
     "description": "Owns the run: the optimization objective, stop takeover and "
                    "the completion health-check; advisory only."},
]


def _parse_frontmatter(text: str) -> Dict[str, object]:
    if not text.startswith("---"):
        return {}
    lines = text.splitlines()
    close = None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            close = i
            break
    if close is None:
        return {}
    meta: Dict[str, object] = {}
    for line in lines[1:close]:
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        value = value.strip()
        if value.startswith("[") and value.endswith("]"):
            items = [v.strip().strip("'\"") for v in value[1:-1].split(",")]
            meta[key] = [v for v in items if v]
        elif value.lower() in ("true", "false"):
            meta[key] = value.lower() == "true"
        else:
            meta[key] = value.strip("'\"")
    return meta


def load_agents(root: Path | str) -> List[AgentSpec]:
    """Load ``agents/*.md``; fall back to the built-in defaults."""
    base = Path(root) / "agents"
    specs: List[AgentSpec] = []
    if base.is_dir():
        for path in sorted(base.glob("*.md")):
            meta = _parse_frontmatter(path.read_text())
            caps = meta.get("capabilities") or ["coding"]
            if isinstance(caps, str):
                caps = [c.strip() for c in caps.split(",") if c.strip()]
            specs.append(
                AgentSpec(
                    id=str(meta.get("id") or path.stem),
                    capabilities=list(caps),  # type: ignore[arg-type]
                    read_only=bool(meta.get("read_only", False)),
                    description=str(meta.get("description") or ""),
                    contract=str(path),
                )
            )
    if not specs:
        specs = [AgentSpec(**a) for a in DEFAULT_AGENTS]  # type: ignore[arg-type]
    return specs


def find(specs: List[AgentSpec], agent_id: str) -> Optional[AgentSpec]:
    for s in specs:
        if s.id == agent_id:
            return s
    return None
