"""Independent host reference for the quickstart corpus; no candidate execution.

The project compiler reads kernels/*.py. This script never imports those files
or Triton. It emits deterministic inputs and expected outputs for an external
comparison harness, not for the generated executable.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def cases():
    return json.loads((ROOT / "cases.json").read_text())["cases"]


def int32(value):
    return (value + (1 << 31)) % (1 << 32) - (1 << 31)


def add_reference(a, b):
    return [int32(x + y) for x, y in zip(a, b)]


def matmul_reference(a, b, m, n, k):
    return [sum(a[row * k + inner] * b[inner * n + col]
                for inner in range(k))
            for row in range(m) for col in range(n)]


def evaluate(case):
    if case["operator"] == "add":
        size, = case["shape"]
        a = [i % 5 - 2 for i in range(size)]
        b = [(i * 3) % 7 - 3 for i in range(size)]
        result = add_reference(a, b)
    elif case["operator"] == "matmul":
        m, n, k = case["shape"]
        # Small integers are exactly representable in float16. Their products
        # and all sums in these cases are also exactly representable in float32.
        a = [float(i % 5 - 2) for i in range(m * k)]
        b = [float((i * 3) % 7 - 3) for i in range(k * n)]
        result = matmul_reference(a, b, m, n, k)
    else:
        raise ValueError("unknown reference operator")
    return {"case": case, "inputs": {"A": a, "B": b}, "expected": result}


def self_check():
    assert add_reference([1, -2, (1 << 31) - 1], [2, 2, 1]) == [3, 0, -(1 << 31)]
    assert matmul_reference([1., 2., 3., 4.], [5., 6., 7., 8.], 2, 2, 2) == [19., 22., 43., 50.]
    rows = cases()
    assert len(rows) == 5 and len({row["id"] for row in rows}) == 5
    for row in rows:
        payload = evaluate(row)
        expected_size = row["shape"][0] if row["operator"] == "add" else row["shape"][0] * row["shape"][1]
        assert len(payload["expected"]) == expected_size
    print("Reference self-check passed: 2 operators, 5 cases")
    print("No generated compiler, RISC-V executable or QEMU execution was used")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--self-check", action="store_true")
    choice.add_argument("--case", help="case id from cases.json")
    choice.add_argument("--manifest", action="store_true")
    args = parser.parse_args()
    if args.self_check:
        self_check()
    elif args.manifest:
        print(json.dumps({"schema": "input-regression/v1", "cases": [
            dict(row, group="quickstart") for row in cases()]}, indent=2))
    else:
        row = next((row for row in cases() if row["id"] == args.case), None)
        if row is None:
            parser.error("unknown case id")
        print(json.dumps(evaluate(row)))


if __name__ == "__main__":
    main()
