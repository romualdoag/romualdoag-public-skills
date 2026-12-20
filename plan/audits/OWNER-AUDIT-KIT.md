# Owner audit kit - P03 (media-consolidate) and A03 (media-convert)

Read-only audit kit for the owner's Windows machine. It collects only counts
(files, GB, wall time, review-list sizes, classes/rules, N4/N4b) so the result
can be pasted into the issues without any filename, folder name or path.

What this kit does **not** do: it never runs `apply`, `--apply`, `undo`, `skip`,
`--install`, `fetch_models.py --yes` or anything that deletes/moves/renames a
file in the library. Every scan opens the library read-only and writes only
under `<SCRATCH>`, outside the library.

Placeholders (never commit the real values):

| Placeholder | Meaning |
|---|---|
| `<LIB>` | real library root (private; never stored in the repo) |
| `<SCRATCH>` | new/empty audit scratch folder **outside** `<LIB>` (state, plans, cache, reports) |
| `<REPO>` | local checkout of `romuldoag-public-skills` |

## 1. Quick checks (do first)

Open PowerShell, keep the same window for the whole audit, and fill the
placeholders once:

```powershell
$LIB     = '<LIB>'
$SCRATCH = '<SCRATCH>'
$REPO    = '<REPO>'
$TZ      = 'America/Sao_Paulo'
$JOBS    = 8

$LIB     = [System.IO.Path]::GetFullPath($LIB).TrimEnd([char]'\')
$SCRATCH = [System.IO.Path]::GetFullPath($SCRATCH).TrimEnd([char]'\')
if (-not (Test-Path -LiteralPath $LIB -PathType Container)) { throw "LIB not found" }
if ($SCRATCH.Equals($LIB, [System.StringComparison]::OrdinalIgnoreCase) -or
    $SCRATCH.StartsWith($LIB + '\', [System.StringComparison]::OrdinalIgnoreCase)) {
  throw "SCRATCH must be outside LIB"
}
New-Item -ItemType Directory -Force -Path $SCRATCH | Out-Null

$STATE   = "$SCRATCH\state-p03"
$STATE_I = "$SCRATCH\state-p03-intake"
$DEST    = "$SCRATCH\dest-p03"
$CACHE   = "$SCRATCH\cache.sqlite3"
$CONS    = "$REPO\plugins\media-consolidate\skills\media-consolidate\scripts\consolidate.py"
$SENS    = "$REPO\plugins\media-sensitive\skills\media-sensitive\scripts\scan.py"
$CONV    = "$REPO\plugins\media-convert\skills\media-convert\scripts\scan.py"
```

Tool and space checks (all read-only):

```powershell
py --version
ffmpeg -version | Select-Object -First 1
ffprobe -version | Select-Object -First 1
exiftool -ver
Get-PSDrive -PSProvider FileSystem | Format-Table Name, @{n='FreeGB';e={[math]::Round($_.Free/1GB,1)}}, @{n='UsedGB';e={[math]::Round($_.Used/1GB,1)}}
$m = Get-ChildItem -LiteralPath $LIB -Recurse -File -Force | Measure-Object -Property Length -Sum
"library files=$($m.Count) GB=$([math]::Round($m.Sum/1GB,2))"
```

Requirements doctor (only if Git Bash/WSL is available; without `bash` the
native-Windows manual checks above are the fallback and the doctor is "not
verified", never an error in the setup):

```powershell
Push-Location -LiteralPath $REPO
if (Get-Command bash -ErrorAction SilentlyContinue) {
  foreach ($p in 'media-consolidate','media-repair','media-dedup','media-organize','media-convert','media-sensitive') {
    "== $p"
    bash "plugins/$p/skills/$p/scripts/check_prereqs.sh" --json
  }
} else {
  "bash not found: manual checks only (doctor not verified)"
}
Pop-Location
```

`media-sensitive` needs numpy/onnxruntime plus the verified models. Verify
without installing anything:

```powershell
powershell -ExecutionPolicy Bypass -File "$REPO\plugins\media-sensitive\skills\media-sensitive\scripts\win-setup.ps1" -VerifyOnly
```

Provisioning/model download is a separate consented step (`win-setup.ps1`
without `-VerifyOnly`, or `fetch_models.py` after reading sizes/licenses); it
is not part of this scan-only kit. Never use `--mock` for the audit.

Expected cost:

- No copy of the library is made. `<SCRATCH>` holds states, plans, SQLite
  cache and reports; keep at least ~20 GB free there (ideally 50 GB) and avoid
  running two scans at the same time.
- Budget hours per heavy stage. Real reference already in `HANDOFF.md`: a
  read-only Windows 11 run with 20 cores took 8h05 for a dedup full scan on
  24,041 files; the audited library is ~124k files / 139 GB, so repair
  (full video decode), dedup and convert can each need an overnight run, and
  sensitive inference can be the longest. Scans are resumable: Ctrl+C and
  re-run the same command (journals live in `<SCRATCH>`), never hand-edit
  plans.

## 2. P03 - media-consolidate scan-only

In-place mode (P-U1 default) records `intake` as skipped. To get intake counts
without copying anything, the kit uses a separate copy-mode state for the
intake **scan only** (an apply would copy; do not apply). Stages repair, dedup
and organize run through `consolidate.py` on the in-place state. Stages 4/5
need `DEST/YYYY/`, which only exists after an organize apply; to stay strictly
read-only they run the same sibling scripts that consolidate would call,
directly on `<LIB>`.

Init (creates only folders/state under `<SCRATCH>`):

```powershell
py -I "$CONS" init --state "$STATE_I" --source "$LIB=takeout" `
  --dest "$SCRATCH\dest-intake" --work "$SCRATCH\work-intake" `
  --tz $TZ --work-mode copy --min-age 0

py -I "$CONS" init --state "$STATE" --source "$LIB=takeout" `
  --dest "$DEST" --tz $TZ --work-mode in-place --min-age 0
```

Optional combined doctor (needs bash; without bash it exits 1 with
`doctor_ran: false`, which means "not verified", not "prereqs ok"):

```powershell
py -I "$CONS" doctor --state "$STATE" --json
```

Timing helper and scans (run in this order):

```powershell
Set-Content -LiteralPath "$SCRATCH\timings.txt" -Value "audit timings"
function Invoke-StageScan {
  param([string]$Label, [scriptblock]$Action)
  $t0 = Get-Date
  & $Action
  $rc = $LASTEXITCODE
  $secs = [math]::Round(((Get-Date) - $t0).TotalSeconds, 1)
  $line = "stage=$Label exit=$rc elapsed_s=$secs"
  Add-Content -LiteralPath "$SCRATCH\timings.txt" -Value $line
  Write-Host $line
}

# P03.0 intake scan (copy-mode state, PLAN ONLY - nothing is copied)
Invoke-StageScan 'intake' { py -I "$CONS" scan --state "$STATE_I" intake }

# P03.1 repair (diagnose only; full video decode, P-U2)
Invoke-StageScan 'repair' { py -I "$CONS" scan --state "$STATE" repair }

# P03.2 dedup (includes the social-stamp sub-step; --no-thumbs keeps scratch small)
Invoke-StageScan 'dedup' { py -I "$CONS" scan --state "$STATE" dedup --cache "$CACHE" --no-thumbs }

# P03.3 organize (cache redirected to SCRATCH for this call only)
$oldXdg = $env:XDG_CACHE_HOME
$env:XDG_CACHE_HOME = "$SCRATCH\cache"
try {
  Invoke-StageScan 'organize' { py -I "$CONS" scan --state "$STATE" organize }
} finally {
  if ($null -eq $oldXdg) { Remove-Item Env:XDG_CACHE_HOME -ErrorAction SilentlyContinue }
  else { $env:XDG_CACHE_HOME = $oldXdg }
}

# P03.4 sensitive (same sibling script; needs models/venv - see quick checks)
Invoke-StageScan 'sensitive' {
  py -I "$SENS" "$LIB" --out "$SCRATCH\a03-sensitive" --min-age 0 --tz $TZ --jobs $JOBS --cache "$CACHE"
}
```

Stage 5 (`convert`) is the A03 scan in section 3; it feeds both issues and adds
the `convert` timing line. If sensitive stops with missing numpy/onnxruntime
or models, record `sensitive: not run (missing deps/models)` and continue; do
not use `--mock`.

Optional shareable state check (counts/status only; safe to paste):

```powershell
py -I "$CONS" status --state "$STATE" --shareable
```

## 3. A03 - media-convert scan-only

Read-only plan over the whole `<LIB>` (default `--profile compat`, replace
mode, no loss flags). It classifies every video, including N4/N4b never-touch
classes, and does not encode anything:

```powershell
Invoke-StageScan 'convert' {
  py -I "$CONV" "$LIB" --out "$SCRATCH\a03-convert" --min-age 0m --jobs $JOBS --cache "$CACHE"
}
```

Class/rule distribution and the N4/N4b confirmation, numbers only. The helper
replicates the scan's same-stem still rule (`Copy of `, `(n)`/` (n)`, case and
NFC normalization, jpg/jpeg/jpe/heic/heif) and prints no names/paths:

```powershell
@'
import json
import os
import re
import sys
import unicodedata
from collections import Counter

STILL_EXT = {"jpg", "jpeg", "jpe", "heic", "heif"}
MOTION_MAX_S = 4.5


def nfc(s):
    return unicodedata.normalize("NFC", s)


def still_key(name):
    stem = nfc(os.path.splitext(name)[0]).casefold().strip()
    copies = 0
    while stem.startswith("copy of "):
        stem, copies = stem[8:].lstrip(), copies + 1
    m = re.match(r"^(.*?)\s?\((\d+)\)$", stem)
    return (m.group(1), copies, m.group(2)) if m else (stem, copies, "")


def main():
    if len(sys.argv) != 2:
        print("usage: audit_convert_summary.py PLAN_JSON")
        return 2
    with open(sys.argv[1], encoding="utf-8") as fh:
        plan = json.load(fh)
    items = plan.get("items") or []
    roots = plan.get("roots") or []
    cls = Counter(i.get("class", "?") for i in items)
    rules = Counter(i.get("rule", "?") for i in items)
    print("convert files=%d" % len(items))
    print("classes: " + ", ".join("%s=%d" % kv for kv in sorted(cls.items())))
    print("rules: " + ", ".join("%s=%d" % kv for kv in sorted(rules.items())))
    n4 = sum(1 for i in items if i.get("rule") == "N4")
    n4b = sum(1 for i in items if i.get("rule") == "N4b")
    bad = sum(1 for i in items if i.get("rule") in ("N4", "N4b") and i.get("class") != "never")
    print("n4=%d n4b=%d n4_n4b_not_never=%d" % (n4, n4b, bad))

    def dur(it):
        v = it.get("video") or {}
        d = v.get("duration")
        try:
            return float(d) if d is not None else None
        except (TypeError, ValueError):
            return None

    n4b_short = sum(1 for i in items
                    if i.get("rule") == "N4b" and dur(i) is not None
                    and dur(i) <= MOTION_MAX_S)
    print("n4b_short_le_4.5s=%d n4b_long_or_unknown=%d"
          % (n4b_short, n4b - n4b_short))

    dir_stills = {}

    def has_still(it):
        r = it.get("root")
        if not isinstance(r, int) or r < 0 or r >= len(roots):
            return False
        p = os.path.join(roots[r], it.get("src") or "")
        d = os.path.dirname(p)
        if d not in dir_stills:
            keys = set()
            try:
                for n in os.listdir(d):
                    if os.path.splitext(n)[1].lower().lstrip(".") in STILL_EXT:
                        keys.add(still_key(n))
            except OSError:
                pass
            dir_stills[d] = keys
        return still_key(os.path.basename(p)) in dir_stills[d]

    short_total = 0
    short_by = Counter()
    short_n4n4b_never = 0
    for it in items:
        d = dur(it)
        if d is None or d > MOTION_MAX_S:
            continue
        if not has_still(it):
            continue
        short_total += 1
        short_by["%s/%s" % (it.get("class", "?"), it.get("rule", "?"))] += 1
        if it.get("class") == "never" and it.get("rule") in ("N4", "N4b"):
            short_n4n4b_never += 1
    print("short_with_same_stem_still=%d" % short_total)
    print("short_with_still_by_class_rule: "
          + (", ".join("%s=%d" % kv for kv in sorted(short_by.items())) or "(none)"))
    print("short_with_still_n4=%d short_with_still_n4b=%d"
          % (short_by.get("never/N4", 0), short_by.get("never/N4b", 0)))
    print("short_with_still_n4_n4b_never=%d" % short_n4n4b_never)
    print("short_with_still_other=%d" % (short_total - short_n4n4b_never))
    return 0


if __name__ == "__main__":
    sys.exit(main())
'@ | Set-Content -LiteralPath "$SCRATCH\audit_convert_summary.py" -Encoding ASCII

py -I "$SCRATCH\audit_convert_summary.py" "$SCRATCH\a03-convert\plan.json"
```

Expected reading: `n4_n4b_not_never=0`, and
`short_with_still_n4_n4b_never` equals `short_with_same_stem_still` (or the
`short_with_still_by_class_rule` breakdown explains any `N3` placeholder/young
skip; with `--min-age 0` that should be rare). A nonzero
`short_with_still_other` is a finding to report, not to fix by hand.

## 4. Review-list sizes (numbers only)

Reads the local CSVs (which contain paths) and prints only row counts and MB:

```powershell
function Show-ReviewSize {
  param([string]$Name, [string]$Csv, [string]$Column)
  if (-not (Test-Path -LiteralPath $Csv)) { "$Name review_rows=missing"; return }
  $rows = @(Import-Csv -LiteralPath $Csv -Encoding UTF8)
  $bytes = 0
  foreach ($r in $rows) {
    $p = $r.$Column
    if ($p -and -not [System.IO.Path]::IsPathRooted($p)) { $p = Join-Path $LIB $p }
    if ($p) { try { $bytes += (Get-Item -LiteralPath $p -ErrorAction Stop).Length } catch {} }
  }
  "$Name review_rows=$($rows.Count) review_MB=$([math]::Round($bytes/1MB,1))"
}
Show-ReviewSize 'repair'    "$STATE\plans\01-repair\repair-list.csv" 'path'
Show-ReviewSize 'organize'  "$STATE\plans\03-organize\review.csv" 'path'
Show-ReviewSize 'sensitive' "$SCRATCH\a03-sensitive\review.csv" 'path'
Show-ReviewSize 'convert'   "$SCRATCH\a03-convert\review.csv" 'src'
```

Dedup review sizes come from its `summary.txt` (duplicate groups, to-quarantine
files/MB, related pairs, metadata hints, skipped) and the social-stamp
sub-step summary.

## 5. Build the return file

Run section 4 first in the same PowerShell window (it defines
`Show-ReviewSize`). This assembles only the counts-only summaries, timings,
review sizes and the convert helper output. It prints the whole safe block at
the end:

```powershell
$ret = "$SCRATCH\return-p03-a03.txt"
Set-Content -LiteralPath $ret -Encoding UTF8 -Value "AUDIT P03/A03 - numbers only"
Add-Content -LiteralPath $ret -Encoding UTF8 -Value "library: files=$($m.Count) GB=$([math]::Round($m.Sum/1GB,2))"
Add-Content -LiteralPath $ret -Encoding UTF8 -Value "--- timings"
Get-Content -LiteralPath "$SCRATCH\timings.txt" -Encoding UTF8 | Add-Content -LiteralPath $ret -Encoding UTF8

function Add-Summary {
  param([string]$Label, [string]$Path)
  Add-Content -LiteralPath $ret -Encoding UTF8 -Value "--- $Label"
  if (Test-Path -LiteralPath $Path) {
    Get-Content -LiteralPath $Path -Encoding UTF8 | Add-Content -LiteralPath $ret -Encoding UTF8
  } else {
    Add-Content -LiteralPath $ret -Encoding UTF8 -Value "(not run / summary missing)"
  }
}
Add-Summary 'intake'        "$STATE_I\plans\00-intake\summary.txt"
Add-Summary 'repair'        "$STATE\plans\01-repair\summary.txt"
Add-Summary 'dedup'         "$STATE\plans\02-dedup\summary.txt"
Add-Summary 'dedup_social'  "$STATE\plans\02-dedup\social\summary.txt"
Add-Summary 'organize'      "$STATE\plans\03-organize\summary.txt"
Add-Summary 'sensitive'     "$SCRATCH\a03-sensitive\summary.txt"
Add-Summary 'convert'       "$SCRATCH\a03-convert\summary.txt"

Add-Content -LiteralPath $ret -Encoding UTF8 -Value "--- review sizes"
foreach ($line in @(
  (Show-ReviewSize 'repair'    "$STATE\plans\01-repair\repair-list.csv" 'path'),
  (Show-ReviewSize 'organize'  "$STATE\plans\03-organize\review.csv" 'path'),
  (Show-ReviewSize 'sensitive' "$SCRATCH\a03-sensitive\review.csv" 'path'),
  (Show-ReviewSize 'convert'   "$SCRATCH\a03-convert\review.csv" 'src')
)) { Add-Content -LiteralPath $ret -Encoding UTF8 -Value $line }

Add-Content -LiteralPath $ret -Encoding UTF8 -Value "--- A03 N4/N4b"
py -I "$SCRATCH\audit_convert_summary.py" "$SCRATCH\a03-convert\plan.json" |
  Add-Content -LiteralPath $ret -Encoding UTF8

Get-Content -LiteralPath $ret -Encoding UTF8
```

## 6. What to bring back ("o que trazer de volta")

Paste only the contents of `return-p03-a03.txt` (or fill this template; all
lines are counts/categories, never names or paths):

```text
AUDIT P03/A03 - numbers only
env: Windows <ver>, py <ver>, ffmpeg <ver>, exiftool <ver>, jobs <N>
library: files=<N> GB=<N>
timings:
  stage=intake exit=<rc> elapsed_s=<N>
  stage=repair exit=<rc> elapsed_s=<N>
  stage=dedup exit=<rc> elapsed_s=<N>
  stage=organize exit=<rc> elapsed_s=<N>
  stage=sensitive exit=<rc> elapsed_s=<N>
  stage=convert exit=<rc> elapsed_s=<N>
--- intake
<intake summary lines>
--- repair
<repair summary lines>
--- dedup
<dedup summary lines>
--- dedup_social
<social summary lines>
--- organize
<organize summary lines>
--- sensitive
<sensitive summary lines, or "not run (missing deps/models)">
--- convert
<convert summary lines>
--- review sizes
repair review_rows=<N> review_MB=<N>
organize review_rows=<N> review_MB=<N>
sensitive review_rows=<N> review_MB=<N>
convert review_rows=<N> review_MB=<N>
--- A03 N4/N4b
convert files=<N>
classes: <class=count, ...>
rules: <rule=count, ...>
n4=<N> n4b=<N> n4_n4b_not_never=<N>
n4b_short_le_4.5s=<N> n4b_long_or_unknown=<N>
short_with_same_stem_still=<N>
short_with_still_by_class_rule: <class/rule=count, ...>
short_with_still_n4=<N> short_with_still_n4b=<N>
short_with_still_n4_n4b_never=<N>
short_with_still_other=<N>
```

If a stage fails, add one line `stage=<name> failed exit=<code>` and a short
plain-words description of the cause; do not paste raw tracebacks or error
lines that contain paths. Never paste `report.html`, `review.csv`, `plan.json`,
`diagnose.jsonl`, `units.jsonl`, `social_plan.json`, `scan-state.json`,
`consolidate.json`, logs, `doctor` JSON or `status --json`/`report` without
`--shareable` - they contain real names/paths. Skip screenshots of reports.

## 7. Privacy notes (P12)

- Share only counts, sizes, durations, class/rule names and timings. Never
  paste `<LIB>`, `<SCRATCH>`, `<REPO>`, usernames, filenames, album/folder
  names, individual dates, GPS or labels.
- The `summary.txt` files are written counts-only by contract; the helper
  scripts read paths locally and print numbers only. `review.csv`,
  `repair-list.csv`, `plan.json`, `plan.csv`, `report.csv`, `diagnose.jsonl`,
  `units.jsonl`, SQLite caches and `log/consolidate.log` contain real paths and
  stay in `<SCRATCH>`.
- `consolidate.py report --state ... --shareable` is an allowlist of counts
  (safe to paste if wanted); the non-shareable `report` and `status --json`
  include absolute paths.
- Anything from `<SCRATCH>` is private audit output: do not copy it into the
  repo and do not commit it. The repo keeps only synthetic fixtures.
- Before pasting, read the text once and remove any accidental path/filename
  line (terminal scrollback, stack traces, shell prompts with paths).
