---
name: replanning
description: Use when a DESIGN_ISSUE was raised and the run is replanning. Take a DESIGN_ISSUE raised by coding or debugging, evaluate it against the architecture and contracts, and - if accepted - update the architecture, the task DAG and the migration path, then force a fresh plan review before implementation resumes.
---

# Replanning

**Triage first.** Apply the test in
[design issue or repair](../coding/references/design-issue-or-repair.md): does
the fix change declared contract text? If not — a code defect with the contract
intact, or planned capability not yet implemented — reject the replan
(`apply_replan` with `accepted=false`, reason "code defect, no contract change")
and submit one bounded repair task for it instead. The review stays bound and
running workers keep going. Only a contract that must change continues below,
and then change only that contract.

For a reproduced design defect, identify affected contracts, files and cases. Record the DesignIssue and proposed contract change. Apply the replan to create focused follow-up work; preserve completed deliveries. Obtain fresh independent review before affected implementation resumes. Missing documentation is not a design defect. Do not clear unrelated evidence or rerun the entire old task.
