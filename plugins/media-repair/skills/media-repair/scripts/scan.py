#!/usr/bin/env python3
"""Batch triage of a media folder with scripts/diagnose.py (read-only).

Usage:
    python3 -I scan.py ROOT... --out DIR [--jobs N] [--full | --fast] [--apple]
                     [--min-age MINUTES] [--cache FILE | --no-cache]
                     [--incremental] [--since AGE|DATE] [--state-file FILE]
                     [--include-takeout-trash]

Walks every ROOT, runs diagnose.py on every media file and stores one line per
file in <DIR>/diagnose.jsonl (path, size, mtime, sha256, verdict, findings,
decode_lines), plus <DIR>/summary.txt, <DIR>/stats.json and <DIR>/repair-list.csv (non-OK
files, local only: it contains file names; findings shows the first decoder lines).
A Google Takeout trash folder (`Takeout/Google Fotos/Lixeira` or `Google
Photos/Trash`, localized) is skipped by default and counted in the summary;
`--include-takeout-trash` scans it.

Resumable (the issue #129 bug it fixes): a previous diagnose.jsonl line whose
file identity (size, mtime, ctime, inode, device), flags (mode, apple) and
tool versions (ffmpeg/ffprobe/diagnose.py) still match is kept as-is instead
of being re-run, and the journal is always rewritten atomically (temp file +
rename), so re-running never loses lines.

Incremental journal (X-RESUME #147): every completed unit is appended to
diagnose.jsonl (flush + fsync) as its walk-order turn commits, so a kill -9
loses at most the in-flight files plus head-of-line-blocked results; a re-run
reuses every journaled line whose identity (size, mtime, ctime, inode,
device), flags (fast/full/default + apple) and tool versions still match
the current run. Parallel workers (--jobs N) commit in walk submission order
(R-PAR #165), so journal append order is deterministic for any N. Transient
ERROR lines and time-dependent SKIPPED (min-age)
lines are never reused. At the end the journal is rewritten atomically in walk order, so an
interrupted-and-resumed scan is byte-identical to a full run
(diagnose.jsonl + repair-list.csv; stats.json/summary.txt legitimately
reflect the last run's diagnosed/reused counts). Ctrl+C flushes the journal
and exits 130 with a resume hint instead of a traceback.

Incremental (issue #205): `--incremental` diagnoses only new/modified files
at full cost - everything else reuses the journal above and the shared cache,
so a growing library costs ~0 for settled files. Outputs stay complete;
the run additionally records `stats.json: incremental` {mode/since/
reused/diagnosed}, a summary line, and the state pointer in
--out/scan-state.json (or --state-file). `--since 7d|2026-11-01|1700000000`
bounds the rescan: journal hits newer than the cutoff are re-diagnosed,
older hits stay reused. New paths are always diagnosed even when their mtime
predates the pointer (Takeout extraction preserves old dates: the journal
seen-set, not the mtime, decides "new"). Full scans stay the default:
without --incremental nothing changes (no state file, byte-identical
outputs).

Cost controls, in order:
  1. cloud placeholders (macOS dataless / sparse stubs) and files younger
     than --min-age (default 10 min) are skipped BEFORE any read - reading a
     placeholder would trigger an iCloud download;
  2. --fast runs diagnose.py in two-pass mode (cheap sniff/ffprobe/header for
     all, full decode only for video/audio/suspects; verdicts unchanged);
  3. results are cached in the shared X03 cache (shared/medialib.py
     SharedCache, keyed by realpath+size+mtime_ns+ctime_ns+inode+device+tool
     versions), so an unchanged tree re-diagnoses 0 files.

Progress (including an ETA) goes to stderr, throttled to ~1 line/s, so stdout
stays quiet for scripts. workers default to 4 (--jobs 1 is the sequential
fallback). Never writes outside --out; refuses any path inside a
*.photoslibrary bundle. Python 3.9+ standard library only.
"""
import concurrent.futures as cf
import csv
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import medialib as ml  # noqa: E402

CACHE_KEY = "repair:diagnose:1"
# Audio files diagnose.py can triage (mp3/flac/ogg/wav signatures + the m4a
# MP4 container): kept out of shared medialib.MEDIA_EXT (other skills are
# photo/video only), so repair adds them here instead of dropping them silently.
AUDIO_EXT = {"mp3", "wav", "flac", "m4a", "ogg"}
PROGRESS_EVERY_S = 1.0


def parse(argv):
    roots, opt, i = [], {"jobs": 4, "min_age": 10.0, "cache": None, "no_cache": False,
                         "incremental": False, "since": None, "state_file": None,
                         "include_takeout_trash": False}, 0
    while i < len(argv):
        a = argv[i]
        if a in ("--out", "--jobs", "--min-age", "--cache", "--since", "--state-file"):
            if i + 1 >= len(argv):
                sys.exit(f"{a} needs a value")
            opt[a[2:].replace("-", "_")] = argv[i + 1]
            if a in ("--since", "--state-file"):
                opt["incremental"] = True
            i += 2
        elif a in ("--full", "--fast", "--apple", "--no-cache", "--incremental",
                   "--include-takeout-trash"):
            opt[a[2:].replace("-", "_")] = True
            i += 1
        elif a.startswith("--"):
            sys.exit(f"unknown option: {a}\n{__doc__}")
        else:
            roots.append(a)
            i += 1
    return roots, opt


def _env_int(name):
    try:
        return int(os.environ.get(name, "") or -1)
    except ValueError:
        return -1


def _env_float(name):
    """Optional per-unit sleep in seconds (None when unset/invalid/non-positive)."""
    try:
        val = float(os.environ.get(name, "") or 0)
    except ValueError:
        return None
    return val if val > 0 else None


# CTRL-C-POOLS #239: daemon pool factory - Ctrl+C must not wait for queued
# futures. Threads are daemon from birth (created + started by us), so the
# interpreter can exit promptly after the handler kills the diagnose.py
# children and flushes the journal, on every OS (macOS/Linux/Windows - no
# signals, no setsid, no non-portable calls). The pool reimplements the two
# ThreadPoolExecutor pieces scan.py needs (submit + shutdown with
# cancel_futures, as_completed-compatible Future objects); worker count,
# commit order and journal semantics are unchanged.
class _DaemonPool:
    def __init__(self, max_workers, name="pool"):
        import queue
        self._q = queue.Queue()
        self._threads = []
        self._shutdown = False
        for i in range(max_workers):
            t = threading.Thread(name="%s_%d" % (name, i), target=self._worker,
                                 daemon=True)
            t.start()
            self._threads.append(t)

    def _worker(self):
        while True:
            fut, fn, args, kwargs = self._q.get()
            if fut is None:
                self._q.task_done()
                return
            if fut.set_running_or_notify_cancel():
                try:
                    fut.set_result(fn(*args, **kwargs))
                except BaseException as exc:  # noqa: BLE001 - like ThreadPoolExecutor
                    fut.set_exception(exc)
                    if isinstance(exc, KeyboardInterrupt):
                        # main-thread Ctrl+C lands here too on some platforms:
                        # unwind the worker so the handler path owns the exit.
                        self._q.task_done()
                        return
            self._q.task_done()

    def submit(self, fn, *args, **kwargs):
        fut = cf.Future()
        self._q.put((fut, fn, args, kwargs))
        return fut

    def shutdown(self, wait=True, cancel_futures=False):
        if cancel_futures:
            while True:
                try:
                    fut, _fn, _a, _k = self._q.get_nowait()
                except Exception:
                    break
                fut.cancel()
                self._q.task_done()
        if wait:
            self._q.join()
            # #292: normal completion joins AND stops the workers. The old
            # code returned with daemon threads still blocked on get(), so
            # shutdown(wait=True) never ended them. Tasks are done and the
            # queue is empty here, so sentinels + join ends them promptly.
            for _ in self._threads:
                try:
                    self._q.put_nowait((None, None, (), {}))
                except Exception:
                    pass
            for t in list(self._threads):
                t.join()
            self._threads = []
        else:
            # drop one sentinel per thread without joining: workers are daemon,
            # so the interpreter exits even with sleepers still queued.
            for _ in self._threads:
                try:
                    self._q.put_nowait((None, None, (), {}))
                except Exception:
                    pass
            self._threads = []
        self._shutdown = True


def _daemon_pool(max_workers, name="pool"):
    return _DaemonPool(max_workers, name)


def _reusable(prev_rec, st, mode, apple, versions):
    """A journaled line worth reusing on resume: same content, same flags,
    same decoder.

    Identity is (size, mtime_ns, ctime_ns, inode, device): size+mtime alone
    accept a stale verdict after a same-size same-mtime swap (REPAIR-GATES
    #231 - e.g. a restored/extracted copy backdated to the old date), and a
    decoder upgrade (ffmpeg/ffprobe/diagnose.py) can change the verdict
    surface, so tool versions are part of the key - like the shared cache
    (realpath+size+mtime_ns+ctime_ns+inode+device+tool versions).

    Transient ERROR lines are always re-diagnosed (a one-off ffmpeg hiccup
    must not become a permanent verdict); time-dependent SKIPPED (min-age)
    lines are always re-classified; lines diagnosed under different flags
    (--fast/--full/--apple change the verdict surface) are re-processed.
    Lines from pre-#231 journals (no ctime/inode/tool versions recorded) are
    re-processed once, then carry the identity from then on.
    """
    return (prev_rec.get("size") == st.st_size
            and (prev_rec.get("mtime_ns") == st.st_mtime_ns
                 or (prev_rec.get("mtime_ns") is None
                     and prev_rec.get("mtime") == st.st_mtime))
            and prev_rec.get("ctime_ns") == st.st_ctime_ns
            and prev_rec.get("ino") == st.st_ino
            and prev_rec.get("dev") == st.st_dev
            and prev_rec.get("tools") == versions
            and prev_rec.get("verdict") not in ("ERROR", "SKIPPED", None)
            and prev_rec.get("mode") == mode
            and prev_rec.get("apple") == apple)


def tool_versions():
    """ffmpeg/ffprobe/diagnose versions that scope the shared-cache entries."""
    def first(cmd):
        try:
            p = subprocess.run([cmd, "-version"], capture_output=True, text=True,
                               timeout=60, stdin=subprocess.DEVNULL)
            line = (p.stdout or "").splitlines()
            return line[0].strip()[:120] if line and p.returncode == 0 else "unknown"
        except OSError:
            return "missing"

    try:
        with open(os.path.join(HERE, "diagnose.py"), "rb") as fh:
            digest = hashlib.sha256(fh.read()).hexdigest()[:16]
    except OSError:
        digest = "unknown"
    return {"ffmpeg": first("ffmpeg"), "ffprobe": first("ffprobe"), "diagnose": digest}


def is_placeholder(path):
    # shared helper (#227): macOS dataless flag, Windows Cloud Files attributes
    # (st_file_attributes) or a sparse cloud stub - one gate for every OS.
    return ml.is_placeholder(path)


def refuse_symlink_root(root):
    """Repository link policy: a symlinked/junction scan root is never followed."""
    ml.refuse_link_root(root, what="scan root")


def walk(roots, include_takeout_trash=False, trash_dirs=None, system_dirs=None):
    """Walk scan roots with the repository link policy: symlinked/junction roots
    are refused (never followed), symlinked/junction folders are pruned (shared
    walk helper also guards loops/bind aliases by directory identity), and link
    files are skipped via lstat (no islink-then-stat window). A Google Takeout
    trash folder is pruned (and recorded in `trash_dirs`) unless
    `include_takeout_trash` is true. System/recycle/snapshot folders are always
    pruned and recorded in `system_dirs` (#646)."""
    exts = ml.MEDIA_EXT | AUDIO_EXT
    for root in roots:
        root = os.path.abspath(root)
        refuse_symlink_root(root)
        if ml.is_in_photos_library(root):
            sys.exit(f"REFUSED: refusing to scan inside a Photos library: {root} "
                     "(export the originals first, see SKILL.md)")

        def skip(x, full):
            if x.startswith(".") or x.lower().endswith(".photoslibrary"):
                return True
            if ml.is_system_dir_name(x):
                if system_dirs is not None:
                    system_dirs.append({
                        "path": full, "name": x,
                        "files": ml.count_dir_files(full, exts)})
                return True
            if x in ("_declutter", "_sensivel"):
                return True
            if ml.is_takeout_trash_dir(full, root):
                if trash_dirs is not None:
                    trash_dirs.append({
                        "path": full, "name": x,
                        "files": ml.count_takeout_trash_files(full, exts)})
                return not include_takeout_trash
            return False

        for d, dirs, files in ml.walk_dirs(root, skip_dir=skip):
            for f in sorted(files):
                if f.startswith(".") or f.startswith("._"):
                    continue
                p = os.path.join(d, f)
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                if ml.link_kind(st):
                    continue
                yield p


def fmt_dur(s):
    s = max(0, int(round(s)))
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    if h:
        return f"~{h}h{m:02d}m"
    if m:
        return f"~{m}m{s:02d}s"
    return f"~{s}s"


def main():
    ml.fix_stdio()
    roots, opt = parse(sys.argv[1:])
    if not roots or not opt.get("out"):
        print(__doc__.strip())
        sys.exit(2)
    if opt.get("full") and opt.get("fast"):
        sys.exit("use either --full or --fast")
    try:
        jobs = int(opt["jobs"])
        min_age = float(opt["min_age"])
    except ValueError:
        sys.exit("--jobs takes an integer, --min-age minutes (0 disables it)")
    if jobs < 1:
        sys.exit("--jobs must be >= 1 (1 = sequential fallback)")
    if min_age < 0:
        sys.exit("--min-age must be >= 0")
    out = os.path.abspath(opt["out"])
    for r in roots:
        try:
            inside = os.path.commonpath([os.path.abspath(r), out]) == os.path.abspath(r)
        except ValueError:
            inside = False  # different drives (Windows): can never contain each other
        if inside:
            sys.exit("--out must be outside the source folders")
    ml.refuse_if_photos_library(*roots, out, what="scan root/--out")
    if opt.get("cache"):
        ml.refuse_if_photos_library(opt["cache"], what="--cache")
    for r in roots:
        refuse_symlink_root(r)
    cache_path = None if opt["no_cache"] or opt.get("cache") == "" else \
        (opt["cache"] or ml.default_cache_path())

    os.makedirs(out, exist_ok=True)
    cache = ml.SharedCache(cache_path)
    versions = tool_versions()
    min_age_s = min_age * 60
    mode = "fast" if opt.get("fast") else ("full" if opt.get("full") else "default")
    apple = bool(opt.get("apple"))
    # the verdict surface depends on the flags (fast may skip clean-still
    # decodes, apple adds AVFoundation findings): scope cache entries by
    # mode so a flag change re-processes instead of reusing stale verdicts.
    cache_key = CACHE_KEY + ":%s%s" % (mode, ":apple" if apple else "")

    # ---- incremental state (issue #205) -------------------------------------
    # The pointer never gates correctness: a journal miss is always diagnosed
    # (new paths even with old mtimes - Takeout extraction preserves old
    # dates, so the journal seen-set, not the mtime, decides "new"). --since
    # only forces re-diagnosis of journal hits newer than the cutoff; older
    # hits stay reused. Full runs skip all of this entirely.
    incr_since_ns, incr_path, incr_forced_n = None, None, 0
    if opt.get("incremental"):
        incr_path = ml.resolve_state_path(out, opt.get("state_file"))
        if opt.get("since") is not None:
            try:
                incr_since_ns = ml.parse_since(opt["since"])
            except ValueError as exc:
                sys.exit(str(exc))
        else:
            prev_state = ml.load_scan_state(incr_path, "media-repair")
            incr_since_ns = prev_state.get("since_ns") if prev_state else None
        if incr_since_ns is None:
            print("incremental: no prior state - diagnosing everything "
                  "(pointer saved for the next run)", file=sys.stderr)

    prev = {}
    jl_path = os.path.join(out, "diagnose.jsonl")
    if os.path.isfile(jl_path):
        with open(jl_path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and rec.get("path"):
                    prev[os.path.abspath(rec["path"])] = rec

    # Incremental journal (X-RESUME #147): every completed unit is appended
    # (flush + fsync) as it finishes; the file is only ever appended to
    # mid-run, so a kill -9 keeps every completed unit and a re-run resumes
    # from valid lines (torn tail lines are skipped by the loader above).
    jl_fh = open(jl_path, "a", encoding="utf-8", errors="backslashreplace")
    jlock = threading.Lock()
    running = {}  # path -> Popen, for kill-on-Ctrl+C
    # #329 review: a worker that dequeued an item can Popen AFTER the abort
    # path already iterated `running` (registration race) - it would escape
    # the kill and block in communicate(). The flag closes the race: run_one
    # checks it right after registering its child.
    abort_ev = threading.Event()

    def journal(rec):
        with jlock:
            jl_fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            jl_fh.flush()
            os.fsync(jl_fh.fileno())

    trash_dirs = []
    system_dirs = []
    media = [p for p in (os.path.abspath(p) for p in walk(
                 roots, include_takeout_trash=opt.get("include_takeout_trash", False),
                 trash_dirs=trash_dirs, system_dirs=system_dirs))
             if os.path.isfile(p)
             and os.path.splitext(p)[1].lower().lstrip(".") in ml.MEDIA_EXT | AUDIO_EXT]
    trash_info = ml.takeout_trash_info(trash_dirs, opt.get("include_takeout_trash", False))
    system_info = ml.system_dir_info(system_dirs)
    total = len(media)
    records, todo = {}, []
    skipped_ph, skipped_fresh, reused = 0, 0, 0
    hits_before = cache.hits()
    now = time.time()
    for path in media:
        try:
            st = os.stat(path)
        except OSError as exc:
            records[path] = {"path": path, "verdict": "ERROR",
                             "explanation": f"cannot stat: {exc}", "findings": []}
            continue
        base = {"path": path, "size": st.st_size, "mtime": st.st_mtime,
                "mtime_ns": st.st_mtime_ns}
        if is_placeholder(path):
            records[path] = dict(base, verdict="SKIPPED",
                                 skip="cloud placeholder not downloaded - download it first "
                                      "(reading would trigger the download)",
                                 findings=[])
            skipped_ph += 1
        elif min_age and now - st.st_mtime < min_age_s:
            records[path] = dict(base, verdict="SKIPPED",
                                 skip=f"modified less than {min_age:g} min ago (min-age) - "
                                      "still syncing/extracting? re-run later",
                                 findings=[])
            skipped_fresh += 1
        else:
            old = prev.get(path)
            if old is not None and _reusable(old, st, mode, apple, versions) and not (
                    incr_since_ns is not None and ml.changed_since(path, incr_since_ns, st)):
                records[path] = old
                reused += 1
            else:
                # stale or missing resume line: the shared cache still knows this
                # content (keyed by stat + tool versions + mode); only then re-diagnose.
                got = cache.get(path, cache_key, versions)
                if isinstance(got, dict) and got.get("verdict"):
                    got["path"] = path
                    got["mode"] = mode
                    got["apple"] = apple
                    records[path] = got
                    journal(got)
                else:
                    try:
                        ident = ml.ident_tuple(os.path.realpath(path), st)
                    except OSError:
                        ident = None
                    todo.append((path, st, ident if ident and ident[3] is not None else None))

    diag_flags = ["--json"]
    if opt.get("full"):
        diag_flags.append("--full")
    if opt.get("fast"):
        diag_flags.append("--fast")
    if opt.get("apple"):
        diag_flags.append("--apple")

    crash_after = _env_int("REPAIR_TEST_CRASH_AFTER")
    interrupt_after = _env_int("REPAIR_TEST_INTERRUPT_AFTER")
    fail_commit_after = _env_int("REPAIR_TEST_FAIL_COMMIT_AFTER")
    # CTRL-C-POOLS #239: test-only slow seam (subprocess-visible, Windows-safe).
    slow_s = _env_float("REPAIR_TEST_SLOW_S")

    def run_one(item):
        path, _st0, _id = item
        cmd = [sys.executable, "-I", os.path.join(HERE, "diagnose.py"), path] + diag_flags
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, encoding="utf-8", errors="replace")
            with jlock:
                running[path] = proc
            if abort_ev.is_set():
                try:
                    proc.kill()
                except OSError:
                    pass
            try:
                # #292: the slow seam sleeps AFTER the child starts (while it
                # runs), not before Popen. The old pre-Popen sleep kept the
                # pool busy with no diagnose.py child alive at SIGINT, so the
                # "children are killed" path was never exercised. diagnose.py
                # itself also sleeps on REPAIR_TEST_SLOW_S, so the child stays
                # alive while this worker sleeps/waits.
                if slow_s is not None:
                    time.sleep(slow_s)
                out, err = proc.communicate(timeout=7200)
                rc = proc.returncode
            finally:
                with jlock:
                    running.pop(path, None)
            data = json.loads(out) if rc == 0 and out.strip() else None
            if not isinstance(data, dict) or not data.get("verdict"):
                return path, {"path": path, "verdict": "ERROR",
                              "explanation": ("diagnose.py failed: " +
                                              (err or out or "no output")[-300:]),
                              "findings": []}
            return path, data
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
            with jlock:
                running.pop(path, None)
            return path, {"path": path, "verdict": "ERROR",
                          "explanation": "diagnose.py: timeout after 7200s",
                          "findings": []}
        except Exception as exc:  # noqa: BLE001 - one bad file must not kill the scan
            with jlock:
                running.pop(path, None)
            return path, {"path": path, "verdict": "ERROR",
                          "explanation": f"diagnose.py crashed: {exc}"[:300], "findings": []}

    done = len(records)
    t0, last = time.time(), 0.0

    def progress(force=False):
        nonlocal last
        t = time.time()
        if not force and (t - last < PROGRESS_EVERY_S and done < total):
            return
        last = t
        el = max(t - t0, 1e-6)
        rate = done / el
        eta = fmt_dur((total - done) / rate) if rate > 0 and done < total else "~0s"
        pct = 100.0 * done / total if total else 100.0
        mode = "fast" if opt.get("fast") else ("full" if opt.get("full") else "default")
        print(f"repair scan [{done}/{total}] {pct:.0f}% {rate:.1f} files/s ETA {eta} "
              f"({mode}, {jobs} jobs)", file=sys.stderr, flush=True)

    progress(force=True)
    diagnosed = 0
    completed_units = 0
    fut_to_idx = {}
    pool = None
    try:
        if todo:
            # CTRL-C-POOLS #239: the pool is created OUTSIDE the try whose
            # __exit__/shutdown would otherwise wait for every queued future.
            # Daemon workers + cancel + no-wait shutdown keep exit 130 prompt
            # (< 2 s); the diagnose.py children are killed below.
            pool = _daemon_pool(jobs, "repair-scan")
            try:
                # R-PAR #165: ordered commit. Workers run in parallel, but the
                # main thread commits (cache put + journal append + progress) in
                # walk submission order: as each future completes its result is
                # buffered, then every consecutive head-of-line result is
                # committed. Journal append order and progress are therefore
                # deterministic for any --jobs N; the final atomic rewrite stays
                # in walk order (byte-identical N=1 vs N=4).
                fut_to_idx = {pool.submit(run_one, item): idx
                              for idx, item in enumerate(todo)}
                pending = {}
                next_idx = 0
                for fut in cf.as_completed(fut_to_idx):
                    pending[fut_to_idx[fut]] = fut.result()
                    while next_idx in pending:
                        path, st0, ident0 = todo[next_idx]
                        _path, data = pending.pop(next_idx)
                        next_idx += 1
                        if data.get("verdict") not in ("ERROR", "SKIPPED"):
                            data["path"] = path
                            data["size"], data["mtime"], data["mtime_ns"] = \
                                st0.st_size, st0.st_mtime, st0.st_mtime_ns
                            data["ctime_ns"] = st0.st_ctime_ns
                            data["ino"] = st0.st_ino
                            data["dev"] = st0.st_dev
                            data["tools"] = versions
                            data["mode"] = mode
                            data["apple"] = apple
                            try:
                                data["sha256"] = ml.sha256_cached(cache, path, None, min_age_s)
                            except OSError:
                                pass
                            if ident0 is not None:
                                cache.put_ident(path, cache_key, data, versions, ident0,
                                                min_age_s)
                            journal(data)
                            diagnosed += 1
                        else:
                            data.update(path=path, size=st0.st_size, mtime=st0.st_mtime,
                                        mtime_ns=st0.st_mtime_ns)
                        records[path] = data
                        done += 1
                        progress()
                        completed_units += 1
                        # Fail-before hooks (X-RESUME #147): crash/CTRL+C are raised
                        # here, in the main thread, AFTER the unit is recorded -
                        # a worker-side hook could fire before this thread
                        # journals the just-finished unit (lost-line race).
                        # crash_after=k dies right after the (k+1)-th unit is
                        # recorded (journal holds k+1 lines); with ordered commit
                        # the count is in walk order.
                        if crash_after >= 0 and completed_units > crash_after:
                            os._exit(137)  # noqa: PGH - simulated SIGKILL, no cleanup
                        if interrupt_after >= 0 and completed_units > interrupt_after:
                            raise KeyboardInterrupt(
                                "simulated Ctrl+C (REPAIR_TEST_INTERRUPT_AFTER)")
                        if fail_commit_after >= 0 and completed_units > fail_commit_after:
                            raise OSError(
                                "simulated commit failure "
                                "(REPAIR_TEST_FAIL_COMMIT_AFTER)")
            finally:
                # REPAIR-POOL-ERROR #329: ANY exception in the commit loop
                # (fut.result() re-raise, journal/cache OSError, Ctrl+C) must
                # cancel queued futures and shut down WITHOUT waiting; the old
                # wait=True drained every queued diagnose.py (hours) before
                # the error surfaced. Normal completion still joins
                # (wait=True) and stops the workers (#292). Cancel/kill here
                # is idempotent with the KeyboardInterrupt handler below.
                if pool is not None:
                    if sys.exc_info()[1] is not None:
                        abort_ev.set()
                        pool.shutdown(wait=False, cancel_futures=True)
                        for fut in fut_to_idx:
                            fut.cancel()
                        with jlock:
                            for proc in list(running.values()):
                                try:
                                    proc.kill()
                                except OSError:
                                    pass
                    else:
                        pool.shutdown(wait=True)
                    pool = None
        jl_fh.flush()
        os.fsync(jl_fh.fileno())
        jl_fh.close()
    except KeyboardInterrupt:
        abort_ev.set()
        if pool is not None:
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
            pool = None
        for fut in fut_to_idx:
            fut.cancel()
        with jlock:
            for proc in list(running.values()):
                try:
                    proc.kill()
                except OSError:
                    pass
        try:
            jl_fh.flush()
            os.fsync(jl_fh.fileno())
        except OSError:
            pass
        try:
            jl_fh.close()
        except OSError:
            pass
        print(f"repair scan interrupted after {done}/{total} files: journal kept at "
              f"{jl_path}; re-run the same command to resume",
              file=sys.stderr, flush=True)
        # CTRL-C-POOLS #239: threading._shutdown joins every non-daemon
        # thread at interpreter exit - workers sleeping in the slow seam
        # (or blocked in a diagnose.py pipe read) cannot be daemonized after
        # start (RuntimeError), so the only prompt exit is os._exit: the
        # pool is shut down without waiting above, the children are killed,
        # the journal is flushed.
        try:
            sys.stdout.flush()
        except (OSError, ValueError):
            pass
        try:
            sys.stderr.flush()
        except (OSError, ValueError):
            pass
        os._exit(130)
    except BaseException:
        # Non-Ctrl+C failure (e.g. a commit-loop error): the journal is
        # fsynced per committed unit, so close it cleanly and let the original
        # exception surface immediately (no os._exit, traceback preserved).
        try:
            jl_fh.flush()
            os.fsync(jl_fh.fileno())
        except (OSError, ValueError):
            pass
        try:
            jl_fh.close()
        except (OSError, ValueError):
            pass
        raise
    finally:
        if pool is not None:
            # Defensive: only reached if teardown above failed before clearing
            # pool; an in-flight exception must never wait on queued futures
            # (#329).
            try:
                if sys.exc_info()[1] is not None:
                    pool.shutdown(wait=False, cancel_futures=True)
                else:
                    pool.shutdown(wait=True)
            except Exception:  # noqa: BLE001 - teardown must not hide the error
                pass
    progress(force=True)

    cache_hits = cache.hits() - hits_before
    cache.commit()
    try:
        cache.prune([os.path.abspath(r) for r in roots])
    except Exception:  # noqa: BLE001 - pruning must never fail a scan
        pass
    cache.close()

    ordered = [records[p] for p in media if p in records]
    tmp = os.path.join(out, ".diagnose.jsonl.tmp")
    with open(tmp, "w", encoding="utf-8", errors="backslashreplace") as fh:
        for rec in ordered:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    os.replace(tmp, jl_path)

    counts: dict = {}
    for rec in ordered:
        counts[rec.get("verdict", "?")] = counts.get(rec.get("verdict", "?"), 0) + 1
    n_incompat = counts.get("INCOMPATIBLE_CODEC", 0)
    n_broken = sum(v for k, v in counts.items()
                   if k not in ("OK", "SKIPPED", "INCOMPATIBLE_CODEC"))
    n_informational = sum(1 for rec in ordered
                          if rec.get("verdict") == "OK"
                          and (rec.get("decode_benign_lines") or 0) > 0)
    classes = {"broken": n_broken, "informational": n_informational,
               "valid_but_not_playable": n_incompat}
    stats = {"roots": [os.path.abspath(r) for r in roots], "total": total,
             "diagnosed": diagnosed, "reused": reused, "cache_hits": cache_hits,
             "skipped_placeholder": skipped_ph, "skipped_fresh": skipped_fresh,
             "verdicts": counts, "classes": classes, "jobs": jobs,
             "mode": "fast" if opt.get("fast") else ("full" if opt.get("full") else "default"),
             "min_age_min": min_age,
             "elapsed_s": round(time.time() - t0, 1)}
    if trash_info["folders"]:
        stats["takeout_trash"] = trash_info
    if system_info["folders"]:
        stats["system_dirs"] = system_info
    if opt.get("incremental"):
        # Complete outputs, like a full run: only new/modified files were
        # diagnosed at full cost, the rest came from the journal/cache.
        stats["incremental"] = {"mode": "incremental", "since": opt.get("since"),
                                "since_ns": incr_since_ns,
                                "reused": reused, "diagnosed": diagnosed,
                                "state_file": incr_path}
        max_ns = incr_since_ns or 0
        for rec in records.values():
            stamp = rec.get("mtime_ns") or 0
            if stamp > max_ns:
                max_ns = stamp
        if max_ns <= 0:
            max_ns = time.time_ns()
        ml.save_scan_state(incr_path, "media-repair",
                           [os.path.abspath(r) for r in roots], max_ns,
                           {"reused": reused, "diagnosed": diagnosed})
    with open(os.path.join(out, "stats.json"), "w", encoding="utf-8",
              errors="backslashreplace") as fh:
        json.dump(stats, fh, indent=2, ensure_ascii=False)
    with open(os.path.join(out, "summary.txt"), "w", encoding="utf-8",
              errors="backslashreplace") as fh:
        fh.write(f"repair scan of {total} media file(s) in {fmt_dur(time.time() - t0).lstrip('~')} "
                 f"({stats['mode']}, {jobs} jobs)\n")
        for v in sorted(counts):
            fh.write(f"  {v:16s} {counts[v]}\n")
        fh.write(f"  {'broken (real)':16s} {n_broken}\n")
        fh.write(f"  {'informational':16s} {n_informational}\n")
        fh.write(f"  {'valid (codec)':16s} {n_incompat}\n")
        fh.write(f"  {'diagnosed':16s} {diagnosed}\n")
        fh.write(f"  {'resumed (prev run)':16s} {reused}\n")
        fh.write(f"  {'cache hits':16s} {cache_hits}\n")
        fh.write(f"  {'skipped placeholder':16s} {skipped_ph}\n")
        fh.write(f"  {'skipped fresh':16s} {skipped_fresh}\n")
        tt_line = ml.takeout_trash_line(trash_info)
        if tt_line:
            fh.write("  " + tt_line + "\n")
        system_line = ml.system_dir_line(system_info)
        if system_line:
            fh.write("  " + system_line + "\n")
        if opt.get("incremental"):
            fh.write(f"  {'incremental':16s} {reused} reused, {diagnosed} diagnosed at full cost; "
                     f"pointer saved to {os.path.basename(incr_path or ml.SCAN_STATE_NAME)}\n")
        fh.write("repair-list.csv lists the non-OK files (local only).\n")
    with open(os.path.join(out, "repair-list.csv"), "w", encoding="utf-8",
              errors="backslashreplace", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["path", "verdict", "size", "sha256", "findings"])
        for rec in ordered:
            if rec.get("verdict") not in ("OK", "SKIPPED"):
                parts = list(rec.get("findings", []) or [])
                for line in (rec.get("decode_lines") or [])[:3]:
                    if line and not any(line in p for p in parts):
                        parts.append(line)
                w.writerow([rec.get("path"), rec.get("verdict"), rec.get("size"),
                            rec.get("sha256", ""),
                            " | ".join(parts)[:2000]])
    print(f"wrote {out} ({total} files: {diagnosed} diagnosed, {reused} resumed, "
          f"{cache_hits} cache hits, {skipped_ph + skipped_fresh} skipped)")


if __name__ == "__main__":
    main()
