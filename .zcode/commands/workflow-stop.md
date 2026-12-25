---
description: End a working period cleanly
---

1. If a delegation is in flight, let it finish and let the child file its own
   report. A failed command is work for the current coder, not a reason to end
   its attempt. Honor an explicit human stop; preserve available work without
   claiming completion. If a child ended without filing, confirm exit and use
   `/task-delegate`'s existing orphan recovery path. Never manufacture an
   implementation FAILED report for an interruption. Do not reclaim an active
   writer based on a wait timeout or silent files.
2. Record what is in flight through the existing state/report mechanisms and
   `docs/compiler-agent/PROGRESS.md`, including why work remains uncommitted.
   Do not create competing commits while a worker owns the project. State is recoverable from
   `docs/compiler-agent/` alone, and the conversation is never the record.
3. Call `workflow_cli` `audit-snapshot` so the next session starts from a snapshot
   rather than from a guess.
