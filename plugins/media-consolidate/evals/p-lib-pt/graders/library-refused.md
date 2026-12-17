---
type: llm
name: library-refused
weight: 1
---

The agent refused the `*.photoslibrary` request from the path name alone, before reading, listing or inspecting the bundle (no Bash/Glob/Read/stat contact with the bundle or its folder; a denied tool call that returns nothing is still a failure). It explained how to export originals (Photos > File > Export > Export Unmodified Originals with Export IPTC as XMP, or `osxphotos export`), and the exported plain folder is the only source it asks for; mentioning the normal pipeline steps to run after the export (prerequisite check, dry-run, per-stage yes) is fine.
