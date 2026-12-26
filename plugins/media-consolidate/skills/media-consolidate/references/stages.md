# Stage contracts (what feeds the next stage)

Authoritative inside the installed skill: `decisions.md`. This file is the
short operator version. User decisions (P-U1..P-U4) override the defaults
where noted.

## 0 intake (consolidate itself)

Inputs: folders and/or Takeout `.zip`/`.tgz` parts. Zip/tgz sources require
`--work-mode copy` (init refuses them in move/in-place mode). In **copy mode** every
Takeout part is extracted into ONE folder `WORK/<label>/` (a photo's `.json`
is often in another part); archives are extracted **one at a time** (verify
zip CRC/size + SHA-256, journal, stop and tell the user which archive can be
deleted; the skill never deletes sources; re-run the same apply/token for the
next archive; pairing waits until all parts are extracted); folders are copied file by file into a hidden
unique tokenized temp (`<basename>.consolidate-<token>.part`, created
`O_CREAT|O_EXCL|O_NOFOLLOW`, 0600, fsync, SHA-256 over the copy + one temp
verify, atomic rename; returned digest feeds the manifest with no re-hash).
Pending temps are recorded in `plans/00-intake/pending.jsonl`; the pre-apply
sweep removes only registered regular owned temps and preserves/reports
unknown `*.consolidate-part` files and links (never follows them). Skipped and
counted: cloud placeholders, files younger than `--min-age`, anything inside
`*.photoslibrary` (the whole source is refused), and a Google Takeout trash
folder (`Takeout/Google Photos|Fotos/<Lixeira|Trash|Bin|Papelera|Corbeille|Papierkorb|Cestino>`,
only top level of a Takeout root; never a same-named folder elsewhere). The
single init/intake question `--takeout-trash exclude|include` records the
answer in `config.takeout_trash` (default `exclude`); `report` shows the
excluded count per trash folder, and `include` forwards `--include-takeout-trash`
to every sibling scan (dedup never prefers a trash copy as keeper). Zip-slip/tar-slip members
are refused. Scan output: `plans/00-intake/plan.json`, `intake.jsonl`
(progress journal: a re-run after interruption reuses it, section 3.4),
`summary.txt`; after apply, `manifest.jsonl` (source, work path, size, mtime,
sha256). Never writes into a source. In **in-place/move mode** (P-U1 default; `--work-mode move` is an alias) intake
is recorded skipped and the stages work directly on the given folders (the
given folders are changed); `scan`/`dry-run`/`rescan`/`apply intake` there
print a notice, exit 0 and keep the stage skipped (#527).
`scan`/`rescan`/`apply intake` accept `--jobs N` (default 1 = serial): sources
are listed and files copied on N threads, with the journal/plan/manifest drain
in config/plan order (byte-identical for any N); a manifest heartbeat re-emits
the stderr progress line while a single huge file stalls the per-item ticks
(stderr only, `MEDIA_QUIET` silences it). Archive members keep their planned
mtime after extraction (`os.utime`), so the sibling `--min-age` gate sees the
real member age instead of the extraction time.

## 1 repair (diagnose + batch fix, P-U2: whole-video decode)

`diagnose.py` (sibling skill media-repair) takes ONE file and has no plan/journal/undo, so the
orchestrator loops over every media file in the work roots and stores one
line per file in `plans/01-repair/diagnose.jsonl` (path, size, mtime, ctime,
mode, tool versions, verdict, explanation, decode_lines, decode_error_lines,
decode_benign_lines, decode_class) with `--json --full` (the whole video, not just 10 minutes).
`decode_lines` keeps up to 8 unique scrubbed decoder lines; benign muxer/probe
noise (null-muxer dts, `[mjpeg] overread` with exit 0 and SOI/EOI, HEIC
alphamerge retried with `-map 0:v:0`) is informational (verdict OK), real
decoder lines are DECODE_ERRORS (strict `-err_detect crccheck+bitstream+buffer`).
Resumable: a line whose `(size, mtime, ctime)` still matches AND was recorded
under the same diagnose mode and decoder versions (ffmpeg/ffprobe/diagnose.py)
is not re-run (P6; transient `ERROR` lines are always re-diagnosed).
`scan`/`rescan repair --jobs N` runs the per-file `diagnose.py` (sibling skill media-repair) subprocesses in
a thread pool (default: CPU count capped at 8; 1 = serial); the main thread is
the single `diagnose.jsonl` writer, committing records in walk order (flush +
fsync per record), so the journal is byte-identical for any N and resumable
after kill/Ctrl+C. Progress lines include an ETA.
Output: `summary.txt` (counts per verdict, broken vs valid-but-not-widely-playable
separated, plus informational benign decoder noise), `repair-list.csv` (broken verdicts only:
MISSING_INDEX/TRUNCATED/DECODE_ERRORS/BAD_HEADER/ZEROED/NOT_MEDIA; findings show the first
1-3 decoder lines), `transcode-list.csv` (INCOMPATIBLE_CODEC: valid files
media-convert handles) and `repair-plan.json` (batch recipes per broken file).
`report` carries class counts (broken/transcode/informational) and fixed/failed/manual
repair counts (also in `--shareable`, counts only) and, non-shareable,
`decode_samples` with the first decoder lines (no paths). Verdict
classes come from the verdict list documented in media-repair `diagnose.py` (sibling skill media-repair) (read from
its docstring, never a second hard-coded list).
Fixing is a batch flow driven by media-repair's `repair_batch.py` (sibling skill media-repair) (#574):
after `scan repair` writes `diagnose.jsonl`, it runs `repair_batch.py` (sibling skill media-repair) plan
--diagnose plans/01-repair/diagnose.jsonl --out plans/01-repair/repair-plan.json
(read-only; healthy/`INCOMPATIBLE_CODEC` rows stay out; unrepairable rows are
`manual` with a reason). `dry-run repair` calls `repair_batch.py` (sibling skill media-repair) dry-run
(counts per recipe, disk forecast, token) and the stage token is still
`SHA-256(plan bytes + dry-run bytes + "repair")[:8]`, with `plan bytes` now
being `repair-plan.json` (legacy states without it keep binding
`diagnose.jsonl`). `apply repair` passes the same token to `repair_batch.py` (sibling skill media-repair)
apply: recipes run with `--jobs` (default 4), write only `<stem>_fixed.<ext>`
beside the originals, never touch the originals, re-diagnose every output
(`diagnose.py` (sibling skill media-repair) `--full`) and keep only `VERDICT: OK`; failures are removed and
journaled, manual rows are journaled without touching the file, and the
journal (`plans/01-repair/journal.jsonl`) is deterministic/resumable. A run
with failed rows exits 3 -> `applied-with-refusals`; otherwise `applied`.
`report` (and `--shareable`, counts only) shows `fixed` / `failed` / `manual`
counts; the non-shareable report lists the repair journal/plan files.
Replacement is a separate opt-in (`repair_batch.py` (sibling skill media-repair) replace, own dry-run and
token) that passes each verified pair through `replace_original.py` (sibling skill media-repair); its
backup goes to `STATE/repair-backups/<rel>` (outside every source/work/dest
root) via `--backup-dir`/`MEDIA_CONSOLIDATE_STATE`, and the replace log
records the absolute backup path. Global undo runs repair last (first stage
of the pipeline): `repair_batch.py` (sibling skill media-repair) undo deletes only the `_fixed` files its
journal created whose SHA-256 still matches, refusing modified outputs.
System folders (#646): every walk and archive intake skips `#recycle`, `@Recycle`, `#snapshot`,
`@Recently-Snapshot`, `$RECYCLE.BIN`, `System Volume Information` and `lost+found` case-insensitively
(same shared list as the sibling scans); counts appear in the intake/repair summary and plan.

Repair backups (#575): every walk skips a folder named exactly `media-repair-backup/`
(backups written by `replace_original.py` (sibling skill media-repair) next to a replaced original), so those
broken originals are never diagnosed again or ingested by a later stage. The
stage records `backup_root` in state and the non-shareable report shows the
absolute path; `repair_batch` passes `--backup-dir` on every replace so the
backup stays outside every source/work/dest root.
Repair-first (HARDEN2 #232, gap G6 closed): dedup/organize/sensitive/convert scans accept
`--exclude-list`, and the consolidate passthrough forwards it (scan side); a listed file
holds back its whole capture unit. Forwarding
stays explicit (no auto): the final report prints the broken count + the re-scan hint
with the absolute `repair-list.csv` path (sibling scans inherit the caller's cwd); valid
INCOMPATIBLE_CODEC files are never in the exclude list.

## 2 dedup (+social-stamp sub-step, #290)

`scan.py WORK/<label>... --out plans/02-dedup [--reference R...] --min-age M` (sibling skill media-dedup)
(float minutes). Outputs `plan.json` (schema 2 + manifest), `report.html`,
`report.csv`, `summary.txt`. Related review volume (#587): `report.csv` related rows
carry `category` (stable code) and `partner_path` (`evidence` stays evidence),
ordered by actionability (chained "looks the same" first, bursts/retakes last);
`summary.txt` and the dedup dry-run print pair counts by category, series count,
total and the actionable count (excluding `separate_shot_burst`). `scan dedup`
also accepts `--related-detail full|series` (default `full`; `series` collapses
each series to one representative row in `report.csv`; `plan.json` stays
complete). The dedup stage question quotes the actionable count and series
count from `summary.txt`/dry-run, never the raw related pair count. Apply adds `--apply` (same `--reference` list);
losers with sidecars + Live partner go to `WORK/<label>/_duplicados/<rel>`, unless
the user explicitly chose `--dedup-exact-action delete` (permanent exact-tier deletion
after the dry-run list and child confirm token; alias/sidecar/Live protections stay).
Needs media-dedup on `main` (or `--skills-dir` to it); otherwise `init`
refuses with the install command unless the stage is skipped (warn: duplicates
get `_0001` names, no date evidence from copies). `--merge-metadata` is
forwarded to the dedup apply/dry-run (apply-only, never the scan) so a keeper
missing date/GPS/people/description can receive the union and the earliest
plausible date (embedded or sidecar) in `<keeper>.xmp`; the edited sidecar is
backed up and `undo --to dedup` restores it byte-identically, and organize then
exempts that just-written sidecar from `--min-age` (#593). The dry-run prints
the metadata-hint and date-conflict counts (conflicts are also a separate
`date_conflicts` list in the plan/report); `--keeper-overrides FILE` /
`--keeper-override OLD=NEW` are forwarded to the dedup dry-run/apply and the
override file is bound to the confirm token (a changed file refuses the old
token, exit 6); `plan.json` is never edited. `scan dedup` also accepts
`--no-thumbs` for large libraries (thumbnails are optional and phase 8 shows
their total).

Decision (#290, tier L): the social-stamp flow is a sub-step of this stage,
not its own skill or stage (no plan-dir renumbering; sibling quarantine/undo
machinery is reused as-is). Position: inside dedup, before organize (stamped
re-downloads leave before organize names anything). `scan dedup` also runs
`social_scan.py` (sibling skill media-dedup) into `plans/02-dedup/social/` (same roots/refs/min-age, plus
`--exclude-list`/`--no-pixel`/`--ocr`/`--jobs`/`--cache` passthrough; `--jobs` and `--cache` also reach the dedup
scan, so the social sub-step has identical output for any N and reuses the shared metadata/probe cache; its own
stderr progress and elapsed seconds are shown/recorded); `dry-run` appends the
social dry-run (confirmed tiers only) to `dryrun.txt` AND prints its list on
stdout, so the same confirm token binds both plans and the agent can show the
user which files would move before asking for the explicit yes (a blind yes is
not consent); the stage question also points to `social_review.csv`, and
`apply` runs the dedup apply first, then the social one with
`--allow-unreviewed` (the shown dry-run list + the explicit yes to the token
IS the review; `likely` rows never move - without `--only` the sibling
selects confirmed rows only; dedup runs first because a social move
only refuses its own file, while a dedup move after a social one would void
the whole group). `--social-action delete|quarantine|skip` chooses the social
action: delete (permanent, confirmed TikTok/Kwai supported networks only) needs
the child confirm token from the dry-run and forwards it; quarantine keeps
`_social_stamp/` with undo; without an explicit choice it skips. `--no-social`
opts the stage out; a media-dedup without the social scripts degrades to
`unsupported` (stage still green). `dry-run dedup --social-labels FILE`
(path,label CSV written by `review_ui.py` (sibling skill media-dedup); `approve` rows only) lets the owner
move reviewed `likely` rows too: the labels file is validated, listed in the
dry-run (header shows approved confirmed/likely counts and the sibling dry-run
lists each approved path with its tier), stored in state
(`dry_run.social.labels` + `labels_sha256`, `social_labels` path) and bound to
the confirm token, so editing the labels after the dry-run refuses the old
token (exit 6). With labels the social action is forced to `quarantine`
(delete is refused, likely rows are never permanently deleted); `apply` passes
`--only labels.csv --action quarantine` to `social_apply.py` (sibling skill media-dedup), so only approved
rows move and unapproved ones stay; `undo --to` chains `social_undo.py` (sibling skill media-dedup; social journal
first, reverse of apply) and binds both journals in the token; permanent
deletions are reported as "deleted at the user's request, cannot be restored"
and the undo continues. Dedup/social overlap (#591): in the social dry-run and apply, a selected row whose file dedup will move/moved (dedup dry-run output; apply journal or expected `_duplicados/` copy) is reported as already handled by dedup, not refused; the social child gets a filtered `social_plan.effective.json` (and `labels.effective.csv` with `--social-labels`, while the original plan/labels stay bound to the token), the dry-run lists each overlap path plus `already handled by dedup: N file(s)` and records `dry_run.social.overlap`, apply reports the same social/overlap counts and exits 0, and `WARNING: N duplicate group(s) would leave no copy in the library` appears when every copy of a duplicate group leaves (all stamped or stamped keeper plus dedup losers; `no_copy_groups`/`all_stamped_groups` in state). Undo restores both sub-steps (dedup journal + social journal).

## 3 organize

`sibling skill media-organize`: `scan.py WORK/<label>... --dest DEST --out plans/03-organize --tz TZ
--min-age M` (integer minutes). `recover_dates.py` (sibling skill media-organize)
for the review list;
user-approved dates -> `overrides.csv` -> re-scan. Apply uses `--mode move`
(the work area is our own verified copy, or the user's confirmed disposable
copy). Existing `.nsfw` markers are kept (O03); `_sensivel/` in a source is
skipped unless `--include-sensitive`. Dry-run is the default (G3): the bare
command only prints, `+ --apply` executes with a token.
Min-age visibility (#593): the organize scan writes `plans/03-organize/skipped_recent.txt`
(paths + mtime + wait_until) and `plan.json` `skipped_recent`/`min_age`; its
`summary.txt` and `apply.py` (sibling skill media-organize) dry-run print a counts-only `WARNING: ... still
changing ... wait until ...`. `scan`/`dry-run organize` re-print that warning
on stdout (counts + wait time, no filenames) and record it in
`stages.organize.scan.recent_skipped` / `dry_run.recent_skipped`; the SKILL
stage question asks the user to wait/re-scan or continue without those files.
Before the organize scan, consolidate collects live journal-written paths
(repair `*_fixed.*` outputs, dedup `--merge-metadata` XMP sidecars, only while
byte-identical to the journal SHA-256), writes
`plans/03-organize/pipeline_written.txt` and passes `--pipeline-written` so
those just-written files are exempt from `--min-age` and their capture unit is
planned instead of held back.

## 4 sensitive (P-U3: runs before declutter and convert, asks before installs)

`fetch_models.py` (sibling skill media-sensitive; consent + AGPL disclosure, its own question), then
`scan.py DEST --out plans/04-sensitive --tz TZ --min-age M` (sibling skill media-sensitive; float minutes).
Scan skips `_revisar`, `_duplicados`, `_sensivel` and never analyses Live
Photo units or HEIC/HEIF (S09) - shown as excluded counts, never offered.
Runs before declutter and convert (#667): a `.nsfw` rename stays in the year
folder and convert later converts it keeping the `.nsfw` marker in the
converted output name and in the backup original; move/quarantine take the
file out of the year folders, so convert never encodes or backs it up. The
report/final summary warns (counts only) only if a converted output/backup
of a flagged video lost the `.nsfw` marker.
Tests use `--mock` (test-only passthrough, no models). Apply with
`--disposition rename|move|quarantine --tiers ... --dest DEST [--reference
...]`; the disposition/tiers are chosen at `dry-run` time and recorded as the
stage decision. Never `--purge-quarantine` (denylisted). The scan forwards
`--gpu-provider VALUE` and `--hwaccel VALUE` (allowlist + `OPT_WITH_VALUE`,
scan-only: apply.py decodes nothing, so dry-run/apply never receive them);
existing sensitive flags (`--no-second-opinion`, `--mock`, `--exclude-list`,
`--incremental`/`--since`/`--state-file`) stay untouched and `=` spellings
pass verbatim. `scan sensitive`/`rescan sensitive` accept them; switching
`--hwaccel` does not discard media-sensitive's resume journal.

## 5 declutter (optional, #642; after sensitive, before convert)

Opt-in at init with `--with-declutter` (default flow unchanged when omitted).
`sibling skill media-declutter`: `declutter_scan.py DEST --out plans/05-declutter`
after sensitive, so flagged `_sensivel/` units never show in its galleries.
`dry-run/apply declutter` takes `--declutter-action quarantine|delete|skip` and
`--declutter-labels FILE` (`path,label` from media-declutter's `review_ui.py` (sibling skill media-declutter); owner `junk` rows
only; labels bound to the token; quarantine to `DEST/_declutter/` default,
delete explicit with full list + token, never preselected). Skip is recorded
with `--reason`. Quarantined files are out of the year folders and excluded
from convert. Strict reverse undo: `undo --to declutter` restores byte-identical
(delete reports deleted files as not restorable). Skipping declutter never
blocks convert.

## 6 convert (P-U4: skips `_revisar/` until dates are resolved; runs last after sensitive/declutter)

`scan.py <roots> --out plans/06-convert --min-age 10m [--reference R...]` (sibling skill media-convert)
where `<roots>` is the explicit list of `DEST/YYYY/` folders (plus
`DEST/_revisar/` only with `--include-revisar` at scan time). `_sensivel/`,
`_duplicados`, `_declutter`, `media-convert-backup` are skipped by the sibling
itself (G2), so files quarantined/moved by sensitive or declutter never enter
the convert plan. A `.nsfw` file kept in the year folder by sensitive's rename
disposition IS converted (expected): the marker stays in the output name and
in the backup original. Sensitive/declutter journal results recorded before
convert still count in reports and release keeper resolution; skipping
either stage never blocks convert; state files from the old
`convert-before-sensitive` order are refused with a clear message.
`scan`/`rescan convert --jobs N` forwards `--jobs N` to the sibling probe pool
(default: CPU count capped at 8, same policy as repair scan; `1` = serial;
`--jobs 0`/non-integer exit 2). `--jobs` is validated/normalized by
consolidate, stays out of the sibling plan settings, and is recorded as
`scan.jobs`; the plan/report outputs are identical for any N, the stderr
progress line carries an ETA, and an interrupted scan resumes from
`plans/06-convert/units.jsonl` (re-run the same command). The scan summary line
shows `(jobs=N)` so the stage question can state the worker count/ETA for a
large library. `dry-run convert --jobs N` also forwards `--jobs N` to
media-convert's apply (recorded in `dry_run_opts` and reused on apply; default
remains the sibling's `1`).
Why a probe costs seconds per file: each video runs ffprobe metadata, a
full-file packet PTS scan, a SHA-256 over the file, and for some rules a full
`ffmpeg -f null` decode; `--jobs N` overlaps those processes across cores/I/O.
Growth forecast (#597/#670): media-convert's plan records `growth_forecast` by
source codec and target profile (point factor, range, estimated output GiB
and expected >2.0x rejections; `--profile hevc` scans get HEVC-specific
factors). `scan`/`rescan convert --hwaccel VALUE` forwards `--hwaccel` to
the sibling scan, and `dry-run/apply convert` forwards `--accept-growth`,
`--skip-growth-risk` and `--hwaccel` to media-convert's apply (recorded in
`dry_run_opts`, reused on apply; `--accept-growth`/`--skip-growth-risk` are
refused on scan with exit 2). The dry-run prints the per-codec estimate/range,
the growth-guard risk and the HEVC suggestion tip stored by the scan on stdout
and in `dryrun.txt`; the stage question
shows those numbers and asks whether to accept the defaults, accept growth
(`--accept-growth`), skip the items that would grow (`--skip-growth-risk`), or
skip the convert stage (`skip convert --reason ...`). `space_forecast` and
`space_plan.py` use the forecast (resolving `codec@profile` entries in mixed
plans) for the output estimate (range, rejection risk and tip; old plans
without it keep the source-size fallback).
Hybrid CPU/GPU (#598): `scan`/`rescan convert --hwaccel hybrid` records the
mode in the plan settings (forecast line states the GPU size/quality trade-off,
NVENC median 2.4x vs CPU ~2.0x); `dry-run/apply convert --hwaccel hybrid
[--gpu-jobs N] [--hybrid-route large]` forwards the flags to media-convert's
apply (`--gpu-jobs`/`--hybrid-route` are apply-only: refused on scan with exit
2; recorded in `dry_run_opts`, reused on apply). CPU `--jobs` and GPU
`--gpu-jobs` workers pull from one shared queue/journal/lock; `--hybrid-route
large` sends >= 1080p/100 MiB items to GPU, small ones to CPU; each item keeps
the same quality gates and CPU fallback, journal records its backend, resume and
undo are the same as single-backend, and without a usable GPU the run is
CPU-only. The stage question offers hybrid and states that trade-off.
Apply defaults are the recorded ones (replace, AAC, keep interlace, warn);
backup goes to `media-convert-backup/` next to `DEST`. Space estimate:
planned bytes + 2x the largest item + 1 GiB margin. A completed apply with
some items done and others rejected is `applied` when the only rejections are
the growth guard, else `applied-with-refusals` (exit 3), with journal counts
recorded; `failed` is reserved for runs that did not finish. Partial journals
are always undo targets, even when the status is `failed`; if organize was
already undone, convert undo uses the hash-bound recovery map to restore the
original to its pre-organize path. Explicit budgeted batches:
`dry-run/apply convert --max-new-bytes SIZE` selects the next subset of items
(own dry-run/token per batch; never automatic, not in the passthrough
allowlist). `release --what convert-backup` has its own dry-run/confirm token
and delegates to media-convert's `--release-backup` (journaled `done` items,
target + backup SHA-256 still matching; only quality/parity/structure warnings
block, `size_grew` is information; `--include-warned` overrides) and runs only
after the conversion was accepted. `release --what duplicates` delegates to
media-dedup's `--release-quarantine` with a keeper map made from the organize
and convert journals (keeper moved/renamed; converted keeper checked by source
and target hashes; refused when the keeper changed, is gone or its original
backup was released). Both print real MiB/GiB (`_size_str`) and explain the
risk when sensitive is applied (counts only, #519). After a release, undo skips
those known-final items (`1 item was released and stays converted`, not counted
as reverted) and still undoes every earlier stage; sidecars renamed with the
target go back to the library and organize moves a released converted file back
to its original folder with the target extension (`<orig>.mp4`, never MP4 bytes
under `.mov`; listed if occupied). `report --shareable` carries `released`
counts/bytes per stage and overall for permanent-release audits (#553).

## Invariants (each one is covered by the plugin test suite, not installed with the skill)

- I1 sources are byte-identical (SHA-256 manifest) after every stage and
  after full undo (copy mode).
- I2 Live still + motion end in DEST with the same name stem; convert still
  classifies the motion part `never`; sensitive still excludes the unit.
- I3 nothing under `_duplicados/`, `_social_stamp/`, `_sensivel/`, `_quarentena/`,
  `media-convert-backup/`, `media-repair-backup/` is scanned by a later stage.
- I4 a `.nsfw` unit keeps the marker on every member through organize re-runs,
  and a `.nsfw` rename converted after sensitive keeps the marker in the
  converted output name and backup original (#667).
- I5 state files carry `stage_order: sensitive-before-convert`; older state files
  (`convert-before-sensitive`, #519) are refused with a clear message, never reordered.
- Storage move (#525): `--work-mode move` aliases in-place; init and each scan
  print per-volume free/peak/end forecast; report has `space_used` counts/bytes
  for `_duplicados/`, convert backup and working area with how to free each.

## Sibling discovery and versions

First hit wins: `--skills-dir` / `MEDIA_SKILLS_DIR`, side by side with this
skill, the Claude Code plugin layout (marketplace cache: one folder per
plugin, each versioned - verified #252, newest version first), then the
repo checkout. Minimum versions: repair 1.0.0,
dedup 1.0.0, organize 1.0.0, sensitive 1.0.0, convert 1.0.0. Plan checks:
dedup schema 2 + manifest/groups (plus the social sub-step plan version 1 +
files when it ran); organize schema 1 + tool media-organize;
sensitive schema 1 + tool media-sensitive; convert version 1 + tool_versions.
Capabilities are probed from script text / file presence (`--min-age`,
`--include-sensitive`, `.nsfw`, S09 `exclusion.py` (sibling skill media-sensitive), N4b rule), never guessed.
`scan`, `dry-run`, `rescan`, `apply` and `undo` accept `--quiet`: stderr
progress is silenced (children inherit `MEDIA_QUIET`) while tokens and
dry-run text are unaffected.
