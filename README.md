# 42next

[![CI](https://img.shields.io/github/actions/workflow/status/maxencelobry/42next/ci.yml?branch=main&style=flat-square&label=CI&labelColor=0a1628)](https://github.com/maxencelobry/42next/actions/workflows/ci.yml)
[![stars](https://img.shields.io/github/stars/maxencelobry/42next?style=flat-square&color=4f9dff&labelColor=0a1628)](https://github.com/maxencelobry/42next/stargazers)
[![license](https://img.shields.io/badge/license-MIT-4f9dff?style=flat-square&labelColor=0a1628)](LICENSE)
[![node](https://img.shields.io/badge/node-18%2B-4f9dff?style=flat-square&labelColor=0a1628)](https://nodejs.org/en/download)
[![python](https://img.shields.io/badge/python-3.9%2B-4f9dff?style=flat-square&labelColor=0a1628)](https://www.python.org/downloads/)

A tester for 42 projects. It finds your project and shows exactly what is wrong.

## Install

```sh
curl -fsSL https://raw.githubusercontent.com/maxencelobry/42next/main/install.sh | bash
```

Needs `node` 18+, `python3` and `git`.

<details>
<summary><b>Windows</b></summary>

<br>

For C projects, install [WSL](https://learn.microsoft.com/en-us/windows/wsl/install), open Ubuntu and run the command above.

For Python projects only, in PowerShell:

```powershell
git clone https://github.com/maxencelobry/42next.git $env:LOCALAPPDATA\42next
cd $env:LOCALAPPDATA\42next
npm install -g .
```

</details>

<details>
<summary><b>Optional tools</b></summary>

<br>

A check that needs a missing tool is skipped, and the end of the run shows
the command that installs it on your machine. On Ubuntu:

```sh
sudo apt install build-essential valgrind pipx      # cc, make, valgrind
pipx install norminette flake8 mypy
```

Uninstall:

```sh
find ~/.local/bin -lname '*42next*' -delete   # 42next, 42n, 42 (only ours)
rm -rf ~/.local/share/42next ~/.cache/42next-*
```

`~/.cache/42next-*` holds what 42next reuses between runs (the test programs it compiles, a mypy cache, the list of parts): a few MB, safe to delete.

</details>

## Usage

```sh
42next            # menu
42next all        # test everything
42next ft_split   # test one function (or ex3, a file...)
42next clean      # delete __pycache__, .mypy_cache, .o...
```

Run it in your project folder, in `ex3/`, or in a parent folder.

Shorter: `42n` and `42` are the same command. With
[42-cli](https://github.com/brunogo25/42-cli) installed, `42` opens 42next
and 42-cli stays available as `42cli`.

<details>
<summary><b>All commands</b></summary>

<br>

| Command | Does |
| --- | --- |
| `42next` | menu for the project around the current folder |
| `42next <folder>` | menu for that folder |
| `42next all` | test everything, no menu |
| `42next quick` | same, skip the slow checks (valgrind, big benchmarks, mypy) |
| `42next ft_split ex3 p` | test only these parts |
| `42next ft_split.c ft_strjoin.c` | test the parts of these files (or `ex3/main.py`) |
| `42next ft_split --verbose` | options go to the tester: `--verbose`, `--keep`, `--quick`, `--no-color` |
| `42next list` | list what can be tested |
| `42next watch ft_split` | test again each time you save a file |
| `42next commit` | test the last git commit only: what is graded |
| `42next failed` | run again only the parts that failed last time |
| `42next lint` | only flake8 + mypy (Python), only norminette (C) |
| `42next perf 500 20` | push_swap: benchmark 500 numbers, 20 runs |
| `42next clean` | delete `__pycache__`, `.mypy_cache`, `.o`, `a.out`... in the project |
| `42next clean-pc` | free disk space: caches, old versions, trash |
| `42next update` | get the latest tests now (also automatic, at each launch: the last version that passed the CI) |
| `42next help` | show this list |

Menu keys: `↑↓` move, `enter` or `→` select, `1-9` jump, `space` tick, `/` search
(type a few letters: `/split`), `q` or `←` back. Long lists of functions are
shown in columns: `←→` go from one column to the next.

After a run: `r` run again, `f` only the failed parts, `c` choose other parts,
`w` watch (run again on save), `k` keep the build folder. `ctrl-c` stops a
test and keeps the menu. The last run is at the top of the menu, its score
and failed parts on the line under the title.

Moulinette, the cat, walks under the menus and tells you what failed last
time. She never moves during a test, and `m` hides her.

</details>

## Projects

| Project | What is tested |
| --- | --- |
| libft | every function vs libc, edge cases, malloc failure, leaks, crashes |
| ft_printf | every conversion vs the real `printf`, bytes and return value, flags as warnings |
| get_next_line | `BUFFER_SIZE` 1 to 10000000, stdin, invalid fd, read errors, leaks, several fds as warnings |
| push_swap | errors, 2 to 5 numbers vs the fewest moves, 100 / 500 benchmarks, `--bench` |
| Born2beRoot | `signature.txt` and the VM disk sha1 on your computer; inside the VM, every server check (partitions, SSH, UFW, sudo, password policy, cron, monitoring.sh) |
| NetPractice | the 10 exports of "Get my config" at the root, every IP, mask and route, the README |
| Inception | docker-compose.yml, Dockerfiles, nginx TLS, restart, network, volumes, secrets, the docs, and the running stack when docker is up |
| Python | output line by line, authorized functions, type hints, flake8, mypy |
| A-Maze-ing | 30+ bad configs, every maze checked (walls, border, connectivity, 3x3 areas, shortest path, perfect, "42", seed), the menu, the `mazegen` package |
| Pacman | Makefile rules, lint, bad arguments, configs and highscores, the game played headless with pygame, functions with no MLX equivalent (sound, joystick, OpenGL, widgets: WARN), README in English |
| Fly-in | 25 bad maps, every turn replayed (moves, blocked and restricted zones with D<ID>-<connection> then D<ID>-<zone>, zone and connection capacity, all drones delivered), unsolvable and disconnected maps, fewest turns, 120 drones, your map files against the fewest turns possible (exact search) and the subject's table |
| Codexion | Makefile at the root, norminette on every file, Makefile (relink, -pthread), allowed functions, no global, README in English, every log line read back (format, take/take/compile/debug/refactor cycle, neighbours never compiling together, cooldown, durations), burnout printed within 10 ms and nothing after, end after N compiles, fifo and edf, invalid arguments, repeated runs, 200 coders, valgrind, ThreadSanitizer (WARN) |
| The Answer Protocol | the building tool of the language (Makefile, or Cargo aliases / Go / build.zig / CMake targets); the server on 127.0.0.1: the subject's example replies and events byte for byte, every command known, items (no duplication, by ID / name / multi-word), the map explored (8+ rooms, a loop, NPCs), combat (100 HP, respawn), malformed commands, TCP framing and UTF-8, disconnects and a reset client mid-broadcast, 25 players, a broken world refused, the logs; the CLI client against a server of 42next; a real GUI toolkit (not curses) |
| call me maybe | files and uv deps, 14 bad inputs, every output checked against the schema (keys, names, argument types) with a test model that breaks unconstrained decoders, edge prompts, decoys for keyword heuristics, accuracy and speed with Qwen3-0.6B when it is downloaded |
| Agent Smith | the sandbox attacked (imports, builtins, files, network, timeout, memory), an unknown MCP server over stdio and HTTP, the 9 MCP tools on a git repository, the MBPP agent with a scripted local model (feedback, limits, retries, solution.json), the interactive REPL (exit / EOF), several allowed_directories, `.*` imports, run_tests(code, test_list) JSON, no final_answer MCP tool, TESTBED_PATH, Pydantic models, the benchmark report (5 models, 2 providers) |
| RAG against the machine | Makefile rules, lint, the 8 pydantic models, `python -m src`, Fire commands and 21 degenerate arguments, index / search_dataset / evaluate on a small repository written by the tester (JSON format, file_path as in the corpus, every source inside its file, max_chunk_size, recall@5), 200 questions in 90 s, answers with Qwen3-0.6B when it is already cached, the moulinette's run when the vLLM attachment is in data/ |
| ft_transcendence | frontend / backend / database, Privacy Policy and Terms pages, compose file and one command, HTTPS setup and published ports, .env / .env.example and leaked keys, hashing / validation / SQL / XSS hints, the 14 module points (types, dependencies), README sections and roles, commits from every member, and the running stack (TLS, plain HTTP, main page and its scripts) when it is up |

For the live Inception checks, start your stack with `make` first: 42next
only reads the running containers, it never starts or stops them. Run it on
the Inception VM itself to check the domain in `/etc/hosts` and the volumes
in `/home/<login>/data` too.

Inside the Born2beRoot VM, `42next` (any folder) runs the server checks as
root: sudo asks your password, nothing is changed. A VM set up as the
subject asks has no node and no curl: this one line (busybox is always
there on Debian) runs the same checks:

```
busybox wget -qO /tmp/check.sh https://raw.githubusercontent.com/maxencelobry/42next/main/testers/born2beroot/check.sh && sudo bash /tmp/check.sh
```

Python covers Growing Code, Code Cultivation, Garden Guardian, Data Quest,
Data Archivist, Code Nexus, The Codex, DataDeck, FuncMage, The Matrix and
Cosmic Data. C projects also get norminette, the Makefile (rules, flags,
relink), forbidden functions and the README.

## Details

Every check comes from the current subject, and the first line of a run
shows its version. A failure shows the exact call, the expected output and
yours. A project made for an older subject gets a KO where the current one
differs, and the end of the run lists what comes from the old one.

- `KO`: the subject requires it.
- `WARN`: up to your evaluator.
- `SKIP`: a tool is missing, or `42next quick` was used.

Your folder is never modified: everything runs in a temporary copy.

A libft without its Makefile or `libft.h` can still test its functions
(`42next ft_strlen`): 42next builds `libft.a` itself and shows a big
warning, since the project fails as it is.

Each push runs the [CI](.github/workflows/ci.yml): flake8 and mypy on every
tester, Python 3.9 to 3.13 and Node 18 to 24, the self-test battery (every
tester on real projects and with injected bugs) and the install on Linux and
macOS. When everything passes, the commit goes to the `stable` branch, and
that is what 42next updates to at launch: a broken commit never reaches you.

For exams, use [42exam.net](https://42exam.net/).

## Resources

- [42-cli](https://github.com/brunogo25/42-cli), [francinette](https://github.com/xicodomingues/francinette), [Tripouille](https://github.com/Tripouille)
- Wrong test or missing case? [Open an issue](https://github.com/maxencelobry/42next/issues) with the subject version and the output.
- Made by mlobry, with [Claude](https://claude.com/claude-code). A ⭐ helps others find it.
