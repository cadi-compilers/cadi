---
description: Organize and delegate revision work after an architecture review
---

Read `workflow_status` for the current review findings, budget
and `advance_to`. An outstanding review still forbids implementation.

1. When guidance calls for revision, use `workflow_advance` to move from
   PLAN_REVIEW to PLANNING. Read the review's `required_changes` and report
   references. The manager submits concrete planning work through
   `workflow_task` (op `submit`), with acceptance, tests and attempt allocation.
   Reuse or amend existing work; wait for an in-flight revision instead of
   creating a duplicate. The engine does not generate a revision task.
2. Delegate the selected task through `/task-delegate <task-id>`. The planning
   worker revises architecture contracts and the task definitions it owns.
   The manager does not implement compiler changes itself.
3. After the worker reports, read current guidance, explicitly advance to
   PLAN_REVIEW, and use `/review-delegate` for independent review. Rejection
   counts never turn REQUEST_CHANGES into approval. An accepted DesignIssue
   also requires fresh review; its concrete revision work is manager-defined.

Task start and completion do not move the project phase. Use guarded phase
commands after inspecting evidence; only a genuine passing review permits
implementation against the revised architecture.
