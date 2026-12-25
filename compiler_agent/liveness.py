"""Attempt liveness: is *this* attempt alive, not is the machine busy.

The first watchdog asked "what is the newest of the project state file and
every session file on the machine".  Every child of every run writes a
session file into the same machine-wide directory, so a sibling run's
activity kept a stuck attempt alive indefinitely -- and with two runs on one
machine, *neither* run's stall detection could ever fire.  The rule tested
whether anything was happening anywhere, not whether this attempt still
lived.

The scope here is the **project tree** (which only this run's manager and
children write) plus **session files the launcher explicitly attributes to
this attempt** (recorded at attempt start and passed in).  The tree scan
excludes ``.git`` and ``.zcode-attempts``: the watchdog itself writes there,
and its own bookkeeping must not keep it alive.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Iterable, Union

#: Watchdog bookkeeping must not count as life: the attempt recordings and
#: the repository's own metadata change when the *supervisor* writes, not
#: when the run works.
EXCLUDED_DIRNAMES = frozenset({".git", ".zcode-attempts"})


def activity_age(project_root: Union[Path, str],
                 *, session_paths: Iterable[Union[Path, str]] = (),
                 now: Union[float, None] = None) -> float:
    """Seconds since the newest evidence that this attempt is alive.

    The project tree is walked (skipping the excluded directories), then the
    explicitly passed session paths -- a launcher that recorded this
    attempt's own session files passes exactly those, never a shared
    directory.  A file only this run's children write (a source file, a
    ledger) refreshes the age; a sibling project's tree and a stranger's
    session file cannot, because they are not in either scope.

    Returns ``0.0`` when nothing can be read: an unreadable tree means
    "cannot prove liveness", which a stall rule must treat as alive rather
    than kill a working attempt for an I/O hiccup.
    """
    root = Path(project_root)
    newest = 0.0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in EXCLUDED_DIRNAMES]
        for name in filenames:
            try:
                newest = max(newest,
                             os.stat(os.path.join(dirpath, name)).st_mtime)
            except OSError:
                continue
    for raw in session_paths:
        try:
            newest = max(newest, Path(raw).stat().st_mtime)
        except OSError:
            continue
    if newest == 0.0:
        # Nothing could be read (an absent root, an unreadable tree).  The
        # caller is a watchdog: "cannot prove liveness" must not become
        # "prove death", or an I/O hiccup kills a working attempt.
        return 0.0
    current = time.time() if now is None else float(now)
    return max(0.0, current - newest)
