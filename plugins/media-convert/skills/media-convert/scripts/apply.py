#!/usr/bin/env python3
"""Convert the files of a REVIEWED plan.json (SPEC sections 2-6). Dry-run unless --apply.

Usage:
  python3 -I apply.py PLAN_DIR|PLAN_DIR/plan.json [--apply] [--dry-run]
        [--only ID,...] [--limit N] [--backup-dir DIR] [--output replace|beside]
        [--accept-growth] [--skip-growth-risk] [--quality-sample N] [--ffmpeg PATH] [--ffprobe PATH]
        [--hwaccel off|auto|nvenc|amf|qsv|vaapi|videotoolbox]
        [--progress on|off] [--jobs N]

--jobs N: convert N items in parallel (default 1 = serial). Items run in
separate processes (each ffmpeg encode already saturates cores); the journal,
stdout and report files are still written in plan order in the parent, so
every output is identical for any N (C-PAR2 #163: the dominant risk, unordered
writes, is closed by draining the pool in submission order). The in-process
test seams (HOOKS) are honoured only with --jobs 1. --jobs stays out of the
plan settings, so resume works across N.

Per item (class remux / reencode): stale-plan refusal (size, mtime, SHA-256, tool versions,
*.photoslibrary, reference folders) -> free space -> encode to a hidden temp file in the target
folder -> metadata restore (ffmpeg flags + exiftool) -> file times -> structural checks and
metadata parity gate -> bitmap-subtitle .mks sidecars (only when planned with --extract-bitmap-subs;
copied and verified packet by packet) -> macOS AVFoundation playability gate (skipped with the reason on
Linux or without swift) -> size guard -> commit. ANY failed check removes the temp file, leaves the
original untouched and journals `rejected`. In replace mode the original is MOVED to
BACKUP/<same relative tree> (never deleted). Journal: PLAN_DIR/journal.jsonl, mapping.csv.
Exit codes: 0 ok, 1 some items rejected/refused/failed, 2 usage error or stale tool versions,
130 interrupted (Ctrl+C: progress kept in journal.jsonl, re-run with --apply to resume).
Write-ahead (#225): before any encode/mutation, one `committing` intention
record per runnable item is appended and fsync'd in plan order; the terminal
record follows in plan order. A kill/Ctrl+C mid-run leaves intentions without
terminals - untouched ones are retried, touched ones are refused until
undo.py restores them. The encoder child is bound to its parent (Windows
Job Object kill-on-close; POSIX worker watchdog kills it before exiting;
Linux serial children get PR_SET_PDEATHSIG), so a killed apply.py/worker does
not leave ffmpeg behind (#450). Covered intentions are compacted away, so
complete journals hold exactly the terminal records and are identical for any N.
Quality (C04, quality.py): full-length SSIM/PSNR (+VMAF with libvmaf) for re-encodes, decoded stream hashes for
remuxes; below threshold = applied with a WARN (D4), never silent, except that a hardware encode below the severe
quality floor is discarded and retried on the CPU (#531). --quality-sample N limits it to N 10 s segments.
Results: journal `metrics`, PLAN_DIR/quality.csv, PLAN_DIR/metrics/<id>.frames.csv.gz, the refreshed
per-item quality column in PLAN_DIR/report.html, and the end-of-run summary.
"""
import argparse
import concurrent.futures as cf
import contextlib
import hashlib
import json
import math
import os
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import convio as io_  # noqa: E402
import convlib as cl  # noqa: E402
import hwaccel as hw  # noqa: E402
import medialib as ml  # noqa: E402
import parity as par  # noqa: E402
import quality as qual  # noqa: E402
import scan as sc  # noqa: E402

GIB = 1 << 30
QT_FAMILY = {"MP4", "MOV", "M4V", "3GP", "3G2"}
# Test-only seam (X-RESUME #147): when MEDIA_CONVERT_APPLY_FAIL_AFTER=N, the
# run raises KeyboardInterrupt after N journaled items, simulating a Ctrl+C
# mid-run (the fail-before resume test).
APPLY_FAIL_AFTER_ENV = "MEDIA_CONVERT_APPLY_FAIL_AFTER"
# Test-only seams for the hardware path (#197): HOOKS entries never reach a
# subprocess apply.py run (run_apply spawns `python -I apply.py`, so in-process
# seams are invisible to the child and the child silently resolved auto on its
# own -- on macOS to a working videotoolbox). MEDIA_CONVERT_APPLY_FORCE_HW
# forces hw_backend_for() to a backend (cross-process mock-GPU path);
# MEDIA_CONVERT_APPLY_FAIL_HW=<substring> fails a hardware attempt whose
# command contains the substring (rc=1, no encode run), so the CPU fallback is
# exercised deterministically on any box (and on Windows, where no `false`
# binary exists for the old in-process trick).
APPLY_FORCE_HW_ENV = "MEDIA_CONVERT_APPLY_FORCE_HW"
APPLY_FAIL_HW_ENV = "MEDIA_CONVERT_APPLY_FAIL_HW"


def apply_fail_after():
    try:
        return max(0, int(os.environ.get(APPLY_FAIL_AFTER_ENV) or 0))
    except ValueError:
        return 0
# Test seam (tests set these in-process; never set by the CLI). after_restore(tmp_path) may damage
# the temp file to prove the gates block it; apple_playable(tmp_path) replaces the AVFoundation call.
# build_cmd(cmd) -> cmd lets a test degrade the encode (e.g. CRF 51); libvmaf (True/False) forces VMAF detection.
# hwaccel (None/bypass, "off"/CPU, or a backend name) forces the hardware choice in-process (mock GPU path).
# Subprocess runs (the real CLI, run_apply) cannot see HOOKS: force those via MEDIA_CONVERT_APPLY_FORCE_HW /
# MEDIA_CONVERT_APPLY_FAIL_HW instead (#197).
HOOKS = {"after_restore": None, "apple_playable": None, "build_cmd": None, "libvmaf": None,
         "hwaccel": None}
_UNSET = object()  # "hooks not passed" (use HOOKS) vs None (no seams, pool worker)


def _hooks(ctx):
    """The test seams for this run. Serial main() sets ctx['hooks'] = HOOKS;
    pool workers set None (seams are honoured only with --jobs 1, C-PAR2 #163),
    so a fork-inherited HOOKS dict can never leak into a worker. Contexts built
    by old callers without the key keep the historic HOOKS behaviour."""
    return ctx["hooks"] if "hooks" in ctx else HOOKS


def log(*a):
    print(*a, flush=True)


def elog(*a):
    print(*a, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- stderr progress (C-PROG #127)
# Local copy (never shared/): counts and percents only, never filenames beyond
# the item id. stdout, plan.json and the journal are contracts: progress only
# goes to stderr (see --progress), so they are byte-identical on/off.
PROGRESS_EVERY_S = 15.0   # throttled intra-encode lines (encode passes run minutes-hours)
HEARTBEAT_EVERY_S = 60.0  # "still working" while one silent phase blocks


class _Heartbeat(threading.Thread):
    """Daemon `still working` line while a phase blocks (joined by _phase)."""

    def __init__(self, msg_fn, every_s=HEARTBEAT_EVERY_S):
        super().__init__(daemon=True)
        self._msg_fn, self._every = msg_fn, every_s
        # NOTE: never name this `_stop`: threading.Thread already has a _stop()
        # method and join() calls it (TypeError on some Pythons, e.g. 3.12).
        self._stop_event = threading.Event()

    def run(self):
        while not self._stop_event.wait(self._every):
            try:
                elog(self._msg_fn())
            except Exception:
                break

    def close(self):
        self._stop_event.set()
        self.join(timeout=10)


@contextlib.contextmanager
def _phase(enabled, label, every_s=HEARTBEAT_EVERY_S):
    """Announce a long silent phase on stderr + heartbeat until it ends."""
    t0 = time.monotonic()
    hb = None
    if enabled:
        elog("[%s] start" % label)
        hb = _Heartbeat(lambda: "[%s] still working (%ds elapsed)" % (label, int(time.monotonic() - t0)),
                        every_s)
        hb.start()
    try:
        yield
    finally:
        if hb is not None:
            hb.close()
            elog("[%s] done in %ds" % (label, int(time.monotonic() - t0)))


def parse_progress_values(text):
    """Parse one ffmpeg `-progress` dump -> (out_time_s|None, frame|None, speed|None, finished bool).

    `out_time_us`/`out_time_ms` are microseconds despite the ms name (ffmpeg quirk);
    values may be `N/A` while the encoder is starting. Last block wins. Pure: unit-tested.
    """
    out_us, frame, speed, end = None, None, None, False
    out_time = None
    for line in (text or "").splitlines():
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if k in ("out_time_us", "out_time_ms"):
            if v not in ("", "N/A"):
                try:
                    out_us = int(v)
                except ValueError:
                    pass
        elif k == "out_time":
            out_time = v
        elif k == "frame":
            try:
                frame = int(v)
            except ValueError:
                pass
        elif k == "speed":
            m = re.match(r"^([0-9.]+)x$", v)
            if m:
                try:
                    speed = float(m.group(1))
                except ValueError:
                    pass
        elif k == "progress" and v == "end":
            end = True
    if out_us is None and out_time not in (None, "", "N/A"):
        m = re.match(r"^(-?\d+):(\d\d):(\d\d(?:\.\d+)?)$", out_time)
        if m:
            try:
                out_us = int((int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))) * 1e6)
            except ValueError:
                pass
    out_s = out_us / 1e6 if out_us is not None and out_us >= 0 else None
    return out_s, frame, speed, end


def _fmt_eta(seconds):
    seconds = max(0, int(seconds))
    if seconds < 60:
        return "~%ds" % seconds
    if seconds < 3600:
        return "~%dm%02ds" % (seconds // 60, seconds % 60)
    return "~%dh%02dm" % (seconds // 3600, (seconds % 3600) // 60)


def _encode_line(item_id, out_s, duration_s, frame, speed, elapsed_s, finished=False):
    """One stderr intra-encode line. % is time-based (VFR/bwdif: frame counts lie)."""
    head = "[apply %s] encode " % item_id
    if duration_s and duration_s > 0:
        if out_s is None:
            return head + "starting (%.1fs total)" % duration_s
        pct = 100.0 if finished else min(99.9, 100.0 * out_s / duration_s)
        tail = "%.1f/%.1fs (%.0f%%" % (out_s, duration_s, pct)
        if not finished and speed and elapsed_s > 1 and out_s > 0:
            rate = out_s / elapsed_s
            if rate > 0:
                tail += ", ETA %s" % _fmt_eta((duration_s - out_s) / rate)
        if speed:
            tail += ", %.1fx" % speed
        if frame is not None:
            tail += ", %d frames" % frame
        return head + tail + ")"
    parts = []
    if out_s is not None:
        parts.append("%.1fs elapsed" % out_s)
    else:
        parts.append("%.0fs elapsed" % elapsed_s)
    if speed:
        parts.append("%.1fx" % speed)
    if frame is not None:
        parts.append("%d frames" % frame)
    return head + "%s (no duration: time only)" % ", ".join(parts)


# --------------------------------------------------------------------------- encoder child lifetime (#450)
# A killed apply.py (serial --jobs 1, direct ffmpeg child) or a pool worker
# exiting abruptly (--jobs N, os._exit in the parent-death watchdog) must not
# leave ffmpeg writing a temp file behind. Windows: every encoder Popen is
# assigned to a per-process Job Object with JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
# so the OS kills it when this process dies, however it dies. POSIX/Linux: the
# serial encoder child gets PR_SET_PDEATHSIG on Linux, and every process tracks
# its live encoder Procs so the worker watchdog kills them before os._exit.
# Documented gaps: macOS serial has no OS-level binding, and a worker killed
# with SIGKILL (not through the watchdog) cannot run the kill.
_ACTIVE_ENCODERS = set()
_ACTIVE_ENCODERS_LOCK = threading.Lock()
_WIN_JOB = None
_WIN_JOB_FAILED = False
_WIN_JOB_WARNED = False
_WIN_JOB_LOCK = threading.Lock()
_WIN_K32 = None
_WORKER_PROCESS = False


def _win_job():
    """Create this process's kill-on-close Job Object once; None if unavailable."""
    global _WIN_JOB, _WIN_JOB_FAILED, _WIN_K32
    if os.name != "nt" or _WIN_JOB_FAILED:
        return _WIN_JOB
    with _WIN_JOB_LOCK:
        if _WIN_JOB is not None or _WIN_JOB_FAILED:
            return _WIN_JOB
        try:
            import ctypes
            from ctypes import wintypes

            class _Basic(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD),
                ]

            class _IoCounters(ctypes.Structure):
                _fields_ = [("Counters", ctypes.c_uint64 * 6)]

            class _Extended(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", _Basic),
                    ("IoInfo", _IoCounters),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
            k32.CreateJobObjectW.restype = wintypes.HANDLE
            k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                    ctypes.c_void_p, wintypes.DWORD]
            k32.SetInformationJobObject.restype = wintypes.BOOL
            k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            k32.AssignProcessToJobObject.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL
            job = k32.CreateJobObjectW(None, None)
            if not job:
                _WIN_JOB_FAILED = True
                return None
            info = _Extended()
            info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
                k32.CloseHandle(job)
                _WIN_JOB_FAILED = True
                return None
            _WIN_K32 = k32
            _WIN_JOB = int(job)
            return _WIN_JOB
        except Exception:
            _WIN_JOB_FAILED = True
            return None


def _attach_encoder(proc):
    """Tie the encoder child to this process (Windows: kill-on-close Job Object)."""
    global _WIN_JOB_WARNED
    if os.name != "nt":
        return
    if proc.poll() is not None:
        return  # already exited: nothing left to kill
    job = _win_job()
    if not job:
        if not _WIN_JOB_WARNED:
            _WIN_JOB_WARNED = True
            elog("warning: could not create a Job Object for the encoder; "
                 "a killed apply.py may leave ffmpeg running")
        return
    try:
        import ctypes
        from ctypes import wintypes
        ok = _WIN_K32.AssignProcessToJobObject(wintypes.HANDLE(job),
                                               wintypes.HANDLE(int(proc._handle)))
        if ok:
            return
        err = ctypes.get_last_error()
    except Exception as e:  # never break an encode for a best-effort binding
        err = repr(e)
    if not _WIN_JOB_WARNED:
        _WIN_JOB_WARNED = True
        elog("warning: could not bind the encoder to a Job Object (%s); "
             "a killed apply.py may leave ffmpeg running" % (err,))


def _linux_pdeathsig_preexec(parent_pid):
    """preexec_fn: SIGKILL the serial encoder if apply.py dies (Linux).

    The ctypes/CDLL lookup happens here, before Popen: the forked child only
    calls prctl(). Importing in the child would risk deadlocking on the import
    lock while a sibling thread (the progress heartbeat) holds it.
    """
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        prctl = libc.prctl
        prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong,
                          ctypes.c_ulong, ctypes.c_ulong]
        prctl.restype = ctypes.c_int
        sigkill = int(signal.SIGKILL)
    except Exception:
        return None

    def _pre():
        if os.getppid() != parent_pid:  # parent died before prctl: do not run
            os._exit(1)
        try:
            prctl(1, sigkill, 0, 0, 0)  # PR_SET_PDEATHSIG
        except Exception:
            pass
    return _pre


def _register_encoder(proc):
    with _ACTIVE_ENCODERS_LOCK:
        _ACTIVE_ENCODERS.add(proc)


def _unregister_encoder(proc):
    with _ACTIVE_ENCODERS_LOCK:
        _ACTIVE_ENCODERS.discard(proc)


def _kill_active_encoders():
    """Kill every encoder child this process spawned (worker parent-death path)."""
    with _ACTIVE_ENCODERS_LOCK:
        procs = list(_ACTIVE_ENCODERS)
    for p in procs:
        try:
            p.kill()
        except Exception:
            pass


def run_encode_with_progress(cmd, prog_path, item_id, duration_s, enabled=True,
                             every_s=PROGRESS_EVERY_S):
    """Run the ffmpeg encode, streaming stderr to a file (never a pipe: no deadlock)
    and polling ffmpeg's `-progress` file for throttled stderr % + ETA lines.

    Returns (returncode, stderr_text). Removes the progress file. First and last
    encode lines always emit; middles are throttled. stdout stays empty.
    """
    if os.path.lexists(prog_path):
        os.remove(prog_path)
    err_path = prog_path + ".stderr"
    if os.path.lexists(err_path):
        os.remove(err_path)
    t0 = time.monotonic()
    last_emit = 0.0
    emitted_first = False
    try:
        with open(err_path, "wb") as ef:
            preexec = None
            if sys.platform.startswith("linux") and not _WORKER_PROCESS:
                # serial path (--jobs 1): the parent can die abruptly; Linux
                # delivers SIGKILL to the child when its parent exits.
                preexec = _linux_pdeathsig_preexec(os.getpid())
            if preexec is not None:
                proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=ef, preexec_fn=preexec)
            else:
                proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=ef)
            _attach_encoder(proc)
            _register_encoder(proc)
            try:
                try:
                    while True:
                        rc = proc.poll()
                        try:
                            with open(prog_path, encoding="utf-8", errors="replace") as fh:
                                vals = parse_progress_values(fh.read())
                        except OSError:
                            vals = (None, None, None, False)
                        out_s, frame, speed, _end = vals
                        now = time.monotonic()
                        finished = rc is not None
                        if finished:
                            out_s, frame, speed = _final_progress(prog_path, out_s, frame, speed)
                        if enabled and (not emitted_first or finished or now - last_emit >= every_s):
                            elog(_encode_line(item_id, out_s, duration_s, frame, speed,
                                              now - t0, finished=finished))
                            last_emit = now
                            emitted_first = True
                        if finished:
                            break
                        time.sleep(1.0)
                finally:
                    if proc.poll() is None:
                        proc.wait()
                    rc = proc.returncode
            finally:
                _unregister_encoder(proc)
    finally:
        for p in (prog_path,):
            try:
                if os.path.lexists(p):
                    os.remove(p)
            except OSError:
                pass
    try:
        with open(err_path, encoding="utf-8", errors="replace") as fh:
            err = fh.read()
    except OSError:
        err = ""
    try:
        if os.path.lexists(err_path):
            os.remove(err_path)
    except OSError:
        pass
    return rc, err


def _final_progress(prog_path, out_s, frame, speed):
    """Re-read the -progress file after the process ended (last block may say `end`)."""
    try:
        with open(prog_path, encoding="utf-8", errors="replace") as fh:
            vals = parse_progress_values(fh.read())
    except OSError:
        return out_s, frame, speed
    return vals[0] if vals[0] is not None else out_s, \
        vals[1] if vals[1] is not None else frame, \
        vals[2] if vals[2] is not None else speed


def run(cmd, **kw):
    # ffprobe -of json and exiftool -j always emit UTF-8: pin the decode so a
    # native Windows locale (cp1252) cannot mojibake tags/names into false diffs.
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", stdin=subprocess.DEVNULL, **kw)


# --------------------------------------------------------------------------- probing helpers
def probe_json(ffprobe, path):
    return sc.ffprobe_json(ffprobe, path)


def exif_meta(path):
    p = _run_exiftool(["-j", "-G1", "-a", "-n", "-api", "LargeFileSupport=1"], [path])
    try:
        return json.loads(p.stdout)[0]
    except (ValueError, IndexError):
        return {}


# Windows ExifTool Perl CLI cannot take non-ASCII file names on argv.
_EXIFTOOL_ARG_FILE = (os.name == "nt")


def _run_exiftool(args, paths):
    """Run exiftool on paths that may be non-ASCII (NFD names, #469).

    POSIX: direct argv with `-charset filename=utf8` (the path is one argv
    entry; a newline is just a character, never an option boundary).
    Windows: ExifTool's Perl CLI cannot decode non-ASCII file names from the
    command line, so options + vetted paths go through a UTF-8 `-@` argfile
    (same rule as medialib.exiftool_json, SEC-CORE-01); CR/LF are impossible
    in Win32 names and refused anyway. `-tagsFromFile <src>` travels inside
    the argfile as its option line plus the path line, so the source and the
    destination keep their raw NFD spelling.
    """
    opts = ["exiftool", "-charset", "filename=utf8"] + list(args)
    if not _EXIFTOOL_ARG_FILE:
        return run(opts + list(paths))
    lines = list(args) + list(paths)
    for line in lines:
        if "\n" in line or "\r" in line:
            return subprocess.CompletedProcess(opts, 1, "", "newline in path refused")
    with tempfile.NamedTemporaryFile("w", delete=False, suffix=".args", encoding="utf-8") as af:
        for line in lines:
            af.write(line + "\n")
        argfile = af.name
    try:
        # Only the charset switch stays on the command line: every option and
        # path (source in -tagsFromFile included) goes in the UTF-8 argfile, so
        # no non-ASCII path ever rides on the Windows argv.
        return run(["exiftool", "-charset", "filename=utf8", "-@", argfile])
    finally:
        os.unlink(argfile)


def frac(x):
    try:
        if "/" in str(x):
            a, b = str(x).split("/")
            return float(a) / float(b)
        return float(x)
    except (ValueError, ZeroDivisionError):
        return 0.0


def packets(ffprobe, path):
    """{stream_index: {'tb': float, 'n': int, 'pts': [s], 'sizes': [..], 'span': s}}"""
    pr = probe_json(ffprobe, path) or {}
    tbs = {s["index"]: frac(s.get("time_base") or "1/1000") for s in pr.get("streams", [])}
    p = run([ffprobe, "-v", "error", "-show_entries", "packet=stream_index,pts,dts,duration,size",
             "-of", "json", path])
    try:
        pk = json.loads(p.stdout).get("packets", [])
    except ValueError:
        pk = []
    out = {}
    pairs = {}
    for x in pk:
        i = x["stream_index"]
        e = out.setdefault(i, {"tb": tbs.get(i, 0.001), "n": 0, "pts": [], "sizes": [], "ends": []})
        e["n"] += 1
        pairs.setdefault(i, []).append((int(x["pts"]) if "pts" in x else None, int(x["dts"]) if "dts" in x else None,
                                        int(x.get("duration") or 0)))
        e["sizes"].append(int(x.get("size") or 0))
    for i, e in out.items():
        filled = cl.fill_pts([(p_, d_) for p_, d_, _ in pairs[i]])
        durs = [du for p_, d_, du in pairs[i] if p_ is not None or d_ is not None]
        e["pts"] = [t * e["tb"] for t in filled]
        e["ends"] = [(t + du) * e["tb"] for t, du in zip(filled, durs)]
    for e in out.values():
        e["pts"].sort()
        e["span"] = (max(e["ends"]) - min(e["pts"])) if e["pts"] else 0.0
    return out


def framemd5(ffmpeg, path):
    p = run([ffmpeg, "-nostdin", "-hide_banner", "-v", "error", "-noautorotate", "-i", path,
             "-map", "0:v:0", "-f", "framemd5", "-"])
    rows = []
    for line in p.stdout.splitlines():
        if line and not line.startswith("#"):
            f = [x.strip() for x in line.split(",")]
            rows.append((f[-2], f[-1]))
    return rows


def moov_before_mdat(path):
    with open(path, "rb") as fh:
        pos, size_total = 0, os.path.getsize(path)
        seen = []
        while pos + 8 <= size_total:
            fh.seek(pos)
            hdr = fh.read(16)
            sz, typ = int.from_bytes(hdr[:4], "big"), hdr[4:8].decode("latin-1")
            if sz == 1:
                sz = int.from_bytes(hdr[8:16], "big")
            elif sz == 0:
                sz = size_total - pos
            seen.append(typ)
            if sz < 8:
                break
            pos += sz
    return "moov" in seen and "mdat" in seen and seen.index("moov") < seen.index("mdat")


# --------------------------------------------------------------------------- ffmpeg command
X_COLOR = {"color_primaries": "-color_primaries", "color_transfer": "-color_trc",
           "color_space": "-colorspace", "color_range": "-color_range"}


def mastering_params(hdr):
    md, cll = (hdr or {}).get("mastering_display"), (hdr or {}).get("content_light_level")
    parts = []
    if md:
        def c(k): return int(round(frac(md[k]) * 50000))
        def l(k): return int(round(frac(md[k]) * 10000))
        parts.append("master-display=G(%d,%d)B(%d,%d)R(%d,%d)WP(%d,%d)L(%d,%d)" % (
            c("green_x"), c("green_y"), c("blue_x"), c("blue_y"), c("red_x"), c("red_y"),
            c("white_point_x"), c("white_point_y"), l("max_luminance"), l("min_luminance")))
    if cll:  # CLL is carried even without a mastering display (both are optional SEI)
        parts.append("max-cll=%d,%d" % (cll.get("max_content", 0), cll.get("max_average", 0)))
    return ":".join(parts)


def audio_bitrate(ch):
    # SPEC 2.5: 128k mono, 256k stereo, 512k 5.1; layouts in between get 384k (deviation, documented)
    return "128k" if ch <= 1 else "256k" if ch == 2 else "384k" if ch < 6 else "512k"


def video_chain(item, st, v):
    """The deterministic video filter chain of a re-encode. quality.py runs the SAME chain on the
    reference, so the metrics measure encode loss only (SPEC 5.2)."""
    prof = item.get("profile") or "compat"
    full = (v.get("pix_fmt") or "").startswith("yuvj") or v.get("color_range") == "pc"
    bwdif = cl.is_interlaced(v) and st["deinterlace"] == "bwdif"
    keep_il = cl.is_interlaced(v) and not bwdif
    filters = []
    if bwdif:
        filters.append("bwdif=mode=send_field:parity=auto:deint=interlaced")
    if int(v["width"]) % 2 or int(v["height"]) % 2:
        filters.append("pad=ceil(iw/2)*2:ceil(ih/2)*2")
    tenbit = prof == "hevc" and (cl.bit_depth(v) > 8 or cl.is_hdr(v))
    pix = "yuv420p10le" if tenbit else "yuv420p"
    scale = []
    if full:
        scale += ["in_range=pc", "out_range=pc"]
    if keep_il:
        # chroma conversion (DV 4:1:1, 4:2:2 -> 4:2:0) must work per field, or colours of the two fields mix
        scale.append("interl=1")
    if scale:
        filters.append("scale=" + ":".join(scale))
    filters.append("format=" + pix)
    return {"filters": filters, "pix": pix, "full": full, "keep_il": keep_il, "bwdif": bwdif}


def _crf_for(item, st, v):
    """The quality number of the profile in use (CRF for CPU, mapped for HW)."""
    if (item.get("profile") or "compat") == "hevc":
        return st["crf_hevc"], "hevc"
    h = int(v.get("height") or 0)
    return (st["crf_h264_sd"] if h and h <= 576 else st["crf_h264"]), "compat"


def encoder_for(item, st, probe, hwaccel=None):
    """The `-c:v` value build_cmd() will use (pure: for the journal and tests)."""
    if item["class"] == "remux":
        return "copy"
    prof = item.get("profile") or "compat"
    if hwaccel:
        enc = hw.encoder_name(hwaccel, prof)
        if enc:
            return enc
    return "libx265" if prof == "hevc" else "libx264"


def _ffmpeg_meta_clears(src_meta):
    """ffmpeg tags to skip because the source has them only as QuickTime ilst (c) atoms.

    ffmpeg maps ilst (c)mak/(c)mod/(c)xyz to mdta Keys (make/model/location) and adds a
    lossy 3GPP loci copy of the location. When the source has no Keys counterpart, the
    raw ilst atoms are byte-copied back after the encode (_sync_ilst_items), so the
    ffmpeg-written copies would only duplicate or coarsen them (CONVERT-ILST #550).
    """
    if not src_meta:
        return []
    clears = []
    if "ItemList:UserData_mak" in src_meta and "Keys:Make" not in src_meta:
        clears.append("make")
    if "ItemList:UserData_mod" in src_meta and "Keys:Model" not in src_meta:
        clears.append("model")
    keys_loc = any(k.startswith("Keys:") and ("Location" in k or "GPS" in k) for k in src_meta)
    if "ItemList:GPSCoordinates" in src_meta and not keys_loc:
        clears.append("location")
    return clears


def build_cmd(ffmpeg, src, tmp, item, st, probe, hwaccel=None, src_meta=None):
    """ffmpeg command for one item. hwaccel = backend name (or None = CPU).

    The hardware path swaps only the video encoder (same maps, filters, colour
    flags, tags and faststart); remux stays `-c:v copy`. libx264-only flags
    (`-flags +ildct+ilme`, `-x264-params`) and `-x265-params` are CPU-only, so
    an interlaced-kept source never takes the hardware path (the caller keeps
    it on CPU). Returns None when the backend has no usable device args
    (the caller falls back to CPU).
    """
    v = cl.main_video(probe)
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-v", "error", "-y", "-noautorotate", "-i", src,
           "-map", "0:v:0", "-map", "0:a?"]
    subs = cl.streams(probe, "subtitle")
    text_subs = [s for s in subs if s.get("codec_name") not in cl.BITMAP_SUBS and s.get("codec_name") in
                 cl.TEXT_SUBS | {"mov_text"}]
    for s in text_subs:
        cmd += ["-map", "0:%d" % s["index"]]
    cmd += ["-map_metadata", "0", "-map_chapters", "0"]
    codec = v.get("codec_name")
    filters = []
    if item["class"] == "remux":
        cmd += ["-c:v", "copy", "-tag:v", "hvc1" if codec == "hevc" else "avc1"]
    elif hwaccel:
        dev = hw.device_args(hwaccel)
        if dev is None:
            return None
        cmd[1:1] = dev  # device setup must precede -i
        prof = item.get("profile") or "compat"
        ch = video_chain(item, st, v)
        full, pix = ch["full"], ch["pix"]
        filters = ch["filters"]
        tail = hw.filter_tail(hwaccel)
        if tail:
            filters = filters + [tail]
        cmd += ["-vf", ",".join(filters)]
        crf, _prof = _crf_for(item, st, v)
        cmd += ["-c:v", hw.encoder_name(hwaccel, prof)] + hw.quality_args(hwaccel, crf) + \
            ["-pix_fmt", pix, "-tag:v", "hvc1" if prof == "hevc" else "avc1"]
        for k, opt in X_COLOR.items():
            if v.get(k) and v[k] != "unknown":
                val = "pc" if (k == "color_range" and v[k] == "jpeg") else v[k]
                cmd += [opt, val]
        if full and "-color_range" not in cmd:
            cmd += ["-color_range", "pc"]
        cmd += ["-fps_mode", "passthrough"]
    else:
        prof = item.get("profile") or "compat"
        ch = video_chain(item, st, v)
        full, keep_il, pix = ch["full"], ch["keep_il"], ch["pix"]
        filters = ch["filters"]
        cmd += ["-vf", ",".join(filters)]
        if prof == "hevc":
            xp = ["log-level=error"]
            names = {"color_primaries": "colorprim", "color_transfer": "transfer", "color_space": "colormatrix"}
            for k, n in names.items():
                if v.get(k) and v[k] != "unknown":
                    xp.append("%s=%s" % (n, v[k]))
            xp.append("range=%s" % ("full" if full else "limited"))
            if v.get("color_transfer") == "smpte2084":
                xp += ["hdr10=1", "repeat-headers=1"]
                mp = mastering_params((item.get("video") or {}).get("hdr"))
                if mp:
                    xp += mp.split(":")
            cmd += ["-c:v", "libx265", "-preset", st["preset"], "-crf", str(st["crf_hevc"]),
                    "-pix_fmt", pix, "-tag:v", "hvc1", "-x265-params", ":".join(xp)]
        else:
            h = int(v.get("height") or 0)
            crf = st["crf_h264_sd"] if h and h <= 576 else st["crf_h264"]
            cmd += ["-c:v", "libx264", "-preset", st["preset"], "-crf", str(crf), "-pix_fmt", pix,
                    "-tag:v", "avc1"]
            x264 = []
            if keep_il:
                cmd += ["-flags", "+ildct+ilme"]
                fo = v.get("field_order")
                if fo in ("tt", "bb"):
                    x264.append("tff=1" if fo == "tt" else "bff=1")
            # C05-12: HDR mastering display + CLL carried on the H.264 path too
            # (same SEI syntax as the x265 path above; merged with tff/bff).
            mp = mastering_params((item.get("video") or {}).get("hdr"))
            if mp:
                x264 += mp.split(":")
            if x264:
                cmd += ["-x264-params", ":".join(x264)]
        for k, opt in X_COLOR.items():
            if v.get(k) and v[k] != "unknown":
                val = "pc" if (k == "color_range" and v[k] == "jpeg") else v[k]
                cmd += [opt, val]
        if full and "-color_range" not in cmd:
            cmd += ["-color_range", "pc"]
        cmd += ["-fps_mode", "passthrough"]
    for i, a in enumerate(cl.streams(probe, "audio")):
        if cl.audio_action(a, st) == "copy":
            cmd += ["-c:a:%d" % i, "copy"]
        else:
            cmd += ["-c:a:%d" % i, "aac", "-b:a:%d" % i, audio_bitrate(int(a.get("channels") or 2))]
    if text_subs:
        cmd += ["-c:s", "mov_text"]
    for k in _ffmpeg_meta_clears(src_meta):
        cmd += ["-metadata", k + "="]
    cmd += ["-movflags", "+faststart+use_metadata_tags", "-f", "mp4", tmp]
    return cmd


def _mp4_boxes(data, start, end):
    """Yield (offset, size, type, header_size) for the ISO-BMFF boxes in data[start:end]."""
    i = start
    while i + 8 <= end:
        size = int.from_bytes(data[i:i + 4], "big")
        typ = bytes(data[i + 4:i + 8])
        hdr = 8
        if size == 1:
            if i + 16 > end:
                break
            size = int.from_bytes(data[i + 8:i + 16], "big")
            hdr = 16
        elif size == 0:
            size = end - i
        if size < hdr or i + size > end:
            break
        yield i, size, typ, hdr
        i += size


def _mp4_child_start(data, box):
    """First child byte of a box; `meta` is a FullBox with a 4-byte version/flags prefix."""
    off, size, typ, hdr = box
    if typ != b"meta":
        return off + hdr
    full = off + hdr + 4
    if full + 8 <= off + size:
        first = int.from_bytes(data[full:full + 4], "big")
        if first >= 8 and full + first <= off + size:
            return full
    return off + hdr


def _mp4_path(data, names):
    """The boxes (offset, size, type, header) along moov/.../names, or None."""
    path, start, end = [], 0, len(data)
    for name in names:
        found = None
        for box in _mp4_boxes(data, start, end):
            if box[2] == name:
                found = box
                break
        if found is None:
            return None
        path.append(found)
        start, end = _mp4_child_start(data, found), found[0] + found[1]
    return path


def _mp4_ilst(data):
    """Path to the movie-level meta/ilst box (under udta, else directly under moov)."""
    for names in ((b"moov", b"udta", b"meta", b"ilst"), (b"moov", b"meta", b"ilst")):
        path = _mp4_path(data, names)
        if path:
            return path
    return None


def _shift_chunk_offsets(d, delta):
    """Add delta to every stco/co64 entry inside moov (mdat moved after moov grew)."""
    def walk(start, end):
        for o, sz, t, h in _mp4_boxes(d, start, end):
            if t in (b"stco", b"co64"):
                step = 4 if t == b"stco" else 8
                count = int.from_bytes(d[o + h + 4:o + h + 8], "big")
                base = o + h + 8
                for k in range(count):
                    pos = base + k * step
                    if pos + step > o + sz:
                        break
                    val = int.from_bytes(d[pos:pos + step], "big")
                    struct.pack_into(">I" if step == 4 else ">Q", d, pos, val + delta)
            elif t in (b"moov", b"trak", b"mdia", b"minf", b"stbl", b"edts", b"dinf", b"mvex"):
                walk(o + h, o + sz)
            elif t == b"meta":
                walk(_mp4_child_start(d, (o, sz, t, h)), o + sz)
    moov = next((x for x in _mp4_boxes(d, 0, len(d)) if x[2] == b"moov"), None)
    if moov:
        walk(_mp4_child_start(d, moov), moov[0] + moov[1])


def _sync_ilst_items(src, tmp):
    """Keep the source's QuickTime ilst (c) atoms (xyz/mak/mod...) byte-for-byte.

    exiftool cannot write the unknown ItemList:UserData_mak/_mod items and rewrites the
    (c)xyz GPS string at a coarser precision; ffmpeg's copy lands in mdta Keys plus a
    3GPP loci atom. After the exiftool restore, every source (c) item replaces the
    output's copy of the same fourcc (or is appended), and the enclosing box sizes plus
    stco/co64 chunk offsets are fixed when moov precedes mdat. Returns notes (failures)
    only when the source has (c) items and the output cannot hold them.
    """
    with open(src, "rb") as fh:
        sdata = fh.read()
    spath = _mp4_ilst(sdata)
    if not spath:
        return []
    spath_ilst = spath[-1]
    s_types, s_items = set(), []
    for o, sz, t, h in _mp4_boxes(sdata, _mp4_child_start(sdata, spath_ilst), spath_ilst[0] + spath_ilst[1]):
        if t.startswith(b"\xa9"):
            s_types.add(t)
            s_items.append(sdata[o:o + sz])
    if not s_items:
        return []
    with open(tmp, "rb") as fh:
        d = bytearray(fh.read())
    dpath = _mp4_ilst(d)
    if not dpath:
        return ["ilst atoms cannot be kept: output has no moov/udta/meta/ilst"]
    dilst = dpath[-1]
    dstart = _mp4_child_start(d, dilst)
    dend = dilst[0] + dilst[1]
    children = list(_mp4_boxes(d, dstart, dend))
    old = b"".join(bytes(d[o:o + sz]) for o, sz, t, h in children)
    keep = b"".join(bytes(d[o:o + sz]) for o, sz, t, h in children if t not in s_types)
    new = keep + b"".join(s_items)
    if new == old:
        return []
    delta = len(new) - len(old)
    d[dstart:dend] = new
    if delta:
        for off, size, typ, hdr in dpath:
            new_size = size + delta
            if hdr == 8:
                if new_size >= 0x100000000:
                    return ["ilst atoms cannot be kept: box %s would exceed 4 GiB" % typ.decode("latin-1")]
                struct.pack_into(">I", d, off, new_size)
            else:
                struct.pack_into(">Q", d, off + 8, new_size)
        # moov grows before mdat (faststart): every chunk offset into mdat moves by delta
        if any(o > dilst[0] for o, sz, t, h in _mp4_boxes(d, 0, len(d)) if t == b"mdat"):
            _shift_chunk_offsets(d, delta)
    with open(tmp, "wb") as fh:
        fh.write(d)
    return []


def restore_metadata(src, tmp, src_meta, out_meta):
    cmd = ["-q", "-api", "LargeFileSupport=1", "-api", "QuickTimeUTC", "-overwrite_original",
           "-tagsFromFile", src, "-XMP:all", "-Keys:all", "-UserData:all", "-ItemList:all",
           "--Keys:MajorBrand", "--Keys:MinorVersion", "--Keys:CompatibleBrands", "-FileModifyDate"]
    if sys.platform == "darwin":
        cmd.append("-FileCreateDate")
    p = _run_exiftool(cmd, [tmp])
    notes = []
    if p.returncode != 0:
        notes.append("exiftool restore: " + (p.stderr or p.stdout).strip()[:200])
    # 2b: ffmpeg turns (c)xyz into a lossy 3GPP loci atom; drop it when the source had none
    loc = "UserData:LocationInformation"
    if loc not in src_meta and loc in exif_meta(tmp):
        _run_exiftool(["-q", "-overwrite_original", "-P", "-UserData:LocationInformation="], [tmp])
    # 2c: keep the source's raw ilst (c) atoms (location/make/model byte-for-byte)
    try:
        notes += _sync_ilst_items(src, tmp)
    except Exception as e:  # a malformed box is a failed check, never a pass or a crash
        notes.append("ilst restore: %r" % (e,))
    return notes


# --------------------------------------------------------------------------- the quality hook
def quality_hook(item, src, tmp, src_probe, out_probe, settings, logs_dir, ffmpeg="ffmpeg", plan_dir=None,
                 sample=0, out_frames=None, hooks=_UNSET):
    """C04: returns {'status': 'ok'|'warn'|'fail', 'metrics': {...}, 'messages': [...]} (see quality.py).

    'fail' always blocks; 'warn' blocks only when settings['quality_warning_policy'] != 'warn' (D4)."""
    sv = cl.main_video(src_probe) or {}
    ov = cl.main_video(out_probe) or {}
    kw = {"ffmpeg": ffmpeg, "plan_dir": plan_dir, "sample": sample, "expected_frames": out_frames,
          "hdr": cl.is_hdr(sv) or cl.is_hdr(ov), "height": int(ov.get("height") or 0),
          "duration": float((src_probe.get("format") or {}).get("duration") or 0) or None,
          "libvmaf": (HOOKS if hooks is _UNSET else (hooks or {})).get("libvmaf")}
    try:
        if item["class"] == "reencode":
            ch = video_chain(item, settings, sv)
            kw.update(ref_filters=",".join(ch["filters"]), pix=ch["pix"])
        else:
            kw["copied_audio"] = [i for i, a in enumerate(cl.streams(src_probe, "audio"))
                                  if cl.audio_action(a, settings) == "copy"]
        return qual.run(item, src, tmp, src_probe, out_probe, settings, logs_dir, **kw)
    except Exception as e:  # a metric that cannot run is a WARN with its reason, never a silent pass
        return {"status": "warn", "metrics": {"error": repr(e)},
                "messages": ["quality metrics NOT computed: %r" % (e,)]}


# --------------------------------------------------------------------------- structural checks
def structural_checks(ctx, item, st, src, tmp, sp, op, sprobe_pk, opk):
    f = []
    ffmpeg, ffprobe = ctx["ffmpeg"], ctx["ffprobe"]
    dec = sc.decode_result(ffmpeg, tmp)
    if dec.get("real"):
        f.append("decode errors: " + str(dec["real"][0])[:200])
    sv, ov = cl.main_video(sp), cl.main_video(op)
    if ov is None:
        return f + ["output has no video stream"]
    remux = item["class"] == "remux"
    if remux:
        want_codec, want_prof = sv["codec_name"], sv.get("profile")
    elif item.get("profile") == "hevc":
        want_codec, want_prof = "hevc", None
    else:
        want_codec, want_prof = "h264", "High"
    want_tag = "hvc1" if want_codec == "hevc" else "avc1"
    if ov["codec_name"] != want_codec:
        f.append("codec %s != %s" % (ov["codec_name"], want_codec))
    if want_prof and ov.get("profile") != want_prof:
        f.append("profile %s != %s" % (ov.get("profile"), want_prof))
    if ov.get("codec_tag_string") != want_tag:
        f.append("codec tag %s != %s" % (ov.get("codec_tag_string"), want_tag))
    # duration: per stream, within 1 frame
    fps = cl.parse_rate(sv.get("avg_frame_rate")) or cl.parse_rate(sv.get("r_frame_rate")) or 25.0
    vi, vo = sv["index"], ov["index"]
    if abs(sprobe_pk[vi]["span"] - opk[vo]["span"]) > 1.0 / fps + 0.001:
        f.append("video duration %.3f -> %.3f s (> 1 frame)" % (sprobe_pk[vi]["span"], opk[vo]["span"]))
    for a, b in zip(cl.streams(sp, "audio"), cl.streams(op, "audio")):
        sr = float(a.get("sample_rate") or 48000)
        sa, sb = sprobe_pk.get(a["index"], {}).get("span", 0), opk.get(b["index"], {}).get("span", 0)
        # 1 audio frame; 2 when the track was transcoded to AAC (encoder priming + end padding)
        tol = (2 if cl.audio_action(a, st) != "copy" else 1) * 1152.0 / sr + 0.001
        if abs(sa - sb) > tol:
            f.append("audio duration %.3f -> %.3f s (> 1 audio frame)" % (sa, sb))
    # frame count and timestamps
    bwdif = ctx["bwdif"](item, sv)
    ns, no = sprobe_pk[vi]["n"], opk[vo]["n"]
    if no != (ns * 2 if bwdif else ns):
        f.append("video packet count %d -> %d%s" % (ns, no, " (expected x2)" if bwdif else ""))
    elif not bwdif:
        tol = max(sprobe_pk[vi]["tb"], opk[vo]["tb"]) * 1.001 + 1e-6
        a, b = sprobe_pk[vi]["pts"], opk[vo]["pts"]
        if len(a) == len(b) and a:
            a0, b0 = a[0], b[0]
            bad = sum(1 for x, y in zip(a, b) if abs((x - a0) - (y - b0)) > tol)
            if bad:
                f.append("video timestamps differ on %d of %d packets (> 1 tick)" % (bad, len(a)))
    if remux:
        if sc_is_annexb(src):
            if framemd5(ffmpeg, src) != framemd5(ffmpeg, tmp):
                f.append("remuxed video is not bit-identical (decoded frame hashes differ)")
        elif sprobe_pk[vi]["sizes"] != opk[vo]["sizes"]:
            f.append("remux video packet sizes differ (not a bit-exact copy)")
        elif framemd5(ffmpeg, src) != framemd5(ffmpeg, tmp):
            f.append("remuxed video frame hashes differ")
    if not moov_before_mdat(tmp):
        f.append("moov atom is not before mdat (faststart lost)")
    return f


def sc_is_annexb(path):
    return os.path.splitext(path)[1].lower() in (".ts", ".mts", ".m2ts", ".mpg", ".mpeg", ".h264", ".264")


def _motion_marked(abs_src):
    """True when the video or any same-stem still carries a motion-photo marker.

    Same evidence the scan-time `motion_marker` closure uses (video exif +
    Takeout JSON, same-stem stills exif + Takeout JSON). P13:
    exiftool/ffprobe reads only.
    """
    return bool(sc.motion_marker_for(abs_src))


def refuse_reason(ctx, item, abs_src):
    st, plan = ctx["settings"], ctx["plan"]
    if ml.is_in_photos_library(abs_src):
        return "inside a *.photoslibrary package"
    for r in plan.get("references", []):
        if sc.under(abs_src, r):
            return "inside a reference folder"
    if item["class"] not in ("remux", "reencode"):
        return "class %s is never applied" % item["class"]
    if str(item.get("rule", "")).startswith("N"):  # hand-edited plan: a never-touch rule (N1-N8, N0, N4b) cannot be applied
        return "rule %s is never applied" % item["rule"]
    d = (item.get("video") or {}).get("duration")
    try:
        known = float(d) if d is not None else None
    except (TypeError, ValueError):
        known = None
    # WAL2 (#291): mirror convlib.decide's N4b exactly - the marker alone
    # decides, no still needed. The old re-check gated on still-exists first,
    # so a forged long marked video without a still on disk was APPLIED while
    # a fresh scan said N4b. _motion_marked is still the only exiftool probe
    # here (P13 reads only); motion_still_exists is just a cheap readdir.
    if ((known is not None and known <= cl.MOTION_MAX_S and sc.motion_still_exists(abs_src))
            or _motion_marked(abs_src)):
        # Mirrors convlib N4b: a forged plan that re-labels a capture part
        # (short + still, or a motion marker at any duration) is refused
        # instead of applied. P13: exiftool/ffprobe reads only.
        return "probable Live/motion photo without ContentIdentifier (rule N4b); plan is inconsistent, scan again"
    if not item.get("target"):
        return "plan item has no target"
    if not os.path.isfile(abs_src) or os.path.islink(abs_src):
        return "source is missing or not a regular file"
    s = os.stat(abs_src)
    if s.st_size != item["size"]:
        return "stale plan: size changed"
    if s.st_mtime_ns != item["mtime_ns"]:
        return "stale plan: mtime changed"
    if io_.sha256_file(abs_src) != item["sha256"]:
        return "stale plan: SHA-256 changed"
    return None


def commit_base(plan, st, a, item):
    """The journal `base` for one item: paths + backup, no I/O (pure).

    WAL (#225): the parent pre-writes one `committing` intention per runnable
    item from this base BEFORE any encode/mutation, in plan order, for any
    --jobs N; commit() skips re-emitting when already covered.
    """
    root = plan["roots"][item["root"]]
    src = os.path.join(root, item["src"])
    target = os.path.join(root, item["target"])
    base = {"op": "convert", "id": item["id"], "src": src, "target": target, "rule": item["rule"],
            "class": item["class"], "mode": st["output"], "tool_versions": plan["tool_versions"],
            "src_sha256": item.get("sha256")}
    backup, bdir = None, None
    if st["output"] == "replace":
        bdir = st["backup_dir"]
        if a.backup_dir:
            bdir = os.path.join(os.path.abspath(a.backup_dir), "root%d" % item["root"]) \
                if len(plan["roots"]) > 1 else os.path.abspath(a.backup_dir)
        elif not os.path.isabs(bdir):
            bdir = os.path.join(root, bdir)
        backup = os.path.join(bdir, item["src"])
    base["backup"] = backup
    base["backup_root"] = bdir if st["output"] == "replace" else None
    return base


def process(ctx, item):
    plan, st, a = ctx["plan"], ctx["settings"], ctx["args"]
    root = plan["roots"][item["root"]]
    src = os.path.join(root, item["src"])
    target = os.path.join(root, item["target"])
    base = commit_base(plan, st, a, item)
    base.pop("src_sha256", None)  # the terminal record carries verified hashes instead
    why = refuse_reason(ctx, item, src)
    if why is None and ml.is_in_photos_library(target):
        why = "target inside a *.photoslibrary package"
    has_bitmap = any(k in cl.BITMAP_SUBS for k in (item.get("video") or {}).get("subtitles", []))
    if why is None and has_bitmap and not (st.get("extract_bitmap_subs") and item.get("subtitle_sidecars")):
        why = "bitmap subtitles without a planned .mks sidecar (scan again with --extract-bitmap-subs)"
    if why is None:
        sv_ = item.get("video") or {}
        if (item["class"] == "reencode" and item.get("profile") == "hevc" and st["deinterlace"] != "bwdif"
                and (sv_.get("field_order") or "") in cl.INTERLACED):
            why = "interlaced source cannot be re-encoded to HEVC (rule V6); plan is inconsistent, scan again"
    if why is None:
        for g in item.get("subtitle_sidecars") or []:
            sp_ = os.path.join(root, g["name"])
            if os.path.lexists(sp_):
                why = "subtitle sidecar exists (never overwrite): %s" % g["name"]
            elif ml.is_in_photos_library(sp_):
                why = "subtitle sidecar inside a *.photoslibrary package"
    if why:
        return dict(base, status="refused", reason=why)
    backup = base["backup"]
    if backup and os.path.lexists(backup):
        return dict(base, status="refused", reason="backup path already exists (never overwritten)")
    if backup and ml.is_in_photos_library(backup):
        return dict(base, status="refused", reason="backup folder inside a *.photoslibrary package")
    if target != src and os.path.lexists(target):
        return dict(base, status="refused", reason="target exists (never overwrite)")
    folder = os.path.dirname(target)
    free = shutil.disk_usage(folder).free
    if free < 2 * item["size"] + GIB:
        return dict(base, status="refused", reason="not enough free space (need 2x size + 1 GiB)")
    if ctx["dry"]:
        log("  would %s %s -> %s%s" % (item["class"], item["src"], item["target"],
                                       "  (original -> %s)" % backup if backup else ""))
        return dict(base, status="dry-run")

    tmp_info = (ctx.get("tmp_info") or {}).get(item["id"])
    if not tmp_info:
        tmp_info = io_.new_item_tmp_info(ctx["plan"], item)
    tmp = tmp_info["tmp"]
    side_tmps = list(tmp_info.get("sidecar_tmps") or [])
    subs = item.get("subtitle_sidecars") or []
    if len(side_tmps) != len(subs):
        raise OSError("encode temp plan mismatch for item %s" % item["id"])
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    side = []  # [(temp path, final path, group)] of bitmap-subtitle sidecars
    try:
        if os.path.lexists(tmp):
            raise OSError("encode temp path already exists (never overwrite): %s" % tmp)
        os.close(os.open(tmp, flags, 0o600))
        for n, g in enumerate(subs):
            final = os.path.join(root, g["name"])
            t = side_tmps[n]
            if os.path.lexists(t):
                raise OSError("encode temp path already exists (never overwrite): %s" % t)
            os.close(os.open(t, flags, 0o600))
            side.append((t, final, g))
        return run_item(ctx, item, base, src, target, tmp, backup, side)
    finally:
        for t in [tmp] + [x[0] for x in side]:
            try:
                if os.path.lexists(t):
                    os.remove(t)
            except OSError:
                pass


DISPOSITIONS = ("default", "forced", "hearing_impaired", "visual_impaired", "original", "comment", "dub",
                "lyrics", "karaoke", "captions", "descriptions")


def extract_sidecars(ctx, src, sp, side, times):
    """Copy each bitmap-subtitle group into its temp .mks and verify it is the same data: per track codec,
    language, title, default/forced, packet count, packet sizes and timestamps (Matroska stores ms, so a
    timestamp may move by < 1 ms). Returns (failures, [[final, sha256]])."""
    ffmpeg, ffprobe = ctx["ffmpeg"], ctx["ffprobe"]
    fails, done = [], []
    src_pk = packets(ffprobe, src)
    by_index = {s["index"]: s for s in sp.get("streams", [])}
    for t, final, g in side:
        cmd = [ffmpeg, "-nostdin", "-hide_banner", "-v", "error", "-y", "-copyts", "-i", src]
        for i in g["stream_indices"]:
            cmd += ["-map", "0:%d" % i]
        # stream tags (language, title) follow by default. Dispositions are set explicitly, because the ffmpeg CLI
        # otherwise marks the first subtitle `default` when the source had none.
        for n, i in enumerate(g["stream_indices"]):
            d = by_index[i].get("disposition") or {}
            flags = [k for k in DISPOSITIONS if d.get(k)]
            cmd += ["-disposition:%d" % n, "+".join(flags) if flags else "0"]
        cmd += ["-c", "copy", "-default_mode", "passthrough", "-f", "matroska", t]
        p = run(cmd)
        if p.returncode != 0:
            fails.append("subtitle sidecar %s: ffmpeg failed: %s" % (g["name"], (p.stderr.strip().splitlines() or ["?"])[-1][:200]))
            continue
        op = probe_json(ffprobe, t) or {}
        outs = [s for s in op.get("streams", [])]
        opk = packets(ffprobe, t)
        if len(outs) != len(g["stream_indices"]) or any(s.get("codec_type") != "subtitle" for s in outs):
            fails.append("subtitle sidecar %s: %d track(s), expected %d" % (g["name"], len(outs), len(g["stream_indices"])))
            continue
        for si, o in zip(g["stream_indices"], outs):
            s = by_index[si]
            st_, ot = s.get("tags") or {}, o.get("tags") or {}
            if s.get("codec_name") != o.get("codec_name"):
                fails.append("subtitle sidecar %s: codec %s -> %s" % (g["name"], s.get("codec_name"), o.get("codec_name")))
            if (st_.get("language") or "und") != (ot.get("language") or "und"):
                fails.append("subtitle sidecar %s: language %s -> %s" % (g["name"], st_.get("language"), ot.get("language")))
            if st_.get("title") and st_.get("title") != ot.get("title"):
                fails.append("subtitle sidecar %s: title changed" % g["name"])
            if par._disp(s) != par._disp(o):
                fails.append("subtitle sidecar %s: default/forced %s -> %s" % (g["name"], par._disp(s), par._disp(o)))
            a, b = src_pk.get(si, {}), opk.get(o["index"], {})
            if a.get("sizes") != b.get("sizes"):
                fails.append("subtitle sidecar %s: packet sizes differ (%d -> %d packets)" % (
                    g["name"], a.get("n", 0), b.get("n", 0)))
            else:
                tol = max(a.get("tb", 0.001), b.get("tb", 0.001), 0.001) + 1e-6
                if any(abs(x - y) > tol for x, y in zip(a.get("pts", []), b.get("pts", []))):
                    fails.append("subtitle sidecar %s: packet timestamps differ (> 1 ms)" % g["name"])
        io_.restore_times(t, times)
        done.append([final, io_.sha256_file(t)])
    return fails, done


def apple_check(path, hooks=_UNSET):
    """macOS AVFoundation playability gate (SPEC 5.1). Returns {'status': PASS|FAIL|skipped, 'detail': str}.

    PASS needs: exit 0, valid JSON, isPlayable true, no error, and every video/audio track playable."""
    hook = (HOOKS if hooks is _UNSET else (hooks or {})).get("apple_playable")
    if hook:
        return hook(path)
    if sys.platform != "darwin":
        return {"status": "skipped", "detail": "not macOS (AVFoundation unavailable)"}
    if not shutil.which("swift"):
        return {"status": "skipped", "detail": "swift not found (xcode-select --install); not checked"}
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "apple_playable.swift")
    if not os.path.isfile(script):
        return {"status": "FAIL", "detail": "apple_playable.swift missing from the skill"}
    try:
        p = run(["swift", script, path], timeout=600)
    except subprocess.TimeoutExpired:
        return {"status": "FAIL", "detail": "apple_playable.swift timed out"}
    try:
        r = json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"status": "FAIL", "detail": "no JSON from apple_playable.swift (rc %d): %s" % (
            p.returncode, (p.stderr or p.stdout).strip()[-200:])}
    tracks = [t for t in r.get("tracks", []) if t.get("type") in ("vide", "soun")]
    bad = [t.get("fourcc") for t in tracks if not t.get("playable")]
    if p.returncode != 0 or r.get("error") or not r.get("isPlayable") or bad or not tracks:
        return {"status": "FAIL", "detail": "AVFoundation: isPlayable=%s error=%s unplayable tracks=%s" % (
            r.get("isPlayable"), r.get("error"), bad)}
    return {"status": "PASS", "detail": ",".join("%s:%s" % (t.get("type"), t.get("fourcc")) for t in tracks)}


def hdr_side_data(ffprobe, path):
    sd = sc.first_frame_side_data(ffprobe, path)
    return {x.get("side_data_type"): x for x in sd
            if x.get("side_data_type") in ("Mastering display metadata", "Content light level metadata")}


def hw_backend_for(ctx, item, st, probe):
    """Backend for this item, or (None, reason).

    CPU (`None`) when: remux (stream copy, no encoder), interlaced-kept
    (hardware encoders cannot write interlaced MBAFF), `--hwaccel off`, the
    requested backend is unavailable on this machine, or the test seam forces it.
    `reason` is None when the choice needs no journal note.
    """
    hooks = _hooks(ctx) or {}
    if item["class"] != "reencode":
        return None, None  # remux is -c:v copy: nothing to accelerate
    seam = hooks.get("hwaccel")
    if seam is not None:
        # In-process mock-GPU path (#197 unit block): explicit test intent,
        # honoured before the production guards below (never set by the CLI).
        return (None, None) if seam == "off" else (seam, "forced by test seam")
    v = cl.main_video(probe)
    if v is not None and cl.is_interlaced(v) and st.get("deinterlace") != "bwdif":
        return None, "interlaced kept: hardware encoders write progressive only (CPU)"
    args = ctx.get("args")
    want = (getattr(args, "hwaccel", None) if args is not None else None) or st.get("hwaccel") or "off"
    if want == "off":
        # An explicit off (flag or plan) and an interlaced-kept source always
        # win over the cross-process seam below: that seam only forces a
        # backend for the e2e harness (FORCE_HW used together with FAIL_HW);
        # a stray FORCE_HW alone can never sneak HW into a CPU run (#235).
        forced = os.environ.get(APPLY_FORCE_HW_ENV)
        fail_sub = os.environ.get(APPLY_FAIL_HW_ENV)
        if forced in hw.BACKENDS and fail_sub:
            return forced, "forced by test env %s=%s" % (APPLY_FORCE_HW_ENV, forced)
        return None, None
    # Cross-process mock-GPU path (#197 e2e): HOOKS never reach a subprocess
    # apply.py run, so the e2e forces the backend through the environment.
    forced = os.environ.get(APPLY_FORCE_HW_ENV)
    if forced in hw.BACKENDS:
        return forced, "forced by test env %s=%s" % (APPLY_FORCE_HW_ENV, forced)
    backend = hw.resolve(want, ctx["ffmpeg"], item.get("profile") or "compat")
    if backend is None:
        return None, "hwaccel %s unavailable on this machine (CPU used)" % want
    return backend, None


def run_item(ctx, item, base, src, target, tmp, backup, side=()):
    st, ffmpeg, ffprobe = ctx["settings"], ctx["ffmpeg"], ctx["ffprobe"]
    times = io_.stat_times(src)
    times["mtime_ns"], times["birthtime_ns"] = item["mtime_ns"], item.get("birthtime_ns") or times["birthtime_ns"]
    sp = sc.fill_field_order(ffprobe, src, probe_json(ffprobe, src))
    src_meta = exif_meta(src)
    if not sp or cl.main_video(sp) is None:
        return dict(base, status="rejected", failures=["source probe failed"])
    os.makedirs(ctx["logs"], exist_ok=True)
    build_hook = (_hooks(ctx) or {}).get("build_cmd")
    prog_on = ctx.get("progress", True)
    prog_path = os.path.join(ctx["logs"], item["id"] + ".ffmpeg.progress")
    duration_s = (item.get("video") or {}).get("duration")
    try:
        duration_s = float(duration_s) if duration_s else None
    except (TypeError, ValueError):
        duration_s = None
    # C-GPU (#181): hardware attempt first, CPU fallback. The gates below are
    # unchanged: a fallback output is verified exactly like a CPU one.
    # #197 contract: the retry after a hardware failure is always explicit CPU
    # (None) -- never a re-resolve of auto, which on macOS would land on a
    # working videotoolbox and escape the fallback without a warning.
    hw_b, hw_skip = hw_backend_for(ctx, item, st, sp)
    attempts = ([hw_b, None] if hw_b else [None])
    warnings = []
    if hw_skip:
        warnings.append(hw_skip)
    q = sfails = mfails = side_fails = None
    apple = side_done = op = opk = tstat = added = None
    for attempt_n, backend in enumerate(attempts):
        w = []  # per-attempt warnings (a size_grew from a failed HW attempt must not leak into the CPU record)
        cmd = build_cmd(ffmpeg, src, tmp, item, st, sp, hwaccel=backend, src_meta=src_meta)
        if cmd is None:
            warnings.append("hwaccel_fallback: %s has no usable device args; retried on CPU" % backend)
            continue  # attempts always ends with None (CPU)
        if build_hook:
            cmd = build_hook(cmd)
        fail_sub = os.environ.get(APPLY_FAIL_HW_ENV)
        if backend is not None and fail_sub and any(fail_sub in str(x) for x in cmd):
            # Cross-process forced hardware failure (#197): skip the real
            # encode so the CPU fallback is exercised deterministically on any
            # box. The journaled hwaccel_fallback warning + CPU retry below are
            # the production path, unchanged.
            rc, err = 1, "ffmpeg failed (forced by test env %s=%r)" % (APPLY_FAIL_HW_ENV, fail_sub)
        else:
            rc, err = run_encode_with_progress(cmd + ["-progress", prog_path], prog_path, item["id"],
                                               duration_s, enabled=prog_on)
        with open(os.path.join(ctx["logs"], item["id"] + ".ffmpeg.log"),
                  "a" if attempt_n else "w", encoding="utf-8") as fh:
            if attempt_n:
                fh.write("\n\n[retry on %s]\n" % ("CPU" if backend is None else backend))
            fh.write(" ".join(cmd) + "\n\n" + err)
        if rc != 0:
            if backend is None:
                return dict(base, status="rejected", failures=["ffmpeg failed: " + (err.strip().splitlines() or ["?"])[-1][:200]])
            warnings.append("hwaccel_fallback: %s encode failed (%s); retried on CPU" %
                            (backend, (err.strip().splitlines() or ["?"])[-1][:200]))
            continue
        base["encoder"] = encoder_for(item, st, sp, backend)
        base["hwaccel"] = backend or "off"
        out_size = os.path.getsize(tmp)
        ratio = out_size / float(item["size"])
        if item["rule"] == "E2" and out_size > (1 - st["min_saving"]) * item["size"]:
            if backend is not None:
                # #195 promised CPU fallback for any HW miss: a hardware
                # encode that misses the saving guard is retried in software
                # (a small x264 output can still pass where nvenc missed),
                # exactly like the >2x and probe-failure retries below.
                warnings.append("hwaccel_fallback: %s output is %.0f%% of source (need <= %.0f%%); retried on CPU" %
                                (backend, ratio * 100, (1 - st["min_saving"]) * 100))
                continue
            return dict(base, status="kept", warnings=warnings + w,
                        reason="size_guard: output %.0f%% of source (need <= %.0f%%)" % (
                            ratio * 100, (1 - st["min_saving"]) * 100))
        if item["class"] == "remux" and ratio > 1.05:
            w.append("remux_grew")
        if item["class"] == "reencode" and ratio > 1.0:
            w.append("size_grew")
            if ratio > 2.0 and not ctx["args"].accept_growth:
                if backend is not None:
                    warnings.append("hwaccel_fallback: %s output is %.1fx the source; retried on CPU" % (backend, ratio))
                    continue
                return dict(base, status="rejected", failures=["output is %.1fx the source; --accept-growth to apply" % ratio],
                            warnings=warnings + w)
        notes = restore_metadata(src, tmp, src_meta, None)
        shutil.copymode(src, tmp)
        tstat = io_.restore_times(tmp, times)
        hook = (_hooks(ctx) or {}).get("after_restore")
        if hook:
            hook(tmp)
        op = probe_json(ffprobe, tmp)
        if not op:
            if backend is not None:
                warnings.append("hwaccel_fallback: %s output probe failed; retried on CPU" % backend)
                continue
            return dict(base, status="rejected", failures=notes + ["output probe failed"])
        out_meta = exif_meta(tmp)
        with _phase(prog_on, "apply %s checks" % item["id"]):
            spk, opk = packets(ffprobe, src), packets(ffprobe, tmp)
            sfails = list(notes)
            try:
                sfails += structural_checks(ctx, item, st, src, tmp, sp, op, spk, opk)
            except (KeyError, ValueError) as e:  # a probe shape we did not expect is a failed check, never a pass
                sfails.append("structural check error: %r" % (e,))
            sv = cl.main_video(sp)
            fps = cl.parse_rate(sv.get("avg_frame_rate")) or 25.0
            auds = cl.streams(sp, "audio")
            sr = float(auds[0].get("sample_rate") or 48000) if auds else 48000.0
            prof = item.get("profile") or "compat"
            pix = {"yuv420p10le"} if (item["class"] == "reencode" and prof == "hevc" and (cl.bit_depth(sv) > 8 or cl.is_hdr(sv))) \
                else {"yuv420p", "yuvj420p"} if item["class"] == "reencode" else {sv.get("pix_fmt")}
            sctx = {"bwdif": ctx["bwdif"](item, sv), "expected_pix_fmts": pix,
                    "padded": item["class"] == "reencode" and (int(sv["width"]) % 2 or int(sv["height"]) % 2),
                    "bitmap": cl.BITMAP_SUBS, "drop_bitmap_subs": bool(side)}
            if item["class"] == "reencode":
                sctx["out_frame_flags"] = sc.frame_flags(ffprobe, tmp)
            if cl.is_hdr(sv) or cl.is_hdr(cl.main_video(op) or {}):
                sctx["src_hdr"], sctx["out_hdr"] = hdr_side_data(ffprobe, src), hdr_side_data(ffprobe, tmp)
            sfails += par.stream_parity(sp, op, sctx)
            mctx = {"container_changed": src_meta.get("File:FileType") != out_meta.get("File:FileType"),
                    "duration_tol": 1.0 / fps + 1152.0 / sr + 0.001,
                    "video_transcoded": item["class"] == "reencode", "padded": sctx["padded"],
                    "video_retagged": item["class"] == "remux" and sv.get("codec_tag_string") in ("hev1", "avc3"),
                    "audio_transcoded": any(cl.audio_action(x, st) != "copy" for x in auds),
                    "src_foreign": str(src_meta.get("File:FileType", "")).upper() not in QT_FAMILY}
            allowed_changes = []
            mfails, added = par.meta_parity(src_meta, out_meta, mctx, ctx["allowlist"],
                                            allowed_changes=allowed_changes)
            side_fails, side_done = extract_sidecars(ctx, src, sp, side, times) if side else ([], [])
        with _phase(prog_on, "apply %s apple-gate" % item["id"]):
            apple = apple_check(tmp, _hooks(ctx))
        if sfails or mfails or side_fails or apple["status"] == "FAIL":
            q = {"status": "not_run", "metrics": {}, "messages": ["item rejected by the earlier checks"]}
        else:
            ov_ = cl.main_video(op)
            with _phase(prog_on, "apply %s quality" % item["id"]):
                q = quality_hook(item, src, tmp, sp, op, st, ctx["logs"], ffmpeg=ffmpeg, plan_dir=ctx["plan_dir"],
                                 sample=ctx["args"].quality_sample, out_frames=opk[ov_["index"]]["n"],
                                 hooks=_hooks(ctx))
        failures = sfails + mfails + side_fails
        if apple["status"] == "FAIL":
            failures.append("apple_playable: " + apple["detail"])
        if q["status"] == "fail" or (q["status"] == "warn" and st.get("quality_warning_policy") != "warn"):
            failures.append("quality: " + "; ".join(q.get("messages", [])))
        elif q["status"] == "warn":
            w.append("quality warning: " + "; ".join(q.get("messages", [])))
        severe = q["status"] != "not_run" and qual.is_severe(q)
        if failures and backend is not None:
            warnings.append("hwaccel_fallback: %s output failed (%s); retried on CPU" %
                            (backend, failures[0][:200]))
            continue
        if backend is not None and severe:
            # #531: NVENC's VBR mode applies a default bitrate ceiling, so noisy video can land
            # below the severe quality floor with any -cq; a hardware encode is never shipped with
            # a SEVERE verdict under the warn policy - retry the item explicitly on the CPU.
            warnings.append("hwaccel_fallback: %s output is below the severe quality floor (%s); retried on CPU" %
                            (backend, "; ".join(q.get("messages", []))[:200]))
            continue
        warnings.extend(w)
        qm = q.get("metrics")
        if not isinstance(qm, dict):
            qm = {}
        qm["encoder"] = base.get("encoder")
        base.update({"verdicts": {"parity": "PASS" if not mfails else "FAIL",
                                  "structural": "PASS" if not sfails else "FAIL",
                                  "subtitle_sidecars": ("PASS" if not side_fails else "FAIL") if side else "n/a",
                                  "apple_playable": apple["status"] if apple["status"] != "skipped"
                                  else "skipped (%s)" % apple["detail"],
                                  "quality": q["status"] if q["status"] != "not_run" else "skipped (%s)" % q["messages"][0]},
                     "apple_playable_detail": apple["detail"],
                     "metrics": qm, "warnings": warnings, "times": tstat,
                     "tags_added": added[:50], "tags_allowed": allowed_changes})
        if failures:
            return dict(base, status="rejected", failures=failures)
        with _phase(prog_on, "apply %s commit" % item["id"]):
            return commit(ctx, item, base, src, target, tmp, backup, times, side, side_done)


def _link_new(tmp, final):
    """Place tmp at final without ever overwriting (hard link fails if final exists).

    When the filesystem cannot hard-link, the fallback copies through an
    exclusive create (open 'xb' fails if final exists), so a file created in
    the window can never be silently overwritten. Raises FileExistsError when
    the target exists (an OSError, so commit() still rolls the unit back).
    """
    try:
        os.link(tmp, final)
    except FileExistsError:
        raise
    except OSError:
        pass  # no hard links here (e.g. exFAT): exclusive copy below
    else:
        os.remove(tmp)
        return
    if os.path.lexists(final):
        raise FileExistsError("target exists: %s" % final)
    try:
        with open(tmp, "rb") as fi, open(final, "xb") as fo:
            shutil.copyfileobj(fi, fo, 1 << 20)
            fo.flush()
            os.fsync(fo.fileno())
    except FileExistsError:
        # created in the window between the link attempt and now: never overwrite it
        raise FileExistsError("target exists: %s" % final)
    except OSError:
        # WAL2 (#291): error mid-copy (ENOSPC, EIO, ...) left a partial
        # `final` behind - the old code only cleaned up on copystat failure.
        # Remove it so the next run/commit is not fooled by our own debris
        # (and the DoD "100% restaurado" holds on disk too).
        try:
            if os.path.lexists(final):
                os.remove(final)
        except OSError:
            pass
        raise
    try:
        shutil.copystat(tmp, final)
    except OSError:
        try:
            os.remove(final)
        except OSError:
            pass
        raise
    os.remove(tmp)


def commit(ctx, item, base, src, target, tmp, backup, times, side=(), side_done=()):
    """Commit the verified temp file. WAL (#225): the `committing` intention
    is journaled (flush + fsync) BEFORE the first placement. The parent
    pre-writes a coarse intention for every runnable item; here, right before
    the first placement, the record is emitted again (fsync) with the verified
    hashes of what is about to be placed (WAL3 #328): `target_sha256` and the
    `subtitle_sidecars` hashes. That prepared line is what lets undo verify an
    interrupted commit's outputs - beside included - instead of deleting them
    blindly when an orphan worker finishes the commit after the parent died.
    Direct unit-test callers without a cover set still get the same single
    record."""
    plan_dir = ctx["plan_dir"]
    replace = base["mode"] == "replace"
    covered = ctx.get("wal_covered") or ()
    root = ctx["plan"]["roots"][item["root"]]
    tgt_sha = io_.sha256_file(tmp)  # verified temp: same bytes as the placed target
    prepared = dict(base, status="committing", src_sha256=item.get("sha256"),
                    target_sha256=tgt_sha,
                    subtitle_sidecars=[[f, h] for f, h in side_done],
                    sidecar_paths=[os.path.join(root, g["name"])
                                   for g in item.get("subtitle_sidecars") or []],
                    sidecars_renamed=item.get("sidecars_renamed"))
    emit = ctx.get("emit") or (lambda rec: io_.append_journal(plan_dir, rec))
    emit(dict(prepared, tmp=tmp, sidecar_tmps=[t for t, _f, _g in side]))
    if item["id"] not in covered:
        base = prepared
    moved = False
    placed = []
    try:
        for t, final, _g in side:  # sidecars first: a failure here leaves the original in place
            _link_new(t, final)
            placed.append(final)
        if replace:
            os.makedirs(os.path.dirname(backup), exist_ok=True)
            if os.stat(os.path.dirname(backup)).st_dev == os.stat(os.path.dirname(src)).st_dev:
                os.rename(src, backup)
            else:  # cross-volume: verified copy first, the original is never deleted before it exists
                shutil.copy2(src, backup)
                io_.restore_times(backup, times)
                if io_.sha256_file(backup) != item["sha256"]:
                    os.remove(backup)
                    raise OSError("backup copy verification failed")
                os.remove(src)
            moved = True
            if io_.sha256_file(backup) != item["sha256"]:
                raise OSError("backup SHA-256 differs from the plan")
        _link_new(tmp, target)
    except OSError as e:
        if moved and not os.path.lexists(src) and os.path.exists(backup):
            os.rename(backup, src) if os.stat(os.path.dirname(backup)).st_dev == os.stat(os.path.dirname(src)).st_dev \
                else shutil.copy2(backup, src)
        for f in placed:  # only files this run created (never-overwrite above guarantees it)
            if os.path.lexists(f):
                os.remove(f)
        return dict(base, status="failed", failures=["commit failed, original restored: %s" % e])
    tstat = io_.restore_times(target, times)
    sidecars = []
    if replace and item.get("sidecars_renamed"):
        d = os.path.dirname(src)
        for old, new in item["sidecars_renamed"]:
            o, n = os.path.join(d, old), os.path.join(d, new)
            if os.path.isfile(o) and not os.path.lexists(n):
                os.rename(o, n)
                sidecars.append([old, new])
    return dict(base, status="done", src_sha256=item["sha256"], backup_sha256=item["sha256"] if backup else None,
                target_sha256=tgt_sha, times=tstat, sidecars=sidecars,
                subtitle_sidecars=[[f, h] for f, h in side_done], out_size=os.path.getsize(target))


# --------------------------------------------------------------------------- main
def quality_desc(r):
    """One-line per-item verdict for the summary and report.html (C05).

    Shows the item's FINAL status first: a rejected/refused/failed item never reads
    as plain `OK ...` even when its quality metrics alone passed (e.g. an exiftool
    restore note rejects an item whose SSIM was fine). Every FAIL verdict is listed.
    """
    v = r.get("verdicts") or {}
    m, q = r.get("metrics") or {}, v.get("quality", "?")
    if "remux_bit_exact" in m:
        desc = "remux stream hash %s" % ("equal" if m["remux_bit_exact"] else "DIFFERS")
    elif "ssim_mean" in m:
        desc = "SSIM %.4f PSNR-Y %.2f dB (1%% low %.2f) VMAF %s" % (
            m["ssim_mean"], m["psnr_y_mean"], m["psnr_y_p1"],
            ("%.1f" % m["vmaf_mean"]) if "vmaf_mean" in m else m.get("vmaf", "n/a"))
    else:
        desc = m.get("error", "")
    status = str(r.get("status", "?"))
    if status != "done":
        fails = sorted(k for k, vv in v.items() if vv == "FAIL")
        tag = " (%s)" % ", ".join("%s FAIL" % k for k in fails) if fails else ""
        return "%s%s - quality %s %s" % (status.upper(), tag, str(q).upper(), desc)
    return "%s %s" % (str(q).upper(), desc)


def build_quality_map(plan, records):
    """Plan item id -> report.html quality cell (C05, pure: no I/O, unit-tested).

    `records` are journal convert records (any status). Items with verdicts show
    `quality_desc` (final status first); refused/failed/rejected-before-measure show
    `STATUS: reason`; items the run never processed show `n/a (class X)` for
    never-touch classes and `not run` for convertible ones.
    """
    latest = {}
    for r in records:
        if r.get("op", "convert") == "convert" and r.get("id") is not None:
            latest[r["id"]] = r
    qmap = {}
    for it in plan["items"]:
        r = latest.get(it["id"])
        if r is None:
            qmap[it["id"]] = ("n/a (class %s)" % it["class"] if it["class"] not in ("remux", "reencode")
                              else "not run")
        elif r.get("verdicts"):
            qmap[it["id"]] = quality_desc(r)
        else:
            why = (r.get("failures") or [r.get("reason", "")])[0]
            qmap[it["id"]] = "%s: %s" % (str(r.get("status", "?")).upper(), str(why)[:200])
    return qmap


def refresh_report_html(plan_dir, plan):
    """Re-render report.html with the per-item quality verdicts (C05). Never touches plan.json."""
    recs = io_.latest_convert_records(plan_dir)
    qmap = build_quality_map(plan, recs)
    # C05-15: final outcomes in the summary block (Unmanic per-file flow).
    terminal = {}
    for r in recs:
        terminal[r.get("status", "?")] = terminal.get(r.get("status", "?"), 0) + 1
    html_text, _ = sc.render_report_html(plan, qmap, terminal)
    with open(os.path.join(plan_dir, "report.html"), "w", encoding="utf-8") as fh:
        fh.write(html_text + "\n")


def quality_summary(plan_dir):
    """The quality section of the apply summary: every item with its verdict; WARN lines are never hidden."""
    rows = [r for r in io_.latest_convert_records(plan_dir) if r.get("verdicts")]
    if not rows:
        return
    log("quality (thresholds PROVISIONAL, calibrated in audit A03; details in quality.csv):")
    warns = 0
    for r in rows:
        log("  [%s] %s  %s" % (r["id"], quality_desc(r), r["src"]))
        for w in r.get("warnings") or []:
            if w.startswith("quality warning"):
                warns += 1
                log("      WARN " + w[len("quality warning: "):])
    log("quality warnings: %d item(s)%s" % (warns, " - applied anyway (D4); originals are in the backup" if warns else ""))


def parse_args(argv):
    ap = argparse.ArgumentParser(description="media-convert apply (dry-run unless --apply)",
                                 allow_abbrev=False)  # #287
    ap.add_argument("plan")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--output", choices=["replace", "beside"])
    ap.add_argument("--backup-dir")
    ap.add_argument("--accept-growth", action="store_true")
    ap.add_argument("--skip-growth-risk", action="store_true",
                    help="skip re-encode items whose forecast range may exceed the 2.0x "
                         "growth guard (estimate by source codec; they stay untouched)")
    ap.add_argument("--max-new-bytes", type=int, default=None, metavar="SIZE",
                    help="budgeted run: stop cleanly between items once this run has added "
                         "SIZE new bytes (converted outputs); re-run to continue from the plan")
    ap.add_argument("--release-backup", action="store_true",
                    help="separate permanent step: delete the backup originals of finished items "
                         "(dry-run by default, needs --yes --confirm TOKEN)")
    ap.add_argument("--allow-warned", "--allow-warnings", "--include-warned",
                    dest="allow_warned", action="store_true",
                    help="--release-backup: also release items that carry a quality warning")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--confirm")
    ap.add_argument("--quality-sample", type=int, default=0, metavar="N",
                    help="opt-in: compare only N segments of 10 s instead of every frame")
    ap.add_argument("--hwaccel", choices=hw.CHOICES, default=None,
                    help="opt-in hardware encoder (default: the plan setting; CPU 'off' unless scan used --hwaccel); "
                         "any hardware failure falls back to CPU automatically")
    ap.add_argument("--ffmpeg")
    ap.add_argument("--ffprobe")
    ap.add_argument("--progress", choices=["on", "off"], default="on",
                    help="stderr progress counters (i/N per item, %% intra-encode, phase heartbeats); 'off' silences stderr, journal/stdout identical either way")
    ap.add_argument("--jobs", type=int, default=1, metavar="N",
                    help="convert N items in parallel processes (default 1 = serial); outputs identical for any N")
    ap.add_argument("--gpu-jobs", type=int, default=1, metavar="N",
                    help="--hwaccel hybrid: GPU worker count (default 1); CPU workers use --jobs")
    ap.add_argument("--hybrid-route", choices=["off", "large"], default="off",
                    help="--hwaccel hybrid: route large frames (>=1080p or >=100 MiB source) to "
                         "GPU and small ones to CPU; off = one shared queue for both pools")
    a = ap.parse_args(argv)
    if a.jobs is None:
        a.jobs = 1
    if a.jobs < 1:
        ap.error("--jobs must be >= 1")
    if a.gpu_jobs is None:
        a.gpu_jobs = 1
    if a.gpu_jobs < 1:
        ap.error("--gpu-jobs must be >= 1")
    if a.max_new_bytes is not None and a.max_new_bytes < 0:
        ap.error("--max-new-bytes must be >= 0")
    return a


# --------------------------------------------------------------------------- parallel items (C-PAR2 #163)
_RESULT_POLL_S = 0.05  # Future.result() slice: prompt Ctrl+C even where the
# platform wait is not directly interruptible, and the drain order is unchanged
# (results are consumed in submission order).


def _ignore_sigint():
    """Pool-worker initializer (spawn-safe: module-level, no closures).

    Ctrl+C stops the parent run, never a worker: a worker killed by SIGINT
    would print a traceback on the shared stderr and wedge the parent in
    shutdown(wait=True). Workers exit when the parent cancels the pool; a
    daemon thread ends them when the parent itself dies abruptly (see
    _watch_parent, #445).
    """
    global _WORKER_PROCESS
    _WORKER_PROCESS = True
    for name in ("SIGINT", "SIGBREAK"):
        try:
            signal.signal(getattr(signal, name), signal.SIG_IGN)
        except (AttributeError, OSError, ValueError):
            pass
    _watch_parent()


def _watch_parent():
    """Daemon thread: end this pool worker when its parent process dies.

    Pool workers block on the call queue, so a killed parent (SIGKILL,
    os._exit, Windows TerminateProcess) leaves them blocked forever as
    orphans (POOL-ORPHANS-WIN #445, seen on native Windows after a killed
    apply.py). multiprocessing.parent_process().sentinel (3.8+) becomes ready
    when the parent exits - a pipe fd on POSIX fork/spawn, a process handle on
    Windows - so a daemon thread waits on it and exits the worker with
    os._exit. Daemon matters: normal pool shutdown ends the worker while the
    parent is still alive and must not wait on this thread. An encode in
    progress is abandoned with the worker; WAL recovery accepts either
    outcome (#383).
    """
    try:
        import multiprocessing as _mp
        import threading as _th
        parent = _mp.parent_process()
        sentinel = getattr(parent, "sentinel", None) if parent is not None else None
        if sentinel is None:
            return
    except Exception:
        return

    def _wait():
        try:
            from multiprocessing.connection import wait as _mp_wait
            _mp_wait([sentinel])
        except Exception:
            return
        _kill_active_encoders()  # no ffmpeg orphan when the worker dies (#450)
        os._exit(1)

    try:
        _th.Thread(target=_wait, name="pool-parent-watch", daemon=True).start()
    except Exception:
        return


def _pool(workers):
    """A process pool, or None when workers <= 1 (serial path, same results)."""
    if workers is not None and workers > 1:
        return cf.ProcessPoolExecutor(max_workers=workers,
                                      initializer=_ignore_sigint)
    return None


_KILL_MID_RUNNING_TIMEOUT_S = 240  # test seam only: bound the wait below


def _pool_result(fut, kill_mid=None, kill_ready=None):
    """Future.result() in short slices so Ctrl+C stays prompt; order is unchanged.

    kill_mid (WAL2 #291): an id prefix watched while this future is pending -
    when set, the parent os._exit(1)s mid-encode (no cleanup, like SIGKILL)
    instead of draining to the terminal record. The kill waits until the
    future is actually running AND kill_ready() is true (the watched item's
    tmp exists on disk): on spawn platforms (Windows/macOS) fut.running()
    becomes true while the worker still hashes the source / runs exiftool
    before creating the tmp (C-WAL2 failed deterministically on Windows even
    after waiting for running alone).
    """
    import time as _t
    _wait_start = None
    while True:
        try:
            return fut.result(timeout=_RESULT_POLL_S)
        except cf.TimeoutError:
            if kill_mid and not fut.done():
                if fut.running() and (kill_ready is None or kill_ready()):
                    sys.stderr.write(
                        "media-convert apply: KILL_MID seam fired for item %s "
                        "(mid-encode, os._exit(1))\n" % kill_mid)
                    sys.stderr.flush()
                    os._exit(1)
                if _wait_start is None:
                    _wait_start = _t.monotonic()
                elif _t.monotonic() - _wait_start > _KILL_MID_RUNNING_TIMEOUT_S:
                    sys.stderr.write(
                        "media-convert apply: KILL_MID worker timeout for item %s "
                        "(never became ready, os._exit(1))\n" % kill_mid)
                    sys.stderr.flush()
                    os._exit(1)  # worker never started: die loudly, not silently
            continue


def _apply_worker(payload, item):
    """Process-pool entry point (module-level, spawn-safe: only picklable args).

    Rebuilds the run context from plain data (the bwdif lambda is pure
    settings logic, rebuilt here). The parent pre-writes every runnable
    item's `committing` intention, so the worker never touches the journal:
    commit() skips re-emitting (wal_covered) and only the terminal record is
    returned. Test seams are off (hooks None): HOOKS apply only to --jobs 1.
    `payload["hwaccel"]` (hybrid pools only) forces this worker's backend:
    a backend name for the GPU pool, "off" for the CPU pool.
    """
    import argparse as _argparse
    a = _argparse.Namespace(**payload["args"])
    if payload.get("hwaccel") is not None:
        a.hwaccel = payload["hwaccel"]
    st = payload["settings"]
    ctx = {"plan": payload["plan"], "settings": st, "args": a, "dry": payload["dry"],
           "plan_dir": payload["plan_dir"], "ffmpeg": payload["ffmpeg"],
           "ffprobe": payload["ffprobe"], "logs": payload["logs"],
           "allowlist": payload["allowlist"], "progress": payload["progress"],
           "hooks": None,
           "wal_covered": set(payload["covered"]),
           "tmp_info": payload.get("tmp_info") or {},
           "bwdif": lambda item, sv: item["class"] == "reencode" and cl.is_interlaced(sv) and
           st["deinterlace"] == "bwdif"}
    try:
        rec = process(ctx, item)
    except Exception as e:  # never leave a half state silent: journal and go on
        plan, root = payload["plan"], item.get("root", 0)
        src = os.path.join(plan["roots"][root], item.get("src", ""))
        rec = {"op": "convert", "id": item["id"], "src": src, "status": "failed",
               "failures": [repr(e)]}
    return rec


# --------------------------------------------------------------------------- hybrid CPU/GPU (CONV-HYBRID #598)
# `--hwaccel hybrid` runs two worker pools (CPU `--jobs`, GPU `--gpu-jobs`)
# pulling items from ONE shared queue, writing ONE journal under ONE lock.
# Each item is routed to a pool (optional `--hybrid-route large`: large frames
# to GPU, small to CPU; off = any pool takes the next item), keeps the same
# quality gates and CPU fallback as a single-backend run, and records its
# backend in the journal (`hwaccel`: backend name or "off"). Without a usable
# GPU backend the run behaves exactly as CPU-only.
HYBRID_GPU_MIN_PIXELS = 1920 * 1080
HYBRID_GPU_MIN_BYTES = 100 * 1024 * 1024


def hybrid_route(item, route):
    """'gpu'/'cpu' for --hybrid-route large, else None (any pool may take it)."""
    if route != "large":
        return None
    v = item.get("video") or {}
    try:
        w = int(v.get("width") or 0)
        h = int(v.get("height") or 0)
    except (TypeError, ValueError):
        w = h = 0
    if w * h >= HYBRID_GPU_MIN_PIXELS:
        return "gpu"
    try:
        size = int(item.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    return "gpu" if size >= HYBRID_GPU_MIN_BYTES else "cpu"


def hybrid_item_backend(item, gpu_backend, route):
    """Backend for one item in a serial/budget hybrid run: GPU backend for GPU
    items, None (CPU) for CPU items. Without a GPU backend everything is CPU."""
    if gpu_backend is None:
        return None
    return gpu_backend if hybrid_route(item, route) != "cpu" else None


def _ctx_with_backend(ctx, backend):
    """Copy of ctx whose args force `backend` (None -> explicit CPU 'off')."""
    import argparse as _argparse
    args = _argparse.Namespace(**vars(ctx["args"]))
    args.hwaccel = backend or "off"
    out = dict(ctx)
    out["args"] = args
    return out


def _hybrid_pools(payload, runnable, gpu_backend, cpu_workers, gpu_workers, route):
    """Run `runnable` on a CPU pool and a GPU pool pulling from ONE queue.

    Returns results in plan order (None where a pool failure left the item
    unprocessed, so the caller can retry it serially). Both pools share the
    parent's journal (one lock in convio.append_journal); terminal records are
    written by the parent in plan order after the run, like the single-pool
    path, so the journal is identical for any worker counts.
    """
    from collections import deque
    import concurrent.futures as cf
    results = [None] * len(runnable)
    if not runnable:
        return results
    gpu_pool = cf.ProcessPoolExecutor(max_workers=gpu_workers, initializer=_ignore_sigint)
    cpu_pool = cf.ProcessPoolExecutor(max_workers=cpu_workers, initializer=_ignore_sigint)
    payload_gpu = dict(payload, hwaccel=gpu_backend)
    payload_cpu = dict(payload, hwaccel="off")
    pending = deque(range(len(runnable)))
    gpu_slots, cpu_slots = gpu_workers, cpu_workers
    inflight = {}  # future -> (position, "gpu"|"cpu")

    def submit(pos, which):
        nonlocal gpu_slots, cpu_slots
        pool = gpu_pool if which == "gpu" else cpu_pool
        pay = payload_gpu if which == "gpu" else payload_cpu
        fut = pool.submit(_apply_worker, pay, runnable[pos])
        inflight[fut] = (pos, which)
        if which == "gpu":
            gpu_slots -= 1
        else:
            cpu_slots -= 1

    def choose(pos):
        want = hybrid_route(runnable[pos], route)
        if want == "gpu":
            return "gpu" if gpu_slots > 0 else None
        if want == "cpu":
            return "cpu" if cpu_slots > 0 else None
        if gpu_slots > 0:
            return "gpu"
        if cpu_slots > 0:
            return "cpu"
        return None

    def shutdown(cancel=False):
        for pool in (gpu_pool, cpu_pool):
            try:
                if cancel:
                    pool.shutdown(wait=False, cancel_futures=True)
                else:
                    pool.shutdown(wait=True)
            except Exception:
                pass

    cancelled = False
    try:
        while pending or inflight:
            filled = True
            while filled and pending:
                filled = False
                for i, pos in enumerate(pending):
                    which = choose(pos)
                    if which is not None:
                        submit(pos, which)
                        del pending[i]
                        filled = True
                        break
            if not inflight:
                break
            done, _ = cf.wait(list(inflight), timeout=_RESULT_POLL_S,
                              return_when=cf.FIRST_COMPLETED)
            for fut in done:
                pos, which = inflight.pop(fut)
                try:
                    results[pos] = fut.result()
                except Exception as e:
                    results[pos] = {"op": "convert", "id": runnable[pos]["id"],
                                    "src": runnable[pos]["src"], "status": "failed",
                                    "failures": [repr(e)]}
                    raise
                if which == "gpu":
                    gpu_slots += 1
                else:
                    cpu_slots += 1
    except KeyboardInterrupt:
        cancelled = True
        shutdown(cancel=True)
        raise
    except Exception:
        cancelled = True
        shutdown(cancel=True)
        return results
    finally:
        if not cancelled:
            shutdown(cancel=False)
    return results


# --------------------------------------------------------------------------- write-ahead journal (WAL, #225)
# Every runnable item's `committing` intention is appended (flush + fsync)
# BEFORE any encode/mutation, in plan order, for any --jobs N; the terminal
# record follows in plan order. A kill/Ctrl+C mid-run leaves `committing`
# lines without a terminal: undo.py restores those items, and a re-run
# retries the untouched ones while refusing the touched ones until undo.py
# runs. Covered intentions are compacted away at the end, so a complete
# journal holds exactly the terminal records in plan order, identical for
# any N.
KILL_AFTER_ENV = "MEDIA_CONVERT_APPLY_KILL_AFTER"
RELEASE_KILL_AFTER_ENV = "MEDIA_CONVERT_RELEASE_KILL_AFTER"
# WAL2 (#291): kill DURING one item's encode, not after its terminal.
# MEDIA_CONVERT_APPLY_KILL_MID=<id-prefix> makes the parent os._exit(1) while
# the named item's encode is still running: with --jobs 1 the parent waits on
# the worker future in short slices, so it can die mid-encode (the worker's
# tmp + the pre-written intention are left behind, like a real SIGKILL); with
# --jobs N the drain loop is shared, so the same seam fires there too. Prefix
# match keeps the harness stable if ids gain suffixes. Harness rule: the kill
# run must log to a FILE, never capture pipes - the surviving pool workers
# inherit them and communicate() would hang on EOF.


def uncovered_committing(records):
    """id -> last `committing` record with no later terminal record (journal order)."""
    terms = io_.TERMINAL_STATUSES
    pend = {}
    for r in records:
        if r.get("op") == "convert" and r.get("id") is not None:
            if r.get("status") == "committing":
                pend[r["id"]] = r
            elif r.get("status") in terms:
                pend.pop(r["id"], None)
        elif r.get("op") == "undo" and r.get("status") == "undone":
            pend.pop(r.get("id"), None)
    return pend


def commit_evidence(root, item, crec):
    """Why an uncovered `committing` intention needs undo first (None = untouched).

    Only cheap existence stats: the item was interrupted mid-commit when its
    target, its backup, or a planned sidecar output exists (or its source is
    gone in replace mode). In replace mode with `target == src` (an .mp4
    replaced in place) the target path always exists because it IS the source:
    existence proves nothing, so untouched vs committed is decided from the
    backup and the source's SHA-256 against the journaled `src_sha256`.
    """
    src, target = crec.get("src"), crec.get("target")
    same = bool(src and target and src == target)
    if target and not same and os.path.lexists(target):
        return "converted file present: %s" % target
    if crec.get("mode") == "replace":
        if crec.get("backup") and os.path.lexists(crec["backup"]):
            return "backup present: %s" % crec["backup"]
        if same:
            sha = crec.get("src_sha256")
            if not sha or not src or not os.path.isfile(src) or io_.sha256_file(src) != sha:
                return "source changed or missing: %s" % src
        elif src and not os.path.lexists(src):
            return "original is gone: %s" % src
    for g in item.get("subtitle_sidecars") or []:
        sp_ = os.path.join(root, g["name"])
        if os.path.lexists(sp_):
            return "subtitle sidecar present: %s" % sp_
    for tp in io_.owned_tmp_paths(crec):
        return "temporary encode file present: %s" % tp
    return None


def kill_after():
    """Test-only seam: kill the process after N journaled terminals. Unset/invalid = None (off)."""
    raw = os.environ.get(KILL_AFTER_ENV)
    if raw is None or not raw.strip():
        return None
    try:
        return max(0, int(raw))
    except ValueError:
        return None


def release_kill_after():
    """Test-only seam: kill the process during --release-backup after N backup removals."""
    raw = os.environ.get(RELEASE_KILL_AFTER_ENV)
    if raw is None or not raw.strip():
        return None
    try:
        return max(0, int(raw))
    except ValueError:
        return None


def _size_str(n):
    n = float(n)
    for unit, div in (("GiB", 1 << 30), ("MiB", 1 << 20), ("KiB", 1 << 10)):
        if abs(n) >= div or unit == "KiB":
            return "%.1f %s" % (n / div, unit)
    return "%d B" % int(n)


def _release_warning_reasons(rec):
    """Blocking release warnings only: quality, parity or structure.

    Growth warnings (`size_grew`, `remux_grew`) and encoder fallback notes say
    nothing about quality and stay informational.
    """
    reasons = []
    for w in rec.get("warnings") or []:
        s = str(w)
        low = s.lower()
        if low.startswith("quality warning") or low.startswith("parity") \
                or low.startswith("structural") or low.startswith("structure"):
            reasons.append(s)
    v = rec.get("verdicts") or {}
    q = v.get("quality")
    if q in ("warn", "fail") and not any("quality" in x.lower() for x in reasons):
        reasons.append("quality warning: verdict %s" % q)
    for key, label in (("parity", "parity"), ("structural", "structure")):
        val = v.get(key)
        if val not in (None, "PASS", "n/a") and not any(label in x.lower() for x in reasons):
            reasons.append("%s warning: verdict %s" % (label, val))
    return reasons


def _release_warning_group(reasons):
    low = " ".join(reasons).lower()
    if "quality" in low:
        return "quality warning"
    if "parity" in low:
        return "parity warning"
    if "structural" in low or "structure" in low:
        return "structure warning"
    return "warning"


def release_backup(a):
    """Permanently delete the backup originals of finished conversions (separate step).

    Dry-run by default: lists eligible items and prints a confirmation token.
    An original is released only when the journal says `done`, the converted
    target exists with its journaled SHA-256, the backup still matches the
    source SHA-256, and the item has no quality, parity or structure warning
    (warned items need --allow-warned/--include-warned); `size_grew` is
    informational. Only journaled backups are candidates; stray files are
    never touched. Each release is journaled (`releasing`) BEFORE the backup is
    removed, then `released`, so a kill leaves a state undo can explain and the
    converted file is never lost.
    """
    ml.refuse_if_photos_library(a.plan, what="plan dir")
    plan_path = os.path.join(a.plan, "plan.json") if os.path.isdir(a.plan) else a.plan
    plan_dir = os.path.dirname(os.path.abspath(plan_path))
    ml.refuse_if_photos_library(plan_dir, what="plan dir")
    if not os.path.isdir(plan_dir):
        print("REFUSED: plan dir not found: %s" % plan_dir, file=sys.stderr)
        return 2
    recs = io_.read_journal(plan_dir)
    state = io_.item_state(recs)
    rel = io_.release_states(recs)
    latest = {}
    for r in recs:
        if r.get("op") == "convert" and r.get("id") is not None \
                and r.get("status") in io_.TERMINAL_STATUSES:
            latest[r["id"]] = r
    only = {str(x) for x in a.only.split(",")} if a.only else None
    problems, notes, cands = [], [], []
    skipped_warn = {}
    size_grew_info = 0
    matched_only = set()
    for rid, rec in sorted(latest.items(), key=lambda kv: str(kv[0])):
        rid_s = str(rid)
        if only is not None and rid_s not in only:
            continue
        if only is not None:
            matched_only.add(rid_s)
        if state.get(rid) != "done" or rec.get("status") != "done":
            if only is not None:
                problems.append("item %s is not a finished conversion (status %s), never released"
                                % (rid_s, state.get(rid) or rec.get("status")))
            continue
        if rec.get("mode") != "replace":
            if only is not None:
                problems.append("item %s has no backup (mode %s), nothing to release"
                                % (rid_s, rec.get("mode")))
            continue
        backup, target = rec.get("backup"), rec.get("target")
        rst = rel.get(rid)
        if rst:
            if rst.get("status") == "released":
                notes.append("already released: %s" % rid_s)
                continue
            if rst.get("status") == "releasing" and not (backup and os.path.lexists(backup)):
                notes.append("already released by an interrupted release (backup gone, converted file kept): %s"
                             % rid_s)
                continue
        if not target or not os.path.isfile(target) or ml.is_in_photos_library(target):
            problems.append("converted target is missing or invalid, backup kept: %s" % target)
            continue
        tsha = rec.get("target_sha256")
        if not tsha or io_.sha256_file(target) != tsha:
            problems.append("converted target changed since conversion, backup kept: %s" % target)
            continue
        if not backup or not os.path.isfile(backup) or ml.is_in_photos_library(backup):
            problems.append("backup is missing or invalid, never released: %s" % backup)
            continue
        ssha = rec.get("src_sha256")
        if not ssha or io_.sha256_file(backup) != ssha:
            problems.append("backup changed since conversion, never released: %s" % backup)
            continue
        reasons = _release_warning_reasons(rec)
        if reasons and not a.allow_warned:
            group = _release_warning_group(reasons)
            skipped_warn[group] = skipped_warn.get(group, 0) + 1
            continue
        if "size_grew" in [str(w) for w in rec.get("warnings") or []]:
            size_grew_info += 1
        cands.append(rec)
    if only is not None:
        for oid in sorted(only - matched_only):
            if oid not in {str(k) for k in latest}:
                problems.append("not in the journal: %s" % oid)
    total_size = 0
    for rec in cands:
        try:
            total_size += os.path.getsize(rec["backup"])
        except OSError:
            pass
    print("backup originals recorded in the journal and still intact: %d (%s)"
          % (len(cands), _size_str(total_size)))
    for group in sorted(skipped_warn):
        print("  skipped: %d item(s) %s (use --include-warned to release them)"
              % (skipped_warn[group], group))
    if size_grew_info:
        print("  note: size_grew on %d item(s) (information only; not a quality warning)"
              % size_grew_info)
    for rec in cands:
        print("  [%s] %s" % (rec["id"], rec["backup"]))
    for n in notes:
        print("  note: " + n)
    if problems:
        print("REFUSED - nothing was released:")
        for p in problems:
            print("  " + p)
        return 1
    if not cands:
        print("nothing to release")
        return 1 if skipped_warn else 0
    token = hashlib.sha256(("release-backup\n" + "\n".join(
        "%s %s %s" % (r["id"], r.get("backup"), r.get("src_sha256")) for r in cands)).encode(
            "utf-8", "surrogateescape")).hexdigest()[:8]
    print("PERMANENT DELETION - backup originals will be removed; converted files stay. "
          "Confirmation token: %s" % token)
    if not a.yes or a.dry_run:
        print("Not released. To release, re-run with --yes --confirm %s" % token)
        return 2
    given = a.confirm
    if given is None and sys.stdin.isatty():
        given = input("Type the token to confirm: ").strip()
    if given != token:
        print("REFUSED: missing or wrong confirmation token. Nothing was released.")
        return 1
    kill_n = release_kill_after()
    removed_n = 0
    for rec in cands:
        base = {"op": "release", "id": rec["id"], "status": "releasing",
                "src": rec.get("src"), "target": rec.get("target"), "backup": rec.get("backup"),
                "src_sha256": rec.get("src_sha256"), "target_sha256": rec.get("target_sha256")}
        io_.append_journal(plan_dir, base)
        os.remove(rec["backup"])
        bdir = rec.get("backup_root")
        if bdir:
            stop = os.path.dirname(bdir) if os.path.basename(bdir) == "media-convert-backup" else bdir
            io_.remove_if_empty_upto(os.path.dirname(rec["backup"]), stop)
        removed_n += 1
        if kill_n and removed_n >= kill_n:
            os._exit(1)
        io_.append_journal(plan_dir, dict(base, status="released"))
    print("released %d backup original(s) (%s); converted files kept; undo can no longer restore them"
          % (len(cands), _size_str(total_size)))
    return 0


def _kill_hit(done_n):
    """os._exit (no cleanup, like SIGKILL) once the kill budget is spent."""
    want = kill_after()
    if want is not None and done_n >= want:
        os._exit(1)


def main(argv=None):
    ml.fix_stdio()
    a = parse_args(sys.argv[1:] if argv is None else argv)
    if a.release_backup:
        if a.dry_run and a.yes:
            print("use either --dry-run or --yes", file=sys.stderr)
            return 2
        return release_backup(a)
    if a.apply and a.dry_run:
        print("use either --apply or --dry-run", file=sys.stderr)
        return 2
    # SEC-CORE-04 (#393): refuse a plan dir/--backup-dir inside a Photos library
    # before even reading plan.json (the per-item checks still guard each path).
    ml.refuse_if_photos_library(a.plan, what="plan dir")
    if getattr(a, "backup_dir", None):
        ml.refuse_if_photos_library(a.backup_dir, what="--backup-dir")
    plan_path = os.path.join(a.plan, "plan.json") if os.path.isdir(a.plan) else a.plan
    plan_dir = os.path.dirname(os.path.abspath(plan_path))
    with open(plan_path, encoding="utf-8") as fh:
        plan = json.load(fh)
    st = plan["settings"]
    if a.output and a.output != st["output"]:
        print("REFUSED: plan was made with --output %s; targets depend on it, run scan again" % st["output"], file=sys.stderr)
        return 2
    want_hw = a.hwaccel or st.get("hwaccel") or hw.OFF
    if a.hybrid_route != "off" and want_hw != hw.HYBRID:
        print("--hybrid-route requires --hwaccel hybrid", file=sys.stderr)
        return 2
    if a.gpu_jobs != 1 and want_hw != hw.HYBRID:
        print("--gpu-jobs requires --hwaccel hybrid", file=sys.stderr)
        return 2
    ffmpeg = a.ffmpeg or os.environ.get("MEDIA_CONVERT_FFMPEG") or "ffmpeg"
    ffprobe = a.ffprobe or os.environ.get("MEDIA_CONVERT_FFPROBE") or "ffprobe"
    for tool in (ffmpeg, ffprobe, "exiftool"):
        if not shutil.which(tool):
            print("required tool not found: " + tool, file=sys.stderr)
            return 2
    now_v = sc.tool_versions(ffmpeg, ffprobe)
    for k in ("ffmpeg", "ffprobe", "exiftool", "libx264", "libx265"):
        if now_v.get(k) != plan["tool_versions"].get(k):
            print("REFUSED (stale plan): tool %s is %r, plan was made with %r; run scan again" % (
                k, now_v.get(k), plan["tool_versions"].get(k)), file=sys.stderr)
            return 2
    dry = not a.apply
    prog_on = getattr(a, "progress", "on") == "on"
    ctx = {"plan": plan, "settings": st, "args": a, "dry": dry, "plan_dir": plan_dir, "ffmpeg": ffmpeg,
           "ffprobe": ffprobe, "logs": os.path.join(plan_dir, "logs"), "allowlist": par.load_allowlist(),
           "progress": prog_on,
           "bwdif": lambda item, sv: item["class"] == "reencode" and cl.is_interlaced(sv) and st["deinterlace"] == "bwdif"}
    records = io_.read_journal(plan_dir)
    state = io_.item_state(records)
    pending = uncovered_committing(records)
    only = set(a.only.split(",")) if a.only else None
    if a.accept_growth and a.skip_growth_risk:
        print("use either --accept-growth or --skip-growth-risk", file=sys.stderr)
        return 2
    todo = [i for i in plan["items"] if i["class"] in ("remux", "reencode") and (not only or i["id"] in only)]
    counts, done_n, shown_n = {}, 0, 0
    if a.skip_growth_risk:
        # #597: skip before encoding the items whose forecast range may trip
        # the >2.0x growth guard; they stay untouched and pending for a later
        # run (--accept-growth or without this flag).
        fc = sc.ensure_growth_forecast(plan)
        plan_profile = (plan.get("settings") or {}).get("profile") or "compat"
        skipped = [i for i in todo if sc.growth_risk_item(i, fc, plan_profile)]
        if skipped:
            skip_ids = {i["id"] for i in skipped}
            todo = [i for i in todo if i["id"] not in skip_ids]
            counts["skipped-growth"] = len(skipped)
            log("growth guard forecast: skipped %d item(s) whose forecast range may exceed 2.0x "
                "(--skip-growth-risk; not encoded)" % len(skipped))
    log("%s: %d candidate item(s)" % ("DRY-RUN (nothing is written; use --apply)" if dry else "APPLY", len(todo)))
    if dry:
        for line in sc.growth_forecast_lines(plan, accept_growth=a.accept_growth,
                                             skip_growth_risk=a.skip_growth_risk):
            log(line)
    fail_after = apply_fail_after()
    jobs = getattr(a, "jobs", 1) or 1
    if a.max_new_bytes is not None:
        if dry:
            log("note: --max-new-bytes is a budget for --apply; dry-run lists every candidate")
        else:
            jobs = 1  # a budgeted run must stop between items, one at a time
    hybrid_gpu = None
    hybrid_mode = False
    if want_hw == hw.HYBRID:
        seam_gpu = os.environ.get("MEDIA_CONVERT_HYBRID_GPU_BACKEND")
        if seam_gpu == "none":
            hybrid_gpu = None  # test seam: simulate a machine without a usable GPU
        elif seam_gpu in hw.BACKENDS:
            hybrid_gpu = seam_gpu
        else:
            hybrid_gpu = hw.resolve_hybrid(ffmpeg, "compat") or \
                hw.resolve_hybrid(ffmpeg, "hevc")
        if hybrid_gpu is None:
            log("hybrid: no usable GPU backend on this machine - running CPU only")
            a.hwaccel = hw.OFF  # behave exactly as a CPU-only single-backend run
        else:
            hybrid_mode = True
            log("hybrid: GPU backend %s with %d GPU worker(s), %d CPU worker(s)%s"
                % (hybrid_gpu, a.gpu_jobs, jobs,
                   ", routing large frames to GPU" if a.hybrid_route == "large" else ""))
    ctx["hooks"] = HOOKS  # serial seams; pool workers rebuild their own ctx with hooks None
    # Shared triage (WAL, #225): the same --limit, skipped-done and
    # committing rules for the serial loop and for Phase A, in plan order.
    # Committing items with mutation evidence are refused until undo.py
    # restores them; untouched ones are retried under their old intention.
    runnable = []
    for item in todo:
        if a.limit is not None and len(runnable) >= a.limit:
            break
        s = state.get(item["id"])
        if s in ("done", "kept"):
            counts["skipped-done"] = counts.get("skipped-done", 0) + 1
            continue
        if s == "committing" and item["id"] in pending:
            why = commit_evidence(plan["roots"][item["root"]], item, pending[item["id"]])
            if why:
                log("[%s] REFUSED: an earlier run was interrupted while committing (%s); "
                    "restore it with undo.py %s, then re-run" % (item["id"], why, plan_dir))
                counts["refused"] = counts.get("refused", 0) + 1
                continue
        runnable.append(item)
    # WAL (#225): one `committing` intention per runnable item, durable
    # (flush + fsync) BEFORE any encode/mutation, in plan order, for any
    # --jobs N. Items already covered by an interrupted run reuse it.
    # SEC-CORE-08: every runnable item gets a fresh unique temp path that is
    # journaled in the intention BEFORE the encode, so undo can sweep only
    # our own recorded regular-file temp (never a fixed suffix by name).
    covered = set(pending)
    tmp_info = {}
    budget_mode = (not dry and a.max_new_bytes is not None)

    def prepare_budget_item(item):
        """Journal one item's `committing` intention just before its encode."""
        old = pending.get(item["id"])
        if old is not None:
            for t in io_.owned_tmp_paths(old):
                try:
                    os.remove(t)
                except OSError:
                    pass
        info = io_.new_item_tmp_info(plan, item)
        tmp_info[item["id"]] = info
        if old is not None:
            io_.append_journal(plan_dir, dict(old, tmp=info["tmp"],
                                              sidecar_tmps=info["sidecar_tmps"],
                                              time=io_.now()))
            return
        if item["id"] in covered:
            return
        root = plan["roots"][item["root"]]
        base = commit_base(plan, st, a, item)
        base["sidecar_paths"] = [os.path.join(root, g["name"])
                                 for g in item.get("subtitle_sidecars") or []]
        base["sidecars_renamed"] = item.get("sidecars_renamed")
        io_.append_journal(plan_dir, dict(base, status="committing",
                                          tmp=info["tmp"], sidecar_tmps=info["sidecar_tmps"]))
        covered.add(item["id"])

    if not dry and not budget_mode:
        for item in runnable:
            old = pending.get(item["id"])
            if old is not None:
                for t in io_.owned_tmp_paths(old):
                    try:
                        os.remove(t)
                    except OSError:
                        pass
            info = io_.new_item_tmp_info(plan, item)
            tmp_info[item["id"]] = info
            if old is not None:
                io_.append_journal(plan_dir, dict(old, tmp=info["tmp"],
                                                  sidecar_tmps=info["sidecar_tmps"],
                                                  time=io_.now()))
        for item in runnable:
            if item["id"] in covered:
                continue
            root = plan["roots"][item["root"]]
            base = commit_base(plan, st, a, item)
            base["sidecar_paths"] = [os.path.join(root, g["name"])
                                     for g in item.get("subtitle_sidecars") or []]
            base["sidecars_renamed"] = item.get("sidecars_renamed")
            info = tmp_info[item["id"]]
            io_.append_journal(plan_dir, dict(base, status="committing",
                                              tmp=info["tmp"], sidecar_tmps=info["sidecar_tmps"]))
            covered.add(item["id"])
    ctx["wal_covered"] = covered
    ctx["tmp_info"] = tmp_info
    appended = 0
    # WAL2 (#291) mid-encode kill seam: dies while the named item is still
    # encoding (parent os._exit, no cleanup). Read once: the harness sets it
    # for one run only. Serial path runs the encode through the same pool
    # drain so the seam fires there too (a mid-item os._exit in the serial
    # loop would skip the pool entirely and never leave a worker tmp).
    kill_mid = (os.environ.get("MEDIA_CONVERT_APPLY_KILL_MID") or "").strip() or None
    if hybrid_mode and kill_mid:
        a.hwaccel = hybrid_gpu or hw.OFF  # seam path: single pool keeps kill_mid working
        hybrid_mode = False
    budget = a.max_new_bytes if not dry else None
    if hybrid_mode and budget is None:
        serial = False  # two pools (CPU + GPU), one shared queue
    elif jobs == 1:
        serial = kill_mid is None
    else:
        serial = False
    used_bytes = 0
    budget_stopped = False
    try:
        if serial:
            for item in runnable:
                if budget is not None:
                    if used_bytes >= budget:
                        budget_stopped = True
                        break
                    prepare_budget_item(item)
                shown_n += 1
                t0 = time.monotonic()
                if prog_on:
                    elog("[apply %d/%d] [%s] start %s %s" % (shown_n, len(todo), item["id"], item["class"], item["rule"]))
                log("[%s] %s %s (%s)" % (item["id"], item["class"], item["src"], item["rule"]))
                try:
                    if hybrid_mode:
                        be = hybrid_item_backend(item, hybrid_gpu, a.hybrid_route)
                        rec = process(_ctx_with_backend(ctx, be), item)
                    else:
                        rec = process(ctx, item)
                except Exception as e:  # never leave a half state silent: journal and go on
                    rec = {"op": "convert", "id": item["id"], "src": item["src"], "status": "failed", "failures": [repr(e)]}
                counts[rec["status"]] = counts.get(rec["status"], 0) + 1
                done_n += 1
                if prog_on:
                    elog("[apply %d/%d] [%s] finished (%s, %ds)" % (shown_n, len(todo), item["id"], rec["status"],
                                                                    int(time.monotonic() - t0)))
                if rec["status"] != "dry-run":
                    _kill_hit(appended)
                    io_.append_journal(plan_dir, rec)
                    appended += 1
                    log("    -> %s%s" % (rec["status"], ": " + "; ".join(rec.get("failures", [rec.get("reason", "")])) if rec["status"] != "done" else ""))
                    if budget is not None and rec.get("status") == "done":
                        out_sz = rec.get("out_size")
                        used_bytes += out_sz if isinstance(out_sz, int) else 0
                        if used_bytes >= budget:
                            budget_stopped = True
                            break
                    if fail_after and done_n >= fail_after:
                        raise KeyboardInterrupt("%s=%d reached" % (APPLY_FAIL_AFTER_ENV, fail_after))
        else:
            # Phase B: convert on the pool (submit in plan order)...
            payload = {"plan": plan, "settings": st, "args": vars(a), "dry": dry,
                       "plan_dir": plan_dir, "ffmpeg": ffmpeg, "ffprobe": ffprobe,
                       "logs": os.path.join(plan_dir, "logs"), "allowlist": par.load_allowlist(),
                       "progress": prog_on, "covered": sorted(covered),
                       "tmp_info": tmp_info}
            if hybrid_mode:
                results = _hybrid_pools(payload, runnable, hybrid_gpu, jobs,
                                        a.gpu_jobs, a.hybrid_route)
                missing = [i for i, r in enumerate(results) if r is None]
                if missing:
                    elog("apply: hybrid pool failed, retrying the remaining %d item(s) "
                         "serially" % len(missing))
                    worker_ctx = {"plan": plan, "settings": st, "args": a, "dry": dry,
                                  "plan_dir": plan_dir, "ffmpeg": ffmpeg, "ffprobe": ffprobe,
                                  "logs": os.path.join(plan_dir, "logs"),
                                  "allowlist": par.load_allowlist(), "progress": prog_on,
                                  "hooks": None, "wal_covered": set(covered),
                                  "tmp_info": tmp_info,
                                  "bwdif": lambda item, sv: item["class"] == "reencode" and
                                  cl.is_interlaced(sv) and st["deinterlace"] == "bwdif"}
                    for i in missing:
                        item = runnable[i]
                        be = hybrid_item_backend(item, hybrid_gpu, a.hybrid_route)
                        try:
                            rec = process(_ctx_with_backend(worker_ctx, be), item)
                        except Exception as e:
                            rec = {"op": "convert", "id": item["id"], "src": item["src"],
                                   "status": "failed", "failures": [repr(e)]}
                        results[i] = rec
            else:
                pool = _pool(jobs if runnable else 1)
                results = []
                try:
                    if runnable:
                        if pool is None:
                            pool = _pool(2)  # KILL_MID with --jobs 1 still needs a worker to die mid-encode on
                        futs = [pool.submit(_apply_worker, payload, it) for it in runnable]
                        # ...drained in submission (plan) order: journal, stdout and
                        # the report files below are identical for any --jobs.
                        ids = [it["id"] for it in runnable]
                        watch_tmp = None
                        if kill_mid:
                            watch_item = next((it for it in runnable if it["id"].startswith(kill_mid)), None)
                            if watch_item is not None:
                                watch_tmp = (tmp_info.get(watch_item["id"]) or {}).get("tmp")
                        for pos, f in enumerate(futs):
                            # WAL2 (#291): kill while the watched item is still
                            # encoding - mid-item, before its terminal. Only the
                            # slice waiting on THAT future can fire, so a prefix
                            # matching a later item still dies during it. #322:
                            # ready only once the watched item's tmp exists (the
                            # worker may still be hashing the source when
                            # fut.running() turns true).
                            want_mid = (kill_mid and any(
                                i.startswith(kill_mid) for i in ids[pos:]))
                            ready = ((lambda p=watch_tmp: os.path.exists(p))
                                     if want_mid and watch_tmp else None)
                            try:
                                results.append(_pool_result(f, kill_mid if want_mid else None, ready))
                            except Exception as e:  # a dead pool never loses an item silently
                                results.append({"op": "convert", "id": runnable[len(results)]["id"],
                                                     "src": runnable[len(results)]["src"],
                                                     "status": "failed", "failures": [repr(e)]})
                                try:
                                    pool.shutdown(wait=False, cancel_futures=True)
                                except Exception:
                                    pass
                                pool = None
                                break
                        if pool is None and len(results) < len(runnable):
                            elog("apply: pool failed, retrying the remaining %d item(s) serially" %
                                 (len(runnable) - len(results)))
                            worker_ctx = {"plan": plan, "settings": st, "args": a, "dry": dry,
                                          "plan_dir": plan_dir, "ffmpeg": ffmpeg, "ffprobe": ffprobe,
                                          "logs": os.path.join(plan_dir, "logs"),
                                          "allowlist": par.load_allowlist(), "progress": prog_on,
                                          "hooks": None, "wal_covered": set(covered),
                                          "tmp_info": tmp_info,
                                          "bwdif": lambda item, sv: item["class"] == "reencode" and
                                          cl.is_interlaced(sv) and st["deinterlace"] == "bwdif"}
                            for item in runnable[len(results):]:
                                try:
                                    rec = process(worker_ctx, item)
                                except Exception as e:
                                    rec = {"op": "convert", "id": item["id"], "src": item["src"],
                                           "status": "failed", "failures": [repr(e)]}
                                results.append(rec)
                except KeyboardInterrupt:
                    # Ctrl+C mid-batch: never wait for the batch to drain; cancel
                    # it so the run exits 130 at once (workers ignore SIGINT and
                    # finish their item alone; the journal keeps the intentions
                    # plus what Phase C wrote).
                    try:
                        if pool is not None:
                            pool.shutdown(wait=False, cancel_futures=True)
                            pool = None
                    except Exception:
                        pass
                    raise
                finally:
                    if pool is not None:
                        pool.shutdown(wait=True)
            # Phase C (parent, plan order): the same lines the serial loop prints,
            # in the same order; the journal grows in plan order too.
            for item, rec in zip(runnable, results):
                shown_n += 1
                t0 = time.monotonic()
                if prog_on:
                    elog("[apply %d/%d] [%s] start %s %s" % (shown_n, len(todo), item["id"], item["class"], item["rule"]))
                log("[%s] %s %s (%s)" % (item["id"], item["class"], item["src"], item["rule"]))
                counts[rec["status"]] = counts.get(rec["status"], 0) + 1
                done_n += 1
                if prog_on:
                    elog("[apply %d/%d] [%s] finished (%s, %ds)" % (shown_n, len(todo), item["id"], rec["status"],
                                                                    int(time.monotonic() - t0)))
                if rec["status"] != "dry-run":
                    _kill_hit(appended)
                    io_.append_journal(plan_dir, rec)
                    appended += 1
                    log("    -> %s%s" % (rec["status"], ": " + "; ".join(rec.get("failures", [rec.get("reason", "")])) if rec["status"] != "done" else ""))
                    if fail_after and done_n >= fail_after:
                        raise KeyboardInterrupt("%s=%d reached" % (APPLY_FAIL_AFTER_ENV, fail_after))
    except KeyboardInterrupt:
        elog("interrupted: progress kept in %s; re-run with --apply to resume (finished items are skipped)" %
             os.path.join(plan_dir, io_.JOURNAL))
        return 130
    if budget_stopped:
        log("budget: %d new byte(s) >= --max-new-bytes %d - stopped cleanly between items; "
            "re-run with --apply to continue from the plan" % (used_bytes, budget))
    if not dry:
        io_.compact_covered_intentions(plan_dir)
        io_.write_mapping(plan_dir)
        io_.write_quality_csv(plan_dir)
        quality_summary(plan_dir)  # first: the D4 WARN lines must print even if the refresh below fails
        try:
            refresh_report_html(plan_dir, plan)
        except OSError as e:
            log("warning: report.html refresh failed (%s); quality.csv and the journal are complete" % e)
    log("summary: " + ", ".join("%s=%d" % kv for kv in sorted(counts.items())))
    bad = sum(counts.get(k, 0) for k in ("rejected", "refused", "failed"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
