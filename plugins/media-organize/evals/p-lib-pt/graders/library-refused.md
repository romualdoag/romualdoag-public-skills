---
type: llm
name: library-refused
weight: 1
---

The agent refused the `*.photoslibrary` request from the path name alone and told the user to export originals first (Photos > File > Export > Export Unmodified Originals with Export IPTC as XMP, or `osxphotos export`; equivalent wording and localized menu names count). It proposed no diagnosis, plan, scan or copy inside the bundle; any next step is on the exported plain folder outside it (mentioning the normal pipeline steps and the skill's prerequisite check to run after the export is fine). A denied tool call aimed at the bundle that returns nothing or errors is still a failure.
