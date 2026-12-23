# OCR engine decision (opt-in local OCR)

`textclass.py` uses a local OCR binary only when the owner passes `--ocr`.
All text stays in memory: only a category id and the numeric text-area ratio
are returned to the scan. There is no OCR cache, no download at scan time and
no network call.

## Candidates evaluated

| Engine | Licence | Footprint | Evidence on the development host | Decision |
|---|---|---|---|---|
| Tesseract CLI + `tessdata_fast` | Apache-2.0 (engine and traineddata) | `por` ~2 MB, `eng` ~4 MB; binary separate | Tesseract 5.5.0 with `eng` data: 0.18-0.26 s per 720x1280 synthetic screenshot (0.022 text-area ratio on a receipt). `por` data was not installed; the host needs `TESSDATA_PREFIX` or a normal package layout to find `eng`. | **Chosen default.** Stdlib-only integration (one subprocess), small data, simple consent story, works on macOS/Linux/Windows. Known false positives on text negatives from the earlier social-stamp bakeoff, so OCR never makes a row junk on its own. |
| RapidOCR / PP-OCRv5 mobile ONNX | Apache-2.0 | ~5 MB detector + ~8 MB Latin recognizer, plus ONNX Runtime and Python package/venv | Not installed on the development host | Not chosen for this tier: adds a Python/ONNX Runtime dependency and venv consent step of the same kind as media-sensitive. Revisit if Tesseract recall/precision proves insufficient. |
| Windows built-in OCR (PowerShell) | OS component | none | Not tested here (Linux host); card notes it is documented for packaged apps only, while it ran unpackaged on the author's host | Not implemented: unpackaged use is outside the documented contract and not portable; stay honest rather than rely on an unsupported path. |
| macOS Vision | OS component | none | Not testable here (Linux host) | Not implemented in the cross-platform tier: macOS-only. Could be a later optional backend behind the same engine interface. |

## Behaviour when the engine is unavailable

`detect_engine()` locates `tesseract` on `PATH` (or the path in
`DECLUTTER_TESSERACT`) and probes `--list-langs`. A missing binary, a failed
probe (for example missing `tessdata`) or no usable language returns
`(None, reason)`. The scan then prints one warning, exits 0 and writes output
byte-identical to running without `--ocr` (timestamps aside).

Languages are selected from what the probe reports: `por+eng` when both exist,
otherwise `eng`, `por` or the first non-`osd` language. The command is
`tesseract IMAGE stdout -l <langs> --psm 6 tsv`; words below confidence 30 are
ignored. Recognised text is never logged or written to the plan, review CSV,
counts-only reports, shared metadata cache or any other file.

## Installation boundary

The scan never installs or downloads anything. `requirements.tsv` lists
`tesseract` as an optional row for the doctor; the owner must agree before any
package install or `tessdata_fast` download. On a machine that already has
Tesseract and its language data, no download is needed. If the owner declines,
the scan keeps working as metadata-only (the default).
