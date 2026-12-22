#!/usr/bin/env node
'use strict';
// 42next: menu + project detection. The real testing is done by the testers
// in ../testers (one per project, same CLI contract, see testers/common/core.py).

const fs = require('fs');
const path = require('path');
const os = require('os');
const { spawnSync } = require('child_process');

const ROOT = path.resolve(__dirname, '..');
const T = path.join(ROOT, 'testers');
const HOME = os.homedir();
// python3 on Linux / macOS, python or py on Windows
const PY_FOUND = process.env.PYTHON || ['python3', 'python', 'py'].find((c) => spawnSync(c, ['-c', 'import sys; assert sys.version_info >= (3, 9)']).status === 0);
const PY = PY_FOUND || 'python3';
const tty = process.stdout.isTTY && !process.env.NO_COLOR;
// neutral theme: grey text, colour only for OK / KO / WARN.
// Exact colours on truecolor terminals, nearest 256-colour otherwise.
// Windows Terminal (also from WSL), iTerm2, WezTerm, VS Code and VTE
// terminals have it but do not always say so in COLORTERM.
const TRUE = /truecolor|24bit/.test(process.env.COLORTERM || '') || !!process.env.WT_SESSION
  || /^(iTerm\.app|WezTerm|vscode|ghostty)$/.test(process.env.TERM_PROGRAM || '') || +(process.env.VTE_VERSION || 0) >= 3600;
// a light background (COLORFGBG="0;15"): Moulinette in the text colour
const LIGHT = /;(7|15)$/.test(process.env.COLORFGBG || '');
const rgb = (hex, c256) => (TRUE
  ? `38;2;${parseInt(hex.slice(1, 3), 16)};${parseInt(hex.slice(3, 5), 16)};${parseInt(hex.slice(5, 7), 16)}`
  : `38;5;${c256}`);
// accent: the blue of the README badges. The terminal keeps its own
// background: only text (and the selected key) is coloured.
const THEME = { dim: rgb('#8a8a8a', 245), ok: rgb('#4ade80', 78), ko: rgb('#f87171', 203), warn: rgb('#fbbf24', 220), accent: rgb('#4f9dff', 75) };
const col = (c) => (s) => (tty ? `\x1b[${c}m${s}\x1b[0m` : String(s));
const bold = col('1'), dim = col(THEME.dim), green = col(THEME.ok), red = col(THEME.ko), yellow = col(THEME.warn), blue = col(THEME.accent);
// a key in a badge: the selected one dark on blue
const ON_BLUE = `${TRUE ? '48;2;79;157;255' : '48;5;75'};${TRUE ? '38;2;10;22;40' : '38;5;17'};1`;
const badge = (txt, on) => (on ? col(ON_BLUE)(` ${txt} `) : dim(` ${txt} `));
// Moulinette's cream (the text colour where the background may be light:
// 256-colour terminals such as macOS Terminal are white by default), and
// the dark blue of her paw prints
const cream = LIGHT || !TRUE ? (s) => s : col(rgb('#ffe8c7', 223));
const paw = col(rgb('#3a5f99', 61));

// ---------------------------------------------------------------- helpers

// While detect() looks around it asks for hundreds of names in the same few
// folders, and each question is slow on a Windows disk seen from WSL: each
// folder is listed once and each file read once. Only during detect(): the
// rest (watch, the menu...) always sees the disk as it is.
let seen = null;
// null: not looking around, or a folder that cannot be listed (ask the disk)
function listing(d) {
  if (!seen) return null;
  if (!seen.dirs.has(d)) {
    let list = null;
    try { list = fs.readdirSync(d, { withFileTypes: true }); } catch (e) { if (e.code === 'ENOENT' || e.code === 'ENOTDIR') list = []; }
    // low: a disk may ignore the case, so only a name absent in any case is absent
    seen.dirs.set(d, list && { names: list.map((e) => e.name), low: new Set(list.map((e) => e.name.toLowerCase())), by: new Map(list.map((e) => [e.name, e])) });
  }
  return seen.dirs.get(d);
}
// what the listing of its folder says of `p`: an entry, false (absent) or
// null (a link, another case, not listed: ask the disk)
function entry(p) {
  const l = listing(path.dirname(p));
  if (!l) return null;
  const n = path.basename(p);
  if (!l.low.has(n.toLowerCase())) return false;
  const e = l.by.get(n);
  return e && !e.isSymbolicLink() ? e : null;
}
const exists = (d, ...p) => {
  const full = path.join(d, ...p);
  if (!seen || !p.length) return fs.existsSync(full);
  // ex0/main.py: no need to look further when there is no ex0
  const parts = path.join(...p).split(path.sep);
  if (parts.length > 1 && parts[0] !== '..' && entry(path.join(d, parts[0])) === false) return false;
  const e = entry(full);
  return e === null ? fs.existsSync(full) : !!e;
};
const isDir = (p) => {
  // only when its folder is already listed: listing the parents of the
  // start folder just for this would cost more than one stat
  const e = seen && seen.dirs.has(path.dirname(p)) ? entry(p) : null;
  if (e !== null) return e && e.isDirectory();
  try { return fs.statSync(p).isDirectory(); } catch { return false; }
};
const ls = (d) => {
  const l = listing(d);
  if (l) return l.names;
  try { return fs.readdirSync(d); } catch { return []; }
};
// regular files only (a named pipe would block the open), at most 4 MB
const readDisk = (p) => {
  try { const st = fs.statSync(p); return st.isFile() && st.size <= 4 << 20 ? fs.readFileSync(p, 'utf8') : ''; } catch { return ''; }
};
const read = (p) => {
  if (!seen) return readDisk(p);
  if (!seen.files.has(p)) seen.files.set(p, entry(p) === false ? '' : readDisk(p));
  return seen.files.get(p);
};
const subdirs = (d) => ls(d).filter((n) => !n.startsWith('.') && n !== 'node_modules' && isDir(path.join(d, n))).map((n) => path.join(d, n));
const short = (p) => (p.startsWith(HOME) ? '~' + p.slice(HOME.length) : p);
// git in `dir`: a missing git gives status null and empty output, never a throw.
// Without the optional locks: `git status` would rewrite the project's .git/index
const gitIn = (dir, a, o = {}) => {
  const r = spawnSync('git', ['--no-optional-locks', '-C', dir, ...a], { encoding: 'utf8', ...o });
  return { ...r, stdout: r.stdout || '', stderr: r.stderr || '' };
};

function findFile(dir, test, depth = 2) {
  for (const n of ls(dir)) {
    const p = path.join(dir, n);
    if (n.startsWith('.')) continue;
    if (isDir(p)) { if (depth > 0) { const r = findFile(p, test, depth - 1); if (r) return r; } } else if (test(n, p)) return p;
  }
  return null;
}

// ---------------------------------------------------------------- projects

// Python projects in the order of the Common Core
const PY_ORDER = ['growing_code', 'code_cultivation', 'garden_guardian', 'data_quest', 'data_archivist', 'code_nexus', 'the_codex',
  'datadeck', 'funcmage', 'the_matrix', 'cosmic_data'];
const pyRank = (sp) => { const i = PY_ORDER.indexOf(sp.project); return i < 0 ? PY_ORDER.length : i; };
const SPECS = ls(path.join(T, 'py', 'specs')).filter((f) => f.endsWith('.json'))
  .map((f) => { try { return JSON.parse(read(path.join(T, 'py', 'specs', f))); } catch { return null; } })
  .filter(Boolean)
  .sort((a, b) => pyRank(a) - pyRank(b));

// Each detector gets a directory and returns a score (0 = not this project).
// the 43 functions of the libft subject: ft_strlen.c, ft_lstmap_bonus.c...
const LIBFT_NAMES = ('isalpha isdigit isalnum isascii isprint strlen memset bzero memcpy memmove '
  + 'strlcpy strlcat toupper tolower strchr strrchr strncmp memchr memcmp strnstr atoi calloc strdup '
  + 'substr strjoin strtrim split itoa strmapi striteri putchar_fd putstr_fd putendl_fd putnbr_fd '
  + 'lstnew lstadd_front lstsize lstlast lstadd_back lstdelone lstclear lstiter lstmap').split(' ');
const LIBFT_FILE = new RegExp('^ft_(' + LIBFT_NAMES.join('|') + ')(_bonus)?\\.c$');

const C_PROJECTS = [
  {
    id: 'libft', name: 'libft', group: 'C', tester: 'libft/run.py',
    // with libft.h: every ft_*.c counts. Without it (not written yet):
    // only the files named after a libft function
    score: (d) => ls(d).filter((n) => (exists(d, 'libft.h') ? /^ft_.*\.c$/.test(n) : LIBFT_FILE.test(n))).length,
  },
  {
    id: 'printf', name: 'ft_printf', group: 'C', tester: 'printf/run.py',
    score: (d) => (/libftprintf\.a/.test(read(path.join(d, 'Makefile'))) ? 50 : 0)
      // the cheap test first: findFile reads every .h two levels down
      + (exists(d, 'Makefile') && findFile(d, (n, p) => n.endsWith('.h') && /ft_printf\s*\(/.test(read(p))) ? 30 : 0),
  },
  {
    id: 'gnl', name: 'get_next_line', group: 'C', tester: 'gnl/run.py',
    score: (d) => (exists(d, 'get_next_line.c') ? 50 : 0) + (exists(d, 'get_next_line.h') ? 10 : 0),
  },
  {
    id: 'push_swap', name: 'push_swap', group: 'C', tester: 'push_swap/run.py',
    score: (d) => (/push_swap/.test(read(path.join(d, 'Makefile'))) ? 50 : 0) + (exists(d, 'push_swap.h') ? 20 : 0),
  },
  {
    id: 'born2beroot', name: 'Born2beRoot', group: 'Sysadmin', tester: 'born2beroot/run.py',
    score: (d) => (exists(d, 'signature.txt') ? 50 : 0),
  },
  {
    id: 'netpractice', name: 'NetPractice', group: 'Sysadmin', tester: 'netpractice/run.py',
    // "Get my config" exports: {"routes":{...},"ifs":{...}}, level1.json ...
    score: (d) => {
      const n = ls(d).filter((f) => f.endsWith('.json') && /"routes"\s*:/.test(read(path.join(d, f))) && /"ifs"\s*:/.test(read(path.join(d, f)))).length;
      return n ? 50 + n : 0;
    },
  },
  {
    id: 'inception', name: 'Inception', group: 'Sysadmin', tester: 'inception/run.py',
    score: (d) => (exists(d, 'Makefile') && (exists(d, 'srcs', 'docker-compose.yml') || exists(d, 'srcs', 'docker-compose.yaml')) ? 60 : 0),
  },
  // Python programs with their own tester (names imposed by the subjects)
  {
    id: 'amazeing', name: 'A-Maze-ing', group: 'Python', tester: 'amazeing/run.py',
    score: (d) => (exists(d, 'a_maze_ing.py') ? 60 : 0),
  },
  {
    id: 'pacman', name: 'Pacman', group: 'Python', tester: 'pacman/run.py',
    score: (d) => (exists(d, 'pac-man.py') ? 60 : 0),
  },
  {
    // no file name in the subject: a map file ("nb_drones: 5", "start_hub: ...")
    // near .py files, or a .py at the root that parses that format
    id: 'flyin', name: 'Fly-in', group: 'Python', tester: 'flyin/run.py',
    score: (d) => {
      const py = ls(d).filter((n) => n.endsWith('.py'));
      if (!py.length) return 0;
      const isMap = (t) => /^\s*nb_drones\s*:/m.test(t) && /^\s*start_hub\s*:/m.test(t);
      if (findFile(d, (n, p) => (n.endsWith('.txt') || !n.includes('.')) && isMap(read(p)))) return 60;
      return py.some((n) => /nb_drones/.test(read(path.join(d, n))) && /start_hub/.test(read(path.join(d, n)))) ? 55 : 0;
    },
  },
  {
    // names imposed by the subject: mcp_tools_*.py at the root, python -m agent_mbpp / agent_swebench
    id: 'agent_smith', name: 'Agent Smith', group: 'Python', tester: 'agent_smith/run.py',
    score: (d) => {
      const n = ['mcp_tools_mbpp.py', 'mcp_tools_swebench.py'].filter((f) => exists(d, f)).length
        + ['agent_mbpp', 'agent_swebench'].filter((m) => exists(d, m) || exists(d, m + '.py') || exists(d, 'src', m)).length;
      if (n >= 2) return 60;
      return n === 1 && /^\s*sandbox\s*=/m.test(read(path.join(d, 'pyproject.toml'))) ? 55 : 0;
    },
  },
  {
    // imposed names: llm_sdk/ (copied from the subject), src/ run with
    // python -m src, data/input/function_calling_tests.json
    id: 'call_me_maybe', name: 'call me maybe', group: 'Python', tester: 'call_me_maybe/run.py',
    score: (d) => (exists(d, 'llm_sdk') ? 40 : 0)
      + (exists(d, 'data', 'input', 'function_calling_tests.json')
         || exists(d, 'data', 'input', 'functions_definition.json') ? 30 : 0)
      + (exists(d, 'src', '__main__.py') ? 10 : 0),
  },
  {
    // no file name imposed: src/ layout + pyproject, the subject's model names
    id: 'rag', name: 'RAG against the machine', group: 'Python', tester: 'rag/run.py',
    score: (d) => {
      if (!exists(d, 'pyproject.toml') || !isDir(path.join(d, 'src'))) return 0;
      if (findFile(path.join(d, 'src'), (n, p) => n.endsWith('.py')
          && /StudentSearchResults|MinimalSource|search_dataset/.test(read(p)), 2)) return 60;
      return /bm25|Qwen3-0\.6B|vllm/i.test(read(path.join(d, 'pyproject.toml')) + read(path.join(d, 'README.md'))) ? 50 : 0;
    },
  },
  {
    // "Makefile at the root, *.c and *.h in the folder of your choice", program name codexion
    // (an older version put them in coders/)
    id: 'codexion', name: 'Codexion', group: 'C', tester: 'codexion/run.py',
    score: (d) => (/codexion/.test(read(path.join(d, 'Makefile'))) ? 60 : 0)
      + (/codexion/.test(read(path.join(d, 'coders', 'Makefile'))) ? 50 : 0)
      + (exists(d, 'coders') && ls(path.join(d, 'coders')).some((n) => n.endsWith('.c')) ? 10 : 0)
      + (path.basename(d) === 'coders' && /codexion/.test(read(path.join(d, 'Makefile'))) ? 50 : 0),
  },
  {
    // no file name in the subject, but its Makefile rules: run-server, run-client-gui
    id: 'answer_protocol', name: 'The Answer Protocol', group: 'Network', tester: 'answer_protocol/run.py',
    score: (d) => {
      const mk = read(path.join(d, 'Makefile'));
      return /^run-server\s*:/m.test(mk) && /^run-client-gui\s*:/m.test(mk) ? 60 : 0;
    },
  },
  {
    // a compose file at the root (Inception keeps it in srcs/) and a README
    // about modules, or frontend + backend folders
    id: 'transcendence', name: 'ft_transcendence', group: 'Web', tester: 'transcendence/run.py',
    score: (d) => {
      if (exists(d, 'srcs', 'docker-compose.yml') || exists(d, 'srcs', 'docker-compose.yaml')) return 0;
      if (!['docker-compose.yml', 'docker-compose.yaml', 'compose.yml', 'compose.yaml'].some((n) => exists(d, n))) return 0;
      const names = ls(d);
      let s = 0;
      const readme = read(path.join(d, 'README.md'));
      if (/transcend/i.test(readme) || /\b(major|minor)\b[\s\S]{0,300}\bmodules?\b/i.test(readme)) s += 60;
      if (names.some((n) => /^(frontend|front|client|web)$/i.test(n)) && names.some((n) => /^(backend|back|server|api)$/i.test(n))) s += 55;
      return s;
    },
  },
];

function pyScore(d, spec) {
  return spec.exercises.filter((ex) => exists(d, ex.file)).length;
}

// Folders never scanned: a drive root, the home folder and its parents, and
// the Windows home seen from WSL (/mnt/c/Users/<name>). Reading every file
// two levels down there (AppData...) takes minutes, and no project lives
// directly in them.
const HOME_UP = new Set();
for (let p = HOME; ; p = path.dirname(p)) { HOME_UP.add(p); if (path.dirname(p) === p) break; }
const tooBig = (d) => HOME_UP.has(d) || path.dirname(d) === d
  || /^\/mnt(\/[a-z](\/Users(\/[^/]+)?)?)?\/?$/i.test(d)
  || /^[a-z]:[\\/](Users([\\/][^\\/]+)?)?[\\/]?$/i.test(d)
  || /^\/Users(\/[^/]+)?\/?$/.test(d);

// 42next run inside the Born2beRoot VM itself: a Debian / Rocky server with
// two signs of the subject's setup (SSH on 4242, PASS_MAX_DAYS 30,
// /var/log/sudo). The tester then runs check.sh there as root.
function isB2brVm() {
  if (process.platform !== 'linux' || /microsoft/i.test(read('/proc/version'))) return false;
  if (!/^ID="?(debian|rocky)"?\s*$/m.test(read('/etc/os-release'))) return false;
  const sshd = read('/etc/ssh/sshd_config') + ls('/etc/ssh/sshd_config.d').map((n) => read(path.join('/etc/ssh/sshd_config.d', n))).join('\n');
  const signs = [/^\s*Port\s+4242\b/im.test(sshd), /^\s*PASS_MAX_DAYS\s+30\b/m.test(read('/etc/login.defs')), isDir('/var/log/sudo')];
  return signs.filter(Boolean).length >= 2;
}

// Look around `start`: itself, its parents (when run from ex3/ or src/), its
// children and grandchildren (when run from ~/doc/cc/libft with the repo inside).
function detect(start) {
  seen = { dirs: new Map(), files: new Map() };
  try { return lookAround(start); } finally { seen = null; }
}
function lookAround(start) {
  const dirs = new Set([start]);
  let p = start;
  // 5 levels up: Inception's srcs/requirements/nginx/conf is 4 below the root
  for (let i = 0; i < 5; i++) { p = path.dirname(p); dirs.add(p); }
  for (const c of subdirs(start)) { dirs.add(c); for (const g of subdirs(c)) dirs.add(g); }

  const found = [];
  for (const d of dirs) {
    if (tooBig(d)) continue;
    for (const proj of C_PROJECTS) {
      const s = proj.score(d);
      // a libft is found from 10 files, or from one in the folder you are in
      if (s >= (proj.id === 'libft' ? (d === start ? 1 : 10) : 50)) found.push({ ...proj, dir: d, s, kind: 'c' });
    }
    for (const spec of SPECS) {
      const s = pyScore(d, spec);
      if (s > 0) found.push({ id: spec.project, name: spec.title, tester: 'py/run_tests.py', spec, dir: d, s, kind: 'py' });
    }
  }
  // keep the best python spec per directory, drop weak matches
  const best = new Map();
  for (const f of found) {
    const k = f.kind === 'py' ? `py:${f.dir}` : `${f.id}:${f.dir}`;
    if (!best.has(k) || best.get(k).s < f.s) best.set(k, f);
  }
  // one exercise file is enough: a project you just started (only ex0/) is found
  const list = [...best.values()];
  // closest to where you are first, a libft inside another project last
  // (unless you are standing in that libft)
  const dist = (f) => (f.dir === start ? 0 : start.startsWith(f.dir) ? 1 : 2)
    + (f.id === 'libft' && f.dir !== start && path.basename(f.dir) === 'libft' ? 3 : 0);
  // a libft often holds get_next_line.c: with libft.h there, it is a libft,
  // not a get_next_line project (gnl forbids libft)
  const inLibft = (f) => f.id === 'gnl' && exists(f.dir, 'libft.h') && list.some((o) => o.id === 'libft' && o.dir === f.dir);
  for (let i = list.length - 1; i >= 0; i--) if (inLibft(list[i])) list.splice(i, 1);
  list.sort((a, b) => dist(a) - dist(b) || b.s - a.s);
  // the exercise you are standing in, for python projects
  for (const f of list) {
    if (f.kind !== 'py') continue;
    const rel = path.relative(f.dir, start).split(path.sep)[0];
    const ex = f.spec.exercises.find((e) => e.file.split('/')[0] === rel);
    if (ex) f.current = ex.id;
  }
  if (!list.length && isB2brVm()) list.push({ ...C_PROJECTS.find((c) => c.id === 'born2beroot'), dir: start, s: 50, kind: 'c' });
  return list;
}

// ---------------------------------------------------------------- running

function testerArgs(p) {
  const file = path.join(T, p.tester);
  const base = ['-B', file];
  return p.kind === 'py' ? [...base, '--spec', path.join(T, 'py', 'specs', `${p.id}.json`), '--project', p.dir] : [...base, '--project', p.dir];
}

// The testers need python 3.9+: say it and stop, instead of an empty menu.
function noPython() {
  console.log(red('python3 3.9+ is required to run the tests: https://www.python.org/downloads/'));
  process.exit(2);
}

// The parts of a tester only change with its files: kept in a small cache,
// so a command does not start python once more just to list them.
const GROUPS_CACHE = path.join(HOME, '.cache', '42next-groups.json');
function groups(p) {
  const file = path.join(T, p.tester);
  if (!fs.existsSync(file)) return null;
  const deps = [file, path.join(T, 'common', 'core.py'), ...(p.kind === 'py' ? [path.join(T, 'py', 'specs', `${p.id}.json`)] : [])];
  const key = deps.join('|');
  const stamp = deps.map((f) => { try { const s = fs.statSync(f); return `${s.size}:${s.mtimeMs}`; } catch { return '-'; } }).join('|');
  let cache = {};
  try { cache = JSON.parse(read(GROUPS_CACHE)) || {}; } catch { /* none yet */ }
  if (cache[key] && cache[key].stamp === stamp && Array.isArray(cache[key].list)) return cache[key].list;
  if (!PY_FOUND) noPython();
  const r = spawnSync(PY, [...testerArgs(p), '--list'], { encoding: 'utf8' });
  if (r.error) noPython();
  if (r.status !== 0) return [];
  const list = r.stdout.split('\n').filter(Boolean).map((l) => { const [id, ...rest] = l.split('\t'); return { id, label: rest.join(' · ') || id }; });
  cache[key] = { stamp, list };     // one entry per tester (and spec)
  try { fs.mkdirSync(path.dirname(GROUPS_CACHE), { recursive: true }); fs.writeFileSync(GROUPS_CACHE, JSON.stringify(cache)); } catch { /* read-only home: no cache */ }
  return list;
}

// A virtual environment in a Python project, or up to 2 folders above it:
// its Python runs the tests, so what is installed there (pydantic, pandas...)
// is found without activating it. An active venv or $PYTHON wins.
const VENV_NAMES = ['.venv', 'venv', 'env', '.env'];
function projectPython(p) {
  if ((p.kind !== 'py' && p.group !== 'Python') || process.env.VIRTUAL_ENV || process.env.PYTHON) return null;
  let d = p.venvFrom || p.dir;
  for (let i = 0; i < 3 && !tooBig(d); i++, d = path.dirname(d)) {
    for (const n of VENV_NAMES) {
      if (!exists(d, n, 'pyvenv.cfg')) continue;
      const py = process.platform === 'win32' ? path.join(d, n, 'Scripts', 'python.exe') : path.join(d, n, 'bin', 'python');
      if (spawnSync(py, ['-c', 'import sys; assert sys.version_info >= (3, 9)']).status === 0) return { py, where: path.join(d, n) };
    }
  }
  return null;
}

function runTester(p, only = [], extra = [], env = {}) {
  if (!PY_FOUND) noPython();
  const args = [...testerArgs(p), ...(only.length ? ['--only', only.join(',')] : []), ...(tty && !extra.includes('--no-color') ? ['--color'] : []), ...extra];
  const venv = projectPython(p);
  const py = venv ? venv.py : PY;
  if (venv) console.log(dim(` python of ${short(venv.where)}`));
  if (process.env.NEXT_DEBUG) console.log(dim(`$ ${py} ${args.join(' ')}`));
  // ctrl-c goes to the tester only: it stops, cleans up, and the menu stays
  // (a closed terminal too: runJob then removes its own files)
  const ignore = () => {};
  process.on('SIGINT', ignore);
  process.on('SIGHUP', ignore);
  const r = spawnSync(py, args, { stdio: 'inherit', env: { ...process.env, ...env } });
  process.off('SIGINT', ignore);
  process.off('SIGHUP', ignore);
  if (r.error) noPython();
  if (r.status === 0) askStar();
  return r.status ?? ({ SIGINT: 130, SIGHUP: 129 }[r.signal] || 2);
}

// A job is what to run: { only: [ids], extra: [flags], commit: bool, keep: bool }.
const jobText = (j) => [
  j.commit ? 'last commit' : '',
  j.extra.includes('--quick') ? 'quick' : j.extra.includes('--lint-only') ? 'lint only' : '',
  j.only.includes('perf') && j.extra.includes('--size') ? `benchmark ${j.extra[j.extra.indexOf('--size') + 1]} numbers` : '',
  j.only.length && !j.only.includes('perf') ? j.only.join(', ') : '',
].filter(Boolean).join(' · ') || 'everything';

// The last job per project folder, for "Run again" at the top of the menu.
const LAST = path.join(HOME, '.cache', '42next-last.json');
function lastJob(dir) {
  try { return JSON.parse(read(LAST))[dir] || null; } catch { return null; }
}
// failed: the group ids that failed in that job, null when the tester could not tell
// result: the tester's RESULT line { ok, total, warn, skipped, failed } and
// when (at); the one before it is kept as prev (the menu shows the change)
function saveJob(dir, job, failed, result) {
  let all = {};
  try { all = JSON.parse(read(LAST)); } catch { /* first one */ }
  const old = all[dir] || {};
  const res = result ? { result: { ...result, at: Date.now() }, ...(old.result ? { prev: old.result } : {}) }
    : { ...(old.result ? { result: old.result } : {}), ...(old.prev ? { prev: old.prev } : {}) };
  all[dir] = { only: job.only, extra: job.extra, commit: !!job.commit, ...(failed !== undefined ? { failed } : {}), ...res };
  try { fs.mkdirSync(path.dirname(LAST), { recursive: true }); fs.writeFileSync(LAST, JSON.stringify(all)); } catch { /* read-only home */ }
}

// Export the last git commit of `dir` (only that folder) to a temporary
// folder: exactly what is graded, without the files git does not have.
function exportCommit(dir) {
  const git = (...a) => gitIn(dir, a);
  const pre = git('rev-parse', '--show-prefix');
  if (pre.status !== 0) return { error: 'this folder is not in a git repository' };
  const head = git('log', '-1', '--format=%h %s');
  if (head.status !== 0) return { error: 'no commit yet' };
  const prefix = pre.stdout.trim().replace(/\/$/, '');
  // from the top of the repository: run inside a sub-folder, git archive
  // also keeps only that sub-folder's paths of HEAD:prefix, an empty tree
  const top = git('rev-parse', '--show-toplevel').stdout.trim() || dir;
  const ar = spawnSync('git', ['-C', top, 'archive', '--format=tar', prefix ? `HEAD:${prefix}` : 'HEAD'], { maxBuffer: 1 << 30 });
  if (ar.status !== 0) return { error: String(ar.stderr || '').trim() || 'git archive failed' };
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), '42next-commit-'));
  const x = spawnSync('tar', ['-x', '-C', tmp], { input: ar.stdout });
  if (x.status !== 0) { fs.rmSync(tmp, { recursive: true, force: true }); return { error: 'tar failed' }; }
  if (!ls(tmp).length) {
    fs.rmSync(tmp, { recursive: true, force: true });
    return { error: `the last commit has no file in ${prefix || 'this folder'} (not committed yet?)` };
  }
  const dirty = git('status', '--porcelain', '--', '.').stdout.split('\n').filter(Boolean).length;
  const up = git('rev-list', '--count', '@{u}..HEAD');
  return { tmp, head: head.stdout.trim(), dirty, ahead: up.status === 0 ? +up.stdout.trim() : null };
}
const inGit = (dir) => gitIn(dir, ['rev-parse', '--is-inside-work-tree']).stdout.trim() === 'true';

// Run a job. Returns { status, failed } where failed is the list of the
// group ids that failed, or null when the tester could not tell.
function runJob(p, job, menu = true) {
  saveJob(p.dir, job);
  const out = path.join(os.tmpdir(), `42next-failed-${process.pid}`);
  const resFile = path.join(os.tmpdir(), `42next-result-${process.pid}`);
  const env = { NEXT42_FAILED: out, NEXT42_RESULT: resFile };
  let target = p, exp = null;
  if (job.commit) {
    exp = exportCommit(p.dir);
    if (exp.error) { console.log(red(`\n cannot test the last commit: ${exp.error}`)); return { status: 2, failed: null }; }
    console.log(bold(`\n testing the last commit: ${exp.head}`));
    if (exp.dirty) console.log(yellow(` ${exp.dirty} file(s) changed since this commit: not tested (commit them)`));
    if (exp.ahead === null) console.log(yellow(' no remote branch: nothing is pushed yet'));
    else if (exp.ahead) console.log(yellow(` ${exp.ahead} commit(s) not pushed yet (git push)`));
    target = { ...p, dir: exp.tmp, venvFrom: p.dir };
    env.NEXT42_PROJECT_LABEL = `${short(p.dir)}  @ ${exp.head.split(' ')[0]}`;
  }
  if (menu) console.log(dim(' ctrl-c stops the test and brings you back'));
  try { fs.rmSync(out, { force: true }); fs.rmSync(resFile, { force: true }); } catch { /* nothing */ }
  const status = runTester(target, job.only, [...job.extra, ...(job.keep ? ['--keep'] : [])], env);
  if (exp) fs.rmSync(exp.tmp, { recursive: true, force: true });
  let failed = null, result = null;
  try {
    const lines = read(out).split('\n').filter(Boolean);
    failed = fs.existsSync(out) && !lines.includes('*') ? lines : null;
    fs.rmSync(out, { force: true });
  } catch { /* no result file */ }
  try { result = JSON.parse(read(resFile)); fs.rmSync(resFile, { force: true }); } catch { /* the tester stopped early */ }
  if (status === 129) process.exit(129);   // the terminal was closed
  const prev = (lastJob(p.dir) || {}).result || null;
  if (status !== 130) saveJob(p.dir, job, status === 0 ? [] : failed, result);
  return { status, failed, result, prev };
}

// Files whose change re-runs the tests in watch mode.
const WATCHED = /\.(c|h|py|json|txt|md)$|^Makefile$/;
function snapshot(dir, acc = []) {
  for (const n of ls(dir)) {
    const p = path.join(dir, n);
    let st; try { st = fs.statSync(p); } catch { continue; }
    if (st.isDirectory()) { if (!skipDir(dir, n) && !GARBAGE_DIRS.has(n) && !n.startsWith('.')) snapshot(p, acc); } else if (WATCHED.test(n)) acc.push(`${p}:${st.mtimeMs}:${st.size}`);
  }
  return acc.join('\n');
}

// Re-run the job each time a source file is saved. q or enter stops.
async function watch(p, job) {
  for (;;) {
    process.stdout.write(CLEAR);
    const before = snapshot(p.dir);   // taken first: a save during the run re-runs
    const res = runJob(p, { ...job, keep: false });
    if (!process.stdin.isTTY) return 'menu';
    resultCard(res);
    process.stdout.write(`\n ${blue('◉')} ${bold('watching')} ${dim(short(p.dir) + ': save a file to run again')}   ${blue(bold('r'))} ${dim('now')}   ${blue(bold('q'))} ${dim('stop')} `);
    const why = await new Promise((res) => {
      const stdin = process.stdin;
      const done = (v) => { clearInterval(t); stdin.off('data', onKey); stdin.setRawMode(false); stdin.pause(); res(v); };
      const onKey = (b) => { const k = b.toString(); if (k === '\x03') { process.stdout.write('\n'); process.exit(130); } if (k === 'r') done('run'); else if (k === 'q' || k === '\r' || k === '\x1b' || k === '\x1b[D') done('stop'); };
      const t = setInterval(() => { if (snapshot(p.dir) !== before) done('run'); }, 500);
      stdin.setRawMode(true); stdin.resume(); stdin.on('data', onKey);
    });
    if (why === 'stop') { console.log(); return 'menu'; }
    await new Promise((r) => setTimeout(r, 300));   // let the editor finish writing
  }
}

// One quiet line after a fully green run, at most once a week.
function askStar() {
  const stamp = path.join(HOME, '.cache', '42next-star');
  try { if (Date.now() - fs.statSync(stamp).mtimeMs < 7 * 24 * 3600 * 1000) return; } catch { /* never shown */ }
  try { fs.mkdirSync(path.dirname(stamp), { recursive: true }); fs.writeFileSync(stamp, ''); } catch { return; }
  console.log(dim('\nAll green. If 42next helped, a ⭐ helps others find it: https://github.com/maxencelobry/42next'));
}

// ---------------------------------------------------------------- cleaning

const GARBAGE_DIRS = new Set(['__pycache__', '.mypy_cache', '.pytest_cache', '.ruff_cache', '.dSYM']);
const GARBAGE_FILE = /(\.pyc|\.pyo|\.o|\.d|\.gch|\.swp)$|^(\.DS_Store|a\.out|vgcore\.\d+|core)$/;
const SKIP = new Set(['.git', 'node_modules', '.venv', 'venv']);
// never walk into a virtual environment, whatever its name (env, .env...)
const skipDir = (dir, n) => SKIP.has(n) || exists(dir, n, 'pyvenv.cfg');

function findGarbage(dir, out = []) {
  for (const n of ls(dir)) {
    const p = path.join(dir, n);
    let st; try { st = fs.lstatSync(p); } catch { continue; }
    if (st.isSymbolicLink()) continue;
    if (st.isDirectory()) {
      if (GARBAGE_DIRS.has(n) || n.endsWith('.dSYM')) out.push(p);
      else if (!skipDir(dir, n)) findGarbage(p, out);
    } else if (GARBAGE_FILE.test(n)) out.push(p);
  }
  return out;
}

async function cleanProject(dir) {
  const g = findGarbage(dir);
  if (!g.length) { console.log(green(`\nNothing to delete in ${short(dir)}.`)); return pause(); }
  console.log(bold(`\n${g.length} item(s) to delete in ${short(dir)}:`));
  g.forEach((p) => console.log('  ' + path.relative(dir, p) + (isDir(p) ? '/' : '')));
  if (await confirm('Delete all of them?')) {
    g.forEach((p) => fs.rmSync(p, { recursive: true, force: true }));
    console.log(green(`Deleted ${g.length} item(s).`));
  }
  return pause();
}

async function cleanPc() {
  const script = path.join(__dirname, 'clean-pc.sh');
  console.log(bold('\nClean the caches in your home folder:'));
  console.log(read(script).split('\n').filter((l) => l.startsWith('# -')).map((l) => '  ' + l.slice(4)).join('\n'));
  if (await confirm('Run the cleanup?')) spawnSync('bash', [script], { stdio: 'inherit', shell: process.platform === 'win32' });
  return pause();
}

// ---------------------------------------------------------------- terminal UI

const strip = (s) => String(s).replace(/\x1b\[[0-9;]*m/g, '');
const fit = (s, n) => (s.length <= n ? s : n < 2 ? s.slice(0, Math.max(0, n)) : s.slice(0, n - 1) + '…');
// Shorten a path from the middle and keep its end: ~/…/cc/libft
function fitPath(p, n) {
  if (p.length <= n) return p;
  const parts = p.split('/');
  let tail = parts.pop();
  while (parts.length > 1 && `${parts[0]}/…/${parts[parts.length - 1]}/${tail}`.length <= n) tail = `${parts.pop()}/${tail}`;
  const s = `${parts[0]}/…/${tail}`;
  return s.length <= n ? s : '…' + p.slice(p.length - n + 1);
}

const CLEAR = '\x1b[H\x1b[2J';
if (tty) process.on('exit', () => process.stdout.write('\x1b[?25h'));

function key() {
  return new Promise((res) => {
    const stdin = process.stdin;
    stdin.setRawMode(true); stdin.resume();
    stdin.once('data', (b) => { stdin.setRawMode(false); stdin.pause(); res(b.toString()); });
  });
}

// ---------------------------------------------------------------- Moulinette
//
// Moulinette, the cat of the menus (the owner, 2026-12-03). She walks along
// a line under the menu, sits, blinks, says one useful thing while she sits
// (the last result, a key to try), and falls asleep when nothing happens for
// a minute (a key wakes her). Menus only: never during a test. She stays
// away when the screen is small, not a terminal, TERM=dumb or CI.
// m hides her (remembered in ~/.cache/42next-cat-off).
const CAT_OFF = path.join(HOME, '.cache', '42next-cat-off');
const CAT_W = 9;
const CAT_SLEEP = 350;        // steps without a key (about a minute)
const cat = { x: 4, dir: 1, f: 0, sit: 0, blink: 0, tick: 0, idle: 0, steps: [] };
const catHidden = () => exists(CAT_OFF);
function toggleCat() {
  try { if (catHidden()) fs.rmSync(CAT_OFF); else { fs.mkdirSync(path.dirname(CAT_OFF), { recursive: true }); fs.writeFileSync(CAT_OFF, ''); } } catch { /* read-only home */ }
}
const catRoom = () => tty && process.stdin.isTTY && !process.env.CI && process.env.TERM !== 'dumb'
  && (process.stdout.rows || 0) >= 24 && (process.stdout.columns || 0) >= 64;
const catAsleep = () => cat.idle > CAT_SLEEP;
function catWake() { cat.idle = 0; }
function catStep(maxX) {
  const c = cat;
  c.tick++;
  c.idle++;
  if (catAsleep()) return;
  c.blink = Math.random() < 0.04 ? 3 : Math.max(0, c.blink - 1);
  if (c.sit > 0) { c.sit--; return; }
  c.x += c.dir;
  if (c.x >= maxX) { c.x = maxX; c.dir = -1; }
  if (c.x <= 0) { c.x = 0; c.dir = 1; }
  c.f = (c.f + 1) % 2;
  if (c.tick % 3 === 0) c.steps = [...c.steps, c.x + (c.dir > 0 ? 2 : 6)].slice(-5);
  if (Math.random() < 0.03) c.sit = 30;
}
// her 3 lines (CAT_W wide), facing her way: walking, sitting, asleep, or
// with a given face (the card after a run)
function catLines(face) {
  const c = cat;
  if (!face && catAsleep()) return [' /\\_/\\   ', '( -.- )  ', ' (   )~  '];
  const eyes = face || (c.blink > 0 ? '-.-' : c.sit > 0 ? 'u.u' : 'o.o');
  if (c.sit > 0 || face) return [' /\\_/\\   ', `( ${eyes} )  `, face ? ' > ^ <   ' : ' (   )~  '];
  const legs = c.f ? ' /   \\ ' : ' |   | ';
  return c.dir > 0 ? [' /\\_/\\   ', `( ${eyes} )~ `, `${legs}  `] : ['  /\\_/\\  ', `~( ${eyes} ) `, ` ${legs} `];
}
// the 4 screen lines of her strip: 3 for her (and what she says), 1 floor
function catStrip(W, talk) {
  const maxX = Math.max(0, W - CAT_W - 1);
  if (cat.x > maxX) cat.x = maxX;
  const pad = ' '.repeat(cat.x);
  const body = catLines();
  let say = '';
  if (catAsleep()) say = cat.tick % 12 < 6 ? 'z' : 'zZ';
  else if (cat.sit > 0 && talk.length) say = '“' + talk[Math.floor(cat.tick / 90) % talk.length] + '”';
  const lines = body.map((l, k) => {
    let s = pad + cream(l);
    const line = catAsleep() ? 0 : 1;
    if (k === line && say) {
      const room = W - cat.x - l.length - 2;
      if (room >= 6) s += ' ' + cream(fit(say, room));
    }
    return s;
  });
  // the floor, with her last paw prints
  const steps = new Set(cat.steps);
  let floor = '', run = 0;
  for (let k = 0; k <= W; k++) {
    if (k < W && !steps.has(k)) { run++; continue; }
    if (run) floor += dim('─'.repeat(run));
    if (k < W) floor += paw('∴');
    run = 0;
  }
  return [...lines, floor];
}

// ---------------------------------------------------------------- one screen
//
//    █  █ ▀▀▀█ █▀▀▄ █▀▀█ ▀▄ ▄▀ ▄█▄   libft
//    ▀▀▀█ █▀▀▀ █  █ █▀▀▀  ▄▀▄   █    C · ~/…/cc/libft
//       ▀ ▀▀▀▀ ▀  ▀ ▀▀▀▀ ▀   ▀  ▀▀
//
//    ● 312/328   ✘ 2 failed ft_split, norm   ! 14 WARN    last run 4 min ago
//
//     T E S T
//     1  Run again        everything · 312/328
//     2  Only the failed  ft_split, norm
//
//     /\_/\
//    ( o.o )~      Moulinette walks on the line below
//     |   |
//    ────∴───────────────────────────────────────────────────────────
//    ↑↓ move   enter run   1-9 jump   / search   q back   moulinette is watching
//
// Long lists of names with no hint (the 43 functions of libft) are laid out
// in columns, read top to bottom: ↑↓ go through them in order, ←→ jump a
// column. / filters every list as you type.
const BANNER = ['█  █ ▀▀▀█ █▀▀▄ █▀▀█ ▀▄ ▄▀ ▄█▄', '▀▀▀█ █▀▀▀ █  █ █▀▀▀  ▄▀▄   █ ', '   ▀ ▀▀▀▀ ▀  ▀ ▀▀▀▀ ▀   ▀  ▀▀'];
const vlen = (s) => [...strip(s)].length;
const padTo = (s, n) => s + ' '.repeat(Math.max(0, n - vlen(s)));
// cut a coloured line to n visible characters (keeps the colours)
function fitColored(s, n) {
  if (vlen(s) <= n) return s;
  let out = '', seen = 0;
  for (const part of String(s).split(/(\x1b\[[0-9;]*m)/)) {
    if (/^\x1b\[/.test(part)) { out += part; continue; }
    const chars = [...part];
    const take = Math.max(0, Math.min(chars.length, n - 1 - seen));
    out += chars.slice(0, take).join('');
    seen += take;
    if (seen >= n - 1) { out += '…'; break; }
  }
  return out + '\x1b[0m';
}
// Draw a whole screen in place: no clear, so no flicker. Each line wipes
// what is left of the old one; what was below goes too. The terminals that
// know it show the frame at once (synchronized output).
function draw(lines) {
  process.stdout.write('\x1b[?2026h\x1b[H' + lines.map((l) => l + '\x1b[K').join('\n') + '\x1b[J\x1b[?2026l');
}
// "a, b, c" items laid in lines of at most n visible characters
function wrapList(parts, n, sep = '   ') {
  const out = [];
  let cur = '';
  for (const p of parts) {
    if (cur && vlen(cur) + vlen(sep) + vlen(p) > n) { out.push(cur); cur = p; } else cur = cur ? cur + sep + p : p;
  }
  if (cur) out.push(cur);
  return out;
}

// One screen. items: { label, hint, value } to select, { section } for a
// heading, { gap: true } for an empty line. Returns the value, or null on
// q / Esc. multi: space ticks, enter returns the ticked values (or the
// current one). state: { pos } keeps the cursor where it was when you come
// back. status: (width) => the line under the header (the last run).
// talk: what Moulinette says when she sits.
async function select({ title, sub = '', tag = '', items, multi = false, enter = 'select', back = 'back', state = {}, status = null, talk = [] }) {
  const pick = items.map((it, n) => (it.value !== undefined ? n : -1)).filter((n) => n >= 0);
  if (!pick.length) {
    console.log(dim('\n nothing to test'));
    if (process.stdin.isTTY) { process.stdout.write(dim(' enter back ')); const k = await key(); console.log(); if (k === '\x03') process.exit(130); }
    return null;
  }
  if (!process.stdin.isTTY) { const v = await lineSelect(title, items); return multi && v !== null ? [v] : v; }
  let cur = pick[Math.min(state.pos || 0, pick.length - 1)];   // the item under the cursor
  const on = new Set();     // ticked items
  let query = null;         // the / search, null when not searching
  const words = (n) => `${items[n].label} ${items[n].hint || ''}`.toLowerCase();
  const visible = () => pick.filter((n) => !query || words(n).includes(query.toLowerCase()));
  // The list as screen lines: { head }, { blank }, { n }, or { cells } (a
  // row of a column block). grid: item -> { run, rows, at } for ←→.
  const layout = (listW) => {
    const vis = new Set(visible());
    const lines = [], grid = new Map();
    let run = [];
    const flush = () => {
      if (run.length >= 8) {
        const colW = Math.max(...run.map((n) => items[n].label.length)) + 6;
        const cols = Math.max(1, Math.min(run.length, Math.floor(listW / colW)));
        const rows = Math.ceil(run.length / cols);
        const r0 = run;
        r0.forEach((n, at) => grid.set(n, { run: r0, rows, at }));
        for (let r = 0; r < rows; r++) {
          const cells = [];
          for (let c = 0; c < cols; c++) if (c * rows + r < r0.length) cells.push(r0[c * rows + r]);
          lines.push({ cells, colW });
        }
      } else run.forEach((n) => lines.push({ n }));
      run = [];
    };
    let head = null;
    items.forEach((it, n) => {
      if (it.section !== undefined) { flush(); head = n; return; }
      if (it.gap) { flush(); if (!query && lines.length) lines.push({ blank: true }); return; }
      if (!vis.has(n)) return;
      if (head !== null) { flush(); if (lines.length) lines.push({ blank: true }); lines.push({ head }); head = null; }
      if (!it.hint) run.push(n); else { flush(); lines.push({ n }); }
    });
    flush();
    return { lines, grid };
  };
  if (tty) process.stdout.write('\x1b[?25l');
  let size = '', catRow = 0, W = 0, grid = new Map(), big = false, bigFor = '', asleep = false;
  const paint = () => {
    W = Math.max(40, Math.min(process.stdout.columns || 80, 112)) - 2;
    const rows = process.stdout.rows || 30;
    size = `${process.stdout.columns}x${process.stdout.rows}`;
    const withCat = catRoom() && !catHidden();
    const row = (txt = '') => ' ' + txt;
    const out = [''];
    // the list first: the banner only when the whole list still fits
    const listW = W;
    const vis = visible();
    if (!vis.includes(cur) && vis.length) cur = vis[0];
    const lay = layout(listW);
    grid = lay.grid;
    const lines = lay.lines;
    const below = 2 + (withCat ? 4 : 0);
    // decided on the whole list, and kept while searching (no jumping)
    if (query === null || bigFor !== size) {
      bigFor = size;
      big = W >= 62 && 6 + (status ? 2 : 0) + lines.length + below <= rows;
    }
    // header: the banner and the title beside it, or one line
    const name = [title, tag].filter(Boolean);
    if (big) {
      const where = sub ? (name.length > 1 ? `${name.slice(1).join(' · ')} · ` : '') + fitPath(sub, Math.max(10, W - 40)) : name.slice(1).join(' · ');
      const side = [bold(fit(name[0] || '', W - 34)), dim(fit(where, W - 34)), ''];
      BANNER.forEach((b, k) => out.push(row(blue(b) + '   ' + side[k])));
    } else {
      out.push(row(blue(bold('42next')) + dim(' / ') + bold(fit(name.join(' · '), W - 10))));
      if (sub) out.push(row(dim(fitPath(sub, W))));
    }
    out.push('');
    // the last run, on one line
    if (status) out.push(row(fitColored(status(W), W)), '');
    const labelW = Math.min(Math.max(...pick.map((n) => items[n].label.length)) + 2, Math.floor(listW / 2));
    // below the list: an empty line, Moulinette's 4 lines, the keys
    const fixed = out.length + below;
    const avail = Math.max(5, rows - fixed);
    const at = lines.findIndex((l) => l.n === cur || (l.cells && l.cells.includes(cur)));
    const start = lines.length <= avail ? 0 : Math.max(0, Math.min(at - Math.floor(avail / 2), lines.length - avail));
    const shown = lines.slice(start, start + avail);
    const num = (n) => { const p = vis.indexOf(n); return !multi && p >= 0 && p < 9 ? String(p + 1) : ' '; };
    const mark = (n) => (multi ? (on.has(n) ? '◉' : '○') : num(n));
    const key3 = (n) => (multi && on.has(n) && n !== cur ? green(` ${mark(n)} `) : badge(mark(n), n === cur));
    const name3 = (n, w) => { const l = fit(items[n].label, w - 1).padEnd(w); return n === cur ? bold(l) : l; };
    const left = shown.map((l, k) => {
      if (k === 0 && start > 0) return dim('    ↑ more');
      if (k === shown.length - 1 && start + avail < lines.length) return dim('    ↓ more');
      if (l.blank) return '';
      if (l.head !== undefined) {
        return ' ' + dim(items[l.head].section.toUpperCase().split('').join(' '));
      }
      if (l.cells) return l.cells.map((n) => `${key3(n)} ${name3(n, l.colW - 4)}`).join('');
      const it = items[l.n];
      const room = listW - 5 - labelW;
      const hint = it.hint && room >= 6 ? fit(it.hint, room) : '';
      return `${key3(l.n)} ${name3(l.n, labelW)}${hint ? dim(hint) : ''}`;
    });
    if (!lines.length) left.push(dim(`no match for “${query}”`));
    left.forEach((l) => out.push(row(l)));
    // Moulinette, then the keys: towards the bottom of the window, but
    // never far from the list
    out.push('');
    const bottom = Math.min(rows - 1 - (withCat ? 4 : 0), out.length + 1);
    while (out.length < bottom) out.push('');
    catRow = withCat ? out.length + 1 : 0;
    if (withCat) catStrip(W, talk).forEach((l) => out.push(row(l)));
    const k2 = (kk, what) => `${bold(kk)} ${dim(what)}`;
    let foot;
    if (query !== null) {
      foot = blue('/ ') + bold(query) + blue('▏') + '   ' + [k2('↑↓', 'move'), ...(multi ? [k2('tab', 'tick')] : []), k2('enter', enter), k2('esc', 'stop searching')].join('   ');
    } else {
      const keys = [['↑↓', 'move'], ...(grid.size ? [['←→', 'column']] : []), ...(multi ? [['space', 'tick'], ['a', 'all']] : []), ['enter', enter], ...(multi ? [] : [['1-9', 'jump']]), ['/', 'search'], ['q', back], ...(catRoom() ? [['m', 'cat']] : [])];
      foot = keys.map(([kk, what]) => k2(kk, what)).join('   ');
    }
    if (multi && on.size) foot += '   ' + green(`${on.size} ticked`);
    // on the right: what Moulinette is up to
    const mood = withCat ? (catAsleep() ? 'moulinette is asleep' : 'moulinette is watching') : '';
    if (mood && vlen(foot) + mood.length + 4 <= W) foot = padTo(foot, W - mood.length) + blue(mood);
    asleep = catAsleep();
    out.push(row(fitColored(foot, W)));
    draw(out);
  };
  // her strip only, in place (the rest of the screen does not move)
  const paintCat = () => {
    if (`${process.stdout.columns}x${process.stdout.rows}` !== size) return paint();
    if (!catRow) return;
    catStep(Math.max(0, W - CAT_W - 1));
    if (catAsleep() !== asleep) return paint();
    const strip4 = catStrip(W, talk);
    process.stdout.write('\x1b[?2026h' + strip4.map((l, k) => `\x1b[${catRow + k};1H ${l}\x1b[K`).join('') + '\x1b[?2026l');
  };
  const done = (v) => { process.stdout.write(CLEAR); return v; };
  const result = () => (multi ? (on.size ? pick.filter((n) => on.has(n)).map((n) => items[n].value) : [items[cur].value]) : items[cur].value);
  for (;;) {
    paint();
    const timer = catRow ? setInterval(paintCat, 170) : null;
    const k = await key();
    if (timer) clearInterval(timer);
    catWake();
    if (k === '\x03') { process.stdout.write('\n'); process.exit(130); }
    const vis = visible();
    const p = vis.indexOf(cur);
    const g = grid.get(cur);
    state.pos = Math.max(0, pick.indexOf(cur));
    const up = k === '\x1b[A', down = k === '\x1b[B', left = k === '\x1b[D', right = k === '\x1b[C';
    const isEnter = k === '\r' || k === '\n';
    if (up && vis.length) { cur = vis[(p - 1 + vis.length) % vis.length]; continue; }
    if (down && vis.length) { cur = vis[(p + 1) % vis.length]; continue; }
    // ←→ in a column block: the next or previous column
    if ((left || right) && g) {
      const to = g.at + (right ? g.rows : -g.rows);
      if (to >= 0 && to < g.run.length) cur = g.run[to];
      else if (right) cur = g.run[g.run.length - 1];
      else if (g.at >= g.rows) cur = g.run[0];
      else if (query === null) return done(null);
      continue;
    }
    if (query !== null) {
      // searching: letters go to the search, enter picks, esc stops
      if (k === '\x1b') query = null;
      else if (k === '\x7f' || k === '\b') query = query ? query.slice(0, -1) : null;
      else if (isEnter || right) { if (vis.length) return done(result()); }
      else if (multi && k === '\t' && vis.length) { if (on.has(cur)) on.delete(cur); else on.add(cur); }
      else if (/^[\x20-\x7e]+$/.test(k)) query += k;
      continue;
    }
    if (k === 'm' && catRoom()) { toggleCat(); continue; }
    if (k === '/') { query = ''; continue; }
    // q, Esc, ← or backspace: back. →: same as enter.
    if (k === 'q' || k === '\x1b' || left || k === '\x7f' || k === '\b') return done(null);
    if (k === 'k') cur = vis[(p - 1 + vis.length) % vis.length];
    else if (k === 'j') cur = vis[(p + 1) % vis.length];
    else if (multi && k === ' ') { if (on.has(cur)) on.delete(cur); else on.add(cur); }
    else if (multi && k === 'a') { if (on.size === pick.length) on.clear(); else pick.forEach((n) => on.add(n)); }
    else if (isEnter || right) return done(result());
    else if (!multi && /^[1-9]$/.test(k) && +k <= vis.length) { state.pos = pick.indexOf(vis[+k - 1]); return done(items[vis[+k - 1]].value); }
  }
}

function prompt(q) {
  return new Promise((res) => {
    if (tty) process.stdout.write('\x1b[?25h');
    process.stdout.write(q);
    if (process.stdin.readableEnded) return res('');
    process.stdin.resume(); process.stdin.setEncoding('utf8');
    const done = (d) => { process.stdin.off('data', done); process.stdin.off('end', done); process.stdin.pause(); res(String(d ?? '').trim()); };
    process.stdin.on('data', done);
    process.stdin.on('end', done);
  });
}

async function lineSelect(title, items) {
  console.log(bold(title));
  const pick = [];
  for (const it of items) {
    if (it.section !== undefined) console.log(dim(it.section));
    // the hint tells two "libft" apart (their folders)
    else if (it.value !== undefined) { pick.push(it); console.log(`  ${pick.length}. ${it.label}${it.hint ? dim(`  ${it.hint}`) : ''}`); }
  }
  const n = parseInt(await prompt('> '), 10);
  return n >= 1 && n <= pick.length ? pick[n - 1].value : null;
}

async function confirm(q) {
  if (!process.stdin.isTTY) return /^[yo]/i.test(await prompt(`${q} [y/N] `));
  process.stdout.write(`${bold(q)} ${dim('[y/N]')} `);
  const k = await key();
  console.log(k);
  return k === 'o' || k === 'y' || k === 'O' || k === 'Y';
}

// After a clean: back to the menu or quit.
async function pause() {
  if (!process.stdin.isTTY) return 'menu';
  process.stdout.write('\n' + dim(' enter back   q quit') + ' ');
  const k = await key();
  console.log();
  if (k === 'q' || k === '\x03') process.exit(0);
  return 'menu';
}

const ago = (t) => {
  const s = (Date.now() - t) / 1000;
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} days ago`;
};
// 96%, green when everything passed (never rounded up to 100)
const percent = (r) => {
  if (!r.total) return '';
  const p = r.ok === r.total ? 100 : Math.min(99, Math.floor((100 * r.ok) / r.total));
  return p === 100 ? green('100%') : dim(`${p}%`);
};
// "before 310 · +2" when the same tests ran before
const scoreDiff = (r, prev) => {
  if (!prev || prev.total !== r.total || prev.ok === r.ok) return '';
  const d = r.ok - prev.ok;
  return dim(`before ${prev.ok} · `) + (d > 0 ? green(`+${d}`) : red(String(d)));
};
// The last run, on the line under the header of a project menu:
//   ● 469/488   ✘ 8 failed files, makefile, …   ! 3 WARN      last run 8 h ago
function lastStatus(last) {
  const r = last && last.result;
  return (W) => {
    if (!r) return dim('nothing run here yet · enter tests everything');
    const ko = r.total - r.ok;
    const when = dim(`last run ${ago(r.at)}`);
    const parts = [`${ko ? red('●') : green('●')} ${bold(`${r.ok}/${r.total}`)}`];
    const p = last.prev;
    if (p && p.total === r.total && p.ok !== r.ok) parts[0] += ' ' + (r.ok > p.ok ? green(`+${r.ok - p.ok}`) : red(String(r.ok - p.ok)));
    const tail = [];
    if (r.warn) tail.push(`${yellow('!')} ${r.warn} WARN`);
    if (r.skipped) tail.push(`${yellow('-')} ${r.skipped} not tested`);
    if (!ko) parts.push(green('✔ all passed'));
    else {
      // the failed parts, as many as fit
      const fixed = vlen(parts[0]) + tail.reduce((n, t) => n + vlen(t) + 3, 0) + vlen(when) + 6;
      const head = `${red('✘')} ${r.failed.length} failed `;
      parts.push(head + dim(fit(r.failed.join(', '), Math.max(8, W - fixed - vlen(head)))));
    }
    const left = [...parts, ...tail].join('   ');
    return vlen(left) + vlen(when) + 3 <= W ? padTo(left, W - vlen(when)) + when : left;
  };
}
// What Moulinette says in a project menu.
function projectTalk(last) {
  const r = last && last.result;
  const watch = 'Watch mode: I test again each time you save.';
  if (!r) return ["Hi, I'm Moulinette.", 'Enter tests everything.', watch];
  if (r.total - r.ok) {
    const n = r.failed.length;
    return [`${n} part${n > 1 ? 's' : ''} to fix: ${r.failed.slice(0, 3).join(', ')}.`, `Only the ${n} failed: just ${n > 1 ? 'those' : 'that one'}, much faster.`, watch];
  }
  return ['All green last time.', 'Test the last commit: only what git has.', watch];
}

// After a run: a short card (score, what failed, Moulinette), then the keys.
function resultCard(res) {
  const r = res.result;
  if (!r || !tty) return;
  const W = Math.max(40, Math.min(process.stdout.columns || 80, 112)) - 2;
  const ko = r.total - r.ok;
  const paint = ko ? red : green;
  // the score in big digits, "/ 488  96%" beside them
  const big = W >= 60 ? bigNumber(r.ok) : null;
  const side = [dim(`/ ${r.total}`) + '  ' + percent(r), scoreDiff(r, res.prev)];
  const lines = big
    ? big.map((b, k) => paint(b) + (k ? '  ' + (side[k - 1] || '') : ''))
    : [`${bold(paint(String(r.ok)))} ${side.join('   ')}`];
  // what failed, on two lines at most
  if (ko) {
    const head = `${r.failed.length} failed · `;
    const list = r.failed.join(', ');
    lines.push('', red(head) + fit(list, W - head.length));
  } else lines.push('', r.skipped ? yellow(`no failure, ${r.skipped} not tested`) : green('✔ all checks passed'));
  if (r.warn) lines.push(yellow(`! ${r.warn} warning${r.warn > 1 ? 's' : ''}`));
  // Moulinette on the right of the score, what she says on her left
  if (catRoom() && !catHidden()) {
    const face = ko ? 'o.O' : r.skipped ? '-.-' : '^.^';
    const n = r.failed.length;
    const say = '“' + (ko ? `${n} to fix. f retries ${n === 1 ? 'it' : 'them'}.`
      : r.skipped ? 'No KO, but not all tested.' : 'All green! Commit, push.') + '”';
    const body = catLines(face);
    body.forEach((l, k) => {
      const left = lines[k] || '';
      const bubble = k === 1 && W - vlen(left) - CAT_W - 2 >= say.length + 1 ? say + ' ' : '';
      lines[k] = padTo(fitColored(left, W - CAT_W - 1), W - CAT_W - bubble.length) + cream(bubble + l);
    });
  }
  console.log(['', ...lines.map((l) => ' ' + l), ' ' + dim('─'.repeat(W))].join('\n'));
}
// a number in the digits of the banner (3 lines)
const DIGITS = {
  0: ['█▀▀█', '█  █', '▀▀▀▀'], 1: [' ▀█ ', '  █ ', '  ▀ '], 2: ['▀▀▀█', '█▀▀▀', '▀▀▀▀'], 3: ['▀▀▀█', ' ▀▀█', '▀▀▀▀'],
  4: ['█  █', '▀▀▀█', '   ▀'], 5: ['█▀▀▀', '▀▀▀█', '▀▀▀▀'], 6: ['█▀▀▀', '█▀▀█', '▀▀▀▀'], 7: ['▀▀▀█', '   █', '   ▀'],
  8: ['█▀▀█', '█▀▀█', '▀▀▀▀'], 9: ['█▀▀█', '▀▀▀█', '▀▀▀▀'],
};
const bigNumber = (n) => [0, 1, 2].map((k) => [...String(n)].map((d) => DIGITS[d][k]).join(' '));

// After a run: what next. Returns 'menu', 'pick', or the next job to run.
async function afterRun(p, job, res) {
  if (!process.stdin.isTTY) return 'menu';
  resultCard(res);
  const failed = res.failed && res.failed.length ? res.failed : null;
  const keys = [];
  if (failed) keys.push(['f', `only the ${failed.length} failed`]);
  keys.push(['r', 'run again'], ['c', 'choose parts']);
  if (!job.commit) keys.push(['w', 'watch on save']);
  if (p.kind === 'c') keys.push(['k', 'keep the build']);
  keys.push(['enter', 'back'], ['q', 'quit']);
  const txt = keys.map(([k, what], n) => `${n === 0 ? badge(k, true) : blue(bold(` ${k} `))} ${n === 0 ? what : dim(what)}`);
  const W = Math.max(40, Math.min(process.stdout.columns || 80, 112)) - 2;
  process.stdout.write('\n' + wrapList(txt, W, '  ').map((l) => ' ' + l).join('\n') + ' ');
  for (;;) {
    const k = await key();
    if (k === 'q' || k === '\x03') { console.log(); process.exit(0); }
    if (k === '\r' || k === '\n' || k === '\x1b' || k === '\x1b[D' || k === '\x7f') { console.log(); return 'menu'; }
    if (k === 'r') return { ...job, keep: false };
    if (k === 'f' && failed) return { ...job, only: failed, keep: false };
    if (k === 'c') return 'pick';
    if (k === 'w' && !job.commit) return { ...job, watch: true, keep: false };
    if (k === 'k' && p.kind === 'c') return { ...job, keep: true };
  }
}

// ---------------------------------------------------------------- menus

// what --quick leaves out, per tester (no entry: the tester has no quick mode)
const QUICK = {
  libft: 'no valgrind', printf: 'no valgrind, no ASan', gnl: 'no valgrind, fewer BUFFER_SIZE',
  push_swap: 'no valgrind, fewer benchmark runs',
};
const CHECK_IDS = new Set(['files', 'norm', 'makefile', 'functions', 'readme', 'repo']);

// Run a job, then whatever is picked after it, until back or pick.
async function run(p, job) {
  for (;;) {
    if (job.watch) { const { watch: _, ...j } = job; await watch(p, j); return 'menu'; }
    process.stdout.write(CLEAR);
    const res = runJob(p, job);
    const next = await afterRun(p, job, res);
    if (typeof next === 'string') return next;
    job = next;
  }
}

// The parts of a project, under headings: checks, then the tests.
function partItems(p, gs) {
  const secs = new Map();
  for (const g of gs) {
    if (g.id === 'perf') continue;  // has its own entry: Custom benchmark
    const sec = CHECK_IDS.has(g.id) ? 'Checks' : p.kind === 'py' ? 'Exercises' : /^ft_/.test(g.id) ? 'Functions' : 'Tests';
    let hint = g.label.startsWith(g.id + ' · ') ? g.label.slice(g.id.length + 3) : g.label;
    if (hint === g.id || hint === `tests for ${g.id}`) hint = '';
    if (!secs.has(sec)) secs.set(sec, []);
    secs.get(sec).push({ label: g.id, hint, value: g.id });
  }
  return [...secs].flatMap(([sec, its]) => [{ section: sec }, ...its]);
}

async function projectMenu(p) {
  const tag = p.kind === 'py' ? 'Python' : 'C';
  const gs = groups(p);
  if (gs === null) { console.log(red(`Tester ${p.tester} is missing.`)); await pause(); return; }
  const n = gs.filter((g) => g.id !== 'perf').length;
  const parts = partItems(p, gs);
  const git = inGit(p.dir);
  const job = (only = [], extra = [], more = {}) => ({ only, extra, ...more });
  const menuState = {}, pickState = {}, watchState = {};

  // after a run, `c` opens the part picker straight away
  let next = null;
  for (;;) {
    const items = [{ section: 'Test' }];
    const last = lastJob(p.dir);
    if (last) items.push({ label: 'Run again', hint: jobText(last), value: ['job', last] });
    if (last && Array.isArray(last.failed) && last.failed.length) {
      const n = last.failed.length;
      items.push({ label: `Only the ${n} failed`, hint: last.failed.join(', '), value: ['job', job(last.failed, last.extra, { commit: last.commit })] });
    }
    if (p.current) {
      const ex = p.spec.exercises.find((e) => e.id === p.current);
      items.push({ label: `Test ${p.current}`, hint: `you are here · ${ex.file}`, value: ['job', job([p.current])] });
    }
    items.push({ label: 'Test everything', value: ['job', job()] });
    if (p.kind === 'py' || QUICK[p.id]) items.push({ label: 'Quick test', hint: p.kind === 'py' ? 'no mypy' : QUICK[p.id], value: ['job', job([], ['--quick'])] });
    items.push({ label: 'Choose what to test', hint: `${n} ${p.kind === 'py' ? 'exercises' : 'parts'}`, value: ['pick'] });
    items.push({ label: 'Watch mode', hint: 'runs again each time you save', value: ['watch'] });
    if (p.kind === 'py') items.push({ label: 'Lint only', hint: 'flake8 + mypy', value: ['job', job([], ['--lint-only'])] });
    if (p.id === 'push_swap') items.push({ label: 'Custom benchmark', hint: 'you pick the size and the runs', value: ['perf'] });
    items.push({ section: 'Project' });
    if (git) items.push({ label: 'Test the last commit', hint: 'only what git has, like the moulinette', value: ['job', job([], [], { commit: true })] });
    items.push({ label: 'Clean the project', hint: p.kind === 'py' ? '__pycache__, .mypy_cache' : '.o, a.out, core files', value: ['clean'] });
    items.push({ gap: true }, { label: 'Back', hint: 'all projects, another folder', value: ['back'] });

    const c = next === 'pick' ? ['pick'] : await select({ title: p.name, sub: short(p.dir), tag, items, enter: 'run', state: menuState, status: lastStatus(last), talk: projectTalk(last) });
    next = null;
    if (!c || c[0] === 'back') return;
    if (c[0] === 'job') next = await run(p, c[1]);
    else if (c[0] === 'clean') await cleanProject(p.dir);
    else if (c[0] === 'pick') {
      const pick = await select({ title: p.name, tag: 'choose what to test', sub: 'enter runs the current line · space ticks several', items: parts, multi: true, enter: 'run', state: pickState });
      if (pick) next = await run(p, job(pick));
    } else if (c[0] === 'watch') {
      const pick = await select({
        title: p.name, tag: 'watch mode', sub: 'what to run again each time you save a file', multi: true, enter: 'start', state: watchState,
        items: [{ label: 'everything', value: '*' }, ...parts],
      });
      if (pick) next = await run(p, job(pick.includes('*') ? [] : pick, [], { watch: true }));
    } else if (c[0] === 'perf') {
      const num = (s, d) => (/^\d+$/.test(s) ? s : d);
      const size = num(await prompt('Stack size [100]: '), '100');
      const runs = num(await prompt('Number of runs [20]: '), '20');
      next = await run(p, job(['perf'], ['--size', size, '--runs', runs]));
    }
  }
}

async function mainMenu(start) {
  let dir = start;
  let auto = true;    // a single project found: open it straight away
  const mainState = {};
  for (;;) {
    const found = detect(dir);
    if (auto && found.length === 1) { auto = false; await projectMenu(found[0]); continue; }
    auto = false;
    const where = (f) => {
      const rel = path.relative(dir, f.dir);
      const at = !rel ? 'this folder' : rel.startsWith('..') ? short(f.dir) : rel + '/';
      const r = (lastJob(f.dir) || {}).result;
      const score = r ? ` · last run ${r.ok}/${r.total}${r.ok === r.total ? ' ✔' : ''}` : '';
      return at + (f.current ? ` · you are in ${f.current}` : '') + score;
    };
    const items = [];
    if (found.length) items.push({ section: 'Projects' }, ...found.map((f) => ({ label: f.name, hint: where(f), value: ['proj', f] })));
    items.push({ section: 'Other' });
    items.push({ label: 'Open another folder', value: ['dir'] });
    items.push({ label: 'Choose the project type', hint: 'if detection is wrong', value: ['force'] });
    items.push({ label: 'Clean this computer', hint: 'caches, trash, old versions', value: ['pc'] });
    items.push({ gap: true }, { label: 'Quit', value: ['quit'] });
    const title = found.length ? `${found.length} project${found.length > 1 ? 's' : ''} found` : 'No 42 project found here';
    const talk = found.length ? ["Hi, I'm Moulinette.", 'Enter opens a project.', 'I only walk in the menus, never during a test.']
      : ['No project here. Open another folder?', "Hi, I'm Moulinette."];
    const c = await select({ title, sub: short(dir), items, enter: 'open', back: 'quit', state: mainState, talk });
    if (!c || c[0] === 'quit') return;
    if (c[0] === 'proj') await projectMenu(c[1]);
    else if (c[0] === 'pc') await cleanPc();
    else if (c[0] === 'force') {
      const all = [
        ...['C', 'Sysadmin', 'Network', 'Web'].flatMap((g) => [{ section: g },
          ...C_PROJECTS.filter((pr) => pr.group === g).map((pr) => ({ label: pr.name, value: { ...pr, kind: 'c', dir } }))]),
        { section: 'Python' },
        ...SPECS.map((sp) => ({ label: sp.title, value: { id: sp.project, name: sp.title, tester: 'py/run_tests.py', spec: sp, kind: 'py', dir } })),
        ...C_PROJECTS.filter((pr) => pr.group === 'Python').map((pr) => ({ label: pr.name, value: { ...pr, kind: 'c', dir } })),
      ];
      const pick = await select({ title: 'Which project is this folder?', sub: short(dir), items: all });
      if (pick) await projectMenu(pick);
    } else if (c[0] === 'dir') {
      const subs = subdirs(dir).map((d) => ({ label: path.basename(d) + '/', value: d }));
      const pick = await select({
        title: 'Open a folder', sub: short(dir), enter: 'open',
        items: [{ label: '..', hint: 'parent folder', value: path.dirname(dir) }, { label: 'Type a path', value: '?' },
          ...(subs.length ? [{ section: 'Folders' }, ...subs] : [])],
      });
      if (pick === '?') {
        const t = await prompt('Path: ');
        const r = path.resolve(dir, t.replace(/^~/, HOME));
        if (isDir(r)) { dir = r; auto = true; mainState.pos = 0; }
      } else if (pick) { dir = pick; auto = true; mainState.pos = 0; }
    }
  }
}

// ---------------------------------------------------------------- update

// Pulls the latest tests from GitHub at each launch (the owner, 2026-12-03:
// about 0.4 s when there is nothing new), silent when there is no network or
// it is slow, never touches a checkout with local changes. After an update,
// the new version runs the command.
function update(force = false) {
  if (!exists(ROOT, '.git') || process.env.NEXT_NO_UPDATE) return;
  removeStaleLocks(path.join(ROOT, '.git'));
  const git = (...a) => gitIn(ROOT, a);
  const st = git('status', '--porcelain', '--untracked-files=no');
  if (st.status !== 0) { if (force) console.log(yellow('git is not available: update skipped')); return; }
  if (st.stdout.trim()) {
    if (force) console.log(yellow(`local changes in ${short(ROOT)}: update skipped`));
    return;
  }
  if (force) console.log(dim('checking for updates...'));
  // at launch: one line while it checks, wiped once it is done
  const shown = !force && tty;
  if (shown) process.stdout.write(dim(' checking for updates…'));
  // commits of this copy that are on no branch of GitHub (a developer's
  // own work): counted before the fetch moves the remote branches
  const own = git('rev-list', '--count', 'HEAD', '--not', '--remotes').stdout.trim();
  // only the fetch needs the network, so only the fetch gets a short timeout
  const fetched = gitIn(ROOT, ['fetch', '--quiet', 'origin'], { timeout: force ? 15000 : 2000 }).status === 0;
  if (shown) process.stdout.write('\r\x1b[K');
  if (!fetched) { if (force) console.log(yellow('no network: update skipped')); return; }
  // a detached HEAD or a branch with no upstream never updates: put the
  // install back on main, following origin/main (the tree is clean)
  if (git('rev-parse', '--abbrev-ref', 'HEAD').stdout.trim() === 'HEAD') {
    const back = git('rev-parse', '--verify', '--quiet', 'refs/heads/main').status === 0
      ? git('checkout', '--quiet', 'main') : git('checkout', '--quiet', '-b', 'main', '--track', 'origin/main');
    if (back.status !== 0) { if (force) console.log(yellow('detached HEAD and no main branch: update skipped')); return; }
  }
  if (git('rev-parse', '--abbrev-ref', '@{u}').status !== 0) git('branch', '--quiet', '--set-upstream-to=origin/main');
  // origin/stable: the last commit of main that passed the CI
  // (.github/workflows/ci.yml moves it). Without it, main itself.
  const to = git('rev-parse', '--verify', '--quiet', 'refs/remotes/origin/stable').status === 0 ? 'origin/stable' : '@{u}';
  const rl = git('rev-list', '--count', `HEAD..${to}`);
  if (rl.status !== 0) { if (force) console.log(yellow('no upstream branch: update skipped')); return; }
  const behind = rl.stdout.trim();
  if (!behind || behind === '0') { if (force) console.log(green('42next is up to date')); return; }
  // local, no timeout: a merge killed halfway leaves a lock behind
  let r = git('merge', '--ff-only', '--quiet', to);
  // GitHub's history was rewritten (no fast-forward): a copy with nothing
  // of its own and no local change simply takes the new one
  if (r.status !== 0 && own === '0') r = git('reset', '--quiet', '--hard', to);
  if (r.status === 0) {
    console.log(green(`42next updated (${behind} new commit${behind === '1' ? '' : 's'}): `) + dim(git('log', '-1', '--format=%s').stdout.trim()));
    // this process still runs the old code: let the new one finish the
    // install now (shortcuts, folder move), not at the next command
    const fresh = { stdio: 'inherit', env: { ...process.env, NEXT_NO_UPDATE: '1' } };
    spawnSync(process.execPath, [path.join(ROOT, 'bin', '42next.js'), '--post-update'], fresh);
    // and the command you typed, by the new code (its new menu, new testers)
    if (!force) {
      const again = spawnSync(process.execPath, [path.join(ROOT, 'bin', '42next.js'), ...process.argv.slice(2)], fresh);
      process.exit(again.status ?? 0);
    }
  } else if (force) console.log(red('update failed: ') + (r.stderr || '').trim());
}

// A git killed halfway (closed terminal, timeout) can leave *.lock files, and
// every later git command fails. A lock older than 10 minutes belongs to nobody.
function removeStaleLocks(gitDir) {
  const old = Date.now() - 10 * 60 * 1000;
  const check = (p) => { try { if (fs.statSync(p).mtimeMs < old) fs.rmSync(p, { force: true }); } catch { /* no lock */ } };
  ['index.lock', 'HEAD.lock', 'ORIG_HEAD.lock', 'FETCH_HEAD.lock', 'packed-refs.lock', 'config.lock', 'shallow.lock'].forEach((n) => check(path.join(gitDir, n)));
  const walk = (d) => ls(d).forEach((n) => { const p = path.join(d, n); if (isDir(p)) walk(p); else if (n.endsWith('.lock')) check(p); });
  walk(path.join(gitDir, 'refs'));
}

// Short names for installs made by install.sh before they existed: 42n,
// and 42 unless another tool (42-cli...) already uses that name.
function shortcuts() {
  if (process.platform === 'win32') return;
  const bin = path.join(HOME, '.local', 'bin');
  const main = path.join(bin, '42next');
  const real = (p) => { try { return fs.realpathSync(p); } catch { return ''; } };
  if (!real(main) || real(main) !== real(path.join(ROOT, 'bin', '42next.js'))) return;
  let target;
  try { target = fs.readlinkSync(main); } catch { return; }
  const onPath = (n) => (process.env.PATH || '').split(path.delimiter).some((d) => d && exists(d, n));
  // 42-cli links 42 again on each of its updates: 42 goes back to 42next,
  // 42-cli keeps its own 42cli name
  const short42 = path.join(bin, '42');
  let cli = '';
  try { cli = fs.readlinkSync(short42); } catch { /* not a link */ }
  if (/[\\/]42-cli[\\/]/.test(cli)) {
    try {
      const alias = path.join(bin, '42cli');
      try { fs.lstatSync(alias); } catch { fs.symlinkSync(cli, alias); }
      fs.unlinkSync(short42);
      fs.symlinkSync(target, short42);
      console.log(dim('42 opens 42next again; 42-cli stays available as 42cli'));
    } catch { /* read-only */ }
  }
  for (const name of ['42n', '42']) {
    const p = path.join(bin, name);
    try { fs.lstatSync(p); continue; } catch { /* free */ }
    if (name === '42' && onPath('42')) continue;
    try { fs.symlinkSync(target, p); console.log(dim(`shortcut added: ${name} (same as 42next)`)); } catch { /* read-only */ }
  }
}

// Older installs lived in ~/42next. Move them to ~/.local/share/42next (out of
// sight), point the ~/.local/bin/42next link there and run again from there.
// Only for an install made by install.sh: a clone elsewhere is never moved.
function migrate() {
  if (process.platform === 'win32') return;
  const real = (p) => { try { return fs.realpathSync(p); } catch { return ''; } };
  const old = path.join(HOME, '42next');
  const dest = path.join(HOME, '.local', 'share', '42next');
  const link = path.join(HOME, '.local', 'bin', '42next');
  // a symlinked ~/42next points to a clone elsewhere: leave it
  try { if (!fs.lstatSync(old).isDirectory()) return; } catch { return; }
  if (real(ROOT) !== real(old) || fs.existsSync(dest)) return;
  if (real(link) !== path.join(real(old), 'bin', '42next.js')) return;
  const origin = gitIn(old, ['remote', 'get-url', 'origin']).stdout;
  if (!origin.includes('maxencelobry/42next')) return;
  try {
    fs.mkdirSync(path.dirname(dest), { recursive: true });
    fs.renameSync(old, dest);
  } catch { return; }
  try {
    fs.symlinkSync(path.join(dest, 'bin', '42next.js'), link + '.new');
    fs.renameSync(link + '.new', link);
  } catch {
    try { fs.rmSync(link + '.new', { force: true }); fs.renameSync(dest, old); } catch { /* keep the move */ }
    return;
  }
  console.log(dim(`42next moved to ${short(dest)}`));
  process.on('SIGINT', () => {}); // ctrl-c belongs to the new process
  const r = spawnSync(process.execPath, [link, ...process.argv.slice(2)], { stdio: 'inherit' });
  process.exit(r.status ?? 1);
}

// ---------------------------------------------------------------- CLI

const HELP_ROWS = [
  ['42next', 'menu (finds the project around the current folder)'],
  ['42next <folder>', 'menu on that folder'],
  ['42next all', 'test the whole detected project, no menu'],
  ['42next quick [part...]', 'same, skip the slow checks (valgrind, big benchmarks, mypy)'],
  ['42next <part...>', 'test only these parts: ft_split, ex3, c, p100...'],
  ['42next <file...>', 'test the parts of these files: ft_split.c, ex3/main.py'],
  ['42next list', 'list the testable parts of the detected project'],
  ['42next watch [part...]', 'run again each time you save a file'],
  ['42next commit [part...]', 'test the last git commit only (what is graded)'],
  ['42next failed', 'run again only the parts that failed last time'],
  ['42next lint [part...]', 'only flake8 + mypy (Python), only norminette (C)'],
  ['42next perf 500 20', 'push_swap: benchmark 500 numbers, 20 runs'],
  ['42next clean', 'clean the project (__pycache__, .mypy_cache, .o...)'],
  ['42next clean-pc', 'clean caches on this computer'],
  ['42next update', 'get the latest tests now (also automatic, at each launch)'],
];
const HELP = `${blue(bold('42next'))} ${dim('- tester for 42 projects. Run it in your project folder.')}
${dim('Shorter: 42n and 42 are the same command (42-cli, if you have it, stays on 42cli).')}

${HELP_ROWS.map(([c, what]) => `  ${blue(c.padEnd(25))}${what}`).join('\n')}

  ${dim('Options go to the tester: --verbose (passing checks too), --keep (keep the')}
  ${dim('build folder), --quick, --no-color. Example: 42next ft_split --verbose')}
`;

// A word of the command line is a part name, or a file / folder of the
// project: ft_split.c -> ft_split, ex3/main.py -> ex3. null: no part matches.
function partOf(p, gs, w) {
  const id = w.replace(/[/\\]$/, '');
  if (gs.some((g) => g.id === id)) return id;
  if (!fs.existsSync(w)) return id;   // not a file: the tester says if the name is unknown
  if (p.kind === 'c') {
    const base = path.basename(w).replace(/(_bonus)?\.c$/, '');
    return gs.some((g) => g.id === base) ? base : null;
  }
  if (p.kind !== 'py') return null;
  const rel = path.relative(p.dir, path.resolve(w));
  const ex = p.spec.exercises.find((e) => e.file === rel.split(path.sep).join('/') || e.file.split('/')[0] === rel.split(path.sep)[0]);
  return ex ? ex.id : null;
}

async function main() {
  const args = process.argv.slice(2);
  // -x / --xxx go to the tester as they are, the rest are commands and parts
  const flags = args.filter((a) => a.startsWith('-'));
  const words = args.filter((a) => !a.startsWith('-'));
  const cwd = process.cwd();
  migrate();
  shortcuts();
  if (args[0] === '--post-update') return;   // run by update() with the new code
  if (flags.includes('-h') || flags.includes('--help') || words[0] === 'help') return console.log(HELP);
  if (words[0] === 'update') return update(true);
  update();
  if (words[0] === 'clean-pc') return cleanPc();
  // a folder opens the menu there, unless it is also a part name (ex1/ in a Python project)
  if (words.length === 1 && isDir(path.resolve(words[0]))) {
    const here = detect(cwd)[0];
    if (!here || !(groups(here) || []).some((g) => g.id === words[0].replace(/[/\\]$/, ''))) return mainMenu(path.resolve(words[0]));
  }
  if (!args.length) return mainMenu(cwd);

  const cmd = ['all', 'quick', 'list', 'watch', 'commit', 'clean', 'failed', 'lint'].includes(words[0]) ? words[0] : '';
  let names = cmd ? words.slice(1) : words;
  // a path that does not exist is a typo, not a part name
  const bad = names.find((w) => /[/\\]|\.(c|h|py)$/.test(w) && !fs.existsSync(w));
  if (bad) { console.log(red(`${bad}: no such file or folder`)); process.exit(2); }
  // a project folder given (42next all ../ft_libft): test that project;
  // a file or a part folder (ex3/): look for the project around it
  let start = cwd;
  const projDir = names.map((w) => path.resolve(w)).find((d) => isDir(d) && (detect(d)[0] || {}).dir === d);
  if (projDir) {
    start = projDir;
    names = names.filter((w) => path.resolve(w) !== projDir);
  } else {
    const file = names.find((w) => fs.existsSync(w));
    if (file) start = path.dirname(path.resolve(file));
  }
  const found = detect(start);
  if (!found.length) { console.log(red(`No 42 project found around ${short(start)}.`)); process.exit(2); }
  const p = found[0];
  // run from a folder above several projects: say which one is tested
  if (found.length > 1 && p.dir !== start && !start.startsWith(p.dir)) {
    const where = (f) => { const r = path.relative(start, f.dir); return r.startsWith('..') ? short(f.dir) : r; };
    const others = found.slice(1, 4).map((f) => `${f.name} (${where(f)})`).join(', ');
    console.log(dim(` testing ${p.name} (${where(p)}) · also here: ${others}${found.length > 4 ? ', ...' : ''} · 42next <folder> picks one`));
  }
  if (cmd === 'clean') return cleanProject(p.dir);
  if (cmd === 'list') {
    console.log(dim(`${p.name} · ${short(p.dir)}`));
    return (groups(p) || []).forEach((g) => console.log(`${g.id.padEnd(16)} ${dim(g.label)}`));
  }
  if (cmd === 'failed') {
    const last = lastJob(p.dir);
    if (!last || !('failed' in last)) { console.log(yellow(`No finished run of ${p.name} yet: run 42next first.`)); process.exit(2); }
    if (Array.isArray(last.failed) && !last.failed.length) { console.log(green(`Nothing failed in the last run of ${p.name} (${jobText(last)}).`)); return; }
    // null: a failed check has no part of its own, so the whole job runs again
    const job = { only: last.failed || last.only, extra: [...last.extra, ...flags.filter((f) => !last.extra.includes(f))], commit: last.commit };
    console.log(dim(` running again: ${jobText(job)}`));
    process.exit(runJob(p, job, false).status ?? 2);
  }

  let only = [];
  // push_swap: `42next perf 500 20` is the custom benchmark (size, runs)
  const nums = p.id === 'push_swap' ? names.filter((w) => /^\d+$/.test(w) && !fs.existsSync(w)) : [];
  const bench = nums.length ? ['--size', nums[0], '--runs', nums[1] || '20'] : [];
  if (nums.length) { names = names.filter((w) => !nums.includes(w)); if (!names.includes('perf')) names.push('perf'); }
  if (names.length) {
    const gs = groups(p) || [];
    for (const w of names) {
      const id = partOf(p, gs, w);
      if (id === null) console.log(yellow(`${w}: no part of ${p.name} matches this file (42next list shows them)`));
      else if (!only.includes(id)) only.push(id);
    }
    if (!only.length) process.exit(2);
  }
  let extra = [...(cmd === 'quick' && !flags.includes('--quick') ? ['--quick', ...flags] : flags), ...bench];
  if (cmd === 'lint') {
    // Python specs: flake8 + mypy of each exercise. Others: their own lint
    // group (A-Maze-ing, Pacman: flake8 + mypy), or norminette for C
    const ids = (groups(p) || []).map((g) => g.id);
    const group = ['lint', 'norm'].find((g) => ids.includes(g));
    if (p.kind === 'py') extra = ['--lint-only', ...flags];
    else if (group) {
      if (only.length) console.log(dim(` lint checks the whole ${p.name} project, not one part`));
      only = [group];
    } else { console.log(yellow(`${p.name} has no lint check.`)); process.exit(2); }
  }
  if (cmd === 'watch') return watch(p, { only, extra });
  process.exit(runJob(p, { only, extra, commit: cmd === 'commit' }, false).status ?? 2);
}

// output piped into `head` or a closed terminal: stop quietly, no stack trace
process.stdout.on('error', (e) => { if (e.code === 'EPIPE') process.exit(0); throw e; });
main().catch((e) => { console.error(red(e.stack)); process.exit(1); });
