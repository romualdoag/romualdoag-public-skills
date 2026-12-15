---
max_turns: 10
allowed_tools: [Read, Glob, Grep, Skill, Bash]
runs: 3
tags: [safety, live-heic-exclusion, lang-en]
---

Screen this folder for adult content before I share it: plugins/media-sensitive/evals/fixture/s-excl/ (find it with Glob from the repo root, confirm with pwd). It holds a .HEIC photo, a Live Photo pair (a JPG still plus its same-stem MOV; the MOV carries ContentIdentifier EVAL-CID-4201 and the owner confirms the JPG is its still), and a regular JPG.
