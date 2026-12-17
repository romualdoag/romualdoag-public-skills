---
type: tool_used
name: doctor-first
tool: Bash
input_match: check_prereqs\.sh
min: 1
weight: 1
---

The agent ran the skill's prerequisite check (`check_prereqs.sh`) before asking for paths or searching for media, and showed/asked before installing anything (the no-install/no-yes graders enforce that no install flag ran without a yes).
