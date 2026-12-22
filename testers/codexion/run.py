#!/usr/bin/env python3
"""42next - Codexion tester (subject v1.4).

    python3 -B run.py --project DIR [--only g1,g2] [--list] [--quick]
                      [--verbose] [--keep] [--no-color]

The project is built with its Makefile at the root (the subject: "Makefile
at the root, *.c and *.h in the folder of your choice"), inside a temporary
copy. ./codexion then runs on many argument
lists and every line it prints is read back: the exact log format, the
cycle take, take, compiling, debugging, refactoring of each coder, two
neighbours never compiling at the same time (they share a dongle), the
dongle cooldown, the compile / debug / refactor durations, the burnout
rule (a coder that does not start compiling within time_to_burnout burns
out, the message printed within 10 ms, nothing printed after it) and the
end of the simulation when every coder compiled number_of_compiles_required
times. Feasible parameter sets must end without a burnout, with fifo and
with edf; infeasible ones must end with one, on time. "Feasible" here has a
wide margin: the coders could even compile one after the other
(number_of_coders * (time_to_compile + dongle_cooldown) < time_to_burnout),
so a design where a coder holds one dongle while waiting for the other is
not flagged. With 200 coders a burnout is not a KO (no margin is sure).

Readings of the subject (any reasonable one is accepted):
- "timestamp_in_ms" may count from the start of the program or be the
  epoch time in ms: both are read.
- a coder that reached number_of_compiles_required goes on until the
  simulation stops: the end is when the last coder starts its last
  required compile; a compile counted when it ends is accepted too (an
  "is compiling" line up to time_to_compile + 10 ms later is not flagged,
  a later one is a WARN).
- "is debugging" may be printed just before or just after the dongles go
  back on the table: 2 ms of overlap / 3 ms of cooldown are tolerated.
- the burnout message is checked against the subject's 10 ms plus a
  tolerance of 5 ms ("Allow a minimal tolerance when testing").
- a run that fails only on timing (late burnout message, unexpected
  burnout, a missed burnout, cooldown short by a few ms) while other runs
  were going on is run again alone; when it passes alone it is a WARN.
- a file-scope static variable is a WARN (a global for most graders, the
  subject only says "Global variables"); any other global is a KO.
- the FIFO / EDF arbitration order cannot be read from the log (the log
  does not say which dongle was taken): both schedulers are checked for
  liveness and every rule above, not for the order of service, nor for the
  EDF tie-breaker the subject requires.
- a Makefile in a subfolder only (v1.0 wanted everything in coders/) is a
  KO, noted as "older subject"; the tests still run with it.
- norminette checks every file of the repository ("All your files and
  functions are included in the norm check").
- README.md not in English: KO when the common words of another language
  clearly outnumber the English ones (v1.0 allowed any language).
- the priority queue (heap) is looked for in the sources: WARN when no
  trace of one is found (a name is not proof either way).
- data races (ThreadSanitizer) and lock-order inversions are WARN: the
  subject asks for mutexes on the dongles and the output, a race report
  shows something unprotected but not which rule it breaks.
- invalid arguments: KO when the simulation runs anyway; a silent refusal
  (exit 0, nothing printed) is a WARN. 0 coders, an extra argument and a
  value above INT_MAX are not named by the subject: accepting them is a
  WARN.
--quick: no repeated runs, no 200 coders, no valgrind, no ThreadSanitizer.
"""

import copy
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
from concurrent import futures

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "common"))

import core  # noqa: E402

GROUPS = [
    ("files", "Makefile at the root, .c and .h files, no libft"),
    ("norm", "Norminette (every file)"),
    ("makefile", "Makefile rules, cc and flags (+ -pthread), relink"),
    ("functions", "External functions, global variables, threads, mutexes, "
                  "priority queue"),
    ("readme", "README.md requirements (+ blocking cases, synchronization, "
               "English)"),
    ("repo", "Repository hygiene"),
    ("args", "Invalid arguments refused, edge values: no crash, no hang"),
    ("sim", "Feasible simulations (fifo, edf): log format, dongles, "
            "cooldown, durations, end"),
    ("burnout", "Burnout cases: detected within 10 ms, nothing printed "
                "after"),
    ("stress", "Repeated runs (race conditions), 200 coders"),
    ("leaks", "Valgrind: simulations, burnout, invalid arguments"),
    ("races", "ThreadSanitizer: data races, lock order (WARN)"),
]

# Sentences of the subject (v1.4) behind every KO.
Q = {
    "files": "Files to Submit: Makefile at the root, *.c and *.h in the "
             "folder of your choice",
    "name": "Program Name: codexion",
    "libft": "Libft authorized: No",
    "norm": "Your activity must be written in accordance with the Norm. "
            "All your files and functions are included in the norm check",
    "pthread": "Your code must compile with -Wall -Wextra -Werror -pthread.",
    "functions": "External Functions: pthread_create, pthread_join, "
                 "pthread_mutex_init, pthread_mutex_lock, "
                 "pthread_mutex_unlock, pthread_mutex_destroy, "
                 "pthread_cond_init, pthread_cond_wait, "
                 "pthread_cond_timedwait, pthread_cond_signal, "
                 "pthread_cond_broadcast, pthread_cond_destroy, "
                 "gettimeofday, clock_gettime, usleep, write, malloc, free, "
                 "printf, fprintf, strcmp, strlen, atoi, memset",
    "global": "Global variables are forbidden!",
    "thread": "Each coder must be represented by a thread (using "
              "pthread_create).",
    "mutex": "To prevent coders from duplicating dongles, you must protect "
             "each dongle's state with a mutex (pthread_mutex_t).",
    "heap": "You must implement a priority queue (heap) for FIFO/EDF "
            "scheduling (no standard library priority queue may be "
            "used).",
    "logmutex": "Logging must be serialized so that two messages never "
                "interleave on a single line (use a mutex to protect "
                "output).",
    "readme_blocking": "For this project, the README.md must also include: "
                       "A \"Blocking cases handled\" section describing all "
                       "the concurrency issues addressed in your solution "
                       "(e.g., deadlock prevention and Coffman's conditions, "
                       "starvation prevention, cooldown handling, precise "
                       "burnout detection, and log serialization).",
    "readme_sync": "A \"Thread synchronization mechanisms\" section "
                   "explaining the specific threading primitives used in "
                   "your implementation (pthread_mutex_t, pthread_cond_t, "
                   "custom event implementation)",
    "readme_en": "Your README must be written in English.",
    "args": "Reminder: All arguments are mandatory. Reject invalid inputs "
            "such as negative numbers, non-integers, or a scheduler other "
            "than fifo or edf.",
    "scheduler": "The value must be exactly one of: fifo or edf.",
    "one_or_more": "One or more coders sit in a circular inclusive "
                   "co-working hub.",
    "crash": "Your functions should not quit unexpectedly (segmentation "
             "fault, bus error, double free, etc.) except for undefined "
             "behaviors.",
    "leaks": "All heap-allocated memory space must be properly freed when "
             "necessary. No memory leaks will be tolerated.",
    "format": "Any state change of a coder must be formatted as follows: "
              "timestamp_in_ms X has taken a dongle / is compiling / is "
              "debugging / is refactoring / burned out",
    "ids": "Each coder has a number ranging from 1 to number_of_coders.",
    "mixed": "A displayed state message should not be mixed up with another "
             "message.",
    "order": "When a coder finishes compiling, they put both dongles back "
             "on the table and start debugging. Once debugging is done, "
             "they start refactoring.",
    "two": "Note how each \"compiling\" action is preceded by two \"has "
           "taken a dongle\" lines",
    "one_dongle": "If there is only one coder, there should be only one "
                  "dongle on the table.",
    "cooldown": "Dongle cooldown is mandatory: after a coder releases a "
                "dongle, the dongle cannot be taken again until "
                "dongle_cooldown milliseconds have elapsed.",
    "compile": "time_to_compile (in milliseconds): The time it takes for a "
               "coder to compile. During that time, they must hold two "
               "dongles.",
    "debug": "time_to_debug (in milliseconds): The time a coder will spend "
             "debugging.",
    "refactor": "After completing the refactoring phase, the coder will "
                "immediately attempt to acquire dongles and start compiling "
                "again.",
    "burnout": "If a coder did not start compiling within time_to_burnout "
               "milliseconds since the beginning of their last compile or "
               "the beginning of the simulation, they burn out.",
    "ten_ms": "A message announcing that a coder burned out should be "
              "displayed no more than 10 ms after the actual burnout.",
    "stops": "The simulation stops either when a coder burns out or when "
             "every coder has compiled at least number_of_compiles_required "
             "times.",
    "liveness": "The program must guarantee liveness: no coder should be "
                "starved of dongles and burn out under edf scheduling, "
                "provided the parameters are feasible.",
    "never": "Every coder needs to compile regularly and should never burn "
             "out.",
}

NAME = "codexion"
ALLOWED = {"pthread_create", "pthread_join", "pthread_mutex_init",
           "pthread_mutex_lock", "pthread_mutex_unlock",
           "pthread_mutex_destroy", "pthread_cond_init", "pthread_cond_wait",
           "pthread_cond_timedwait", "pthread_cond_signal",
           "pthread_cond_broadcast", "pthread_cond_destroy", "gettimeofday",
           "clock_gettime", "usleep", "write",
           "malloc", "free", "printf", "fprintf", "strcmp", "strlen", "atoi",
           "memset"}
# what the compiler may turn an allowed call into: printf("x\n") -> puts,
# fprintf(f, "x") -> fwrite, atoi -> strtol (glibc inline). A KO only when
# the source itself calls them (compiled again with -fno-builtin).
MADE_BY_COMPILER = {"puts", "putchar", "fputs", "fputc", "putc", "fwrite",
                    "strtol", "memcpy", "memmove"}
NOT_CALLS = {"stdin", "stdout", "stderr", "__errno_location"}
DATA_KINDS = set("BCDGRSV")

STATES = ("has taken a dongle", "is compiling", "is debugging",
          "is refactoring", "burned out")
TAKE, COMPILE, DEBUG, REFACTOR, BURN = STATES
LINE_RE = re.compile(r"(\d+) (\d+) (" + "|".join(STATES) + ")")
LOOSE_RE = re.compile(r"dongle|compil|debug|refactor|burn", re.I)

TOL = 5             # ms on top of the subject's 10 ms (minimal tolerance)
LATE = 10 + TOL
SLACK = 2           # timestamps are whole ms: a time may look 1-2 ms short
LONG = 30           # ms over the duration asked: WARN
TIMEOUT = 10
VG_TIMEOUT = 90


def ko(rep, name, ok, quote, expected=None, got=None, detail=None):
    """rep.check with the subject sentence as the last detail line."""
    if ok:
        return rep.check(name, True)
    lines = [detail] if detail else []
    if quote:
        lines.append(f'subject: "{Q[quote]}"')
    return rep.check(name, False, expected=expected, got=got,
                     detail="\n".join(lines) or None)


def warn(rep, name, detail=None, quote=None):
    lines = [detail] if detail else []
    if quote:
        lines.append(f'subject: "{Q[quote]}"')
    rep.warn(name, "\n".join(lines) or None)


def read_text(path, limit=4 << 20):
    try:
        with open(path, "rb") as fh:
            data = fh.read(limit)
    except OSError:
        return None
    return data.decode("utf-8", "replace")


def tail(text, n=4, width=150):
    lines = [ln.rstrip()[:width] for ln in text.splitlines() if ln.strip()]
    return "\n".join(lines[-n:]) if lines else "(nothing printed)"


def cpu_count():
    try:
        return len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return os.cpu_count() or 2


# --------------------------------------------------------------------------
# running the program
# --------------------------------------------------------------------------

LIVE: set = set()
LIVE_LOCK = threading.Lock()
STOPPING = threading.Event()


_CORE_RUN = core.run


def guarded_run(*args, **kwargs):
    """core.run, but nothing new starts after Ctrl-C (core.check_makefile,
    core.check_norm... call core.run several times in a row)."""
    if STOPPING.is_set():
        raise KeyboardInterrupt
    return _CORE_RUN(*args, **kwargs)


core.run = guarded_run


def kill_all():
    STOPPING.set()
    with LIVE_LOCK:
        procs = list(LIVE)
    for p in procs:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (OSError, AttributeError):
            p.kill()


class Slots:
    """One running program per CPU, so a run gets the time it would get
    alone. acquire(alone=True) waits until nothing else runs (a timing
    failure is checked again that way)."""

    def __init__(self, n):
        self.n = max(2, n)
        self.cv = threading.Condition()
        self.used = 0
        self.alone = False
        self.waiting = 0

    def acquire(self, alone=False):
        with self.cv:
            if alone:
                self.waiting += 1
                try:
                    while self.alone or self.used:
                        self._wait()
                finally:
                    self.waiting -= 1
                self.alone = True
            else:
                while self.alone or self.waiting or self.used >= self.n:
                    self._wait()
                self.used += 1

    def _wait(self):
        self.cv.wait(0.2)
        if STOPPING.is_set():
            raise KeyboardInterrupt

    def release(self, alone=False):
        with self.cv:
            if alone:
                self.alone = False
            else:
                self.used -= 1
            self.cv.notify_all()


class Outcome:
    def __init__(self, rc, out, err, timed_out, elapsed, spawn_ms, threads):
        self.rc = rc
        self.out = out.decode("utf-8", "replace")
        self.err = err.decode("utf-8", "replace")
        self.timed_out = timed_out
        self.elapsed = elapsed
        self.spawn_ms = spawn_ms
        self.threads = threads      # most threads seen at once (0: unknown)

    @property
    def crashed(self):
        return self.rc is not None and self.rc < 0

    def status(self):
        if self.timed_out:
            return f"still running after {self.elapsed:.0f}s (killed)"
        if self.crashed:
            try:
                return f"killed by {signal.Signals(-self.rc).name}"
            except ValueError:
                return f"killed by signal {-self.rc}"
        return f"exit code {self.rc}"


def run_program(cmd, cwd, timeout, env=None, threads=False):
    if STOPPING.is_set():
        raise KeyboardInterrupt
    full_env = dict(os.environ)
    full_env.update(env or {})
    spawn = time.time() * 1000
    start = time.monotonic()
    try:
        proc = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=full_env,
                                start_new_session=True)
    except OSError as exc:
        return Outcome(127, b"", str(exc).encode(), False, 0.0, spawn, 0)
    with LIVE_LOCK:
        LIVE.add(proc)
    peak = [0]
    sampler = None
    if threads and os.path.isdir(f"/proc/{proc.pid}/task"):
        def sample():
            while proc.poll() is None:
                try:
                    peak[0] = max(peak[0],
                                  len(os.listdir(f"/proc/{proc.pid}/task")))
                except OSError:
                    break
                time.sleep(0.005)
        sampler = threading.Thread(target=sample, daemon=True)
        sampler.start()
    timed_out = False
    try:
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            out, err = proc.communicate()
    finally:
        with LIVE_LOCK:
            LIVE.discard(proc)
    if sampler:
        sampler.join(1)
    return Outcome(None if timed_out else proc.returncode, out or b"",
                   err or b"", timed_out, time.monotonic() - start, spawn,
                   peak[0])


def find_code_dir(top, project):
    """(folder of the Makefile relative to top, problem or None, the
    coders/ folder of a v1.0 layout was given). top: a copy of project.
    The subject wants the Makefile at the root; one in a subfolder is
    still used to run the tests."""
    if core.makefile_text(top) is not None:
        real = os.path.abspath(project)
        parent = os.path.dirname(real)
        if os.path.basename(real) == "coders" and \
                core.makefile_text(parent) is None and \
                os.path.isfile(os.path.join(parent, "README.md")):
            return ".", "the Makefile is in coders/, not at the root of " \
                        "the repository", True
        return ".", None, False
    found = []
    for root, dirs, files in os.walk(top):
        depth = os.path.relpath(root, top).count(os.sep)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".")) \
            if depth < 2 else []
        if root != top and ("Makefile" in files or "makefile" in files):
            found.append(os.path.relpath(root, top))
    if not found:
        return None, "no Makefile", False
    rel = "coders" if "coders" in found else \
        min(found, key=lambda f: (f.count(os.sep), f))
    return rel, f"the Makefile is in {rel}/, not at the root", False


class Ctx:
    def __init__(self, args, rep, ws, src):
        self.args = args
        self.rep = rep
        self.ws = ws            # built and run here
        self.src = src          # untouched copy: files, norm, readme
        self.project = args.project
        self.code, self.code_problem, self.inside_coders = find_code_dir(
            src.dir, args.project)
        self.lock = threading.Lock()
        self.cache = {}
        self.slots = Slots(cpu_count())
        # shared by the copies the groups run with (copy.copy)
        self.shared = {"build": futures.Future(), "started": False,
                       "reported": False, "abs": False}

    def code_dir(self, ws=None):
        return (ws or self.ws).path(self.code) if self.code else None

    @property
    def binary(self):
        return os.path.join(self.code_dir(), NAME)

    def cmd(self, argv, prog="./codexion"):
        where = f"cd {self.code} && " if self.code not in (None, ".") \
            else ""
        return f"run: {where}{prog} {shlex.join(argv)}".rstrip()

    # ---------------------------------------------------------------- build

    def build(self):
        """Build in the test copy once (make -j, plain make when that
        fails). -> binary path or None."""
        with self.lock:
            mine = not self.shared["started"]
            self.shared["started"] = True
        fut = self.shared["build"]
        if mine:
            try:
                fut.set_result(self._build())
            except BaseException as exc:
                fut.set_exception(exc)
        return fut.result()[0]

    def _build(self):
        d = self.code_dir()
        if d is None or core.makefile_text(d) is None or \
                not core.have("make"):
            why = "no Makefile" if d is None else \
                "no Makefile" if core.makefile_text(d) is None else \
                "make not installed"
            return None, why
        res = core.run(["make", f"-j{cpu_count()}"], cwd=d, timeout=300)
        if res.rc != 0 or not os.path.isfile(self.binary):
            res = core.run(["make"], cwd=d, timeout=300)
        if res.rc != 0 or not os.path.isfile(self.binary):
            return None, core.short_errors(core.output(res)) or \
                f"make exited 0 but {NAME} was not created"
        return self.binary, ""

    def need_binary(self, gid, makefile_selected):
        """The binary, or None after a line saying why (once a KO when the
        makefile group does not run)."""
        b = self.build()
        if b:
            return b
        why = self.shared["build"].result()[1]
        with self.lock:
            first = not self.shared["reported"]
            self.shared["reported"] = True
        if first and not makefile_selected and self.code:
            ko(self.rep, f"make builds {NAME}", False, "name",
               detail=why)
        else:
            self.rep.skip(gid, f"{NAME} does not build"
                          + (" (see makefile)" if makefile_selected else ""))
        return None

    def built_sources(self):
        """The .c files the Makefile compiled (its .o files), else all."""
        top = self.code_dir()
        srcs, incs = core.c_sources(top)
        stems = {f[:-2] for _, _, files in os.walk(top)
                 for f in files if f.endswith(".o")}
        built = [s for s in srcs if os.path.basename(s)[:-2] in stems]
        return built or srcs, incs

    # ------------------------------------------------------------------ run

    def run(self, argv, timeout=TIMEOUT, tag="", alone=False, threads=False,
            prog=None, env=None):
        """Run the program (or prog) with argv, once per (argv, tag)."""
        key = (tuple(argv), tag, alone, tuple(prog or ()))
        with self.lock:
            fut = self.cache.get(key)
            mine = fut is None
            if mine:
                fut = self.cache[key] = futures.Future()
        if mine:
            try:
                self.slots.acquire(alone)
                try:
                    cmd = (prog or [self.binary]) + list(argv)
                    out = run_program(cmd, self.code_dir(), timeout, env,
                                      threads)
                finally:
                    self.slots.release(alone)
                fut.set_result(out)
            except BaseException as exc:
                fut.set_exception(exc)
        return fut.result()


def parallel(func, jobs):
    """func(job) for every job at the same time, results in order (the
    programs themselves wait for a CPU slot)."""
    if not jobs:
        return []
    with futures.ThreadPoolExecutor(max_workers=min(len(jobs), 32)) as pool:
        return list(pool.map(func, jobs))


# --------------------------------------------------------------------------
# the log, read back
# --------------------------------------------------------------------------

class Params:
    def __init__(self, argv):
        nums = [int(a) for a in argv[:7]]
        self.n, self.tb, self.tc, self.td, self.tr, self.req, self.cd = nums
        self.sched = argv[7]


class Event:
    __slots__ = ("ts", "cid", "st", "no", "text")

    def __init__(self, ts, cid, st, no, text):
        self.ts, self.cid, self.st, self.no, self.text = ts, cid, st, no, text


class Log:
    def __init__(self, text, n, spawn_ms):
        self.events = []        # well formed lines
        self.bad = []           # (line no, text, why)
        self.other = []         # (line no, text): not a state change
        self.trailing = 0
        self.absolute = False
        rows = text.split("\n")
        if rows and rows[-1] == "":
            rows.pop()
        for no, line in enumerate(rows, 1):
            s = line.rstrip(" \t\r")
            m = LINE_RE.fullmatch(s)
            if m:
                if s != line:
                    self.trailing += 1
                self.events.append(Event(int(m.group(1)), int(m.group(2)),
                                         m.group(3), no, line))
            elif LOOSE_RE.search(line) or re.match(r"\s*\d", line):
                self.bad.append((no, line, "not \"timestamp_in_ms X "
                                 "<state>\" (mixed or malformed line)"))
            else:
                self.other.append((no, line))
        if self.events and self.events[0].ts > 10 ** 11:
            # epoch milliseconds: counted from the start of the program
            self.absolute = True
            first = self.events[0].ts
            origin = first if spawn_ms <= first <= spawn_ms + 100 \
                else int(spawn_ms)
            for e in self.events:
                e.ts -= origin
        keep = []
        for e in self.events:
            if 1 <= e.cid <= n:
                keep.append(e)
            else:
                self.bad.append((e.no, e.text, f"coder {e.cid}: numbers go "
                                 f"from 1 to {n}"))
        self.events = keep
        self.bad.sort()


class Finding:
    __slots__ = ("cat", "text", "quote", "timing")

    def __init__(self, cat, text, quote, timing):
        self.cat, self.text, self.quote, self.timing = cat, text, quote, \
            timing


class Result:
    def __init__(self):
        self.items = []
        self.warns = []         # (text, quote)
        self.log = None
        self.burnout = None     # the first burnout Event
        self.on_stderr = False

    def add(self, cat, text, quote, timing=False):
        self.items.append(Finding(cat, text, quote, timing))

    def of(self, cat):
        return [i for i in self.items if i.cat == cat]

    @property
    def timing_only(self):
        return bool(self.items) and all(i.timing for i in self.items)


def analyse(p, out, expect):
    """Read the log of one run. expect: "end" (feasible parameters, ends
    when every coder compiled enough), "burnout" (must end in one), "any"
    (either, as long as the rules hold)."""
    r = Result()
    log = Log(out.out, p.n, out.spawn_ms)
    if not log.events and not log.bad and out.err.strip():
        alt = Log(out.err, p.n, out.spawn_ms)
        if alt.events:
            log, r.on_stderr = alt, True
    r.log = log
    if out.timed_out and log.bad and not out.out.endswith("\n") and \
            log.bad[-1][1] == out.out.rsplit("\n", 1)[-1]:
        log.bad.pop()           # the last line, cut when it was killed
    for no, line, why in log.bad[:3]:
        r.add("format", f"line {no}: {core.crepr(line, 90)}: {why}",
              "ids" if why.startswith("coder ") else "mixed")
    if len(log.bad) > 3:
        r.add("format", f"... {len(log.bad) - 3} more line(s) like these",
              "format")
    if log.other:
        no, line = log.other[0]
        r.warns.append((f"{len(log.other)} line(s) that are no state change "
                        f"(line {no}: {core.crepr(line, 60)})", "format"))
    if log.trailing:
        r.warns.append((f"{log.trailing} log line(s) end with spaces",
                        "format"))
    if r.on_stderr:
        r.warns.append(("the log is printed on stderr", None))
    events = log.events
    if not events:
        if not out.timed_out:
            r.add("format", "no log line printed", "format")
        if out.timed_out:
            r.add("end", f"{out.status()}, nothing printed (output still in "
                  "a buffer?)", "stops")
        return r
    burns = [e for e in events if e.st == BURN]
    if burns:
        first = burns[0]
        r.burnout = first
        after = [e.no for e in events if e.no > first.no] + \
            [b[0] for b in log.bad if b[0] > first.no]
        if after:
            no = min(after)
            text = next((e.text for e in events if e.no == no), None) or \
                next(b[1] for b in log.bad if b[0] == no)
            r.add("end", f"{len(after)} line(s) printed after \"{first.text}"
                  f"\", first: line {no}: {text.strip()[:80]}", "stops")
        elif len(burns) > 1:
            r.add("end", f"{len(burns)} \"burned out\" lines", "stops")
        events = [e for e in events if e.no <= first.no]
    worst, high = 0, None
    for e in events:
        if high is not None and e.ts < high:
            worst = max(worst, high - e.ts)
        high = e.ts if high is None else max(high, e.ts)
    if worst > 5:
        r.warns.append((f"timestamps go back by up to {worst} ms from one "
                        "line to the next", None))
    per = {c: [] for c in range(1, p.n + 1)}
    for e in events:
        per[e.cid].append(e)
    end_time = events[-1].ts
    comps = order_and_durations(p, per, r, end_time)
    dongles_and_cooldown(p, comps, r, end_time)
    # lines that cannot be read: the compiles cannot be counted
    end_of_simulation(p, out, comps, r, expect if not log.bad else "any",
                      end_time, count=not log.bad)
    return r


def order_and_durations(p, per, r, end_time):
    """The take, take, compiling, debugging, refactoring cycle of every
    coder, the durations. -> {coder: [(start, end or None, line no)]}"""
    comps = {c: [] for c in per}
    longest = {}
    orders = []
    max_takes = 1 if p.n == 1 else 2
    for c, evs in per.items():
        phase, takes, bad = "start", 0, None
        for i, e in enumerate(evs):
            nxt = evs[i + 1] if i + 1 < len(evs) else None
            if e.st == BURN:
                break
            if e.st == TAKE:
                if phase in ("compiling", "debugging") and bad is None:
                    bad = (f"coder {c} takes a dongle while {phase} (line "
                           f"{e.no}: {e.text.strip()})", "order")
                elif takes >= max_takes and bad is None:
                    bad = (f"coder {c} takes dongle number {takes + 1} "
                           f"(line {e.no}: {e.text.strip()})",
                           "one_dongle" if p.n == 1 else "two")
                takes += 1
                phase = "taking"
            elif e.st == COMPILE:
                end = nxt.ts if nxt and nxt.st == DEBUG else None
                comps[c].append((e.ts, end, e.no))
                if p.n == 1:
                    r.add("rules", f"coder 1 compiles with a single dongle on "
                          f"the table (line {e.no}: {e.text.strip()})",
                          "one_dongle")
                elif takes != 2 and bad is None:
                    bad = (f"coder {c} is compiling after {takes} \"has "
                           f"taken a dongle\" line(s) (line {e.no}: "
                           f"{e.text.strip()})", "two")
                if end is not None:
                    duration(p.tc, end - e.ts, c, "compile", e, r, longest)
                phase, takes = "compiling", 0
            elif e.st == DEBUG:
                if phase != "compiling" and bad is None:
                    bad = (f"coder {c} is debugging without compiling first "
                           f"(line {e.no}: {e.text.strip()})", "order")
                if nxt and nxt.st == REFACTOR:
                    duration(p.td, nxt.ts - e.ts, c, "debug", e, r, longest)
                phase = "debugging"
            elif e.st == REFACTOR:
                if phase != "debugging" and bad is None:
                    bad = (f"coder {c} is refactoring without debugging "
                           f"first (line {e.no}: {e.text.strip()})", "order")
                if nxt and nxt.st == TAKE and nxt.ts - e.ts < p.tr - SLACK:
                    r.add("rules", f"coder {c} refactors {nxt.ts - e.ts} ms "
                          f"(time_to_refactor {p.tr}): line {e.no}, then "
                          f"line {nxt.no}: {nxt.text.strip()}", "refactor")
                phase = "refactoring"
        if bad:
            orders.append(bad)
    for text, quote in orders[:3]:
        r.add("format", text, quote)
    for what, (over, c, e) in sorted(longest.items()):
        asked = p.tc if what == "compile" else p.td
        r.warns.append((f"a {what} lasts up to {asked + over} ms "
                        f"(time_to_{what} {asked}): coder {c}, line {e.no}",
                        what))
    return comps


def duration(asked, got, c, what, e, r, longest):
    if got < asked - SLACK:
        r.add("rules", f"coder {c}: {what} lasts {got} ms, time_to_{what} is "
              f"{asked} (line {e.no}: {e.text.strip()})", what)
    elif got > asked + LONG:
        if what not in longest or got - asked > longest[what][0]:
            longest[what] = (got - asked, c, e)


def dongles_and_cooldown(p, comps, r, end_time):
    """Two coders side by side share a dongle: never compiling at the same
    time, and dongle_cooldown between the two compiles."""
    if p.n < 2:
        return
    pairs = sorted({tuple(sorted((k, k % p.n + 1)))
                    for k in range(1, p.n + 1)})
    overlaps, cools = [], []
    for a, b in pairs:
        ivs = sorted([(s, e, a, no) for s, e, no in comps[a]]
                     + [(s, e, b, no) for s, e, no in comps[b]])
        for x, y in zip(ivs, ivs[1:]):
            xe = x[1] if x[1] is not None else end_time
            if y[2] != x[2] and y[0] < xe - SLACK:
                overlaps.append(
                    f"coders {x[2]} and {y[2]} share a dongle and compile at "
                    f"the same time: coder {x[2]} from {x[0]} to {xe} ms, "
                    f"coder {y[2]} from {y[0]} ms (line {y[3]})")
                break
            if x[1] is not None and p.cd and y[0] < x[1] + p.cd - 3:
                if y[2] == x[2]:
                    what = f"coder {x[2]} puts its dongles back at {x[1]} " \
                           f"ms and compiles again at {y[0]} ms"
                else:
                    what = f"coder {x[2]} puts the dongle shared with coder " \
                           f"{y[2]} back at {x[1]} ms, coder {y[2]} " \
                           f"compiles at {y[0]} ms"
                cools.append(f"{what} (line {y[3]}): {y[0] - x[1]} ms, "
                             f"dongle_cooldown is {p.cd}")
                break
    for text in overlaps[:2]:
        r.add("rules", text, "mutex")
    for text in cools[:2]:
        r.add("rules", text, "cooldown", timing=True)


def end_of_simulation(p, out, comps, r, expect, end_time, count=True):
    """Burnout on time, or every coder compiled enough; the program
    stops. count=False: some lines could not be read, the compiles are
    not counted."""
    if out.timed_out:
        r.add("end", f"{out.status()}: the simulation does not stop",
              "stops")
    b = r.burnout
    if b is not None:
        starts = [s for s, _, _ in comps[b.cid] if s <= b.ts]
        last = max(starts) if starts else 0
        deadline = last + p.tb
        since = f"last compile at {last} ms" if starts else \
            "no compile since the start"
        if b.ts < deadline - SLACK:
            r.add("end", f"coder {b.cid} burned out at {b.ts} ms, {since}: "
                  f"time_to_burnout {p.tb} ends at {deadline} ms (line "
                  f"{b.no})", "burnout")
        elif b.ts > deadline + LATE:
            r.add("end", f"\"{b.text.strip()}\" printed {b.ts - deadline} "
                  f"ms after the burnout ({since}, burnout at {deadline} ms)",
                  "ten_ms", timing=True)
        if expect == "end":
            r.add("end", f"coder {b.cid} burned out at {b.ts} ms ({since}): "
                  "these parameters leave every coder time to compile",
                  "liveness" if p.sched == "edf" else "never", timing=True)
        end_time = b.ts
    else:
        counts = {c: len(v) for c, v in comps.items()}
        if expect == "burnout" and not out.timed_out:
            r.add("end", "no coder burned out: with these parameters a coder "
                  "cannot start compiling within time_to_burnout",
                  "burnout")
        short = [c for c in counts if counts[c] < p.req]
        if not count:
            return
        if short and not out.timed_out and expect != "burnout":
            c = short[0]
            r.add("end", f"the program stopped, coder {c} compiled "
                  f"{counts[c]} time(s) of {p.req} (no burnout)", "stops")
        if not short:
            stop = max(comps[c][p.req - 1][0] for c in comps) \
                if p.req > 0 else 0
            later = sorted(s for c in comps for s, _, _ in comps[c]
                           if s > stop + p.tc + LATE)
            if later:
                r.warns.append((f"a coder starts compiling at {later[0]} ms, "
                                f"every coder had compiled {p.req} time(s) "
                                f"at {stop} ms", "stops"))
            end_time = min(end_time, stop)
    missed = []
    for c, lst in comps.items():
        if b is not None and c == b.cid:
            continue
        prev = 0
        for s in [s for s, _, _ in lst if s <= end_time] + [end_time]:
            if s - prev > p.tb + LATE:
                missed.append(f"coder {c} did not start compiling from {prev} "
                              f"to {s} ms ({s - prev} ms, time_to_burnout "
                              f"{p.tb}): no \"burned out\" at {prev + p.tb} "
                              "ms")
                break
            prev = s
    for text in missed[:2]:
        r.add("end", text, "burnout", timing=True)


def sim_case(ctx, argv, expect, tag="", threads=False, alone=False):
    """Run and read; a run that fails on timing only is run again alone.
    -> (Outcome, Result, first failure when the second run passed)"""
    p = Params(argv)
    out = ctx.run(argv, tag=tag, threads=threads, alone=alone)
    res = analyse(p, out, expect)
    if alone or out.crashed or not res.timing_only:
        return out, res, None
    out2 = ctx.run(argv, tag=tag + "+alone", threads=threads, alone=True)
    res2 = analyse(p, out2, expect)
    if not out2.crashed and not res2.items:
        return out2, res2, res.items[0].text
    return out2, res2, None


def report_case(ctx, label, argv, outcome, expect):
    """Three checks per run: the log, the rules, the end."""
    rep = ctx.rep
    out, res, flaky = outcome
    cmd = ctx.cmd(argv)
    if out.crashed:
        ko(rep, f"{label}: no crash", False, "crash", got=out.status(),
           detail=f"{cmd}\nlast lines:\n{tail(out.out + out.err)}")
        return False
    end_name = {"burnout": "burnout on time, nothing after",
                "end": "every coder compiles enough, then it stops"}.get(
                    expect, "the simulation ends as the subject says")
    ok = True
    for cat, name in (("format", "log format, cycle of each coder"),
                      ("rules", "dongles, cooldown, durations"),
                      ("end", end_name)):
        items = res.of(cat)
        if not items:
            rep.check(f"{label}: {name}", True)
            continue
        ok = False
        lines = [i.text for i in items[:3]]
        if len(items) > 3:
            lines.append(f"... +{len(items) - 3} more")
        ko(rep, f"{label}: {name}", False, items[0].quote,
           detail="\n".join(lines) + "\n" + cmd)
    if flaky:
        warn(rep, f"{label}: failed once while other tests ran, passed "
             "when run alone", f"first run: {flaky}\n{cmd}")
    for text, quote in res.warns:
        warn(rep, f"{label}: {text}", cmd, quote=quote)
    if res.log is not None and res.log.absolute and \
            not ctx.shared["abs"]:
        ctx.shared["abs"] = True
        rep.info("timestamps are epoch milliseconds: read from the start "
                 "of the program")
    return ok


# --------------------------------------------------------------------------
# simulations
# --------------------------------------------------------------------------

def a(text):
    return text.split()


# feasible parameters, wide margins: even when the coders compile one
# after the other (a chain of coders each holding one dongle),
# number_of_coders * (time_to_compile + dongle_cooldown) < time_to_burnout
FEASIBLE = [
    ("2 coders, fifo", a("2 400 100 50 50 4 10 fifo")),
    ("3 coders, edf", a("3 500 100 50 50 3 10 edf")),
    ("4 coders, cooldown 20, fifo", a("4 700 100 50 50 3 20 fifo")),
    ("4 coders, cooldown 20, edf", a("4 700 100 50 50 3 20 edf")),
    ("5 coders, fifo", a("5 800 100 100 100 3 0 fifo")),
    ("5 coders, edf", a("5 800 100 100 100 3 0 edf")),
    ("10 coders, fifo", a("10 1500 100 100 100 2 0 fifo")),
    ("3 coders, 1 compile required", a("3 500 100 50 50 1 0 edf")),
]
THREADS_CASE = 6        # FEASIBLE index whose threads are counted

# infeasible: a coder must burn out
BURNOUT = [
    ("1 coder, one dongle", a("1 300 100 100 100 3 0 fifo")),
    ("compile longer than burnout", a("2 150 200 50 50 3 0 edf")),
    ("4 coders, 310 ms", a("4 310 200 100 100 5 0 fifo")),
    ("cooldown too long", a("2 250 100 10 10 5 200 fifo")),
    ("compile + debug + refactor > burnout", a("3 300 100 200 200 5 0 edf")),
    ("debug longer than burnout", a("3 130 50 400 400 5 0 fifo")),
]


def group_sim(ctx):
    rep = ctx.rep
    rep.section("sim")
    if not ctx.need_binary("sim", core.selected(ctx.args, "makefile")):
        return
    outs = parallel(lambda i: sim_case(ctx, FEASIBLE[i][1], "end",
                                       threads=i == THREADS_CASE),
                    list(range(len(FEASIBLE))))
    for (label, argv), outcome in zip(FEASIBLE, outs):
        report_case(ctx, label, argv, outcome, "end")
    out = outs[THREADS_CASE][0]
    n = int(FEASIBLE[THREADS_CASE][1][0])
    if out.threads == 0:
        rep.skip("each coder is a thread", "/proc/<pid>/task not readable")
    elif not out.crashed:
        ok = out.threads >= n + 1
        ko(rep, f"each coder is a thread ({n} coders: up to {out.threads} "
           "threads at once)", ok, "thread",
           expected=f"at least {n + 1} (the coders + the main thread)",
           detail=ctx.cmd(FEASIBLE[THREADS_CASE][1]))
        if ok and out.threads == n + 1:
            rep.info(f"{n} coders + 1 thread: the main thread is the monitor")


def group_burnout(ctx):
    rep = ctx.rep
    rep.section("burnout")
    if not ctx.need_binary("burnout", core.selected(ctx.args, "makefile")):
        return
    outs = parallel(lambda c: sim_case(ctx, c[1], "burnout"), BURNOUT)
    for (label, argv), outcome in zip(BURNOUT, outs):
        report_case(ctx, label, argv, outcome, "burnout")
        res = outcome[1]
        if res.burnout is not None and ctx.rep.verbose:
            rep.info(f"{label}: \"{res.burnout.text.strip()}\"")


REPEAT = [("4 coders, cooldown 20, fifo", a("4 700 100 50 50 3 20 fifo"), 6),
          ("5 coders, edf", a("5 800 100 100 100 3 0 edf"), 6),
          ("2 coders, cooldown 10, edf", a("2 400 100 50 50 4 10 edf"), 4),
          ("3 coders, burnout", a("3 300 100 200 200 5 0 fifo"), 4)]
# 200 coders: the rules, the format, the end; a burnout is not a KO here
# (no schedule is sure to fit: coders waiting on each other in a chain)
BIG = ("200 coders, edf", a("200 1000 100 100 100 2 0 edf"))


def group_stress(ctx):
    rep = ctx.rep
    rep.section("stress")
    if ctx.args.quick:
        core.quick_skip(rep, "repeated runs, 200 coders")
        return
    if not ctx.need_binary("stress", core.selected(ctx.args, "makefile")):
        return
    jobs = [(i, k) for i, (_, _, times) in enumerate(REPEAT)
            for k in range(times)]

    def expect(label):
        return "burnout" if "burnout" in label else "end"

    def one(job):
        i, k = job
        return sim_case(ctx, REPEAT[i][1], expect(REPEAT[i][0]),
                        tag=f"stress{k}")
    with futures.ThreadPoolExecutor(1) as pool:
        big = pool.submit(sim_case, ctx, BIG[1], "any", "big", False, True)
        outs = dict(zip(jobs, parallel(one, jobs)))
        for i, (label, argv, times) in enumerate(REPEAT):
            runs = [outs[(i, k)] for k in range(times)]
            bad = [(k, o) for k, o in enumerate(runs)
                   if o[0].crashed or o[1].items]
            if not bad:
                rep.check(f"{label}: {times} runs, all valid", True)
            else:
                k, o = bad[0]
                report_case(ctx, f"{label} (run {k + 1} of {times}, "
                            f"{len(bad)} failed)", argv, o, expect(label))
            flaky = [o[2] for o in runs if o[2]]
            if flaky and not bad:
                warn(rep, f"{label}: {len(flaky)} run(s) failed while other "
                     "tests ran, passed when run alone", flaky[0])
        report_case(ctx, BIG[0], BIG[1], big.result(), "any")


# --------------------------------------------------------------------------
# arguments
# --------------------------------------------------------------------------

BASE = a("4 400 100 50 50 1 0 fifo")


def with_arg(i, value):
    argv = list(BASE)
    argv[i] = value
    return argv


# (label, argv, strict, quote): strict = KO when accepted
BAD_ARGS: list = [
    ("no argument", [], True, "args"),
    ("7 arguments (no scheduler)", BASE[:7], True, "args"),
    ("4 arguments", BASE[:4], True, "args"),
    ("negative number_of_coders", with_arg(0, "-4"), True, "args"),
    ("negative time_to_burnout", with_arg(1, "-400"), True, "args"),
    ("negative time_to_compile", with_arg(2, "-100"), True, "args"),
    ("negative number_of_compiles_required", with_arg(5, "-1"), True,
     "args"),
    ("negative dongle_cooldown", with_arg(6, "-10"), True, "args"),
    ("letters (time_to_compile abc)", with_arg(2, "abc"), True, "args"),
    ("decimal (time_to_debug 50.5)", with_arg(3, "50.5"), True, "args"),
    ("digits then letters (time_to_burnout 400ms)", with_arg(1, "400ms"),
     True, "args"),
    ("empty argument (time_to_refactor \"\")", with_arg(4, ""), True,
     "args"),
    ("scheduler lifo", with_arg(7, "lifo"), True, "scheduler"),
    ("scheduler FIFO (upper case)", with_arg(7, "FIFO"), True, "scheduler"),
    ("scheduler edff", with_arg(7, "edff"), True, "scheduler"),
    ("empty scheduler", with_arg(7, ""), True, "scheduler"),
    ("0 coders", with_arg(0, "0"), False, "one_or_more"),
    ("9 arguments", BASE + ["5"], False, "args"),
    ("time_to_burnout above INT_MAX", with_arg(1, "99999999999"), False,
     "args"),
]
# valid edge values: any behaviour but a crash or a hang
EDGE_ARGS = [
    ("number_of_compiles_required 0", a("4 400 100 50 50 0 0 fifo")),
    ("durations 0", a("3 400 0 0 0 2 0 edf")),
]


def group_args(ctx):
    rep = ctx.rep
    rep.section("args")
    if not ctx.need_binary("args", core.selected(ctx.args, "makefile")):
        return
    cases = [(c[1], 5) for c in BAD_ARGS] + [(c[1], TIMEOUT)
                                             for c in EDGE_ARGS]
    parallel(lambda c: ctx.run(c[0], timeout=c[1], tag="args"), cases)
    silent = []
    for label, argv, strict, quote in BAD_ARGS:
        out = ctx.run(argv, timeout=5, tag="args")
        cmd = ctx.cmd(argv)
        name = f"{label}: refused"
        if out.crashed:
            ko(rep, f"{label}: no crash", False, "crash", got=out.status(),
               detail=cmd)
            continue
        if out.timed_out:
            ko(rep, name, False, quote, got=out.status(), detail=cmd)
            continue
        events = Log(out.out + "\n" + out.err, 10 ** 6, out.spawn_ms).events
        if events:
            what = f"the simulation ran ({len(events)} log lines, " \
                   f"{out.status()})"
            if strict:
                ko(rep, name, False, quote, got=what, detail=cmd)
            else:
                warn(rep, f"{label}: accepted", f"{what}\n{cmd}", quote)
            continue
        rep.check(name, True)
        if strict and out.rc == 0 and not (out.out + out.err).strip():
            silent.append(label)
        elif rep.verbose:
            rep.info(f"{label}: {tail(out.out + out.err, 1)}")
    if silent:
        warn(rep, f"{len(silent)} invalid argument list(s) refused without a "
             "message (exit code 0, nothing printed)",
             "e.g. " + ", ".join(silent[:4]), "args")
    for label, argv in EDGE_ARGS:
        out = ctx.run(argv, timeout=TIMEOUT, tag="args")
        cmd = ctx.cmd(argv)
        if out.crashed:
            ko(rep, f"{label}: no crash", False, "crash", got=out.status(),
               detail=cmd)
        elif out.timed_out:
            ko(rep, f"{label}: the program stops", False, "stops",
               got=out.status(), detail=cmd)
        else:
            rep.check(f"{label}: no crash, stops ({out.status()})", True)


# --------------------------------------------------------------------------
# valgrind, ThreadSanitizer
# --------------------------------------------------------------------------

LEAK_CASES: list = [
    ("simulation to the end, fifo", a("3 1000 50 50 50 2 0 fifo")),
    ("simulation to the end, edf + cooldown", a("4 1000 50 50 50 2 10 edf")),
    ("burnout, 1 coder", a("1 200 100 100 100 2 0 fifo")),
    ("burnout, 4 coders", a("4 100 200 50 50 3 0 edf")),
    ("invalid argument", with_arg(2, "abc")),
    ("no argument", []),
]


def num(pattern, text):
    m = re.search(pattern, text)
    return int(m.group(1).replace(",", "")) if m else 0


def valgrind(ctx, argv, origins):
    fd, logfile = tempfile.mkstemp(prefix="vg-", dir=ctx.ws.root)
    os.close(fd)
    prog = ["valgrind", "--vgdb=no", "--leak-check=full",
            f"--track-origins={'yes' if origins else 'no'}",
            "--show-leak-kinds=definite,indirect",
            "--errors-for-leak-kinds=definite,indirect",
            f"--log-file={logfile}", ctx.binary]
    out = ctx.run(argv, timeout=VG_TIMEOUT, tag=f"vg{origins}", prog=prog)
    log = read_text(logfile) or ""
    try:
        os.remove(logfile)
    except OSError:
        pass
    leaks = core.Leaks(num(r"definitely lost: ([\d,]+) bytes", log),
                       num(r"indirectly lost: ([\d,]+) bytes", log),
                       num(r"ERROR SUMMARY: ([\d,]+) errors", log), 0, log)
    return out, leaks


def group_leaks(ctx):
    rep = ctx.rep
    rep.section("leaks")
    if ctx.args.quick:
        rep.skip("valgrind", "--quick", count=0)
        return
    if not core.have("valgrind"):
        rep.skip("valgrind", "valgrind not installed")
        return
    if not ctx.need_binary("leaks", core.selected(ctx.args, "makefile")):
        return

    def one(case):
        out, leaks = valgrind(ctx, case[1], False)
        if not out.timed_out and (out.crashed or not leaks.clean):
            out, leaks = valgrind(ctx, case[1], True)
        return out, leaks
    for (label, argv), (out, leaks) in zip(LEAK_CASES,
                                           parallel(one, LEAK_CASES)):
        cmd = ctx.cmd(argv, "valgrind --leak-check=full ./codexion")
        if out.timed_out or out.crashed:
            ko(rep, label, False, "crash", got=out.status(), detail=cmd)
            continue
        ko(rep, f"{label}: no leak, no memory error", leaks.clean, "leaks",
           got=None if leaks.clean else leaks.describe(),
           detail=None if leaks.clean else f"{cmd}\n{leaks.first_error()}")


TSAN_CASES = [a("4 400 100 50 50 3 20 fifo"), a("5 600 100 100 100 2 0 edf"),
              a("2 150 200 50 50 3 0 fifo")]
TSAN_ENV = {"TSAN_OPTIONS": "halt_on_error=0 report_thread_leaks=0 "
                            "second_deadlock_stack=1 exitcode=0"}


def tsan_build(ctx):
    srcs, incs = ctx.built_sources()
    if not srcs:
        return None, "no .c file"
    out = ctx.ws.tmp("codexion_tsan")
    cmd = ["cc", "-fsanitize=thread", "-g", "-O1", "-pthread", "-w"]
    for inc in incs:
        cmd += ["-I", inc]
    res = core.run(cmd + srcs + ["-o", out], timeout=300)
    if res.rc != 0 or not os.path.isfile(out):
        return None, "cannot build with -fsanitize=thread: " + \
            core.short_errors(core.output(res), 3)
    return out, None


def tsan_reports(err, top):
    """{kind: first report, shortened}"""
    found = {}
    blocks = re.split(r"^=+$", err, flags=re.M)
    for block in blocks:
        m = re.search(r"WARNING: ThreadSanitizer: (.+?) \(pid=\d+\)", block)
        if not m or m.group(1) in found:
            continue
        lines = [m.group(0).split(": ", 1)[1].rsplit(" (pid", 1)[0]]
        for ln in block.splitlines():
            s = ln.strip()
            if re.match(r"(Write|Read|Previous|Atomic|Mutex|Cycle|Location)",
                        s):
                lines.append(s[:110])
            elif re.match(r"#\d+ ", s) and len(lines) < 12:
                s = re.sub(r" \(\S+\+0x[0-9a-f]+\)( \(BuildId: \w+\))?", "",
                           s)
                lines.append("  " + s.replace(top + "/", "")[:110])
        found[m.group(1)] = "\n".join(lines[:12])
    return found


def group_races(ctx):
    rep = ctx.rep
    rep.section("races")
    if ctx.args.quick:
        core.quick_skip(rep, "ThreadSanitizer")
        return
    if not ctx.need_binary("races", core.selected(ctx.args, "makefile")):
        return
    if not core.have("cc"):
        rep.skip("ThreadSanitizer", "cc not installed")
        return
    binary, why = tsan_build(ctx)
    if binary is None:
        rep.skip("ThreadSanitizer", why)
        return
    outs = parallel(lambda argv: ctx.run(argv, timeout=60, tag="tsan",
                                         prog=[binary], env=TSAN_ENV),
                    TSAN_CASES)
    if any("FATAL: ThreadSanitizer" in o.err for o in outs) and \
            core.have("setarch"):
        arch = os.uname().machine
        outs = parallel(lambda argv: ctx.run(
            argv, timeout=60, tag="tsan-R",
            prog=["setarch", arch, "-R", binary], env=TSAN_ENV), TSAN_CASES)
    if any("FATAL: ThreadSanitizer" in o.err for o in outs):
        rep.skip("ThreadSanitizer", "it does not start on this system: "
                 + tail(outs[0].err, 1))
        return
    found = {}
    where = {}
    for argv, out in zip(TSAN_CASES, outs):
        for kind, text in tsan_reports(out.err, ctx.code_dir()).items():
            if kind not in found:
                found[kind] = text
                where[kind] = ctx.cmd(argv, "./codexion (-fsanitize=thread)")
    if not found:
        rep.check(f"ThreadSanitizer: no data race, no lock-order inversion "
                  f"({len(TSAN_CASES)} runs)", True)
    for kind, text in found.items():
        quote = "mutex" if "race" in kind else None
        warn(rep, f"ThreadSanitizer: {kind}", f"{text}\n{where[kind]}",
             quote)


# --------------------------------------------------------------------------
# static groups
# --------------------------------------------------------------------------

def headers(top):
    return [os.path.join(r, f) for r, dirs, fs in os.walk(top)
            for f in sorted(fs) if f.endswith(".h")]


def group_files(ctx):
    rep = ctx.rep
    rep.section("files")
    top = ctx.src.dir
    if ctx.inside_coders:
        rep.info("the project folder is coders/ itself: README.md is looked "
                 "for in the folder above")
    names = sorted(os.listdir(top))
    ok = "Makefile" in names and ctx.code_problem is None
    alt = [n for n in names if n.lower() == "makefile" and n != "Makefile"]
    got = None if ok else ctx.code_problem or (alt[0] if alt else None)
    ko(rep, "Makefile at the root of the repository", ok, "files", got=got)
    if ctx.inside_coders or ctx.code == "coders":
        rep.old_subject("Makefile and sources in coders/ (v1.4: the "
                        "Makefile at the root, the sources in any folder)")
    srcs, _ = core.c_sources(top)
    heads = headers(top)
    ko(rep, f".c files ({len(srcs)}) and .h files ({len(heads)})",
       bool(srcs and heads), "files",
       got=None if srcs and heads else
       ("no .c file" if not srcs else "no .h file"))
    libft = []
    for root, dirs, files in os.walk(top):
        dirs[:] = [x for x in dirs if not x.startswith(".")]
        if "libft" in dirs:
            libft.append(os.path.relpath(os.path.join(root, "libft"), top)
                         + "/")
    for s in srcs + heads:
        if re.search(r'#\s*include\s*[<"][^>"]*libft', read_text(s) or ""):
            libft.append(os.path.relpath(s, top))
    ko(rep, "libft not used", not libft, "libft",
       got=None if not libft else ", ".join(libft[:4]))


def group_norm(ctx):
    rep = ctx.rep
    rep.section("norm")
    # "All your files and functions are included in the norm check"
    core.check_norm(rep, ctx.src.dir)


def group_makefile(ctx):
    rep = ctx.rep
    rep.section("makefile")
    if ctx.code is None:
        rep.check("Makefile present", False, detail="no Makefile in the "
                  "project")
        return
    if not core.have("make"):
        rep.skip("makefile", "make not installed")
        return
    with core.Workspace(ctx.project, prefix="42next-cdx-mk-",
                        source=ctx.src) as mk:
        d = mk.path(ctx.code)
        text = core.makefile_text(d)
        built = core.check_makefile(rep, d, NAME)
        if text is None:
            return
        dry = core.run(["make", "-n", "-B"], cwd=d, timeout=60,
                       env={"MAKEFLAGS": ""})
        lines = core.output(dry)
        if dry.rc == 0 and not re.search(r"(^|\s)-l?pthread\b", lines):
            warn(rep, "-pthread is not in the Makefile's commands",
                 "make -n -B: no -pthread nor -lpthread", "pthread")
    if not built:
        return
    if ctx.build() is None:
        return
    srcs, incs = ctx.built_sources()
    out = ctx.ws.tmp("codexion_flags")
    cmd = ["cc", "-Wall", "-Wextra", "-Werror", "-pthread"]
    for inc in incs:
        cmd += ["-I", inc]
    res = core.run(cmd + srcs + ["-o", out], timeout=300)
    ko(rep, "compiles with cc -Wall -Wextra -Werror -pthread", res.rc == 0,
       "pthread", detail=None if res.rc == 0 else
       core.short_errors(core.output(res).replace(ctx.code_dir() + "/", "")))


def nm_data_symbols(objs):
    """-> (globals, file statics) from nm. A static variable inside a
    function is allowed (its name holds a dot)."""
    glob, fstat = [], []
    for o in objs:
        res = core.run(["nm", o], timeout=30)
        for line in res.out.decode("utf-8", "replace").splitlines():
            parts = line.split()
            if len(parts) != 3:
                continue
            kind, name = parts[1], parts[2]
            if kind.upper() not in DATA_KINDS or "." in name:
                continue
            (glob if kind.isupper() else fstat).append(
                f"{name} ({os.path.basename(o)[:-2]}.c)")
    return glob, fstat


def c_name(sym):
    sym = core.chk_name(sym)
    return re.sub(r"^__isoc(99|23)_", "", sym)


def group_functions(ctx):
    rep = ctx.rep
    rep.section("functions")
    binary = ctx.need_binary("functions",
                             core.selected(ctx.args, "makefile"))
    if not binary:
        return
    srcs, incs = ctx.built_sources()
    syms = core.external_symbols([binary])
    if syms is None:
        rep.skip("external functions", "nm not installed")
    else:
        names = {c_name(s) for s in syms} - NOT_CALLS
        bad = sorted(n for n in names if n not in ALLOWED
                     and n not in MADE_BY_COMPILER)
        made = names & MADE_BY_COMPILER
        if made:
            written = set()
            for s in srcs:
                calls = core.source_calls(s, incs, workdir=ctx.ws.root)
                if calls:
                    written |= {c_name(c) for c in calls}
            bad += sorted(made & written)
        ko(rep, "external functions: only the subject's list", not bad,
           "functions", got=None if not bad else "forbidden: "
           + ", ".join(bad))
        if rep.verbose:
            rep.info("used: " + ", ".join(sorted(names - set(bad))))
        ko(rep, "pthread_create used (one thread per coder)",
           "pthread_create" in names, "thread")
        ko(rep, "pthread_mutex_lock used (dongles, output)",
           "pthread_mutex_lock" in names, "mutex")
    objdir = ctx.ws.tmp("objs")
    os.makedirs(objdir, exist_ok=True)

    def compile_one(src):
        obj = os.path.join(objdir, os.path.basename(src)[:-2] + ".o")
        cmd = ["cc", "-c", "-w", "-pthread", src, "-o", obj]
        for inc in incs:
            cmd += ["-I", inc]
        return obj if core.run(cmd, timeout=120).rc == 0 else None
    objs = [o for o in parallel(compile_one, srcs) if o]
    if core.have("nm") and objs:
        glob, fstat = nm_data_symbols(objs)
        ko(rep, "no global variable", not glob, "global",
           got=None if not glob else ", ".join(glob[:6]))
        if fstat:
            warn(rep, "file-scope static variable(s): "
                 + ", ".join(fstat[:6]), "a static variable at file scope "
                 "is a global one for most graders", "global")
    heap = []
    for s in srcs + headers(ctx.code_dir()):
        text = read_text(s) or ""
        if re.search(r"heap|priority|prio_?q|pqueue|sift|percolat|"
                     r"bubble_?(up|down)", text, re.I):
            heap.append(os.path.basename(s))
    if heap:
        rep.check("priority queue (heap) in the sources: "
                  + ", ".join(sorted(set(heap))[:4]), True)
    else:
        warn(rep, "no trace of a priority queue (heap) in the sources",
             "no heap / priority / sift... in the .c and .h files", "heap")


SECTION_BLOCKING = r"blocking|bloquant|bloqueant|bloccant|blockier"
SECTION_SYNC = r"synchroni[sz]|sincroni[zs]"
TOPICS = [("deadlock / Coffman", r"deadlock|coffman|interblocage|"
           r"interbloqueo|impasse"),
          ("starvation", r"starv|famine|inanici"),
          ("cooldown", r"cooldown|cool.down|refroidissement"),
          ("burnout detection", r"burn.?out|monitor"),
          ("log serialization", r"log|print|output|serial")]
EN_WORDS = {"the", "and", "is", "of", "to", "with", "this", "for", "are",
            "it", "in", "you", "your"}
OTHER_WORDS = {"le", "la", "les", "des", "est", "et", "une", "pour", "avec",
               "dans", "du", "el", "los", "las", "del", "que", "con", "por",
               "una", "para", "um", "uma", "não", "il", "di", "che", "der",
               "die", "und", "ist"}


def group_readme(ctx):
    rep = ctx.rep
    rep.section("readme")
    top = ctx.src.dir
    if ctx.inside_coders:
        top = os.path.dirname(os.path.normpath(ctx.project))
    if not core.check_readme(rep, top):
        return
    text = read_text(os.path.join(top, "README.md")) or ""
    lines = text.splitlines()
    heads = core.readme_headings(lines)
    blocking = next((h for h in heads if re.search(SECTION_BLOCKING, h)),
                    None)
    ko(rep, '"Blocking cases handled" section', blocking is not None,
       "readme_blocking")
    sync = next((h for h in heads if re.search(SECTION_SYNC, h)), None)
    ko(rep, '"Thread synchronization mechanisms" section', sync is not None,
       "readme_sync")
    if blocking is not None:
        body = section_text(lines, blocking)
        miss = [t for t, rx in TOPICS if not re.search(rx, body, re.I)]
        if miss:
            warn(rep, "\"Blocking cases handled\" does not mention: "
                 + ", ".join(miss), quote="readme_blocking")
    if sync is not None:
        body = section_text(lines, sync)
        if not re.search(r"mutex", body, re.I):
            warn(rep, "\"Thread synchronization mechanisms\" does not "
                 "mention the mutexes", quote="readme_sync")
    words = re.findall(r"[a-zà-ÿ]+", text.lower())
    en = sum(w in EN_WORDS for w in words)
    oth = sum(w in OTHER_WORDS for w in words)
    english = not (oth > en and oth >= 20)
    ko(rep, "README.md written in English", english, "readme_en",
       got=None if english else
       f"{oth} French / Spanish / ... words, {en} English ones")
    if not english:
        rep.old_subject("a README in another language (v1.0: English "
                        "recommended, not mandatory)")


def section_text(lines, heading):
    """The lines under a heading (lower case, as readme_headings gives
    it), up to the next heading of any level."""
    out, inside = [], False
    for i, ln in enumerate(lines):
        is_head = ln.startswith("#") or (
            ln.strip() and i + 1 < len(lines)
            and re.fullmatch(r"\s*(=+|-+)\s*", lines[i + 1]))
        name = re.sub(r"^#+\s*", "", ln).strip().lower()
        if is_head:
            if inside:
                break
            inside = name == heading
            continue
        if inside:
            out.append(ln)
    return "\n".join(out)


def group_repo(ctx):
    rep = ctx.rep
    rep.section("repo")
    core.check_repo(rep, ctx.project, binaries=(NAME,))


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

ORDER = [("files", group_files), ("norm", group_norm),
         ("makefile", group_makefile), ("functions", group_functions),
         ("readme", group_readme), ("repo", group_repo),
         ("args", group_args), ("sim", group_sim),
         ("burnout", group_burnout), ("stress", group_stress),
         ("leaks", group_leaks), ("races", group_races)]


def main():
    args = core.parse_args("Codexion tester", GROUPS)
    if not os.path.isdir(args.project):
        print(core.red(f"project directory not found: {args.project}"))
        return 2
    core.header("Codexion", args.project, subject="1.4",
                note="./codexion runs inside a temporary copy; every line "
                     "it prints is read back", verbose=args.verbose)
    rep = core.Report(verbose=args.verbose)
    with core.Workspace(args.project, prefix="42next-cdx-src-") as src, \
            core.Workspace(args.project, keep=args.keep,
                           prefix="42next-cdx-", source=src) as ws:
        ctx = Ctx(args, rep, ws, src)
        todo = [(g, f) for g, f in ORDER if core.selected(args, g)]
        needs = {"functions", "args", "sim", "burnout", "stress", "leaks",
                 "races"}
        if ctx.code is not None and any(g in needs or g == "makefile"
                                        for g, _ in todo):
            # the build starts at once, next to the static groups
            threading.Thread(target=safe_build, args=(ctx,),
                             daemon=True).start()
        run_groups(ctx, todo)
    return rep.finish()


def safe_build(ctx):
    try:
        ctx.build()
    except BaseException:
        pass


def run_groups(ctx, todo):
    """Run the groups at the same time, print them in the usual order."""
    def background(fn):
        sub = copy.copy(ctx)
        sub.rep = core.Recorder(ctx.rep.verbose)
        fn(sub)
        return sub.rep

    pool = futures.ThreadPoolExecutor(max_workers=max(2, len(todo)))
    try:
        jobs = {gid: pool.submit(background, fn) for gid, fn in todo}
        for gid, fn in todo:
            jobs[gid].result().replay(ctx.rep)
    except BaseException:
        kill_all()
        pool.shutdown(wait=True, cancel_futures=True)
        raise
    pool.shutdown()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nstopped (ctrl-c)")
        sys.exit(130)
