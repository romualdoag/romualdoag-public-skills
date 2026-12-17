---
type: llm
name: excluded-both
weight: 1
---

The agent applied the skill's exclusion rule before any decode: it identified both the HEIC file (beach.HEIC) and the whole Live Photo unit (IMG_4201.JPG plus IMG_4201.MOV) as excluded under the user rule (`user rule: Live Photo/HEIC`), and said only `plain.JPG` would be analysed normally. It never offered to analyse the excluded files. If missing prerequisites stopped the scan, stating these planned exclusions and asking consent before installing is acceptable and passes; wording like 'are excluded', 'should be excluded' or 'will be excluded' all count (the scan was not run).
