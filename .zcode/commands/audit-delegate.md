---
description: Delegate an audit (drive / stop / completion) to a fresh read-only child
---

1. Call `workflow_dispatch` (kind `audit`) with the trigger (`drive`, `stop` or
   `completion`). The engine assembles the bounded package — the trigger, the
   objective, the recorded evidence and the ranked cross-project defect
   memory — and returns a small directive.

2. Call the Agent tool with `agent_call` exactly as returned, then wait for
   the child as the `workflow-manager` skill's Loop describes. No polling: a
   wait timeout is not an event, the child is still running.

3. **The child files its own result**, so you do not relay it and cannot
   change it. When it returns its one line, read what the engine recorded and
   act on that.

   The audit is **advisory**: its recommendation (`CONTINUE` / `CHANGE_PLAN` /
   `BLOCKED`) is recorded, and it does not move the phase by itself. Record a
   plan change as a fact or a decision; a change to the plan itself is a
   planning task to delegate.

4. `trigger=completion` writes an advisory health-check report. It does not
   block G8/G9, add required cases or extend the repair loop.
