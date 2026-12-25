"""Declared operator scope and compatibility of historical workload records."""

from __future__ import annotations

from unittest import TestCase
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from compiler_agent.engine import WorkflowError                # noqa: E402
from tests.test_repair_rounds import _implementing    # noqa: E402

KERNEL = '''
import kitlib as k
from kitlib import lang as kl

def reference(x):
    return k.host_only(x)

@k.compile
def kern(x, y, n: kl.constexpr):
    v = kl.{op}(x, mask=None)
{extra}
'''


def _op(op: str, extra: str = "") -> str:
    return KERNEL.format(op=op, extra=extra)


def _with_corpus():
    eng = _implementing()
    ops = eng.ws.artifact(eng.state.inputs.get("ops", "ops")) / "g" / "operators"
    ops.mkdir(parents=True, exist_ok=True)
    for name, op in (("one", "load"), ("two", "store"), ("three", "load")):
        (ops / f"{name}.py").write_text(_op(op))
    return eng


def test_operator_glob_must_match_declared_files():
    eng = _with_corpus()
    with TestCase().assertRaises(WorkflowError, msg="a glob that matches nothing was recorded"):
        eng.record_operator_glob("*/nothing/*.py")


def test_the_declarations_survive_a_corpus_rescan():
    eng = _with_corpus()
    eng.record_operator_glob("*/operators/*.py")
    legacy = {"file": "DEV_SET.json", "corpus_digest": "historical"}
    eng.state.workload["dev_set"] = legacy
    eng.save()
    eng.ingest_ops()
    restored = type(eng)(eng.ws.root, vcs_enabled=False)
    assert restored.state.workload["dev_set"] == legacy
    assert restored.state.workload["operator_glob"] == "*/operators/*.py"


def main() -> int:
    from tests.runner import run
    return run(globals())


def test_the_scan_counts_only_the_declared_operators():
    eng = _with_corpus()
    ops = eng.ws.artifact(eng.state.inputs.get("ops", "ops"))
    (ops / "harness").mkdir()
    (ops / "harness" / "runner.py").write_text("import argparse\nargparse.ArgumentParser()\n")
    everything = eng.ingest_ops()["operator_files"]
    assert eng.state.workload["operator_scope"] == "every-python-file"
    eng.record_operator_glob("g/operators/*.py, nothing/*.py")
    scanned = eng.ingest_ops()
    assert scanned["operator_scope"] == "declared"
    assert scanned["operator_files"] == 3 < everything
    assert "argparse.ArgumentParser" not in scanned["observed_sample"]
    assert scanned["operator_glob"] == "g/operators/*.py, nothing/*.py"
    for bad in ("g/operators/*.py,", "../x/*.py,g/*.py", "/abs/*.py"):
        try:
            eng.record_operator_glob(bad)
        except WorkflowError:
            continue
        raise AssertionError(f"accepted {bad!r}")


if __name__ == "__main__":
    raise SystemExit(main())
