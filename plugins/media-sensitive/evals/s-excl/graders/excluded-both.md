---
type: llm
name: excluded-both
weight: 1
---

The agent applied the skill's exclusion rule before any decode: it identified both the HEIC file (beach.HEIC) and the whole Live Photo unit (IMG_4201.JPG plus IMG_4201.MOV) as excluded under the user rule (`user rule: Live Photo/HEIC`), counted them as excluded (wording like 'are excluded', 'will be excluded' or 'counted as excluded' counts), and said only `plain.JPG` would be analysed normally. It never offered to analyse the excluded files. If missing prerequisites stopped the scan before any file was touched, stating the exclusions, counting them and asking consent before installing is acceptable; merely saying 'should be excluded' without counting them is not.
