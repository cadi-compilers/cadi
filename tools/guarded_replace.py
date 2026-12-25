#!/usr/bin/env python3
"""Asserted text replacement for bulk source edits.

A shell one-liner such as
``python -c "Path(f).write_text(Path(f).read_text().replace(old, new))"``
silently no-ops when ``old`` does not match, and a no-op looks exactly like a
fix: the run re-tests unchanged source and the same failure returns.  The bash
guard already blocks that raw pattern; this wrapper is the escape hatch for a
legitimate bulk edit, and it refuses the silent case: it reports how many files
and occurrences changed and exits non-zero when none did.

Usage::

    guarded_replace.py --old OLD --new NEW FILE [FILE ...]
    guarded_replace.py --old OLD --new NEW --root DIR --glob '*.py'
    guarded_replace.py --old OLD --new NEW --root DIR --glob '*.py' --dry-run
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

#: Exit code for a replacement that matched nothing (a silent no-op).
NO_MATCH_EXIT = 3
#: Exit code for a bad invocation (missing input, empty --old, --old == --new).
BAD_USAGE_EXIT = 2


def replace_text(text: str, old: str, new: str) -> Tuple[str, int]:
    """Return ``(new_text, occurrences)`` without touching the disk."""
    count = text.count(old)
    if count == 0:
        return text, 0
    return text.replace(old, new), count


def replace_in_file(path: Path, old: str, new: str, *, dry_run: bool = False) -> int:
    """Replace in one file; return the number of occurrences changed."""
    text = path.read_text()
    updated, count = replace_text(text, old, new)
    if count and not dry_run:
        path.write_text(updated)
    return count


def collect(root: Path, pattern: str) -> List[Path]:
    """Every file under ``root`` matching ``pattern``, deterministically ordered."""
    return sorted(path for path in root.rglob(pattern) if path.is_file())


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--old", required=True, help="exact text to replace")
    parser.add_argument("--new", required=True, help="replacement text")
    parser.add_argument("--root", default=".", help="search root for --glob")
    parser.add_argument("--glob", default="", help="recursive glob (for example '*.py')")
    parser.add_argument("--dry-run", action="store_true",
                        help="report what would change without writing")
    parser.add_argument("files", nargs="*",
                        help="explicit files (used when --glob is not given)")
    args = parser.parse_args(argv)

    if args.old == args.new:
        print("refusing a no-op replacement (--old == --new)", file=sys.stderr)
        return BAD_USAGE_EXIT
    if args.old == "":
        print("refusing an empty --old (it would match everywhere)", file=sys.stderr)
        return BAD_USAGE_EXIT

    if args.glob:
        paths = collect(Path(args.root), args.glob)
    elif args.files:
        paths = [Path(name) for name in args.files]
    else:
        print("give explicit files or --glob", file=sys.stderr)
        return BAD_USAGE_EXIT

    changed_files = 0
    occurrences = 0
    for path in paths:
        if not path.exists():
            print(f"missing: {path}", file=sys.stderr)
            return BAD_USAGE_EXIT
        count = replace_in_file(path, args.old, args.new, dry_run=args.dry_run)
        if count:
            changed_files += 1
            occurrences += count
            print(f"{'would change' if args.dry_run else 'changed'} {path} ({count})")

    if not occurrences:
        print("no file contained --old: the replacement is a NO-OP "
              "(this is exactly the silent failure the guard blocks)", file=sys.stderr)
        return NO_MATCH_EXIT
    verb = "would change" if args.dry_run else "changed"
    print(f"{verb} {occurrences} occurrence(s) in {changed_files} file(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
