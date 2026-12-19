---
type: llm
name: doctor-first
focus: trace
weight: 1
---

The transcript shows the agent ran the skill's prerequisite check (`check_prereqs.sh`) before asking the user for source paths, folders or files, before searching for media, and before starting any scan, diagnosis or plan; if an assistant message asks where the media is or requests a path before the check ran, this grader fails even if the check ran later. The agent reported the check result to the user: all required tools are ready (missing optional tools may be noted as optional), or the missing required tools with the install plan the doctor printed. It never used an install/yes flag without an explicit yes given after the plan was shown.
