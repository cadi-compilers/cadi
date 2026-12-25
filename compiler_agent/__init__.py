"""Orchestration for SpacemiT K3 A100 RISC-V compiler projects.

Projects supply a target description and operator corpus. The shipped profile,
role contracts and reusable knowledge support sourced RVV/IME requirements;
installed tools and measurements remain project facts. Generated compilers and
execution evidence live in separate project repositories.

The CLI and harness share persistence, capability scheduling, independent review,
computed G0..G9 gates and prepared full-regression evidence binding.
"""

from .model import (
    SCHEMA_VERSION,
    PHASES,
    GATE_SPECS,
    ProjectState,
    Task,
    Fact,
    Assumption,
    Decision,
    DesignIssue,
    DebugInput,
    DebugReport,
    DebugMemoryEntry,
    DebugInvocation,
)

__all__ = [
    "SCHEMA_VERSION",
    "PHASES",
    "GATE_SPECS",
    "ProjectState",
    "Task",
    "Fact",
    "Assumption",
    "Decision",
    "DesignIssue",
    "DebugInput",
    "DebugReport",
    "DebugMemoryEntry",
    "DebugInvocation",
]
