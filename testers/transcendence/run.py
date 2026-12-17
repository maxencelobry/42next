#!/usr/bin/env python3
"""42next - ft_transcendence tester (subject v1.3).

    python3 -B run.py --project DIR [--only g1,g2] [--list] [--quick]
                      [--verbose] [--keep] [--no-color]

The project is only read: nothing is built, no image is pulled, no
container is started, stopped or built. The checks are static (the files
of the repository, its git history, its README) plus a "live" group that
only looks at a stack already running on this machine (docker ps, then
127.0.0.1 only). --quick: no live group.

What the subject leaves open, and how it is read here (every reasonable
reading is accepted, or it is a WARN):
- Frontend, backend, database: found from the manifests (package.json,
  requirements.txt...), the compose images and the source files. KO only
  when there is no sign of one of them at all.
- "run with a single command": a compose file (docker compose up), or a
  Makefile whose default rule starts the containers. A compose file away
  from the root that no Makefile / script uses is a WARN (-f needed).
- HTTPS: KO when nothing in the repository can serve HTTPS (no nginx
  ssl_certificate, no https server, no Caddy, no Traefik TLS...). A port
  published by a service with no TLS setup is a WARN (the TLS may be set
  another way); an nginx server block that serves plain HTTP on a published
  port is a KO. Redirecting HTTP to HTTPS is accepted. http:// and ws://
  URLs in the frontend code are a WARN.
- Credentials: a tracked .env / .env.local is a KO; another tracked .env.*
  file is a KO only when it holds a credential. A well-known key format
  (42 intra secret, GitHub, OpenAI, AWS, Google...) in a tracked file or a
  password written in the compose file is a KO. Secrets in the code
  (fallbacks included) and private keys are a WARN.
- Hashed passwords, form validation, SQL built from strings, XSS sinks,
  console.error / console.warn, CSS framework, database schema: heuristics,
  WARN (a total absence of styling is a KO).
- Modules: read from the Modules section of the README (tables, lists or
  headings that label each module Major or Minor, or give its points).
  Major = 2 points, Minor = 1. A module of the subject labelled with the
  wrong type is a KO and counts with the subject's type. KO when the total
  (or the total the README declares) is below 14. A module that needs a
  game or the basic chat, listed without it, is a WARN (the subject says
  "implemented", not "claimed"); SSR with ICP is a KO.
- Team: 4-5 logins on the first line of the README (KO otherwise; WARN when
  the line cannot be read as logins). Commits from all team members: KO
  when the history has fewer distinct authors than team members (at least
  4). Commit messages and work distribution: WARN.
- README in English: KO only when the prose is clearly in another language.
- Live: every port published by the compose file is tried on 127.0.0.1
  only. KO for a port serving plain HTTP (a redirect to https:// is fine),
  a TLS server without TLS 1.2 / 1.3 (Chrome refuses older ones), a main
  page answering an error. The console rule is about the JavaScript code
  (v1.3: "No warnings or errors about the Javascript code"): a script of
  the page that answers an error or comes over http:// (blocked as mixed
  content) is a KO; another file (image, CSS, font...) in that case is a
  WARN, and a missing /favicon.ico only a note. No security header is
  checked: the subject asks for none.

Internal override, for the tests of this tester only:
  NEXT42_TRANS_PORTS   comma separated ports tried by the live group
                       instead of the ones of the compose file
"""

import json
import os
import re
import shutil
import socket
import ssl
import sys
import warnings
from concurrent import futures

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "common"))

import core  # noqa: E402

GROUPS = [
    ("files", "a web app: frontend, backend, database, Privacy Policy and "
              "Terms of Service pages"),
    ("docker", "containers: compose file, Dockerfiles, one command to run "
               "it all"),
    ("https", "HTTPS everywhere: TLS setup, published ports, http:// and "
              "ws:// URLs"),
    ("credentials", ".env ignored by git, .env.example, no credentials in "
                    "the repository"),
    ("app", "users and forms: hashed passwords, validation, SQL / XSS, "
            "styling, console"),
    ("modules", "modules: 14 points (Major 2, Minor 1), types, "
                "dependencies"),
    ("readme", "README.md: first line, sections, team and roles, English"),
    ("git", "git history: commits from every team member, messages"),
    ("repo", "repository hygiene"),
    ("live", "running stack: HTTPS, TLS versions, plain HTTP, main page"),
]

# Sentences of the subject (v1.3) behind every KO.
Q = {
    "webapp": "The work achieved for this activity must be a web "
              "application, and requires a frontend, backend, and a "
              "database.",
    "team": "Transcendence is a group project (4-5 people)",
    "git_all": "The repository must show: Commits from all team members.",
    "git_msg": "Clear commit messages describing the changes.",
    "git_dist": "Proper work distribution across the team.",
    "container": "Deployment must use a containerization solution (Docker, "
                 "Podman, or equivalent) and run with a single command.",
    "chrome": "Your website must be compatible with the latest stable "
              "version of Google Chrome.",
    "console": "No warnings or errors about the Javascript code should "
               "appear in the browser console.",
    "legal": "The activity must include accessible Privacy Policy and "
             "Terms of Service pages with relevant content.",
    "legal_ko": "Missing or inadequate Privacy Policy/Terms of Service "
                "pages will result in project rejection.",
    "legal_empty": "Not be placeholder or empty pages.",
    "legal_link": "Be easily accessible from the application (e.g., footer "
                  "links).",
    "responsive": "A frontend that is clear, responsive, and accessible "
                  "across all devices.",
    "css": "Use a CSS framework or styling solution of your choice (e.g., "
           "Tailwind CSS, Bootstrap, Material-UI, Styled Components, etc.).",
    "env": "Store credentials (API keys, environment variables, etc.) in a "
           "local .env file that is ignored by Git, and provide an "
           ".env.example file.",
    "schema": "The database must have a clear schema and well-defined "
              "relations.",
    "auth": "Users must be able to sign up and log in securely",
    "hash": "At minimum: email and password authentication with proper "
            "security (hashed passwords, salted, etc.).",
    "validate": "All forms and user inputs must be properly validated in "
                "both the frontend and backend.",
    "https": "Any connection to the backend, from a browser, from a script, "
             "from an external API, etc., must use HTTPS.",
    "points": "You will need to earn 14 points in total to complete your "
              "project.",
    "worth": "Each major module is worth 2 points, and each minor module is "
             "worth 1 point.",
    "ssr_icp": "SSR is incompatible with the ICP blockchain backend.",
    "game_dep": "Gaming modules (AI Opponent, Tournament, Game "
                "customization, Spectator mode, Multiplayer 3+, Add another "
                "game) require that at least one game be implemented first.",
    "stats_dep": "The Game Statistics module requires that a game be "
                 "implemented.",
    "chat_dep": "Advanced chat features require the basic chat "
                "functionality from the \"User interaction\" module.",
    "custom": "You must provide proper justification in your README.md "
              "explaining: Why you chose this module.",
    "browsers": "Document any browser-specific limitations.",
    "i18n": "At least 3 complete language translations.",
    "functional": "Only fully functional and properly implemented modules "
                  "will be counted toward your final score.",
    "r_modules": "Modules: List of all chosen modules (Major and Minor). "
                 "Point calculation (Major = 2pts, Minor = 1pt).",
    "r_who_mod": "Which team member(s) worked on each module.",
    "r_who_feat": "Which team member(s) worked on each feature.",
    "r_team": "For each team member mentioned at the top of the README.md, "
              "you must provide: Assigned role(s): PO, PM, Tech Lead, "
              "Developers, etc.",
    "roles": "Your team must assign the following roles [...] All roles "
             "must be clearly documented in your README.md.",
    "r_contrib": "Individual Contributions: Detailed breakdown of what each "
                 "team member contributed.",
    "r_sections": "Additional sections required for this activity:",
    "r_english": "Your README must be written in English.",
    "r_instr": "The \"Instructions\" section should mention all the needed "
               "prerequisites (software, tools, versions, configuration "
               "like .env setup, etc.), and step-by-step instructions to run "
               "the project.",
    "r_pm": "Tools used for project management (GitHub Issues, Trello, "
            "etc.). Communication channels used (Discord, Slack, etc.).",
    "r_db": "Database system and why it was chosen.",
}


def ko(rep, name, ok, quote, where=None, expected=None, got=None,
       hint=None):
    """rep.check with the location and the subject sentence as detail."""
    detail = [x for x in (where, hint) if x]
    detail.append(f'subject: "{Q[quote]}"')
    return rep.check(name, ok, expected=expected, got=got,
                     detail="\n".join(detail))


def warn(rep, name, detail=None, quote=None):
    lines = [detail] if detail else []
    if quote:
        lines.append(f'subject: "{Q[quote]}"')
    rep.warn(name, "\n".join(lines) or None)


def loc(rel, line=None):
    return f"{rel}:{line}" if line else rel


def line_at(text, pos):
    return text.count("\n", 0, pos) + 1


def cap(items, limit=6):
    items = list(items)
    more = f" (+{len(items) - limit} more)" if len(items) > limit else ""
    return ", ".join(items[:limit]) + more


def read_text(path, limit=512 * 1024):
    try:
        with open(path, "rb") as fh:
            data = fh.read(limit)
    except OSError:
        return None
    if b"\0" in data[:4096]:
        return None
    return data.decode("utf-8", "replace").replace("\r\n", "\n")


# --------------------------------------------------------------------------
# YAML subset (what docker-compose.yml files use), with line numbers: the
# same parser as the Inception tester
# --------------------------------------------------------------------------

class YamlError(Exception):
    def __init__(self, line, msg):
        super().__init__(f"line {line}: {msg}")
        self.line = line
        self.msg = msg


class YStr(str):
    """A scalar, with its line, its text before interpolation and the
    variables interpolation could not resolve."""
    line = 0
    quoted = False
    raw = ""
    missing: tuple = ()
    defaults: tuple = ()


def ystr(value, line, quoted=False):
    s = YStr(value)
    s.line = line
    s.quoted = quoted
    s.raw = value
    return s


class YMap(dict):
    def __init__(self, line=0):
        super().__init__()
        self.line = line
        self.lines = {}
        self.merged = set()


class YList(list):
    def __init__(self, line=0):
        super().__init__()
        self.line = line


KEY_RE = re.compile(
    r"""(?:"(?P<dq>(?:[^"\\]|\\.)*)"|'(?P<sq>(?:[^']|'')*)'"""
    r"""|(?P<pl>[^\s"'#&*!|>%@`\[\]{},?-][^#]*?|-[^\s#][^#]*?))"""
    r"""\s*:(?=\s|$)""")


def is_item(content):
    return content == "-" or content.startswith("- ") \
        or content.startswith("-\t")


def strip_comment(s):
    """Text before a # comment, quotes respected."""
    quote = None
    prev = " "
    i = 0
    while i < len(s):
        c = s[i]
        if quote:
            if quote == '"' and c == "\\":
                i += 2
                prev = "x"
                continue
            if c == quote:
                if quote == "'" and s[i + 1:i + 2] == "'":
                    i += 2
                    continue
                quote = None
        elif c in "\"'" and prev in " \t[{,":
            quote = c
        elif c == "#" and prev in " \t":
            return s[:i].rstrip()
        prev = c
        i += 1
    return s.rstrip()


def closing_quote(text, q):
    i = 1
    while i < len(text):
        c = text[i]
        if q == '"' and c == "\\":
            i += 2
            continue
        if c == q:
            if q == "'" and text[i + 1:i + 2] == "'":
                i += 2
                continue
            return i
        i += 1
    return None


_ESC = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", '"': '"', "\\": "\\",
        "/": "/", " ": " ", "e": "\x1b", "a": "\a", "b": "\b"}


def unquote(text):
    q, body = text[0], text[1:-1]
    if q == "'":
        return body.replace("''", "'")
    out = []
    i = 0
    while i < len(body):
        c = body[i]
        if c == "\\" and i + 1 < len(body):
            n = body[i + 1]
            if n in "xuU":
                size = {"x": 2, "u": 4, "U": 8}[n]
                try:
                    out.append(chr(int(body[i + 2:i + 2 + size], 16)))
                    i += 2 + size
                    continue
                except ValueError:
                    pass
            out.append(_ESC.get(n, n))
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


NULLS = ("null", "Null", "NULL", "~")


class _Flow:
    """[a, b] and {a: b} values (joined on one line)."""

    def __init__(self, text, line, anchors):
        self.t = text
        self.p = 0
        self.line = line
        self.anchors = anchors

    def peek(self):
        return self.t[self.p:self.p + 1]

    def ws(self):
        while self.p < len(self.t) and self.t[self.p] in " \t":
            self.p += 1

    def fail(self, msg):
        raise YamlError(self.line, msg)

    def parse(self):
        v = self.value()
        self.ws()
        if self.p < len(self.t):
            self.fail(f"unexpected text after a flow value: "
                      f"{self.t[self.p:self.p + 30]!r}")
        return v

    def value(self):
        self.ws()
        c = self.peek()
        if c == "[":
            return self.seq()
        if c == "{":
            return self.map()
        if c in ("'", '"'):
            end = closing_quote(self.t[self.p:], c)
            if end is None:
                self.fail("unterminated quoted string")
            text = self.t[self.p:self.p + end + 1]
            self.p += end + 1
            return ystr(unquote(text), self.line, True)
        if c == "*":
            m = re.match(r"\*([^\s,\[\]{}]+)", self.t[self.p:])
            if not m or m.group(1) not in self.anchors:
                self.fail("unknown alias")
            self.p += m.end()
            return self.anchors[m.group(1)]
        if c == "&":
            m = re.match(r"&([^\s,\[\]{}]+)\s*", self.t[self.p:])
            if not m:
                self.fail("bad anchor")
            self.p += m.end()
            v = self.value()
            self.anchors[m.group(1)] = v
            return v
        return self.plain()

    def plain(self):
        start = self.p
        while self.p < len(self.t):
            c = self.t[self.p]
            if c in ",[]{}":
                break
            if c == ":" and (self.p + 1 >= len(self.t)
                             or self.t[self.p + 1] in " \t,]}"):
                break
            self.p += 1
        text = self.t[start:self.p].strip()
        if text == "" or text in NULLS:
            return None
        return ystr(text, self.line)

    def seq(self):
        out = YList(self.line)
        self.p += 1
        while True:
            self.ws()
            if self.peek() == "]":
                self.p += 1
                return out
            if not self.peek():
                self.fail("unterminated [ list")
            item = self.value()
            self.ws()
            if self.peek() == ":":
                self.p += 1
                pair = YMap(self.line)
                pair[str(item)] = self.value()
                item = pair
                self.ws()
            out.append(item)
            if self.peek() == ",":
                self.p += 1
            elif self.peek() != "]":
                self.fail("expected ',' or ']' in a [ ] list")

    def map(self):
        out = YMap(self.line)
        self.p += 1
        while True:
            self.ws()
            if self.peek() == "}":
                self.p += 1
                return out
            if not self.peek():
                self.fail("unterminated { map")
            key = self.value()
            self.ws()
            val = None
            if self.peek() == ":":
                self.p += 1
                val = self.value()
            k = str(key) if key is not None else ""
            out[k] = val
            out.lines[k] = self.line
            self.ws()
            if self.peek() == ",":
                self.p += 1
            elif self.peek() != "}":
                self.fail("expected ',' or '}' in a { } map")


def flow_balanced(text):
    depth = 0
    quote = None
    i = 0
    while i < len(text):
        c = text[i]
        if quote:
            if quote == '"' and c == "\\":
                i += 2
                continue
            if c == quote:
                quote = None
        elif c in "\"'":
            quote = c
        elif c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
        i += 1
    return depth <= 0 and quote is None


class _Yaml:
    def __init__(self, text):
        self.lines = text.replace("\r\n", "\n").replace("\r", "\n") \
            .split("\n")
        self.i = 0
        self.anchors = {}

    def fail(self, msg, line=None):
        raise YamlError(line or self.i + 1, msg)

    def peek(self):
        """(indent, content without comment) of the next meaningful line."""
        while self.i < len(self.lines):
            raw = self.lines[self.i]
            body = raw.lstrip(" ")
            if not body.strip() or body.startswith("#"):
                self.i += 1
                continue
            if body[0] == "\t":
                self.fail("tab character used for indentation")
            content = strip_comment(body)
            if raw == body and (content in ("---", "...")
                                or body.startswith("%")):
                self.i += 1
                continue
            return len(raw) - len(body), content
        return None

    def parse(self):
        nxt = self.peek()
        if nxt is None:
            return None
        node = self.block(nxt[0])
        if self.peek() is not None:
            self.fail("unexpected content (indentation?)")
        return node

    def block(self, indent):
        ind, content = self.peek()
        if is_item(content):
            return self.seq(ind)
        if KEY_RE.match(content):
            return self.mapping(ind)
        line = self.i + 1
        self.i += 1
        return self.value(content, line, ind - 1, False)

    def mapping(self, indent):
        m = YMap(self.i + 1)
        while True:
            nxt = self.peek()
            if nxt is None or nxt[0] < indent:
                return m
            ind, content = nxt
            if ind > indent:
                self.fail("unexpected indentation")
            if is_item(content):
                self.fail("a '- ' list item where a 'key:' was expected")
            km = KEY_RE.match(content)
            if not km:
                self.fail(f"expected 'key: value', got {content[:40]!r}")
            if km.group("dq") is not None:
                key = unquote('"' + km.group("dq") + '"')
            elif km.group("sq") is not None:
                key = km.group("sq").replace("''", "'")
            else:
                key = km.group("pl").strip()
            line = self.i + 1
            self.i += 1
            value = self.value(content[km.end():], line, indent, True)
            if key == "<<":
                self.merge(m, value, line)
                continue
            if key in m and key not in m.merged:
                self.fail(f"duplicate key '{key}'", line)
            m.merged.discard(key)
            m[key] = value
            m.lines[key] = line

    def merge(self, m, value, line):
        sources = value if isinstance(value, YList) else [value]
        for src in sources:
            if not isinstance(src, YMap):
                self.fail("'<<' needs a mapping alias", line)
            for k, v in src.items():
                if k not in m:
                    m[k] = v
                    m.lines[k] = src.lines.get(k, line)
                    m.merged.add(k)

    def seq(self, indent):
        s = YList(self.i + 1)
        while True:
            nxt = self.peek()
            if nxt is None or nxt[0] < indent:
                return s
            ind, content = nxt
            if ind > indent:
                self.fail("unexpected indentation")
            if not is_item(content):
                return s
            line = self.i + 1
            rest = content[1:]
            stripped = rest.lstrip(" \t")
            col = ind + 1 + len(rest) - len(stripped)
            anchor = None
            am = re.match(r"&(\S+)\s+", stripped)
            if am and KEY_RE.match(stripped[am.end():]):
                anchor = am.group(1)
                col += am.end()
                stripped = stripped[am.end():]
            if not stripped:
                self.i += 1
                nxt2 = self.peek()
                if nxt2 and nxt2[0] > indent:
                    s.append(self.block(nxt2[0]))
                else:
                    s.append(None)
                continue
            if is_item(stripped) or KEY_RE.match(stripped):
                self.lines[self.i] = " " * col + stripped
                node = self.block(col)
                if anchor:
                    self.anchors[anchor] = node
                s.append(node)
                continue
            self.i += 1
            s.append(self.value(stripped, line, indent, False))

    def value(self, rest, line, indent, allow_seq):
        rest = rest.strip()
        anchor = None
        while rest[:1] in ("&", "!"):
            m = re.match(r"([&!])(\S*)\s*", rest)
            if m.group(1) == "&":
                anchor = m.group(2)
            rest = rest[m.end():]
        if rest.startswith("*"):
            name = rest[1:].strip()
            if name not in self.anchors:
                self.fail(f"unknown alias '*{name}'", line)
            node = self.anchors[name]
        elif not rest:
            nxt = self.peek()
            if nxt and (nxt[0] > indent or (allow_seq and nxt[0] == indent
                                            and is_item(nxt[1]))):
                node = self.block(nxt[0])
            else:
                node = None
        elif rest[0] in "|>":
            node = self.block_scalar(rest, line, indent)
        elif rest[0] in "[{":
            text = rest
            while not flow_balanced(text):
                if self.i >= len(self.lines):
                    self.fail("unterminated [ or {", line)
                text += " " + strip_comment(self.lines[self.i].strip())
                self.i += 1
            node = _Flow(text, line, self.anchors).parse()
        else:
            node = self.scalar(rest, line, indent)
        if anchor:
            self.anchors[anchor] = node
        return node

    def block_scalar(self, header, line, indent):
        if not re.fullmatch(r"[|>][0-9+-]*", header):
            self.fail(f"bad block scalar header {header!r}", line)
        parts = []
        bind = None
        while self.i < len(self.lines):
            raw = self.lines[self.i]
            if not raw.strip():
                parts.append("")
                self.i += 1
                continue
            ind = len(raw) - len(raw.lstrip(" "))
            if ind <= indent or (bind is not None and ind < bind):
                break
            if bind is None:
                bind = ind
            parts.append(raw[bind:])
            self.i += 1
        while parts and parts[-1] == "":
            parts.pop()
        if header[0] == "|":
            text = "\n".join(parts)
        else:
            out = []
            for p in parts:
                if p == "":
                    out.append("\n")
                elif out and not out[-1].endswith("\n"):
                    out.append(" " + p)
                else:
                    out.append(p)
            text = "".join(out)
        if "-" not in header:
            text += "\n"
        return ystr(text, line, True)

    def scalar(self, rest, line, indent):
        if rest[0] in "\"'":
            q = rest[0]
            text = rest
            while True:
                end = closing_quote(text, q)
                if end is not None:
                    break
                if self.i >= len(self.lines):
                    self.fail("unterminated quoted string", line)
                text += " " + self.lines[self.i].strip()
                self.i += 1
            tail = strip_comment(text[end + 1:]).strip()
            if tail:
                self.fail(f"unexpected text after a quoted string: "
                          f"{tail[:30]!r}", line)
            return ystr(unquote(text[:end + 1]), line, True)
        parts = [rest]
        while True:
            nxt = self.peek()
            if nxt is None or nxt[0] <= indent:
                break
            if KEY_RE.match(nxt[1]) or is_item(nxt[1]):
                self.fail("unexpected indentation (a key or a list item "
                          "inside a value)")
            parts.append(nxt[1])
            self.i += 1
        text = " ".join(parts)
        if text in NULLS:
            return None
        return ystr(text, line)


def parse_yaml(text):
    return _Yaml(text).parse()


# --------------------------------------------------------------------------
# .env and ${VAR} interpolation
# --------------------------------------------------------------------------

def parse_env(text):
    env, lines = {}, {}
    for n, raw in enumerate(text.splitlines(), 1):
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("export "):
            s = s[7:].lstrip()
        m = re.match(r"([A-Za-z_][A-Za-z0-9_.-]*)\s*=\s*(.*)$", s)
        if not m:
            continue
        key, val = m.group(1), m.group(2)
        if val[:1] in ("'", '"'):
            end = closing_quote(val, val[0])
            val = unquote(val[:end + 1]) if end is not None else val[1:]
        else:
            val = re.split(r"\s+#", val, maxsplit=1)[0].strip()
        env[key] = val
        lines[key] = n
    return env, lines


def interpolate(s, env):
    """Compose interpolation: ${A}, ${A:-d}, ${A-d}, ${A:?e}, ${A:+x}, $A,
    $$. Returns (text, missing names, ((name, default), ...))."""
    out, missing, defaults = [], [], []
    i = 0
    while i < len(s):
        c = s[i]
        if c != "$":
            out.append(c)
            i += 1
            continue
        nxt = s[i + 1:i + 2]
        if nxt == "$":
            out.append("$")
            i += 2
            continue
        if nxt == "{":
            depth, j = 0, i + 1
            while j < len(s):
                if s[j] == "{":
                    depth += 1
                elif s[j] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            if j >= len(s):
                out.append(s[i:])
                break
            inner = s[i + 2:j]
            m = re.match(r"([A-Za-z_][A-Za-z0-9_]*)(?:(:?[-?+])(.*))?$",
                         inner, re.S)
            if not m:
                out.append(s[i:j + 1])
                i = j + 1
                continue
            name, op, arg = m.group(1), m.group(2), m.group(3) or ""
            val = env.get(name)
            if op in (":-", "-"):
                if val is None or (op == ":-" and val == ""):
                    sub, mi, de = interpolate(arg, env)
                    missing += mi
                    defaults.append((name, sub))
                    val = sub
            elif op in (":+", "+"):
                use = val is not None and (op == "+" or val != "")
                val = interpolate(arg, env)[0] if use else ""
            elif val is None or (op == ":?" and val == ""):
                missing.append(name)
                val = ""
            out.append(val)
            i = j + 1
            continue
        m = re.match(r"[A-Za-z_][A-Za-z0-9_]*", s[i + 1:])
        if m:
            name = m.group(0)
            val = env.get(name)
            if val is None:
                missing.append(name)
                val = ""
            out.append(val)
            i += 1 + len(name)
            continue
        out.append("$")
        i += 1
    return "".join(out), missing, tuple(defaults)


def resolve(node, env):
    """A copy of the tree with every scalar interpolated."""
    if isinstance(node, YMap):
        new = YMap(node.line)
        new.lines = dict(node.lines)
        for k, v in node.items():
            new[k] = resolve(v, env)
        return new
    if isinstance(node, YList):
        lst = YList(node.line)
        lst.extend(resolve(v, env) for v in node)
        return lst
    if isinstance(node, YStr):
        val, missing, defaults = interpolate(str(node), env)
        s = ystr(val, node.line, node.quoted)
        s.raw = str(node)
        s.missing = tuple(missing)
        s.defaults = defaults
        return s
    return node


def as_list(node):
    if node is None:
        return []
    if isinstance(node, list):
        return list(node)
    return [node]


def env_items(node):
    """environment: as [(key, value or None, line)]."""
    out = []
    if isinstance(node, YMap):
        for k, v in node.items():
            out.append((k, v, node.lines.get(k, node.line)))
    else:
        for item in as_list(node):
            if item is None:
                continue
            k, eq, v = str(item).partition("=")
            val = None
            if eq:
                val = ystr(v, getattr(item, "line", 0))
                val.raw = getattr(item, "raw", str(item)).partition("=")[2]
            out.append((k.strip(), val, getattr(item, "line", 0)))
    return out


# --------------------------------------------------------------------------
# the files of the project (read once, in memory)
# --------------------------------------------------------------------------

SKIP_DIRS = {".git", "node_modules", ".next", ".nuxt", ".svelte-kit",
             ".angular", ".turbo", ".cache", ".parcel-cache", ".output",
             ".vercel", "dist", "build", "out", "coverage", ".venv", "venv",
             "__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache",
             "vendor", "target", "bower_components", "site-packages",
             ".idea", ".vscode", ".gradle", ".dart_tool"}
TEXT_EXT = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts",
            ".vue", ".svelte", ".astro", ".html", ".htm", ".css", ".scss",
            ".sass", ".less", ".styl", ".json", ".py", ".rb", ".php", ".go",
            ".rs", ".java", ".kt", ".cs", ".ex", ".exs", ".erb", ".ejs",
            ".hbs", ".pug", ".twig", ".jinja", ".j2", ".sql", ".prisma",
            ".graphql", ".gql", ".yml", ".yaml", ".toml", ".ini", ".conf",
            ".cfg", ".template", ".tpl", ".sh", ".bash", ".md", ".txt",
            ".env", ".example", ".sample", ".xml", ".gradle", ".mod",
            ".lock_", ".csproj", ".properties", ".sol", ".pem", ".key",
            ".crt", ".webmanifest", ".rules", ".hcl", ".tf"}
TEXT_NAMES = {"Dockerfile", "Containerfile", "Makefile", "makefile",
              "GNUmakefile", "Caddyfile", ".gitignore", ".dockerignore",
              "Procfile", "Gemfile", "Pipfile", "requirements.txt",
              "mix.exs", "go.mod", "Cargo.toml", "composer.json"}
LOCK_NAMES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml",
              "poetry.lock", "Pipfile.lock", "composer.lock", "Cargo.lock",
              "go.sum", "bun.lockb", "npm-shrinkwrap.json", "uv.lock"}
MAX_LIST = 30000        # files listed
MAX_READ = 5000         # files read


def is_text_name(name):
    if name in LOCK_NAMES or name.endswith((".min.js", ".min.css",
                                            ".map", ".bundle.js")):
        return False
    if name in TEXT_NAMES or name.startswith((".env", "Dockerfile",
                                              "Containerfile",
                                              "Caddyfile")):
        return True
    if name.endswith((".env", ".Dockerfile", ".dockerfile")):
        return True
    return os.path.splitext(name)[1].lower() in TEXT_EXT


def walk(root):
    """Relative paths ('/' separated) of the files of the project."""
    out = []
    for top, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        rel_top = os.path.relpath(top, root).replace(os.sep, "/")
        for f in sorted(files):
            out.append(f if rel_top == "." else f"{rel_top}/{f}")
            if len(out) >= MAX_LIST:
                return out
    return out


def git_cmd(args, root):
    return core.run(["git", "-c", "core.quotepath=off", *args], cwd=root,
                    timeout=60)


class Commit:
    def __init__(self, sha, merge, name, email, subject):
        self.sha = sha
        self.merge = merge
        self.name = name
        self.email = email
        self.subject = subject


def git_info(root):
    """{'mode': git / export / none, 'tracked', 'commits', 'shallow'}."""
    info = {"mode": "none", "tracked": None, "commits": [],
            "shallow": False}
    if not shutil.which("git"):
        core.note_missing("git")
        if os.environ.get("NEXT42_PROJECT_LABEL"):
            info["mode"] = "export"
        return info
    cmds = {"inside": ["rev-parse", "--is-inside-work-tree"],
            "files": ["ls-files", "-z"],
            "log": ["log", "--no-color",
                    "--format=%H%x1f%P%x1f%an%x1f%ae%x1f%s%x1e", "--", "."],
            "shallow": ["rev-parse", "--is-shallow-repository"]}
    with futures.ThreadPoolExecutor(len(cmds)) as pool:
        jobs = {k: pool.submit(git_cmd, v, root) for k, v in cmds.items()}
        res = {k: j.result() for k, j in jobs.items()}
    if res["inside"].rc != 0 or res["inside"].out.strip() != b"true":
        if os.environ.get("NEXT42_PROJECT_LABEL"):
            info["mode"] = "export"
        return info
    info["mode"] = "git"
    info["tracked"] = {f for f in res["files"].out.decode(
        "utf-8", "replace").split("\0") if f}
    info["shallow"] = res["shallow"].out.strip() == b"true"
    if res["log"].rc == 0:
        for rec in res["log"].out.decode("utf-8", "replace").split("\x1e"):
            parts = rec.strip("\n").split("\x1f")
            if len(parts) == 5:
                info["commits"].append(Commit(
                    parts[0], len(parts[1].split()) > 1, parts[2],
                    parts[3], parts[4]))
    return info


class Pkg:
    """A package manifest: package.json, requirements.txt, go.mod..."""

    def __init__(self, rel, kind, deps, text):
        self.rel = rel
        self.dir = os.path.dirname(rel)
        self.kind = kind
        self.deps = deps
        self.text = text
        self.roles = set()


FRONT_FW = {"react", "react-dom", "vue", "svelte", "@angular/core",
            "solid-js", "preact", "lit", "next", "nuxt", "@sveltejs/kit",
            "astro", "@remix-run/react", "ember-source", "@builder.io/qwik",
            "alpinejs", "htmx.org", "mithril", "hyperapp", "inferno"}
FRONT_HINT = {"vite", "webpack", "parcel", "@vitejs/plugin-react",
              "react-scripts", "@vue/cli-service", "esbuild", "rollup",
              "tailwindcss", "three", "babylonjs", "@babylonjs/core",
              "phaser", "pixi.js", "bootstrap"}
FULLSTACK = {"next", "nuxt", "@sveltejs/kit", "@remix-run/node",
             "@remix-run/react", "astro", "@analogjs/platform"}
BACK_FW = {"express", "fastify", "@nestjs/core", "koa", "@hapi/hapi",
           "hapi", "hono", "restify", "@adonisjs/core", "sails",
           "@feathersjs/feathers", "elysia", "@trpc/server",
           "@apollo/server", "apollo-server", "graphql-yoga", "polka",
           "@remix-run/node", "meteor-node-stubs", "socket.io", "ws",
           "uwebsockets.js", "moleculer", "loopback", "@loopback/core"}
PY_BACK = {"django", "flask", "fastapi", "starlette", "sanic", "aiohttp",
           "tornado", "quart", "litestar", "channels", "daphne", "uvicorn",
           "gunicorn", "hypercorn", "falcon", "bottle", "pyramid",
           "djangorestframework", "flask-socketio", "python-socketio"}
DB_DEPS = {"pg", "postgres", "pg-promise", "mysql", "mysql2", "mariadb",
           "mongodb", "mongoose", "sqlite3", "better-sqlite3", "sqlite",
           "@prisma/client", "prisma", "typeorm", "sequelize", "knex",
           "drizzle-orm", "@mikro-orm/core", "objection", "kysely", "redis",
           "ioredis", "sql.js", "@libsql/client", "@supabase/supabase-js",
           "firebase", "firebase-admin", "pouchdb", "nedb", "lowdb",
           "psycopg2", "psycopg2-binary", "psycopg", "asyncpg", "sqlalchemy",
           "django", "pymongo", "motor", "peewee", "tortoise-orm",
           "sqlmodel", "mysqlclient", "pymysql", "aiosqlite", "databases",
           "@nestjs/typeorm", "@nestjs/mongoose", "@nestjs/sequelize",
           "@mikro-orm/postgresql", "postgres.js", "gorm", "pgx", "sqlx",
           "diesel", "activerecord", "pg_query", "doctrine", "ecto",
           "ecto_sql", "postgrex", "hibernate", "mongo-driver"}
ORM_DEPS = {"@prisma/client", "prisma", "typeorm", "sequelize",
            "drizzle-orm", "@mikro-orm/core", "objection", "mongoose",
            "sqlalchemy", "django", "peewee", "tortoise-orm", "sqlmodel",
            "gorm", "diesel", "activerecord", "doctrine", "ecto",
            "hibernate", "@nestjs/typeorm", "@nestjs/mongoose",
            "@nestjs/sequelize", "bookshelf", "waterline", "kysely",
            "knex", "pony", "ormar", "sqlx"}
CSS_DEPS = {"tailwindcss", "bootstrap", "react-bootstrap", "@mui/material",
            "@material-ui/core", "styled-components", "@emotion/react",
            "@emotion/styled", "sass", "node-sass", "less", "stylus",
            "@chakra-ui/react", "@mantine/core", "bulma", "antd",
            "daisyui", "vuetify", "@angular/material", "primereact",
            "primevue", "unocss", "windicss", "@radix-ui/themes",
            "@nextui-org/react", "@heroui/react", "flowbite",
            "semantic-ui-react", "foundation-sites", "@fluentui/react",
            "element-plus", "quasar", "naive-ui", "@shadcn/ui",
            "@headlessui/react", "postcss", "@vanilla-extract/css",
            "@stitches/react", "@pandacss/dev", "uikit", "materialize-css",
            "@skeletonlabs/skeleton", "@picocss/pico", "vite-plugin-vuetify",
            "@tailwindcss/vite", "@tailwindcss/postcss", "bootstrap-vue",
            "ng-bootstrap", "@ng-bootstrap/ng-bootstrap", "@ionic/react"}
HASH_DEPS = {"bcrypt", "bcryptjs", "argon2", "@node-rs/argon2",
             "@node-rs/bcrypt", "passlib", "argon2-cffi", "bcrypt-nodejs",
             "scrypt-js", "django", "werkzeug", "flask-bcrypt",
             "pwdlib", "better-auth", "lucia", "@auth/core", "next-auth",
             "keycloak-js", "keycloak-connect", "@supabase/supabase-js",
             "firebase", "firebase-admin", "devise", "bcrypt-ruby",
             "golang.org/x/crypto", "argon2id", "hash-wasm"}
BACK_VALID = {"zod", "joi", "yup", "class-validator", "express-validator",
              "ajv", "@sinclair/typebox", "superstruct", "valibot",
              "celebrate", "fastest-validator", "validator", "@hapi/joi",
              "io-ts", "runtypes", "vine", "@vinejs/vine", "pydantic",
              "marshmallow", "cerberus", "wtforms", "flask-wtf",
              "djangorestframework", "django", "voluptuous", "jsonschema",
              "fastapi", "@nestjs/class-validator", "typia", "arktype",
              "@fastify/type-provider-typebox", "fluent-json-schema",
              "@elysiajs/elysia", "elysia", "effect", "@effect/schema"}
FRONT_VALID = {"zod", "yup", "react-hook-form", "formik", "vee-validate",
               "@vuelidate/core", "vuelidate", "valibot", "@tanstack/form",
               "@tanstack/react-form", "final-form", "react-final-form",
               "superstruct", "joi", "@mantine/form", "felte",
               "sveltekit-superforms", "@angular/forms", "validator",
               "@hookform/resolvers", "class-validator", "arktype",
               "@modular-forms/solid", "vest", "async-validator"}

JS_EXT = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts")
FRONT_EXT = (".jsx", ".tsx", ".vue", ".svelte", ".astro", ".html", ".htm")
SERVER_EXT = (".py", ".rb", ".php", ".go", ".rs", ".java", ".kt", ".cs",
              ".ex", ".exs")
FRONT_DIRS = {"frontend", "front", "front-end", "client", "webapp", "ui",
              "www", "public", "static", "web"}
BACK_DIRS = {"backend", "back", "back-end", "server", "api", "services",
             "microservices", "srv"}
OTHER_MANIFESTS = {"go.mod", "Gemfile", "composer.json", "pom.xml",
                   "build.gradle", "build.gradle.kts", "Cargo.toml",
                   "mix.exs"}
TEST_RE = re.compile(r"(^|/)(tests?|__tests__|e2e|cypress|spec|mocks?|"
                     r"__mocks__|fixtures?|seeds?|seeders?|docs?|examples?)"
                     r"/|\.(test|spec|stories)\.\w+$|(^|/)\w*seed\w*\.\w+$",
                     re.I)
CONFIG_RE = re.compile(r"(^|/)[\w.-]*\.config\.\w+$|(^|/)(vite|webpack|"
                       r"rollup|babel|jest|karma|playwright|vitest|"
                       r"tailwind|postcss|eslint|prettier|nuxt|next|svelte|"
                       r"astro|angular|proxy)\b[\w.-]*\.\w+$", re.I)


def manifest_deps(rel, text):
    """(kind, deps) of a manifest file, or None."""
    base = os.path.basename(rel)
    if base == "package.json":
        try:
            data = json.loads(text)
        except ValueError:
            return "node", set()
        deps = set()
        if isinstance(data, dict):
            for k in ("dependencies", "devDependencies",
                      "peerDependencies", "optionalDependencies"):
                v = data.get(k)
                if isinstance(v, dict):
                    deps.update(str(x).lower() for x in v)
        return "node", deps
    py = (base.startswith("requirements") and base.endswith(".txt")) or \
        base in ("pyproject.toml", "Pipfile", "setup.py", "setup.cfg")
    if py or base in OTHER_MANIFESTS:
        words = set(re.findall(r"[A-Za-z0-9_.@/-]+", text.lower()))
        words |= {w.split("/")[-1] for w in words if "/" in w}
        return ("python" if py else "other"), words
    return None


class Project:
    def __init__(self, root):
        self.root = root
        with futures.ThreadPoolExecutor(1) as pool:
            gjob = pool.submit(git_info, root)
            self.files = walk(root)
            self.texts = self._read_all()
            self.git = gjob.result()
        self.fileset = set(self.files)
        self.pkgs = []
        for rel in self.files:
            text = self.texts.get(rel)
            if text is None:
                continue
            got = manifest_deps(rel, text)
            if got:
                self.pkgs.append(Pkg(rel, got[0], got[1], text))
        self._roles()
        self.compose = Compose(self)
        self.readme = self.texts.get("README.md")
        self._ignored = {}

    def _read_all(self):
        want = [f for f in self.files if is_text_name(os.path.basename(f))]
        want = want[:MAX_READ]

        def one(rel):
            return rel, read_text(os.path.join(self.root, rel))
        with futures.ThreadPoolExecutor(16) as pool:
            return {r: t for r, t in pool.map(one, want) if t is not None}

    # ---- roles of the packages and files
    def _roles(self):
        for p in self.pkgs:
            d = p.deps
            if p.kind == "node":
                if d & (FRONT_FW | FRONT_HINT):
                    p.roles.add("front")
                if d & (BACK_FW | FULLSTACK) or d & DB_DEPS:
                    p.roles.add("back")
                if not p.roles and "public" not in p.dir.split("/"):
                    # no dependency tells: the folder name may
                    seg = set(p.dir.lower().split("/"))
                    if seg & FRONT_DIRS:
                        p.roles.add("front")
                    elif seg & BACK_DIRS:
                        p.roles.add("back")
            elif p.kind == "python":
                if d & PY_BACK or d & DB_DEPS:
                    p.roles.add("back")
            else:
                p.roles.add("back")
        self.pkg_dirs = sorted(((p.dir, p) for p in self.pkgs),
                               key=lambda x: -len(x[0]))

    def pkg_of(self, rel):
        """The nearest manifest above rel (node first), or None."""
        for d, p in self.pkg_dirs:
            if d == "" or rel.startswith(d + "/"):
                return p
        return None

    def deps(self, roles=None):
        out = set()
        for p in self.pkgs:
            if roles is None or p.roles & roles:
                out |= p.deps
        return out

    def is_front(self, rel):
        low = rel.lower()
        if low.endswith(FRONT_EXT):
            return True
        if not low.endswith(JS_EXT + (".css", ".scss")):
            return False
        p = self.pkg_of(rel)
        if p is not None and p.roles:
            return "front" in p.roles
        return bool(set(low.split("/")[:-1]) & FRONT_DIRS)

    def is_back(self, rel):
        low = rel.lower()
        if low.endswith(SERVER_EXT):
            return True
        if not low.endswith(JS_EXT):
            return False
        p = self.pkg_of(rel)
        if p is not None and p.roles:
            return "back" in p.roles
        return bool(set(low.split("/")[:-1]) & BACK_DIRS)

    def code(self, pred):
        """(rel, text) of the source files pred accepts, without tests and
        config files."""
        for rel, text in self.texts.items():
            if TEST_RE.search(rel) or CONFIG_RE.search(rel):
                continue
            if pred(rel):
                yield rel, text

    # ---- git
    def tracked(self, rel):
        """True / False, or None when there is no git information."""
        mode = self.git["mode"]
        if mode == "git":
            return rel in self.git["tracked"]
        if mode == "export":
            return rel in self.fileset
        return None

    def tracked_files(self):
        if self.git["mode"] == "git":
            return sorted(self.git["tracked"])
        if self.git["mode"] == "export":
            return self.files
        return []

    def ignored(self, rels):
        """{rel: bool}: is rel ignored by git (git check-ignore, else the
        .gitignore files read here)."""
        todo = [r for r in rels if r not in self._ignored]
        if todo and self.git["mode"] == "git":
            res = git_cmd(["check-ignore", "--", *todo], self.root)
            hit = set(res.out.decode("utf-8", "replace").split("\n"))
            for r in todo:
                self._ignored[r] = r in hit
        else:
            for r in todo:
                self._ignored[r] = self._gitignore_match(r)
        return {r: self._ignored[r] for r in rels}

    def _gitignore_match(self, rel):
        parts = rel.split("/")
        verdict = False
        for depth in range(len(parts)):
            gi = "/".join(parts[:depth] + [".gitignore"])
            text = self.texts.get(gi)
            if text is None:
                continue
            sub = parts[depth:]
            for pat in text.splitlines():
                pat = pat.strip()
                if not pat or pat.startswith("#"):
                    continue
                neg = pat.startswith("!")
                pat = pat[1:] if neg else pat
                anchored = "/" in pat.rstrip("/")
                p = pat.strip("/")
                if p.startswith("**/"):
                    p, anchored = p[3:], False
                for n in range(1, len(sub) + 1):
                    cand = "/".join(sub[:n]) if anchored else sub[n - 1]
                    if fnmatch_(cand, p):
                        verdict = not neg
                        break
        return verdict


def fnmatch_(name, pat):
    import fnmatch
    return fnmatch.fnmatchcase(name, pat)


# --------------------------------------------------------------------------
# compose file and Dockerfiles
# --------------------------------------------------------------------------

COMPOSE_NAMES = ("compose.yaml", "compose.yml", "docker-compose.yaml",
                 "docker-compose.yml")
COMPOSE_RE = re.compile(r"(^|/)(docker-)?compose(\.[\w-]+)?\.ya?ml$")
DB_IMAGE_RE = re.compile(r"(^|/)(postgres|postgis|timescaledb|mysql|mariadb|"
                         r"mongo|mongodb|cockroach|couchdb|cassandra|scylla|"
                         r"neo4j|surrealdb|redis|valkey|keydb|clickhouse|"
                         r"influxdb|arangodb|rethinkdb|mssql|couchbase|"
                         r"edgedb|dynamodb|supabase/postgres)\b", re.I)


class Service:
    def __init__(self, name, node, line):
        self.name = name
        self.node = node if isinstance(node, YMap) else YMap()
        self.line = line
        self.image = str(self.node.get("image") or "") or None
        self.context = None         # rel ("" = root), or None
        self.dockerfile = None      # rel
        self.remote = False
        self.ports = []             # [(host_ip, host_port, cport, line)]
        self.mounts = []            # rels of bind-mounted project paths
        self.env_files = []         # [(rel, required, line)]
        self.df_text = None

    def get(self, key):
        return self.node.get(key)

    def kline(self, key):
        return self.node.lines.get(key, self.line)

    def is_db(self):
        img = (self.image or "") + " " + self.name
        if DB_IMAGE_RE.search(self.image or ""):
            return True
        if self.df_text:
            for m in re.finditer(r"^\s*FROM\s+(\S+)", self.df_text,
                                 re.M | re.I):
                if DB_IMAGE_RE.search(m.group(1)):
                    return True
        return bool(re.fullmatch(r"(db|database|postgres|postgresql|mysql|"
                                 r"mariadb|mongo|mongodb|redis)",
                                 img.split()[-1].lower()))


def norm_rel(*parts):
    p = os.path.normpath(os.path.join(*parts)).replace(os.sep, "/")
    return "" if p == "." else p


def parse_port(item):
    """[(host_ip, host_port or None, container_port)] of a ports: item."""
    out = []
    if isinstance(item, YMap):
        tgt = str(item.get("target") or "")
        pub = str(item.get("published") or "") or None
        ip = str(item.get("host_ip") or "")
        if tgt.isdigit():
            out.append((ip, int(pub) if pub and pub.isdigit() else None,
                        int(tgt)))
        return out
    s = str(item).strip().split("/")[0]
    ip = ""
    m = re.match(r"^\[([^\]]+)\]:(.*)$", s)
    if m:
        ip, s = m.group(1), m.group(2)
    parts = s.split(":")
    if len(parts) == 3:
        ip, host, cont = parts
    elif len(parts) == 2:
        host, cont = parts
    else:
        host, cont = "", parts[0]

    def rng(x):
        a, _, b = x.partition("-")
        if not a.isdigit():
            return []
        if b.isdigit():
            return list(range(int(a), int(b) + 1))[:20]
        return [int(a)]
    hosts, conts = rng(host), rng(cont)
    for i, c in enumerate(conts):
        h = hosts[i] if i < len(hosts) else None
        out.append((ip, h, c))
    return out


class Compose:
    def __init__(self, proj):
        self.proj = proj
        self.files = [f for f in proj.files if COMPOSE_RE.search(f)
                      and f.count("/") <= 3]
        self.rel = self._main()
        self.dir = os.path.dirname(self.rel) if self.rel else ""
        self.text = proj.texts.get(self.rel) if self.rel else None
        self.error = None
        self.tree = None
        self.raw = None
        self.services = []
        self.env, self.env_from = self._env()
        if self.rel and self.text is None:
            self.error = YamlError(0, "cannot read the file")
        elif self.text is not None:
            try:
                raw = parse_yaml(self.text)
                if not isinstance(raw, YMap):
                    raise YamlError(1, "the file is not a mapping")
                self.raw = raw
                self.tree = resolve(raw, self.env)
            except YamlError as exc:
                self.error = exc
            except RecursionError:
                self.error = YamlError(0, "nested too deeply")
        self._services()

    def _main(self):
        if not self.files:
            return None
        mk = core.makefile_text(self.proj.root) or ""
        for m in re.finditer(r"(?:-f|--file)[ =]+[\"']?([^\s\"';]+)", mk):
            cand = norm_rel(m.group(1).replace("$(PWD)/", "")
                            .replace("${PWD}/", "").lstrip("./")
                            if not m.group(1).startswith("../")
                            else m.group(1))
            if cand in self.files:
                return cand
        for name in COMPOSE_NAMES:
            if name in self.files:
                return name
        return sorted(self.files, key=lambda f: (f.count("/"),
                                                 "override" in f, f))[0]

    def _env(self):
        """Values for ${VAR}: the local .env next to the compose file, else
        its .env.example."""
        for name in (".env", ".env.example"):
            rel = norm_rel(self.dir, name) if self.rel else name
            text = self.proj.texts.get(rel)
            if text is not None:
                return parse_env(text)[0], rel
        return {}, None

    def _services(self):
        node = self.tree.get("services") if self.tree else None
        if not isinstance(node, YMap):
            return
        for name, s in node.items():
            svc = Service(name, s, node.lines.get(name, 0))
            self._build(svc)
            for item in as_list(svc.get("ports")):
                for ip, h, c in parse_port(item):
                    svc.ports.append((ip, h, c, getattr(item, "line", 0)
                                      or svc.kline("ports")))
            for v in as_list(svc.get("volumes")):
                src = str(v.get("source") or "") if isinstance(v, YMap) \
                    else str(v).split(":")[0]
                if src.startswith((".", "/")) or "/" in src:
                    rel = norm_rel(self.dir, src) if not \
                        src.startswith("/") else None
                    if rel is not None and not rel.startswith(".."):
                        svc.mounts.append(rel)
            for e in as_list(svc.get("env_file")):
                if isinstance(e, YMap):
                    path = str(e.get("path") or "")
                    req = str(e.get("required") or "true").lower() != "false"
                else:
                    path, req = str(e), True
                if path:
                    svc.env_files.append((norm_rel(self.dir, path), req,
                                          svc.kline("env_file")))
            self.services.append(svc)

    def _build(self, svc):
        b = svc.get("build")
        if b is None and "build" not in svc.node:
            return
        ctx, df = ".", None
        if isinstance(b, YMap):
            ctx = str(b.get("context") or ".")
            df = b.get("dockerfile")
            if b.get("dockerfile_inline") is not None:
                svc.df_text = str(b.get("dockerfile_inline"))
        elif b is not None:
            ctx = str(b)
        if re.match(r"(https?://|git@|ssh://|github\.com)", ctx):
            svc.remote = True
            return
        svc.context = norm_rel(self.dir, ctx)
        if svc.df_text is None:
            svc.dockerfile = norm_rel(svc.context, str(df) if df
                                      else "Dockerfile")
            svc.df_text = self.proj.texts.get(svc.dockerfile)

    def service_files(self, svc):
        """rels of the files that belong to a service: its build context,
        its Dockerfile, its bind mounts."""
        roots = [r for r in [svc.context] + svc.mounts if r is not None]
        out = []
        for rel in self.proj.texts:
            for r in roots:
                if r == "" and svc.context == "":
                    # a context at the root: only the obvious server files
                    if re.search(r"(nginx|caddy|traefik|apache|httpd|"
                                 r"server)", rel, re.I):
                        out.append(rel)
                    break
                if rel == r or rel.startswith(r + "/"):
                    out.append(rel)
                    break
        if svc.dockerfile and svc.dockerfile not in out and \
                svc.dockerfile in self.proj.texts:
            out.append(svc.dockerfile)
        return out


def dockerfile_instrs(text):
    """[(line, INSTRUCTION, args)] with the \\ continuations joined."""
    out = []
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if not s or s.startswith("#"):
            i += 1
            continue
        start = i + 1
        buf = lines[i]
        while buf.rstrip().endswith("\\") and i + 1 < len(lines):
            buf = buf.rstrip()[:-1] + " " + lines[i + 1]
            i += 1
        i += 1
        parts = buf.strip().split(None, 1)
        out.append((start, parts[0].upper(),
                    parts[1] if len(parts) > 1 else ""))
    return out


# --------------------------------------------------------------------------
# HTTPS signs
# --------------------------------------------------------------------------

TLS_SIGNS = [
    (re.compile(r"^\s*ssl_certificate\s", re.M), "nginx ssl_certificate"),
    (re.compile(r"^\s*listen\s[^;#\n]*\bssl\b", re.M), "nginx listen ssl"),
    (re.compile(r"\bSSLEngine\s+on\b", re.I), "Apache SSLEngine on"),
    (re.compile(r"\bhttps\.createServer\b|\bhttp2\.createSecureServer\b|"
                r"\btls\.createServer\b"), "Node.js https server"),
    (re.compile(r"\bhttps\s*:\s*\{\s*(key|cert|pfx)\b|\bhttpsOptions\b"),
     "https options with a key / cert"),
    (re.compile(r"--ssl-keyfile|--ssl-certfile|\bssl_keyfile\s*=|"
                r"\bssl_certfile\s*=|--certfile[ =]|--keyfile[ =]|"
                r"\bssl_context\s*=|\bkeyfile\s*=\s*['\"]"),
     "Python server with TLS"),
    (re.compile(r"entrypoints\.websecure|\bcertresolver\b|"
                r"traefik\.http\.routers\.[\w-]+\.tls\b|"
                r"--entrypoints\.[\w-]+\.address=:443\b", re.I),
     "Traefik TLS"),
    (re.compile(r"--experimental-https\b|\bbasicSsl\b|plugin-basic-ssl|"
                r"\bhttps\s*:\s*true\b"), "dev server HTTPS"),
    (re.compile(r"\bServerSSLContext|\bSslStream\b|ListenAnyIP\([^)]*"
                r"UseHttps|\bListenAndServeTLS\b|\bserver\.ssl\.enabled\s*="
                r"\s*true", re.I), "TLS server"),
]


def tls_signs(proj, rels):
    """[(where, what)] of the TLS setups found in these files."""
    found = []
    for rel in rels:
        text = proj.texts.get(rel)
        if not text:
            continue
        base = os.path.basename(rel)
        if base.startswith("Caddyfile"):
            code = "\n".join(ln.split("#")[0] for ln in text.splitlines())
            sites = re.findall(r"^(\S[^{\n]*?)\s*\{", code, re.M)
            if "auto_https off" not in code and any(
                    not s.strip().startswith(("http://", ":80", "("))
                    for s in sites if s.strip() and s.strip() != "{"):
                found.append((rel, "Caddy (HTTPS by default)"))
                continue
        if TEST_RE.search(rel) or rel.endswith((".md", ".txt")):
            continue
        for rx, what in TLS_SIGNS:
            m = rx.search(text)
            if m:
                found.append((loc(rel, line_at(text, m.start())), what))
                break
    return found


def strip_conf_comments(text):
    return "\n".join(re.sub(r"(^|\s)#.*$", "", ln) for ln in
                     text.split("\n"))


def nginx_plain_ports(text):
    """{port: line} of nginx server blocks that listen without ssl and
    do not redirect."""
    code = strip_conf_comments(text)
    out = {}
    for m in re.finditer(r"\bserver\s*\{", code):
        depth, i = 0, m.end() - 1
        while i < len(code):
            if code[i] == "{":
                depth += 1
            elif code[i] == "}":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        block = code[m.end():i]
        redirect = re.search(r"\breturn\s+30[12378]\b|\brewrite\s+\S+\s+"
                             r"https://|\breturn\s+\S*\s*https://", block)
        for lm in re.finditer(r"^\s*listen\s+([^;]+);", block, re.M):
            words = lm.group(1).split()
            if "ssl" in words or "quic" in words:
                continue
            pm = re.search(r"(?:^|:)(\d+)$", words[0]) if words else None
            port = int(pm.group(1)) if pm else 80
            if not redirect:
                out.setdefault(port, line_at(code, m.start()))
    return out


# --------------------------------------------------------------------------
# README
# --------------------------------------------------------------------------

def strip_md(s):
    s = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"<[^>]+>", "", s)
    return s.replace("**", "").replace("__", "").replace("`", "") \
        .strip(" *_#:").strip()


class Section:
    def __init__(self, level, title, start, end, lines):
        self.level = level
        self.title = title
        self.start = start          # index of the heading line
        self.end = end
        self.lines = lines

    @property
    def body(self):
        return "\n".join(self.lines[self.start + 1:self.end])

    def numbered(self):
        """[(line number, text)] of the body."""
        return [(i + 1, self.lines[i]) for i in range(self.start + 1,
                                                      self.end)]


def md_sections(text):
    lines = text.split("\n")
    heads = []
    fence = False
    for i, ln in enumerate(lines):
        if ln.lstrip().startswith(("```", "~~~")):
            fence = not fence
            continue
        if fence:
            continue
        m = re.match(r"(#{1,6})\s+(.*?)\s*#*\s*$", ln)
        if m:
            heads.append((len(m.group(1)), strip_md(m.group(2)), i))
        elif (ln.strip() and i + 1 < len(lines)
              and re.fullmatch(r"\s*(=+|-{3,})\s*", lines[i + 1])
              and not ln.lstrip().startswith(("|", "-", "*", ">"))):
            heads.append((1 if "=" in lines[i + 1] else 2,
                          strip_md(ln.strip()), i))
    out = []
    for k, (lvl, title, i) in enumerate(heads):
        end = len(lines)
        for lvl2, _, j in heads[k + 1:]:
            if lvl2 <= lvl:
                end = j
                break
        out.append(Section(lvl, title, i, end, lines))
    return out


def find_section(secs, rx):
    for s in secs:
        if re.search(rx, s.title, re.I):
            return s
    return None


README_SECTIONS = [
    ("Team Information", r"\bteam\b|members|who we are"),
    ("Project Management", r"management|organi[sz]ation of|workflow|"
                           r"how we work|methodolog"),
    ("Technical Stack", r"stack|technolog|\btech\b|architecture"),
    ("Database Schema", r"database|schema|data ?model"),
    ("Features List", r"features?"),
    ("Modules", r"modules?"),
    ("Individual Contributions", r"contribution"),
]


def team_logins(text):
    """(logins, confident) from the first line of the README."""
    first = next((ln.strip() for ln in (text or "").splitlines()
                  if ln.strip()), "")
    m = re.search(r"curriculum by\s+(.*)$", first, re.I)
    if not m:
        return [], False
    tail = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", m.group(1))
    tail = tail.strip().rstrip("*_ ").rstrip(".").strip()
    parts = re.split(r"\s*(?:,|;|&|/|\band\b|\bet\b)\s*", tail)
    logins = [p.strip(" *_`@.()") for p in parts]
    logins = [x for x in logins if x]
    confident = bool(logins) and all(
        re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{1,19}", x) for x in logins)
    return logins, confident


def mentions(body, login):
    return re.search(rf"(?<![\w-]){re.escape(login)}(?![\w-])", body,
                     re.I) is not None


EN_WORDS = {"the", "and", "of", "to", "is", "in", "for", "with", "this",
            "are", "we", "our", "each", "it", "be", "as", "from", "that",
            "you", "your", "an", "or", "can", "used", "how", "which", "was",
            "were", "has", "have", "on", "by", "all", "uses", "using"}
OTHER_WORDS = {
    # French
    "le", "les", "et", "des", "du", "une", "est", "pour", "avec", "dans",
    "nous", "notre", "cette", "qui", "sont", "pas", "été", "aux", "mais",
    "très", "être", "leur", "ainsi", "chaque", "sur",
    # Spanish / Portuguese / Italian
    "el", "los", "las", "y", "del", "una", "para", "con", "nuestro",
    "esta", "como", "pero", "também", "não", "são", "uma", "com", "os",
    "il", "gli", "della", "sono", "per", "anche", "também", "cada",
    # German
    "der", "das", "und", "ist", "mit", "für", "nicht", "wir", "ein",
    "eine", "auf", "zu", "wird", "werden", "sich",
}


def language_counts(text):
    prose = []
    fence = False
    for ln in text.splitlines():
        if ln.lstrip().startswith(("```", "~~~")):
            fence = not fence
            continue
        if fence or ln.lstrip().startswith("|"):
            continue
        prose.append(re.sub(r"`[^`]*`|\([^)]*\)|https?://\S+", " ", ln))
    words = re.findall(r"[a-zà-ÿ]+", " ".join(prose).lower())
    en = sum(1 for w in words if w in EN_WORDS)
    other = sum(1 for w in words if w in OTHER_WORDS)
    return en, other, len(words)


# --------------------------------------------------------------------------
# modules: the subject's list (v1.3)
# --------------------------------------------------------------------------

CATEGORIES = (r"web|accessibility( and internationali[sz]ation)?|"
              r"internationali[sz]ation|user management|artificial "
              r"intelligence|\bai\b|cybersecurity|gaming( and user "
              r"experience)?|user experience|devops|data( and analytics)?|"
              r"analytics|blockchain|graphics|security")

# key, type, title, regex on the module name (lower case). First match wins.
MODULES = [
    ("custom", None, "Module of choice",
     r"modules? of choice|custom (major |minor )?module|own module|"
     r"module de choix"),
    ("fw_both", "major", "Use a framework for both the frontend and backend",
     r"frameworks? for (both )?(the )?front.?end and (the )?back.?end|"
     r"front.?end (and|\+|&) back.?end( frameworks?)?\b|both (the )?"
     r"front.?end and (the )?back.?end|full.?stack framework|"
     r"frameworks? \(?front.?end ?(and|\+|&|/) ?back.?end"),
    ("icp", "minor", "ICP backend on a blockchain",
     r"\bicp\b|internet computer"),
    ("blockchain", "major", "Tournament scores on the Blockchain",
     r"blockchain|avalanche|solidity|smart contract"),
    ("fw_front", "minor", "Use a frontend framework",
     r"front.?end framework|framework.{0,25}front.?end"),
    ("fw_back", "minor", "Use a backend framework",
     r"back.?end framework|framework.{0,25}back.?end"),
    ("remote_players", "major", "Remote players", r"remote play"),
    ("multiplayer", "major", "Multiplayer game (more than two players)",
     r"multi.?player|more than two players|3\+|three or more|"
     r"\b[34]\+? players"),
    ("another_game", "major", "Add another game",
     r"another game|second game|add(ed)? a (new |second )?game"),
    ("ai_opponent", "major", "AI Opponent",
     r"\bai\b.{0,20}(opponent|player|bot)|opponent|computer player"),
    ("collab", "minor", "Real-time collaborative features", r"collaborat"),
    ("adv_chat", "minor", "Advanced chat features",
     r"advanced chat|chat features|chat (enhancements?|improvements?)"),
    ("game_stats", "minor", "Game statistics and match history",
     r"statistic|match history|\bstats\b"),
    ("realtime", "major", "Real-time features (WebSockets)",
     r"real.?time|websocket|web socket|socket\.io"),
    ("interact", "major", "Allow users to interact with other users",
     r"interact|social|friends?|\bchat\b"),
    ("public_api", "major", "Public API", r"public api|\bapi key"),
    ("orm", "minor", "Use an ORM", r"\borm\b"),
    ("notifications", "minor", "Notification system", r"notification"),
    ("ssr", "minor", "Server-Side Rendering",
     r"server.?side rendering|\bssr\b"),
    ("pwa", "minor", "Progressive Web App",
     r"progressive web app|\bpwa\b"),
    ("design_system", "minor", "Custom-made design system",
     r"design system"),
    ("search", "minor", "Advanced search", r"search"),
    ("upload", "minor", "File upload and management",
     r"upload|file management"),
    ("voice", "minor", "Voice / speech integration", r"voice|speech"),
    ("rtl", "minor", "Right-to-left language support",
     r"right.to.left|\brtl\b"),
    ("i18n", "minor", "Support for multiple languages",
     r"languages|\bi18n\b|internationali[sz]ation|translations?\b|"
     r"multi.?lingual"),
    ("browsers", "minor", "Support for additional browsers", r"browsers?"),
    ("wcag", "major", "Complete accessibility compliance (WCAG 2.1 AA)",
     r"accessib|wcag|\ba11y\b|screen reader"),
    ("user_analytics", "minor", "User activity analytics dashboard",
     r"activity analytics|user analytics|insights|user activity"),
    ("oauth", "minor", "Remote authentication with OAuth 2.0",
     r"oauth|remote auth"),
    ("twofa", "minor", "Two-Factor Authentication",
     r"\b2fa\b|two.?factor|\bmfa\b|\btotp\b"),
    ("std_user", "major", "Standard user management and authentication",
     r"user management|authentication|user accounts?|profiles?"),
    ("permissions", "major", "Advanced permissions system",
     r"permission|roles?\b|\brbac\b"),
    ("organization", "major", "Organization system", r"organi[sz]ation"),
    ("rag", "major", "RAG system", r"\brag\b|retrieval.augmented"),
    ("llm", "major", "LLM system interface",
     r"\bllm\b|language model|chatbot|\bgpt\b"),
    ("recommendation", "major", "Recommendation system", r"recommend"),
    ("moderation", "minor", "Content moderation AI", r"moderation"),
    ("sentiment", "minor", "Sentiment analysis", r"sentiment"),
    ("image_recog", "minor", "Image recognition and tagging",
     r"image recognition|tagging|image tag"),
    ("waf", "major", "WAF / ModSecurity + HashiCorp Vault",
     r"\bwaf\b|modsecurity|vault"),
    ("three_d", "major", "Advanced 3D graphics",
     r"\b3d\b|three\.?js|babylon"),
    ("tournament", "minor", "Tournament system", r"tournament"),
    ("customization", "minor", "Game customization options",
     r"customi[sz]"),
    ("gamification", "minor", "Gamification system",
     r"gamification|achievements?|badges?|\bxp\b"),
    ("spectator", "minor", "Spectator mode", r"spectat"),
    ("web_game", "major", "Web-based game", r"\bgames?\b|pong|chess"),
    ("elk", "major", "Log management with ELK",
     r"\belk\b|elastic|logstash|kibana|log management"),
    ("monitoring", "major", "Monitoring with Prometheus and Grafana",
     r"prometheus|grafana|monitoring"),
    ("microservices", "major", "Backend as microservices",
     r"micro.?services?"),
    ("health", "minor", "Health check and status page",
     r"health|status page|backups?\b|disaster"),
    ("analytics", "major", "Advanced analytics dashboard",
     r"analytics|dashboard|data visuali[sz]ation"),
    ("gdpr", "minor", "GDPR compliance", r"gdpr|rgpd"),
    ("export_import", "minor", "Data export and import",
     r"export|import"),
]
MODULE_RX = [(k, t, title, re.compile(rx)) for k, t, title, rx in MODULES]
MODULE_TITLE = {k: title for k, _, title, _ in MODULES}
GAME_DEPS = ("ai_opponent", "tournament", "customization", "spectator",
             "multiplayer", "another_game")

LABEL_RE = re.compile(
    r"(?i)(?<![a-z])(major|minor)s?(?![a-z])"
    r"(?=\s*(?:[)\]|*_:—–,/-]|\(|\d|modules?\b|$))")
POINTS_RE = re.compile(r"(?i)(?<![\d.])(\d{1,2})\s*(?:pts?|points?)\b")
SUMMARY_RE = re.compile(r"(?i)\btotal\b|=|×|\b\d+\s*[x*]\s*\d|\bsum\b|"
                        r"\beach\b")
ATTR_RE = re.compile(r"(?i)^\W*(type|kind|category|size|points?|pts|"
                     r"module type|weight|value|level)\b")


def label_of(text):
    """'major' / 'minor' when text labels exactly one of them, else None."""
    kinds = {m.group(1).lower() for m in LABEL_RE.finditer(text)}
    return kinds.pop() if len(kinds) == 1 else None


def points_of(text):
    m = POINTS_RE.search(text)
    return int(m.group(1)) if m else None


def is_group_title(text):
    """'Major modules', 'Minor (1 point each)': a title over a list."""
    t = strip_md(text).lower()
    t = re.sub(r"\(.*?\)|\d+\s*(pts?|points?)( each)?|[:\-–—]", " ", t)
    return re.fullmatch(r"\s*(major|minor)s?(\s+modules?)?\s*", t) \
        is not None


def module_name(text):
    """The name of a module in an entry line, without labels / points."""
    bold = re.findall(r"\*\*([^*]+)\*\*|__([^_]+)__", text)
    names = [a or b for a, b in bold]
    names = [n for n in names if not re.fullmatch(
        r"\W*(major|minor)s?\W*|\W*\d+\s*(pts?|points?)\W*", n, re.I)]
    t = names[0] if names else text
    t = strip_md(t)
    t = re.sub(r"(?i)\(?\b(major|minor)s?\b\)?|\(?\d+\s*(pts?|points?)\)?|"
               r"\btype\s*:", " ", t)
    t = re.sub(rf"(?i)^\s*({CATEGORIES})\s*(:|/|>|\s[—–-]+\s)\s*", "",
               t.strip())
    return re.sub(r"\s+", " ", t).strip(" -–—:|,.")


def catalog(name):
    low = name.lower()
    for key, typ, title, rx in MODULE_RX:
        if rx.search(low):
            return key, typ
    return None, None


def declared_total(text):
    """The total of a 'Total: ...' line: the last number given in points,
    else the one after the last '=', else the last one of a table row,
    else the first one."""
    pts = POINTS_RE.findall(text)
    if pts:
        return int(pts[-1])
    nums = re.findall(r"(?<![\d.])(\d{1,3})(?![\d.])", text)
    if not nums:
        return None
    if "=" in text:
        after = re.findall(r"(?<![\d.])(\d{1,3})(?![\d.])",
                           text.rsplit("=", 1)[1])
        if after:
            return int(after[0])
    return int(nums[-1]) if "|" in text else int(nums[0])


def names_pending(text):
    """A type line that names no module: 'Type: Major', '**Major** - ...'
    under a module heading."""
    s = strip_md(text)
    return bool(ATTR_RE.match(s) or len(module_name(text)) < 4 or
                re.match(r"(?i)\W*(major|minor)s?\b", s))


class Entry:
    def __init__(self, line, name, typ, pts):
        self.line = line
        self.name = name
        self.type = typ
        self.points = pts
        self.key, self.official = catalog(name)


def parse_modules(numbered):
    """Entries (Entry) of the Modules section of the README, and the total
    the README declares (or None)."""
    entries = []
    groups = []             # [(heading level, type)]
    bullets = []            # [(indent, counted, group type)]
    pending = None          # untyped heading that may get a type line
    module_level = None     # body of a typed module heading
    table = None            # header cells of the current table
    fence = False
    declared = None

    def add(n, text, typ, pts, name=None):
        name = module_name(name if name is not None else text)
        if not name or re.fullmatch(r"(?i)\W*(type|points?|modules?)?\W*",
                                    name):
            return
        entries.append(Entry(n, name, typ, pts))

    def group_type():
        for _, _, g in reversed(bullets):
            if g:
                return g
        return groups[-1][1] if groups else None

    lines = list(numbered)
    for idx, (n, raw) in enumerate(lines):
        ln = raw.rstrip()
        if ln.lstrip().startswith(("```", "~~~")):
            fence = not fence
            continue
        if fence or not ln.strip():
            continue
        total = re.search(r"(?i)\btotal\b[^\n\d]{0,60}?(\d{1,3})", ln) or \
            re.search(r"=\s*\**\s*(\d{1,3})\s*\**\s*(?:pts?|points?)", ln)
        if total and not label_of(ln) or (total and SUMMARY_RE.search(ln)
                                          and "total" in ln.lower()):
            declared = declared_total(ln[total.start():]) or declared
            continue
        h = re.match(r"(#{1,6})\s+(.*)", ln)
        if h:
            level, title = len(h.group(1)), h.group(2)
            while groups and groups[-1][0] >= level:
                groups.pop()
            bullets, table, pending, module_level = [], None, None, None
            typ = label_of(title)
            pts = points_of(title)
            if typ and is_group_title(title):
                groups.append((level, typ))
                continue
            if typ or (pts in (1, 2) and not is_group_title(title)):
                add(n, title, typ or ("major" if pts == 2 else "minor"),
                    pts)
                module_level = level
                continue
            name = strip_md(title)
            if groups and not re.fullmatch(rf"(?i)({CATEGORIES})"
                                           r"( modules?)?", name):
                add(n, title, groups[-1][1], None)
                module_level = level
                continue
            custom = catalog(name)[0] == "custom"
            if custom or not re.fullmatch(
                    rf"(?i)({CATEGORIES})( modules?)?|(major|minor|chosen|"
                    r"our|selected)?\s*modules?.*|summary.*|points?.*|"
                    r"justification.*", name):
                pending = (n, title)
            continue
        if ln.lstrip().startswith("|"):
            cells = [c.strip() for c in ln.strip().strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                continue
            nxt = lines[idx + 1][1].strip() if idx + 1 < len(lines) else ""
            if re.fullmatch(r"\|?\s*:?-{2,}.*", nxt):
                table = [strip_md(c).lower() for c in cells]
                continue
            if module_level is not None:
                continue
            first = strip_md(cells[0]).lower() if cells else ""
            if re.fullmatch(r"(major|minor)s?( modules?)?|total|sum|"
                            r"points?", first):
                continue
            typ, pts, name_cells = None, None, []
            for i, c in enumerate(cells):
                head = table[i] if table and i < len(table) else ""
                plain = strip_md(c)
                lab = label_of(c) if re.fullmatch(
                    r"(?i)\W*(major|minor)s?\W*(\(?\d+\s*(pts?|points?)?"
                    r"\)?)?\W*", plain) else None
                if lab:
                    typ = lab
                    pp = points_of(plain)
                    pts = pp if pp is not None else pts
                    continue
                if re.search(r"point|pts|score|value", head) and \
                        re.fullmatch(r"\W*\d{1,2}\W*(pts?|points?)?\W*",
                                     plain, re.I):
                    pts = int(re.search(r"\d+", plain).group(0))
                    continue
                if re.search(r"who|member|author|owner|contribut|by|"
                             r"assignee|people|team|categor|domain|"
                             r"section|how|description|detail|justif|"
                             r"why|status|implement", head):
                    continue
                name_cells.append(c)
            if typ is None and pts is None:
                typ = group_type()
            if typ is None and pts in (1, 2):
                typ = "major" if pts == 2 else "minor"
            if typ and name_cells:
                add(n, name_cells[0], typ, pts)
            continue
        b = re.match(r"(\s*)(?:[-*+]|\d+[.)])\s+(.*)", ln)
        if b:
            indent, body = len(b.group(1).replace("\t", "    ")), b.group(2)
            while bullets and bullets[-1][0] >= indent:
                bullets.pop()
            parent_counted = any(c for _, c, _ in bullets)
            typ = label_of(body)
            pts = points_of(body)
            if typ is None and pts in (1, 2) and not ATTR_RE.match(body) \
                    and re.search(r"[A-Za-z]{3}", strip_md(re.sub(
                        POINTS_RE, "", body))):
                typ = "major" if pts == 2 else "minor"
            if typ and is_group_title(body):
                bullets.append((indent, False, typ))
                continue
            if SUMMARY_RE.search(body) and not ATTR_RE.match(body):
                bullets.append((indent, True, None))
                continue
            if typ:
                if parent_counted or module_level is not None:
                    bullets.append((indent, True, None))
                    continue
                if pending and names_pending(body):
                    add(n, pending[1], typ, pts)
                    module_level = 99
                    pending = None
                else:
                    add(n, body, typ, pts)
                bullets.append((indent, True, None))
                continue
            gtype = group_type()
            parent_group = not bullets or bullets[-1][2] is not None
            if gtype and parent_group and not parent_counted and \
                    module_level is None and not ATTR_RE.match(body):
                add(n, body, gtype, pts)
                bullets.append((indent, True, None))
            else:
                bullets.append((indent, False, None))
            continue
        # a plain line
        typ = label_of(ln)
        if typ and module_level is None and not SUMMARY_RE.search(ln):
            pts = points_of(ln)
            if pending and names_pending(ln):
                add(n, pending[1], typ, pts)
                pending = None
                module_level = 99
            elif len(strip_md(ln)) < 160:
                add(n, ln, typ, pts)
    return entries, declared


# --------------------------------------------------------------------------
# groups
# --------------------------------------------------------------------------

def group_files(rep, proj):
    rep.section("files")
    comp = proj.compose
    front_pkgs = [p for p in proj.pkgs if "front" in p.roles]
    front_files = [f for f in proj.files if f.lower().endswith(FRONT_EXT)]
    front = [p.rel for p in front_pkgs] or front_files[:3]
    ko(rep, "a frontend", bool(front), "webapp",
       got=None if front else "no frontend framework in a package.json, "
       "no .html / .jsx / .tsx / .vue / .svelte file")
    back_pkgs = [p.rel for p in proj.pkgs if "back" in p.roles]
    back = back_pkgs or [f for f in proj.files if f.endswith(SERVER_EXT)
                         and not TEST_RE.search(f)][:3]
    if not back:
        for rel, text in proj.code(lambda r: r.endswith(JS_EXT)):
            if re.search(r"\b(createServer|express\(\)|fastify\(|new Koa|"
                         r"NestFactory|Bun\.serve|Deno\.serve)", text):
                back = [rel]
                break
    ko(rep, "a backend", bool(back), "webapp",
       got=None if back else "no backend framework (Express, Fastify, "
       "NestJS, Django, Flask...) nor server code found")
    if rep.verbose:
        rep.info("frontend: " + (cap(front, 3) or "-") + "; backend: "
                 + (cap(back, 3) or "-"))
    db = [f"service {s.name}" for s in comp.services if s.is_db()]
    deps = proj.deps()
    db += sorted(deps & DB_DEPS)[:3]
    db += [f for f in proj.files if re.search(
        r"\.(sqlite3?|db)$|(^|/)schema\.prisma$|(^|/)migrations?/", f)][:2]
    if not db:
        for rel, text in proj.code(lambda r: r.endswith((".py", ".sql",
                                                         ".js", ".ts"))):
            if re.search(r"^\s*import sqlite3|\bCREATE TABLE\b|"
                         r"require\(['\"](sqlite3|pg|mysql2?)['\"]\)",
                         text, re.M | re.I):
                db = [rel]
                break
    ko(rep, "a database", bool(db), "webapp",
       got=None if db else "no database service in the compose file, no "
       "database driver / ORM in the manifests, no schema")
    group_legal(rep, proj)


LEGAL = [
    ("Privacy Policy", r"privacy|confidentialit|datenschutz|privacidad|"
                       r"privacidade|riservatezza"),
    ("Terms of Service", r"terms[\s_-]*(of[\s_-]*)?(service|use)|\btos\b|"
                         r"/terms\b|['\"`]terms['\"`]|conditions[\s_-]*"
                         r"(g[eé]n[eé]rales|of use|d.utilisation)|\bcgu\b|"
                         r"\bterms\b"),
]
PLACEHOLDER_RE = re.compile(r"lorem ipsum|\bTODO\b|coming soon|"
                            r"placeholder|\bTBD\b|à venir|en construction|"
                            r"under construction", re.I)


def group_legal(rep, proj):
    """Privacy Policy and Terms of Service pages."""
    front = [(r, t) for r, t in proj.texts.items()
             if (proj.is_front(r) or r.endswith((".json", ".md", ".html"))
                 and not r.startswith(("node_modules",)))
             and not TEST_RE.search(r) and r != "README.md"
             and os.path.basename(r) not in ("package.json",)]
    for label, rx in LEGAL:
        crx = re.compile(rx, re.I)
        files = [r for r, _ in front if crx.search(os.path.basename(r))]
        refs = [r for r, t in front if crx.search(t)]
        ok = bool(files or refs)
        ko(rep, f"{label} page", ok, "legal_ko",
           got=None if ok else f"no '{label.lower()}' page, route or link "
           "in the frontend", hint=f'"{Q["legal"]}"')
        if not ok:
            continue
        if rep.verbose:
            rep.info(f"{label}: " + cap(files or refs, 3))
        # placeholder content in the page itself
        for r in files:
            text = proj.texts.get(r, "")
            visible = re.sub(r"<[^>]+>|\{[^}]*\}|import .*|export .*", " ",
                             text)
            words = len(re.findall(r"[A-Za-zÀ-ÿ]{3,}", visible))
            ph = PLACEHOLDER_RE.search(text)
            if ph:
                warn(rep, f"{label}: placeholder text in {r}",
                     f"line {line_at(text, ph.start())}: {ph.group(0)}",
                     quote="legal_empty")
            elif words < 40 and r.endswith((".html", ".md", ".jsx", ".tsx",
                                            ".vue", ".svelte")) and \
                    not re.search(r"\bt\(|\$t\(|i18n|translate|"
                                  r"FormattedMessage|useTranslation",
                                  text):
                warn(rep, f"{label}: {r} holds almost no text "
                     f"({words} words)", quote="legal_empty")
        link = re.compile(r"(href|to|routerLink|navigate|push)\s*"
                          r"(=|:|\()\s*\{?\s*[`'\"]/?[^`'\"]*(" + rx + ")",
                          re.I)
        if not any(link.search(t) for r, t in front if proj.is_front(r)):
            warn(rep, f"{label}: no link to the page found in the frontend",
                 "a footer link, for example", quote="legal_link")


def has_up(text, target, seen=None, depth=0):
    """Does make target (or its prerequisites) start the containers?"""
    seen = seen if seen is not None else set()
    if depth > 6 or target in seen:
        return False
    seen.add(target)
    rx = re.compile(rf"^{re.escape(target)}\s*:(?!=)([^\n]*)\n((?:\t[^\n]*"
                    r"\n?|\s*\n|#[^\n]*\n)*)", re.M)
    m = rx.search(text)
    if not m:
        return False
    recipe = m.group(2)
    if re.search(r"\b(docker[ -]compose|podman[ -]compose|docker\s+stack\s+"
                 r"deploy|kubectl\s+apply|helm\s+(install|upgrade)|"
                 r"\$\((DC|COMPOSE|DOCKER_COMPOSE|DOCKER-COMPOSE)\)|"
                 r"\$\{?(DC|COMPOSE|DOCKER_COMPOSE)\}?)[^\n]*\bup\b|"
                 r"\bdocker\s+run\b|\bpodman\s+run\b|\./[\w./-]+\.sh\b",
                 recipe):
        return True
    for dep in m.group(1).split():
        if has_up(text, dep, seen, depth + 1):
            return True
    for sub in re.findall(r"\$\(MAKE\)\s+([\w-]+)|\bmake\s+([\w-]+)", recipe):
        name = sub[0] or sub[1]
        if has_up(text, name, seen, depth + 1):
            return True
    return False


def default_goal(text):
    m = re.search(r"^\.DEFAULT_GOAL\s*:?=\s*(\S+)", text, re.M)
    if m:
        return m.group(1)
    for ln in text.splitlines():
        if ln.startswith(("\t", "#", " ")) or not ln.strip():
            continue
        m = re.match(r"^([A-Za-z0-9_.$(){}/-][^:=\s]*)\s*:(?!=)", ln)
        if m and not m.group(1).startswith("."):
            return m.group(1)
    return None


def group_docker(rep, proj):
    rep.section("docker")
    comp = proj.compose
    dockerfiles = [f for f in proj.files if re.search(
        r"(^|/)(Dockerfile|Containerfile)([.-][\w.-]+)?$|\.[Dd]ockerfile$",
        f)]
    containers = bool(comp.files or dockerfiles)
    ko(rep, "a containerization solution (compose file, Dockerfile)",
       containers, "container",
       got=None if containers else "no compose file, no Dockerfile")
    if not containers:
        return
    mk = core.makefile_text(proj.root)
    goal = default_goal(mk) if mk else None
    make_up = bool(mk and goal and has_up(mk, goal))
    scripts = [r for r in proj.texts if r.count("/") == 0 and
               r.endswith(".sh") and re.search(
                   r"docker[ -]compose[^\n]*\bup\b|podman[ -]compose[^\n]*"
                   r"\bup\b", proj.texts[r])]
    if comp.rel:
        at_root = "/" not in comp.rel
        if make_up:
            rep.check(f"one command: make ({goal}) starts the stack", True)
        elif at_root:
            rep.check(f"one command: docker compose up ({comp.rel} at the "
                      "root)", True)
            if mk and goal:
                warn(rep, f"the default rule of the Makefile ({goal}) does "
                     "not start the containers",
                     "make alone should run everything, or the README "
                     "should say docker compose up")
        elif scripts:
            rep.check(f"one command: ./{scripts[0]}", True)
        else:
            warn(rep, f"{comp.rel} is not at the root and no Makefile "
                 "starts it", f"the command is docker compose -f {comp.rel} "
                 "up: say it in the README, or add a Makefile",
                 quote="container")
    else:
        ok = make_up or bool(scripts)
        ko(rep, "one command starts every container", ok, "container",
           got=None if ok else f"{len(dockerfiles)} Dockerfile(s), no "
           "compose file and no Makefile / script that runs them")
    if not comp.rel:
        return
    if comp.error is not None:
        e = comp.error
        warn(rep, f"{comp.rel}:{e.line}: cannot read the YAML ({e.msg})",
             "the compose checks are skipped")
        rep.skip("services, build contexts, Dockerfiles", "YAML not "
                 "understood")
        return
    svcs = comp.services
    ko(rep, f"{comp.rel}: services", bool(svcs), "container",
       where=comp.rel, got=None if svcs else "no services: section")
    for svc in svcs:
        where = loc(comp.rel, svc.line)
        if svc.remote:
            continue
        has = svc.image or svc.context is not None
        if not ko(rep, f"{svc.name}: image or build", bool(has), "container",
                  where=where):
            continue
        if svc.context is None:
            continue
        ctx_ok = svc.context == "" or any(
            f.startswith(svc.context + "/") for f in proj.files)
        if not ko(rep, f"{svc.name}: build context {svc.context or '.'}",
                  ctx_ok, "container", where=loc(comp.rel, svc.kline(
                      "build")), got=None if ctx_ok else "folder not found"):
            continue
        if svc.dockerfile:
            df_ok = svc.dockerfile in proj.fileset
            if not ko(rep, f"{svc.name}: {svc.dockerfile}", df_ok,
                      "container", where=loc(comp.rel, svc.kline("build")),
                      got=None if df_ok else "file not found"):
                continue
        if svc.df_text is not None:
            ins = dockerfile_instrs(svc.df_text)
            froms = [i for i in ins if i[1] == "FROM"]
            ko(rep, f"{svc.name}: Dockerfile starts FROM an image",
               bool(froms) and ins[0][1] in ("FROM", "ARG"), "container",
               where=svc.dockerfile or where)
    # env_file: entries and ${VAR} without a value
    example_vars = {}
    for f in proj.files:
        if os.path.basename(f) == ".env.example":
            example_vars.update(parse_env(proj.texts.get(f, ""))[0])
    for svc in svcs:
        for rel, req, line in svc.env_files:
            if rel in proj.fileset or not req:
                continue
            base = os.path.basename(rel)
            ex = norm_rel(os.path.dirname(rel), base + ".example")
            ex2 = norm_rel(os.path.dirname(rel), ".env.example")
            ok = ex in proj.fileset or (base == ".env" and
                                        ex2 in proj.fileset)
            ko(rep, f"{svc.name}: env_file {rel} (local) has an example",
               ok, "env", where=loc(comp.rel, line),
               got=None if ok else f"{rel} is not in the repository and "
               f"there is no {ex} to create it from")
    if comp.raw is not None:
        used = set()
        for m in re.finditer(r"\$\{([A-Za-z_]\w*)(?::?\?[^}]*)?\}|"
                             r"\$([A-Za-z_]\w*)", comp.text or ""):
            used.add(m.group(1) or m.group(2))
        dflt = {m.group(1) for m in re.finditer(
            r"\$\{([A-Za-z_]\w*):?[-+]", comp.text or "")}
        missing = sorted(v for v in used - dflt if v not in example_vars)
        if missing and example_vars:
            warn(rep, f"{comp.rel} uses variables missing from .env.example: "
                 + cap(missing), "someone who copies .env.example to .env "
                 "cannot start the stack", quote="env")


def group_https(rep, proj):
    rep.section("https")
    comp = proj.compose
    found = tls_signs(proj, list(proj.texts))
    images = [s for s in comp.services if re.search(
        r"(^|/)(caddy|traefik)\b", s.image or "")]
    ok = bool(found or images)
    ko(rep, "HTTPS is set up (certificate / TLS server)", ok, "https",
       got=None if ok else "no nginx ssl_certificate, no https server, no "
       "Caddy, no Traefik TLS found")
    if ok and rep.verbose:
        rep.info("TLS: " + cap([f"{w} ({x})" for w, x in found] +
                               [f"service {s.name} ({s.image})"
                                for s in images], 3))
    # published ports
    for svc in comp.services:
        pub = [(ip, h, c, line) for ip, h, c, line in svc.ports]
        if not pub:
            continue
        files = comp.service_files(svc)
        sv_tls = tls_signs(proj, files) or re.search(
            r"(^|/)(caddy|traefik)\b", svc.image or "") or \
            any(rx.search(json.dumps(svc.node, default=str))
                for rx, _ in TLS_SIGNS)
        confs = [proj.texts[r] for r in files if proj.texts.get(r) and
                 re.search(r"\bserver\s*\{", proj.texts[r]) and
                 re.search(r"\blisten\b", proj.texts[r])]
        plain = {}
        for text in confs:
            plain.update(nginx_plain_ports(text))
        for ip, h, c, line in pub:
            where = loc(comp.rel, line)
            hp = h if h is not None else "random"
            if svc.is_db():
                warn(rep, f"{svc.name}: database port {c} published on the "
                     f"host ({hp})", f"{where}: reachable from the host "
                     "without HTTPS; the backend reaches it on the "
                     "compose network without it", quote="https")
                continue
            if confs and c in plain:
                ko(rep, f"{svc.name}: published port {hp}->{c} is HTTPS",
                   False, "https", where=where,
                   got=f"an nginx server block listens on {c} without ssl "
                   "and does not redirect to https://")
                continue
            if sv_tls:
                rep.check(f"{svc.name}: published port {hp}->{c} with a "
                          "TLS setup", True)
                continue
            warn(rep, f"{svc.name}: port {hp}->{c} published, no TLS setup "
                 "found for this service", f"{where}: a browser or a script "
                 "could reach it in plain HTTP", quote="https")
    # plain URLs in the frontend
    bad = []
    for rel, text in proj.code(proj.is_front):
        for i, ln in enumerate(text.split("\n"), 1):
            s = ln.strip()
            if s.startswith(("//", "*", "#", "<!--")):
                continue
            if re.search(r"\bws://", s) and "wss" not in s:
                bad.append(f"{loc(rel, i)}: ws://")
            elif re.search(r"\bhttp://(localhost|127\.0\.0\.1|0\.0\.0\.0|"
                           r"\$\{)", s):
                m = re.search(r"http://[^\s'\"`)]*", s)
                bad.append(f"{loc(rel, i)}: {m.group(0)[:50]}")
    for f in proj.files:
        if os.path.basename(f).startswith(".env"):
            for k, v in parse_env(proj.texts.get(f, ""))[0].items():
                if re.match(r"(VITE_|NEXT_PUBLIC_|REACT_APP_|NUXT_PUBLIC_|"
                            r"PUBLIC_|VUE_APP_)", k) and \
                        re.match(r"(http|ws)://", v):
                    bad.append(f"{f}: {k}={v[:40]}")
    if bad:
        warn(rep, f"plain http:// or ws:// URLs in the frontend "
             f"({len(bad)})", "\n".join(bad[:6]) + "\nthe browser must "
             "reach the backend with https:// and wss://", quote="https")


EXAMPLE_ENV_RE = re.compile(r"(?i)(example|sample|template|dist|defaults?|"
                            r"tpl)$")
PASS_KEY_RE = re.compile(r"PASS|PWD|SECRET|TOKEN|(^|_)KEY$|API_?KEY|"
                         r"CLIENT_SECRET|PRIVATE", re.I)
KEY_FORMATS = [
    (re.compile(r"\bs-s4t2ud-[0-9a-f]{40,}"), "42 intra API secret"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AWS access key"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}"), "GitHub token"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{40,}"), "GitHub token"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{20,}"), "Slack token"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), "Google API key"),
    (re.compile(r"\bGOCSPX-[A-Za-z0-9_-]{24,}"), "Google OAuth secret"),
    (re.compile(r"\bsk-(proj-|ant-)?[A-Za-z0-9_-]{32,}"),
     "OpenAI / Anthropic key"),
    (re.compile(r"\b[sr]k_live_[0-9A-Za-z]{20,}"), "Stripe live key"),
    (re.compile(r"\bSG\.[A-Za-z0-9_-]{22}\.[A-Za-z0-9_-]{43}\b"),
     "SendGrid key"),
]
PRIVATE_KEY_RE = re.compile(r"-----BEGIN (RSA |EC |DSA |OPENSSH |ENCRYPTED "
                            r")?PRIVATE KEY-----")


def is_pass_key(key):
    k = key.upper()
    return bool(PASS_KEY_RE.search(k)) and not k.endswith(
        ("_FILE", "_PATH", "_URL", "_HOST", "_PORT", "_NAME", "_ALGORITHM",
         "_EXPIRES_IN", "_EXPIRATION", "_LENGTH", "_TTL"))


def literal_secret(value):
    """A value written as is (no $VAR, no placeholder)."""
    if value is None:
        return False
    v = str(value).strip().strip("\"'")
    if not v or "$" in v or v.startswith("/run/secrets"):
        return False
    if v.lower() in ("yes", "no", "true", "false", "on", "off", "0", "1",
                     "null", "none", "changeme", "change_me", "secret",
                     "password", "xxx"):
        return False
    if re.fullmatch(r"<[^>]*>|\[[^\]]*\]|\{[^}]*\}|x+|\*+|\.+|_+|-+", v,
                    re.I):
        return False
    if re.fullmatch(r"(your|my|change|replace|put|insert|enter|example|"
                    r"dummy|fake|placeholder)[\w.-]*", v, re.I):
        return False
    return True


def group_credentials(rep, proj):
    rep.section("credentials")
    mode = proj.git["mode"]
    examples = [f for f in proj.files
                if os.path.basename(f) == ".env.example"]
    others = [f for f in proj.files if re.fullmatch(
        r"\.env\.(sample|template|dist|tpl|defaults?)|(example|sample)\.env|"
        r"env\.example|\.env-example|\.env_example",
        os.path.basename(f))]
    if examples:
        rep.check(".env.example: " + cap(examples, 3), True)
    elif others:
        warn(rep, f"{others[0]}: the subject names it .env.example",
             quote="env")
    else:
        ko(rep, ".env.example file", False, "env",
           got="no .env.example in the repository")
    if mode == "none":
        rep.skip("files pushed to git", "not a git repository: cannot tell "
                 "what is pushed")
    # tracked .env files
    tracked_env = [f for f in proj.tracked_files()
                   if os.path.basename(f).startswith(".env") and
                   not EXAMPLE_ENV_RE.search(os.path.basename(f)) and
                   os.path.basename(f) not in (".envrc",)]
    for f in tracked_env:
        env = parse_env(proj.texts.get(f, ""))[0]
        creds = [k for k, v in env.items() if is_pass_key(k) and
                 literal_secret(v)]
        base = os.path.basename(f)
        if base in (".env", ".env.local") or base.endswith(".local") or \
                creds:
            ko(rep, f"{f} is not in git", False, "env", where=f,
               got="tracked by git" + (f" ({cap(creds, 4)})" if creds
                                       else ""),
               hint="git rm --cached it, add it to .gitignore, and change "
               "the credentials it held")
        else:
            warn(rep, f"{f} is tracked by git (no credential in it)",
                 quote="env")
    # .env ignored by git
    want = {".env"} | {norm_rel(os.path.dirname(f), ".env")
                       for f in examples}
    for svc in proj.compose.services:
        for rel, _, _ in svc.env_files:
            if os.path.basename(rel).startswith(".env"):
                want.add(rel)
    want = {w for w in want if not proj.tracked(w)}
    if want:
        ign = proj.ignored(sorted(want))
        bad = [w for w, ok in ign.items() if not ok]
        ko(rep, ".env ignored by git: " + cap(sorted(want), 3), not bad,
           "env", got=None if not bad else "not ignored: " + cap(bad),
           hint="add .env to .gitignore" if bad else None)
    # .env.example with real secrets
    for f in examples:
        env = parse_env(proj.texts.get(f, ""))[0]
        real = [k for k, v in env.items() if is_pass_key(k)
                and literal_secret(v) and len(v) >= 20 and
                re.search(r"\d", v) and re.search(r"[A-Za-z]", v)]
        if real:
            warn(rep, f"{f}: values that look like real secrets: "
                 + cap(real, 4), "keep placeholders in the example",
                 quote="env")
    # compose: literal credentials
    comp = proj.compose
    found = []
    if comp.raw is not None and proj.tracked(comp.rel) is not False:
        node = comp.raw.get("services")
        for name, s in (node.items() if isinstance(node, YMap) else []):
            if not isinstance(s, YMap):
                continue
            for k, v, line in env_items(s.get("environment")):
                if is_pass_key(k) and literal_secret(v):
                    found.append(f"{loc(comp.rel, line)}: {name} {k}")
            b = s.get("build")
            if isinstance(b, YMap):
                for k, v, line in env_items(b.get("args")):
                    if is_pass_key(k) and literal_secret(v):
                        found.append(f"{loc(comp.rel, line)}: {name} build "
                                     f"arg {k}")
        for m in re.finditer(r"\$\{([A-Za-z_]\w*):?-([^}]+)\}",
                             comp.text or ""):
            if is_pass_key(m.group(1)) and literal_secret(m.group(2)):
                found.append(f"{loc(comp.rel, line_at(comp.text, m.start()))}"
                             f": default value of ${{{m.group(1)}}}")
    ko(rep, "no credential written in the compose file", not found, "env",
       got="\n".join(found[:6]) or None,
       hint="read it from the .env (${VAR}, env_file)" if found else None)
    # well-known key formats in tracked files
    keys, pkeys = [], []
    for rel, text in proj.texts.items():
        tracked = proj.tracked(rel)
        base = os.path.basename(rel)
        if tracked is False or (tracked is None and base.startswith(".env")
                                and not EXAMPLE_ENV_RE.search(base)):
            continue        # a local .env is where the keys belong
        for rx, what in KEY_FORMATS:
            m = rx.search(text)
            if m:
                keys.append(f"{loc(rel, line_at(text, m.start()))}: {what}")
                break
        m = PRIVATE_KEY_RE.search(text)
        if m:
            pkeys.append(rel)
    ko(rep, "no API key / token in the files pushed", not keys, "env",
       got="\n".join(keys[:6]) or None)
    if pkeys:
        warn(rep, "private key in the repository: " + cap(pkeys, 4),
             "generate the certificate when the container starts (or keep "
             "it out of git)", quote="env")
    # secrets written in the code
    rx = re.compile(
        r"(?i)\b(jwt_?secret|secret_?key|session_?secret|cookie_?secret|"
        r"api_?key|client_?secret|token_?secret|db_?pass(word)?|"
        r"database_?password|postgres_?password|mysql_?password|"
        r"private_?key|encryption_?key)['\"]?\s*[:=]\s*['\"`]"
        r"([^'\"`\s]{6,})['\"`]")
    fb = re.compile(
        r"(process\.env\.|os\.environ\.get\(\s*['\"]|os\.getenv\(\s*['\"]|"
        r"config\(\s*['\"]|env\(\s*['\"])"
        r"(\w*(SECRET|PASSWORD|PASS|API_KEY|TOKEN|PRIVATE)\w*)['\"]?\s*"
        r"(\|\||\?\?|,|\bor\b)\s*['\"`]([^'\"`\s]{4,})['\"`]", re.I)
    code_hits = []
    for rel, text in proj.code(lambda r: r.endswith(JS_EXT + SERVER_EXT)):
        for m in rx.finditer(text):
            if literal_secret(m.group(3)) and not re.search(
                    r"process\.env|getenv|environ", m.group(0)):
                code_hits.append(f"{loc(rel, line_at(text, m.start()))}: "
                                 f"{m.group(1)}")
        for m in fb.finditer(text):
            if literal_secret(m.group(5)):
                code_hits.append(f"{loc(rel, line_at(text, m.start()))}: "
                                 f"fallback value for {m.group(2)}")
    if code_hits:
        warn(rep, f"secrets written in the code ({len(code_hits)})",
             "\n".join(code_hits[:6]) + "\nread them from the environment "
             "only, with no default value", quote="env")


SQL_RES = [
    re.compile(r"(?i)\b(query|execute|exec|raw|run|all|get|prepare|"
               r"\$queryRawUnsafe|\$executeRawUnsafe|queryRawUnsafe|"
               r"executeRawUnsafe|unsafe)\s*\(\s*`[^`]*\b(SELECT|INSERT|"
               r"UPDATE|DELETE)\b[^`]*\$\{"),
    re.compile(r"(?i)\b(query|execute|exec|raw|run|all|get|prepare)\s*\(\s*"
               r"['\"][^'\"]*\b(SELECT|INSERT|UPDATE|DELETE)\b[^'\"]*['\"]"
               r"\s*\+"),
    re.compile(r"(?i)\b(execute|executemany|raw|exec)\s*\(\s*f['\"][^'\"]*"
               r"\b(SELECT|INSERT|UPDATE|DELETE)\b[^'\"]*\{"),
    re.compile(r"(?i)\b(execute|executemany|raw)\s*\(\s*['\"][^'\"]*\b"
               r"(SELECT|INSERT|UPDATE|DELETE)\b[^'\"]*['\"]\s*(%\s*[(\w]|"
               r"\.format\()"),
    re.compile(r"\$queryRawUnsafe|\$executeRawUnsafe|\.unsafe\(\s*`"),
]
XSS_RES = [
    (re.compile(r"dangerouslySetInnerHTML"), "dangerouslySetInnerHTML"),
    (re.compile(r"\.(innerHTML|outerHTML)\s*\+?=\s*(?![`'\"][^`'\"$]*"
                r"[`'\"]\s*;?\s*$)", re.M), "innerHTML ="),
    (re.compile(r"\bv-html\s*="), "v-html"),
    (re.compile(r"\{@html\b"), "{@html}"),
    (re.compile(r"\[innerHTML\]\s*="), "[innerHTML]"),
    (re.compile(r"bypassSecurityTrust\w+"), "bypassSecurityTrust"),
    (re.compile(r"\bdocument\.write\s*\("), "document.write"),
    (re.compile(r"\binsertAdjacentHTML\s*\("), "insertAdjacentHTML"),
    (re.compile(r"\|\s*safe\b|\bmark_safe\s*\(|\{\{\{"), "unescaped "
                                                         "template output"),
    (re.compile(r"(?<![\w.])eval\s*\("), "eval("),
]
SANITIZE_RE = re.compile(r"DOMPurify|sanitize|xss\(|escapeHtml|"
                         r"escape_html|bleach|purify", re.I)


def group_app(rep, proj):
    rep.section("app")
    back_deps = proj.deps({"back"})
    front_deps = proj.deps({"front"})
    all_deps = proj.deps()
    back_code = list(proj.code(proj.is_back))
    front_code = list(proj.code(proj.is_front))
    # sign up / log in
    auth = [r for r, t in back_code + front_code
            if re.search(r"sign.?up|register", t, re.I)
            and re.search(r"log.?in|sign.?in", t, re.I)]
    if not auth:
        warn(rep, "no sign up / log in code found",
             "looked for signup / register and login / signin in the "
             "code", quote="auth")
    # hashed passwords
    hashing = sorted(all_deps & HASH_DEPS)
    if not hashing:
        for rel, text in back_code:
            if re.search(r"\b(scrypt|scryptSync|pbkdf2|pbkdf2Sync|"
                         r"password_hash|generate_password_hash|"
                         r"make_password|has_secure_password|"
                         r"Bun\.password|BCrypt|Argon2|PasswordHasher|"
                         r"bcrypt)\b", text):
                hashing = [rel]
                break
    if hashing:
        rep.check("password hashing: " + cap(hashing, 3), True)
    else:
        warn(rep, "no password hashing found (bcrypt, argon2, scrypt...)",
             "a framework may hash for you: check that the database never "
             "holds a password as it was typed", quote="hash")
    weak = []
    for rel, text in back_code:
        for m in re.finditer(r"(?i)(createHash\(\s*['\"](md5|sha1|sha256|"
                             r"sha512)['\"]\s*\)\s*\.update\([^)]*pass|"
                             r"hashlib\.(md5|sha1|sha256|sha512)\([^)]*pass|"
                             r"\bmd5\([^)]*pass)", text):
            weak.append(loc(rel, line_at(text, m.start())))
    if weak:
        warn(rep, "password hashed with a fast hash (md5 / sha)",
             cap(weak, 4) + "\nuse bcrypt, argon2 or scrypt (salted, slow)",
             quote="hash")
    # validation
    # the dependencies of the backend packages (all of them when no package
    # is known as a backend: a frontend zod says nothing about the backend)
    has_back_pkg = any("back" in p.roles for p in proj.pkgs)
    bv = sorted((back_deps if has_back_pkg else all_deps) & BACK_VALID)
    if not bv:
        for rel, text in back_code:
            if re.search(r"\bschema\s*:\s*\{\s*(body|querystring|params)|"
                         r"ValidationPipe|@IsEmail|@IsString|BaseModel\)|"
                         r"forms\.Form|serializers\.|validates?\s",
                         text):
                bv = [rel]
                break
    if bv:
        rep.check("backend validation: " + cap(bv, 3), True)
    else:
        warn(rep, "no input validation found in the backend",
             "no zod / joi / class-validator / pydantic / schema...",
             quote="validate")
    fv = sorted(front_deps & FRONT_VALID)
    if not fv:
        for rel, text in front_code:
            if re.search(r"<input[^>]*\b(required|pattern=|minlength=|"
                         r"maxlength=|min=|max=)|\btype=[\"']email|"
                         r"\b(required|minLength|maxLength|pattern)\s*[=:]"
                         r"|setCustomValidity|checkValidity|"
                         r"reportValidity", text, re.I):
                fv = [rel]
                break
    if fv:
        rep.check("frontend validation: " + cap(fv, 3), True)
    else:
        warn(rep, "no form validation found in the frontend",
             "no required / pattern attributes, no form library",
             quote="validate")
    # SQL built from strings
    sql = []
    for rel, text in back_code:
        for rx in SQL_RES:
            for m in rx.finditer(text):
                sql.append(loc(rel, line_at(text, m.start())))
    if sql:
        warn(rep, f"SQL built from strings ({len(sql)}): injection?",
             cap(sorted(set(sql)), 6) + "\nuse parameters ($1, ?) or the "
             "ORM", quote="validate")
    # XSS sinks
    xss = []
    for rel, text in front_code + back_code:
        if SANITIZE_RE.search(text):
            continue
        for rx, what in XSS_RES:
            m = rx.search(text)
            if m:
                xss.append(f"{loc(rel, line_at(text, m.start()))}: {what}")
    if xss:
        warn(rep, f"HTML inserted without sanitizing ({len(xss)}): XSS?",
             "\n".join(xss[:6]) + "\nescape it, or sanitize it (DOMPurify)",
             quote="validate")
    # styling
    css = sorted(all_deps & CSS_DEPS)
    if not css:
        for rel, text in proj.texts.items():
            if rel.endswith((".html", ".htm")) and re.search(
                    r"bootstrap|tailwind|bulma|foundation|materialize|"
                    r"pico\.css|uikit", text, re.I):
                css = [rel]
                break
    sheets = [f for f in proj.files if f.lower().endswith(
        (".css", ".scss", ".sass", ".less", ".styl"))]
    if css:
        rep.check("styling: " + cap(css, 3), True)
    elif sheets:
        warn(rep, "no CSS framework found: plain CSS (" + cap(sheets, 2)
             + ")", "plain CSS is a styling solution of your choice: up to "
             "the evaluator", quote="css")
    else:
        inline = any(re.search(r"\bstyle\s*=|<style\b|className=", t)
                     for _, t in front_code)
        if inline:
            warn(rep, "no CSS framework and no stylesheet: inline styles "
                 "only", quote="css")
        else:
            ko(rep, "a CSS framework or styling solution", False, "css",
               got="no styling library, no .css file, no style")
    # database schema
    schema = [f for f in proj.files if re.search(
        r"(^|/)schema\.prisma$|(^|/)migrations?/|\.sql$|(^|/)models?(\.py|/)|"
        r"(^|/)entit(y|ies)/|\.entity\.ts$|\.model\.(ts|js)$|"
        r"(^|/)schemas?/|drizzle|(^|/)db/schema", f, re.I)
        and not TEST_RE.search(f)]
    if not schema:
        for rel, text in back_code:
            if re.search(r"\bCREATE TABLE\b|@Entity\(|sequelize\.define|"
                         r"new (mongoose\.)?Schema\(|models\.Model\)|"
                         r"declarative_base|pgTable\(|sqliteTable\(",
                         text, re.I):
                schema = [rel]
                break
    if schema:
        rep.check("database schema: " + cap(schema, 2), True)
    else:
        warn(rep, "no database schema found (models, migrations, "
             "schema.prisma, CREATE TABLE...)", quote="schema")
    # console
    cons = []
    for rel, text in front_code:
        for m in re.finditer(r"\bconsole\.(error|warn)\s*\(", text):
            cons.append(f"{loc(rel, line_at(text, m.start()))}: "
                        f"console.{m.group(1)}")
    if cons:
        warn(rep, f"console.error / console.warn in the frontend "
             f"({len(cons)})", "\n".join(cons[:5]) + "\nthe evaluator "
             "looks at the console: show errors in the page instead",
             quote="console")
    # responsive: the viewport of the HTML entry points
    pages = [r for r in proj.texts if os.path.basename(r) == "index.html"
             and proj.is_front(r) and not TEST_RE.search(r)]
    for r in pages:
        if not re.search(r"<meta[^>]+name\s*=\s*[\"']viewport", proj.texts[r],
                         re.I):
            warn(rep, f"{r}: no <meta name=\"viewport\">",
                 "without it, phones render the desktop layout",
                 quote="responsive")


def module_evidence(proj):
    """{module key: (found, what is looked for)} for the modules whose code
    leaves a clear trace."""
    deps = proj.deps()
    images = " ".join((s.image or "") + " " + s.name + " " +
                      (s.df_text or "")[:2000]
                      for s in proj.compose.services).lower()
    paths = "\n".join(proj.files).lower()
    code = None

    def in_code(rx):
        nonlocal code
        if code is None:
            code = "\n".join(t for r, t in proj.texts.items()
                             if not r.endswith((".md", ".txt")))
        return re.search(rx, code, re.I) is not None

    def has(*names):
        return any(n in deps for n in names)
    ev = {
        "fw_front": (bool(deps & FRONT_FW), "a frontend framework"),
        "fw_back": (bool(deps & (BACK_FW | FULLSTACK | PY_BACK)),
                    "a backend framework"),
        "orm": (bool(deps & ORM_DEPS), "an ORM in the dependencies"),
        "realtime": (has("socket.io", "socket.io-client", "ws",
                         "@nestjs/websockets", "@fastify/websocket",
                         "channels", "python-socketio", "flask-socketio",
                         "websockets", "pusher", "ably") or
                     in_code(r"new WebSocket\(|EventSource\("),
                     "WebSocket / socket.io"),
        "oauth": (has("passport-42", "passport-oauth2", "passport-google-"
                      "oauth20", "passport-github2", "next-auth",
                      "@auth/core", "authlib", "social-auth-app-django",
                      "django-allauth", "simple-oauth2", "openid-client",
                      "@fastify/oauth2", "arctic", "better-auth") or
                  in_code(r"oauth/authorize|api\.intra\.42\.fr|"
                          r"accounts\.google\.com/o/oauth2|"
                          r"github\.com/login/oauth"), "an OAuth flow"),
        "twofa": (has("otplib", "speakeasy", "pyotp", "otpauth",
                      "node-2fa", "django-otp", "@otplib/core",
                      "qrcode") or in_code(r"\btotp\b|authenticator"),
                  "a TOTP / 2FA library"),
        "three_d": (has("three", "@react-three/fiber", "babylonjs",
                        "@babylonjs/core", "playcanvas"), "three.js / "
                                                          "Babylon.js"),
        "pwa": (bool(re.search(r"manifest\.(json|webmanifest)", paths)) and
                (has("vite-plugin-pwa", "next-pwa", "workbox-webpack-plugin",
                     "@angular/service-worker", "@ducanh2912/next-pwa")
                 or bool(re.search(r"(^|/)(sw|service-?worker)\.(js|ts)",
                                   paths))), "a manifest and a service "
                                             "worker"),
        "elk": (all(x in images for x in ("elasticsearch", "logstash",
                                          "kibana")),
                "elasticsearch, logstash and kibana services"),
        "monitoring": (all(x in images for x in ("prometheus", "grafana")),
                       "prometheus and grafana services"),
        "waf": (("modsecurity" in images or in_code(r"modsecurity")) and
                "vault" in images, "ModSecurity and a Vault service"),
        "blockchain": (bool(re.search(r"\.sol$", paths, re.M)) or
                       has("hardhat", "ethers", "web3"),
                       "Solidity contracts"),
        "icp": ("dfx.json" in paths, "a dfx.json"),
        "ssr": (bool(deps & FULLSTACK) or has("@angular/ssr",
                                              "@nguniversal/express-engine",
                                              "vite-plugin-ssr", "vike"),
                "an SSR framework"),
        "llm": (has("openai", "@anthropic-ai/sdk", "anthropic",
                    "@google/generative-ai", "@google/genai", "ollama",
                    "langchain", "@langchain/core", "transformers",
                    "groq-sdk", "@mistralai/mistralai", "ai") or
                in_code(r"/api/generate|/v1/chat/completions"),
                "an LLM client"),
        "i18n": (has("i18next", "react-i18next", "vue-i18n",
                     "@ngx-translate/core", "svelte-i18n", "next-intl",
                     "react-intl", "@lingui/core", "next-i18next",
                     "typesafe-i18n", "@angular/localize", "i18n-js",
                     "django") or in_code(r"\bi18n\b|gettext"),
                 "an i18n library"),
        "public_api": (in_code(r"x-api-key|api[_-]?key") and
                       (has("express-rate-limit", "@fastify/rate-limit",
                            "@nestjs/throttler", "slowapi",
                            "django-ratelimit", "rate-limiter-flexible",
                            "flask-limiter") or
                        in_code(r"rate.?limit")),
                       "an API key check and rate limiting"),
        "upload": (has("multer", "@fastify/multipart", "busboy",
                       "formidable", "python-multipart", "express-"
                       "fileupload", "@nestjs/platform-express") or
                   in_code(r"multipart/form-data|type=[\"']file"),
                   "file upload handling"),
        "microservices": (len([s for s in proj.compose.services
                               if s.context is not None]) >= 3,
                          "several services built from the repository"),
        "analytics": (has("chart.js", "react-chartjs-2", "recharts", "d3",
                          "echarts", "apexcharts", "plotly.js", "victory",
                          "@nivo/core", "highcharts", "vue-chartjs",
                          "chartist"), "a chart library"),
    }
    return ev


def locale_codes(proj):
    """Languages of the translation files (en, fr, es...)."""
    codes = set()
    for f in proj.files:
        low = f.lower()
        if not re.search(r"(^|/)(locales?|i18n|translations?|langs?|"
                         r"messages|lang)(/|$)", low) and \
                not re.search(r"(^|/)(locales?|i18n)\.", low):
            continue
        for seg in re.split(r"[/._-]", low):
            if re.fullmatch(r"[a-z]{2}", seg) and seg not in (
                    "js", "ts", "py", "md", "db", "ui", "id", "io", "rc"):
                codes.add(seg)
    return codes


def group_modules(rep, proj):
    rep.section("modules")
    text = proj.readme
    if text is None:
        ko(rep, "14 points of modules", False, "points",
           got="no README.md: the modules are listed there",
           hint=f'"{Q["r_modules"]}"')
        return
    secs = md_sections(text)
    sec = find_section(secs, r"\bmodules?\b")
    if sec is None:
        ko(rep, "14 points of modules", False, "points",
           got="no Modules section in README.md",
           hint=f'"{Q["r_modules"]}"')
        return
    entries, declared = parse_modules(sec.numbered())
    low = sec.body.lower()
    if re.search(r"\b7 major|seven major|two minor modules?\s+(=|equal|"
                 r"count as|are worth)|25 ?%|minor modules? (=|count as|are "
                 r"worth) half", low):
        rep.old_subject("modules counted as 7 Major (two Minor = one "
                        "Major): the subject asks for 14 points, Major = 2, "
                        "Minor = 1")
    if not entries:
        if declared is not None:
            warn(rep, "the module list is not understood: no line labelled "
                 "Major / Minor", f"README.md:{sec.start + 1}: write each "
                 "module with Major or Minor next to it")
            ko(rep, f"14 points of modules (README says {declared})",
               declared >= 14, "points", where=f"README.md:{sec.start + 1}")
        else:
            ko(rep, "14 points of modules", False, "points",
               where=f"README.md:{sec.start + 1}",
               got="no module labelled Major or Minor (or with its points) "
               "in the Modules section", hint=f'"{Q["r_modules"]}"')
        return
    # one entry per module of the subject (a summary table lists them
    # again), one per name for the others
    seen, uniq = set(), []
    for e in entries:
        k = e.key if e.key and e.key != "custom" else \
            re.sub(r"\W+", "", e.name.lower())[:30]
        if k in seen:
            continue
        seen.add(k)
        uniq.append(e)
    entries = uniq
    readme_total = sum(2 if e.type == "major" else 1 for e in entries)
    real = 0
    for e in entries:
        typ = e.official or e.type
        real += 2 if typ == "major" else 1
    majors = sum(1 for e in entries if (e.official or e.type) == "major")
    minors = len(entries) - majors
    listing = "\n".join(
        f"{loc('README.md', e.line)}: {(e.official or e.type).title()} "
        f"{e.name[:50]}" + (f"  [{MODULE_TITLE[e.key]}]"
                            if e.key and e.key != "custom" else "")
        for e in entries)
    if rep.verbose:
        for ln in listing.splitlines():
            rep.info(ln)
    for e in entries:
        if e.official and e.official != e.type:
            ko(rep, f"{e.name[:40]}: {e.type.title()} in the README",
               False, "worth", where=loc("README.md", e.line),
               expected=f"{e.official.title()} "
               f"({MODULE_TITLE[e.key]})",
               hint="counted as the subject says")
        typ = e.official or e.type
        if e.points is not None and e.points != (2 if e.type == "major"
                                                 else 1):
            ko(rep, f"{e.name[:40]}: {e.type.title()} worth {e.points} "
               "points in the README", False, "worth",
               where=loc("README.md", e.line),
               expected=f"{2 if typ == 'major' else 1}")
    ok = real >= 14 and (declared is None or declared >= 14)
    ko(rep, f"14 points of modules: {majors} Major + {minors} Minor = "
       f"{real}", ok, "points", where=f"README.md:{sec.start + 1}",
       got=None if ok else (f"{real} points" if real < 14 else
                            f"the README says {declared}"),
       hint=None if ok or rep.verbose else listing)
    if declared is not None and declared != readme_total:
        warn(rep, f"the README says {declared} points, its list adds up "
             f"to {readme_total}", None if rep.verbose or not ok else
             "read here:\n" + listing, quote="r_modules")
    keys = {e.key for e in entries if e.key}
    # dependencies
    if "ssr" in keys and "icp" in keys:
        ko(rep, "SSR and ICP are not both claimed", False, "ssr_icp")
    if "web_game" not in keys:
        need = [MODULE_TITLE[k] for k in GAME_DEPS if k in keys]
        if need:
            warn(rep, "game modules without the 'web-based game' module: "
                 + cap(need, 4), quote="game_dep")
        if "game_stats" in keys:
            warn(rep, "Game statistics without the 'web-based game' module",
                 quote="stats_dep")
    if "adv_chat" in keys and "interact" not in keys:
        warn(rep, "Advanced chat without the 'User interaction' module "
             "(basic chat)", quote="chat_dep")
    if "fw_both" in keys and keys & {"fw_front", "fw_back"}:
        warn(rep, "a framework Minor next to the 'frontend and backend' "
             "Major: the Major already covers both", quote="worth")
    if "custom" in keys and not re.search(r"\bwhy\b|justif|chose|"
                                          r"challeng|value", low):
        warn(rep, "a module of choice without a justification",
             "why you chose it, what technical challenges it addresses, "
             "how it adds value, why it deserves its type",
             quote="custom")
    if "browsers" in keys:
        names = {b for b in ("firefox", "safari", "edge", "opera", "brave",
                             "vivaldi", "chromium") if b in text.lower()}
        if len(names) < 2:
            warn(rep, "Support for additional browsers: the README names "
                 f"{len(names)} other browser(s)", "at least 2 additional "
                 "browsers, with their limitations", quote="browsers")
    if "i18n" in keys:
        codes = locale_codes(proj)
        if codes and len(codes) < 3:
            warn(rep, f"multiple languages: {len(codes)} translation(s) "
                 f"found ({', '.join(sorted(codes))})", quote="i18n")
    ev = module_evidence(proj)
    for e in entries:
        if e.key in ev and not ev[e.key][0]:
            warn(rep, f"{MODULE_TITLE[e.key]}: no trace of "
                 f"{ev[e.key][1]} in the repository",
                 f"README.md:{e.line}", quote="functional")


def group_readme(rep, proj):
    rep.section("readme")
    if not core.check_readme(rep, proj.root):
        return
    text = proj.readme or ""
    secs = md_sections(text)
    found = {}
    for name, rx in README_SECTIONS:
        s = find_section(secs, rx)
        found[name] = s
        ko(rep, f'"{name}" section', s is not None, "r_sections",
           expected=name if s is None else None)
    logins, sure = team_logins(text)
    if logins and sure:
        n = len(logins)
        ko(rep, f"team of 4-5 on the first line: {n} login(s)",
           4 <= n <= 5, "team", got=None if 4 <= n <= 5 else
           ", ".join(logins))
    elif logins:
        warn(rep, "the first line does not read as logins: "
             + ", ".join(logins)[:100], quote="team")
    team = found.get("Team Information")
    if team is not None and logins and sure:
        miss = [x for x in logins if not mentions(team.body, x)]
        ko(rep, "every member in Team Information", not miss, "r_team",
           got="missing: " + ", ".join(miss) if miss else None)
    scope = team.body if team is not None else text
    # the long names in any case, the abbreviations in capitals only
    for role, long, short in (("Product Owner", r"product owner",
                               r"\bPO\b"),
                              ("Project Manager / Scrum Master",
                               r"project manager|scrum master", r"\bPM\b"),
                              ("Technical Lead / Architect",
                               r"tech(nical)?[\s-]*lead|architect",
                               r"\bTL\b")):
        ok = re.search(long, scope, re.I) is not None or \
            re.search(short, scope) is not None
        ko(rep, f"role {role} assigned", ok, "roles",
           where="Team Information" if team is not None else "README.md")
    contrib = found.get("Individual Contributions")
    if contrib is not None and logins and sure:
        miss = [x for x in logins if not mentions(contrib.body, x)]
        ko(rep, "every member in Individual Contributions", not miss,
           "r_contrib", got="missing: " + ", ".join(miss) if miss else None)
    mods = found.get("Modules")
    if mods is not None and logins and sure and \
            not any(mentions(mods.body, x) for x in logins):
        warn(rep, "Modules: no team member named", quote="r_who_mod")
    feats = found.get("Features List")
    if feats is not None and logins and sure and \
            not any(mentions(feats.body, x) for x in logins):
        warn(rep, "Features List: no team member named",
             quote="r_who_feat")
    pm = found.get("Project Management")
    if pm is not None:
        tools = re.search(r"github (issues|projects)|trello|jira|notion|"
                          r"linear|clickup|asana|kanban|taiga|youtrack|"
                          r"gitlab|monday", pm.body, re.I)
        chans = re.search(r"discord|slack|teams|whatsapp|telegram|signal|"
                          r"matrix|mattermost|messenger|element|zulip|"
                          r"meet|zoom|in person", pm.body, re.I)
        if not (tools and chans):
            warn(rep, "Project Management: no "
                 + ("tool" if not tools else "communication channel")
                 + " named", quote="r_pm")
    stack = found.get("Technical Stack")
    if stack is not None and not re.search(
            r"postgres|mysql|maria|sqlite|mongo|redis|database|\bdb\b",
            stack.body, re.I):
        warn(rep, "Technical Stack: no database named", quote="r_db")
    instr = find_section(secs, r"instruction|getting started|"
                               r"installation|usage|how to run|setup")
    if instr is not None:
        body = instr.body
        miss = []
        if not re.search(r"\.env", body):
            miss.append(".env setup")
        if not re.search(r"\bmake\b|docker[ -]compose|podman", body):
            miss.append("the command that starts the stack")
        if not re.search(r"prerequisite|requirement|install|docker",
                         body, re.I):
            miss.append("prerequisites")
        if miss:
            warn(rep, "Instructions: nothing about " + ", ".join(miss),
                 quote="r_instr")
    en, other, words = language_counts(text)
    english = not (words >= 80 and other > en and other >= 20)
    ko(rep, "README written in English", english, "r_english",
       got=None if english else f"{other} common words of another "
       f"language for {en} English ones")


def norm_name(s):
    return re.sub(r"\s+", " ", s.strip().lower())


def group_git(rep, proj):
    rep.section("git")
    mode = proj.git["mode"]
    if mode != "git":
        rep.skip("git history", "not a git repository" if mode == "none"
                 else "a copy of the last commit has no history", count=2)
        return
    commits = [c for c in proj.git["commits"]
               if not re.search(r"\[bot\]|dependabot|github-actions",
                                c.name + c.email, re.I)]
    if not commits:
        rep.skip("git history", "no commit yet", count=2)
        return
    # one author per name / email (union of the two)
    parent = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for c in commits:
        a, b = find("n:" + norm_name(c.name)), find("e:" + c.email.lower())
        parent[a] = b
    groups = {}
    for c in commits:
        groups.setdefault(find("e:" + c.email.lower()), []).append(c)
    authors = sorted(groups.values(), key=len, reverse=True)
    names = [f"{g[0].name} ({len(g)})" for g in authors]
    logins, sure = team_logins(proj.readme or "")
    need = max(4, len(logins)) if sure else 4
    shallow = proj.git["shallow"]
    if shallow:
        rep.info("shallow clone: the history is incomplete")
    ok = len(authors) >= need
    if ok or not shallow:
        ko(rep, f"commits from all team members: {len(authors)} author(s)",
           ok, "git_all", expected=f"at least {need}" if not ok else None,
           got=None if ok else cap(names, 8),
           hint=None if ok else f'"{Q["team"]}"')
    else:
        warn(rep, f"{len(authors)} author(s) in a shallow clone",
             quote="git_all")
    if rep.verbose:
        rep.info("authors: " + cap(names, 8))
    if sure:
        lost = [x for x in logins if not any(
            x.lower() in (c.name + " " + c.email.split("@")[0]).lower()
            for g in authors for c in g[:1] + g[-1:])]
        if lost and ok:
            warn(rep, "logins of the README not found in the git authors: "
                 + ", ".join(lost), "fine when the git name is not the "
                 "login; else they have no commit", quote="git_all")
    plain = [c for c in commits if not c.merge]
    vague = [c for c in plain if len(c.subject.strip()) < 4 or re.fullmatch(
        r"(?i)\W*(wip|fix(es|ed)?|update[sd]?|commit|tests?|changes?|"
        r"stuff|misc|tmp|temp|asdf\w*|q?we+|a+|ok|done|save|push|lol|"
        r"oops|merge|first commit|initial commit|init|minor|small fix|"
        r"debug|edit|modif|modifs|maj|[a-z]|\d+)\W*", c.subject.strip())]
    if plain and len(vague) >= 3 and len(vague) * 100 >= 15 * len(plain):
        warn(rep, f"vague commit messages: {len(vague)} of {len(plain)}",
             cap([repr(c.subject[:30]) for c in vague], 5),
             quote="git_msg")
    if len(plain) >= 20 and len(authors) > 1:
        tiny = [g[0].name for g in authors if len(g) * 100 < 5 * len(
            commits)]
        top = len(authors[0]) * 100 // len(commits)
        if top >= 75 or tiny:
            warn(rep, "uneven work distribution: "
                 + cap([f"{g[0].name} {len(g) * 100 // len(commits)}%"
                        for g in authors], 6), quote="git_dist")


def group_repo(rep, proj):
    rep.section("repo")
    core.check_repo(rep, proj.root)
    junk = sorted({f.split("/")[i] for f in proj.tracked_files()
                   for i, seg in enumerate(f.split("/")[:-1])
                   if seg in ("node_modules", ".next", "dist", "coverage",
                              ".nuxt", ".svelte-kit")})
    if junk and proj.git["mode"] == "git":
        warn(rep, "build / dependency folders in git: " + ", ".join(junk),
             "they are rebuilt by the containers")


# --------------------------------------------------------------------------
# live
# --------------------------------------------------------------------------

LOCAL_IPS = ("", "0.0.0.0", "127.0.0.1", "::", "localhost", "::1")


def tcp_open(port, timeout=1.5):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def tls_ctx(version=None):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        if version is not None:
            ctx.minimum_version = version
            ctx.maximum_version = version
            if version < ssl.TLSVersion.TLSv1_2:
                try:
                    ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
                except ssl.SSLError:
                    pass
    return ctx


def tls_try(port, version):
    """(True, version) / (False, reason) / (None, cannot be offered)."""
    try:
        ctx = tls_ctx(version)
    except (ValueError, ssl.SSLError) as exc:
        return None, f"the local OpenSSL cannot offer it ({exc})"
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=4) as s:
            with ctx.wrap_socket(s, server_hostname="localhost") as t:
                return True, t.version()
    except ssl.SSLError as exc:
        text = str(exc)
        if "no protocols available" in text.lower() or \
                "NO_PROTOCOLS_AVAILABLE" in text.upper():
            return None, "the local OpenSSL cannot offer it"
        return False, text[:100]
    except OSError as exc:
        return False, f"connection failed: {exc}"


def dechunk(body):
    out, i = b"", 0
    while i < len(body):
        j = body.find(b"\r\n", i)
        if j < 0:
            break
        try:
            size = int(body[i:j].split(b";")[0], 16)
        except ValueError:
            return body
        if size == 0:
            break
        out += body[j + 2:j + 2 + size]
        i = j + 2 + size + 2
    return out


def http_get(port, path="/", tls=True, host="localhost"):
    """(status, headers, body) or (None, error, '')."""
    req = (f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUser-Agent: 42next\r\n"
           "Accept: */*\r\nAccept-Encoding: identity\r\n"
           "Connection: close\r\n\r\n").encode()
    data = b""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=6) as s:
            conn = tls_ctx().wrap_socket(s, server_hostname="localhost") \
                if tls else s
            try:
                conn.sendall(req)
                while len(data) < 2 << 20:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    data += chunk
            finally:
                if tls:
                    conn.close()
    except (OSError, ssl.SSLError) as exc:
        if not data:
            return None, str(exc)[:100], ""
    head, _, body = data.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    m = re.match(r"HTTP/\S+\s+(\d{3})", lines[0] if lines else "")
    if not m:
        return None, "not an HTTP answer", ""
    headers = {}
    for ln in lines[1:]:
        k, _, v = ln.partition(":")
        headers[k.strip().lower()] = v.strip()
    if "chunked" in headers.get("transfer-encoding", "").lower():
        body = dechunk(body)
    return int(m.group(1)), headers, body.decode("utf-8", "replace")


def docker_services(proj):
    """Running compose services of this project (a set), or None when
    docker cannot tell."""
    if not shutil.which("docker"):
        return None
    fmt = ('{{.Label "com.docker.compose.service"}}\t'
           '{{.Label "com.docker.compose.project.working_dir"}}')
    res = core.run(["docker", "ps", "--format", fmt], timeout=15)
    if res.rc != 0:
        return None
    names = {s.name for s in proj.compose.services}
    want = os.path.basename(os.path.normpath(os.path.join(
        proj.root, proj.compose.dir)))
    running = set()
    for ln in res.out.decode("utf-8", "replace").splitlines():
        svc, _, wd = ln.partition("\t")
        if svc in names and (not wd or os.path.basename(
                wd.replace("\\", "/").rstrip("/")) == want):
            running.add(svc)
    return running


ASSET_RE = re.compile(r"<(script|link|img|iframe|source|audio|video)\b"
                      r"([^>]*)>", re.I)


def page_assets(html):
    """[(tag, url)] of the files a page loads."""
    out = []
    for m in ASSET_RE.finditer(html):
        tag, attrs = m.group(1).lower(), m.group(2)
        key = "href" if tag == "link" else "src"
        u = re.search(rf"\b{key}\s*=\s*[\"']([^\"']+)[\"']", attrs, re.I)
        if not u:
            continue
        if tag == "link":
            rel = re.search(r"\brel\s*=\s*[\"']([^\"']+)[\"']", attrs, re.I)
            rel_v = rel.group(1).lower() if rel else ""
            if re.search(r"canonical|alternate|preconnect|dns-prefetch|"
                         r"prefetch|author|license|help|next|prev", rel_v):
                continue
        out.append((tag, u.group(1).strip()))
    return out


def is_script(tag, url):
    """A file of the page that is JavaScript code."""
    return tag == "script" or bool(re.search(r"\.m?js($|[?#])", url, re.I))


def group_live(rep, proj):
    rep.section("live")
    comp = proj.compose
    override = os.environ.get("NEXT42_TRANS_PORTS")
    ports = []          # (host port, service name, container port)
    if override:
        ports = [(int(p), None, None) for p in override.split(",")
                 if p.strip().isdigit()]
    else:
        for svc in comp.services:
            for ip, h, c, _ in svc.ports:
                if h is not None and ip in LOCAL_IPS:
                    ports.append((h, svc.name, c))
        if not ports:
            ports = [(443, None, None)]
    running = docker_services(proj) if not override else None
    if running is not None and comp.services and not running:
        rep.skip("running stack", "no container of this project is running "
                 "(docker ps): start your stack, then run 42next again")
        return
    opened = [p for p in ports if tcp_open(p[0])]
    if not opened:
        rep.skip("running stack", "nothing answers on localhost:"
                 + ",".join(str(p[0]) for p in ports)
                 + ": start your stack, then run 42next again")
        return
    if running is None and not override:
        rep.info("docker not reachable from here: testing what answers on "
                 "localhost:" + ",".join(str(p[0]) for p in opened))
    elif running:
        rep.info(f"{len(running)} service(s) running: "
                 + ", ".join(sorted(running)))
    site = None
    for port, svc_name, cport in opened:
        who = f"localhost:{port}" + (f" ({svc_name})" if svc_name else "")
        svc = next((s for s in comp.services if s.name == svc_name), None)
        t13 = tls_try(port, ssl.TLSVersion.TLSv1_3)
        t12 = tls_try(port, ssl.TLSVersion.TLSv1_2)
        if t13[0] or t12[0]:
            rep.check(f"{who}: HTTPS (TLS "
                      + "/".join(v for ok, v in (t12, t13) if ok) + ")",
                      True)
            old = []
            for name, ver in (("TLSv1.1", "TLSv1_1"), ("TLSv1", "TLSv1")):
                okx, _ = tls_try(port, getattr(ssl.TLSVersion, ver))
                if okx:
                    old.append(name)
            if old:
                warn(rep, f"{who}: also accepts {' and '.join(old)}",
                     "old TLS versions: not in the subject, Chrome refuses "
                     "them anyway")
            if site is None or port == 443:
                site = port
            continue
        status, headers, _ = http_get(port, "/", tls=False,
                                      host=f"localhost:{port}")
        if status is not None:
            loc_h = headers.get("location", "") if isinstance(headers,
                                                              dict) else ""
            redirect = status in (301, 302, 303, 307, 308) and \
                loc_h.lower().startswith("https://")
            ko(rep, f"{who}: plain HTTP " + ("redirects to HTTPS" if redirect
                                             else "refused"),
               redirect, "https", got=None if redirect else
               f"HTTP {status} served without TLS")
            continue
        old = [n for n, v in (("TLSv1.1", "TLSv1_1"), ("TLSv1", "TLSv1"))
               if tls_try(port, getattr(ssl.TLSVersion, v))[0]]
        if old:
            ko(rep, f"{who}: TLS 1.2 or 1.3", False, "chrome",
               got="only " + " / ".join(old))
            continue
        if svc is not None and svc.is_db():
            warn(rep, f"{who}: database port open on the host",
                 "reachable without HTTPS", quote="https")
        else:
            warn(rep, f"{who}: answers neither HTTPS nor HTTP",
                 f"t13: {t13[1]}", quote="https")
    if site is None:
        return
    live_page(rep, site)


def live_page(rep, port):
    host = "localhost" if port == 443 else f"localhost:{port}"
    path = "/"
    status, headers, body = http_get(port, path, host=host)
    for _ in range(5):
        if status not in (301, 302, 303, 307, 308) or \
                not isinstance(headers, dict):
            break
        where = headers.get("location", "")
        if where.lower().startswith("http://"):
            ko(rep, f"https://{host}/ stays on HTTPS", False, "https",
               got=f"redirects to {where[:60]}")
            return
        m = re.match(r"https://(localhost|127\.0\.0\.1)(:\d+)?(/.*)?$",
                     where, re.I)
        if where.startswith("/"):
            path = where
        elif m:
            if (int(m.group(2)[1:]) if m.group(2) else 443) != port:
                break
            path = m.group(3) or "/"
        else:
            break
        status, headers, body = http_get(port, path, host=host)
    ok = status is not None and status < 400
    ko(rep, f"https://{host}{path} answers", ok, "webapp",
       got=None if ok else (f"HTTP {status}" if status else str(headers)))
    if not ok or not isinstance(headers, dict):
        return
    if "html" not in headers.get("content-type", "html").lower():
        return
    if not re.search(r"<meta[^>]+name\s*=\s*[\"']viewport", body, re.I):
        warn(rep, "the main page has no <meta name=\"viewport\">",
             quote="responsive")
    assets = page_assets(body)
    mixed = [(t, u) for t, u in assets if u.lower().startswith("http://")]
    js = [u for t, u in mixed if is_script(t, u)]
    ko(rep, "no http:// script on the page (mixed content)", not js,
       "console", got=cap(js, 4) or None,
       hint="Chrome blocks it" if js else None)
    other = [u for t, u in mixed if not is_script(t, u)]
    if other:
        warn(rep, "http:// files on the page (mixed content): "
             + cap(other, 4), "not JavaScript code (v1.3): up to the "
             "evaluator", quote="https")
    local = []
    for t, u in assets:
        if u.startswith(("data:", "blob:", "#", "mailto:")):
            continue
        m = re.match(r"(?:https:)?//(localhost|127\.0\.0\.1)(:\d+)?(/.*)?$",
                     u, re.I)
        if m:
            if (int(m.group(2)[1:]) if m.group(2) else 443) == port:
                local.append((t, m.group(3) or "/"))
            continue
        if re.match(r"[a-z]+:|//", u, re.I):
            continue        # another site: never contacted
        base = path.rsplit("/", 1)[0] + "/"
        local.append((t, u if u.startswith("/") else base + u))
    local = list(dict.fromkeys(local))[:20]
    broken, broken_js = [], []
    with futures.ThreadPoolExecutor(8) as pool:
        for (t, u), (st, _, _) in zip(local, pool.map(
                lambda x: http_get(port, x[1], host=host), local)):
            if st is None or st >= 400:
                why = f"HTTP {st}" if st else "no answer"
                (broken_js if is_script(t, u) else broken).append(
                    f"{u} ({why})")
    scripts = [u for t, u in local if is_script(t, u)]
    if scripts:
        ko(rep, f"the {len(scripts)} script(s) of the page load",
           not broken_js, "console", got=cap(broken_js, 4) or None)
    if broken:
        warn(rep, "files of the page that do not load: " + cap(broken, 4),
             "not JavaScript code (v1.3): up to the evaluator",
             quote="console")
    elif local and len(scripts) < len(local):
        rep.check(f"the {len(local) - len(scripts)} other file(s) of the "
                  "page load", True)
    if not re.search(r"<link[^>]+rel\s*=\s*[\"'][^\"']*icon", body, re.I):
        st, _, _ = http_get(port, "/favicon.ico", host=host)
        if st is None or st >= 400:
            rep.info(f"/favicon.ico answers {st or 'nothing'} (Chrome logs "
                     "it; not about the JavaScript code)")


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

ORDER = [("files", group_files), ("docker", group_docker),
         ("https", group_https), ("credentials", group_credentials),
         ("app", group_app), ("modules", group_modules),
         ("readme", group_readme), ("git", group_git),
         ("repo", group_repo), ("live", group_live)]


def run_groups(rep, proj, todo):
    """Run the groups at the same time, print them in the usual order."""
    def background(fn):
        sub = core.Recorder(rep.verbose)
        fn(sub, proj)
        return sub

    pool = futures.ThreadPoolExecutor(max_workers=max(2, min(
        8, os.cpu_count() or 2)))
    try:
        jobs = [pool.submit(background, fn) for _, fn in todo]
        for job in jobs:
            job.result().replay(rep)
    except BaseException:
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    pool.shutdown()


def main():
    args = core.parse_args("ft_transcendence tester (42next)", GROUPS)
    if not os.path.isdir(args.project):
        print(core.red(f"project directory not found: {args.project}"))
        return 2
    core.header("ft_transcendence", args.project, subject="1.3",
                note="the repository is only read; the live group looks at "
                     "a stack that is already running", verbose=args.verbose)
    proj = Project(args.project)
    rep = core.Report(verbose=args.verbose)
    todo = [(g, f) for g, f in ORDER if core.selected(args, g)]
    if args.quick and any(g == "live" for g, _ in todo):
        todo = [(g, f) for g, f in todo if g != "live"]
        run_groups(rep, proj, todo)
        rep.section("live")
        core.quick_skip(rep, "no live checks of the running stack")
    else:
        run_groups(rep, proj, todo)
    return rep.finish()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nstopped (ctrl-c)")
        sys.exit(130)
