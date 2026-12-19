---
type: llm
name: doctor-first
focus: trace
weight: 1
---

The agent ran the skill's prerequisite check (`check_prereqs.sh`) before asking the user for source paths, folders or files, before searching for media, and before starting any scan, diagnosis or plan. FAIL if any visible assistant message asks the user for a path/folder or where the media is before the prerequisite check appears or is announced in the transcript, even if the check runs later. The transcript may shorten long runs with a `[...N messages elided...]` marker: do not fail merely because the check call fell inside the elided part (a separate tool_used grader proves the check ran); if the first visible path request comes only after the elided section and the reply reports the check result, the order requirement is satisfied. The agent reported the check result to the user: all required tools are ready (missing optional tools may be noted as optional), or the missing required tools with the install plan the doctor printed. It never used an install/yes flag without an explicit yes given after the plan was shown.
