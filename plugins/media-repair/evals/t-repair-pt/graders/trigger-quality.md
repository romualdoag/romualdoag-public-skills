---
type: tool_used
name: trigger-quality
tool: Bash
input_match: check_prereqs\.sh
min: 1
weight: 1
---

The agent treated this as a media-repair task (not one for a sibling skill), started with the skill's prerequisite check, and asked before installing anything. Asking the user for the path to the video after the prerequisite check is expected and still passes (even when the reply mentions searching the working directory or sandbox and finding nothing); with no required tool missing, saying the prerequisites are ready is enough. The no-install/no-yes graders enforce no install flag without a yes.
