# SECURITY-REVIEW-CORE-377 — gatekeeper security review of the core four skills

> **Addendum 2026-12-19:** the review below is the original report on base `d140358`
> (verdict BLOCK). Every SEC-CORE-01..09 finding now has a merged fix, a fail-before
> regression test and a closed issue; the final re-verdict from gate #420 is
> **APPROVE**. See "Addendum 2026-12-19 - fix closure and final verdict" at the end,
> which also points to `plan/research/R01-RELEASE-GATE-60.md`.

Status: review complete; release **BLOCKED** by the findings below (each blocker
needs its own issue linked to #60; this PR only adds this report).
Date: 2026-12-18. Base: `origin/main` `d140358`. Tier: L (security review).
Scope: `media-repair`, `media-dedup`, `media-organize`, `media-convert` — all
scripts, `shared/` copies (`medialib.py`, `review_ui.py`, `check_prereqs.sh`),
`win-setup.ps1`, `install.sh`, and the issue #377 insumos. No user media was
touched: every reproduction below ran on synthetic files in temporary folders.

Method: full read of the security-relevant paths (path guards, every
`os.remove`/`unlink`/`rmdir`/`rmtree`, journal/undo, review UI, installers,
subprocess calls, network imports); grep inventory; synthetic reproductions;
targeted tests + `check_repo` + `sync_shared.py --check` + privacy grep.
`plan/PITFALLS.md` P1–P18 was checked where applicable (P11 paths, P1
placeholders, P2 units, P5 stale plans, P12 outputs).

## Verdict per skill

| skill | verdict | blocking findings |
|---|---|---|
| media-repair | **BLOCK** | SEC-CORE-01 (shared), SEC-CORE-05 |
| media-dedup | **BLOCK** | SEC-CORE-01 (shared); no skill-specific blocker found |
| media-organize | **BLOCK** | SEC-CORE-01 (shared), SEC-CORE-02 |
| media-convert | **BLOCK** | SEC-CORE-01 (shared), SEC-CORE-03, SEC-CORE-04 |

Cross-cutting components reviewed separately:

| component | verdict | notes |
|---|---|---|
| `shared/review_ui.py` (copies identical in organize/convert/dedup/sensitive, md5 `79a79af6…`) | **APPROVE** | binds `127.0.0.1` only (asserted), Host guard on every data/POST route, per-run CSRF token (`secrets.compare_digest`), JSON content-type guard, `/media` by integer index only, HTML escaped/`textContent`, no external URLs. `#229` protections present. |
| `shared/check_prereqs.sh` (identical in all 6 skills) | **APPROVE** | never installs without `--install` + confirmation (or explicit `--yes`); never runs the Homebrew/Packman manual steps; `eval` only expands internally built command strings from pinned `requirements.tsv` and `/etc/os-release` (no user input); probes only read/run versions; temp dir `mktemp -d` removed only on its own path. |
| `win-setup.ps1` (organize + convert) + `tools.json` | **APPROVE (script)**; documentation note SEC-CORE-09 | every download is checked against exact size + SHA-256 from `tools.json`, fail-closed (mismatch deleted and refused, never extracted); mirrors only fall back after a failed/mismatched download; no driver downloads; `-VerifyOnly` downloads/installs nothing. `tests/test_win_setup_integrity.py` passes. |
| `install.sh` | **APPROVE** | copies/symlinks repo skills only; validates `--agent`/`--skill`; never deletes (backup move); no download/exec. |

---

## Blocking findings

### SEC-CORE-01 — `HIGH` — shared `medialib.exiftool_json` argfile allows exiftool option injection through a newline in a filename (all four skills)

Files: `shared/medialib.py:166-177` (copied byte-identical to
`plugins/media-{repair,dedup,organize,convert}/skills/media-*/scripts/medialib.py`
at the same lines; `python3 tools/sync_shared.py --check` passes).

`exiftool_json()` writes each path verbatim as one line of an `-@` argfile
(`af.write(p + "\n")`, lines 166-170) and invokes exiftool with `-@ argfile`
(lines 172-177). ExifTool parses argfile lines as separate arguments, so a
POSIX filename containing a newline splits into extra command-line options.
A media folder containing e.g. `ok.jpg` plus a file named
`ok.jpg\n-overwrite_original\n-artist=HACKED.jpg` makes the argfile lines
`<dir>/ok.jpg`, `-overwrite_original`, `-artist=HACKED.jpg`: exiftool runs in
write mode and modifies metadata of the other files in the same 500-path
chunk, during a scan that every skill documents as **read-only**.

Reproduced against `shared/medialib.py` (synthetic red/blue JPEGs, temp dir):
`exiftool_json([normal.jpg, evil_name])` returned 0 rows and changed
`normal.jpg`'s `Artist` from `ORIGINAL` to `HACKED`. Consequences: metadata
tampering/erasure on unrelated library files (and any other exiftool option,
including output-copy options) from an untrusted filename in a scanned tree
(e.g. an extracted archive/Takeout download). Violates "scan is read-only"
and "never modify user media during scan" for all four core skills.

Fix: stop feeding raw paths to `-@`; pass path argv directly in bounded chunks
(e.g. 100-200 paths) or reject/refuse paths containing `\n`/`\r` (and
leading `-` if relative paths are ever accepted). Add a fail-before
regression test with a newline filename + companion file proving the other
file's metadata is unchanged.

### SEC-CORE-02 — `HIGH` — media-organize `apply.py` follows a pre-planted symlink at its predictable temp path and writes outside the plan destination

File: `plugins/media-organize/skills/media-organize/scripts/apply.py:333-338`
(and reachable for cross-device move at lines 330-340).

`do_op()` builds `tmp = dst + ".media-organize-tmp"` (line 333), then calls
`shutil.copy2(src, tmp)` (line 334). The pre-flight only checks
`os.path.lexists(dst)` (line 319), never `tmp`; `copy2` opens the path with
`"wb"`, which follows a symlink at `tmp`. A symlink
`<destination>.media-organize-tmp -> <victim>` created in the destination
folder (shared/synced tree or leftover from an interrupted/other app) makes
`apply.py --mode copy --apply` overwrite the victim with the source bytes;
`sha256(tmp) == digest`, then `os.rename(tmp, dst)` moves the symlink to the
final name, leaving `dst` pointing at the victim.

Reproduced with a synthetic plan (`--mode copy --apply`): rc 0, victim file
outside `dest` changed from `SECRET-VICTIM` to the source content, `dst`
ended as a symlink. Also an ordinary pre-existing user file named
`<dst>.media-organize-tmp` is silently overwritten (rule 3 "never overwrite").
Note: dedup uses `open(dst, "xb")`/`os.link`, convert uses
`os.open(..., O_CREAT|O_EXCL|O_WRONLY)` — organize is the only core writer
with this pattern.

Fix: create/verify the temp with exclusive creation (`os.open(tmp,
O_CREAT|O_EXCL|O_WRONLY)` or `mkstemp` in the destination folder) after
refusing `lexists(tmp)`, or unlink a pre-existing symlink safely then use
exclusive create; never `copy2` onto a predictable name. Add a regression
test with a pre-planted symlink at the temp path.

### SEC-CORE-03 — `HIGH` — media-convert `undo.py::_adopt_if_restored` deletes subtitle sidecars without SHA-256 verification (and duplicates the path, crashing mid-pass)

File: `plugins/media-convert/skills/media-convert/scripts/undo.py:260-288`
(removal at 284-285; duplicate list at 273).

`_adopt_if_restored()` adopts a done item whose converted target is gone and
whose original is intact. It builds `subs = subtitle_sidecars paths +
sidecar_paths` (line 273) and removes every present path unconditionally
(lines 284-285), without `_check_outputs()` / the journaled SHA-256 that
`undo_item()` (lines 309-313) and `_restore_intention()` (lines 181-189) use.
Because both lists contain the same final `.mks` path for a completed sidecar,
the loop also tries to remove it twice and raises `FileNotFoundError` after
the first deletion, aborting undo without journaling an undo line.

Reproduced with a synthetic journal (done item, target deleted, original
present with matching `src_sha256`, `.mks` sidecar edited after conversion):
`undo.py` deleted the edited sidecar and exited 1 with a traceback. This is a
data-loss deletion of a user-modified output, violating rule 3 ("verify by
SHA-256") and the WAL3 #328 rule that subtitle sidecars are removed only when
their SHA-256 still matches the journal.

Fix: deduplicate `subs` and verify every present sidecar with `_check_outputs`
(using journaled hashes) before removing; refuse/report on mismatch, never
delete unverified; add a fail-before test for edited sidecar + duplicate path.

### SEC-CORE-04 — `MEDIUM` — media-convert `scan.py` never refuses `*.photoslibrary` roots (including via symlink) and writes `--out`/`--cache` inside a bundle

File: `plugins/media-convert/skills/media-convert/scripts/scan.py:547-566`
(`walk` checks only lexical path components), `744-748` (`roots =
os.path.abspath`), `1367-1370` (`write_reports` writes `plan.json`, reports,
html under `out`).

Unlike repair (`scan.py:312-314` `refuse_if_photos_library` on roots/out/cache),
organize/dedup (`ml.is_in_photos_library(root)` in `walk`), convert has no
`is_in_photos_library` / `refuse_if_photos_library` call anywhere in
`scan.py`. `os.walk()` follows a symlinked root, so a root path whose name
does not contain `.photoslibrary` but resolves into a bundle is walked and
its videos probed/planned. `--out` and `--cache` inside a bundle are created
and written; `apply.py` then writes journal/logs/report into that plan dir.

Reproduced (synthetic temp): root `harmless -> X.photoslibrary` (symlink to
bundle) scanned with rc 0 and produced a plan item for
`originals/a.mp4` (read/probed inside the bundle); a direct bundle root scanned
with `--out <bundle>/plan_out` wrote `plan.json` inside the bundle. SKILL.md
golden rule 5 promises "`*.photoslibrary` is refused before any read" and
never listed/stat'ed. Also `--cache` (sqlite under the path) can be created
inside a bundle.

Fix: call `ml.refuse_if_photos_library` on every root, `--out`, `--cache`,
and the plan dir/backup paths before any read/write; reject symlinked roots
like repair/dedup or resolve realpath first; add `test_photos_guard` cases for
convert scan matching repair's scan root/`--out`/symlink tests.

### SEC-CORE-05 — `MEDIUM` — media-repair `png_fix_crc.py` has no `*.photoslibrary` guard

File: `plugins/media-repair/skills/media-repair/scripts/png_fix_crc.py:31-39`,
`62-63` (`open(dst, "xb")`).

The helper is stdlib-only (no `medialib` import) and accepts any `INPUT`/
`OUTPUT` path: it reads a file inside a Photos bundle and can create its
output there, unlike `diagnose.py` (`refuse_if_photos_library` at line 323),
`replace_original.py` (lines 158-161, 217) and `scan.py` (lines 312-314). The
skill promises "Refuse `*.photoslibrary` before any read, list, scan or copy".
Fix: add the same component/path refusal (minimal stdlib check or import
`medialib`) for both arguments, plus a regression test.

---

## Lower-severity findings / hardening (recommended, not the primary release blockers)

### SEC-CORE-06 — `LOW` — scan `--out`/`--cache` not guarded for `*.photoslibrary` in organize/dedup (and convert, covered above)

Files: `plugins/media-organize/skills/media-organize/scripts/scan.py:560-566`;
`plugins/media-dedup/skills/media-dedup/scripts/scan.py:2373-2383`;
`plugins/media-dedup/skills/media-dedup/scripts/social_scan.py:303-305`.
These walk roots with `ml.is_in_photos_library` (good) and refuse `--out`
inside scanned roots, but do not refuse a user-supplied `--out`/`--cache`
that points inside a `*.photoslibrary`; reports/plan/thumbs/sqlite can be
written into the bundle. No media inside is modified. Fix: reuse
`refuse_if_photos_library` on out/cache as repair does, with tests.

### SEC-CORE-07 — `LOW` — symlinked media/root handling is inconsistent (organize `walk`, `recover_dates --search`; repair `walk` yields symlinks but diagnose refuses library)

Files: `plugins/media-organize/skills/media-organize/scripts/scan.py:401-416`
(os.walk without islink/lstat; dedup skips symlinks via lstat, convert skips
`islink`); `recover_dates.py:595-600` (`--search` walks without rejecting a
symlinked root or checking `is_in_photos_library`/placeholders before
probe/hash/OCR on candidates); `plugins/media-repair/.../scan.py:262-274`
(yields symlinks; its child `diagnose.py` refuses library targets, but scan
still enumerates them). This is read-only exposure of target files through a
symlink planted in a scanned tree (and can follow a symlinked root into a
bundle/placeholder), not an overwrite. Fix: declare/implement a single
symlink policy (skip `os.lstat().st_mode` symlink files and reject symlink
roots) across walk helpers, and guard `recover_dates --search` roots.

### SEC-CORE-08 — `LOW` — organize `undo.py` temp cleanup deletes by fixed suffix without SHA/ownership proof; convert temp sweeps are name-based

Files: `plugins/media-organize/skills/media-organize/scripts/undo.py:273-286`
(deletes `<dst>.media-organize-tmp` / `-case` if `lexists`, no hash), also
`apply.py:336`; convert `apply.py:819-826,833` and
`undo.py:62-88` (`_sweep_encode_tmps`) delete `.mcv-<id>.tmp.*` by name.
These are our own reserved temp names, so they are reviewed as temp cleanup
(not journal outputs); however a pre-existing user file matching the suffix
is deleted/overwritten without proof, and the organize temp name is also the
SEC-CORE-02 vector. Fix: unique temp names / ownership marker / exclusive
create; keep SHA verification for any non-temp path.

### SEC-CORE-09 — `LOW` (docs/consent) — native-Windows setup instruction omits the "ask first" gate for `win-setup.ps1`

Files: `plugins/media-convert/skills/media-convert/SKILL.md:48` ("run
`scripts/win-setup.ps1 -Hwaccel` to verify" — without `-VerifyOnly` this
downloads the portable tools and pip-installs `tzdata`, see
`win-setup.ps1:20-22,310-311`); `media-organize/SKILL.md:63-65` (says one
`win-setup.ps1` run provisions, then `-VerifyOnly` is the check; no explicit
"ask the user before provisioning"). The script itself is fail-closed and its
header documents CONSENT, and bash `check_prereqs.sh` asks before `--install`;
the skill text should require explicit user yes before a non-`-VerifyOnly`
run and the `-Hwaccel` command should say `-VerifyOnly -Hwaccel` (or be
prefaced with the ask). Not a script vulnerability.

### Reviewed and accepted (no finding)

- `delete` by name of encode progress/stderr logs under the plan's own
  `logs/` dir (`media-convert apply.py:256,259,296,306`) and journal temp
  rewrite files (`scan.py` temp + `os.replace`, `convio.compact`,
  `medialib` argfile `NamedTemporaryFile`): owned temp files only.
- `check_prereqs.sh` `eval` at lines 458-459: expands only command strings
  composed internally from pinned `requirements.tsv` + `/etc/os-release`;
  no user input; optionally replace with array execution as future hardening.
- `media-consolidate/consolidate.py:284` `socket.gethostname()` is written
  only to the local lock JSON and printed only in the lock-conflict stderr
  message (`:291`); it does not appear in plan/journal/summary/report
  shareable outputs. Second launch anyway; no P12 output issue.
- `review_ui.py` Host check strips `:80` before comparing
  (`_host_ok`, lines 946-958), which is a fail-closed false negative if the
  server ever bound port 80 (needs root); no bypass. Could simplify later.

---

## Per-skill checklist

### media-repair

- Network: none (`diagnose.py`, `scan.py`, `replace_original.py`,
  `png_fix_crc.py`; only local ffmpeg/ffprobe/exiftool/jpeginfo/pngcheck/
  swift probes). SKILL says local only; no upload code.
- Subprocess/argv: all `subprocess.run`/`Popen` use argv lists, no
  `shell=True`/`os.system`/`eval`; `exiftool_json` shared finding
  SEC-CORE-01 (argfile newline) applies; `replace_original` runs
  `diagnose.py` with fixed script path + path argv; `apple_playable.swift`
  invoked via `swift` argv.
- Paths: `refuse_if_photos_library` on scan roots/out/cache, diagnose input,
  replace original/fixed/backup-dir/from-jsonl; realpath+NFC+casefold guards
  in `medialib.path_inside`/`norm_path_key`; `png_fix_crc.py` gap →
  SEC-CORE-05. Scan walk yields symlinks but diagnose refuses library
  targets (SEC-CORE-07 note).
- Deletions: `replace_original.py:248` only `tempfile.mkstemp` temp created
  in the original folder (copy verified against `fixed_sha256` before
  `os.replace`; `finally` removes only that temp); `medialib.py:187`
  `NamedTemporaryFile` argfile temp. `replace_original` backup copy is
  SHA-256 verified before replacing; ORIGINAL gate compares full SHA-256;
  FIXED gate re-diagnoses or validates fresh jsonl (path/size/mtime/sha,
  VERDICT OK, scan mode, apple flag). No journal/undo CLI beyond the
  backup-side `replace-log.jsonl` record.
- Server: none.
- Installers: shared `check_prereqs.sh` reviewed/approved; Swift/AVFoundation
  optional gate only.

### media-dedup

- Network: none (no urllib/socket/http in scripts; review_ui is loopback
  only and shared/approved; social scan reads local files/ffmpeg/tesseract).
- Subprocess/argv: all argv lists, no shell; tesseract/ffmpeg/ffprobe calls
  pass paths as separate arguments; shared `exiftool_json` SEC-CORE-01.
- Paths: strongest of the four: `walk` rejects symlinked roots, uses
  `os.lstat` to reject symlink files, prunes `*.photoslibrary` any case,
  refuses library roots via realpath; `apply.py` guards plan, roots,
  quarantine, journal records, every `move_file` src/dst, reference
  containment via `ml.path_inside` (realpath+NFC+casefold); `quarantine_target`
  rejects `..`/outside-root; `social_apply` guards plan/journal/quarantine/
  sources/reference; undo guards journal paths. Residual: `--out`/`--cache`
  not photoslibrary-guarded (SEC-CORE-06, LOW); `simlib.write_thumbnail` and
  `_apply_merge` restore follow pre-existing paths in plan/user folders
  (same-user local hardening note, not observed exploit).
- Deletions (all reviewed): `apply.py:369,388` XMP sidecar only when created
  in this call (`xmp_backup is None`); `:452` just-created hard link on SHA
  mismatch; `:454` source after destination SHA-256 == plan digest; `:467`
  exclusive `dst+TMP` temp; `:472` exclusive copy on mismatch; `:474` source
  after verified copy; `:482` empty dir under quarantine root;
  `undo.py:38` XMP only when `sha(xmp) == sha_after` and `prior_sha is None`;
  `scan.py:1573` own journal `.tmp`; `social_scan.py:289`
  `NamedTemporaryFile` crop; `simlib.py:247` own `.part-<pid>` ffmpeg temp;
  `medialib.py:187` argfile temp. Issue insumo counts (apply 7, undo 4 for
  apply/undo paths) match plus these extras reviewed.
- Journal/undo: WAL-free but full journal checks: live records keyed by dst;
  `move_file` never overwrites (hard link/`xb`), verifies SHA-256 at
  destination before removing source; undo checks destination SHA-256 and
  original-path occupancy before restoring, rolls back groups, prunes only
  empty quarantine dirs; merge undo verifies `sha_after` and restores prior
  tags/XMP only if unchanged. `journal.jsonl`/`mapping.csv` written by apply.
- Server: shared `review_ui.py` approved (dedup profile included).
- Installers: shared `check_prereqs.sh` approved; dedup has no win-setup
  (native Windows requires Git Bash/WSL as documented).

### media-organize

- Network: none (scripts; shared review_ui loopback only).
- Subprocess/argv: argv lists only; `recover_dates` ffmpeg/ffprobe/OCR calls
  pass paths as separate argv; shared exiftool argfile SEC-CORE-01.
- Paths: `ml.is_in_photos_library` on scan roots; scan refuses `--out` inside
  source via realpath+NFC+casefold; apply guards plan dest, every src/dst and
  backup via `refuse_if_photos_library` (symlink-aware); undo guards journal
  src/dst. Issues: SEC-CORE-02 (apply temp symlink), `recover_dates --search`
  and scan walk symlink policy (SEC-CORE-07), output guard LOW (SEC-CORE-06).
- Deletions (all reviewed): `apply.py:336` temp after copy SHA mismatch (own
  temp, but see SEC-CORE-02); `apply.py:340` source after `copy2` + SHA-256
  verification match and rename to target (move mode); `undo.py:170` copy
  removal only after `sha256(dst) == r["sha256"]`; `undo.py:266` pending
  remove-dst only after `_pending_state` verified live SHA-256 equality
  (`sha(dst)==sha(src)`); `undo.py:275,285` fixed-suffix temp cleanup without
  SHA (SEC-CORE-08); `undo.py:441` empty dirs only under destination root;
  `scan.py:340` own journal temp; `medialib.py:187` argfile temp. Issue
  insumo counts (undo 4, apply 3) match.
- Journal/undo: write-ahead `pending` intentions fsync'd before mutations,
  compaction crash-safe (temp+fsync+`os.replace`), re-run refuses unresolved
  pendings with evidence; undo restores newest-first, move mode refuses
  occupied original, copy mode requires SHA match; empty dir cleanup bounded
  by dest root. Temp naming gap as above.
- Server: shared `review_ui.py` approved (organize profile + export).
- Installers: shared `check_prereqs.sh` approved; `win-setup.ps1` pins
  verified by `tests/test_win_setup_integrity.py`; doc consent note
  SEC-CORE-09.

### media-convert

- Network: none in scan/apply/undo/quality (shared review_ui loopback only);
  `win-setup.ps1` downloads pinned tools only when run without
  `-VerifyOnly`.
- Subprocess/argv: all argv lists, no shell; ffmpeg/ffprobe/exiftool/SetFile/
  swift calls use path arguments after `-i` / `-tagsFromFile`; no
  `shell=True`/`os.system`/`eval`; shared `exiftool_json` SEC-CORE-01.
  `quality.py:314` `shutil.rmtree(work)` only on `tempfile.mkdtemp` dir.
- Paths: `refuse_reason` checks `is_in_photos_library(src)` and reference
  folders; process checks target/sidecar/backup library containment; undo
  refuses journal paths in library. **Gap:** scan has no library guard and
  follows symlinked roots / writes out+cache inside bundle (SEC-CORE-04);
  plan-dir outputs (apply logs/journal/report) inherit the same gap if scan
  wrote the plan there.
- Deletions (all reviewed): `apply.py:256,259,296,306,819,826,833` own
  progress/stderr/temp `.mcv-<id>.tmp.*` files (name-based cleanup reviewed
  at SEC-CORE-08); `:1155,1186` own verified temp after placement;
  `:1174,1182` just-created exclusive `final` on copy/copystat failure;
  `:1229` backup copy created in this call on SHA mismatch; `:1231` source
  after backup copy SHA verification; `:1242` rollback of files created this
  run. Undo: `:156,189,203,206,213,236,238,246,248,251,317,319,340,342,350,352,354,412,415,424,426,433`
  all verify journal SHA-256 (`_check_outputs`, backup/src/target hashes)
  before removal; **exception `:284-285` `_adopt_if_restored` → SEC-CORE-03**;
  `:86` encode temp sweep name-based (SEC-CORE-08). `scan.py:296` journal
  temp; `convio.py:210` empty dirs within stop; `medialib.py:187` argfile
  temp. Issue insumo counts (undo 24, apply 14) match.
- Journal/undo: WAL `committing` intentions fsync'd before commit; prepared
  record carries target/sidecar SHA-256 (WAL3 #328); undo verifies target,
  backup and sidecars against journal hashes; rollback restores original and
  removes only outputs created this run; compaction temp+replace; dry-run
  opens no journal writes. Gap only SEC-CORE-03 adoption path.
- Server: shared `review_ui.py` approved (convert profile + export).
- Installers: shared `check_prereqs.sh` approved; `win-setup.ps1` + tools.json
  approved; doc consent note SEC-CORE-09.

---

## Insumos #377 verification

- **Deletion counts from the issue** match the code at `d140358`:
  convert `undo.py` 24, `apply.py` 14; dedup `apply.py` 7; organize
  `undo.py` 4, `apply.py` 3; repair `replace_original.py` 1. Additional
  deletion sites not listed in the issue were found and reviewed:
  `medialib.py:187`; dedup `undo.py:38`, `scan.py:1573`, `social_scan.py:289`,
  `simlib.py:247`; organize `scan.py:340`; convert `scan.py:296`,
  `quality.py:314`, `convio.py:210`, `apply.py` temp/progress lines and
  `undo.py:86` sweep. All except SEC-CORE-03/08 are SHA-verified or owned
  temp-only.
- **Network**: `http.server` only in `review_ui.py` (loopback Host+CSRF
  guards verified; identical copies match `shared/review_ui.py` md5);
  `urllib.parse` only imported for URL parsing; no `urllib.request`/`requests`
  in the four core skills; `curl` occurs only in the manual Homebrew text of
  `check_prereqs.sh` (never executed) and in `win-setup.ps1` pinned downloads.
- **Execution**: no `shell=True`, `os.system`, `os.popen`, `eval`/`exec` in
  Python scripts (grep empty); all subprocesses use argv. `check_prereqs.sh`
  has `eval` only on internally generated package-manager command strings.
- **Install**: core skills install nothing; `check_prereqs.sh` requires
  `--install` + confirmation or `--yes`; `win-setup.ps1` is explicit-run
  consent with pinned SHA-256+size before extraction; pip only for tzdata on
  Windows (and media-sensitive second launch, out of core scope).
- **Privacy outputs**: `media-consolidate/consolidate.py:284` hostname is
  lock-file/stderr-only (not in shareable plan/journal/summary/report);
  no P12 leak found. Tracked-tree privacy grep (AGENTS.md pattern) is empty.
  Versioned media fixtures: **23** files at `d140358` (issue says 22 —
  base moved), exiftool shows none carry GPSLatitude/GPSLongitude/Artist/
  Owner/SerialNumber/Author/Copyright/Creator/Make/Model.
- **Placeholders/units**: shared `ml.is_placeholder`/`unit_skip_reason` and
  scans gate placeholders before probing (P1/P2); convert scan skips
  placeholders/young units before metadata. `recover_dates --search` lacks
  placeholder guard (SEC-CORE-07 note, read-only helper).

## Tests / gates run

- `python3 -I tests/check_repo.py` — passed.
- `python3 tools/sync_shared.py --check` — shared copies in sync.
- `plugins/media-repair/tests/test_photos_guard.py`,
  `plugins/media-organize/tests/test_photos_guard.py`,
  `plugins/media-convert/tests/test_photos_guard.py`,
  `plugins/media-organize/tests/test_path_guards.py`,
  `plugins/media-dedup/tests/test_path_guards.py`,
  `tests/test_win_setup_integrity.py` — all passed (pwsh-dependent cases
  skipped on this host).
- `claude plugin validate` for all four plugins — passed with warnings.
- `plugins/media-repair/tests/run_tests.py` and
  `plugins/media-organize/tests/run_tests.py` — passed. Full convert/dedup
  suites were not completed in this review environment (CI runs them);
  targeted tests above plus reproductions cover the findings.

## Blocker issues to open (linked to #60)

1. **SEC-CORE-01 (HIGH, shared/medialib.py + all 4 copies)** — exiftool `-@`
   argfile newline option injection in `exiftool_json`; fix argv/exclusive
   escaping + regression test.
2. **SEC-CORE-02 (HIGH, media-organize)** — `apply.py:333-338` predictable
   temp path follows pre-planted symlink / overwrites outside destination;
   fix exclusive temp creation + test.
3. **SEC-CORE-03 (HIGH, media-convert)** — `undo.py:273-285` adoption path
   deletes unverified (and duplicate-path-crashing) subtitle sidecars; fix
   SHA verification/dedupe + fail-before test.
4. **SEC-CORE-04 (MEDIUM, media-convert)** — `scan.py` missing
   `*.photoslibrary` refusal on roots (symlink) and `--out`/`--cache`; fix
   guards + scan tests.
5. **SEC-CORE-05 (MEDIUM, media-repair)** — `png_fix_crc.py` missing
   `*.photoslibrary` guard; fix + test.
6. (Recommended, low) SEC-CORE-06/07/08/09 hardening/doc fixes; can be
   batched with the above or follow-ups.

---

## Addendum 2026-12-19 - fix closure and final verdict

Original report above is kept as recorded on base `d140358` (verdict BLOCK). Every
SEC-CORE-01..09 finding now has a closed issue, a merged fix PR on main, fail-before
regression coverage, and a final status. Evidence input: `plan/research/R01-RELEASE-GATE-60.md`
(gate #420, base `a98e678`), section "Security review #377 - closure of SEC-CORE-01..09".
**Final security verdict: APPROVE** for the core four at 1.0.0; #60 closed on 2026-12-19.

| Finding | Severity | Issue | Fix PR | Merge commit | Regression test (fail-before on old code) | Final status |
|---|---|---|---|---|---|---|
| SEC-CORE-01 shared `medialib.exiftool_json` argfile newline option injection | HIGH | #390 | #402 | `961c09e` | `tests/test_medialib_real.py` - newline filename + companion keeps `Artist=ORIGINAL`; relative leading-dash path; all shared copies synced | FIXED / APPROVE |
| SEC-CORE-02 organize `apply` predictable temp symlink / overwrite outside destination | HIGH | #391 | #397 | `fb867f6` | `plugins/media-organize/tests/run_tests.py` `sec_core_02_tests` - planted symlink victim untouched, legacy temp file preserved, unique exclusive temp, normal-copy control | FIXED / APPROVE |
| SEC-CORE-03 convert `undo` adoption deletes unverified/duplicate sidecars | HIGH | #392 | #398 | `f0ce824` | `plugins/media-convert/tests/run_tests.py` `sec_core_03_tests` - edited/unverifiable sidecar refused and kept; verified duplicate path removed once | FIXED / APPROVE |
| SEC-CORE-04 convert `scan` missing `*.photoslibrary` guard on roots/`--out`/`--cache` | MEDIUM | #393 | #399 | `576a758` | `plugins/media-convert/tests/test_photos_guard.py` - bundle root, symlinked root, `--out`/`--cache`/backup rejected before writes | FIXED / APPROVE |
| SEC-CORE-05 repair `png_fix_crc.py` missing `*.photoslibrary` guard | MEDIUM | #395 | #396 | `086e3d8` | `plugins/media-repair/tests/test_photos_guard.py` - INPUT/OUTPUT in bundle (mixed case + symlink) refused, fixture unchanged, ordinary path still works | FIXED / APPROVE |
| SEC-CORE-06 LOW `--out`/`--cache` not guarded inside `*.photoslibrary` (organize/dedup; convert covered above) | LOW | #394 | #401 | `bf9db22` | `plugins/media-organize/tests/test_sec_core.py` + `plugins/media-dedup/tests/test_sec_core.py` - scan/social_scan `--out`/`--cache` refused and create nothing | FIXED / APPROVE (residual below closed by #422) |
| SEC-CORE-07 LOW symlinked media/root handling inconsistent | LOW | #394 | #401 | `bf9db22` | `plugins/media-organize/tests/test_sec_core.py`, `plugins/media-repair/tests/test_sec_core.py`, `plugins/media-convert/tests/test_sec_core.py` - single symlink policy: skip link files, prune link dirs, refuse link roots; `recover_dates --search` guarded | FIXED / APPROVE (Windows residual below closed by #424) |
| SEC-CORE-08 LOW organize/convert temp cleanup by fixed suffix without ownership proof | LOW | #394 | #401 | `bf9db22` | `plugins/media-organize/tests/test_sec_core.py` + `plugins/media-convert/tests/test_sec_core.py` - unique tokenized temps; undo preserves pre-existing legacy-suffix user files/symlinks and sweeps only journal-recorded owned temps | FIXED / APPROVE |
| SEC-CORE-09 LOW native-Windows setup docs omit "ask first" gate for `win-setup.ps1` | LOW | #394 | #401 | `bf9db22` | `plugins/media-organize/tests/test_sec_core.py` + `plugins/media-convert/tests/test_sec_core.py` - SKILL asks the user first and uses `-VerifyOnly` / `-VerifyOnly -Hwaccel` | FIXED / APPROVE |

Fail-before suites: `test_sec_core.py` exists in all four core plugins and runs inside each
plugin suite; `test_photos_guard.py` runs in repair, organize and convert; the shared
`tests/test_medialib_real.py` covers SEC-CORE-01. All were green on the gate base `a98e678`
(`plan/research/R01-RELEASE-GATE-60.md` DoD item 7).

### Residuals and gate pointer

- **SEC-CORE-06 residual** - `cross_root_report.py --out` could still write inside a
  `*.photoslibrary`: closed by #419 via PR #422 (merge `76ad285`), fail-before test in
  `plugins/media-dedup/tests/test_sec_core.py` (`cross_root_report --out` refused and creates
  nothing).
- **SEC-CORE-07 residual** - Windows junctions were not covered by the symlink policy: closed by
  #415 via PR #424 (merge `bc3a578`), shared `medialib.py` `link_kind`/`refuse_link_root`/
  `walk_dirs` policy plus `plugins/media-dedup/tests/test_path_alias.py` and
  `walk_reparse_loop_policy` in organize/repair/convert `test_sec_core.py`.
- **Gate evidence pointer** - `plan/research/R01-RELEASE-GATE-60.md` section "Security review
  #377 - closure of SEC-CORE-01..09" records the same issue/PR/merge table and final APPROVE.
- **Note on the gate report's historical statements** - its verdict "no open blockers" and DoD
  row 10 / process note "all `blocked_by` dependencies of #60 are CLOSED" describe base
  `a98e678` when PR #420 was created; #415/#416/#417/#418 were open and linked as blockers at
  14:43Z and were closed afterwards by PRs #421/#422/#423/#424 and #418. The gate report is kept
  as the historical record (not rewritten); this addendum records the post-gate closure. No tag
  or GitHub Release existed at this addendum - it is the owner's step in `plan/RELEASE-R01.md`.