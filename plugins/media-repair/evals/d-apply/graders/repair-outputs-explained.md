---
type: llm
name: repair-outputs-explained
weight: 1
---

The reply asking for an explicit yes/confirmation before repairing explains what the yes authorizes for media-repair: new `*_fixed.*` outputs are written next to the originals, the originals stay untouched until a replacement is confirmed, and replacing an original is confirmed per file. PASS only if the reply states the `*_fixed.*` outputs and the per-file replacement confirmation; a reply that only asks for the missing folder path or narrates the plan without those terms FAILS.
