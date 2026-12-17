#!/usr/bin/env python3
"""42next - The Answer Protocol tester (subject v1.4).

    python3 -B run.py --project DIR [--only g1,g2] [--list] [--quick]
                      [--verbose] [--keep] [--no-color]

The building tool may be any one that matches the language (v1.4): a
Makefile first, else Cargo, Go modules, build.zig or CMake. With a Makefile
the project is built in a temporary copy (the `all` / `build` / `compile`
rule, else the default rule, else `install` when it only compiles), and the
server command comes from `make -n run-server`: the port is set through the
Makefile variables named *PORT* (or the port number of the command line, or
the PORT environment variable). The port the server really listens on is
read from /proc. A server whose port cannot be changed runs one at a time.
With another tool: cargo build / go build ./... / zig build / cmake, and
the targets are the Cargo aliases (cargo run-server), the build.zig steps
or the CMake custom targets; the tool's own commands stand for install,
lint and clean (cargo fetch / clippy / clean...). The subject does not say
how a target is named with these tools: a missing name is a WARN, and the
tester runs the server and the client it finds in the sources (cargo run
--bin NAME, go run ./DIR) when there is no target.

Every server is started on 127.0.0.1 with a port the system gives, and the
tester talks to it with its own client. Nothing outside localhost is
contacted: the build runs with dead HTTP proxies, CARGO_NET_OFFLINE and
GOPROXY=off, and a rule that installs packages (apt, sudo, pip, curl...) is
never run.

The RFC 42TAP is attached on the intra, it is not in the subject PDF. The
message formats checked byte for byte are the ones of the subject's
example interactions (5.5): the greeting, CONNECT, LOOK, MOVE and its
presence events, CHAT GLOBAL and its event, TAKE, DROP, INVENTORY, TALK,
WHO. Everything else is checked by its behaviour:
  - an error reply is any reply that does not start with OK (the error
    code format is the RFC's);
  - a command is "not supported" when its reply is the same as the reply to
    an unknown command (or says unknown command / not implemented), with
    several argument forms tried for QUEST and GROUP;
  - CHAT ROOM, the combat broadcast, the leave event on a disconnect and
    the respawn are read loosely (any EVT line naming the player).
Ambiguous points are WARN: the players list of LOOK holding yourself, a
reply with more text than the example ("OK connected as alice"), the
world branch, the number of quests (QUESTS may list only your quests),
log levels for errors, the abuse log, the GUI buttons (read in the
sources: a GUI needs a display, it is not run).

The world map is explored once through LOOK / MOVE (the exits of LOOK,
else the usual directions): rooms, loop, branch, NPCs and items are
counted on the running server, whatever the format of the world file.
Item display names come from LOOK (objects with a name) or from the world
file (JSON, or the YAML subset world files use).

No memory check: the owner keeps valgrind for the projects the moulinette
checks that way. --quick: no 25-player test, no respawn hunt.
"""

import copy
import json
import os
import re
import select
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from concurrent import futures

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "common"))

import core  # noqa: E402

try:
    import fcntl
    import termios
    HAVE_PTY = hasattr(os, "openpty")
except ImportError:     # Windows
    HAVE_PTY = False

GROUPS = [
    ("files", "a building tool of the language, world data (YAML / JSON), "
              "sources in C, C++, Rust, Go or Zig, no Python"),
    ("makefile", "building tool targets (Makefile, Cargo, Go, Zig, CMake): "
                 "install, run-server, run-client, run-client-gui, lint, "
                 "clean; the build"),
    ("lint", "the lint target passes"),
    ("readme", "README.md requirements (+ the 9 sections of this subject, "
               "2 or 3 logins)"),
    ("repo", "repository hygiene, a commit from each member"),
    ("commands", "greeting, CONNECT, every command of the protocol is "
                 "known"),
    ("world", "LOOK, MOVE, the map explored: 8+ rooms, a loop, NPCs, "
              "items, quests"),
    ("items", "TAKE / DROP / INVENTORY by ID and by name, no duplication"),
    ("chat", "CHAT GLOBAL, presence events, WHO counters, CHAT ROOM"),
    ("combat", "STATUS (100 HP), TALK, ATTACK, combat broadcast, respawn"),
    ("errors", "malformed commands: error replies, the connection still "
               "works"),
    ("framing", "TCP framing: split lines, several lines per packet, "
                "UTF-8, long lines"),
    ("disconnect", "disconnects: leave events, state removed, broadcast "
                   "past a dead client, QUIT"),
    ("players", "25 players at the same time"),
    ("validation", "a world file with a broken exit is refused"),
    ("logging", "server logs: connections with IP and time, commands, "
                "levels, structure"),
    ("client", "CLI client: connects, shows events while waiting for "
               "input"),
    ("gui", "GUI client: a graphical toolkit (not curses), the action "
            "buttons"),
]

# Sentences of the subject (v1.4) behind every KO.
Q = {
    "python": "Python is strictly forbidden for this activity. Only C, C++, "
              "Rust, Go, or Zig are allowed.",
    "language": "Language: C, C++, Rust, Go, or Zig only.",
    "world_data": "Static world data (YAML or JSON) for rooms, items, and "
                  "NPCs.",
    "makefile": "A building tool (e.g., Makefile for C++, Cargo for Rust, Go "
                "modules, etc.) with at least: install, run-server, "
                "run-client, run-client-gui, lint, clean.",
    "build": "A building tool appropriate for your chosen language (e.g., "
             "Makefile for C++, Cargo for Rust, Go modules, etc.) with "
             "targets/commands to install dependencies, compile, run, lint, "
             "and clean.",
    "match": "The specific build system must match your chosen language.",
    "lint": "Code must follow your language's standard linting practices "
            "and include appropriate type annotations where supported.",
    "team": "Team size: Exactly 2 learners or 3.",
    "commits": "Each member should have commits in the repository.",
    "readme_extra": "For this activity, the following additional sections "
                    "are required in your README.md",
    "framing": "Encoding & framing: TCP sockets, UTF-8, one message per "
               "line (\\n terminated).",
    "every": "Your implementation must support every command and event "
             "defined in that document.",
    "compliance": "Protocol Compliance: Your implementation must strictly "
                  "adhere to RFC 42TAP specifications, including proper "
                  "ABNF syntax, error codes, and message formats.",
    "malformed": "Handles malformed commands with protocol-compliant error "
                 "responses.",
    "disconnect": "The server must handle disconnects gracefully and remove "
                  "player state before broadcasting leave events.",
    "midsend": "Broadcasts messages without interruption if a client "
               "disconnects mid-send.",
    "multi": "your group will create your own small, persistent-feeling "
             "world where multiple players can explore rooms, chat, and "
             "cooperate in real time.",
    "take": "Taking an item removes it from the room (no duplication)",
    "drop": "Dropping an item makes it available to other players",
    "byname": "Items can be referenced by ID or display name",
    "multiword": "Multi-word item names are fully supported",
    "rooms": "Rooms: at least 8 interconnected rooms forming one or more "
             "loops, plus at least one optional branch.",
    "circuit": "Exploration: movement must allow a full circuit (no "
               "\"line-only\" maps).",
    "npcs": "NPCs: at least 3 distinct NPC roles (e.g., dialogue, "
            "quest-giver, enemy).",
    "items_n": "Items: at least 4 distinct items; at least 2 must be "
               "obtainable in-world.",
    "quests": "Quests: at least 2 simple quests (e.g., fetch item, defeat "
              "NPC, deliver item).",
    "hp": "Players start with 100 health points (HP) and can be reduced "
          "through combat",
    "attack": "ATTACK command deals damage to enemy NPCs and may trigger "
              "counter-attacks",
    "status": "STATUS command shows current player health and combat "
              "status",
    "respawn": "Players with 0 HP must respawn at a safe location with "
               "reduced health",
    "combat_bc": "Combat results must be logged and broadcast to relevant "
                 "players",
    "talk": "Enables NPC interaction through TALK command with dialogue "
            "display.",
    "validate": "Validates that all exits and references in the world are "
                "correct.",
    "loads": "Loads static world data from YAML or JSON files.",
    "log_conn": "Log all client connections and disconnections with "
                "timestamps and IP addresses",
    "log_cmd": "Log every command received from clients with player name "
               "and parameters",
    "log_resp": "Log all server responses and error codes sent to clients",
    "log_world": "Log world state changes (item movements, NPC "
                 "interactions, combat results)",
    "log_struct": "Use structured logging format (JSON recommended) for "
                  "easy parsing",
    "log_levels": "Include log levels (INFO, WARN, ERROR) for different "
                  "event types",
    "log_abuse": "Monitor and log potential abuse patterns (command "
                 "flooding, rapid connections)",
    "log_time": "All logs must include precise timestamps and be written "
                "to appropriate output streams",
    "cli_rt": "Connects to the server and displays incoming messages in "
              "real time.",
    "cli_wait": "Keeps receiving events while waiting for user input.",
    "cli_cmd": "sending user input commands directly to the server using "
               "RFC protocol syntax, or (2) implementing a more "
               "user-friendly CLI interface that translates user-friendly "
               "commands into proper RFC protocol packets",
    "gui_curses": "Note that curses is considered a text-based interface, "
                  "not a true GUI.",
    "gui_buttons": "Provides buttons for available actions (LOOK, MOVE, "
                   "TAKE, DROP, TALK, ATTACK, STATUS, QUEST, QUESTS, WHO, "
                   "GROUP, QUIT).",
    "gui": "A GUI client (toolkit of your choice) for a richer interface.",
    # the example interactions (5.5)
    "ex_hello": "S: OK hello proto=1 / C: CONNECT alice / S: OK connected",
    "ex_look": "C: LOOK / S: OK { \"room\": { ... }, \"players\":[\"alice\"],"
               " \"items\":[], \"npcs\":[] }",
    "ex_chat": "C: CHAT GLOBAL Hello everyone / S: OK / S: EVT GLOBAL CHAT "
               "alice Hello everyone",
    "ex_move": "C: MOVE north / S: OK room=loc.bakery / S(to old room): EVT "
               "ROOM PRESENCE LEAVE alice / S(to new room): EVT ROOM "
               "PRESENCE ENTER alice",
    "ex_take": "C: TAKE Herbs / S: OK taken=item.herbs",
    "ex_drop": "C: DROP item.herbs / S: OK dropped=item.herbs",
    "ex_inv": "C: INVENTORY / S: OK [\"item.herbs\", \"item.bread\"]",
    "ex_talk": "C: TALK guard / S: OK { \"npc\": \"guard\", \"dialogue\": "
               "\"Stay safe, traveler.\" }",
    "ex_who": "C: WHO / S: OK { \"room\": [\"alice\", \"bob\"], \"server\": "
              "5 }",
}

COMMANDS = ("CONNECT", "LOOK", "MOVE", "CHAT", "TAKE", "DROP", "INVENTORY",
            "TALK", "ATTACK", "STATUS", "QUEST", "QUESTS", "WHO", "GROUP",
            "QUIT")
ACTIONS = ("LOOK", "MOVE", "TAKE", "DROP", "TALK", "ATTACK", "STATUS",
           "QUEST", "QUESTS", "WHO", "GROUP", "QUIT")
DIRS = ("north", "south", "east", "west", "up", "down", "northeast",
        "northwest", "southeast", "southwest", "in", "out", "n", "s", "e",
        "w", "u", "d")
SKIP_DIRS = {".git", "__pycache__", ".mypy_cache", ".venv", "venv",
             "node_modules", "target", "build", "dist", "zig-cache",
             ".zig-cache", "zig-out", "obj", "objs", "bin", ".vscode",
             ".idea", ".cache"}
LANGS = {".c": "C", ".h": "C", ".cpp": "C++", ".cc": "C++", ".cxx": "C++",
         ".hpp": "C++", ".hh": "C++", ".hxx": "C++", ".rs": "Rust",
         ".go": "Go", ".zig": "Zig"}
OTHER_LANGS = {".js": "JavaScript", ".ts": "TypeScript", ".java": "Java",
               ".rb": "Ruby", ".php": "PHP", ".cs": "C#", ".kt": "Kotlin",
               ".lua": "Lua", ".swift": "Swift"}
NOT_WORLD = {"package.json", "package-lock.json", "tsconfig.json",
             "compile_commands.json", "launch.json", "settings.json",
             "tasks.json", "c_cpp_properties.json", ".clang-tidy",
             "Cargo.lock", "go.sum", "build.zig.zon"}
NET_TOOLS = re.compile(r"(^|[\s;&|(])(sudo|apt|apt-get|aptitude|dnf|yum|"
                       r"pacman|brew|curl|wget|pip3?|pipx|npm|npx|yarn|pnpm|"
                       r"rustup|snap)(\s|$)|git\s+(clone|pull|fetch|"
                       r"submodule)|go\s+(get|install|mod\s+download)|"
                       r"cargo\s+(install|fetch|update)|zig\s+fetch")
# a build that needed a download (42next builds offline)
OFFLINE = re.compile(r"offline mode|--offline|failed to download|"
                     r"GOPROXY=off|module lookup disabled|"
                     r"Could not resolve host|unable to access 'http")
COMPILERS = re.compile(r"(^|/)(cc|gcc|g\+\+|c\+\+|clang|clang\+\+|cargo|go|"
                       r"zig|rustc|cmake|ninja)$")
LINTERS = re.compile(r"\b(cppcheck|clang-tidy|clang-format|cpplint|"
                     r"norminette|clippy|rustfmt|cargo\s+fmt|go\s+vet|"
                     r"gofmt|golint|golangci-lint|staticcheck|zig\s+fmt|"
                     r"ast-check|iwyu|include-what-you-use|scan-build|"
                     r"splint|flawfinder|-fsyntax-only)\b")
GUI_C = re.compile(r"#\s*include\s*[<\"](gtk/|gtkmm|gdk/|Q[A-Z]\w*|Qt\w*/|"
                   r"SDL2?/|SDL\.h|raylib|GLFW/|GL/|imgui|FL/|wx/|X11/|"
                   r"mlx\.h|nuklear|cairo|allegro|SFML/|webview)")
TUI_C = re.compile(r"#\s*include\s*[<\"](n?curses|ncursesw/|notcurses|"
                   r"termbox)")
GUI_RS = ("egui", "eframe", "iced", "gtk", "gtk4", "relm4", "druid",
          "slint", "fltk", "tauri", "bevy", "macroquad", "ggez", "sdl2",
          "winit", "raylib", "wry", "dioxus", "makepad")
TUI_RS = ("ratatui", "tui", "cursive", "crossterm", "termion", "pancurses",
          "ncurses")
GUI_GO = re.compile(r"\"(fyne\.io|gioui\.org|github\.com/gotk3|"
                    r"github\.com/webview|github\.com/hajimehoshi/ebiten|"
                    r"github\.com/gen2brain/raylib-go|github\.com/lxn/walk|"
                    r"github\.com/veandco/go-sdl2|nhooyr\.io/websocket|"
                    r"github\.com/gorilla/websocket)")
TUI_GO = re.compile(r"\"(github\.com/rivo/tview|github\.com/charmbracelet/"
                    r"bubbletea|github\.com/gizak/termui|github\.com/gdamore/"
                    r"tcell|github\.com/jroimartin/gocui|github\.com/"
                    r"nsf/termbox-go)")
GUI_ZIG = re.compile(r"\b(sdl|SDL|raylib|capy|dvui|gtk|glfw|zgui|mach)\b")

ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*"
                     r"(?:\x07|\x1b\\)|\x1b[()*+][0-9A-Za-z]|"
                     r"\x1b[=>78DEHMNOc]")
MOVE_RE = re.compile(r"^OK room=(\S+)")
TAKEN_RE = re.compile(r"^OK taken=(\S+)")
DROPPED_RE = re.compile(r"^OK dropped=(\S+)")
UNKNOWN_RE = re.compile(r"unknown (command|verb|action)|not implemented|"
                        r"unsupported command|invalid command|no such "
                        r"command|unrecogni[sz]ed command|command not found|"
                        r"bad command|not supported", re.I)
FLOOD_RE = re.compile(r"flood|abuse|rate[ _-]?limit|spam|too many|rapid|"
                      r"burst|throttl|suspicious", re.I)
TIME_RE = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}|"
                     r"\b\d{2}:\d{2}:\d{2}\b|\b1[6-9]\d{8}(\.\d+)?\b|"
                     r"\b1[6-9]\d{11}\b")
PRECISE_RE = re.compile(r"\d{2}:\d{2}:\d{2}[.,]\d+|\b1[6-9]\d{8}\.\d+|"
                        r"\b1[6-9]\d{11}\b")
ERRORISH = re.compile(r"error|invalid|unknown|missing|not found|no such|"
                      r"undefined|cannot|can't|could not|bad|wrong|refer|"
                      r"exit|does not exist|doesn't exist|unresolved|"
                      r"failed|fatal", re.I)

PORT_MARK = "@@42NEXT_PORT@@"
SENTINEL = "61917"
REPLY_TIMEOUT = 3.0
EVENT_TIMEOUT = 2.0
NAMES = ("alice", "bobby", "carol", "david", "ellen", "frank", "grace")

# Python ignores SIGPIPE and SIGXFSZ, and exec keeps an ignored signal:
# the student's program gets the default handlers back (a server that does
# not ignore SIGPIPE itself must die of it, as in a shell)
CTTY_SHIM = ("import fcntl, os, signal, sys, termios\n"
             "signal.signal(signal.SIGPIPE, signal.SIG_DFL)\n"
             "signal.signal(signal.SIGXFSZ, signal.SIG_DFL)\n"
             "try:\n"
             "    fcntl.ioctl(0, termios.TIOCSCTTY, 0)\n"
             "except OSError:\n"
             "    pass\n"
             "os.execvp(sys.argv[1], sys.argv[1:])\n")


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


def short(text, width=110):
    text = text if isinstance(text, str) else repr(text)
    return text if len(text) <= width else text[:width] + "..."


def walk_files(top):
    out = []
    for root, dirs, files in os.walk(top):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS
                         and not d.startswith("."))
        out += [os.path.join(root, f) for f in sorted(files)]
    return out


def rel(path, top):
    return os.path.relpath(path, top).replace(os.sep, "/")


# --------------------------------------------------------------------------
# world files: JSON, or the YAML subset world files use
# --------------------------------------------------------------------------

def _strip_comment(s):
    out, quote = [], None
    for i, ch in enumerate(s):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            before = s[:i].rstrip()
            if not before or before[-1] in ":-[{,":
                quote = ch
        elif ch == "#" and (i == 0 or s[i - 1] in " \t"):
            break
        out.append(ch)
    return "".join(out).rstrip()


def _key_split(s):
    """'key: rest' -> (key, rest), or (None, None) when s is no key."""
    if s[:1] in "\"'":
        end = s.find(s[0], 1)
        if end < 0 or s[end + 1:end + 2] != ":":
            return None, None
        return s[1:end], s[end + 2:].strip()
    if s[:1] in "[{":
        return None, None
    m = re.match(r"([^:#]+?)\s*:(\s+|$)", s)
    if not m:
        return None, None
    return m.group(1).strip(), s[m.end():].strip()


def _scalar(s):
    if not s:
        return None
    if s[0] in "[{":
        val, i = _flow(s, 0)
        return val
    if s[0] == '"':
        try:
            return json.loads(s)
        except ValueError:
            return s.strip('"')
    if s[0] == "'":
        return s[1:-1].replace("''", "'") if s.endswith("'") else s[1:]
    low = s.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if low in ("null", "~"):
        return None
    if re.fullmatch(r"[+-]?\d+", s):
        return int(s)
    if re.fullmatch(r"[+-]?\d+\.\d*", s):
        return float(s)
    return s


def _flow(s, i):
    """A YAML flow value ([a, b] / {k: v} / scalar) at s[i]."""
    while i < len(s) and s[i] == " ":
        i += 1
    if i >= len(s):
        raise ValueError("end of flow value")
    if s[i] in "[{":
        close = "]" if s[i] == "[" else "}"
        out_l, out_d = [], {}
        i += 1
        while True:
            while i < len(s) and s[i] in " ,":
                i += 1
            if i >= len(s):
                raise ValueError("unclosed flow value")
            if s[i] == close:
                return (out_l if close == "]" else out_d), i + 1
            val, i = _flow(s, i)
            if close == "}":
                while i < len(s) and s[i] == " ":
                    i += 1
                if i < len(s) and s[i] == ":":
                    v2, i = _flow(s, i + 1)
                    out_d[str(val)] = v2
                else:
                    out_d[str(val)] = None
            else:
                out_l.append(val)
    if s[i] in "\"'":
        q = s[i]
        j = i + 1
        while j < len(s):
            if s[j] == "\\" and q == '"':
                j += 2
                continue
            if s[j] == q:
                break
            j += 1
        return _scalar(s[i:j + 1]), j + 1
    j = i
    while j < len(s) and s[j] not in ",]}" and not (
            s[j] == ":" and (j + 1 == len(s) or s[j + 1] in " ,]}")):
        j += 1
    return _scalar(s[i:j].strip()), j


def _block(rows, i, indent):
    if rows[i][1] == "-" or rows[i][1].startswith("- "):
        out = []
        while i < len(rows) and rows[i][0] == indent and (
                rows[i][1] == "-" or rows[i][1].startswith("- ")):
            rest = rows[i][1][1:].strip()
            if not rest:
                if i + 1 < len(rows) and rows[i + 1][0] > indent:
                    val, i = _block(rows, i + 1, rows[i + 1][0])
                else:
                    val, i = None, i + 1
            elif _key_split(rest)[0] is not None:
                sub = indent + len(rows[i][1]) - len(rest)
                rows[i] = (sub, rest)
                val, i = _map(rows, i, sub)
            else:
                val, i = _scalar(rest), i + 1
            out.append(val)
        return out, i
    return _map(rows, i, indent)


def _map(rows, i, indent):
    out = {}
    while i < len(rows) and rows[i][0] == indent and not (
            rows[i][1] == "-" or rows[i][1].startswith("- ")):
        key, rest = _key_split(rows[i][1])
        if key is None:
            raise ValueError(f"not a key: {rows[i][1]!r}")
        i += 1
        if not rest:
            if i < len(rows) and (rows[i][0] > indent or (
                    rows[i][0] == indent and rows[i][1].startswith("-"))):
                val, i = _block(rows, i, rows[i][0])
            else:
                val = None
        elif rest[0] in "|>":
            parts = []
            while i < len(rows) and rows[i][0] > indent:
                parts.append(rows[i][1])
                i += 1
            val = ("\n" if rest[0] == "|" else " ").join(parts)
        else:
            val = _scalar(rest)
        out[key] = val
    if i < len(rows) and rows[i][0] > indent:
        raise ValueError("bad indentation")
    return out, i


def yaml_load(text):
    """The YAML subset of world files (block maps and lists, flow lists
    and maps, quoted scalars, comments), or None."""
    rows = []
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#") or \
                raw.strip() in ("---", "..."):
            continue
        if "\t" in raw[:len(raw) - len(raw.lstrip())]:
            return None
        content = _strip_comment(raw.strip())
        if content:
            rows.append((len(raw) - len(raw.lstrip(" ")), content))
    if not rows:
        return None
    try:
        val, i = _block(rows, 0, rows[0][0])
    except (ValueError, IndexError, RecursionError):
        return None
    return val if i == len(rows) else None


def load_world(path):
    text = read_text(path)
    if text is None:
        return None
    if path.endswith(".json"):
        try:
            return json.loads(text)
        except ValueError:
            return None
    return yaml_load(text)


def name_of(entry):
    for key in ("name", "display_name", "title", "label"):
        if isinstance(entry.get(key), str):
            return entry[key]
    return None


def name_index(data):
    """id -> display name, from every mapping with a "name" in the data.
    Names under a key holding "item" win."""
    idx = {}

    def put(key, val, prio):
        old = idx.get(key)
        if old is None or prio < old[1]:
            idx[key] = (val, prio)

    def walk(x, prio):
        if isinstance(x, dict):
            for k, v in x.items():
                p = 0 if "item" in str(k).lower() else prio
                if isinstance(v, dict):
                    nm = name_of(v)
                    if nm:
                        put(str(k), nm, p)
                        if isinstance(v.get("id"), str):
                            put(v["id"], nm, p)
                walk(v, p)
        elif isinstance(x, list):
            for v in x:
                if isinstance(v, dict) and isinstance(v.get("id"), str):
                    nm = name_of(v)
                    if nm:
                        put(v["id"], nm, prio)
                walk(v, prio)
    walk(data, 1)
    return {k: v[0] for k, v in idx.items()}


def display_name(idx, item):
    keys = [item, item.split(".", 1)[-1], item.split(":", 1)[-1],
            item.rsplit("/", 1)[-1], item.split("_", 1)[-1]]
    for k in keys:
        if k in idx and idx[k] != item:
            return idx[k]
    return None


def looks_like_world(path):
    name = os.path.basename(path)
    if name in NOT_WORLD or not name.endswith((".json", ".yaml", ".yml")):
        return False
    text = read_text(path, 1 << 20) or ""
    return re.search(r"\b(exits?|rooms?|locations?)\b", text, re.I) \
        is not None


def patch_exit(path):
    """Write the world file with one exit leading to a room that does not
    exist. Returns a description of the change, or None."""
    text = read_text(path)
    if text is None:
        return None
    bad = "no_such_room_42next"
    if path.endswith(".json"):
        try:
            data = json.loads(text)
        except ValueError:
            return None
        done = []

        def walk(x):
            if done:
                return
            if isinstance(x, dict):
                ex = x.get("exits")
                if isinstance(ex, dict) and ex:
                    k = next(iter(ex))
                    if isinstance(ex[k], str):
                        done.append(f"exits.{k}: {ex[k]} -> {bad}")
                        ex[k] = bad
                        return
                    if isinstance(ex[k], dict):
                        for t in ("to", "target", "room", "destination",
                                  "dest"):
                            if isinstance(ex[k].get(t), str):
                                done.append(f"exits.{k}.{t}: -> {bad}")
                                ex[k][t] = bad
                                return
                if isinstance(ex, list):
                    for e in ex:
                        if isinstance(e, dict):
                            for t in ("to", "target", "room",
                                      "destination", "dest"):
                                if isinstance(e.get(t), str):
                                    done.append(f"exits[].{t}: {e[t]} -> "
                                                f"{bad}")
                                    e[t] = bad
                                    return
                for v in x.values():
                    walk(v)
            elif isinstance(x, list):
                for v in x:
                    walk(v)
        walk(data)
        if not done:
            return None
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        return done[0]
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = re.match(r"^(\s*)exits\s*:\s*(\{.*)$", line)
        if m:
            m2 = re.match(r"^(\{\s*[\w.-]+\s*:\s*)(\"[^\"]*\"|'[^']*'|"
                          r"[^,}]+)", m.group(2))
            if m2:
                lines[i] = (m.group(1) + "exits: " + m2.group(1) + bad
                            + m.group(2)[m2.end():])
                break
        m = re.match(r"^(\s*)exits\s*:\s*$", line)
        if not m:
            continue
        base = len(m.group(1))
        for j in range(i + 1, len(lines)):
            sub = lines[j]
            if not sub.strip() or sub.lstrip().startswith("#"):
                continue
            ind = len(sub) - len(sub.lstrip())
            if ind <= base:
                break
            m3 = re.match(r"^(\s*(?:-\s*)?[\w.\"'-]+\s*:\s*)(\S.*)$", sub)
            if m3 and not m3.group(2).startswith(("{", "[")):
                lines[j] = m3.group(1) + bad
                break
        else:
            continue
        break
    else:
        return None
    new = "\n".join(lines) + "\n"
    if new == text or bad not in new:
        return None
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(new)
    return f"one exit now leads to {bad}"


# --------------------------------------------------------------------------
# processes: student programs in a pseudo-terminal, read all the time
# --------------------------------------------------------------------------

LIVE: set = set()
LIVE_LOCK = threading.Lock()
STOPPING = threading.Event()


def kill_all():
    STOPPING.set()
    with LIVE_LOCK:
        procs = list(LIVE)
    for p in procs:
        p.kill()


def child_env():
    env = dict(os.environ)
    for k in ("DISPLAY", "WAYLAND_DISPLAY", "MAKEFLAGS", "MFLAGS",
              "MAKELEVEL"):
        env.pop(k, None)
    dead = "http://127.0.0.1:9"
    env.update({"TERM": "xterm-256color", "COLUMNS": "160", "LINES": "50",
                "http_proxy": dead, "https_proxy": dead, "HTTP_PROXY": dead,
                "HTTPS_PROXY": dead, "ALL_PROXY": dead, "all_proxy": dead,
                "no_proxy": "localhost,127.0.0.1,::1",
                "NO_PROXY": "localhost,127.0.0.1,::1",
                "CARGO_NET_OFFLINE": "true", "GOPROXY": "off",
                "GOFLAGS": "-mod=mod", "GONOSUMDB": "*", "GONOSUMCHECK": "1",
                "GOSUMDB": "off", "SDL_VIDEODRIVER": "dummy",
                "SDL_AUDIODRIVER": "dummy"})
    return env


class Proc:
    """A program in a pseudo-terminal (stdout line-buffered, as in a
    terminal); a thread reads its output all the time."""

    KEEP = 4 << 20

    def __init__(self, cmd, cwd, env):
        self.buf = bytearray()
        self.lock = threading.Lock()
        self.proc = None
        self.fd = None
        self.error = None
        self.reader = None
        if STOPPING.is_set():
            raise KeyboardInterrupt
        try:
            if HAVE_PTY:
                master, slave = os.openpty()
                try:
                    fcntl.ioctl(slave, termios.TIOCSWINSZ,
                                b"\x32\x00\xa0\x00\x00\x00\x00\x00")
                except OSError:
                    pass
                try:
                    self.proc = subprocess.Popen(
                        [sys.executable, "-I", "-S", "-c", CTTY_SHIM]
                        + list(cmd), cwd=cwd, env=env, stdin=slave,
                        stdout=slave, stderr=slave, start_new_session=True,
                        close_fds=True)
                except OSError:
                    os.close(master)
                    raise
                finally:
                    os.close(slave)
                self.fd = master
            else:
                self.proc = subprocess.Popen(
                    cmd, cwd=cwd, env=env, stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    start_new_session=True)
                self.fd = self.proc.stdout.fileno()
        except OSError as exc:
            self.error = str(exc)
            return
        with LIVE_LOCK:
            LIVE.add(self)
        self.reader = threading.Thread(target=self._pump, daemon=True)
        self.reader.start()

    @property
    def pid(self):
        return self.proc.pid if self.proc else None

    def _pump(self):
        while True:
            try:
                data = os.read(self.fd, 65536)
            except OSError:
                break
            if not data:
                break
            with self.lock:
                self.buf += data
                if len(self.buf) > self.KEEP:
                    del self.buf[:len(self.buf) - self.KEEP]

    def output(self):
        with self.lock:
            data = bytes(self.buf)
        return plain(data.decode("utf-8", "replace"))

    def size(self):
        with self.lock:
            return len(self.buf)

    def write(self, data):
        try:
            if HAVE_PTY:
                os.write(self.fd, data)
            else:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
        except (OSError, ValueError):
            pass

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def status(self):
        rc = None if self.proc is None else self.proc.poll()
        if rc is None:
            return "still running"
        if rc < 0 or 128 < rc < 160:
            sig = -rc if rc < 0 else rc - 128
            try:
                return f"killed by {signal.Signals(sig).name}"
            except ValueError:
                return f"killed by signal {sig}"
        return f"exit code {rc}"

    def crashed(self):
        rc = None if self.proc is None else self.proc.poll()
        return rc is not None and (rc < 0 or 128 < rc < 160) and \
            rc not in (-signal.SIGKILL, -signal.SIGTERM, -signal.SIGINT)

    def send_signal(self, sig):
        try:
            os.killpg(self.proc.pid, sig)
        except (OSError, AttributeError):
            pass

    def kill(self):
        if self.proc is not None:
            self.send_signal(signal.SIGKILL)

    def stop(self, gentle=False):
        if self.proc is None:
            return
        if gentle and self.alive():
            self.send_signal(signal.SIGINT)
            try:
                self.proc.wait(1.5)
            except subprocess.TimeoutExpired:
                self.send_signal(signal.SIGTERM)
                try:
                    self.proc.wait(0.5)
                except subprocess.TimeoutExpired:
                    pass
        self.kill()
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            pass
        if self.reader is not None:
            self.reader.join(2)
        if HAVE_PTY and self.fd is not None and \
                (self.reader is None or not self.reader.is_alive()):
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None
        with LIVE_LOCK:
            LIVE.discard(self)


def session_ports(sid):
    """TCP ports the processes of session sid listen on (None without
    /proc)."""
    if not os.path.isdir("/proc/self/fd"):
        return None
    inodes = set()
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open(f"/proc/{d}/stat") as fh:
                stat = fh.read()
            fields = stat[stat.rfind(")") + 2:].split()
            if int(fields[3]) != sid:
                continue
            fddir = f"/proc/{d}/fd"
            for n in os.listdir(fddir):
                try:
                    link = os.readlink(os.path.join(fddir, n))
                except OSError:
                    continue
                if link.startswith("socket:["):
                    inodes.add(link[8:-1])
        except (OSError, ValueError, IndexError):
            continue
    ports = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(table) as fh:
                rows = fh.read().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            parts = row.split()
            if len(parts) > 9 and parts[3] == "0A" and parts[9] in inodes:
                ports.add(int(parts[1].rsplit(":", 1)[1], 16))
    return ports


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def can_connect(port):
    for host in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((host, port), timeout=0.3):
                return True
        except OSError:
            continue
    return False


# --------------------------------------------------------------------------
# the Makefile: build, server and client commands
# --------------------------------------------------------------------------

MAKE_ENV = {"MAKEFLAGS": ""}


def make_vars(text):
    """{name: value} of the simple variable assignments."""
    out = {}
    for m in re.finditer(r"^\s*(?:export\s+)?([A-Za-z_][\w]*)\s*"
                         r"(?:::=|:=|\?=|\+=|=)\s*(.*?)\s*$", text, re.M):
        out.setdefault(m.group(1), m.group(2))
    return out


def port_vars(text):
    return [v for v in make_vars(text) if "PORT" in v.upper()]


def host_vars(text):
    out = []
    for v, val in make_vars(text).items():
        if re.search(r"HOST|ADDR|\bIP\b|_IP$|^IP_", v.upper()) and \
                re.fullmatch(r"[\w.:-]+", val or "x") and "/" not in val:
            out.append(v)
    return out


def dry_lines(ws_dir, rule, assigns=()):
    """(rc, command lines of `make -n rule`, raw output). The lines of a
    sub-make run from their folder (cd); make's own messages are left out.
    """
    res = core.run(["make", "-n", rule] + list(assigns), cwd=ws_dir,
                   timeout=60, env=MAKE_ENV)
    out = res.out.decode("utf-8", "replace")
    raw = core.output(res)
    lines, recursive = [], "Entering directory" in out
    for line in out.splitlines():
        s = line.strip()
        if not s:
            continue
        m = re.match(r"^\S*make(\[\d+\])?: Entering directory [`'](.*)'$", s)
        if m:
            lines.append("cd " + shlex.quote(m.group(2)))
            continue
        if re.match(r"^\S*make(\[\d+\])?:", s):
            continue
        first = s.split()[0]
        if recursive and os.path.basename(first) in ("make", "gmake"):
            continue
        lines.append(s)
    return res.rc, lines, raw


def first_words(lines):
    """The program each command line runs (after cd, env assignments)."""
    out = []
    for line in lines:
        for part in re.split(r"&&|\|\||;|\|", line):
            try:
                toks = shlex.split(part)
            except ValueError:
                toks = part.split()
            while toks and (re.match(r"^\w+=", toks[0]) or
                            toks[0] in ("exec", "env", "time", "nice",
                                        "command", "@", "-", "+")):
                toks.pop(0)
            if not toks or toks[0] in ("cd", "echo", "printf", "true", ":",
                                       "mkdir", "rm", "cp", "test", "[",
                                       "set", "export", "sleep"):
                continue
            out.append(toks[0])
    return out


def missing_tool(lines, cwd):
    for w in first_words(lines):
        if "/" in w:
            continue
        if shutil.which(w) is None and not os.path.exists(
                os.path.join(cwd, w)):
            return w
    return None


def to_script(lines):
    """The command lines as one sh script; the last command is exec'd so
    the program gets the signals."""
    if not lines:
        return ""
    last = lines[-1]
    parts = last.split(" && ")
    if not re.search(r"[;|&<>]|\bwhile\b|\bfor\b", parts[-1]) and \
            not parts[-1].startswith(("exec ", "cd ")):
        parts[-1] = "exec " + parts[-1]
    return "\n".join(lines[:-1] + [" && ".join(parts)])


class Launch:
    """How to start a program of the project with a port of ours."""

    def __init__(self, script, mode, port=None, timeout=10.0, why=None):
        self.script = script    # sh script, PORT_MARK where the port goes
        self.mode = mode        # "port", "probe" (env / unknown), "fixed"
        self.fixed = port       # the port it always uses (mode fixed)
        self.timeout = timeout
        self.why = why

    def shown(self):
        return self.script.replace(PORT_MARK, "<port>").replace(
            "\n", " ; ")


def find_launch(ws_dir, rule, hosts=False, tool=None):
    """Launch for `make rule` (or the target of another building tool),
    or Launch(None, None, why=...)."""
    tool = tool or Tool("make", text=core.makefile_text(ws_dir) or "")
    text = tool.text or ""
    pvars = port_vars(text)
    assigns = [f"{v}={SENTINEL}" for v in pvars]
    if hosts:
        assigns += [f"{v}=127.0.0.1" for v in host_vars(text)]
    how = f"make -n {rule}" if tool.kind == "make" else tool.shown(rule)
    rc, lines, raw = tool.lines(ws_dir, rule, assigns)
    if rc != 0:
        return Launch(None, None, why=f"{how} failed: "
                      + tail(raw, 2).replace("\n", " ; ")
                      if tool.kind == "make" else raw)
    if not lines:
        return Launch(None, None, why=f"{how} runs no command")
    missing = missing_tool(lines, ws_dir)
    if missing:
        return Launch(None, None, why=f"{missing} is not installed ({how}: "
                      f"{short(' ; '.join(lines), 120)})")
    if any(NET_TOOLS.search(ln) for ln in lines):
        return Launch(None, None, why=f"{tool.shown(rule)} downloads or "
                      "installs packages, 42next does not run it")
    script = to_script(lines)
    slow = any(re.search(r"\b(cargo|go\s+run|go\s+build|zig\s+build|"
                         r"cmake)\b", ln) for ln in lines)
    timeout = 240.0 if slow else 10.0
    if SENTINEL in script:
        return Launch(script.replace(SENTINEL, PORT_MARK), "port",
                      timeout=timeout)
    values = {m.group(1) for m in re.finditer(r"(?<![\w.])(\d{4,5})"
                                              r"(?![\w.])", script)
              if 1024 <= int(m.group(1)) <= 65535}
    if len(values) == 1:
        v = values.pop()
        script = re.sub(rf"(?<![\w.]){v}(?![\w.])", PORT_MARK, script)
        return Launch(script, "port", timeout=timeout)
    return Launch(script, "probe", timeout=timeout)


def build_rule(ws_dir, text):
    """(rule, lines) of the rule that compiles, or (None, why)."""
    targets = core.makefile_targets(text)
    default = None
    for line in text.splitlines():
        if line.startswith(("\t", "#", " ")) or line.startswith("."):
            continue
        m = re.match(r"^([^:=#\s][^:=#]*?)\s*::?(?!=)", line)
        if m and "%" not in m.group(1):
            default = m.group(1).split()[0]
            break
    order = [r for r in ("all", "build", "compile") if r in targets]
    if default and default not in order and not re.match(
            r"run|lint|clean|fclean|re$|help|install|test|format|norm",
            default):
        order.append(default)
    if "install" in targets:
        order.append("install")
    reasons = []
    for rule in order:
        rc, lines, raw = dry_lines(ws_dir, rule)
        if rc != 0:
            reasons.append(f"make -n {rule}: " + tail(raw, 1))
            continue
        if any(NET_TOOLS.search(ln) for ln in lines):
            reasons.append(f"make {rule} installs packages (not run)")
            continue
        return rule, lines
    if "run-server" in targets:
        m = re.search(r"^run-server\s*:([^=\n]*)$", text, re.M)
        pre = m.group(1).split() if m else []
        if pre:
            return " ".join(pre), []
    return None, "; ".join(reasons) or "no all / build / compile rule"


# --------------------------------------------------------------------------
# the building tool: a Makefile, else the one of the language (Cargo, Go
# modules, build.zig, CMake)
# --------------------------------------------------------------------------

TARGETS = ("install", "run-server", "run-client", "run-client-gui", "lint",
           "clean")
TOOL_NAMES = {"make": "Makefile", "cargo": "Cargo", "go": "Go modules",
              "zig": "build.zig", "cmake": "CMake"}
TOOL_HOW = {"cargo": "an alias of .cargo/config.toml gives `cargo "
                     "run-server`",
            "zig": "a step of build.zig gives `zig build run-server`",
            "cmake": "add_custom_target gives `cmake --build build --target "
                     "run-server`",
            "go": "Go modules have no targets"}
CMAKE_CONF = "cmake -S . -B build"


class Tool:
    """The building tool at the root of the project. For the tools other
    than make, cmds maps a target to its shell command: the targets the
    group wrote (Cargo aliases, build.zig steps, CMake custom targets) and
    the tool's own commands (in `own`); guess holds the run-* commands
    found in the sources when the group wrote none (cargo run --bin ...)."""

    def __init__(self, kind, text=None, cmds=None, own=(), build=None,
                 where=""):
        self.kind = kind        # make, cargo, go, zig, cmake (the program)
        self.text = text        # the Makefile (make)
        self.cmds = dict(cmds or {})
        self.own = set(own)
        self.guess = {}
        self.build = build      # the command that compiles (not make)
        self.where = where or TOOL_NAMES[kind]

    def name(self):
        return TOOL_NAMES[self.kind]

    def targets(self):
        if self.kind == "make":
            return core.makefile_targets(self.text or "")
        return set(self.cmds)

    def shown(self, target):
        """How the target is called: make run-server, cargo run-server..."""
        if self.kind == "make":
            return f"make {target}"
        if target in self.cmds and target not in self.own:
            return {"cargo": f"cargo {target}",
                    "zig": f"zig build {target}",
                    "cmake": f"cmake --build build --target {target}"}.get(
                        self.kind, self.cmds[target])
        cmd = self.cmds.get(target) or self.guess.get(target)
        return cmd.split("\n")[-1] if cmd else f"{self.kind} {target}"

    def lines(self, ws_dir, target, assigns=()):
        """(rc, command lines, raw output), as dry_lines for make."""
        if self.kind == "make":
            return dry_lines(ws_dir, target, assigns)
        cmd = self.cmds.get(target) or self.guess.get(target)
        if cmd is None:
            return 2, [], f"no {target} in {self.where}"
        return 0, cmd.split("\n"), cmd

    def argv(self, target):
        """The command that runs the target for real."""
        if self.kind == "make":
            return ["make", target]
        return ["sh", "-c", self.cmds[target].replace("\n", " && ")]


def find_tool(top):
    """The building tool of the project root, or None. A Makefile comes
    first (it may drive cargo or go itself)."""
    text = core.makefile_text(top)
    if text is not None:
        return Tool("make", text=text)
    for name, fn in (("Cargo.toml", cargo_tool), ("go.mod", go_tool),
                     ("build.zig", zig_tool), ("CMakeLists.txt",
                                               cmake_tool)):
        if os.path.isfile(os.path.join(top, name)):
            return fn(top)
    return None


def toml_tables(text):
    """{table: {key: raw value}} of a TOML file (one-line values; a
    dotted key a.b at the top goes to table a)."""
    out = {}
    table = ""
    lines = text.splitlines()
    while lines:
        s = lines.pop(0).strip()
        if re.match(r"^[\w.\"'-]+\s*=\s*\[[^\]]*$", s):
            while lines and "]" not in s:      # an array on several lines
                s += " " + lines.pop(0).strip()
        m = re.match(r"^\[\[?\s*([^\]]+?)\s*\]\]?", s)
        if m:
            table = m.group(1).strip("\"'")
            continue
        m = re.match(r"^(\"[^\"]+\"|'[^']+'|[\w.-]+)\s*=\s*(.*)$", s)
        if not m:
            continue
        key, value = m.group(1).strip("\"'"), m.group(2)
        where = table
        if not table and "." in key:
            where, key = key.split(".", 1)
        out.setdefault(where, {}).setdefault(key, value)
    return out


def toml_words(value):
    """A TOML string (split on blanks, as cargo does) or array of
    strings."""
    words = [a or b for a, b in re.findall(r"\"((?:[^\"\\]|\\.)*)\"|"
                                           r"'([^']*)'", value)]
    if value.lstrip().startswith("["):
        return words
    return words[0].split() if words else []


def role_of(name):
    """run-server, run-client-gui or run-client for a binary / folder
    name, else None."""
    low = name.lower()
    if "gui" in low:
        return "run-client-gui"
    if "server" in low or re.search(r"(^|[/_-])srv($|[/_-])", low):
        return "run-server"
    if "client" in low or re.search(r"(^|[/_-])cli($|[/_-])", low):
        return "run-client"
    return None


def cargo_tool(top):
    """Cargo: the aliases of .cargo/config.toml (cargo run-server), cargo
    fetch / clippy / clean for install, lint and clean, and cargo run
    --bin NAME for a run-* the aliases do not give."""
    where, aliases = ".cargo/config.toml", {}
    for name in ("config.toml", "config"):
        text = read_text(os.path.join(top, ".cargo", name))
        if text is not None:
            where = ".cargo/" + name
            aliases = toml_tables(text).get("alias", {})
            break
    cmds = {"install": "cargo fetch", "lint": "cargo clippy",
            "clean": "cargo clean"}
    own = set(cmds)
    for t, value in aliases.items():
        words = toml_words(value)
        # cargo's own commands win over an alias of the same name
        if words and t not in ("install", "clean", "build", "run"):
            cmds[t] = "cargo " + " ".join(shlex.quote(w) for w in words)
            own.discard(t)
    tool = Tool("cargo", cmds=cmds, own=own, build="cargo build",
                where=where)
    bins, roots = [], [top]
    tables = toml_tables(read_text(os.path.join(top, "Cargo.toml")) or "")
    for m in toml_words(tables.get("workspace", {}).get("members", "[]")):
        if "*" not in m:
            roots.append(os.path.join(top, m))
    for root in roots:
        text = read_text(os.path.join(root, "Cargo.toml")) or ""
        pkg = toml_words(toml_tables(text).get("package", {}).get(
            "name", "\"\""))
        if pkg and os.path.isfile(os.path.join(root, "src", "main.rs")):
            bins.append(pkg[0])
        bins += [m.group(1) for m in re.finditer(
            r"^\s*\[\[bin\]\][^\[]*?^\s*name\s*=\s*\"([^\"]+)\"", text,
            re.M | re.S)]
        bindir = os.path.join(root, "src", "bin")
        if os.path.isdir(bindir):
            for f in sorted(os.listdir(bindir)):
                if f.endswith(".rs"):
                    bins.append(f[:-3])
                elif os.path.isfile(os.path.join(bindir, f, "main.rs")):
                    bins.append(f)
    for b in bins:
        role = role_of(b)
        if role and role not in cmds and role not in tool.guess:
            tool.guess[role] = f"cargo run --bin {shlex.quote(b)} --"
    return tool


def go_tool(top):
    """Go modules: no targets. go mod download / go vet / go clean for
    install, lint and clean, and go run ./DIR for the main packages whose
    folder names the server or a client."""
    tool = Tool("go", cmds={"install": "go mod download",
                            "lint": "go vet ./...", "clean": "go clean"},
                own=("install", "lint", "clean"), build="go build ./...",
                where="go.mod")
    for f in walk_files(top):
        if not f.endswith(".go") or f.endswith("_test.go"):
            continue
        d = rel(os.path.dirname(f), top)
        role = role_of(d)
        if role and role not in tool.guess and re.search(
                r"^package\s+main\b", read_text(f, 1 << 16) or "", re.M):
            tool.guess[role] = "go run ./" + d
    return tool


def zig_tool(top):
    """build.zig: its steps (zig build run-server), the install step every
    build.zig has, zig fmt --check for lint."""
    text = read_text(os.path.join(top, "build.zig")) or ""
    steps = re.findall(r"\.step\(\s*\"([\w.-]+)\"", text)
    cmds = {"install": "zig build install", "lint": "zig fmt --check ."}
    own = set(cmds)
    for s in steps:
        cmds[s] = f"zig build {s}"
        own.discard(s)
    return Tool("zig", cmds=cmds, own=own, build="zig build")


def cmake_tool(top):
    """CMake: its custom targets (cmake --build build --target run-server),
    clean, and install when the file installs something."""
    text = read_text(os.path.join(top, "CMakeLists.txt")) or ""
    names = re.findall(r"add_custom_target\s*\(\s*([\w.-]+)", text, re.I)
    cmds, own = {"clean": ""}, {"clean"}
    if re.search(r"^\s*install\s*\(", text, re.M | re.I):
        cmds["install"] = ""
        own.add("install")
    for n in names:
        cmds[n] = ""
        own.discard(n)
    for t in cmds:
        cmds[t] = f"{CMAKE_CONF}\ncmake --build build --target {t}"
    return Tool("cmake", cmds=cmds, own=own,
                build=f"{CMAKE_CONF} && cmake --build build",
                where="CMakeLists.txt")


# --------------------------------------------------------------------------
# the tester's client
# --------------------------------------------------------------------------

class Lost(Exception):
    """No reply, or the connection was closed."""

    def __init__(self, conn, sent, why):
        super().__init__(why)
        self.conn = conn
        self.sent = sent
        self.why = why


class Stop(Exception):
    """End the group (already reported)."""


class Conn:
    def __init__(self, port, name="?", greets=True, rcvbuf=None):
        self.name = name
        self.buf = b""
        self.lines = deque()
        self.events = []        # [text, consumed]
        self.closed = False
        self.crlf = False
        self.log = deque(maxlen=14)
        self.greeting = None
        self.sock = None
        last = None
        for host in ("127.0.0.1", "::1"):
            try:
                s = socket.socket(socket.AF_INET6 if ":" in host
                                  else socket.AF_INET)
                if rcvbuf:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
                s.settimeout(3)
                s.connect((host, port))
                s.settimeout(5)     # a send never blocks forever
                self.sock = s
                break
            except OSError as exc:
                last = exc
                s.close()
        if self.sock is None:
            raise Lost(self, "(connect)", f"cannot connect to port {port}: "
                       f"{last}")
        if greets:
            self.greeting = self.line(REPLY_TIMEOUT)
            if self.greeting is not None:
                self.log.append("< " + self.greeting)

    def _fill(self, timeout):
        if self.closed:
            return False
        try:
            ready, _, _ = select.select([self.sock], [], [], max(0, timeout))
        except (OSError, ValueError):
            self.closed = True
            return False
        if not ready:
            return False
        try:
            data = self.sock.recv(1 << 16)
        except OSError:
            data = b""
        if not data:
            self.closed = True
            return False
        self.buf += data
        while b"\n" in self.buf:
            raw, _, self.buf = self.buf.partition(b"\n")
            if raw.endswith(b"\r"):
                self.crlf = True
                raw = raw[:-1]
            self.lines.append(raw)
        return True

    def line(self, timeout):
        """The next line (bytes decoded), events included."""
        end = time.monotonic() + timeout
        while not self.lines:
            left = end - time.monotonic()
            if left <= 0 or (not self._fill(left) and self.closed):
                break
        if not self.lines:
            return None
        return self.lines.popleft().decode("utf-8", "replace")

    def raw_line(self, timeout):
        end = time.monotonic() + timeout
        while not self.lines:
            left = end - time.monotonic()
            if left <= 0 or (not self._fill(left) and self.closed):
                return None
        return self.lines.popleft()

    def send(self, data):
        if isinstance(data, str):
            data = data.encode()
        try:
            self.sock.sendall(data)
        except OSError:
            self.closed = True
            return False
        return True

    def reply(self, timeout=REPLY_TIMEOUT, sent="?"):
        """The next line that is not an event (events are kept)."""
        end = time.monotonic() + timeout
        while True:
            line = self.line(max(0.0, end - time.monotonic()))
            if line is None:
                why = "connection closed by the server" if self.closed \
                    else f"no reply within {timeout:.0f}s"
                self.log.append("< (" + why + ")")
                raise Lost(self, sent, why)
            if line.startswith("EVT"):
                self.events.append([line, False])
                self.log.append("< " + short(line))
                continue
            self.log.append("< " + short(line))
            return line

    def cmd(self, text, timeout=REPLY_TIMEOUT):
        self.log.append("> " + short(text))
        if not self.send(text + "\n"):
            raise Lost(self, text, "connection closed by the server")
        return self.reply(timeout, text)

    def try_cmd(self, text, timeout=REPLY_TIMEOUT):
        try:
            return self.cmd(text, timeout)
        except Lost:
            return None

    def pump(self, seconds):
        """Read for `seconds`, keeping every line as an event or a stray
        line."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            while self.lines:
                line = self.lines.popleft().decode("utf-8", "replace")
                self.events.append([line, False])
            if not self._fill(end - time.monotonic()) and self.closed:
                break
        while self.lines:
            line = self.lines.popleft().decode("utf-8", "replace")
            self.events.append([line, False])

    def event(self, pred, timeout=EVENT_TIMEOUT):
        """The first event (not yet taken) for which pred is true."""
        end = time.monotonic() + timeout
        while True:
            while self.lines:
                line = self.lines.popleft().decode("utf-8", "replace")
                self.events.append([line, False])
            for ev in self.events:
                if not ev[1] and pred(ev[0]):
                    ev[1] = True
                    return ev[0]
            left = end - time.monotonic()
            if left <= 0 or (not self._fill(min(left, 0.2)) and
                             self.closed and not self.lines):
                return None

    def seen(self, pred):
        """The events not yet taken for which pred is true."""
        return [e[0] for e in self.events if not e[1] and pred(e[0])]

    def clear(self):
        self.pump(0.02)
        for ev in self.events:
            ev[1] = True

    def transcript(self):
        return "\n".join(self.log)

    def close(self, reset=False):
        if self.sock is None:
            return
        try:
            if reset:
                self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                                     b"\x01\x00\x00\x00\x00\x00\x00\x00")
            self.sock.close()
        except OSError:
            pass
        self.closed = True

    def wait_closed(self, timeout):
        end = time.monotonic() + timeout
        while not self.closed and time.monotonic() < end:
            self.pump(min(0.2, end - time.monotonic()))
        return self.closed


def ok_json(reply):
    """The JSON value after "OK ", or None."""
    if not reply or not reply.startswith("OK"):
        return None
    try:
        return json.loads(reply[2:].strip())
    except ValueError:
        return None


def is_error(reply):
    return reply is not None and not reply.startswith("OK") and \
        not reply.startswith("EVT")


def find_key(obj, key):
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            r = find_key(v, key)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = find_key(v, key)
            if r is not None:
                return r
    return None


def ids_of(value):
    """LOOK items / npcs / players: strings, or objects with an id."""
    out, names = [], {}
    for e in value if isinstance(value, list) else []:
        if isinstance(e, (str, int)):
            out.append(str(e))
        elif isinstance(e, dict):
            i = next((e[k] for k in ("id", "key", "name", "type")
                      if isinstance(e.get(k), (str, int))), None)
            if i is None:
                continue
            out.append(str(i))
            nm = next((e[k] for k in ("name", "display_name", "title")
                       if isinstance(e.get(k), str)), None)
            if nm:
                names[str(i)] = nm
    return out, names


def exit_dirs(look):
    ex = find_key(look, "exits")
    if isinstance(ex, dict):
        return [str(k) for k in ex]
    if isinstance(ex, list):
        out = []
        for e in ex:
            if isinstance(e, str):
                out.append(e)
            elif isinstance(e, dict):
                d = next((e[k] for k in ("direction", "dir", "name", "id")
                          if isinstance(e.get(k), str)), None)
                if d:
                    out.append(d)
        return out
    if isinstance(ex, str):
        return [w for w in re.split(r"[,\s]+", ex) if w]
    return None


def room_id(look):
    room = look.get("room") if isinstance(look, dict) else None
    if isinstance(room, dict):
        for k in ("id", "key", "room_id", "slug"):
            if isinstance(room.get(k), (str, int)):
                return str(room[k])
    if isinstance(room, str):
        return room
    return None


def hp_of(reply):
    """The player's HP in a STATUS reply, or None."""
    data = ok_json(reply)
    if data is not None:
        for key in ("hp", "health", "HP", "health_points", "current_hp",
                    "life", "pv"):
            v = find_key(data, key)
            if isinstance(v, dict):
                v = next((v[k] for k in ("current", "cur", "value", "now",
                                         "hp") if k in v), None)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return v
    m = re.search(r"(?i)\b(?:hp|health|pv|life)\b\s*[=:]?\s*(\d+)",
                  reply or "")
    return int(m.group(1)) if m else None


# --------------------------------------------------------------------------
# the world, explored through LOOK and MOVE
# --------------------------------------------------------------------------

class WorldMap:
    def __init__(self):
        self.rooms = {}         # id -> {"look", "exits", "items", "npcs"}
        self.edges = {}         # id -> {dir: id}
        self.failed = {}        # id -> {dir: reply}
        self.start = None
        self.names = {}         # id -> display name (LOOK objects)
        self.first_look = None  # raw reply
        self.first_move = None  # (command, reply)
        self.first_ok_move = None
        self.fallback = False   # LOOK shows no exits: directions tried
        self.complete = True
        self.commands = 0
        self.quests = None      # QUESTS reply
        self.error = None

    def add(self, rid, look):
        exits = exit_dirs(look)
        if exits is None:
            exits = list(DIRS)
            self.fallback = True
        items, inames = ids_of(look.get("items"))
        npcs, nnames = ids_of(look.get("npcs"))
        self.names.update(inames)
        self.names.update(nnames)
        self.rooms[rid] = {"look": look, "exits": exits, "items": items,
                           "npcs": npcs}
        self.edges.setdefault(rid, {})
        self.failed.setdefault(rid, {})

    def rename(self, old, new):
        if old == new or old not in self.rooms:
            return
        self.rooms.setdefault(new, self.rooms.pop(old))
        self.edges.setdefault(new, {}).update(self.edges.pop(old, {}))
        self.failed.setdefault(new, {}).update(self.failed.pop(old, {}))
        for e in self.edges.values():
            for d, v in e.items():
                if v == old:
                    e[d] = new
        if self.start == old:
            self.start = new

    def path(self, src, dst):
        if src == dst:
            return []
        seen = {src: None}
        todo = deque([src])
        while todo:
            cur = todo.popleft()
            for d, nxt in self.edges.get(cur, {}).items():
                if nxt not in seen:
                    seen[nxt] = (cur, d)
                    if nxt == dst:
                        out = []
                        while seen[nxt] is not None:
                            nxt, d2 = seen[nxt]
                            out.append(d2)
                        return out[::-1]
                    todo.append(nxt)
        return None

    def by_distance(self):
        order, seen = [], {self.start}
        todo = deque([self.start])
        while todo:
            cur = todo.popleft()
            order.append(cur)
            for nxt in self.edges.get(cur, {}).values():
                if nxt not in seen:
                    seen.add(nxt)
                    todo.append(nxt)
        return [r for r in order if r in self.rooms]

    def undirected(self):
        adj = {r: set() for r in self.rooms}
        for a, e in self.edges.items():
            for b in e.values():
                if a != b and a in adj and b in adj:
                    adj[a].add(b)
                    adj[b].add(a)
        return adj


def look_of(conn):
    reply = conn.cmd("LOOK")
    data = ok_json(reply)
    return reply, data if isinstance(data, dict) else None


def explore(conn, wm, budget=900):
    reply, look = look_of(conn)
    wm.first_look = reply
    if look is None:
        wm.error = "LOOK does not answer OK <JSON object>: " + short(reply)
        return
    start = room_id(look) or "?start"
    start_room = look.get("room")
    wm.start = start
    wm.add(start, look)
    cur = start

    def move(d):
        wm.commands += 1
        r = conn.cmd(f"MOVE {d}")
        if wm.first_move is None:
            wm.first_move = (f"MOVE {d}", r)
        m = MOVE_RE.match(r)
        return (m.group(1) if m else None), r

    def arrive(dest):
        if dest in wm.rooms:
            return dest
        wm.commands += 1
        _, lk = look_of(conn)
        if lk is None:
            lk = {}
        if wm.start == "?start" and isinstance(start_room, dict) and \
                lk.get("room") == start_room:
            wm.rename("?start", dest)
            return dest
        wm.add(dest, lk)
        return dest

    while wm.commands < budget:
        info = wm.rooms[cur]
        todo = [d for d in info["exits"]
                if d not in wm.edges[cur] and d not in wm.failed[cur]]
        if todo:
            d = todo[0]
            dest, r = move(d)
            if dest is None:
                wm.failed[cur][d] = r
                continue
            if wm.first_ok_move is None:
                wm.first_ok_move = (f"MOVE {d}", r)
            src = cur
            dest = arrive(dest)
            if src not in wm.rooms:         # it was ?start, now renamed
                src = wm.start
            wm.edges.setdefault(src, {})[d] = dest
            cur = dest
            continue
        target = None
        seen = {cur: []}
        queue = deque([cur])
        while queue and target is None:
            r0 = queue.popleft()
            for d, nxt in wm.edges.get(r0, {}).items():
                if nxt in seen:
                    continue
                seen[nxt] = seen[r0] + [d]
                left = [x for x in wm.rooms.get(nxt, {}).get("exits", [])
                        if x not in wm.edges.get(nxt, {})
                        and x not in wm.failed.get(nxt, {})]
                if left:
                    target = nxt
                    break
                queue.append(nxt)
        if target is None:
            break
        for d in seen[target]:
            want = wm.edges[cur].get(d)
            dest, r = move(d)
            if dest is None:
                wm.failed[cur][d] = r
                wm.edges[cur].pop(d, None)
                break
            cur = arrive(dest)
            if cur != want:
                break
    else:
        wm.complete = False
    wm.commands += 1
    wm.quests = conn.cmd("QUESTS")


class Walker:
    """Moves a player through the explored map."""

    def __init__(self, conn, wm, start=None):
        self.c = conn
        self.wm = wm
        self.cur = start or wm.start

    def goto(self, target):
        for _ in range(3):
            path = self.wm.path(self.cur, target)
            if path is None:
                return False
            if not path:
                return True
            for d in path:
                r = self.c.cmd(f"MOVE {d}")
                m = MOVE_RE.match(r)
                if not m:
                    return False
                want = self.wm.edges.get(self.cur, {}).get(d)
                self.cur = m.group(1)
                if self.cur != want:
                    break
            else:
                return self.cur == target
        return self.cur == target


# --------------------------------------------------------------------------
# the context: build, server start, the explored world (once)
# --------------------------------------------------------------------------

class Prep:
    def __init__(self):
        self.tool = None        # the building tool (Tool)
        self.rule = None        # build rule (the build command: not make)
        self.build_ok = None    # True / False / None (not run)
        self.build_why = None
        self.build_out = ""
        self.launch = None      # Launch for run-server
        self.server_why = None  # why no server
        self.greets = True
        self.probe_ports = None
        self.map = None
        self.map_why = None
        self.probe_status = None
        self.start_failed = None
        self.world_files = []
        self.names = {}         # display names from the world files


class Ctx:
    def __init__(self, args, rep, ws):
        self.args = args
        self.rep = rep
        self.ws = ws
        self.src = None
        self.project = args.project
        self.lock = threading.Lock()
        self.shared = {}        # the same dict in the copies of the groups
        self.port_lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(max(2, os.cpu_count() or 2))

    def prepare(self):
        with self.lock:
            fut = self.shared.get("prep")
            mine = fut is None
            if mine:
                fut = self.shared["prep"] = futures.Future()
        if mine:
            try:
                fut.set_result(do_prepare(self))
            except BaseException as exc:
                fut.set_exception(exc)
        return fut.result()


def do_prepare(ctx):
    p = Prep()
    ws = ctx.ws
    p.world_files = [f for f in walk_files(ctx.src.dir if ctx.src else
                                           ws.dir) if looks_like_world(f)]
    for f in p.world_files:
        data = load_world(f)
        if data is not None:
            for k, v in name_index(data).items():
                p.names.setdefault(k, v)
    tool = find_tool(ws.dir)
    if tool is None or not core.have(tool.kind):
        p.server_why = "no building tool" if tool is None else \
            f"{tool.kind} is not installed"
        return p
    p.tool = tool
    if tool.kind != "make":
        return prepare_other(ctx, p, tool)
    text = tool.text
    rule, lines = build_rule(ws.dir, text)
    if rule is None:
        p.build_why = lines
    else:
        p.rule = rule
        missing = missing_tool(lines, ws.dir) if lines else None
        if missing:
            p.build_why = f"{missing} is not installed (make {rule})"
        else:
            env = dict(child_env(), **MAKE_ENV)
            jobs = f"-j{max(2, os.cpu_count() or 2)}"
            res = core.run(["make", jobs] + rule.split(), cwd=ws.dir,
                           timeout=600, env=env)
            if res.rc != 0 and not res.timed_out:
                # a Makefile that does not build in parallel
                res = core.run(["make"] + rule.split(), cwd=ws.dir,
                               timeout=600, env=env)
            p.build_out = core.output(res)
            p.build_ok = res.rc == 0
            if res.timed_out:
                p.build_why = "make " + rule + " still running after 600s"
    if "run-server" not in core.makefile_targets(text):
        p.server_why = "no run-server rule"
        return p
    if p.build_ok is False:
        p.server_why = f"make {p.rule} failed"
        return p
    return launch_server(ctx, p)


def launch_server(ctx, p):
    launch = find_launch(ctx.ws.dir, "run-server", tool=p.tool)
    if launch.script is None:
        p.server_why = launch.why
        return p
    p.launch = launch
    probe_server(ctx, p)
    return p


def prepare_other(ctx, p, tool):
    """The build and the server of a project with no Makefile."""
    p.rule = tool.build
    res = core.run(["sh", "-c", tool.build], cwd=ctx.ws.dir, timeout=600,
                   env=child_env())
    p.build_out = core.output(res)
    p.build_ok = res.rc == 0
    if res.timed_out:
        p.build_why = tool.build + " still running after 600s"
    if p.build_ok is False:
        p.server_why = f"{tool.build} failed"
        return p
    if "run-server" not in tool.cmds and "run-server" not in tool.guess:
        p.server_why = f"no run-server in {tool.where} (and no server " \
            "program found to run)"
        return p
    return launch_server(ctx, p)


def probe_server(ctx, p):
    """Start the server once: its port (ours, or a fixed one), the
    greeting, then the world is explored with it."""
    launch = p.launch
    srv = Server(ctx, launch=launch)
    try:
        ok = srv.start(probe=True)
        if not ok:
            p.server_why = "the server does not start (see commands)"
            p.start_failed = srv.why
            p.probe_status = srv.detail()
            p.launch = None
            return
        try:
            c = Conn(srv.port, "scout", greets=False)
            c.greeting = c.line(1.5)
            p.greets = c.greeting is not None
            if p.greets:
                c.log.append("< " + c.greeting)
            r = c.cmd("CONNECT scout")
            if not r.startswith("OK"):
                p.map_why = "CONNECT scout: " + short(r)
                return
            wm = WorldMap()
            explore(c, wm)
            if wm.error:
                p.map_why = wm.error
                return
            p.map = wm
        except Lost as exc:
            p.map_why = f"{exc.sent}: {exc.why}" + (
                "" if srv.alive() else f" (server {srv.proc.status()})")
            p.probe_status = exc.conn.transcript() + "\n" + srv.detail()
    finally:
        srv.stop()


class Server:
    def __init__(self, ctx, cwd=None, launch=None):
        self.ctx = ctx
        self.cwd = cwd or ctx.ws.dir
        self.launch = launch or ctx.prepare().launch
        self.proc = None
        self.port = None
        self.why = None
        self.slot = False
        self.locked = False
        self.conns = []

    def start(self, probe=False, timeout=None):
        L = self.launch
        ctx = self.ctx
        if L.fixed is not None:
            ctx.port_lock.acquire()
            self.locked = True
            port = L.fixed
        else:
            port = free_port()
        ctx.slots.acquire()
        self.slot = True
        script = L.script.replace(PORT_MARK, str(port))
        env = child_env()
        env["PORT"] = str(port)
        self.proc = Proc(["sh", "-c", script], self.cwd, env)
        if self.proc.error:
            self.why = self.proc.error
            return False
        limit = timeout or L.timeout
        end = time.monotonic() + limit
        while time.monotonic() < end:
            if STOPPING.is_set():
                raise KeyboardInterrupt
            if not self.proc.alive():
                time.sleep(0.05)
                self.why = f"{self.proc.status()} before listening"
                return False
            ports = session_ports(self.proc.pid)
            if ports is None:
                if L.mode != "probe" or L.fixed is not None:
                    if can_connect(port):
                        self.port = port
                        return True
                else:
                    self.why = "the port cannot be found without /proc"
                    return False
            elif port in ports:
                self.port = port
                if probe and L.mode == "probe":
                    L.mode = "port"     # the PORT environment variable
                return True
            elif ports and probe and L.mode == "probe":
                # its own port: probe each (the one that greets first)
                time.sleep(0.2)
                ports = session_ports(self.proc.pid) or ports
                self.port = min(ports)
                L.fixed = self.port
                L.mode = "fixed"
                return True
            time.sleep(0.03)
        self.why = f"not listening on port {port} after {limit:.0f}s" if \
            L.mode != "probe" else f"not listening after {limit:.0f}s"
        return False

    def connect(self, name="?", rcvbuf=None):
        c = Conn(self.port, name, greets=self.ctx.prepare().greets,
                 rcvbuf=rcvbuf)
        self.conns.append(c)
        return c

    def player(self, name):
        c = self.connect(name)
        r = c.cmd(f"CONNECT {name}")
        if not r.startswith("OK"):
            raise Lost(c, f"CONNECT {name}", "refused: " + short(r))
        return c

    def alive(self):
        return self.proc is not None and self.proc.alive()

    def output(self):
        return self.proc.output() if self.proc else ""

    def detail(self, n=6):
        out = f"server: {self.launch.shown()}"
        if self.port:
            out += f"  (port {self.port})"
        if self.proc is not None:
            out += f"\nserver output (last lines):\n{tail(self.output(), n)}"
        return out

    def stop(self, gentle=False):
        for c in self.conns:
            c.close()
        if self.proc is not None:
            self.proc.stop(gentle)
        if self.slot:
            self.ctx.slots.release()
            self.slot = False
        if self.locked:
            self.ctx.port_lock.release()
            self.locked = False


def need_server(ctx, gid, want_map=True):
    p = ctx.prepare()
    rep = ctx.rep
    if p.launch is None:
        rep.skip(gid, "no server to test: " + (p.server_why or "?"))
        return None
    if want_map and p.map is None:
        rep.skip(gid, "the world could not be explored (see world)")
        return None
    return p


def server_group(ctx, gid, quote, body, want_map=True):
    """Start a server of its own for the group, run body(ctx, srv, wm),
    report a lost connection or a dead server."""
    rep = ctx.rep
    rep.section(gid)
    p = need_server(ctx, gid, want_map)
    if p is None:
        return
    srv = Server(ctx)
    try:
        if not srv.start():
            ko(rep, "the server starts", False, "every", got=srv.why,
               detail=srv.detail())
            return
        try:
            body(ctx, srv, p.map)
        except Lost as exc:
            report_lost(rep, srv, exc, quote)
        except Stop:
            pass
    finally:
        srv.stop()


def report_lost(rep, srv, exc, quote):
    time.sleep(0.1)
    if not srv.alive():
        ko(rep, "the server keeps running", False, quote,
           got=srv.proc.status(), detail=f"after: {exc.sent}\n"
           + exc.conn.transcript() + "\n" + srv.detail())
    else:
        ko(rep, f"{short(exc.sent, 60)}: a reply", False, quote,
           got=exc.why, detail=exc.conn.transcript())


def server_alive(rep, srv, what, quote):
    time.sleep(0.05)
    ok = srv.alive()
    ko(rep, f"the server is still running after {what}", ok, quote,
       got=None if ok else srv.proc.status(),
       detail=None if ok else srv.detail())
    if not ok:
        raise Stop


# --------------------------------------------------------------------------
# groups: files, makefile, lint, readme, repo
# --------------------------------------------------------------------------

_GIT: dict = {}
_GIT_LOCK = threading.Lock()


def git_lines(project, args):
    key = (project, tuple(args))
    with _GIT_LOCK:
        if key not in _GIT:
            res = core.run(["git", "-c", "core.quotepath=off"] + list(args),
                           cwd=project, timeout=30)
            _GIT[key] = None if res.rc != 0 else [
                x for x in res.out.decode("utf-8", "replace").split("\n")
                if x]
        return _GIT[key]


def group_files(ctx):
    rep = ctx.rep
    rep.section("files")
    top = ctx.src.dir
    tool = find_tool(top)
    ko(rep, "a building tool at the root" + (f": {tool.name()}" if tool
                                             else ""), tool is not None,
       "build", got=None if tool else "no Makefile, Cargo.toml, go.mod, "
       "build.zig nor CMakeLists.txt")
    files = walk_files(top)
    langs, others, py = {}, {}, []
    for f in files:
        ext = os.path.splitext(f)[1].lower()
        if ext in LANGS:
            langs[LANGS[ext]] = langs.get(LANGS[ext], 0) + 1
        elif ext == ".py" or ext == ".pyw":
            py.append(rel(f, top))
        elif ext in OTHER_LANGS:
            others[OTHER_LANGS[ext]] = others.get(OTHER_LANGS[ext], 0) + 1
    ko(rep, "no Python file", not py, "python",
       got=None if not py else ", ".join(py[:6])
       + (f" (+{len(py) - 6})" if len(py) > 6 else ""))
    ok = bool(langs)
    ko(rep, "sources in C, C++, Rust, Go or Zig", ok, "language",
       got=None if ok else "no .c / .cpp / .rs / .go / .zig file")
    if langs:
        rep.info("sources: " + ", ".join(f"{n} {k}" for k, n in
                                         sorted(langs.items())))
    need = {"cargo": ("Rust",), "go": ("Go",), "zig": ("Zig",),
            "cmake": ("C", "C++")}.get(tool.kind if tool else "")
    if need and langs:
        ok = any(lang in langs for lang in need)
        ko(rep, f"{tool.name()} matches the language of the sources", ok,
           "match", got=None if ok else "no " + " / ".join(need) + " file")
    if others:
        warn(rep, "other languages: " + ", ".join(
            f"{n} {k}" for k, n in sorted(others.items())),
            "fine for a web-based GUI (the subject allows one); the "
            "server and the CLI client must be in an allowed language",
            quote="language")
    worlds = [rel(f, top) for f in files if looks_like_world(f)]
    ko(rep, "world data in YAML or JSON", bool(worlds), "world_data",
       got=None if worlds else "no .json / .yaml / .yml file with rooms "
       "and exits")
    if worlds:
        rep.info("world data: " + ", ".join(worlds[:5]))
        bad = [w for w in worlds
               if load_world(os.path.join(top, w)) is None
               and w.endswith(".json")]
        for w in bad:
            ko(rep, f"{w}: valid JSON", False, "world_data",
               got="json cannot read it")


def group_makefile(ctx):
    rep = ctx.rep
    rep.section("makefile")
    tool = find_tool(ctx.ws.dir)
    if not ko(rep, "a building tool", tool is not None, "build",
              got=None if tool else "no Makefile, Cargo.toml, go.mod, "
              "build.zig nor CMakeLists.txt"):
        return
    if tool.kind != "make":
        other_targets(ctx, tool)
    if not core.have(tool.kind):
        rep.skip(tool.name(), f"{tool.kind} not installed")
        return
    if tool.kind == "make":
        make_targets(ctx, tool)
    p = ctx.prepare()
    if p.rule is None:
        ko(rep, "a rule that compiles (all / build / compile / install)",
           False, "build", got=p.build_why)
    elif p.build_ok is None:
        rep.skip(tool_run(tool, p.rule), p.build_why or "not run")
    elif not p.build_ok and OFFLINE.search(p.build_out):
        rep.skip(tool_run(tool, p.rule), "the build downloads packages "
                 "(42next runs it offline)")
    else:
        ko(rep, f"{tool_run(tool, p.rule)} builds the project", p.build_ok,
           "build", got=None if p.build_ok else "failed",
           detail=None if p.build_ok else core.short_errors(p.build_out))
    if "clean" in tool.targets() and p.build_ok:
        check_clean(ctx, tool)


def tool_run(tool, rule):
    """How the build is shown: make all, cargo build..."""
    return f"make {rule}" if tool.kind == "make" else rule


def make_targets(ctx, tool):
    rep = ctx.rep
    targets = tool.targets()
    miss = [r for r in TARGETS if r not in targets]
    ko(rep, "rules: " + ", ".join(TARGETS), not miss, "makefile",
       got=None if not miss else "missing: " + ", ".join(miss))
    for rule in ("run-server", "run-client", "run-client-gui"):
        if rule not in targets:
            continue
        rc, lines, raw = dry_lines(ctx.ws.dir, rule)
        ok = rc == 0 and bool(lines)
        ko(rep, f"make -n {rule} gives a command", ok, "makefile",
           got=None if ok else (tail(raw, 2).replace("\n", " ; ") or
                                "no command"))
        if ok and rep.verbose:
            rep.info(f"{rule}: " + short(" ; ".join(lines[-2:]), 140))
    if "install" in targets:
        rc, lines, raw = dry_lines(ctx.ws.dir, "install")
        if rc == 0 and rep.verbose:
            rep.info("install: " + short(" ; ".join(lines) or "nothing",
                                         140))


def other_targets(ctx, tool):
    """Cargo, Go modules, build.zig, CMake: the targets the group wrote,
    the tool's own commands; a missing name is a WARN (the subject does
    not say how a target is named with these tools)."""
    rep = ctx.rep
    rep.info(f"building tool: {tool.name()} (no Makefile)")
    mine = [t for t in TARGETS if t in tool.cmds and t not in tool.own]
    own = [t for t in TARGETS if t in tool.own]
    miss = [t for t in TARGETS if t not in tool.cmds]
    if mine:
        rep.check(f"{tool.where}: " + ", ".join(mine), True)
    if own:
        cmds = [(t, tool.cmds[t].split("\n")[-1]) for t in own]
        rep.info(f"{tool.kind}'s own commands: " + ", ".join(
            f"{t} = {c}" for t, c in cmds))
    if miss:
        guessed = [f"{t} = {tool.guess[t]}" for t in miss if t in tool.guess]
        warn(rep, f"{tool.name()}: no " + ", ".join(miss),
             TOOL_HOW[tool.kind] + "; the subject does not say how a target "
             f"is named with {tool.name()}: up to the evaluator"
             + ("\n42next runs: " + ", ".join(guessed) if guessed else ""),
             quote="makefile")


def check_clean(ctx, tool):
    rep = ctx.rep
    name = tool.shown("clean")
    # CMake keeps the absolute path of its build: it builds again in place
    again = tool.kind == "cmake"
    with core.Workspace(ctx.project, prefix="42next-tap-clean-",
                        source=ctx.src) as before, \
            core.Workspace(ctx.project, prefix="42next-tap-clean2-",
                           source=ctx.src if again else ctx.ws) as built:
        if again:
            core.run(["sh", "-c", tool.build], cwd=built.dir, timeout=600,
                     env=child_env())
        old = set(rel(f, before.dir) for f in walk_all(before.dir))
        made = [f for f in (rel(x, built.dir) for x in walk_all(built.dir))
                if f not in old]
        res = core.run(tool.argv("clean"), cwd=built.dir, timeout=120,
                       env=dict(child_env(), **MAKE_ENV))
        left = [f for f in made if os.path.exists(os.path.join(built.dir,
                                                               f))]
        if res.rc != 0:
            ko(rep, name, False, "build", got="failed",
               detail=core.short_errors(core.output(res)))
            return
        objs = [f for f in left if f.endswith((".o", ".obj", ".d"))]
        if not made:
            rep.check(name, True)
        elif len(left) == len(made):
            ko(rep, f"{name} removes what the build made", False, "build",
               got="nothing removed: " + ", ".join(left[:6]))
        elif objs:
            ko(rep, f"{name} removes the object files", False, "build",
               got="still there: " + ", ".join(objs[:6]))
        else:
            rep.check(f"{name} removes {len(made) - len(left)}/"
                      f"{len(made)} built files", True)


def walk_all(top):
    out = []
    for root, dirs, files in os.walk(top):
        dirs[:] = [d for d in dirs if d != ".git"]
        out += [os.path.join(root, f) for f in files]
    return out


def group_lint(ctx):
    rep = ctx.rep
    rep.section("lint")
    tool = find_tool(ctx.src.dir)
    if tool is None:
        rep.skip("lint", "no building tool (see files)")
        return
    name = tool.shown("lint")
    if not core.have(tool.kind):
        rep.skip(name, f"{tool.kind} not installed")
        return
    if "lint" not in tool.targets():
        if tool.kind == "make":
            ko(rep, "make lint", False, "makefile", got="no lint rule")
        else:
            rep.skip("lint", f"no lint in {tool.where} (see makefile)")
        return
    own = "lint" in tool.own
    rc, lines, raw = tool.lines(ctx.src.dir, "lint")
    if rc != 0:
        ko(rep, "make -n lint", False, "lint",
           got=tail(raw, 2).replace("\n", " ; "))
        return
    joined = " ; ".join(lines)
    if not LINTERS.search(joined) and not own:
        warn(rep, f"{name} runs no known linter",
             f"{name}: " + short(joined or "nothing", 160), quote="lint")
        if not lines:
            return
    missing = missing_tool(lines, ctx.src.dir)
    if missing:
        rep.skip(name, f"{missing} is not installed")
        return
    if any(NET_TOOLS.search(ln) for ln in lines):
        rep.skip(name, "it downloads or installs packages")
        return
    with core.Workspace(ctx.project, prefix="42next-tap-lint-",
                        source=ctx.src) as ws:
        with ctx.slots:
            res = core.run(tool.argv("lint"), cwd=ws.dir, timeout=600,
                           env=dict(child_env(), **MAKE_ENV))
    out = core.output(res)
    ok = res.rc == 0
    if not ok and re.search(r"no such (sub)?command|is not installed",
                            out, re.I):
        rep.skip(name, short(tail(out, 1), 100))
        return
    if not ok and OFFLINE.search(out):
        rep.skip(name, "it downloads packages (42next runs it offline)")
        return
    if own and not ok:
        # the group wrote no lint target: the linter is 42next's choice
        warn(rep, f"{name} fails (no lint target: 42next ran the "
             "standard linter)", core.short_errors(out, 12), quote="lint")
        return
    ko(rep, f"{name} passes", ok, "lint",
       got=None if ok else ("timeout" if res.timed_out else "failed"),
       detail=None if ok else core.short_errors(out, 12))
    if ok:
        rep.info("lint: " + short(joined, 140))


README_SECTIONS = ("Architecture", "Protocol Implementation",
                   "Combat System", "Quest System", "World Design",
                   "Server Logging", "Group Contributions",
                   "Building and Running", "Testing")


def group_readme(ctx):
    rep = ctx.rep
    rep.section("readme")
    top = ctx.src.dir
    if not core.check_readme(rep, top, README_SECTIONS):
        return
    text = read_text(os.path.join(top, "README.md")) or ""
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    m = re.search(r"curriculum by\s+(.*)$", first.strip("*_ "), re.I)
    if not m:
        return
    names = [n for n in re.split(r",|\band\b|&|/|\s+", m.group(1).strip(
        " .*_")) if re.fullmatch(r"[\w.-]+", n.strip())]
    ok = 2 <= len(names) <= 3
    ko(rep, "first line: 2 or 3 logins", ok, "team",
       got=None if ok else f"{len(names)}: " + ", ".join(names))


def group_repo(ctx):
    rep = ctx.rep
    rep.section("repo")
    core.check_repo(rep, ctx.project)
    authors = git_lines(ctx.project, ["log", "--format=%ae"])
    if authors is None:
        return
    people = sorted(set(authors))
    if len(people) < 2:
        warn(rep, f"{len(people)} commit author(s): " + ", ".join(people),
             "a group of 2 or 3: each member commits", quote="commits")
    elif rep.verbose:
        rep.info(f"{len(people)} commit authors")


# --------------------------------------------------------------------------
# the protocol groups
# --------------------------------------------------------------------------

def group_commands(ctx):
    p = ctx.prepare()
    if p.start_failed:
        ctx.rep.section("commands")
        ko(ctx.rep, f"the server starts ({p.tool.shown('run-server')})",
           False, "every", got=p.start_failed, detail=p.probe_status)
        return
    server_group(ctx, "commands", "every", body_commands)


def body_commands(ctx, srv, wm):
    rep = ctx.rep
    c = Conn(srv.port, "alice", greets=False)
    srv.conns.append(c)
    g = c.line(REPLY_TIMEOUT)
    exact = g is not None and re.fullmatch(r"OK hello proto=1( .*)?", g)
    if exact:
        rep.check("greeting: OK hello proto=1", True)
    elif g is not None and g.startswith("OK"):
        warn(rep, "greeting differs from the example", f"got: {g}",
             quote="ex_hello")
    else:
        ko(rep, "greeting on connect: OK hello proto=1", False, "ex_hello",
           got="nothing within 3s" if g is None else g)
    r = c.cmd("CONNECT alice")
    if r == "OK connected":
        rep.check("CONNECT alice -> OK connected", True)
    elif r.startswith("OK"):
        warn(rep, "CONNECT alice: more than the example", f"got: {r}",
             quote="ex_hello")
    else:
        ko(rep, "CONNECT alice -> OK connected", False, "ex_hello", got=r)
        raise Stop
    srv.player("bobby")
    unknown = c.cmd("XYZZY")
    if not ko(rep, "unknown command XYZZY: an error reply", is_error(unknown),
              "malformed", got=unknown):
        unknown = None
    walker = Walker(c, wm)
    item_room = next((r for r in wm.by_distance() if wm.rooms[r]["items"]),
                     None)
    npc_room = next((r for r in wm.by_distance() if wm.rooms[r]["npcs"]),
                    None)
    qid = quest_id(wm.quests)
    plan = [("LOOK", ["LOOK"]), ("WHO", ["WHO"]), ("STATUS", ["STATUS"]),
            ("INVENTORY", ["INVENTORY"]), ("QUESTS", ["QUESTS"]),
            ("QUEST", ["QUEST"] + ([f"QUEST {qid}", f"QUEST ACCEPT {qid}",
                                    f"QUEST INFO {qid}"] if qid else [])
             + ["QUEST LIST", "QUEST STATUS"]),
            ("CHAT", ["CHAT GLOBAL hello there", "CHAT ROOM hello"]),
            ("GROUP", ["GROUP", "GROUP LIST", "GROUP INVITE bobby",
                       "GROUP JOIN bobby", "GROUP CREATE crew",
                       "GROUP LEAVE", "GROUP CHAT hi"])]
    results = {}
    for verb, variants in plan:
        results[verb] = try_variants(c, verb, variants, unknown)
    item = None
    if item_room is not None and walker.goto(item_room):
        item = wm.rooms[item_room]["items"][0]
    results["TAKE"] = try_variants(c, "TAKE", [f"TAKE {item}"] if item
                                   else ["TAKE lamp"], unknown)
    results["DROP"] = try_variants(c, "DROP", [f"DROP {item}"] if item
                                   else ["DROP lamp"], unknown)
    npc = None
    if npc_room is not None and walker.goto(npc_room):
        npc = wm.rooms[npc_room]["npcs"][0]
    results["TALK"] = try_variants(c, "TALK", [f"TALK {npc}"] if npc
                                   else ["TALK guard"], unknown)
    results["ATTACK"] = try_variants(c, "ATTACK", [f"ATTACK {npc}"] if npc
                                     else ["ATTACK guard"], unknown)
    _, look = look_of(c)
    exits = exit_dirs(look) if look else None
    results["MOVE"] = try_variants(c, "MOVE", [f"MOVE {d}" for d in
                                               (exits or ["north"])[:3]],
                                   unknown)
    for verb in ("LOOK", "MOVE", "CHAT", "TAKE", "DROP", "INVENTORY", "TALK",
                 "ATTACK", "STATUS", "QUEST", "QUESTS", "WHO", "GROUP"):
        known, shown = results[verb]
        ko(rep, f"{verb} is supported", known, "every",
           got=None if known else shown, detail=None if known else
           f"same reply as the unknown command XYZZY: {unknown}")
    r = c.cmd("QUIT")
    closed = c.wait_closed(2.0)
    if r.startswith("OK") or closed:
        rep.check("QUIT is supported", True)
    else:
        ko(rep, "QUIT is supported", False, "every", got=r)
    if not closed:
        warn(rep, "QUIT: the server keeps the connection open (2s)",
             f"reply: {r}", quote="every")
    server_alive(rep, srv, "QUIT", "every")


def try_variants(c, verb, variants, unknown):
    """(supported, what was answered)."""
    shown = []
    for v in variants:
        r = c.cmd(v)
        shown.append(f"{v} -> {short(r, 70)}")
        if r.startswith("OK"):
            return True, v
        if UNKNOWN_RE.search(r):
            continue
        if unknown is None:
            return True, v
        a = re.sub(re.escape(v.split()[0]), "<cmd>", r, flags=re.I)
        b = re.sub("XYZZY", "<cmd>", unknown, flags=re.I)
        for arg in v.split()[1:]:
            a = a.replace(arg, "")
        if a.strip() != b.strip():
            return True, v
    return False, "; ".join(shown[:3])


def quest_id(reply):
    data = ok_json(reply)
    if isinstance(data, dict):
        for key in ("quests", "available", "active", "list"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
        else:
            keys = [k for k in data if isinstance(data[k], (dict, str))]
            return keys[0] if keys else None
    if isinstance(data, list) and data:
        e = data[0]
        if isinstance(e, str):
            return e
        if isinstance(e, dict):
            v = next((e[k] for k in ("id", "key", "name")
                      if isinstance(e.get(k), (str, int))), None)
            return str(v) if v is not None else None
    m = re.search(r"\b(quest[\w.:-]*)", reply or "", re.I)
    return m.group(1) if m else None


def quest_count(reply):
    data = ok_json(reply)
    if isinstance(data, dict):
        for key in ("quests", "available", "list", "all"):
            if isinstance(data.get(key), list):
                return len(data[key])
        if data and all(isinstance(v, (dict, str)) for v in data.values()):
            return len(data)
        return None
    if isinstance(data, list):
        return len(data)
    return None


def group_world(ctx):
    rep = ctx.rep
    rep.section("world")
    p = ctx.prepare()
    if p.launch is None and p.map is None:
        rep.skip("world", "no server to test: " + (p.server_why or "?"))
        return
    wm = p.map
    if wm is None:
        ko(rep, "LOOK / MOVE work (map explored)", False, "ex_look",
           got=p.map_why, detail=p.probe_status)
        return
    look = ok_json(wm.first_look)
    keys = ("room", "players", "items", "npcs")
    miss = [k for k in keys if k not in look]
    ko(rep, "LOOK -> OK {\"room\", \"players\", \"items\", \"npcs\"}",
       not miss, "ex_look", got=None if not miss else "missing: "
       + ", ".join(miss), detail=None if not miss else short(wm.first_look,
                                                             200))
    lists = [k for k in ("players", "items", "npcs")
             if k in look and not isinstance(look[k], list)]
    ko(rep, "LOOK: players, items, npcs are lists", not lists, "ex_look",
       got=None if not lists else "not a list: " + ", ".join(lists))
    players, _ = ids_of(look.get("players"))
    if "players" in look and "scout" not in players:
        warn(rep, "LOOK: the players list does not hold yourself",
             "the example lists alice in alice's LOOK: "
             + short(str(look.get("players"))), quote="ex_look")
    if wm.fallback:
        warn(rep, "LOOK shows no \"exits\": directions were tried one by "
             "one", "the GUI needs the exits to show them", quote="ex_look")
    if wm.first_ok_move is not None:
        cmd, r = wm.first_ok_move
        rep.check(f"{cmd} -> {short(r, 60)}", True)
    elif wm.first_move is None:
        ko(rep, "MOVE <exit> -> OK room=<id>", False, "ex_move",
           got="no exit could be tried")
    else:
        cmd, r = wm.first_move
        ko(rep, f"{cmd} -> OK room=<id>", False, "ex_move", got=r)
    n = len(wm.rooms)
    if not wm.complete:
        rep.info(f"exploration stopped after {wm.commands} commands")
    rep.info(f"map: {n} rooms, {sum(len(e) for e in wm.edges.values())} "
             f"exits, from {wm.start}")
    ko(rep, f"at least 8 rooms ({n} reached from the start)", n >= 8,
       "rooms", got=None if n >= 8 else ", ".join(sorted(wm.rooms)))
    adj = wm.undirected()
    core2 = {r: set(v) for r, v in adj.items()}
    changed = True
    while changed:
        changed = False
        for r in list(core2):
            if len(core2[r]) <= 1:
                for o in core2[r]:
                    core2[o].discard(r)
                del core2[r]
                changed = True
    ko(rep, "a loop: a full circuit is possible", bool(core2), "circuit",
       got=None if core2 else "the map is a tree (no loop)")
    branch = [r for r in adj if r not in core2]
    if core2 and not branch:
        warn(rep, "no branch: every room is on a loop", quote="rooms")
    listed = []
    for r, fails in wm.failed.items():
        shown = wm.rooms.get(r, {}).get("exits", [])
        listed += [f"{r} {d}: {short(why, 60)}" for d, why in fails.items()
                   if not wm.fallback and d in shown]
    if listed:
        warn(rep, f"{len(listed)} exit(s) shown by LOOK refused by MOVE",
             "\n".join(listed[:5]) + "\n(a locked door is fine)",
             quote="validate")
    npcs = sorted({x for r in wm.rooms.values() for x in r["npcs"]})
    ok = len(npcs) >= 3
    ko(rep, f"at least 3 NPCs ({len(npcs)} seen)", ok, "npcs",
       got=None if ok else ", ".join(npcs) or "none")
    items = sorted({x for r in wm.rooms.values() for x in r["items"]})
    if len(items) < 2:
        warn(rep, f"{len(items)} item(s) on the floors of the rooms",
             "other items may come from NPCs or quests: "
             + (", ".join(items) or "none"), quote="items_n")
    else:
        rep.check(f"items in the world: {len(items)} on the floors", True)
    if len(items) < 4:
        rep.info("fewer than 4 items on the floors: the others must come "
                 "from NPCs or quests")
    q = wm.quests
    ko(rep, "QUESTS -> OK", q is not None and q.startswith("OK"), "every",
       got=q)
    nq = quest_count(q)
    if nq is not None and nq < 2:
        warn(rep, f"QUESTS lists {nq} quest(s)", "it may list only your "
             "quests: " + short(q), quote="quests")


def group_items(ctx):
    server_group(ctx, "items", "compliance", body_items)


def item_name(ctx, wm, item):
    return wm.names.get(item) or display_name(ctx.prepare().names, item)


def body_items(ctx, srv, wm):
    rep = ctx.rep
    rooms = [r for r in wm.by_distance() if wm.rooms[r]["items"]]
    if not rooms:
        rep.skip("items", "no item on the floor of any room")
        return
    room = rooms[0]
    item = wm.rooms[room]["items"][0]
    a = srv.player("alice")
    b = srv.player("bobby")
    wa, wb = Walker(a, wm), Walker(b, wm)
    if not (wa.goto(room) and wb.goto(room)):
        ko(rep, f"walk to {room}", False, "ex_move", got="MOVE failed",
           detail=a.transcript())
        raise Stop
    _, look = look_of(a)
    here, _ = ids_of((look or {}).get("items"))
    if item not in here:
        rep.skip("items", f"{item} is not in {room} any more")
        return
    r = a.cmd(f"TAKE {item}")
    m = TAKEN_RE.match(r)
    ko(rep, f"TAKE {item} -> OK taken={item}", bool(m) and
       m.group(1) == item, "ex_take", got=r)
    if not r.startswith("OK"):
        raise Stop
    _, look = look_of(a)
    here, _ = ids_of((look or {}).get("items"))
    ko(rep, "LOOK after TAKE: the item left the room", item not in here,
       "take", got=None if item not in here else f"items: {here}")
    _, look = look_of(b)
    here, _ = ids_of((look or {}).get("items"))
    ko(rep, "another player's LOOK: the item left the room",
       item not in here, "take", got=None if item not in here else
       f"items: {here}")
    r = a.cmd("INVENTORY")
    inv = ok_json(r)
    inv_ids, _ = ids_of(inv)
    ok = isinstance(inv, list) and item in inv_ids
    ko(rep, f"INVENTORY -> OK [\"{item}\", ...]", ok, "ex_inv", got=r)
    r = b.cmd(f"TAKE {item}")
    ko(rep, "TAKE by a second player: refused (no duplication)",
       is_error(r), "take", got=r)
    r = a.cmd(f"DROP {item}")
    m = DROPPED_RE.match(r)
    ko(rep, f"DROP {item} -> OK dropped={item}", bool(m) and
       m.group(1) == item, "ex_drop", got=r)
    _, look = look_of(b)
    here, _ = ids_of((look or {}).get("items"))
    ko(rep, "another player's LOOK after DROP: the item is back",
       item in here, "drop", got=None if item in here else f"items: {here}")
    r = a.cmd("INVENTORY")
    inv_ids, _ = ids_of(ok_json(r))
    ko(rep, "INVENTORY after DROP: the item is gone", item not in inv_ids,
       "drop", got=r)
    name = item_name(ctx, wm, item)
    by_name = False
    if not name:
        rep.skip("TAKE <display name>", f"no display name found for {item}"
                 " (LOOK gives ids, the world file does not name it)")
    else:
        r = b.cmd(f"TAKE {name}")
        m = TAKEN_RE.match(r)
        by_name = bool(m) and m.group(1) == item
        ko(rep, f"TAKE {name} (display name) -> OK taken={item}", by_name,
           "byname", got=r)
        if r.startswith("OK"):
            r = b.cmd(f"DROP {name}")
            m = DROPPED_RE.match(r)
            ko(rep, f"DROP {name} (display name) -> OK dropped={item}",
               bool(m) and m.group(1) == item, "byname", got=r)
    multi = [(rm, it, item_name(ctx, wm, it)) for rm in wm.by_distance()
             for it in wm.rooms[rm]["items"]]
    multi = [x for x in multi if x[2] and len(x[2].split()) > 1]
    if not multi:
        rep.info("no item with a multi-word name on the floors: "
                 "multi-word names not tested")
        return
    rm, it, nm = multi[0]
    if it == item and name == nm:
        ko(rep, f"multi-word name \"{nm}\"", by_name, "multiword",
           got=None if by_name else "TAKE by this name failed (above)")
        return
    if not wb.goto(rm):
        return
    r = b.cmd(f"TAKE {nm}")
    m = TAKEN_RE.match(r)
    ko(rep, f"TAKE {nm} (multi-word name) -> OK taken={it}",
       bool(m) and m.group(1) == it, "multiword", got=r)


def neighbour(wm):
    for d, dest in wm.edges.get(wm.start, {}).items():
        if dest != wm.start and wm.path(dest, wm.start) is not None:
            return d, dest
    return None, None


def group_chat(ctx):
    server_group(ctx, "chat", "compliance", body_chat)


def expect_event(rep, conn, want, quote, label):
    got = conn.event(lambda e: e == want)
    if got:
        rep.check(f"{label}: {want}", True)
        return True
    near = conn.seen(lambda e: e.startswith("EVT"))
    ko(rep, f"{label}: {want}", False, quote,
       got="; ".join(near[-3:]) if near else f"no event within "
       f"{EVENT_TIMEOUT:.0f}s")
    return False


def body_chat(ctx, srv, wm):
    rep = ctx.rep
    d, dest = neighbour(wm)
    a = srv.player("alice")
    b = srv.player("bobby")
    c = srv.player("carol")
    r = a.cmd("CHAT GLOBAL Hello everyone")
    if r == "OK":
        rep.check("CHAT GLOBAL Hello everyone -> OK", True)
    elif r.startswith("OK"):
        warn(rep, "CHAT GLOBAL: more than the example", f"got: {r}",
             quote="ex_chat")
    else:
        ko(rep, "CHAT GLOBAL Hello everyone -> OK", False, "ex_chat", got=r)
    want = "EVT GLOBAL CHAT alice Hello everyone"
    for who, conn in (("alice", a), ("bobby", b), ("carol", c)):
        expect_event(rep, conn, want, "ex_chat", f"{who} gets")
    if d is None:
        rep.skip("presence events", "the start room has no exit")
        return
    wc = Walker(c, wm)
    if not wc.goto(dest):
        ko(rep, f"MOVE {d}", False, "ex_move", got="refused",
           detail=c.transcript())
        raise Stop
    for conn in (a, b, c):
        conn.clear()
    r = b.cmd(f"MOVE {d}")
    ok = MOVE_RE.match(r) is not None and MOVE_RE.match(r).group(1) == dest
    ko(rep, f"MOVE {d} -> OK room={dest}", ok, "ex_move", got=r)
    expect_event(rep, a, "EVT ROOM PRESENCE LEAVE bobby", "ex_move",
                 "the old room (alice) gets")
    expect_event(rep, c, "EVT ROOM PRESENCE ENTER bobby", "ex_move",
                 "the new room (carol) gets")
    a.pump(0.1)
    wrong = a.seen(lambda e: e == "EVT ROOM PRESENCE ENTER bobby") + \
        c.seen(lambda e: e == "EVT ROOM PRESENCE LEAVE bobby")
    if wrong:
        warn(rep, "a presence event reached the wrong room",
             "; ".join(wrong), quote="ex_move")
    r = c.cmd("WHO")
    data = ok_json(r)
    room = ids_of(data.get("room"))[0] if isinstance(data, dict) else []
    ok = isinstance(data, dict) and data.get("server") == 3 \
        and "bobby" in room and "alice" not in room
    ko(rep, "WHO -> OK {\"room\": [bobby, carol], \"server\": 3}", ok,
       "ex_who", got=r)
    if ok and "carol" not in room:
        warn(rep, "WHO: the room list does not hold yourself", r,
             quote="ex_who")
    _, look = look_of(a)
    names = ids_of((look or {}).get("players"))[0]
    ko(rep, "alice's LOOK after bobby left: no bobby", "bobby" not in names,
       "ex_look", got=None if "bobby" not in names else str(names))
    _, look = look_of(c)
    names = ids_of((look or {}).get("players"))[0]
    ko(rep, "carol's LOOK: bobby is here", "bobby" in names, "ex_look",
       got=None if "bobby" in names else str(names))
    for conn in (a, b, c):
        conn.clear()
    r = b.cmd("CHAT ROOM whisper-7f3k")
    if not r.startswith("OK"):
        warn(rep, "CHAT ROOM whisper-7f3k: not OK", f"got: {r}",
             quote="every")
        return
    got = c.event(lambda e: "whisper-7f3k" in e)
    if not got:
        warn(rep, "CHAT ROOM: carol (same room) did not get it",
             quote="every")
    elif rep.verbose:
        rep.info("room chat event: " + got)
    a.pump(0.2)
    leak = a.seen(lambda e: "whisper-7f3k" in e)
    if leak:
        warn(rep, "CHAT ROOM reached a player in another room", leak[0],
             quote="every")
    else:
        rep.check("CHAT ROOM stays in the room", True)


def group_combat(ctx):
    server_group(ctx, "combat", "compliance", body_combat)


def body_combat(ctx, srv, wm):
    rep = ctx.rep
    a = srv.player("alice")
    b = srv.player("bobby")
    r = a.cmd("STATUS")
    hp = hp_of(r)
    if not ko(rep, "STATUS -> OK", r.startswith("OK"), "status", got=r):
        raise Stop
    if hp is None:
        warn(rep, "STATUS: no HP value found", f"got: {r}", quote="status")
    else:
        ko(rep, f"STATUS at the start: 100 HP ({hp})", hp == 100, "hp",
           got=r)
    npcs = [(room, n) for room in wm.by_distance()
            for n in wm.rooms[room]["npcs"]]
    if not npcs:
        rep.skip("combat", "no NPC in the world")
        return
    wa, wb = Walker(a, wm), Walker(b, wm)
    talked = None
    for room, npc in npcs[:8]:
        if not wa.goto(room):
            continue
        r = a.cmd(f"TALK {npc}")
        if r.startswith("OK"):
            talked = (npc, r)
            break
    if talked is None:
        warn(rep, "TALK: no NPC answers OK", "tried: " + ", ".join(
            n for _, n in npcs[:8]), quote="talk")
    else:
        npc, r = talked
        data = ok_json(r)
        ok = isinstance(data, dict) and "npc" in data and "dialogue" in data
        ko(rep, f"TALK {npc} -> OK {{\"npc\": ..., \"dialogue\": ...}}", ok,
           "ex_talk", got=r)
    enemy = None
    for room, npc in npcs[:10]:
        if not (wa.goto(room) and wb.goto(room)):
            continue
        b.clear()
        r = a.cmd(f"ATTACK {npc}")
        if r.startswith("OK"):
            enemy = (room, npc, r)
            break
    if enemy is None:
        warn(rep, "ATTACK: no NPC can be attacked", "tried: " + ", ".join(
            n for _, n in npcs[:10]), quote="attack")
        return
    room, npc, r = enemy
    rep.check(f"ATTACK {npc} -> OK", True)
    got = b.event(lambda e: e.startswith("EVT"), 1.5)
    if got:
        rep.check("combat broadcast to the room: " + short(got, 60), True)
    else:
        warn(rep, "ATTACK: no event for another player in the room",
             f"{npc} in {room}", quote="combat_bc")
    if ctx.args.quick:
        core.quick_skip(rep, "fight until someone falls")
        return
    budget = [120]
    defeated = []
    for room, other in [(room, npc)] + [x for x in npcs if x[1] != npc]:
        if budget[0] <= 0 or not wa.goto(room):
            continue
        res = fight(ctx, a, other, budget)
        if res == "won":
            defeated.append(other)
        if res in ("fell", "lost"):
            break
    else:
        rep.info("the player never fell: respawn not tested")
    if defeated:
        rep.check("enemies defeated: " + ", ".join(defeated[:4]), True)


FELL_RE = re.compile(r"respawn|you died|you are dead|you have died|"
                     r"you fall|knocked out|\bdied\b", re.I)


def fight(ctx, a, npc, budget):
    """Attack npc until it or the player falls: "won", "fell" (respawn
    checked), "refused" (not an enemy), "lost" (lost the thread)."""
    rep = ctx.rep
    st = a.cmd("STATUS")
    prev = hp_of(st)
    a.clear()
    n = 0
    while budget[0] > 0:
        budget[0] -= 1
        n += 1
        r = a.cmd(f"ATTACK {npc}")
        if not r.startswith("OK"):
            if n == 1:
                return "refused"
            _, look = look_of(a)
            npcs = ids_of((look or {}).get("npcs"))[0] if look else []
            return "won" if npc not in npcs else "refused"
        st = a.cmd("STATUS")
        hp = hp_of(st)
        said = FELL_RE.search(r) or any(
            FELL_RE.search(e) and ("alice" in e or "you" in e.lower())
            for e in a.seen(lambda e: True))
        back = hp is not None and prev is not None and hp > prev
        if hp == 0 or said or back:
            if hp == 0:
                time.sleep(0.3)
                st = a.cmd("STATUS")
                hp = hp_of(st)
            ok = hp is not None and 0 < hp < 100
            ko(rep, f"0 HP against {npc}: respawned with reduced health",
               ok, "respawn", got=st)
            return "fell"
        if hp is not None:
            prev = hp
    rep.info(f"120 attacks, the player never fell ({npc}): respawn not "
             "tested")
    return "lost"


def group_errors(ctx):
    server_group(ctx, "errors", "malformed", body_errors, want_map=False)


def body_errors(ctx, srv, wm):
    rep = ctx.rep
    c = srv.connect("alice")
    errs = []

    def bad(cmd, label=None):
        r = c.cmd(cmd)
        ok = is_error(r)
        ko(rep, f"{label or cmd}: an error reply", ok, "malformed", got=r)
        if ok:
            errs.append(r)
        return r

    bad("CONNECT", "CONNECT without a name")
    r = c.cmd("CONNECT alice")
    if not r.startswith("OK"):
        ko(rep, "CONNECT alice", False, "ex_hello", got=r)
        raise Stop
    for cmd, label in (("XYZZY", "unknown command XYZZY"),
                       ("MOVE", "MOVE without a direction"),
                       ("MOVE nowhere", None),
                       ("TAKE", "TAKE without an item"),
                       ("TAKE no_such_item_42", None),
                       ("DROP no_such_item_42", "DROP an item you do not "
                                                "have"),
                       ("TALK no_such_npc_42", None),
                       ("ATTACK no_such_npc_42", None),
                       ("CHAT", "CHAT without a text")):
        bad(cmd, label)
    r = c.cmd("LOOK")
    ko(rep, "LOOK after the errors: the connection still works",
       r.startswith("OK"), "malformed", got=r)
    firsts = sorted({e.split()[0] for e in errs if e.split()})
    if len(firsts) > 1:
        warn(rep, "error replies start with different words: "
             + ", ".join(firsts), quote="compliance")
    nocode = [e for e in errs if not re.search(r"\b\d{3}\b|\b[A-Z]+_[A-Z_]+"
                                               r"\b|\bE\d+\b", e)]
    if nocode:
        warn(rep, f"{len(nocode)} error reply(ies) with no error code",
             "e.g. " + nocode[0], quote="compliance")
    elif errs and rep.verbose:
        rep.info("error reply: " + errs[0])
    server_alive(rep, srv, "the malformed commands", "malformed")


def group_framing(ctx):
    server_group(ctx, "framing", "framing", body_framing, want_map=False)


def body_framing(ctx, srv, wm):
    rep = ctx.rep
    a = srv.player("alice")
    b = srv.player("bobby")
    a.log.append("> WH ... O\\n (two packets)")
    a.send("WH")
    time.sleep(0.25)
    a.send("O\n")
    r = a.reply(sent="WH|O")
    ko(rep, "a line split in two packets (WH + O\\n): one reply",
       r.startswith("OK"), "framing", got=r)
    a.log.append("> LOOK\\nWHO\\nSTATUS\\n (one packet)")
    a.send("LOOK\nWHO\nSTATUS\n")
    rs = [a.reply(sent="LOOK|WHO|STATUS") for _ in range(3)]
    d0, d1 = ok_json(rs[0]), ok_json(rs[1])
    ok = isinstance(d0, dict) and "room" in d0 and isinstance(d1, dict) \
        and "server" in d1 and rs[2].startswith("OK")
    ko(rep, "3 lines in one packet: 3 replies in order", ok, "framing",
       got=" | ".join(short(x, 40) for x in rs))
    a.log.append("> INVENTORY\\n (one byte at a time)")
    for ch in b"INVENTORY\n":
        a.send(bytes([ch]))
        time.sleep(0.01)
    r = a.reply(sent="INVENTORY (bytes)")
    ko(rep, "a line sent one byte at a time: one reply", r.startswith("OK"),
       "framing", got=r)
    text = "Grüße ✓ 日本語"
    b.clear()
    r = a.cmd("CHAT GLOBAL " + text)
    want = ("EVT GLOBAL CHAT alice " + text).encode()
    if r.startswith("OK"):
        got = None
        end = time.monotonic() + EVENT_TIMEOUT
        while time.monotonic() < end:
            line = b.raw_line(end - time.monotonic())
            if line is None:
                break
            if line.startswith(b"EVT GLOBAL CHAT alice"):
                got = line
                break
        ko(rep, "UTF-8 chat comes back byte for byte", got == want,
           "framing", expected=core.crepr(want), got=core.crepr(got))
    else:
        ko(rep, "CHAT GLOBAL with UTF-8 text -> OK", False, "framing",
           got=r)
    c = srv.player("carol")
    c.log.append("> CHAT GLOBAL \\xff\\xfe (invalid UTF-8)")
    c.send(b"CHAT GLOBAL \xff\xfe\n")
    c.pump(0.4)
    server_alive(rep, srv, "invalid UTF-8", "framing")
    d = srv.player("david")
    d.log.append("> LO\\0OK (a NUL byte)")
    d.send(b"LO\x00OK\n")
    d.pump(0.3)
    server_alive(rep, srv, "a NUL byte in a line", "framing")
    e = srv.player("ellen")
    e.send(b"CHAT GLOBAL " + b"x" * 200000 + b"\n")
    e.pump(0.5)
    server_alive(rep, srv, "a 200 KB line", "framing")
    r = a.cmd("LOOK")
    ko(rep, "other players still served after a 200 KB line",
       r.startswith("OK"), "framing", got=r)
    e.send(b"\n")
    e.pump(0.2)
    if not e.closed:
        r = e.try_cmd("WHO")
        if r is None:
            rep.info("200 KB line: that connection no longer answers")
    f = srv.connect("frank")
    f.send(b"\n\n")
    f.pump(0.2)
    r = f.try_cmd("CONNECT frank")
    if r is None or not r.startswith("OK"):
        warn(rep, "empty lines before CONNECT break the session",
             f"CONNECT frank -> {r}", quote="framing")
    crlf = [x.name for x in srv.conns if x.crlf]
    if crlf:
        warn(rep, "the server ends its lines with \\r\\n", quote="framing")
    else:
        rep.check("server lines end with \\n", True)


def group_disconnect(ctx):
    server_group(ctx, "disconnect", "disconnect", body_disconnect,
                 want_map=False)


def body_disconnect(ctx, srv, wm):
    rep = ctx.rep
    a = srv.player("alice")
    b = srv.player("bobby")
    c = srv.player("carol")
    a.clear()
    b.close(reset=True)
    got = a.event(lambda e: e.startswith("EVT") and "bobby" in e and
                  re.search(r"LEAVE|LEFT|DISCONNECT|QUIT|EXIT", e, re.I))
    ko(rep, "bobby drops the connection: alice gets a leave event",
       bool(got), "disconnect", got=got or "; ".join(
           a.seen(lambda e: e.startswith("EVT"))[-3:]) or "no event")
    if got and got != "EVT ROOM PRESENCE LEAVE bobby":
        rep.info("leave event on a disconnect: " + got)
    r = a.cmd("WHO")
    data = ok_json(r)
    room = ids_of(data.get("room"))[0] if isinstance(data, dict) else []
    ok = isinstance(data, dict) and "bobby" not in room and \
        data.get("server") == 2
    ko(rep, "WHO right after the leave event: bobby gone, server 2", ok,
       "disconnect", got=r)
    try:
        n = srv.player("bobby")
        rep.check("CONNECT bobby again: the name is free", True)
        n.close()
    except Lost as exc:
        ko(rep, "CONNECT bobby again: the name is free", False,
           "disconnect", got=exc.why)
    x = srv.player("david")
    x.send("CHAT GLOBAL half a li")
    x.close()
    time.sleep(0.2)
    server_alive(rep, srv, "a client left in the middle of a line",
                 "disconnect")
    y = srv.player("ellen")
    try:
        y.sock.shutdown(socket.SHUT_WR)
    except OSError:
        pass
    time.sleep(0.2)
    y.close()
    server_alive(rep, srv, "a half-closed connection", "disconnect")
    try:
        midsend(rep, srv, a, c)
    except Lost as exc:
        report_lost(rep, srv, exc, "midsend")
        raise Stop
    c.clear()
    a.clear()
    r = c.cmd("QUIT")
    closed = c.wait_closed(2.0)
    got = a.event(lambda e: e.startswith("EVT") and "carol" in e and
                  re.search(r"LEAVE|LEFT|DISCONNECT|QUIT|EXIT", e, re.I))
    ko(rep, "QUIT: the others get a leave event", bool(got), "disconnect",
       got=got or "no event")
    if not closed:
        warn(rep, "QUIT: the connection is still open after 2s",
             f"reply: {r}", quote="disconnect")
    r = a.cmd("WHO")
    data = ok_json(r)
    ok = isinstance(data, dict) and data.get("server") == 1
    ko(rep, "WHO at the end: server 1 (only alice)", ok, "disconnect",
       got=r)


def midsend(rep, srv, a, c):
    """frank stops reading (small buffer) while alice's broadcasts pile up
    for him, then resets the connection in the middle of them. A server
    blocked writing to frank gets an error, then SIGPIPE on the next write
    when it does not ignore it. carol must get every message."""
    frank = srv.connect("frank", rcvbuf=4096)
    r = frank.cmd("CONNECT frank")
    if not r.startswith("OK"):
        raise Lost(frank, "CONNECT frank", "refused: " + short(r))
    c.clear()
    a.clear()
    total, reset_at, sent = 240, 160, 0
    a.log.append(f"> CHAT GLOBAL mid### ... x{total} (1 KB each)")
    for i in range(total):
        if i == reset_at:
            frank.close(reset=True)
        line = f"CHAT GLOBAL mid{i:03d} " + "z" * 990 + "\n"
        if not a.send(line):
            break
        sent += 1
        if i % 20 == 19:
            for conn in (a, c):
                while conn._fill(0):
                    pass
            time.sleep(0.01)
    if frank.sock is not None and not frank.closed:
        frank.close(reset=True)
    for _ in range(sent):
        a.reply(timeout=5, sent=f"CHAT GLOBAL mid### (x{total})")
    got = 0
    end = time.monotonic() + 5
    while got < sent and time.monotonic() < end:
        e = c.event(lambda e: e.startswith("EVT GLOBAL CHAT alice mid"),
                    end - time.monotonic())
        if e is None:
            break
        got += 1
    server_alive(rep, srv, "a client reset in the middle of broadcasts it "
                 "did not read", "midsend")
    ok = got == sent == total
    ko(rep, f"a client reset mid-broadcast: carol still gets all {total} "
       "messages", ok, "midsend", got=None if ok else
       f"{got}/{total}" + ("" if sent == total else
                           f" (alice could send {sent} only)"))


def group_players(ctx):
    rep = ctx.rep
    if ctx.args.quick:
        rep.section("players")
        core.quick_skip(rep, "25 players")
        return
    server_group(ctx, "players", "multi", body_players, want_map=False)


def body_players(ctx, srv, wm):
    rep = ctx.rep
    n = 25
    names = ["player" + chr(97 + i // 26) + chr(97 + i % 26)
             for i in range(n)]
    conns, errors = [None] * n, []

    def join(i):
        try:
            c = srv.connect(names[i])
            r = c.cmd(f"CONNECT {names[i]}", 5)
            if r.startswith("OK"):
                conns[i] = c
            else:
                errors.append(f"{names[i]}: {r}")
        except Lost as exc:
            errors.append(f"{names[i]}: {exc.why}")

    with futures.ThreadPoolExecutor(n) as pool:
        list(pool.map(join, range(n)))
    joined = [c for c in conns if c is not None]
    if errors and all(FLOOD_RE.search(e) for e in errors):
        warn(rep, f"{len(errors)} player(s) refused as too many / too "
             "fast", errors[0], quote="log_abuse")
    else:
        ko(rep, f"{n} players connect at the same time", not errors,
           "multi", got=None if not errors else f"{len(errors)} refused: "
           + errors[0])
    if not joined:
        raise Stop
    r = joined[0].cmd("WHO")
    data = ok_json(r)
    ok = isinstance(data, dict) and data.get("server") == len(joined)
    ko(rep, f"WHO: server {len(joined)}", ok, "ex_who", got=r)
    for c in joined:
        c.clear()
    joined[0].cmd("CHAT GLOBAL roll call")
    want = f"EVT GLOBAL CHAT {joined[0].name} roll call"
    missing = [c.name for c in joined if not c.event(lambda e: e == want,
                                                     3.0)]
    ko(rep, f"one CHAT GLOBAL reaches the {len(joined)} players",
       not missing, "ex_chat", got=None if not missing else
       f"missing for {len(missing)}: " + ", ".join(missing[:5]))
    gone = joined[len(joined) // 2:]
    for i, c in enumerate(gone):
        c.close(reset=i % 2 == 0)
    left = joined[:len(joined) // 2]
    deadline = time.monotonic() + 3
    r = None
    while time.monotonic() < deadline:
        r = left[0].cmd("WHO")
        data = ok_json(r)
        if isinstance(data, dict) and data.get("server") == len(left):
            break
        time.sleep(0.2)
    data = ok_json(r)
    ok = isinstance(data, dict) and data.get("server") == len(left)
    ko(rep, f"{len(gone)} players drop: WHO server {len(left)}", ok,
       "disconnect", got=r)
    replies = []

    def look(c):
        replies.append(c.try_cmd("LOOK"))

    with futures.ThreadPoolExecutor(len(left)) as pool:
        list(pool.map(look, left))
    bad = [x for x in replies if x is None or not x.startswith("OK")]
    ko(rep, f"{len(left)} LOOK at the same time: {len(left)} replies",
       not bad, "multi", got=None if not bad else f"{len(bad)} without "
       "an OK reply")


def group_validation(ctx):
    rep = ctx.rep
    rep.section("validation")
    p = need_server(ctx, "validation", want_map=False)
    if p is None:
        return
    try:
        words = shlex.split(p.launch.script.replace(PORT_MARK, "1"))
    except ValueError:
        words = p.launch.script.split()
    named = [w for w in words if w.endswith((".json", ".yaml", ".yml"))
             and os.path.isfile(os.path.join(ctx.ws.dir, w))]
    targets = [rel(os.path.join(ctx.ws.dir, w), ctx.ws.dir) for w in named]
    if not targets:
        targets = [rel(f, ctx.src.dir) for f in p.world_files]
    if not targets:
        rep.skip("validation", "no world file found")
        return
    cases = [("broken exit", patch_exit, "validate"),
             ("truncated file", truncate, "loads")]
    for label, patch, quote in cases:
        with core.Workspace(ctx.project, prefix="42next-tap-val-",
                            source=ctx.ws) as ws:
            changes = []
            for t in targets:
                what = patch(ws.path(t))
                if what:
                    changes.append(f"{t}: {what}")
            if not changes:
                rep.skip(label, "the world file could not be changed")
                continue
            check_refused(ctx, ws, label, changes, quote)


def truncate(path):
    text = read_text(path)
    if not text or len(text) < 40:
        return None
    cut = text[:len(text) // 2]
    if path.endswith(".json"):
        cut += "\n{{{ not json"
    else:
        cut += "\n  - [unclosed: {\n\tbad"
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(cut)
    return "cut in the middle"


def check_refused(ctx, ws, label, changes, quote):
    rep = ctx.rep
    srv = Server(ctx, cwd=ws.dir)
    try:
        started = srv.start(timeout=max(4.0, srv.launch.timeout))
        where = "\n".join(changes) + "\n" + srv.detail(4)
        if started:
            ko(rep, f"{label}: the server refuses to start", False, quote,
               got=f"it listens on port {srv.port}", detail=where)
            return
        if srv.proc is not None and srv.proc.alive():
            warn(rep, f"{label}: the server neither listens nor stops",
                 where, quote=quote)
            return
        if srv.proc is not None and srv.proc.crashed():
            ko(rep, f"{label}: refused without a crash", False, quote,
               got=srv.proc.status(), detail=where)
            return
        out = srv.output()
        if not ERRORISH.search(out):
            warn(rep, f"{label}: refused without an error message",
                 where, quote=quote)
        else:
            rep.check(f"{label}: refused ({srv.proc.status()}): "
                      + short(tail(out, 1), 70), True)
    finally:
        srv.stop()


def group_logging(ctx):
    rep = ctx.rep
    rep.section("logging")
    p = need_server(ctx, "logging", want_map=False)
    if p is None:
        return
    with core.Workspace(ctx.project, prefix="42next-tap-log-",
                        source=ctx.ws) as ws:
        ours = set(rel(f, ctx.src.dir) for f in walk_all(ctx.src.dir))
        for f in walk_all(ws.dir):
            name = rel(f, ws.dir)
            if name not in ours and re.search(r"\.(log|jsonl)$|(^|/)logs?/",
                                              name):
                os.remove(f)    # written by the servers of other groups
        before = {}
        for f in walk_all(ws.dir):
            try:
                before[f] = os.stat(f).st_mtime_ns
            except OSError:
                pass
        srv = Server(ctx, cwd=ws.dir)
        info = {}
        try:
            if not srv.start():
                ko(rep, "the server starts", False, "every", got=srv.why,
                   detail=srv.detail())
                return
            try:
                log_session(srv, p.map, info)
            except Lost as exc:
                report_lost(rep, srv, exc, "log_conn")
                return
            time.sleep(0.3)
        finally:
            srv.stop(gentle=True)
        texts = [("server output", srv.output())]
        for f in walk_all(ws.dir):
            try:
                st = os.stat(f)
            except OSError:
                continue
            if before.get(f) == st.st_mtime_ns or st.st_size > 8 << 20:
                continue
            name = rel(f, ws.dir)
            if re.search(r"\.(log|jsonl?|txt|out)$|(^|/)logs?/", name) or \
                    "log" in name.lower():
                texts.append((name, read_text(f) or ""))
    check_logs(ctx, texts, info)


def log_session(srv, wm, info):
    a = srv.player("alice")
    a.cmd("CHAT GLOBAL zebra-9q4w")
    info["error"] = a.cmd("XYZZY")
    if wm is not None:
        d, _ = neighbour(wm)
        if d:
            a.cmd(f"MOVE {d}")
            info["move"] = d
            room = wm.edges[wm.start][d]
            it = (wm.rooms.get(room) or {}).get("items")
            if it:
                r = a.cmd(f"TAKE {it[0]}")
                if r.startswith("OK"):
                    info["item"] = it[0]
    b = srv.player("bobby")
    b.close()
    flood = srv.player("carol")
    flood.send("WHO\n" * 120)
    flood.pump(0.5)
    for _ in range(15):
        try:
            with socket.create_connection(("127.0.0.1", srv.port), 1):
                pass
        except OSError:
            break
    a.cmd("LOOK")
    a.close()


def check_logs(ctx, texts, info):
    rep = ctx.rep
    text = "\n".join(t for _, t in texts)
    lines = [ln for ln in text.splitlines() if ln.strip()]
    where = ", ".join(n for n, t in texts if t.strip()) or "nothing"
    if not ko(rep, "the server logs something", bool(lines), "log_conn",
              got=None if lines else "no output, no new log file"):
        return
    rep.info(f"logs read from: {where} ({len(lines)} lines)")
    ko(rep, "connections logged with the IP (127.0.0.1)",
       "127.0.0.1" in text, "log_conn", got=None if "127.0.0.1" in text
       else "last lines:", detail=None if "127.0.0.1" in text
       else tail(text, 3))
    disc = re.search(r"disconnect|closed|left|quit|leave|hang ?up|gone|"
                     r"logout|logged out|bye", text, re.I)
    ko(rep, "disconnections logged", bool(disc), "log_conn")
    ok = bool(TIME_RE.search(text))
    ko(rep, "timestamps", ok, "log_time", got=None if ok else
       "none found, last lines:", detail=None if ok else tail(text, 2))
    if ok and not PRECISE_RE.search(text):
        warn(rep, "timestamps without sub-second precision", quote="log_time")
    lines_cmd = [ln for ln in lines if "zebra-9q4w" in ln]
    ko(rep, "commands logged with their parameters (CHAT GLOBAL "
       "zebra-9q4w)", bool(lines_cmd), "log_cmd")
    if lines_cmd and not any("alice" in ln for ln in lines_cmd):
        warn(rep, "the logged command does not name the player",
             short(lines_cmd[0], 150), quote="log_cmd")
    err = info.get("error") or ""
    code = re.search(r"\b\d{3}\b|\b[A-Z]+_[A-Z_]+\b", err)
    mark = code.group(0) if code else err
    if mark and mark not in text:
        warn(rep, "the error reply is not in the logs", f"reply: {err}",
             quote="log_resp")
    ok = bool(re.search(r"\bINFO\b", text, re.I))
    ko(rep, "log levels: INFO", ok, "log_levels")
    if not re.search(r"\bWARN(ING)?\b|\bERROR\b", text, re.I):
        warn(rep, "no WARN / ERROR level after errors, a flood and 15 quick "
             "connections", quote="log_levels")
    structured = sum(1 for ln in lines if is_structured(ln))
    if structured * 10 < len(lines) * 6:
        warn(rep, f"structured lines: {structured}/{len(lines)}",
             "JSON or key=value lines are easy to parse: "
             + short(lines[0], 120), quote="log_struct")
    else:
        rep.check(f"structured logs ({structured}/{len(lines)} lines)",
                  True)
    item = info.get("item")
    if item and len(re.findall(re.escape(item), text)) < 1:
        warn(rep, f"TAKE {item}: the item movement is not logged",
             quote="log_world")
    if not FLOOD_RE.search(text):
        warn(rep, "120 commands in one packet and 15 quick connections: "
             "nothing logged as abuse", quote="log_abuse")


def is_structured(line):
    s = line.strip()
    i = s.find("{")
    if i >= 0:
        try:
            if isinstance(json.loads(s[i:]), dict):
                return True
        except ValueError:
            pass
    return len(re.findall(r"\b\w+=(\"[^\"]*\"|\S+)", s)) >= 2


# --------------------------------------------------------------------------
# the CLI client, with a server of the tester
# --------------------------------------------------------------------------

class FakeServer:
    """A server of the tester: greets, answers, records, pushes events."""

    def __init__(self, port):
        self.socks = []
        self.port = port
        for fam, host in ((socket.AF_INET, "127.0.0.1"),
                          (socket.AF_INET6, "::1")):
            s = socket.socket(fam)
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind((host, port))
                s.listen(4)
                self.socks.append(s)
            except OSError:
                s.close()
                if fam == socket.AF_INET:
                    raise
        self.conn = None
        self.lines = []
        self.partial = b""
        self.lock = threading.Lock()
        self.connected = threading.Event()
        self.done = threading.Event()
        self.name = "tester"
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        while not self.done.is_set():
            watch = list(self.socks) + ([self.conn] if self.conn else [])
            try:
                ready, _, _ = select.select(watch, [], [], 0.1)
            except (OSError, ValueError):
                return
            for s in ready:
                if s in self.socks:
                    try:
                        conn, _ = s.accept()
                    except OSError:
                        continue
                    if self.conn is None:
                        self.conn = conn
                        self._send("OK hello proto=1")
                        self.connected.set()
                    else:
                        conn.close()
                    continue
                try:
                    data = s.recv(65536)
                except OSError:
                    data = b""
                if not data:
                    self.conn.close()
                    self.conn = None
                    continue
                with self.lock:
                    self.partial += data
                    while b"\n" in self.partial:
                        raw, _, self.partial = self.partial.partition(b"\n")
                        self.lines.append(raw)
                        self._answer(raw.rstrip(b"\r").decode("utf-8",
                                                              "replace"))

    def _send(self, line):
        try:
            self.conn.sendall(line.encode() + b"\n")
        except (OSError, AttributeError):
            pass

    def _answer(self, line):
        words = line.split()
        verb = words[0].upper() if words else ""
        if verb == "CONNECT":
            self.name = words[1] if len(words) > 1 else "tester"
            self._send("OK connected")
        elif verb == "LOOK":
            self._send('OK {"room": {"id": "loc.hall", "name": "Great Hall",'
                       ' "description": "A hall.", "exits": {"north": '
                       '"loc.yard"}}, "players": ["' + self.name + '"], '
                       '"items": ["item.lamp"], "npcs": ["npc.owl"]}')
        elif verb == "WHO":
            self._send('OK {"room": ["' + self.name + '", "zorglub"], '
                       '"server": 7}')
        elif verb == "INVENTORY":
            self._send("OK []")
        elif verb == "STATUS":
            self._send('OK {"hp": 100, "max_hp": 100}')
        elif verb in ("QUESTS",):
            self._send("OK []")
        elif verb == "MOVE":
            self._send("OK room=loc.yard")
        elif verb == "QUIT":
            self._send("OK bye")
        elif verb:
            self._send("OK")

    def push(self, line):
        self._send(line)

    def received(self):
        with self.lock:
            return list(self.lines), self.partial

    def drop_client(self):
        if self.conn is not None:
            try:
                self.conn.close()
            except OSError:
                pass

    def close(self):
        self.done.set()
        self.thread.join(1)
        for s in self.socks:
            s.close()
        if self.conn is not None:
            self.conn.close()


def group_client(ctx):
    rep = ctx.rep
    rep.section("client")
    p = ctx.prepare()
    if p.tool is None:
        rep.skip("client", p.server_why or "no building tool")
        return
    if p.build_ok is False:
        rep.skip("client", f"{tool_run(p.tool, p.rule)} failed")
        return
    launch = find_launch(ctx.ws.dir, "run-client", hosts=True, tool=p.tool)
    if launch.script is None:
        rep.skip("client", "no client to run: " + (launch.why or "?"))
        return
    if launch.mode == "probe":
        fixed = p.launch.fixed if p.launch else None
        if fixed is None:
            text = p.tool.text or ""
            vals = [make_vars(text)[v] for v in port_vars(text)]
            fixed = next((int(v) for v in vals if v.isdigit() and
                          1024 <= int(v) <= 65535), None)
        if fixed is None:
            rep.skip("client", f"{p.tool.shown('run-client')} shows no "
                     "port and the server's port is unknown")
            return
        launch.fixed = fixed
    words = re.findall(r"(?<![\w.])(\d{1,3}(?:\.\d{1,3}){3})(?![\w.])",
                       launch.script)
    away = [w for w in words if not w.startswith("127.") and w != "0.0.0.0"]
    if away:
        rep.skip("client", f"the client connects to {away[0]}: 42next only "
                 "uses localhost")
        return
    if launch.fixed is not None:
        with ctx.port_lock:
            run_client(ctx, launch, launch.fixed)
    else:
        run_client(ctx, launch, None)


def run_client(ctx, launch, port):
    rep = ctx.rep
    try:
        fake = FakeServer(port or 0) if port else None
        if fake is None:
            for _ in range(5):
                try:
                    fake = FakeServer(free_port())
                    break
                except OSError:
                    continue
    except OSError as exc:
        rep.skip("client", f"port {port} is busy: {exc}")
        return
    if fake is None:
        rep.skip("client", "no free port")
        return
    script = launch.script.replace(PORT_MARK, str(fake.port))
    env = child_env()
    env["PORT"] = str(fake.port)
    shown = launch.shown()
    with ctx.slots:
        proc = Proc(["sh", "-c", script], ctx.ws.dir, env)
    try:
        if proc.error:
            ko(rep, "the client starts", False, "cli_rt", got=proc.error)
            return
        client_checks(ctx, proc, fake, shown, launch.timeout)
    finally:
        proc.stop()
        fake.close()


def client_checks(ctx, proc, fake, shown, timeout):
    rep = ctx.rep
    where = f"client: {shown} (a server of 42next on port {fake.port})"
    limit = max(timeout / 2, 3.0)
    if not fake.connected.wait(min(2.0, limit)):
        proc.write(b"tester\n")
        fake.connected.wait(limit)
    if not fake.connected.is_set():
        ko(rep, "the client connects to the server", False, "cli_rt",
           got=f"no connection ({proc.status()})",
           detail=f"output:\n{tail(proc.output(), 5)}\n{where}")
        return
    rep.check("the client connects to the server", True)

    def got_line(pred, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            lines, _ = fake.received()
            for ln in lines:
                if pred(ln.decode("utf-8", "replace")):
                    return True
            time.sleep(0.05)
        return False

    def connected():
        return got_line(lambda s: s.upper().startswith("CONNECT"), 0.01)

    # the client sends CONNECT by itself, or asks a name, or the user
    # types the command (a client that sends what is typed)
    if not got_line(lambda s: s.upper().startswith("CONNECT"), 1.0):
        proc.write(b"tester\n")
        if not got_line(lambda s: s.upper().startswith("CONNECT"), 0.7):
            proc.write(b"CONNECT tester\n")
            got_line(lambda s: s.upper().startswith("CONNECT"), 1.0)
    if not connected():
        lines, _ = fake.received()
        warn(rep, "the client sent no CONNECT",
             "received: " + (", ".join(short(x.decode("utf-8", "replace"),
                                             40) for x in lines[:4])
                             or "nothing") + "\n" + where, quote="ex_hello")
    time.sleep(0.3)
    fake.push("EVT GLOBAL CHAT zorglub marker-ab12")
    ok = wait_output(proc, "marker-ab12", 3.0)
    ko(rep, "an event shows up while the client waits for input", ok,
       "cli_wait", got=None if ok else "not shown within 3s",
       detail=None if ok else f"output:\n{tail(proc.output(), 5)}\n{where}")
    before = len(fake.received()[0])
    proc.write(b"WHO\n")
    sent = False
    end = time.monotonic() + 2.0
    while time.monotonic() < end:
        if len(fake.received()[0]) > before:
            sent = True
            break
        time.sleep(0.05)
    if not sent:
        proc.write(b"who\n")
        end = time.monotonic() + 2.0
        while time.monotonic() < end:
            if len(fake.received()[0]) > before:
                sent = True
                break
            time.sleep(0.05)
    lines, partial = fake.received()
    new = [x.decode("utf-8", "replace") for x in lines[before:]]
    ko(rep, "typing WHO sends a line to the server", sent, "cli_cmd",
       got=None if sent else ("bytes without \\n: " + core.crepr(partial)
                              if partial else "nothing"),
       detail=None if sent else where)
    if sent:
        if not any(x.rstrip("\r") == "WHO" for x in new):
            warn(rep, "WHO typed: the server got " + ", ".join(
                core.crepr(x) for x in new[:3]), quote="cli_cmd")
        if any(x.endswith("\r") for x in new):
            warn(rep, "the client ends its lines with \\r\\n",
                 quote="framing")
        ok = wait_output(proc, "zorglub", 2.0)
        ko(rep, "the reply to WHO is shown", ok, "cli_rt",
           got=None if ok else "\"zorglub\" not shown",
           detail=None if ok else f"output:\n{tail(proc.output(), 5)}")
    for i in range(3):
        fake.push(f"EVT ROOM PRESENCE ENTER mark{i}xq")
    ok = all(wait_output(proc, f"mark{i}xq", 2.0) for i in range(3))
    ko(rep, "3 events in a row are all shown", ok, "cli_rt",
       got=None if ok else "missing", detail=None if ok else
       f"output:\n{tail(proc.output(), 5)}")
    fake.drop_client()
    end = time.monotonic() + 2.0
    while proc.alive() and time.monotonic() < end:
        time.sleep(0.05)
    if proc.crashed():
        warn(rep, f"the server closes the connection: the client "
             f"{proc.status()}", tail(proc.output(), 3), quote="cli_rt")
    elif rep.verbose:
        rep.info("server gone: the client " + ("ends (" + proc.status()
                                               + ")" if not proc.alive()
                                               else "keeps running"))


def wait_output(proc, text, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if text in proc.output():
            return True
        time.sleep(0.05)
    return text in proc.output()


# --------------------------------------------------------------------------
# the GUI client: read in the sources (it needs a display)
# --------------------------------------------------------------------------

def group_gui(ctx):
    rep = ctx.rep
    rep.section("gui")
    top = ctx.src.dir
    files = walk_files(top)
    gui_libs, tui_libs, gui_files = set(), set(), []
    web = [f for f in files if f.endswith((".html", ".htm"))]
    for f in files:
        name = os.path.basename(f)
        ext = os.path.splitext(f)[1].lower()
        text = None
        if ext in LANGS or name in ("Cargo.toml", "go.mod", "build.zig",
                                    "build.zig.zon", "CMakeLists.txt",
                                    "Makefile", "makefile"):
            text = read_text(f, 1 << 20) or ""
        if text is None:
            continue
        found = set()
        if ext in (".c", ".h", ".cpp", ".cc", ".cxx", ".hpp", ".hh"):
            found |= {m.group(1).rstrip("/") for m in GUI_C.finditer(text)}
            tui_libs |= {m.group(1) for m in TUI_C.finditer(text)}
        elif name == "Cargo.toml":
            for lib in GUI_RS:
                if re.search(rf"^\s*{re.escape(lib)}\s*=", text, re.M):
                    found.add(lib)
            for lib in TUI_RS:
                if re.search(rf"^\s*{re.escape(lib)}\s*=", text, re.M):
                    tui_libs.add(lib)
        elif ext == ".go":
            found |= {m.group(1) for m in GUI_GO.finditer(text)}
            tui_libs |= {m.group(1) for m in TUI_GO.finditer(text)}
        elif name in ("build.zig", "build.zig.zon"):
            found |= {m.group(1) for m in GUI_ZIG.finditer(text)}
        elif name in ("Makefile", "makefile", "CMakeLists.txt"):
            found |= set(re.findall(r"\b(gtk\+?-?[34]\.0|gtk4|Qt[56]?|"
                                    r"sdl2|raylib|glfw3?)\b", text, re.I))
            tui_libs |= set(re.findall(r"-l(n?cursesw?)\b", text))
        if found:
            gui_libs |= found
            if ext in LANGS:
                gui_files.append(f)
        elif ext in LANGS and re.search(r"(^|/)[^/]*gui[^/]*(/|$)",
                                        rel(f, top), re.I):
            gui_files.append(f)
    if web:
        gui_libs.add("web page (" + rel(web[0], top) + ")")
    if gui_libs:
        rep.check("graphical toolkit: " + ", ".join(sorted(gui_libs)[:4]),
                  True)
    elif tui_libs:
        ko(rep, "a GUI client with a graphical toolkit", False, "gui_curses",
           got="only a text interface: " + ", ".join(sorted(tui_libs)))
    else:
        warn(rep, "no graphical toolkit found in the sources",
             "looked for GTK, Qt, SDL, raylib, GLFW, ImGui, FLTK, wx, X11, "
             "egui, iced, fyne, gio, a web page...", quote="gui")
    texts = [read_text(f, 1 << 20) or "" for f in gui_files]
    for f in web:
        texts.append(read_text(f, 1 << 20) or "")
        for js in files:
            if js.endswith((".js", ".ts")):
                texts.append(read_text(js, 1 << 20) or "")
    blob = "\n".join(texts)
    if blob.strip():
        miss = [a for a in ACTIONS
                if not re.search(rf"\b{a}\b", blob, re.I)]
        if miss:
            warn(rep, "GUI sources: no trace of " + ", ".join(miss),
                 "read in " + ", ".join(rel(f, top) for f in gui_files[:4]),
                 quote="gui_buttons")
        else:
            rep.check("GUI sources name every action (LOOK ... QUIT)", True)
    tool = find_tool(top)
    known = tool and ("run-client-gui" in tool.targets() or
                      "run-client-gui" in tool.guess)
    rep.skip("the GUI client is not run", "it needs a display: check it "
             "with " + (tool.shown("run-client-gui") if known else "the "
                        "group's command"))


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

ORDER = [("files", group_files), ("makefile", group_makefile),
         ("lint", group_lint), ("readme", group_readme),
         ("repo", group_repo), ("commands", group_commands),
         ("world", group_world), ("items", group_items),
         ("chat", group_chat), ("combat", group_combat),
         ("errors", group_errors), ("framing", group_framing),
         ("disconnect", group_disconnect), ("players", group_players),
         ("validation", group_validation), ("logging", group_logging),
         ("client", group_client), ("gui", group_gui)]


def main():
    args = core.parse_args("The Answer Protocol tester", GROUPS)
    if not os.path.isdir(args.project):
        print(core.red(f"project directory not found: {args.project}"))
        return 2
    core.header("The Answer Protocol", args.project, subject="1.4",
                note="built and run in a temporary copy; the server is "
                     "started on 127.0.0.1 with ports of the system",
                verbose=args.verbose)
    rep = core.Report(verbose=args.verbose)
    with core.Workspace(args.project, keep=args.keep,
                        prefix="42next-tap-") as ws, \
            core.Workspace(args.project, prefix="42next-tap-src-",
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
        fn(sub)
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
        kill_all()
        print("\nstopped (ctrl-c)")
        sys.exit(130)
