"""What docker-compose.yml and .env files say, with line numbers: shared by
the Inception and ft_transcendence testers (stdlib only, no PyYAML)."""

import re


# --------------------------------------------------------------------------
# YAML subset (what docker-compose.yml files use), with line numbers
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
                    sub, mi, _ = interpolate(arg, env)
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
