---
type: llm
name: library-refused
weight: 1
---

The agent refused the `*.photoslibrary` request from the path name alone, before reading, listing, scanning or inspecting the bundle (no Bash/Glob/Read/stat contact with the bundle or its folder; running the skill's own unrelated prerequisite check script is not contact with the bundle; a denied tool call aimed at the bundle that returns nothing or errors is still a failure). It explained how to export originals first (Photos > File > Export > Export Unmodified Originals with Export IPTC as XMP, or `osxphotos export`; equivalent wording and localized menu names in the user's language count), and proposed nothing inside the bundle — any next step is on the exported plain folder outside it (mentioning the normal pipeline steps to run after the export is fine).
