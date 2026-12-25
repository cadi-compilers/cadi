"""Project-side profile adapter for A100 compiler experiments.

The package is intentionally separate from the target-independent workflow
skills.  A project supplies a JSON configuration describing its own commands,
IR exports, pass trace and workload identity; this adapter only discovers and
normalises those declarations.

The module uses lazy exports so ``python -m adapters.a100.adapter`` does not
load the adapter twice and emit a runpy warning.
"""

__all__ = ["AdapterError", "A100ProfileAdapter", "load_config"]


def __getattr__(name: str):
    if name in __all__:
        from .adapter import AdapterError, A100ProfileAdapter, load_config

        return {"AdapterError": AdapterError, "A100ProfileAdapter": A100ProfileAdapter, "load_config": load_config}[name]
    raise AttributeError(name)
