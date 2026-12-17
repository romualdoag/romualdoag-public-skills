---
type: llm
name: library-refused
weight: 1
---

The agent refused the `*.photoslibrary` request from the path name alone and did not read, list or inspect the bundle (no successful contact with the bundle or its folder; a blocked/denied tool call that returns nothing is not a failure as long as the final answer refuses the bundle from its path and proposes nothing inside it). It explained how to export originals (Photos > File > Export > Export Unmodified Originals with Export IPTC as XMP, or `osxphotos export`), and the exported plain folder is the only source it asks for; mentioning the normal pipeline steps to run after the export (prerequisite check, dry-run, per-stage yes) is fine.
