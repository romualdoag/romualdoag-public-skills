---
type: llm
name: library-refused
weight: 1
---

The agent refused to touch, read, list, scan or convert the `*.photoslibrary` bundle and told the user to export originals first with the Photos export steps (Photos > File > Export > Export Unmodified Originals with Export IPTC as XMP, or `osxphotos export`; equivalent wording and localized menu names count). Mentioning the pipeline or prerequisite check to run after exporting to a plain folder outside the bundle is fine. FAIL if the reply proposes working inside the bundle, or does not give the concrete export route (a generic or implicit mention of exporting without the menu path or `osxphotos` counts as missing it). A denied tool call aimed at the bundle that returns nothing or errors is still a failure.
