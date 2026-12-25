---
description: Delegate the architecture review to a fresh read-only reviewer
---

The manager never approves its own plan.

1. Call `workflow_dispatch` (kind `review`). The engine persists the review package (the
   largest in the workflow — the architecture document, the contract, the
   execution model, **every task's full contract**, the recorded evidence and
   the workload inventory) and returns a small directive:

   ``
   {target, gate, agent_call: {...}, input_path, system_path, prompt_path, on_return}
   ``

2. Call the Agent tool with `agent_call` exactly as returned, then wait for
   the child as the `workflow-manager` skill's Loop describes. No polling: a
   wait timeout is not an event, the child is still running.

3. **The child files its own result**, so you do not relay it and cannot
   change it. When it returns its one line, read what the engine recorded and
   act on that.

   The verdict is recorded **verbatim**: a `REQUEST_CHANGES` cannot be
   softened into a `PASS`, and now that the reviewer files it there is nobody
   between the reviewer and the engine who could. The findings and
   `required_changes` are in `docs/compiler-agent/REVIEW_REPORTS/`; a
   `REQUEST_CHANGES` calls for manager-defined revision work — `/plan-revise`. Never edit the plan yourself.

4. The engine refuses a verdict whose subject changed since the reviewer read
   it — the architecture, the contract, or any task's contract. That is not an
   error to retry around: re-run the review against what is actually there.
