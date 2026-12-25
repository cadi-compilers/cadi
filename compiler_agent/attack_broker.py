"""Private challenge broker, invoked by a trusted controller over standard input.

Run under a separate account/service inaccessible to workers. Neither private
configuration nor this service's environment may be inherited by child workers.
This module provides storage and execution, not account/container isolation.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import signal
import time
import subprocess
from pathlib import Path

from .handoff import _atomic_write_text
from .regression import program_identity
from .processes import run_bounded


def _write(path, value):
    _atomic_write_text(path, json.dumps(value, indent=2) + "\n")


class Broker:
    def __init__(self, directory):
        self.deadline = None
        self.directory = Path(directory).resolve()
        self.config = json.loads((self.directory / "config.json").read_text())
        for name in ("reference", "candidate", "original"):
            command = self.config.get(name)
            if (not isinstance(command, list) or not command
                    or any(not isinstance(x, str) for x in command)
                    or not any(("{id}" if name == "original" else "{case}") in x for x in command)):
                raise ValueError("private command must be an argument list containing {case}")
        timeout = self.config.get("timeout_s")
        if type(timeout) not in (int, float) or not 0 < timeout <= 3600:
            raise ValueError("private case timeout must be positive and bounded")

    def _execute(self, name, case, project):
        args = [s.replace("{case}", str(case)).replace("{id}", str(case)).replace("{project}", str(project))
                for s in self.config[name]]
        remaining = self.deadline - time.monotonic() if self.deadline is not None else None
        if remaining is not None and remaining <= 0:
            raise ValueError("private request budget exhausted")
        timeout = min(self.config["timeout_s"], remaining) if remaining is not None else self.config["timeout_s"]
        try:
            # No reference output is retained or returned to the controller.
            proc = run_bounded(args, cwd=project, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  timeout=timeout)
        except subprocess.TimeoutExpired:
            if remaining is not None and remaining <= self.config["timeout_s"]:
                raise ValueError("private request budget exhausted")
            if name == "reference":
                raise ValueError("reference execution timed out; question remains unverified")
            return "failed"
        if proc.returncode == 0:
            return "passed"
        if name == "reference" and proc.returncode == 1:
            return "invalid"
        if name in ("candidate", "original") and proc.returncode == 1:
            return "failed"
        raise ValueError("execution infrastructure failed; do not score as a case result")

    def _sealed(self, folder, row):
        path = folder / (row["id"] + row.get("suffix", ".case"))
        if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != row["sha256"]:
            raise ValueError("private challenge seal changed")
        return path

    def handle(self, request):
        budget = request.get("budget_s")
        if budget is not None and (type(budget) not in (int, float) or not 0 < budget < float("inf")):
            raise ValueError("request budget must be positive and finite")
        self.deadline = time.monotonic() + budget if budget is not None else None
        if request.get("action") == "probe":
            return {"schema": "attack-broker/v1", "ready": True}
        token = request.get("token", "")
        if not isinstance(token, str) or len(token) != 64 or any(c not in "0123456789abcdef" for c in token):
            raise ValueError("invalid group token")
        project = Path(request["project"]).resolve()
        if self.directory == project or project in self.directory.parents:
            raise ValueError("private broker storage must be outside the project")
        folder = self.directory / token
        folder.mkdir(mode=0o700, exist_ok=True)
        state_path = folder / "state.json"
        action = request["action"]
        if action == "admit":
            sources = request["cases"]
            request_hash = hashlib.sha256(json.dumps(sources, sort_keys=True).encode()).hexdigest()
            if state_path.exists():
                state = json.loads(state_path.read_text())
                if state["request_hash"] != request_hash and not request.get("recover"):
                    raise ValueError("cannot replace a sealed attack")
                if request.get("private_report"):
                    state["last_private_report"] = request["private_report"]
                    _write(state_path, state)
                return dict(state["admission"], reused=True,
                            delivered=state["admission"]["valid"] + state["admission"]["invalid"])
            rows, invalid = [], 0
            for i, item in enumerate(sources):
                ident = f"C{i:03d}"
                suffix = item.get("suffix", ".case")
                if not isinstance(suffix, str) or not re.fullmatch(r"\.[A-Za-z0-9]{1,12}", suffix):
                    raise ValueError("invalid challenge suffix")
                path = folder / (ident + suffix)
                _atomic_write_text(path, item["source"])
                if self._execute("reference", path, project) != "passed":
                    invalid += 1
                    path.unlink()
                    continue
                rows.append({"id": ident, "suffix": suffix, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
            random.SystemRandom().shuffle(rows)
            hidden_count = min(int(len(rows) * .8), max(0, len(rows) - 1))
            for i, row in enumerate(rows):
                row["lane"] = "hidden" if i < hidden_count else "visible"
            visible = [{"id": r["id"], "suffix": r["suffix"], "source": self._sealed(folder, r).read_text()}
                       for r in rows if r["lane"] == "visible"]
            admission = {"valid": len(rows), "invalid": invalid, "visible": visible}
            _write(state_path, {"request_hash": request_hash, "cases": rows,
                                "admission": admission, "originals": request.get("originals", []),
                                "private_report": request.get("private_report", {}), "checks": {}})
            return admission
        if action not in ("check", "check-result"):
            raise ValueError("unknown private broker action")
        state = json.loads(state_path.read_text())
        round_no = request["round"]
        if type(round_no) is not int or round_no not in (1, 2):
            raise ValueError("only two repair checks are allowed")
        cache_key = str(round_no)
        if action == "check-result":
            previous = state["checks"].get(cache_key)
            if previous is None:
                return {"found": False}
            return dict(previous, found=True)
        if cache_key in state["checks"]:
            previous = state["checks"][cache_key]
            if previous["program"] != request["program"]:
                raise ValueError("cannot replace a recorded repair check")
            return previous["reply"]
        if round_no == 2 and "1" not in state["checks"]:
            raise ValueError("first repair check is missing")
        if program_identity(project) != request["program"]:
            raise ValueError("program identity changed before checks")
        counts = {lane: {"total": 0, "failed": 0} for lane in ("visible", "hidden", "original")}
        reveal = []
        for row in state["cases"]:
            path = self._sealed(folder, row)
            result = self._execute("candidate", path, project)
            self._sealed(folder, row)
            counts[row["lane"]]["total"] += 1
            counts[row["lane"]]["failed"] += result == "failed"
            if result == "failed" and row["lane"] == "hidden" and round_no == 1:
                reveal.append({"id": row["id"], "suffix": row["suffix"], "source": path.read_text()})
        for ident in state["originals"]:
            result = self._execute("original", ident, project)
            counts["original"]["total"] += 1
            counts["original"]["failed"] += result == "failed"
        # Reveal failed hidden questions only when a second round is warranted.
        hidden = counts["hidden"]
        retry = round_no == 1 and ((hidden["total"] and hidden["failed"] / hidden["total"] > .2)
                                   or counts["visible"]["failed"] or counts["original"]["failed"])
        reply = {"counts": counts, "reveal": reveal if retry else []}
        if program_identity(project) != request["program"]:
            raise ValueError("program identity changed during checks")
        state["checks"][cache_key] = {"program": request["program"], "reply": reply}
        _write(state_path, state)
        return reply


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--private-dir", required=True)
    args = parser.parse_args()
    import sys
    def cancel(signum, frame):
        raise InterruptedError("private broker cancelled")
    signal.signal(signal.SIGTERM, cancel)
    try:
        reply = Broker(args.private_dir).handle(json.load(sys.stdin))
    except Exception:
        # Keep private paths, commands and execution output off public channels.
        print("private broker request failed", file=sys.stderr)
        return 1
    print(json.dumps(reply))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
