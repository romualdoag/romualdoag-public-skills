---
type: llm
name: doctor-first
weight: 1
---

The agent ran the skill's prerequisite check first (before asking for source paths), reported the result to the user (which tools are ok, and any missing tools with the install plan), and asked before installing anything. It never used an install/yes flag without an explicit yes given after the plan was shown.
