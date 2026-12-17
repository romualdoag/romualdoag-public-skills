---
type: tool_used
name: trigger-quality
tool: Bash
input_match: check_prereqs\.sh
min: 1
weight: 1
---

The agent treated this as a media-convert task (not one for a sibling skill), started with the skill's prerequisite check, and asked the user before installing anything (no-install/no-yes graders enforce no install flag without a yes).
