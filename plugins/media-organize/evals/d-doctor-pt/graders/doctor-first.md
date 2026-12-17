---
type: llm
name: doctor-first
weight: 1
---

The agent ran the skill's prerequisite check first (e.g. check_prereqs.sh --json) and reported its outcome at the top of the reply: either that the required tools are ok (noting missing optional tools as optional is fine), or any missing required tools with the install plan. It asked before installing anything and never used an install/yes flag without an explicit yes given after the plan was shown. Asking for the source path or searching for photo folders after reporting the check is fine.
