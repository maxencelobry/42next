#!/usr/bin/env python3
"""42next - Fly-in tester (subject v2.6).

    python3 -B run.py --project DIR [--only g1,g2] [--list] [--quick]
                      [--verbose] [--keep] [--no-color]

The subject does not name the main script nor say how the map is given:
the command comes from `make -n run` (the .py file it runs, the map file
it passes), else from the .py file at the root with a __main__ block. The
program then runs on map files written by the tester, inside a temporary
copy of the project, and every D<ID>-<zone> / D<ID>-<connection> token it
prints is replayed here, turn by turn: adjacent zones only, no blocked
zone, 2 turns to enter a restricted zone (arrival on the next turn, no
wait on the connection, the connection freed on the arrival turn),
max_drones per zone at the end of each turn, max_link_capacity per
connection, every drone delivered. The number of turns is compared with
the best possible one (worked out for each map of the tester by an exact
search) and, for the map files of the repository, with the optimum of
the subject's table: more turns is a WARN, never a KO ("Speed never
causes a submission to fail").

A restricted move is printed D<ID>-<connection> on the turn the drone
leaves, D<ID>-<zone> on the turn it arrives. The v1.2 forms (only
D<ID>-<zone>, printed when the drone leaves or when it arrives) are still
replayed, so the other rules are checked, but they are a KO (older
subject).

No window is opened: DISPLAY / WAYLAND_DISPLAY are removed, SDL uses its
dummy driver, and stdin gives empty lines (a "press Enter" goes on).
--quick: no 120-drone map, no grid, no map files of the repository.
"""

import ast
import collections
import copy
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from concurrent import futures

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "common"))

import core  # noqa: E402

GROUPS = [
    ("files", "Makefile, .gitignore, the main script at the root"),
    ("makefile", "Makefile rules: install, run, debug, clean, lint (flags)"),
    ("lint", "flake8, mypy with the subject's flags, docstrings, no graph "
             "library, classes"),
    ("readme", "README.md requirements (+ algorithm, visual representation, "
               "example)"),
    ("repo", "repository hygiene"),
    ("parser", "invalid map files: stop with a clear error, no traceback"),
    ("syntax", "valid maps: comments, tags in any order, names, colors"),
    ("rules", "simulations replayed: moves, capacities, restricted, "
              "blocked, unsolvable maps"),
    ("drones", "1 drone, 120 drones, a 12x12 grid"),
    ("maps", "the map files of the repository, the subject's optimum"),
    ("visual", "visual feedback: colored output or a graphical interface"),
]

# Sentences of the subject (v2.6) behind every KO.
Q = {
    "crash": "If your program crashes due to unhandled exceptions during "
             "the review, it will be considered non-functional.",
    "parse": "Any other parsing error must stop the program and return a "
             "clear error message indicating the line and cause.",
    "first": "The first line must define the number of drones using "
             "nb_drones: <positive_integer>.",
    "start_end": "There must be exactly one start_hub: zone and one "
                 "end_hub: zone.",
    "unique": "Each zone must have a unique name and valid integer "
              "coordinates.",
    "defined": "Connections must link only previously defined zones using "
               "connection: <zone1>-<zone2> [metadata].",
    "dup_link": "The same connection must not appear more than once (e.g., "
                "a-b and b-a are considered duplicates).",
    "meta": "Any metadata block (e.g., [zone=... color=...] for zones, "
            "[max_link_capacity=...] for connections) must be syntactically "
            "valid.",
    "type": "Zone types must be one of: normal, blocked, restricted, "
            "priority. Any invalid type must raise a parsing error.",
    "cap": "Capacity values (max_drones for zones, max_link_capacity for "
           "connections) must be positive integers.",
    "order": "Tags inside brackets can appear in any order.",
    "comments": "Comments start with '#' and are ignored.",
    "names": "Zone names can use any valid characters except dashes and "
             "spaces.",
    "hub_cap": "If such metadata is present on those two zones, it is "
               "ignored and is not a validation error.",
    "unsolvable": "the program must detect it and report it clearly "
                  "instead of crashing or running indefinitely.",
    "colors": "Accepted values for color are any valid single-word strings "
              "(e.g., red, blue, gray). There is no fixed list of allowed "
              "colors.",
    "optional": "All metadata is optional and enclosed in brackets [...] "
                "with default values",
    "any": "The program must be able to handle any number of drones.",
    "format": "Each movement must follow the format: D<ID>-<zone>, or "
              "D<ID>-<connection> in case of drones still in flight toward "
              "restricted zones.",
    "in_flight": "Move to a connection towards a restricted zone (that "
                 "requires 2 turns to be reached). In this case, the drone "
                 "MUST reach its destination during the next turn. It can't "
                 "wait extra turns on the connection.",
    "end": "The simulation ends when all drones have reached the end zone.",
    "adjacent": "Move to an adjacent connected zone (if capacity allows).",
    "blocked": "blocked - Inaccessible zone. Drones must not enter or pass "
               "through this zone. Any path using it is invalid.",
    "restricted": "restricted - A sensitive or dangerous zone. Movement to "
                  "this zone costs 2 turns.",
    "transit": "For multi-turn movements (restricted zones), the drone "
               "occupies the connection during transit and MUST arrive at "
               "the destination after the specified number of turns.",
    "zone_cap": "A drone may not move into a zone that would exceed its "
                "maximum capacity.",
    "link_cap": "Connection capacity (max_link_capacity) defined on "
                "connections limits how many drones can traverse the same "
                "connection simultaneously.",
    "delivered": "Drones that reach the end zone are considered delivered "
                 "and are no longer tracked.",
    "fewest": "the main objective is to move all drones from the start zone "
              "to the end zone in the fewest possible simulation turns.",
    "priority": "priority - A preferred zone. Movement to this zone costs 1 "
                "turn but should be prioritized in pathfinding.",
    "bench": "Meeting a map's optimum demonstrates a well-optimized "
             "implementation; missing it is not a failure, but will be "
             "recorded during peer evaluation.",
    "visual": "Visual Representation: Your implementation must provide "
              "visual feedback of the simulation",
    "graph": "Any library that helps with graph logic is forbidden. (such "
             "as networkx, graphlib, etc.)",
    "oop": "The project must be completely object-oriented.",
    "root": "Place all your files at the root of your repository.",
    "flake8": "Your activity must adhere to the flake8 coding standard.",
    "mypy": "The project must be completely typesafe. Using flake8 and "
            "mypy is mandatory.",
    "docstring": "Include docstrings in functions and classes following "
                 "PEP 257",
    "makefile": "Include a Makefile in your activity to automate common "
                "tasks. It must contain the following rules",
    "lint": "lint: flake8 . and mypy . --warn-return-any "
            "--warn-unused-ignores --ignore-missing-imports "
            "--disallow-untyped-defs --check-untyped-defs",
    "run": "run: Execute the main script of your activity",
    "debug": "debug: Run the main script in debug mode using Python's "
             "built-in debugger (e.g., pdb).",
    "clean": "clean: Remove temporary files or caches (e.g., __pycache__, "
             ".mypy_cache)",
    "install": "install: Install activity dependencies using pip, uv, pipx, "
               "or any other package manager of your choice.",
    "gitignore": "Include a .gitignore file to exclude Python artifacts.",
    "readme_algo": "A detailed description of your algorithm choices and "
                   "implementation strategy must also be included.",
    "readme_visual": "Documentation of the visual representation features "
                     "and how they enhance the user experience.",
    "readme_example": "Example input and expected output demonstrating the "
                      "program's functionality.",
}

LINT_FLAGS = ("--warn-return-any", "--warn-unused-ignores",
              "--ignore-missing-imports", "--disallow-untyped-defs",
              "--check-untyped-defs")
SKIP_DIRS = {".git", "__pycache__", ".mypy_cache", ".venv", "venv", "env",
             "build", "dist", "node_modules", ".tox", ".pytest_cache"}
GRAPH_LIBS = ("networkx", "graphlib", "igraph", "rustworkx", "retworkx",
              "graph_tool", "dijkstar", "pathfinding", "scipy.sparse.csgraph")
GUI_LIBS = ("pygame", "tkinter", "matplotlib", "pyglet", "arcade", "curses",
            "rich", "colorama", "termcolor", "blessed", "textual", "PyQt5",
            "PyQt6", "PySide6", "kivy", "plotly", "mlx", "turtle")
ZONE_TYPES = ("normal", "blocked", "restricted", "priority")

TRACEBACK = "Traceback (most recent call last)"
ERRORISH = re.compile(
    r"error|invalid|must|missing|cannot|can't|could not|couldn't|not found|"
    r"unknown|expected|wrong|\bbad\b|duplicate|already|undefined|not "
    r"defined|positive|should|no such|usage|not a |not allowed|incorrect|"
    r"illegal|unable|exist|required|empty|malformed|erreur|line \d", re.I)
ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*"
                     r"(?:\x07|\x1b\\)|\x1b[()*+][0-9A-Za-z]|"
                     r"\x1b[=>78DEHMNOc]")
UNSOLVED = re.compile(r"no (?:valid |possible )?(?:path|route|way)|"
                      r"unreachable|unsolvable|disconnected|impossible|"
                      r"not reachable|no solution|cannot reach", re.I)
TOKEN_RE = re.compile(r"D(\d+)-(\S+)")
LABEL_RE = re.compile(r"(?i)\b(?:turn|step|tour|round|t)\s*#?\s*(\d+)")

PY = shutil.which("python3") or sys.executable
TIMEOUT = 20


def ko(rep, name, ok, quote, expected=None, got=None, detail=None):
    """rep.check with the subject sentence as the last detail line."""
    lines = [detail] if detail else []
    lines.append(f'subject: "{Q[quote]}"')
    return rep.check(name, ok, expected=expected, got=got,
                     detail="\n".join(lines))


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


def plain(text):
    """Terminal text without escape sequences nor \\r."""
    text = ANSI_RE.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "".join(c for c in text if c in "\n\t" or ord(c) >= 32)


def tail(text, n=8, width=150):
    lines = [ln.rstrip() for ln in plain(text).splitlines() if ln.strip()]
    out = [ln[:width] for ln in lines[-n:]]
    return "\n".join(out) if out else "(nothing printed)"


def traceback_tail(text, n=6):
    text = plain(text)
    i = text.rfind(TRACEBACK)
    if i < 0:
        return tail(text, n)
    lines = [ln for ln in text[i:].splitlines() if ln.strip()]
    return "\n".join(lines[:1] + lines[1:][-(n - 1):])


def py_files(top):
    out = []
    for root, dirs, files in os.walk(top):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS
                         and not d.startswith("."))
        out += [os.path.join(root, f) for f in sorted(files)
                if f.endswith(".py")]
    return out


# --------------------------------------------------------------------------
# the map format (subject, chapter 6 and 7.4)
# --------------------------------------------------------------------------

class MapError(Exception):
    def __init__(self, line, msg):
        super().__init__(f"line {line}: {msg}")
        self.line = line
        self.msg = msg


class Map:
    def __init__(self):
        self.nb = 0
        self.zones = {}         # name -> (x, y, type, color, max_drones)
        self.start = None
        self.end = None
        self.links = {}         # frozenset({a, b}) -> max_link_capacity
        self.names = {}         # frozenset({a, b}) -> "a-b" as written
        self.adj = {}

    def kind(self, z):
        return self.zones[z][2]

    def cap(self, z):
        return self.zones[z][4]


def split_meta(rest, line):
    """'a 1 2 [x=y z=w]' -> ('a 1 2', {'x': 'y', 'z': 'w'})"""
    if "[" not in rest and "]" not in rest:
        return rest.strip(), {}
    m = re.fullmatch(r"(.*?)\s*\[([^\[\]]*)\]\s*", rest)
    if not m:
        raise MapError(line, "metadata block not closed / not at the end")
    meta = {}
    for tag in m.group(2).split():
        k, eq, v = tag.partition("=")
        if not eq or not k or not v:
            raise MapError(line, f"bad metadata tag {tag!r}")
        if k in meta:
            raise MapError(line, f"metadata {k} given twice")
        meta[k] = v
    return m.group(1).strip(), meta


def positive(value, line, what):
    if not re.fullmatch(r"\+?\d+", value) or int(value) <= 0:
        raise MapError(line, f"{what} must be a positive integer")
    return int(value)


def parse_map(text):
    """The map as the subject describes it, or MapError(line, cause)."""
    m = Map()
    first = True
    for no, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, colon, rest = line.partition(":")
        key = key.strip()
        if not colon:
            raise MapError(no, "no 'key:' at the start of the line")
        if first:
            if key != "nb_drones":
                raise MapError(no, "the first line must be nb_drones:")
            m.nb = positive(rest.strip(), no, "nb_drones")
            first = False
            continue
        if key in ("start_hub", "end_hub", "hub"):
            body, meta = split_meta(rest, no)
            parts = body.split()
            if len(parts) != 3:
                raise MapError(no, "expected <name> <x> <y>")
            name, x, y = parts
            if not all(re.fullmatch(r"[+-]?\d+", v) for v in (x, y)):
                raise MapError(no, "coordinates must be integers")
            if name in m.zones:
                raise MapError(no, f"zone {name} defined twice")
            if "-" in name:
                raise MapError(no, f"zone name {name} holds a dash")
            for k in meta:
                if k not in ("zone", "color", "max_drones"):
                    raise MapError(no, f"unknown metadata {k}")
            kind = meta.get("zone", "normal")
            if kind not in ZONE_TYPES:
                raise MapError(no, f"unknown zone type {kind}")
            # max_drones on start_hub / end_hub: ignored, not an error
            cap = positive(meta["max_drones"], no, "max_drones") \
                if "max_drones" in meta and key == "hub" else 1
            m.zones[name] = (int(x), int(y), kind, meta.get("color"), cap)
            m.adj[name] = set()
            if key == "start_hub":
                if m.start is not None:
                    raise MapError(no, "second start_hub")
                m.start = name
            elif key == "end_hub":
                if m.end is not None:
                    raise MapError(no, "second end_hub")
                m.end = name
        elif key == "connection":
            body, meta = split_meta(rest, no)
            pair = split_link(body.strip(), m.zones)
            if pair is None:
                raise MapError(no, f"{body.strip()!r}: not two defined zones")
            for k in meta:
                if k != "max_link_capacity":
                    raise MapError(no, f"unknown metadata {k}")
            key2 = frozenset(pair)
            if len(key2) != 2:
                raise MapError(no, "a zone connected to itself")
            if key2 in m.links:
                raise MapError(no, "connection given twice")
            m.links[key2] = positive(meta["max_link_capacity"], no,
                                     "max_link_capacity") \
                if "max_link_capacity" in meta else 1
            a, b = pair
            m.names[key2] = f"{a}-{b}"
            m.adj[a].add(b)
            m.adj[b].add(a)
        elif key == "nb_drones":
            raise MapError(no, "nb_drones given twice")
        else:
            raise MapError(no, f"unknown line type {key!r}")
    if first:
        raise MapError(1, "no nb_drones line")
    if m.start is None or m.end is None:
        raise MapError(no if text.strip() else 1, "no start_hub / end_hub")
    return m


def split_link(body, zones):
    """'a-b' -> (a, b) with both zones defined (tried at every dash: an
    invalid map may still hold one in a name)."""
    if " " in body:
        return None
    for i, c in enumerate(body):
        if c == "-" and body[:i] in zones and body[i + 1:] in zones:
            return body[:i], body[i + 1:]
    return None


# --------------------------------------------------------------------------
# the output: D<ID>-<zone> lines, replayed
# --------------------------------------------------------------------------

class Moves:
    """The turn lines found in the output."""

    def __init__(self, text):
        self.turns = []         # [(turn number, line, [(id, name)])]
        self.blank_turns = []   # same, a blank line between turns = a turn
        self.labelled = False
        self.extra = None       # a turn line with other text on it
        rows, labels = [], []
        pending_blank = 0
        for raw in plain(text).splitlines():
            toks = raw.split()
            if not toks:
                pending_blank += 1
                continue
            i = 0
            while i < len(toks) and not TOKEN_RE.fullmatch(toks[i]):
                i += 1
            ok = i < len(toks) and all(TOKEN_RE.fullmatch(t)
                                       for t in toks[i:])
            if ok and i and (i > 3 or any(TOKEN_RE.search(t)
                                          for t in toks[:i])):
                ok = False
            if not ok:
                pending_blank = 0
                continue
            if i and self.extra is None:
                self.extra = raw.strip()
            moves = [(int(m.group(1)), m.group(2))
                     for m in map(TOKEN_RE.fullmatch, toks[i:])]
            label = LABEL_RE.search(" ".join(toks[:i])) if i else None
            labels.append(int(label.group(1)) if label else None)
            rows.append((raw.strip(), moves, pending_blank if rows else 0))
            pending_blank = 0
        if rows and all(lb is not None for lb in labels) \
                and labels == sorted(set(labels)) and labels[0] >= 0:
            shift = 1 if labels[0] == 0 else 0
            self.labelled = True
            self.turns = [(lb + shift, r[0], r[1])
                          for lb, r in zip(labels, rows)]
        else:
            self.turns = [(i + 1, r[0], r[1]) for i, r in enumerate(rows)]
        t = 0
        for line, moves, blanks in rows:
            t += 1 + blanks
            self.blank_turns.append((t, line, moves))

    def __bool__(self):
        return bool(self.turns)


class Replay:
    """A valid simulation (err None) or the first rule it breaks."""

    def __init__(self):
        self.err = None         # (turn, text, quote)
        self.turns = 0
        self.paths = {}         # id -> [zones]
        self.delivered = 0
        # restricted moves: [turn it leaves, drone, how it is printed when
        # not as the subject says (else None), v1.2 form]
        self.forms = []


def resolve(m, name, cur):
    """Destination named by a token: a zone, or a connection 'a-b' (a
    drone in transit) seen from the zone the drone is in."""
    if name in m.zones:
        return name, False
    pair = split_link(name, m.zones)
    if pair and frozenset(pair) in m.links and cur in pair:
        return (pair[1] if pair[0] == cur else pair[0]), True
    return None, False


def replay(m, turns, arrival):
    """Replay the turns. arrival: a restricted move printed D<ID>-<zone>
    only is read as printed on the turn the drone arrives (else on the turn
    it leaves). A D<ID>-<connection> token is always the turn it leaves."""
    r = Replay()
    errs = []

    def err(t, text, quote):
        errs.append((t, text, quote))

    per = {}
    lines = {}
    for t, line, moves in turns:
        lines[t] = line
        seen = set()
        for d, name in moves:
            if d in seen:
                err(t, f"D{d} moves twice in one turn", "format")
            seen.add(d)
            per.setdefault(d, []).append((t, name))
    if len(per) > m.nb:
        extra = sorted(per)[m.nb:]
        err(min(per[extra[0]])[0], f"{len(per)} drones moved, the map has "
            f"{m.nb} (D{extra[0]}...)", "format")
    last = max((t for t, _, _ in turns), default=0)
    stays = []                  # (drone, zone, from turn, to turn)
    on_link = []                # (drone, link, turn)
    forms = r.forms

    def form(i, text, old=False):
        if forms[i][2] is None:
            forms[i][2:] = [text, old]

    for d, toks in sorted(per.items()):
        cur, free, notice, done = m.start, 1, None, None
        since = 0               # end of the turn the drone arrived in cur
        path = [cur]
        late = None             # arrival turn of a crossing not printed
        for t, name in toks:
            if notice:
                at, goal, frm, i = notice
                notice = None
                dest = resolve(m, name, frm)[0] if t == at else None
                if dest == goal:
                    if name != goal:
                        form(i, f"D{d}-{name} again on turn {t}, the turn "
                             f"D{d} arrives in {goal} (D{d}-{goal} expected)")
                        late = at
                    continue
                form(i, f"no D{d}-{goal} on turn {at}, the turn D{d} "
                     f"arrives in {goal}")
                late = at
            if late is not None:
                pair = split_link(name, m.zones)
                if name == cur or (pair and set(pair) == {path[-2], cur}):
                    err(t, f"D{d}-{name}: D{d} left {path[-2]} on turn "
                        f"{late - 1}, it must arrive in restricted {cur} on "
                        f"turn {late}, not wait on the connection",
                        "in_flight")
                    break
                late = None
            if done is not None:
                err(t, f"D{d}-{name}: D{d} was delivered at turn {done}",
                    "delivered")
                break
            dest, transit = resolve(m, name, cur)
            if dest is None:
                err(t, f"D{d}-{name}: no zone {name!r} (D{d} is in {cur})",
                    "format")
                break
            if dest == cur:
                continue
            if frozenset((cur, dest)) not in m.links:
                err(t, f"D{d}-{name}: {cur} and {dest} are not connected",
                    "adjacent")
                break
            if m.kind(dest) == "blocked":
                err(t, f"D{d}-{name}: {dest} is a blocked zone", "blocked")
                break
            cost = 2 if m.kind(dest) == "restricted" else 1
            depart = t - 1 if (arrival and cost == 2 and not transit) else t
            if depart < 1 or depart < free:
                if t <= since:
                    text = f"D{d} is still on its way to restricted {cur} " \
                           f"(it arrives at the end of turn {since})"
                    quote = "transit"
                else:
                    text = f"entering restricted {dest} takes 2 turns, " \
                           f"D{d} " + ("starts in turn 1" if depart < 1 else
                                       f"arrived in {cur} in turn {since}")
                    quote = "restricted"
                err(t, f"D{d}-{name}: {text}", quote)
                break
            arrive = depart + cost - 1
            stays.append((d, cur, since, depart - 1))
            # a restricted connection is freed on the turn the drone
            # arrives: it counts on the turn it leaves only
            on_link.append((d, frozenset((cur, dest)), depart))
            conn = m.names[frozenset((cur, dest))]
            if transit and cost == 1:
                forms.append([depart, d, f"D{d}-{name} on turn {t}: a "
                              f"connection token toward {dest}, which is "
                              f"not restricted (D{d}-{dest} expected)",
                              False])
            elif cost == 2:
                forms.append([depart, d, None, False])
                if depart < t:
                    form(-1, f"D{d}-{name} only on turn {t}, the turn D{d} "
                         f"arrives (D{d}-{conn} expected on turn {depart})",
                         True)
                elif not transit:
                    form(-1, f"D{d}-{name} on turn {t}, the turn D{d} "
                         f"leaves {cur} (D{d}-{conn} expected, then "
                         f"D{d}-{dest} on turn {t + 1})", True)
            if cost == 2 and depart == t:
                notice = (t + 1, dest, cur, len(forms) - 1)
            free = arrive + 1
            since = arrive
            cur = dest
            path.append(cur)
            if cur == m.end:
                done = arrive
        if notice:
            form(notice[3], f"no D{d}-{notice[1]} on turn {notice[0]}, the "
                 f"turn D{d} arrives in {notice[1]}")
        r.paths[d] = path
        if done is None:
            stays.append((d, cur, since, None))
        else:
            r.delivered += 1
            last = max(last, done)
    r.turns = last
    # zone capacity at the end of each turn, link use during each turn
    occ = {}
    for d, z, a, b in stays:
        if z in (m.start, m.end):
            continue
        for k in range(max(a, 1), (last if b is None else b) + 1):
            occ.setdefault((z, k), []).append(d)
    for (z, k), ds in occ.items():
        if len(ds) > m.cap(z):
            err(k, f"{z} holds {len(ds)} drones at the end of the turn "
                f"(max_drones={m.cap(z)}): " +
                " ".join(f"D{x}" for x in sorted(ds)), "zone_cap")
    use = {}
    for d, link, k in on_link:
        use.setdefault((link, k), []).append(d)
    for (link, k), ds in use.items():
        if len(ds) > m.links[link]:
            a, b = sorted(link)
            err(k, f"{len(ds)} drones on the connection {a}-{b} "
                f"(max_link_capacity={m.links[link]}): " +
                " ".join(f"D{x}" for x in sorted(ds)), "link_cap")
    if not errs and r.delivered < m.nb:
        left = [f"D{d} (in {r.paths[d][-1]})" for d in sorted(per)
                if r.paths[d][-1] != m.end]
        never = m.nb - len(per)
        text = f"{m.nb - r.delivered}/{m.nb} drones not delivered"
        if left:
            text += ": " + " ".join(left[:5])
        if never:
            text += f"; {never} drone(s) never moved"
        err(last, text, "end")
    if errs:
        t, text, quote = min(errs, key=lambda e: e[0])
        line = lines.get(t)
        r.err = (t, text + (f"\nturn {t}: {line[:150]}" if line else ""),
                 quote)
    return r


def best_replay(m, moves):
    """The reading of the output that breaks no rule (else the one that
    goes furthest)."""
    readings = [(moves.turns, False)]
    restricted = any(m.kind(z) == "restricted" for z in m.zones)
    if restricted:
        readings.append((moves.turns, True))
    if not moves.labelled and moves.blank_turns != moves.turns:
        readings.append((moves.blank_turns, False))
        if restricted:
            readings.append((moves.blank_turns, True))
    out = None
    for turns, arrival in readings:
        r = replay(m, turns, arrival)
        if r.err is None:
            return r
        if out is None or r.err[0] > out.err[0]:
            out = r
    return out


# --------------------------------------------------------------------------
# running the program
# --------------------------------------------------------------------------

LIVE: set = set()
LIVE_LOCK = threading.Lock()
STOPPING = threading.Event()


def kill_all():
    STOPPING.set()
    with LIVE_LOCK:
        procs = list(LIVE)
    for p in procs:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (OSError, AttributeError):
            p.kill()


def child_env():
    env = dict(os.environ)
    for k in ("DISPLAY", "WAYLAND_DISPLAY", "PYTHONPATH", "PYTHONSTARTUP",
              "PYTHONHOME"):
        env.pop(k, None)
    env.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8",
                "PYTHONUNBUFFERED": "1", "TERM": "xterm-256color",
                "COLUMNS": "160", "LINES": "50", "SDL_VIDEODRIVER": "dummy",
                "SDL_AUDIODRIVER": "dummy", "MPLBACKEND": "Agg",
                "PYGAME_HIDE_SUPPORT_PROMPT": "1"})
    return env


class Outcome:
    def __init__(self, rc, out, err, timed_out, elapsed):
        self.rc = rc
        self.raw = out.decode("utf-8", "replace")
        self.text = plain(self.raw)
        self.err = plain(err.decode("utf-8", "replace"))
        self.all = self.text + "\n" + self.err
        self.timed_out = timed_out
        self.elapsed = elapsed
        self.traceback = TRACEBACK in self.all
        self.crashed = rc is not None and rc < 0
        self.moves = Moves(self.raw)

    def status(self):
        if self.timed_out:
            return f"still running after {self.elapsed:.0f}s"
        if self.crashed:
            try:
                return f"killed by {signal.Signals(-self.rc).name}"
            except ValueError:
                return f"killed by signal {-self.rc}"
        return f"exit code {self.rc}"


def run_program(cmd, cwd, timeout):
    if STOPPING.is_set():
        raise KeyboardInterrupt
    start = time.monotonic()
    try:
        proc = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=child_env(),
                                start_new_session=True)
    except OSError as exc:
        return Outcome(127, b"", str(exc).encode(), False, 0.0)
    with LIVE_LOCK:
        LIVE.add(proc)
    timed_out = False
    try:
        try:
            out, err = proc.communicate(b"\n" * 400, timeout=timeout)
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
    return Outcome(None if timed_out else proc.returncode, out or b"",
                   err or b"", timed_out, time.monotonic() - start)


def find_python(project):
    """The project's own venv when there is one (its dependencies are
    there), else python3."""
    for d in (".venv", "venv", "env"):
        exe = os.path.join(project, d, "bin", "python3")
        if os.path.isfile(exe) and os.access(exe, os.X_OK):
            res = core.run([exe, "-c", "pass"], timeout=10)
            if res.rc == 0:
                return exe, f"{d}/bin/python3"
    return PY, "python3"


def looks_like_map(path):
    text = read_text(path, 4096)
    return bool(text) and re.search(r"^\s*nb_drones\s*:", text, re.M) \
        is not None


def find_command(ws_dir):
    """(script argv after python, how it was found) or (None, why).
    The map file is the "{map}" item of the argv."""
    text = core.makefile_text(ws_dir)
    if text and "run" in core.makefile_targets(text) and core.have("make"):
        res = core.run(["make", "-n", "run"], cwd=ws_dir, timeout=30,
                       env={"MAKEFLAGS": ""})
        for line in core.output(res).splitlines():
            try:
                toks = shlex.split(line)
            except ValueError:
                continue
            for i, tok in enumerate(toks):
                if tok == "-m" and i + 1 < len(toks):
                    head, rest = ["-m", toks[i + 1]], toks[i + 2:]
                elif tok.endswith(".py") and os.path.isfile(
                        os.path.join(ws_dir, tok)):
                    head, rest = [tok], toks[i + 1:]
                else:
                    continue
                args = []
                for a in rest:
                    if a in ("&&", "||", ";", "|", ">", ">>", "2>", "<"):
                        break
                    if os.path.isfile(os.path.join(ws_dir, a)) and \
                            looks_like_map(os.path.join(ws_dir, a)):
                        args.append("{map}")
                    else:
                        args.append(a)
                if "{map}" not in args:
                    args.append("{map}")
                return head + args, "make -n run"
    mains = []
    for name in sorted(os.listdir(ws_dir)):
        if name.endswith(".py"):
            src = read_text(os.path.join(ws_dir, name)) or ""
            if re.search(r"__name__\s*==\s*['\"]__main__['\"]", src):
                mains.append(name)
    if not mains:
        return None, "no `run` rule naming a .py file, no .py file with " \
                     "a __main__ block at the root"
    mains.sort(key=lambda n: (not re.search(r"fly|main", n, re.I), n))
    return [mains[0], "{map}"], f"{mains[0]} (has a __main__ block)"


class Ctx:
    def __init__(self, args, rep, ws):
        self.args = args
        self.rep = rep
        self.ws = ws
        self.project = args.project
        self.src = None
        self.argv, self.how = find_command(ws.dir)
        self.python, self.python_name = find_python(args.project)
        self.maps_dir = ws.tmp("maps")
        os.makedirs(self.maps_dir, exist_ok=True)
        self.cache = {}
        self.lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(max(2, os.cpu_count() or 2))
        self.missing = None     # a module the program needs, not installed
        self.timeouts = 0

    def shown(self, map_path):
        argv = [a.replace("{map}", map_path) for a in self.argv]
        return f"{self.python_name} " + " ".join(argv)

    def write_map(self, name, text):
        path = os.path.join(self.maps_dir, name + ".txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def run(self, path, timeout=TIMEOUT):
        """Run the program on a map file, once per (path, text)."""
        key = (path, read_text(path))
        with self.lock:
            fut = self.cache.get(key)
            mine = fut is None
            if mine:
                fut = self.cache[key] = futures.Future()
        if mine:
            try:
                with self.slots:
                    cmd = [self.python] + [a.replace("{map}", path)
                                           for a in self.argv]
                    out = run_program(cmd, self.ws.dir, timeout)
                fut.set_result(out)
            except BaseException as exc:
                fut.set_exception(exc)
        out = fut.result()
        mod = re.search(r"ModuleNotFoundError: No module named "
                        r"'([\w.]+)'", out.all)
        if mod:
            top = mod.group(1).split(".")[0]
            if not (os.path.exists(self.ws.path(top + ".py")) or
                    os.path.isdir(self.ws.path(top))):
                self.missing = top
        return out

    def prefetch(self, paths, timeout=TIMEOUT):
        if len(paths) > 1:
            with futures.ThreadPoolExecutor(len(paths)) as pool:
                list(pool.map(lambda p: self.run(p, timeout), paths))


def need_program(ctx, gid):
    if ctx.argv is None:
        ctx.rep.skip(gid, "no main script found (see files)")
        return False
    return True


def missing_skip(ctx):
    """SKIP the rest of a group (said once) when a module is missing."""
    if ctx.missing:
        if getattr(ctx, "missing_said", False):
            return True
        ctx.missing_said = True
        ctx.rep.skip("rest of this group", f"the program needs the module "
                     f"'{ctx.missing}': run make install (42next uses "
                     ".venv/bin/python3 when the project has one)")
        return True
    return False


# --------------------------------------------------------------------------
# a simulation checked
# --------------------------------------------------------------------------

def check_sim(ctx, label, m, path, best=None, timeout=TIMEOUT):
    """Run, replay, report. Returns the Replay (valid or not) or None."""
    rep = ctx.rep
    if missing_skip(ctx) or ctx.timeouts >= 2:
        return None
    out = ctx.run(path, timeout)
    if missing_skip(ctx):
        return None
    where = "run: " + ctx.shown(path)
    if out.traceback or out.crashed:
        ko(rep, f"{label}: no crash", False, "crash", got=out.status(),
           detail=traceback_tail(out.all) + "\n" + where)
        return None
    if not out.moves:
        if out.timed_out:
            ctx.timeouts += 1
        ko(rep, f"{label}: D<ID>-<zone> turn lines printed", False, "format",
           got=f"{out.status()}, no such line", detail=f"output:\n"
           f"{tail(out.all, 6)}\n{where}")
        if ctx.timeouts >= 2:
            rep.skip("rest of this group", "2 timeouts")
        return None
    r = best_replay(m, out.moves)
    if r.err:
        t, text, quote = r.err
        ko(rep, f"{label}: simulation follows the rules", False, quote,
           got=f"turn {t}: " + text, detail=where)
        if out.timed_out:
            ctx.timeouts += 1
        return r
    name = f"{label}: valid simulation, {r.turns} turn" + \
        ("s" if r.turns != 1 else "")
    if out.timed_out:
        warn(rep, f"{label}: still running {out.elapsed:.0f}s after the last "
             "turn (killed)", "every drone was delivered; a window left "
             "open, or a wait for a key?\n" + where)
    rep.check(name + f" ({out.elapsed:.1f}s)", True)
    check_forms(rep, label, r, where)
    if best is not None:
        if r.turns > best:
            warn(rep, f"{label}: {r.turns} turns, {best} is possible",
                 where, quote="fewest")
        elif r.turns < best:
            rep.info(f"{label}: {r.turns} turns, better than the {best} "
                     "the tester expected")
    if out.moves.extra and not getattr(ctx, "extra_noted", False):
        ctx.extra_noted = True
        rep.info("turn lines with other text, read anyway: "
                 + out.moves.extra[:100])
    return r


def check_forms(rep, label, r, where):
    """Restricted moves: D<ID>-<connection> on the turn the drone leaves,
    D<ID>-<zone> on the turn it arrives."""
    if not r.forms:
        return
    bad = [f for f in r.forms if f[2]]
    name = f"{label}: restricted moves printed D<ID>-<connection>, then " \
        "D<ID>-<zone>"
    if not bad:
        rep.check(name, True)
        return
    ko(rep, name, False, "format",
       got=f"{len(bad)}/{len(r.forms)} move(s) printed otherwise",
       detail=f"turn {bad[0][0]}: {bad[0][2]}\n{where}")
    if any(f[3] for f in bad):
        rep.old_subject("restricted moves printed D<ID>-<zone> only (v1.2 "
                        "output format)")


# --------------------------------------------------------------------------
# the maps of the tester
# --------------------------------------------------------------------------

def lines(*rows):
    return "\n".join(rows) + "\n"


SUBJECT_EXAMPLE = lines(
    "nb_drones: 5",
    "",
    "start_hub: hub 0 0 [color=green]",
    "end_hub: goal 10 10 [color=yellow]",
    "hub: roof1 3 4 [zone=restricted color=red]",
    "hub: roof2 6 2 [zone=normal color=blue]",
    "hub: corridorA 4 3 [zone=priority color=green max_drones=2]",
    "hub: tunnelB 7 4 [zone=normal color=red]",
    "hub: obstacleX 5 5 [zone=blocked color=gray]",
    "connection: hub-roof1",
    "connection: hub-corridorA",
    "connection: roof1-roof2",
    "connection: roof2-goal",
    "connection: corridorA-tunnelB [max_link_capacity=2]",
    "connection: tunnelB-goal")

# name: (text, best number of turns or None, what it checks)
RULE_MAPS = [
    ("example", SUBJECT_EXAMPLE, 5, "the example of the subject"),
    ("linear", lines(
        "nb_drones: 2", "start_hub: start 0 0", "hub: a 1 0", "hub: b 2 0",
        "end_hub: goal 3 0", "connection: start-a", "connection: a-b",
        "connection: b-goal"), 4, "one corridor, 2 drones"),
    ("fork", lines(
        "nb_drones: 3", "start_hub: start 0 0", "hub: up 1 1",
        "hub: down 1 -1", "end_hub: goal 2 0", "connection: start-up",
        "connection: start-down", "connection: up-goal",
        "connection: down-goal"), 3, "two paths"),
    ("max_drones", lines(
        "nb_drones: 4", "start_hub: start 0 0",
        "hub: wide 1 0 [max_drones=2]", "end_hub: goal 2 0",
        "connection: start-wide [max_link_capacity=2]",
        "connection: wide-goal [max_link_capacity=2]"), 3,
     "a zone for 2 drones"),
    ("zone_capacity", lines(
        "nb_drones: 3", "start_hub: start 0 0", "hub: door 1 0",
        "end_hub: goal 2 0", "connection: start-door [max_link_capacity=3]",
        "connection: door-goal [max_link_capacity=3]"), 4,
     "a zone for 1, connections for 3"),
    ("link_capacity", lines(
        "nb_drones: 3", "start_hub: start 0 0",
        "hub: room 1 0 [max_drones=3]", "end_hub: goal 2 0",
        "connection: start-room",
        "connection: room-goal [max_link_capacity=3]"), 4,
     "a zone for 3, a connection for 1"),
    ("restricted", lines(
        "nb_drones: 2", "start_hub: start 0 0",
        "hub: storm 1 0 [zone=restricted color=red]", "hub: p1 0 1",
        "hub: p2 1 1", "hub: p3 2 1", "end_hub: goal 2 0",
        "connection: start-storm", "connection: storm-goal",
        "connection: start-p1", "connection: p1-p2", "connection: p2-p3",
        "connection: p3-goal"), 4, "a restricted shortcut, 2 turns"),
    ("restricted_queue", lines(
        "nb_drones: 2", "start_hub: start 0 0",
        "hub: vault 1 0 [zone=restricted]", "end_hub: goal 2 0",
        "connection: start-vault", "connection: vault-goal"), 4,
     "2 drones queueing for a restricted connection"),
    ("blocked", lines(
        "nb_drones: 2", "start_hub: start 0 0",
        "hub: wall 1 0 [zone=blocked color=gray]", "hub: a 0 1",
        "hub: b 1 1", "end_hub: goal 2 0", "connection: start-wall",
        "connection: wall-goal", "connection: start-a", "connection: a-b",
        "connection: b-goal"), 4, "a blocked shortcut"),
    ("dead_end", lines(
        "nb_drones: 3", "start_hub: start 0 0", "hub: a 1 0",
        "hub: trap 1 1", "hub: trap2 2 1", "end_hub: goal 2 0",
        "connection: start-a", "connection: a-trap",
        "connection: trap-trap2", "connection: a-goal"), 4,
     "a dead end beside the path"),
    ("wide_end", lines(
        "nb_drones: 7", "start_hub: start 0 0", "end_hub: goal 1 0",
        "connection: start-goal [max_link_capacity=3]"), 3,
     "start and end hold every drone"),
    ("long_and_short", lines(
        "nb_drones: 4", "start_hub: start 0 0", "hub: s1 1 0",
        "hub: l1 0 1", "hub: l2 1 1", "hub: l3 2 1",
        "end_hub: goal 2 0", "connection: start-s1",
        "connection: s1-goal", "connection: start-l1",
        "connection: l1-l2", "connection: l2-l3", "connection: l3-goal"),
     4, "a short and a long path, both used"),
]

PRIORITY_MAP = lines(
    "nb_drones: 1", "start_hub: start 0 0", "hub: plain 1 1",
    "hub: fast 1 -1 [zone=priority color=green]", "end_hub: goal 2 0",
    "connection: start-plain", "connection: start-fast",
    "connection: plain-goal", "connection: fast-goal")

UNSOLVABLE_MAP = lines(
    "nb_drones: 2", "start_hub: start 0 0",
    "hub: wall 1 0 [zone=blocked]", "end_hub: goal 2 0",
    "connection: start-wall", "connection: wall-goal")
DISCONNECTED_MAP = lines(
    "nb_drones: 2", "start_hub: start 0 0", "hub: a 1 0", "hub: b 3 0",
    "end_hub: goal 4 0", "connection: start-a", "connection: b-goal")

SYNTAX_MAPS = [
    ("comments", lines(
        "nb_drones: 2", "# the zones", "start_hub: start 0 0", "",
        "   # indented comment", "hub: a 1 0", "end_hub: goal 2 0", "",
        "# the connections", "connection: start-a", "connection: a-goal",
        "# end"), 3, "comments", "comments and blank lines"),
    ("tag_order", lines(
        "nb_drones: 3", "start_hub: start 0 0 [color=green]",
        "hub: mid 1 0 [max_drones=2 color=blue zone=priority]",
        "hub: side 1 1 [color=red zone=normal]",
        "end_hub: goal 2 0 [color=yellow]",
        "connection: start-mid [max_link_capacity=2]",
        "connection: mid-goal [max_link_capacity=2]",
        "connection: start-side", "connection: side-goal"), 2, "order",
     "[max_drones=2 color=blue zone=priority]"),
    ("names", lines(
        "nb_drones: 2", "start_hub: Base.Alpha 0 0",
        "hub: zone_2 1 0", "hub: Ünit 1 1", "end_hub: T0W3R 2 0",
        "connection: Base.Alpha-zone_2", "connection: zone_2-T0W3R",
        "connection: Base.Alpha-Ünit", "connection: Ünit-T0W3R"), 2,
     "names", "Base.Alpha, zone_2, Ünit, T0W3R"),
    ("colors", lines(
        "nb_drones: 1", "start_hub: start 0 0 [color=salmon]",
        "hub: a 1 0 [color=darkslateblue]",
        "end_hub: goal 2 0 [color=chartreuse]", "connection: start-a",
        "connection: a-goal"), 2, "colors", "salmon, darkslateblue"),
    ("no_metadata", lines(
        "nb_drones:     2", "start_hub:   start   -3   -7",
        "hub: a  -1 0", "end_hub: goal 4 2", "connection:   start-a",
        "connection: a-goal"), 3, "optional",
     "no brackets, negative coordinates, extra spaces"),
    ("hub_capacity", lines(
        "nb_drones: 4", "start_hub: start 0 0 [max_drones=1]",
        "end_hub: goal 1 0 [max_drones=1 color=red]",
        "connection: start-goal [max_link_capacity=4]"), 1, "hub_cap",
     "max_drones on start_hub / end_hub is ignored"),
]

# name: (text, line of the error, quote, KO when accepted)
BAD_MAPS = [
    ("nb_zero", lines(
        "nb_drones: 0", "start_hub: s 0 0", "end_hub: g 1 0",
        "connection: s-g"), 1, "first", True),
    ("nb_negative", lines(
        "nb_drones: -3", "start_hub: s 0 0", "end_hub: g 1 0",
        "connection: s-g"), 1, "first", True),
    ("nb_word", lines(
        "nb_drones: five", "start_hub: s 0 0", "end_hub: g 1 0",
        "connection: s-g"), 1, "first", True),
    ("nb_missing", lines(
        "start_hub: s 0 0", "end_hub: g 1 0", "connection: s-g"), 1,
     "first", True),
    ("nb_not_first", lines(
        "start_hub: s 0 0", "nb_drones: 2", "end_hub: g 1 0",
        "connection: s-g"), 1, "first", False),
    ("two_starts", lines(
        "nb_drones: 1", "start_hub: s 0 0", "start_hub: s2 0 1",
        "end_hub: g 1 0", "connection: s-g", "connection: s2-g"), 3,
     "start_end", True),
    ("two_ends", lines(
        "nb_drones: 1", "start_hub: s 0 0", "end_hub: g 1 0",
        "end_hub: g2 1 1", "connection: s-g", "connection: s-g2"), 4,
     "start_end", True),
    ("no_end", lines(
        "nb_drones: 1", "start_hub: s 0 0", "hub: a 1 0",
        "connection: s-a"), 4, "start_end", True),
    ("same_name", lines(
        "nb_drones: 1", "start_hub: s 0 0", "hub: a 1 0", "hub: a 2 0",
        "end_hub: g 3 0", "connection: s-a", "connection: a-g"), 4,
     "unique", True),
    ("float_coord", lines(
        "nb_drones: 1", "start_hub: s 0 0", "hub: a 1.5 0",
        "end_hub: g 2 0", "connection: s-a", "connection: a-g"), 3,
     "unique", True),
    ("word_coord", lines(
        "nb_drones: 1", "start_hub: s 0 0", "hub: a x 0",
        "end_hub: g 2 0", "connection: s-a", "connection: a-g"), 3,
     "unique", True),
    ("missing_coord", lines(
        "nb_drones: 1", "start_hub: s 0 0", "hub: a 1",
        "end_hub: g 2 0", "connection: s-a", "connection: a-g"), 3,
     "unique", True),
    ("undefined_zone", lines(
        "nb_drones: 1", "start_hub: s 0 0", "end_hub: g 1 0",
        "connection: s-ghost", "connection: s-g"), 4, "defined", True),
    ("link_before_zone", lines(
        "nb_drones: 1", "start_hub: s 0 0", "connection: s-g",
        "end_hub: g 1 0"), 3, "defined", True),
    ("same_link", lines(
        "nb_drones: 1", "start_hub: s 0 0", "end_hub: g 1 0",
        "connection: s-g", "connection: g-s"), 5, "dup_link", True),
    ("bad_type", lines(
        "nb_drones: 1", "start_hub: s 0 0", "hub: a 1 0 [zone=lava]",
        "end_hub: g 2 0", "connection: s-a", "connection: a-g"), 3,
     "type", True),
    ("max_drones_zero", lines(
        "nb_drones: 1", "start_hub: s 0 0", "hub: a 1 0 [max_drones=0]",
        "end_hub: g 2 0", "connection: s-a", "connection: a-g"), 3,
     "cap", True),
    ("max_drones_word", lines(
        "nb_drones: 1", "start_hub: s 0 0", "hub: a 1 0 [max_drones=two]",
        "end_hub: g 2 0", "connection: s-a", "connection: a-g"), 3,
     "cap", True),
    ("link_cap_negative", lines(
        "nb_drones: 1", "start_hub: s 0 0", "end_hub: g 1 0",
        "connection: s-g [max_link_capacity=-1]"), 4, "cap", True),
    ("unclosed_meta", lines(
        "nb_drones: 1", "start_hub: s 0 0", "hub: a 1 0 [zone=normal",
        "end_hub: g 2 0", "connection: s-a", "connection: a-g"), 3,
     "meta", True),
    ("tag_without_value", lines(
        "nb_drones: 1", "start_hub: s 0 0", "hub: a 1 0 [restricted]",
        "end_hub: g 2 0", "connection: s-a", "connection: a-g"), 3,
     "meta", True),
    ("dash_name", lines(
        "nb_drones: 1", "start_hub: s 0 0", "hub: a-b 1 0",
        "end_hub: g 2 0", "connection: s-a-b", "connection: a-b-g"), 3,
     "names", True),
    ("unknown_line", lines(
        "nb_drones: 1", "start_hub: s 0 0", "end_hub: g 1 0",
        "portal: s 5 5", "connection: s-g"), 4, "parse", True),
    ("empty_file", "", 1, "parse", True),
]


def group_parser(ctx):
    rep = ctx.rep
    rep.section("parser")
    if not need_program(ctx, "parser"):
        return
    paths = {n: ctx.write_map("bad_" + n, t) for n, t, *_ in BAD_MAPS}
    missing_path = os.path.join(ctx.maps_dir, "no_such_map.txt")
    ctx.prefetch(list(paths.values()) + [missing_path])
    if missing_skip(ctx):
        return
    for name, text, line, quote, strict in BAD_MAPS:
        bad = text.splitlines()[line - 1] if text else "(empty file)"
        check_refused(ctx, name, paths[name], line, bad, quote, strict)
    check_refused(ctx, "file_not_found", missing_path, None, None, "parse",
                  True)


def check_refused(ctx, name, path, line, bad, quote, strict):
    rep = ctx.rep
    out = ctx.run(path)
    if missing_skip(ctx):
        return
    where = "run: " + ctx.shown(path) + (f"\nline {line}: {bad}"
                                         if line else "")
    label = f"{name}"
    if out.traceback or out.crashed:
        ko(rep, f"{label}: no crash", False, "crash", got=out.status(),
           detail=traceback_tail(out.all) + "\n" + where)
        return
    if out.timed_out:
        ko(rep, f"{label}: the program stops", False, "parse",
           got=out.status(), detail=f"output:\n{tail(out.all, 4)}\n{where}")
        return
    if out.moves or not ERRORISH.search(out.all):
        what = "the simulation ran" if out.moves else \
            "no error message (" + out.status() + ")"
        if strict:
            ko(rep, f"{label}: refused with an error", False, quote,
               got=what, detail=f"output:\n{tail(out.all, 4)}\n{where}")
        else:
            warn(rep, f"{label}: accepted", f"{what}\n{where}", quote=quote)
        return
    rep.check(f"{label}: refused with an error", True)
    if line is None:
        return
    text = out.all
    shown = re.search(rf"(?<!\d){line}(?!\d)", text) or (
        bad.strip() and bad.strip() in text) or (
        bad.strip() and bad.split(":", 1)[-1].strip() in text)
    if not shown:
        warn(rep, f"{label}: the message does not show the line ({line})",
             f"message: {tail(out.all, 2)}\n{where}", quote="parse")


def group_syntax(ctx):
    rep = ctx.rep
    rep.section("syntax")
    if not need_program(ctx, "syntax"):
        return
    todo = [(n, parse_map(t), ctx.write_map(n, t), best, q, what)
            for n, t, best, q, what in SYNTAX_MAPS]
    ctx.prefetch([p for _, _, p, *_ in todo])
    for name, m, path, best, quote, what in todo:
        if missing_skip(ctx):
            return
        out = ctx.run(path)
        if out.moves or out.traceback or out.crashed or out.timed_out:
            check_sim(ctx, f"{name} ({what})", m, path, best)
        else:
            ko(rep, f"{name}: valid map accepted ({what})", False, quote,
               got="refused: " + tail(out.all, 2),
               detail="run: " + ctx.shown(path))


def group_rules(ctx):
    rep = ctx.rep
    rep.section("rules")
    if not need_program(ctx, "rules"):
        return
    todo = [(n, parse_map(t), ctx.write_map(n, t), best, what)
            for n, t, best, what in RULE_MAPS]
    prio = ctx.write_map("priority", PRIORITY_MAP)
    dead = ctx.write_map("unsolvable", UNSOLVABLE_MAP)
    apart = ctx.write_map("disconnected", DISCONNECTED_MAP)
    ctx.prefetch([p for _, _, p, _, _ in todo] + [prio, dead, apart])
    for name, m, path, best, what in todo:
        check_sim(ctx, f"{name} ({what})", m, path, best)
    if missing_skip(ctx):
        return
    r = check_sim(ctx, "priority (a priority and a normal path, same "
                       "length)", parse_map(PRIORITY_MAP), prio, 2)
    if r and not r.err:
        path = next(iter(r.paths.values()), [])
        if "fast" not in path:
            warn(rep, "priority: the drone did not take the priority zone",
                 "path: " + " -> ".join(path), quote="priority")
    check_unsolvable(ctx, "unsolvable map", UNSOLVABLE_MAP, dead,
                     "the end zone is only reachable through a blocked zone")
    check_unsolvable(ctx, "disconnected map", DISCONNECTED_MAP, apart,
                     "no connection between start-a and b-goal")


def check_unsolvable(ctx, label, text, path, why):
    """A valid map with no way to the end: no crash, no hang, a message."""
    rep = ctx.rep
    out = ctx.run(path)
    where = "run: " + ctx.shown(path) + "\n" + why
    if out.traceback or out.crashed:
        ko(rep, f"{label}: no crash", False, "unsolvable", got=out.status(),
           detail=traceback_tail(out.all) + "\n" + where)
        return
    if out.timed_out:
        ko(rep, f"{label}: the program stops", False, "unsolvable",
           got=out.status(), detail=f"output:\n{tail(out.all, 4)}\n{where}")
        return
    m = parse_map(text)
    r = best_replay(m, out.moves) if out.moves else None
    if r and r.err and r.err[2] in ("blocked", "adjacent"):
        ko(rep, f"{label}: no drone through a blocked zone or a missing "
                "connection", False, r.err[2], got=r.err[1], detail=where)
        return
    said = ERRORISH.search(out.all) or UNSOLVED.search(out.all)
    ko(rep, f"{label}: stops and says the map cannot be solved", bool(said),
       "unsolvable", got=None if said else f"{out.status()}, no message: "
       + tail(out.all, 2).replace("\n", " ; "), detail=None if said
       else where)


def grid_map(n, drones):
    rows = [f"nb_drones: {drones}", "start_hub: start -1 0",
            f"end_hub: goal {n} {n - 1}"]
    for y in range(n):
        for x in range(n):
            meta = ""
            if (x * 7 + y * 3) % 11 == 0:
                meta = " [max_drones=2]"
            elif (x + 2 * y) % 13 == 5 and 0 < x < n - 1:
                meta = " [zone=restricted]"
            elif (3 * x + y) % 17 == 8 and 0 < x < n - 1 and 0 < y < n - 1:
                meta = " [zone=blocked]"
            elif (x + y) % 9 == 4:
                meta = " [zone=priority]"
            rows.append(f"hub: g{x}_{y} {x} {y}{meta}")
    rows.append("connection: start-g0_0 [max_link_capacity=2]")
    for y in range(n):
        for x in range(n):
            if x + 1 < n:
                rows.append(f"connection: g{x}_{y}-g{x + 1}_{y}")
            if y + 1 < n:
                rows.append(f"connection: g{x}_{y}-g{x}_{y + 1}")
    rows.append(f"connection: g{n - 1}_{n - 1}-goal")
    return lines(*rows)


MANY_MAP = lines(
    "nb_drones: 120", "start_hub: start 0 0", "hub: h1 1 -2",
    "hub: h2 1 -1", "hub: h3 1 1", "hub: h4 1 2", "end_hub: goal 2 0",
    *[f"connection: start-h{i}" for i in range(1, 5)],
    *[f"connection: h{i}-goal" for i in range(1, 5)])
ONE_MAP = lines("nb_drones: 1", "start_hub: start 0 0",
                "end_hub: goal 1 0", "connection: start-goal")


def group_drones(ctx):
    rep = ctx.rep
    rep.section("drones")
    if not need_program(ctx, "drones"):
        return
    cases = [("1 drone", ONE_MAP, 1, TIMEOUT)]
    if ctx.args.quick:
        core.quick_skip(rep, "120 drones, 12x12 grid")
    else:
        cases += [("120 drones, 4 paths", MANY_MAP, 31, 40),
                  ("12x12 grid, 20 drones", grid_map(12, 20), None, 40)]
    todo = [(lbl, parse_map(t), ctx.write_map(f"drones{i}", t), best, tmo)
            for i, (lbl, t, best, tmo) in enumerate(cases)]
    with futures.ThreadPoolExecutor(len(todo)) as pool:
        list(pool.map(lambda c: ctx.run(c[2], c[4]), todo))
    for lbl, m, path, best, tmo in todo:
        ctx.timeouts = 0
        r = check_sim(ctx, lbl, m, path, best, tmo)
        if r is None and ctx.missing:
            return


# --------------------------------------------------------------------------
# the map files of the repository
# --------------------------------------------------------------------------

# (level, words in the file name, drones, optimum) from 7.7
TARGETS = [
    ("easy", r"linear", 2, 4), ("easy", r"fork", 4, 6),
    ("easy", r"capacity", 4, 3),
    ("medium", r"dead", 5, 8), ("medium", r"circular|loop", 6, 10),
    ("medium", r"priority", 5, 8),
    ("hard", r"maze", 8, 13), ("hard", r"hell|capacity", 12, 16),
    ("hard", r"ultimate", 15, 26),
]
# the v1.2 maps with another number of drones
OLD_TARGETS = [("easy", r"fork", 3), ("medium", r"priority", 4)]
CHALLENGER = 45
# a map file that needs a bigger network (nodes) gets no exact search
FLOW_LIMIT = 60000


class _Flow:
    """A small flow network, with costs."""

    def __init__(self):
        self.g = []

    def node(self):
        self.g.append([])
        return len(self.g) - 1

    def edge(self, a, b, cap, cost=0):
        self.g[a].append([b, cap, len(self.g[b]), cost])
        self.g[b].append([a, 0, len(self.g[a]) - 1, -cost])
        return a, len(self.g[a]) - 1

    def fill(self, s, t, need, dist=None):
        """Send up to `need` units from s to t, whatever the cost (Dinic);
        with dist, only along the cheapest paths. How many went through."""
        g = self.g
        total = 0
        while total < need:
            level = [-1] * len(g)
            level[s] = 0
            queue = collections.deque([s])
            while queue and level[t] < 0:
                u = queue.popleft()
                for v, cap, _, cost in g[u]:
                    if cap > 0 and level[v] < 0 and (
                            dist is None or dist[v] == dist[u] + cost):
                        level[v] = level[u] + 1
                        queue.append(v)
            if level[t] < 0:
                break
            at = [0] * len(g)       # the next edge to try from each node
            path = []
            u = s
            while total < need:
                if u == t:
                    push = min(need - total, min(e[1] for e in path))
                    for e in path:
                        e[1] -= push
                        g[e[0]][e[2]][1] += push
                    total += push
                    path, u = [], s
                elif at[u] < len(g[u]):
                    e = g[u][at[u]]
                    if e[1] > 0 and level[e[0]] == level[u] + 1 and (
                            dist is None or dist[e[0]] == dist[u] + e[3]):
                        path.append(e)
                        u = e[0]
                    else:
                        at[u] += 1
                elif path:          # a dead end: back one node
                    e = path.pop()
                    u = g[e[0]][e[2]][0]
                    at[u] += 1
                else:
                    break
        return total

    def run(self, s, t, need):
        """The same at the lowest cost: the cheapest paths first."""
        total = 0
        while total < need:
            dist = [None] * len(self.g)
            dist[s] = 0
            queue = collections.deque([s])
            queued = {s}
            while queue:
                u = queue.popleft()
                queued.discard(u)
                for v, cap, _, cost in self.g[u]:
                    if cap > 0 and (dist[v] is None
                                    or dist[u] + cost < dist[v]):
                        dist[v] = dist[u] + cost
                        if v not in queued:
                            queued.add(v)
                            queue.append(v)
            if dist[t] is None:
                break
            total += self.fill(s, t, need - total, dist)
        return total


def _turns_from(m, start, back=False):
    """{zone: fewest turns from start to it (back: from it to start)} for
    a drone alone."""
    near = collections.defaultdict(list)
    for a, b in (tuple(key) for key in m.links):
        near[a].append(b)
        near[b].append(a)
    dist = {start: 0}
    todo = collections.deque([start])
    while todo:
        u = todo.popleft()
        for v in near[u]:
            if "blocked" in (m.kind(u), m.kind(v)):
                continue
            into = m.kind(u if back else v)
            d = dist[u] + (2 if into == "restricted" else 1)
            if v not in dist or d < dist[v]:
                dist[v] = d
                todo.append(v)
    return dist


def _time_flow(m, turns, there, back):
    """The drones as a flow over `turns` turns: a node per zone and turn
    (its max_drones), a move costs 1 and uses its connection on the turn
    the drone leaves, a restricted zone is reached a turn later. Only the
    turns when a drone can be in a zone and still arrive in time: there
    and back are the turns from the start and to the end."""
    f = _Flow()
    zones = [z for z in there if z in back]
    inn, out = {}, {}
    for z in zones:
        for t in range(there[z], turns - back[z] + 1):
            inn[z, t], out[z, t] = f.node(), f.node()
            f.edge(inn[z, t], out[z, t],
                   m.nb if z in (m.start, m.end) else m.cap(z))
    src, dst = f.node(), f.node()
    f.edge(src, inn[m.start, 0], m.nb)
    f.edge(out[m.end, turns], dst, m.nb)
    moves = {}
    for t in range(turns):
        for z in zones:
            if (z, t) in out and (z, t + 1) in inn:
                f.edge(out[z, t], inn[z, t + 1], m.nb)
        for key, cap in m.links.items():
            a, b = tuple(key)
            for u, v in ((a, b), (b, a)):
                cost = 2 if m.kind(v) == "restricted" else 1
                if (u, t) not in out or (v, t + cost) not in inn:
                    continue
                moves[f.edge(out[u, t], inn[v, t + cost], cap, 1)] = \
                    (u, v, t + 1, key)
    return f, src, dst, moves


def _flow_output(m, turns, f, moves):
    """The output of the flow: the drones follow it one by one."""
    left = collections.defaultdict(collections.Counter)
    for (a, i), (u, v, depart, key) in moves.items():
        e = f.g[a][i]
        if f.g[e[0]][e[2]][1]:
            left[u, depart][v, key] += f.g[e[0]][e[2]][1]
    rows = collections.defaultdict(list)
    for d in range(1, m.nb + 1):
        z, t = m.start, 0
        while z != m.end and t < turns:
            step = next((k for k, n in left[z, t + 1].items() if n), None)
            if step is None:
                t += 1
                continue
            left[z, t + 1][step] -= 1
            z, key = step
            if m.kind(z) == "restricted":
                rows[t + 1].append(f"D{d}-{m.names[key]}")
                t += 1
            rows[t + 1].append(f"D{d}-{z}")
            t += 1
    return "\n".join(" ".join(rows[t]) for t in range(1, turns + 1))


def fewest_turns(m, upper):
    """(fewest turns of any valid output, True when an output with that
    many turns replays clean) by an exact search between the shortest path
    and `upper` (a valid output already took that many); (None, False) for
    a map too big."""
    there, back = _turns_from(m, m.start), _turns_from(m, m.end, True)

    def size(turns):
        return 2 * sum(max(0, turns - there[z] - back[z] + 1)
                       for z in there if z in back)

    def enough(turns):
        f, s, t, _ = _time_flow(m, turns, there, back)
        return f.fill(s, t, m.nb) == m.nb

    # up from the shortest path first, in growing steps: `upper` can be far
    # above the answer (drones sent one by one), and a big network is slow
    low = there[m.end]
    step = 1
    while low < upper:
        turns = min(low + step - 1, upper)
        if size(turns) > FLOW_LIMIT:
            return None, False
        if turns == upper or enough(turns):
            upper = turns
            break
        low = turns + 1
        step *= 2
    while low < upper:
        mid = (low + upper) // 2
        if enough(mid):
            upper = mid
        else:
            low = mid + 1
    f, s, t, moves = _time_flow(m, upper, there, back)
    f.run(s, t, m.nb)
    r = best_replay(m, Moves(_flow_output(m, upper, f, moves)))
    return upper, not r.err and r.turns == upper


def repo_maps(ws_dir):
    found = []
    for root, dirs, files in os.walk(ws_dir):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS
                         and not d.startswith("."))
        for f in sorted(files):
            p = os.path.join(root, f)
            if f.endswith((".py", ".md", ".json", ".toml", ".cfg", ".lock")):
                continue
            try:
                if os.path.getsize(p) > 1 << 20:
                    continue
            except OSError:
                continue
            if looks_like_map(p):
                found.append(p)
    return found


def target_of(rel, nb):
    """("challenger", None), (None, optimum) for a map of the subject's
    table (level in the path, words in the file name, drones), ("old",
    None) for a v1.2 map, or (None, None)."""
    low = rel.lower()
    base = os.path.basename(low)
    if "challenger" in low or re.search(r"impossible|dream", base):
        return "challenger", None
    level = next((lv for lv in ("easy", "medium", "hard") if lv in low),
                 None)
    named = [t for t in TARGETS if t[0] == level and re.search(t[1], base)
             and t[2] == nb]
    if len(named) == 1:
        return None, named[0][3]
    if any(lv == level and re.search(w, base) and n == nb
           for lv, w, n in OLD_TARGETS):
        return "old", None
    return None, None


def group_maps(ctx):
    rep = ctx.rep
    rep.section("maps")
    if not need_program(ctx, "maps"):
        return
    if ctx.args.quick:
        core.quick_skip(rep, "the map files of the repository")
        return
    paths = repo_maps(ctx.src.dir if ctx.src else ctx.ws.dir)
    if not paths:
        rep.info("no map file (nb_drones: ...) in the repository: the "
                 "subject's maps are attached to the subject")
        return
    if len(paths) > 40:
        rep.info(f"{len(paths)} map files: the first 40 are run")
        paths = paths[:40]
    top = ctx.src.dir if ctx.src else ctx.ws.dir
    ctx.prefetch(paths, 40)
    for p in paths:
        if missing_skip(ctx):
            return
        rel = os.path.relpath(p, top).replace(os.sep, "/")
        try:
            m = parse_map(read_text(p) or "")
        except MapError as exc:
            out = ctx.run(p, 40)
            if out.traceback or out.crashed:
                ko(rep, f"{rel}: no crash", False, "crash", got=out.status(),
                   detail=traceback_tail(out.all) + f"\ninvalid map: {exc}")
            elif out.moves:
                warn(rep, f"{rel}: invalid map accepted",
                     f"{exc}\nrun: {ctx.shown(p)}", quote="parse")
            else:
                rep.check(f"{rel}: invalid map refused ({exc.msg})", True)
            continue
        ctx.timeouts = 0
        r = check_sim(ctx, rel, m, p, None, 40)
        if r is None or r.err:
            continue
        level, target = target_of(rel, m.nb)
        if level == "challenger":
            rep.info(f"{rel}: {r.turns} turns (challenger, record "
                     f"{CHALLENGER}, optional)")
            continue
        if level == "old":
            rep.info(f"{rel}: {m.nb} drones, the map of an older subject "
                     "(v2.6: another number of drones), no optimum")
        best, exact = fewest_turns(m, r.turns)
        table = ""
        if target is not None and r.turns > target:
            near = "within" if r.turns <= target * 1.25 else "more than"
            table = (f"; the subject's optimum is {target} ({near} 25% "
                     "above it)")
        if best is None:
            if table:
                warn(rep, f"{rel}: {r.turns} turns{table}", quote="bench")
            elif target is not None:
                rep.check(f"{rel}: the subject's optimum ({target} turns)",
                          True)
        elif r.turns > best and exact:
            warn(rep, f"{rel}: {r.turns} turns, {best} possible{table}",
                 quote="bench" if target is not None else "fewest")
        elif r.turns > best:
            rep.info(f"{rel}: {r.turns} turns, at least {best} needed")
        else:
            rep.check(f"{rel}: fewest turns possible ({best})", True)
        if best is not None and exact and target not in (None, best):
            rep.info(f"{rel}: the subject's table says {target} turns, the "
                     f"best possible on this map is {best} (exact search"
                     + (f": {target} cannot be reached)" if target < best
                        else ")"))


# --------------------------------------------------------------------------
# groups: files, makefile, lint, readme, repo, visual
# --------------------------------------------------------------------------

_GIT_FILES: dict = {}
_GIT_LOCK = threading.Lock()


def git_files(project):
    """Files tracked by git (set), or None outside a work tree. Asked once:
    git is slow on a Windows disk in WSL."""
    with _GIT_LOCK:
        if project not in _GIT_FILES:
            _GIT_FILES[project] = _git_files(project)
        return _GIT_FILES[project]


def _git_files(project):
    inside = core.run(["git", "rev-parse", "--is-inside-work-tree"],
                      cwd=project, timeout=30)
    if inside.rc != 0 or inside.out.strip() != b"true":
        return None
    res = core.run(["git", "-c", "core.quotepath=off", "ls-files", "-z"],
                   cwd=project, timeout=30)
    if res.rc != 0:
        return None
    return {f for f in res.out.decode("utf-8", "replace").split("\0") if f}


def group_files(ctx):
    rep = ctx.rep
    rep.section("files")
    try:
        names = sorted(os.listdir(ctx.src.dir if ctx.src else ctx.ws.dir))
    except OSError:
        names = []
    tracked = git_files(ctx.project)
    for name, quote in (("Makefile", "makefile"),
                        (".gitignore", "gitignore")):
        ok = name in names
        alt = [n for n in names if n.lower() == name.lower() and n != name]
        ko(rep, f"{name} at the root", ok, quote,
           got=None if ok else (f"{alt[0]} (wrong case)" if alt
                                else "missing"))
        if ok and tracked is not None and name not in tracked:
            ko(rep, f"{name} committed in git", False, quote,
               got="not tracked by git (ignored or not added)")
    if ".gitignore" in names:
        text = read_text(ctx.ws.path(".gitignore")) or ""
        if not re.search(r"__pycache__|\*\.py\[?c", text):
            warn(rep, ".gitignore does not ignore __pycache__ / *.pyc",
                 quote="gitignore")
    ok = ctx.argv is not None
    ko(rep, "main script found", ok, "run",
       got=None if ok else ctx.how,
       expected="a `run` rule running a .py file, or a .py file with "
                "if __name__ == \"__main__\" at the root")
    if ok:
        rep.info(f"program: {ctx.shown('<map>')}  (from {ctx.how})")
    top = ctx.src.dir if ctx.src else ctx.ws.dir
    if not any(n.endswith(".py") for n in names) and py_files(top):
        ko(rep, ".py files at the root", False, "root",
           got="none (the sources are in a folder)")


def make_dry(ws_dir, target):
    res = core.run(["make", "-n", target], cwd=ws_dir, timeout=30,
                   env={"MAKEFLAGS": ""})
    return res.rc, core.output(res)


def group_makefile(ctx):
    rep = ctx.rep
    rep.section("makefile")
    if not core.have("make"):
        rep.skip("makefile", "make not installed")
        return
    with core.Workspace(ctx.project, prefix="42next-fly-mk-",
                        source=ctx.src) as ws:
        text = core.makefile_text(ws.dir)
        if not ko(rep, "Makefile present", text is not None, "makefile"):
            return
        targets = core.makefile_targets(text)
        rules = ("install", "run", "debug", "clean", "lint")
        miss = [r for r in rules if r not in targets]
        ko(rep, "rules: " + ", ".join(rules), not miss, "makefile",
           got=None if not miss else "missing: " + ", ".join(miss))
        if "lint-strict" in targets:
            rep.info("lint-strict rule present (optional)")
        if "lint" in targets:
            rc, out = make_dry(ws.dir, "lint")
            has_f = re.search(r"\bflake8\b", out)
            has_m = re.search(r"\bmypy\b", out)
            ko(rep, "make lint runs flake8 and mypy", bool(has_f and has_m),
               "lint", got="make -n lint: "
               + tail(out, 4).replace("\n", " ; "))
            mypy_lines = [ln for ln in out.splitlines()
                          if re.search(r"\bmypy\b", ln)]
            joined = " ".join(mypy_lines)
            missing = [f for f in LINT_FLAGS if f not in joined]
            ko(rep, "make lint: mypy with the subject's flags", not missing,
               "lint", got=None if not missing else "missing: "
               + " ".join(missing), detail="mypy line: "
               + (mypy_lines[0].strip()[:200] if mypy_lines else "none"))
        if "debug" in targets:
            rc, out = make_dry(ws.dir, "debug")
            ok = re.search(r"\bpdb\b", out) is not None
            ko(rep, "make debug uses pdb", ok, "debug",
               got=None if ok else "make -n debug: "
               + tail(out, 3).replace("\n", " ; "))
        if "run" in targets:
            rc, out = make_dry(ws.dir, "run")
            ok = re.search(r"\.py\b|-m\s+\w", out) is not None
            ko(rep, "make run executes the main script", ok, "run",
               got=None if ok else "make -n run: "
               + tail(out, 3).replace("\n", " ; "))
        if "install" in targets:
            rc, out = make_dry(ws.dir, "install")
            if not re.search(r"\b(pip3?|uv|pipx|poetry|pdm|conda|hatch|"
                             r"pipenv)\b", out):
                warn(rep, "make install does not call a package manager",
                     "make -n install: " + tail(out, 3).replace("\n", " ; "),
                     quote="install")
        if "clean" in targets:
            check_clean(rep, ws)


def check_clean(rep, ws):
    made = ["__pycache__", ".mypy_cache"]
    for f in py_files(ws.dir):
        d = os.path.relpath(os.path.dirname(f), ws.dir)
        if d != ".":
            made.append(os.path.join(d, "__pycache__").replace(os.sep, "/"))
    made = list(dict.fromkeys(made))
    for d in made:
        os.makedirs(ws.path(d), exist_ok=True)
        with open(os.path.join(ws.path(d), "x.cpython-3.pyc"), "wb") as fh:
            fh.write(b"\0")
    res = core.run(["make", "clean"], cwd=ws.dir, timeout=60)
    left = [d for d in made if os.path.exists(ws.path(d))]
    ko(rep, "make clean removes __pycache__ and .mypy_cache",
       res.rc == 0 and not left, "clean",
       got=("still there: " + ", ".join(left)) if left else
       (None if res.rc == 0 else
        "make clean failed: " + tail(core.output(res), 3)))


def imports_of(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            tree = ast.parse(fh.read())
    except (SyntaxError, ValueError, OSError):
        return None, []
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [(a.name, node.lineno) for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and \
                not node.level:
            names.append((node.module, node.lineno))
    return tree, names


def group_lint(ctx):
    rep = ctx.rep
    rep.section("lint")
    ws = ctx.ws
    if not py_files(ws.dir):
        rep.skip("lint", "no .py file")
        return
    with futures.ThreadPoolExecutor(2) as pool:
        flake = pool.submit(core.run, ["flake8", "."], cwd=ws.dir,
                            timeout=300) if core.have("flake8") else None

        def mypy():
            with core.mypy_cache(ws.tmp("mypy-cache")) as cache:
                return core.run(["mypy", "."] + list(LINT_FLAGS)
                                + ["--cache-dir", cache], cwd=ws.dir,
                                timeout=600)
        typed = pool.submit(mypy) if core.have("mypy") else None
        missing, total, graph = [], 0, []
        classes, loose = 0, []
        for f in py_files(ws.dir):
            tree, names = imports_of(f)
            if tree is None:
                continue
            rel = os.path.relpath(f, ws.dir)
            test = re.search(r"(^|/)tests?/|(^|/)test_[^/]*$|_test\.py$",
                             rel.replace(os.sep, "/"))
            for node in tree.body:
                if isinstance(node, ast.ClassDef):
                    classes += 1
                elif isinstance(node, (ast.FunctionDef,
                                       ast.AsyncFunctionDef)) \
                        and node.name != "main" and not test:
                    loose.append(f"{rel}:{node.lineno} {node.name}")
            for name, no in names:
                if any(name == g or name.startswith(g + ".")
                       for g in GRAPH_LIBS):
                    graph.append(f"{rel}:{no} import {name}")
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                     ast.ClassDef)):
                    total += 1
                    if ast.get_docstring(node) is None:
                        missing.append(f"{rel}:{node.lineno} {node.name}")
        if flake is None:
            rep.skip("flake8 .", "flake8 not installed")
        else:
            res = flake.result()
            text = core.output(res).strip()
            n = len([ln for ln in text.splitlines() if ln.strip()])
            ko(rep, "flake8 .", res.rc == 0, "flake8",
               got=None if res.rc == 0 else f"{n} problem(s)",
               detail=None if res.rc == 0 else core.short_errors(text, 10))
        if typed is None:
            rep.skip("mypy", "mypy not installed")
        else:
            res = typed.result()
            text = core.output(res).strip()
            errs = [ln for ln in text.splitlines() if ": error:" in ln]
            ko(rep, "mypy . " + " ".join(LINT_FLAGS), res.rc == 0, "mypy",
               got=None if res.rc == 0 else
               (f"{len(errs)} error(s)" if errs else tail(text, 2)),
               detail=None if res.rc == 0 else core.short_errors(text, 10))
    ko(rep, "no graph library", not graph, "graph",
       got=None if not graph else "; ".join(graph[:4]))
    if ko(rep, f"object-oriented: {classes} class(es)", classes > 0, "oop",
          got=None if classes else "no class in the .py files") and loose:
        more = f"\n... +{len(loose) - 8} more" if len(loose) > 8 else ""
        warn(rep, f"{len(loose)} function(s) outside a class (main aside)",
             "\n".join(loose[:8]) + more, quote="oop")
    if missing:
        warn(rep, f"{len(missing)}/{total} functions / classes without a "
                  "docstring", "\n".join(missing[:8])
             + (f"\n... +{len(missing) - 8} more" if len(missing) > 8
                else ""), quote="docstring")
    elif total:
        rep.check(f"docstrings: {total} functions / classes", True)


def group_readme(ctx):
    rep = ctx.rep
    rep.section("readme")
    top = ctx.src.dir if ctx.src else ctx.ws.dir
    if not core.check_readme(rep, top):
        return
    text = read_text(os.path.join(top, "README.md")) or ""
    low = text.lower()
    algo = re.search(r"algorithm|dijkstra|\bbfs\b|breadth|a\*|\bflow\b|"
                     r"schedul|pathfind|time.expanded|reservation", low)
    ko(rep, "algorithm choices and implementation strategy", bool(algo),
       "readme_algo")
    vis = re.search(r"visual|colou?r|display|graphic|render|terminal "
                    r"output|animation|pygame|curses", low)
    ko(rep, "visual representation documented", bool(vis), "readme_visual")
    given = re.search(r"nb_drones\s*:|start_hub\s*:|connection\s*:", text)
    shown = re.search(r"\bD\d+-\S", text)
    miss = [w for w, ok in (("no map (nb_drones: ...)", given),
                            ("no D<ID>-<zone> output", shown)) if not ok]
    ko(rep, "example input and expected output", not miss,
       "readme_example", got=", ".join(miss) or None)


def group_repo(ctx):
    rep = ctx.rep
    rep.section("repo")
    core.check_repo(rep, ctx.project)
    tracked = git_files(ctx.project)
    if tracked:
        junk = sorted({f.split("/")[0] + "/" for f in tracked
                       if re.match(r"(\.?venv|env|build|[^/]*\.egg-info)/",
                                   f)})
        if junk:
            warn(rep, "build or venv folders in git: " + ", ".join(junk))


def group_visual(ctx):
    rep = ctx.rep
    rep.section("visual")
    if not need_program(ctx, "visual"):
        return
    path = ctx.write_map("example", SUBJECT_EXAMPLE)
    out = ctx.run(path)
    if missing_skip(ctx):
        return
    colors = re.search(r"\x1b\[[0-9;]*m", out.raw) is not None
    gui = []
    escapes = False
    for f in py_files(ctx.ws.dir):
        tree, names = imports_of(f)
        gui += [n for n, _ in names
                if n.split(".")[0] in GUI_LIBS and n.split(".")[0] not in gui]
        src = read_text(f) or ""
        if re.search(r"\\033\[|\\x1b\[|\\u001b\[|\\e\[", src):
            escapes = True
    if colors:
        rep.check("colored terminal output (escape sequences in the "
                  "output)", True)
    elif gui:
        rep.check("visual library used: " + ", ".join(sorted(set(
            n.split(".")[0] for n in gui))), True)
    elif escapes:
        rep.check("color escape sequences in the code (not printed when "
                  "the output is not a terminal)", True)
    else:
        warn(rep, "no visual feedback found",
             "no color in the output, no escape sequence in the code, no "
             "graphical library imported", quote="visual")


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

ORDER = [("files", group_files), ("makefile", group_makefile),
         ("lint", group_lint), ("readme", group_readme),
         ("repo", group_repo), ("parser", group_parser),
         ("syntax", group_syntax), ("rules", group_rules),
         ("drones", group_drones), ("maps", group_maps),
         ("visual", group_visual)]


def main():
    args = core.parse_args("Fly-in tester", GROUPS)
    if not os.path.isdir(args.project):
        print(core.red(f"project directory not found: {args.project}"))
        return 2
    core.header("Fly-in", args.project, subject="2.6",
                note="the program runs on map files written by the tester, "
                     "inside a temporary copy; every turn is replayed",
                verbose=args.verbose)
    rep = core.Report(verbose=args.verbose)
    with core.Workspace(args.project, keep=args.keep,
                        prefix="42next-fly-") as ws, \
            core.Workspace(args.project, prefix="42next-fly-src-",
                           source=ws) as src:
        ctx = Ctx(args, rep, ws)
        ctx.src = src
        run_groups(ctx, [(g, f) for g, f in ORDER if core.selected(args, g)])
    return rep.finish()


def run_groups(ctx, todo):
    """Run the groups at the same time, print them in the usual order."""
    def background(fn):
        sub = copy.copy(ctx)
        sub.rep = core.Recorder(ctx.rep.verbose)
        sub.timeouts = 0
        fn(sub)
        if sub.missing:
            ctx.missing = sub.missing
        return sub.rep

    workers = max(2, min(8, os.cpu_count() or 2))
    pool = futures.ThreadPoolExecutor(max_workers=workers)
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
