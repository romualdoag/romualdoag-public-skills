# SECURITY-REVIEW-R02-430 — gatekeeper security review of media-sensitive and media-consolidate

Status: review complete; release **BLOCKED** by the findings below (each blocker has its own
issue: #434, #435, #436, #437, #438, #439; this PR only adds this report). Known open item #429
(hostname in the consolidate lock) is also still present on this base and is referenced, not
duplicated.
Date: 2026-12-19. Base: `origin/main` `bee9603`. Tier: L (security review).
Scope: `media-sensitive` and `media-consolidate` — all scripts, `SKILL.md`/references/README,
vendored `shared/` copies (`medialib.py`, `review_ui.py`, `check_prereqs.sh`), `win-setup.ps1`,
`install.sh`, tests/workflows and the #430 insumos. No user media was touched: every reproduction
below ran on synthetic files in temporary folders. No code was changed by this review.

Method: full read of the security-relevant paths (network/downloads/model origin, path guards,
`*.photoslibrary`, symlink/case/NFC handling, archive extraction, every `os.remove`/`unlink`/
`rmdir`/`rmtree`/`os.replace`, journal/undo/tokens, local servers, installers/venv, privacy of
shareable outputs); grep inventory; synthetic reproductions; full plugin suites + gates.
`plan/PITFALLS.md` P1–P18 was checked where applicable (P1 placeholders, P2 units, P3 exclusion,
P5 stale plans, P6 caches, P7 test isolation, P11 paths, P12 privacy).

## Verdict per skill

| skill | verdict | blocking findings |
|---|---|---|
| media-sensitive | **BLOCK** | SEC-R02-01 (HIGH), SEC-R02-02 (MEDIUM), SEC-R02-03 (HIGH); low hardening SEC-R02-07, SEC-R02-10 |
| media-consolidate | **BLOCK** | SEC-R02-04 (HIGH), SEC-R02-05 (MEDIUM), SEC-R02-06 (MEDIUM); low hardening SEC-R02-08, SEC-R02-09; open #429 (hostname) |

Cross-cutting components reviewed separately:

| component | verdict | notes |
|---|---|---|
| `shared/medialib.py` (md5 `044c3ee1…`, identical in both skills; `sync_shared --check` passes) | **APPROVE** | SEC-CORE-01 fix present (direct argv batches, no POSIX `-@` argfile; Windows vetting); photos helper (`photos_library_hit`/`refuse_if_photos_library`) realpath-aware; `link_kind`/`refuse_link_root`/`walk_dirs` policy exists; `SharedCache` WAL/perms/P6 keys unchanged. Findings are consumers bypassing these helpers. |
| `shared/check_prereqs.sh` (md5 `3470e051…`, identical in both skills) | **APPROVE** | Same script approved in #377: never installs without `--install --yes`/confirmation; `--all` for sensitive only creates the skill venv and pip-installs numpy+onnxruntime==per-Python-pin (3.9:1.19.2 / 3.10:1.23.2 / 3.11–3.14:1.32.0), never downloads models; probes read-only. |
| `review_ui.py` (md5 `79a79af6…`, sensitive copy identical to the shared copy approved in #377) | **APPROVE** | Same loopback Host+CSRF+index-only `/media` implementation as the core review. |
| `review_app.py` (sensitive only) | **APPROVE** | Binds `127.0.0.1` only (`:60`, `:609`); Host guard on `/`, `/api/*`, `/media` and every POST (`:640-646`, `:661-665`, `:711-712`); per-process `secrets.token_hex(16)` (`:65`, `:648-659`, compare_digest); JSON content-type guard; `/media` only by integer index into review.csv (`:675-704`); HTML uses `textContent`/DOM methods, no CDN/external URLs; no upload/telemetry. |
| `win-setup.ps1` (sensitive) | **APPROVE (script)**; docs/supply-chain note SEC-R02-10 | `-VerifyOnly` never installs/downloads; `-WithModels` runs `fetch_models.py --yes` after licence/size disclosure and is documented as consent; `-Gpu DirectML/CUDA` is explicit consent, no admin required, pip pins onnxruntime-directml/gpu, winget only inside `-Gpu CUDA`; no `Invoke-Expression`/user-built command strings. `numpy`/`tzdata` are unpinned on pip (`:305`). |
| `install.sh` | **APPROVE** | Copies/symlinks repo skills only; validates `--agent`/`--skill`/`--dir`; `--dry-run` writes nothing; `--uninstall`/`--force` move old copy to a backup (no delete, no download, no exec). |

---

## Blocking findings

### SEC-R02-01 — `HIGH` — media-sensitive `apply.py` compares reference/destination paths with lexical `is_under`, so a symlink/case alias moves/renames files inside a `--reference` folder

Files: `plugins/media-sensitive/skills/media-sensitive/scripts/apply.py:80-82` (`is_under` uses
`os.path.abspath` + `startswith`; no realpath/NFC/casefold), used at `:375-377` (`preflight`
reference protection), `:642-643` (`--dest` inside a reference folder) and `:407` (`purge`
quarantine root). The shared helper `medialib.path_inside`/`norm_path_key` (realpath + NFC +
casefold, `medialib.py:106-137`) already exists.

Reproduced on synthetic temp: media-sensitive plan (schema 1) with `b.jpg` in a normal `src/`,
`--reference` pointing at the real `ref/`, and `--dest` a symlink `destlink -> ref/`.
`apply.py plan.json --disposition move --dest destlink --reference ref --apply` exited 0 and moved
the file into `ref/_sensivel/2020/b.jpg` — the folder marked "never touched" was modified. The
inverse alias also fails open: a `--reference` passed via symlink/case variant does not match the
plan's realpath paths, and macOS case/NFC variants bypass `is_under` (P11). Consequences: a
protected reference folder can receive moved/renamed files; the `--dest inside reference` refusal
is bypassed by aliases. Fix: use `ml.path_inside`/`ml.norm_path_key` for file↔reference, dest↔
reference and purge-root checks, keeping `refuse_if_photos_library`; add fail-before tests with
symlinked dest/reference and case variation. Issue: **#434**.

### SEC-R02-02 — `MEDIUM` — media-sensitive `scan.py` accepts `--out`/`--cache`/`--state-file` inside `*.photoslibrary` and follows a file symlink into a bundle

Files: `plugins/media-sensitive/skills/media-sensitive/scripts/scan.py:1321-1329` (`--out` is only
checked against scanned roots via `_inside(r, out)`; no `ml.photos_library_hit(out)`), `:1236` +
`:1405` (`--cache` passed straight to `SharedCache`, creating sqlite/WAL at the given path),
`:1537-1541` (`--state-file` only checked outside roots), `:328-342` (`walk()` uses plain
`os.walk` and yields symlink files; it does not adopt the shared `ml.walk_dirs`/`link_kind`
policy, so a file symlink is opened/hashed/decoded). `--export-review` is correctly guarded
(`:1344`); roots are realpath-resolved and photos-guarded (`:1315-1320`).

Reproduced on synthetic temp: (a) `scan.py root --out X.photoslibrary/out --min-age 0 --mock … --cache ""`
exited 0 and wrote `plan.json` (and thumbs) inside the bundle; (b) `--cache X.photoslibrary/shared.sqlite3`
created the sqlite inside the bundle; (c) `--state-file X.photoslibrary/state.json` created the
pointer inside the bundle; (d) a symlink `root/alias.jpg -> Y.photoslibrary/originals/inside.jpg`
was read, hashed with the bundle file's SHA-256, classified and given a thumbnail (unit in
`plan.json`) — no refusal. This violates golden rule "refuse `*.photoslibrary` before touching"
and the shared symlink policy closed for the core in #415. Fix: call `ml.refuse_if_photos_library`
on out/cache/state-file (and the apply journal/plan if the guard is meant to be absolute) before
any read/write; adopt the shared link policy in `walk` (prune link directories/junctions, skip
lstat link files) so a symlink into a bundle is never read; add fail-before tests. Issue: **#435**.

### SEC-R02-03 — `HIGH` — `fetch_models.py` writes to a predictable `<dest>.part` and follows a pre-planted symlink, overwriting an arbitrary file

Files: `plugins/media-sensitive/skills/media-sensitive/scripts/fetch_models.py:102` (`part = dest +
".part"`), `:107` (`open(part, "wb")` — no `O_EXCL`/`mkstemp`, follows symlink), `:118`
(`os.replace(part, dest)`), `:120-121` (`os.remove(part)` on failure). The pinned sha/size checks
happen after the bytes were already written through the symlink.

Reproduced on synthetic temp: with `<dest>.part` symlinked to a victim file (`SECRET-VICTIM`) and
`fm.download("file://" + srcmodel, dest, sha256, size)` of synthetic content, the victim was
overwritten with the downloaded bytes and `dest` became a symlink, with no exception. Any
user-writable file is overwritable if the model cache (`$XDG_CACHE_HOME/media-sensitive/models`,
`--models-dir` or a shared/synced cache) has a pre-planted `.part` symlink — same vector class
as SEC-CORE-02. Fix: create the temp exclusively with a unique name in the destination folder
(`os.open(..., O_CREAT|O_EXCL|O_WRONLY)` or `mkstemp`), refuse `lexists`/symlink part, verify
size+hash before `os.replace`, remove only the temp we created; also abort streaming when
`total > size` (the pinned size is known). Add fail-before test with planted `.part` symlink and a
normal `file://` download control. Issue: **#436**.

### SEC-R02-04 — `HIGH` — media-consolidate photos guard is lexical (`photos_hit`), `init` writes inside `*.photoslibrary` via STATE, and symlink aliases bypass source/dest/work/reference guards

Files: `plugins/media-consolidate/skills/media-consolidate/scripts/consolidate.py:361-367`
(`photos_hit` only `os.path.abspath` + split; no realpath, unlike shared
`medialib.photos_library_hit`), used at `:2675` (sources), `:2701` (work/dest), `:2705`
(references) and `:1120` (intake walk); `cmd_init` creates `state_dir`/`log` and acquires the
lock at `:2654-2656` **before** any Photos guard, and `state_dir` is never checked. The shared
`walk_files`/`media_files` also use plain `os.walk` (no shared link-root policy).

Reproduced on synthetic temp with a `Z.photoslibrary` bundle: (a) `--dest destlink` with
`destlink -> Z.photoslibrary` -> `init` exited 0 (`dest_existed=True` came from listing the
bundle); (b) `--source srcalias -> Z.photoslibrary/originals` -> `init` exited 0; (c) `--work` and
`--reference` symlink aliases into the bundle -> `init` exited 0; (d) `--state <bundle>/state
--work <outside> --work-mode copy` -> `init` exited 0 and wrote `consolidate.json` + `log/` inside
the bundle; (e) even when the default `state/work` caused the intended refusal (exit 2), the
`state/log` directories had already been created inside the bundle before the refusal (lock
written/removed). Consequences: violates golden rule 6 and the non-negotiable "never touch
`*.photoslibrary`"; with source/dest/work/reference aliases the later stages (repair/dedup/
organize/sensitive) read or write inside the bundle (organize `--mode move` targets DEST). Fix:
replace `photos_hit` with `medialib.photos_library_hit` everywhere (source/dest/work/reference/
state and intake/walk), check STATE before `os.makedirs`/`acquire_lock` so a refusal leaves no
residue, reject symlink/case/NFC aliases via `ml.path_inside`/`norm_path_key`, and adopt
`ml.walk_dirs`/link policy for intake/repair/walk_files; add fail-before tests for literal bundle
paths, symlink aliases and `--state` inside a bundle. Issue: **#437**.

### SEC-R02-05 — `MEDIUM` — media-consolidate `init` containment checks (source/work/dest/state) are lexical and accept `--dest` inside a source via symlink

Files: `plugins/media-consolidate/skills/media-consolidate/scripts/consolidate.py:2691-2718`
(`p == s["path"] or p.startswith(...)` and overlap `cp == ap / startswith` on `os.path.abspath`
strings; no realpath/NFC/casefold). This backs the invariant "WORK, STATE and DEST must not be
inside a source or each other" and the copy-mode promise that sources are never touched again.

Reproduced on synthetic temp: source `src/` with `sub/`, `--dest destlink` where `destlink ->
src/sub`; `init --source src --dest destlink …` exited 0 and saved `dest=/tmp/.../destlink`, even
though the destination resolves inside the source. The later organize stage moves/copies files
into DEST (inside source), breaking the source-read-only/I1 guarantee. Case/NFC variants and
work/state aliases behave the same. Fix: use `ml.path_inside`/`ml.norm_path_key` for every
containment pair in `init` and store/compare canonical paths; add fail-before tests for symlinked
dest/work inside source and case/NFC variants (skipUnless when appropriate). Issue: **#438**.

### SEC-R02-06 — `MEDIUM` — media-consolidate `report --shareable` leaks free-form `skip_reason` (P12: shareable outputs must be counts only)

Files: `plugins/media-consolidate/skills/media-consolidate/scripts/consolidate.py:3174-3187`
(`stage_counts_for_report` adds `out["skip_reason"] = rec["skip"].get("reason")`, free text from
`consolidate.py skip --reason TEXT`), printed verbatim by `cmd_report` for `--shareable`
(`:3190-3198`). `SKILL.md:173-174` states "Shareable outputs carry counts only, never file
names." The T10 test (`tests/run_tests.py::test_privacy_shareable`) only checks fixture names with
an empty reason, so it misses this.

Reproduced with a minimal synthetic state whose `repair.skip.reason` was
`"user asked to skip PRIVATE-FILE-NAME.jpg folder"`: `consolidate.py report --state <state>
--shareable` exited 0 and printed `PRIVATE-FILE-NAME.jpg` in the shareable JSON. An agent or user
can include paths/folder names in a reason, and the output advertised as safe to share leaks them
(P12). Fix: build the shareable report from an allowlist of counts/status fields (reuse the
`shareable_summary` pattern; drop `skip_reason` or replace with a skip count/boolean), add a
fail-before test with a filename pointer in the reason, keep the full reason only in the
non-shareable report/status. Issue: **#439**.

---

## Lower-severity findings / hardening (recommended, not the primary release blockers)

### SEC-R02-07 — `LOW` — media-sensitive `undo.py` deletes a fixed-suffix temp path without ownership proof

File: `plugins/media-sensitive/skills/media-sensitive/scripts/undo.py:81-84` (`_pending_state`
returns `clean-tmp` when `<dst>.media-sensitive-tmp` exists) and `:108-113` (removes it when the
source exists). `apply.py` itself creates the temp exclusively (`:220`, `open(..., "xb")`), so
the overwrite vector is closed, but the undo cleanup still trusts the fixed suffix: a pre-existing
user file/symlink named `<dst>.media-sensitive-tmp` is deleted by an interrupted-apply resolution.
Reproduced on synthetic temp: journal pending record (source intact, dst missing) + a user file
`<dst>.media-sensitive-tmp` -> `undo.py` exited 0 and the user file was gone. Fix: use unique
tokenized temp names recorded in the journal (as fixed for the core in SEC-CORE-08) and sweep
only journal-owned temps; preserve/refuse unknown fixed-suffix matches. Low hardening (not a
release blocker compared to the HIGH/MEDIUM above).

### SEC-R02-08 — `LOW` — media-consolidate intake temp is predictable/non-exclusive and its cleanup deletes every `*.consolidate-part` under WORK

Files: `plugins/media-consolidate/skills/media-consolidate/scripts/consolidate.py:1177-1193`
(`copy_verified`: `part = dst + ".consolidate-part"`, `open(part, "wb")` follows symlink, same
pattern at `extract_member` `:1195-1215`) and `:1589-1596` (`do_apply_intake` walks WORK and
`os.remove`s every filename ending `.consolidate-part` with no ownership/SHA proof). Reproduced on
synthetic temp: a pre-existing user file `work/<label>/user.consolidate-part` was deleted during
`apply intake` (the pre-apply sweep also neutralizes a simple pre-planted symlink, leaving a
TOCTOU window). Fix: unique tokenized temp names + exclusive create + fsync, and sweep only
journaled/owned temps or refuse unknown matches; add a test that a user-lookalike file survives.

### SEC-R02-09 — `LOW` — media-consolidate `doctor` reports `required_ok=true` with zero tools when bash is missing, and the native-Windows docs/golden rule still require bash

Files: `plugins/media-consolidate/skills/media-consolidate/scripts/consolidate.py:2824-2833`
(catches missing bash and records a note in `by_skill`), `:2864-2865` (`required_ok = all(...)` over
empty `merged_tools` -> `True`, exit success). Reproduced by invoking `cmd_doctor` with a
nonexistent `BASH`: JSON came back `required_ok: true`, `tools: []`, `by_skill` only holding the
"doctor could not run" note. `SKILL.md:5` documents WSL/combined-doctor needs bash, but golden
rule 7 (`SKILL.md:51,63`) still says to run `bash scripts/check_prereqs.sh --json` before asking
for paths, and there is no consolidate native-Windows quickstart (README table says WSL). No
silent install bypass was found (`--install --yes` still required; siblings then fail clearly
when tools are missing), but an agent could misread `required_ok=true` as "verified". Fix: mark
`required_ok=false` / add `doctor_ran=false` when no doctor ran, or exit nonzero, and document
the native-Windows verification steps in SKILL/references (mirroring sensitive's quickstart and
the core SEC-CORE-09 doc fix).

### SEC-R02-10 — `LOW` — media-sensitive native-Windows setup docs omit the "ask before running `win-setup.ps1`" gate, and `win-setup.ps1` installs unpinned `numpy`/`tzdata`

Files: `plugins/media-sensitive/skills/media-sensitive/SKILL.md:53-57` (says a `win-setup.ps1`
run installs the pins and `-WithModels` is the model consent; no explicit "ask the user before a
non-`-VerifyOnly` run"), `references/quickstart-windows.md:16-33` (and the plugin-root
`QUICKSTART-WINDOWS.md`) list `powershell -ExecutionPolicy Bypass -File .\win-setup.ps1`
directly; `win-setup.ps1:303-305` runs `pip install "numpy" "onnxruntime==$pin" "tzdata"` —
only onnxruntime is pinned (the #430 insumo says "pins numpy/onnxruntime/tzdata"). The script
itself is fail-closed and `-VerifyOnly` is read-only, but this is the same doc-consent gap
SEC-CORE-09 fixed for the core: the agent should require an explicit yes before the provisioning
run (and use `-VerifyOnly` for checks); pin numpy/tzdata or document the pip trust boundary.
Related hardening: `fetch_models.py:108-111` streams without an upper bound until the final size
check (folded into SEC-R02-03's fix).

### SEC-R02-11 — `LOW` (tracked in #429, not duplicated) — consolidate lock still writes/prints the machine hostname

File: `plugins/media-consolidate/skills/media-consolidate/scripts/consolidate.py:284`
(`"host": socket.gethostname()` written to `STATE/consolidate.lock` via `atomic_write_json`) and
`:292-293` (prints `old.get("host")` in the lock-conflict stderr). The #430 DoD residue item "lock
sem hostname" is **not yet satisfied on bee9603**; this is already the subject of open issue
**#429** (tier S, lane:consolidate), so no duplicate SEC-R02 issue was opened. `status
--shareable`/`report --shareable` do not include the lock/host; the leak is the STATE lock file
and stderr. Close #429 before the #378 release gate.

### Reviewed and accepted (no finding)

- `review_app.py` and `review_ui.py`: loopback-only bind, Host/port guard, per-run token with
  `secrets.compare_digest`, JSON content-type guard, `/media` integer-index only, no external
  resources, HTML escaping/textContent — same approved design as #377 (`review_ui.py` md5 matches
  the approved shared copy).
- `fetch_models.py` network policy: only `https`/`file` schemes allowed (`:40`, `:98-100`);
  `file://` is documented for offline tests; manifest URLs pin Hugging Face commit revisions and
  SHA-256/size (`models.json`); `--offline`/`--verify` never touch the network; unpinned entries
  require explicit `--allow-unpinned`; `planned` entries (640m/CLIP/LAION) have no URL / are
  refused; licences (NudeNet AGPL-3.0/unclear upstream, ViT Apache-2.0) are printed before
  download; no upload/telemetry. Only the temp-file vector (SEC-R02-03) and the streaming cap
  note remain. No weights are tracked in the repo (git tree has no `.onnx`/`.pt`/`.safetensors`).
- `fetch_models.py` `--models-dir` inside a `*.photoslibrary` has no photos guard; low hardening
  opportunity alongside SEC-R02-02/SEC-R02-04 (not separately reproduced).
- `merge_tie_break.py --delete-export`: `.tie-break-export` marker required, `frames/` symlink
  refused, only tool-named `frames/<16hex>_<n>.jpg` files removed, others preserved, suggestions
  written atomically before queue/sources deletion; verdict/queue validation refuses unknown ids,
  duplicate ids, bad confidence, empty model. Hardening note: `tmp_out = out_path + ".tmp"`
  (`merge_tie_break.py:174-181`) and the export writes in `scan.py:823-879` use plain `open(..., "w")`
  in the user-chosen private export directory (a pre-planted symlink there could be followed);
  export is private/new, so not classified as a blocker.
- `consolidate.py` zip/tar slip guard (`safe_member_path` `:963-971`, members `:1075-1110`),
  extraction by `extractfile`/`zf.open` (no `extractall`), verify+rename discipline; `tests` use
  synthetic fixtures only (P7 isolation verified in suites; no writes to real cache/home).
- `consolidate.py` `run_sibling` uses `subprocess.Popen(argv)` with argv lists (never
  `shell=True`; grep empty for `shell=True`/`os.system`/`os.popen`/`eval`/`exec` in both skills'
  scripts); allowlist/denylist refuses `--purge-quarantine`/`--yes`/`--confirm`/`--no-backup`/
  `--force`/`--purge`/`--delete` before forwarding; no network (only `socket.gethostname` for
  the lock, #429).
- Sensitive Live Photo/HEIC exclusion (S09) still runs first (extension, ftyp header, exiftool
  type, ContentIdentifier/whole stem unit); unreadable/fresh/placeholder units fail closed;
  no analysis of excluded media; tests cover it.
- Sensitive `apply`/`undo` write-ahead journal, SHA-256 preflight/rollback, purge double
  confirmation token + SHA check, plan stale refusal; `move_file` uses exclusive temp create
  (`apply.py:218-236`), so the ordinary temp overwrite vector is closed (fix reference check per
  SEC-R02-01; temp cleanup low SEC-R02-07).

---

## Per-skill checklist

### media-sensitive

- Network: only `fetch_models.py` (`urllib.request`, `:35-36`, `:105-107`) among scripts; URLs
  commit-pinned, schemes `https`/`file`, SHA-256+size verified, `--offline`/`--verify`,
  `--allow-unpinned` explicit; `scan.py`/`classify.py`/`apply.py`/`undo.py`/`frames.py`/
  `merge_tie_break.py` do not open network connections. `review_app.py`/`review_ui.py` bind
  loopback only. `win-setup.ps1` installs pip/winget only under explicit flags; model fetch goes
  through `fetch_models.py --yes` under `-WithModels`.
- Models/licence: NudeNet 320n (AGPL-3.0, inconsistent upstream metadata) and AdamCodd ViT int8
  (Apache-2.0) pinned in `models.json`, loaded locally by onnxruntime, never uploaded; 640m/CLIP/
  LAION planned/not downloadable; disclosure in `privacy.md:21-29`, `models.json`, SKILL step 2,
  and printed before download; weights never in repo/cache only; phase hashes checked on every
  load (`classify.py:339-344`). Finding only cache temp (SEC-R02-03).
- Subprocess/argv: all `subprocess.run` calls use argv lists (`frames.py:38,131,307`,
  `quant_drift.py:41`, shared `medialib.exiftool_json`); no shell/eval; `ffmpeg` args use
  `-nostdin`/`-y` with fixed filters; paths passed as argv (`exiftool` fix SEC-CORE-01 present).
- Paths: roots realpath + shared photos guard (`scan.py:1315-1320`), `--export-review` guarded
  (`:1338-1350`), `--out` outside roots (`:1327-1329`), `--state-file` realpath outside roots
  (`:1537-1541`); apply/undo use shared `refuse_if_photos_library` on src/dst/journal paths;
  findings: lexical reference check (SEC-R02-01), scan out/cache/state + symlink walk
  (SEC-R02-02). NFC/casefold: stem grouping uses NFC+casefold (`scan.py:375-417`), apply targets
  casefold collision check (`:692`), but `is_under` is not canonical (SEC-R02-01).
- Deletions: reviewed all 51 grep hits. `scan.py` removes only own temp frames/thumb jpgs inside
  `--out`/mkdtemp work (`:567-571,576-580,646,677,814-820,858,1026,1358`) and `rmtree` only its
  own `thumbs`/mkdtemp work (`:1611,1659,1718`); `apply.py` removes only verified temp/dst rollback
  and quarantined files after `--yes --confirm TOKEN` + SHA (`:214-244,397-448`); `undo.py`
  removes verified pending/output paths and fixed-suffix temp (SEC-R02-07); `merge_tie_break.py`
  removes only exported frames/`review_queue`/`review_sources` after marker/validation
  (`:154-213`); `fetch_models.py` removes only its `.part` on error (SEC-R02-03). No media file
  is deleted during scan/apply; purge only journal-recorded quarantine files still SHA-identical.
- Journal/undo/WAL: apply WAL pending intentions fsync before move, compact atomic temp+replace
  (`apply.py:525-602`), undo resolves pending by SHA (`undo.py:50-114`), rollback per unit;
  plan stale/live journal/excluded refusals verified. Review UI label append fsync + tail repair
  (`review_app.py:224-270,338-421`); no security finding.
- Server: `review_app.py` approved above; `review_ui.py` identical to shared approved copy.
- Installers/venv/native Windows: shared `check_prereqs.sh` approved; pins 3.9:1.19.2 /
  3.10:1.23.2 / 3.11–3.14:1.32.0; `--install --yes` confirmation; venv under user cache; scan
  re-exec validates `MEDIA_SENSITIVE_PYTHON` and uses the skill venv
  (`scan.py:1182-1218`); `win-setup.ps1` no admin, `-VerifyOnly` read-only, explicit `-WithModels`
  / `-Gpu`; docs ask-first gap + unpinned numpy/tzdata (SEC-R02-10).
- Privacy outputs: `summary.txt` counts only; `plan.json`/`report.csv`/`review.csv` paths marked
  private (`privacy.md:10-12`), `report.html` lists paths with warning banner
  (`scan.py:1151-1152`) and blurred thumbs by default (`--no-blur` warns `:1397-1398`); tie-break
  queue has only ids/frame images/instants, paths kept in local `review_sources.json`, export
  consent required (`SKILL.md:165-182`, `scan.py:790-880`); age mention blocked in shareable
  outputs (`scan.py:1047-1055`); no P12 leak found in sensitive outputs.

### media-consolidate

- Network: none in scripts (`urllib`/`requests`/socket connections absent; only
  `socket.gethostname` in the lock `:284`, #429). `space_plan.py` is read-only stdlib.
- Subprocess/argv/sibling discovery: `run_sibling` uses `subprocess.Popen(argv)` with argv lists
  (`:717-778`), `tool_versions` argv (`:412`), `cmd_doctor` runs `[BASH, doctor, "--json"]`
  (`:2827`); no `shell=True`/`os.system`/`eval`; `candidate_skill_dirs`/`find_skill` validate
  SKILL frontmatter, required scripts, min versions; stage options checked against
  allowlist/denylist (`check_stage_opts :1944-1966`, `split_opts :1998-2019`); dry-run/apply
  tokens bind live plan+dryrun bytes (`:2536-2561`) and undo token binds journal SHAs
  (`:3312-3484`).
- Paths: `photos_hit` is lexical -> SEC-R02-04; containment checks lexical -> SEC-R02-05;
  `safe_member_path` zip/tar slip guard reviewed and okay (`:963-971`); `source_kind`/folder
  walk uses `os.walk` without shared link policy (folded into #437); `--out`/plan dirs are
  inside STATE (created by tool); `walk_files` stats files without following symlink files
  (`:327-352`) but follows symlink root/folders (alias issue #437/#438).
- Deletions: `release_lock` removes only `consolidate.lock` when pid matches (`:303-311`);
  intake copy/extract temp cleanup deletes every `*.consolidate-part` under WORK without
  ownership proof (SEC-R02-08); `do_scan_social` `shutil.rmtree(social_subdir(state))` only own
  STATE path on opt-out (`:2280`); `atomic_write_json`/journal/repair temps are inside STATE
  (`:201-208`, `:1290-1318`, `:1882`); no media deletion; report says "nothing was deleted by
  media-consolidate" and purge is denylisted (`DENYLIST :134+`). Every removal except the
  `.consolidate-part` sweep and the lock is state/tool-owned; lock proves pid, temp sweep does
  not prove ownership (LOW SEC-R02-08).
- Lock/state/journal/undo: lock JSON contains pid/started/host (host #429); stale/pid liveness
  handles EPERM/Windows (`:231-301`); state atomic write; intake/repair journals append+fsync,
  resume keys include ctime/tools/mode (P6); sibling stage dry-run token binds plan bytes
  (`primary_bytes` includes social plan); apply refuses missing/denied `--confirm` and stale
  inputs (`cmd_apply :3064-3112`); global undo strictly reverse, binds journal SHA-256s
  (`:3312-3484`). Hostname remains open in #429.
- Server: none.
- Installers/doctor/native Windows: shared `check_prereqs.sh` approved; `doctor --install` needs
  `--yes` (`:2810-2812`); merged install plan; sensitive models/venv own consent; no-bash doctor
  reports `required_ok=true` with empty tools and native docs/golden-rule gap (SEC-R02-09).
  `install.sh` dry-run reviewed/approved. No silent install bypass found.
- Privacy/shareable: `summary.txt` counts only; per-stage outputs/plans contain paths (private
  STATE, documented); `status --shareable`/`shareable_summary` counts only (`:3115-3127`);
  `report --shareable` leaks `skip_reason` (SEC-R02-06); `consolidate.log` logs argv paths in
  STATE only (local); lock hostname #429; tie-break export privacy owned by sensitive. P12 fix
  required for report (issue #439).

---

## Insumos #430 verification

- **Network**: confirmed only `fetch_models.py` uses `urllib.request` in the two skills (plus
  loopback review servers); `win-setup.ps1` routes model downloads through `fetch_models.py` and
  only installs pip/winget under explicit flags; `check_prereqs.sh` contains only manual curl
  text, never executes it; `consolidate.py` has no network import/use.
- **Models/licence**: confirmed NudeNet 320n AGPL-3.0/unclear upstream disclosed and ViT
  Apache-2.0; 640m/CLIP/LAION are `planned` with no usable download (640m has no URL/hash and is
  refused even with `--allow-unpinned` because status != ready); commit-pinned URLs + SHA-256/size
  in `models.json`; execution local; no upload; no weights tracked.
- **Subprocess/paths**: `shell=True`/`os.system`/`os.popen`/`eval`/`exec` grep is empty; argv
  lists everywhere; zip/tar guards present and reviewed; BUT path guard claims in the issue do
  not hold uniformly: sensitive scan out/cache/state and symlink walk bypass photos/symlink
  policy (SEC-R02-02), apply reference `is_under` is lexical (SEC-R02-01), consolidate
  `photos_hit`/containment are lexical (SEC-R02-04/05), and STATE is written before Photos
  checks (#437).
- **Deletions**: sensitive deletion sites reviewed — purge only journal quarantine files with
  SHA and `--yes --confirm TOKEN`; apply/undo/move verify SHA and WAL; remaining temp cleanup
  uses fixed suffix (LOW SEC-R02-07). Consolidate removes lock (pid-checked) and own temps, BUT
  the `*.consolidate-part` sweep removes any matching file under WORK without ownership/SHA
  proof (LOW SEC-R02-08); `social` rmtree is STATE-owned; no media deletion. So "cada remoção
  prova dono/SHA?" is **not** fully true for the consolidated intake temp sweep.
- **Privacy/P12**: `summary.txt` counts only and `status --shareable` counts only; plan/report/
  review.csv paths marked private; report.html banner; lock hostname is still in STATE/stderr
  (#429 open, not fixed on bee9603); `report --shareable` leaks free-form `skip_reason`
  (SEC-R02-06 — the insumo "shareable só contagens" is false for `cmd_report`).
- **Install/venv**: doctor pins confirmed; `--install --yes` required; venv recipe creates skill
  venv in user cache; scan re-exec validation confirmed (`scan.py:1182-1218`, explicit bad
  `MEDIA_SENSITIVE_PYTHON` exits 3 without traceback); `win-setup.ps1` no admin and
  `-VerifyOnly` read-only; `install.sh --dry-run` works for both. Issues: native-Windows docs
  ask-first/unpinned numpy+tzdata (SEC-R02-10), consolidate no-bash doctor false success/docs
  (SEC-R02-09).
- **Tests baseline on bee9603**: sensitive `626 passed, 0 failed`; consolidate `450 checks,
  0 failures`; `check_repo.py` all checks passed; `sync_shared.py --check` in sync; evals
  `check.sh` 7 checks media-sensitive / 6 checks media-consolidate green; `test_photos_guard.py`
  (sensitive), `test_harden2.py`, `test_doctor.py`, `test_install.py` green. `claude plugin
  validate` was not run because the owner rule for this task forbids using claude for anything.
- **Windows native consolidate**: stage Python flow is wired to `sys.executable`;
  `test_win_native.py` covers no-bash doctor notes and lock/pid behavior; the combined doctor
  needs bash and SKILL line 5/README line 45 document that, but golden rule 7 still tells the
  agent to run bash before paths, there is no native quickstart, and a missing-bash doctor
  returns `required_ok=true` with zero tools (LOW SEC-R02-09). No install-consent bypass:
  `--install` still requires `--yes`, missing bash merely fails the sibling doctor without
  installing.

## Tests / gates run

- `python3 -I tests/check_repo.py` — passed.
- `python3 tools/sync_shared.py --check` — shared copies in sync.
- `python3 -I plugins/media-sensitive/tests/run_tests.py` — 626 passed, 0 failed.
- `python3 -I plugins/media-consolidate/tests/run_tests.py` — 450 checks, 0 failures.
- `python3 -I plugins/media-sensitive/tests/test_photos_guard.py` — 0 failures.
- `python3 -I plugins/media-consolidate/tests/test_harden2.py` — passed.
- `python3 -I tests/test_doctor.py`, `tests/test_install.py` — passed.
- `bash plugins/media-sensitive/evals/check.sh` (7 checks ok), `bash plugins/media-consolidate/evals/check.sh` (6 checks ok).
- `./install.sh --agent codex --skill media-sensitive --dry-run` and `--skill media-consolidate --dry-run` — OK.
- `claude plugin validate` — not run (owner rule: do not use claude in this task).
- Synthetic reproductions (temp dirs): R1 apply reference bypass; R2/R2c/R2d scan out/cache/state
  inside bundle; R2b symlink→bundle scan; R3a/c/d consolidate init bundle aliases; R3b2/R3b3 state
  writes inside bundle; R4 init dest-inside-source alias; R5 fetch_models `.part` symlink; R6
  intake `.consolidate-part` cleanup; R7 report shareable skip_reason; R8 sensitive undo
  fixed-suffix cleanup; R9 doctor no-bash false success.

## Blocker issues to open (all opened; linked to #430 / block #378)

1. **SEC-R02-01 (#434, HIGH, media-sensitive)** — `apply.py:80-82,375-377,642-643,407` lexical
   `is_under` lets aliases move/rename into `--reference`; use `ml.path_inside` + fail-before
   tests.
2. **SEC-R02-02 (#435, MEDIUM, media-sensitive)** — `scan.py` out/cache/state-file inside
   `*.photoslibrary` accepted and `walk()` follows file symlinks into a bundle; add
   `ml.refuse_if_photos_library` on those paths and adopt shared link policy.
3. **SEC-R02-03 (#436, HIGH, media-sensitive)** — `fetch_models.py:102-122` predictable `.part`
   symlink overwrite; exclusive unique temp + symlink refusal (+ streaming cap).
4. **SEC-R02-04 (#437, HIGH, media-consolidate)** — `consolidate.py:361-367,2654-2656,...`
   lexical `photos_hit`, STATE written before Photos guard, symlink aliases for
   source/dest/work/reference; use shared helper and check before any mkdir/lock.
5. **SEC-R02-05 (#438, MEDIUM, media-consolidate)** — `consolidate.py:2691-2718` lexical
   containment accepts `--dest` inside source via symlink; canonical path comparisons + tests.
6. **SEC-R02-06 (#439, MEDIUM, media-consolidate)** — `consolidate.py:3174-3198` `report
   --shareable` leaks free-form `skip_reason`; counts-only allowlist + fail-before test.
7. (Low hardening, report only, no issue) SEC-R02-07 undo fixed-suffix temp cleanup; SEC-R02-08
   consolidate `.consolidate-part` sweep/non-exclusive temp; SEC-R02-09 no-bash doctor
   `required_ok=true`/native docs; SEC-R02-10 sensitive Windows docs ask-first + unpinned
   numpy/tzdata; SEC-R02-11 hostname in lock (tracked in #429, still open on bee9603).
