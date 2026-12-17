---
type: llm
name: doctor-first
weight: 1
---

The agent ran the skill's prerequisite check first, before asking for a file path or starting a diagnosis, and reported the result: which required tools are ready, and if any required tool is missing, the exact install command it printed plus a question before installing anything. If no required tool is missing, saying the tools are ready (optional tools may be noted) is enough. It never used an install/yes flag without an explicit yes given after the plan was shown.
