"""Bounded command execution with cleanup of the command's process group."""
from __future__ import annotations

import os
import signal
import subprocess


def _stop_group(proc, *, graceful=False):
    try:
        os.killpg(proc.pid, signal.SIGTERM if graceful else signal.SIGKILL)
    except ProcessLookupError:
        return
    if graceful:
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        # The leader may exit before its descendants. Always kill the group.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def run_bounded(args, *, timeout, input=None, **kwargs):
    """Return CompletedProcess; on timeout/cancellation stop all descendants.

    The command runs in its own session. A cooperative broker receives TERM
    first so it can clean up runner sessions before its own group is killed.
    Background descendants are also cleaned up after a successful command.
    """
    with subprocess.Popen(args, start_new_session=True, **kwargs) as proc:
        try:
            stdout, stderr = proc.communicate(input=input, timeout=timeout)
            return subprocess.CompletedProcess(args, proc.returncode, stdout, stderr)
        except BaseException:
            _stop_group(proc, graceful=True)
            raise
        finally:
            _stop_group(proc)
            proc.wait()
