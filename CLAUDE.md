# 42next: notes for Claude sessions

42next is a zero-config tester for 42 projects. `bin/42next.js` (Node, no dependencies) holds the menu, detection, cleaner and updater. The real tests live in `testers/<project>/run.py` (Python stdlib only, 3.9+). They share `testers/common/core.py`.

## Owner rules (decided with the owner, keep them)

- The owner writes in informal French: answer in French. Everything the tool prints, the README and the code comments are in English.
- Commits: author `mlobry <maxence.lobry@learner.42.tech>` (set in the local git config of the repo, never the owner's personal account), with `Co-Authored-By: Claude <noreply@anthropic.com>`. When a task is finished and checked, commit and push to `main` without asking (the owner asked for this, 2026-11-16).
- Concrete and direct. No bling: no achievements, stats, fun facts, settings or i18n. A clean interface is fine. One exception, asked by the owner (2026-12-03): Moulinette, the cat of the menus (she walks under the list, sits, and says one useful thing: what failed, a key to try), and the menu in the blue of the README badges (#4f9dff) on the terminal's own background, a "LAST RUN" box, a card after each run. Menus only, never during a test; she stays away on small screens, without a TTY, with TERM=dumb or CI; `m` hides her.
- Zero config. Everything is auto-detected or passed as an argument.
- No exam mode. The README points to https://42exam.net/ for exams.
- A check must come from the subject PDF (or the moulinette report). Nothing from memory, evaluation sheets or the internet. If it is not in the subject, it is not a KO.
- Memory checks: only where Tripouille, francinette and 42-cli look (the moulinette does not look elsewhere). That means valgrind on each test binary, per-case leak tracking (malloc wrapper), and ASan as a fallback when valgrind is missing.
- Never modify the tested project: build and run in a temporary copy (`core.Workspace`). Never leave `__pycache__` / `.mypy_cache` behind (`python -B`, mypy cache in /tmp).
- New projects are added as the owner progresses in the Common Core, when they drop the subject PDF in ~/Downloads.
- Only the current subject counts (the owner, 2026-11-20). Something from an older subject is a KO wherever the current subject says otherwise, and is noted with `rep.old_subject(...)` so `finish()` lists it under "older subject". Pass the version to `core.header(..., subject="1.3")` (Python specs: the "Subject vX" at the start of `note`). An extra the current subject does not forbid (a `bonus` rule) is only listed there, not a KO.

## Severity, the same in every tester

- `KO`: the subject or the moulinette requires it and it is broken.
- `WARN`: up to the evaluator, or not written in the subject. Examples: a Python builtin outside the subject's authorized list, libft over-allocation, a reworded message.
- `SKIP`: a tool is missing, or the part was skipped on purpose (`--quick`).

Decided cases: `super()` is accepted in Garden Guardian ex3/ex4. For push_swap with 2 or 3 numbers, using more operations than the BFS minimum is a KO ("smallest list possible" in the subject). For 4 or 5 numbers it is shown as info only. Global variables and file-scope `static` variables are a KO in libft, get_next_line and ft_printf (the owner, 2026-11-30, even though the ft_printf v1.1 PDF does not say it); in push_swap a file-scope static stays a WARN. A static archive that cannot be linked into a shared object (no -fPIC) is only a note (`core.shared_object_note`), never a KO or a WARN: no subject asks for it. Fly-in: the subject does not say on which turn a restricted move (2 turns) is printed, so both readings (when the drone leaves, when it arrives) are accepted; more turns than the best possible is a WARN (the tester's maps have their best worked out by an exact search); a benchmark target is a KO only for a map file whose name and drone count match a map of the subject. Codexion: a global is a KO, a file-scope static a WARN, ThreadSanitizer findings a WARN. The Answer Protocol: the RFC 42TAP is an intra attachment, not in the PDF; only the subject's example exchanges are checked byte for byte. The AI projects (call me maybe, RAG, Agent Smith) never download a model nor call an API during a run: a model already in the Hugging Face cache is used, else SKIP.

## Tester contract

```
python3 -B run.py --project DIR [--only g1,g2] [--list] [--quick] [--verbose] [--keep] [--no-color]
```

- `--list` prints one `id<TAB>label` line per group. Group names are shared: `files`, `norm`, `makefile`, `functions`, `readme`, `repo`, then the tests (one group per function / conversion / exercise).
- Output: `core.header()` line, `== section ==`, `KO`/`WARN`/`SKIP` with the exact call, expected and got, then `RESULT x/y`.
- Exit codes: 0 all passed, 1 failure, 2 setup problem.
- Env from the menu: `NEXT42_FAILED=path` makes `Report.finish()` write the failed group ids (one per line, `*` if a failed section has no group id). Map a section to its group with `rep.section(name, gid=...)` or `rep.alias`. `NEXT42_PROJECT_LABEL` replaces the path in `core.header()` (last-commit runs).
- Python projects: `testers/py/run_tests.py` plus one JSON spec per subject in `testers/py/specs/`.

## Speed (2026-12-01)

The owner wants the tool as fast as possible, with the same results. How the testers do it, keep it that way:

- Groups run at the same time, in threads, each with a `core.Recorder` instead of the Report; the main thread replays them in the usual order. A group run in a thread never calls `print` (use `rep.echo`) nor touches the Report's counters (use `rep.silent_ko`).
- The student's programs wait for a slot (a semaphore of one per CPU), so a run gets the time it would get alone and the timeouts mean the same. Re-check "the group already stopped" (timeouts) once the slot is free.
- valgrind runs first without `--track-origins` (`core.valgrind(..., origins=False)`), again with it only when the run is not clean.
- The makefile checks (make, relink, make re) run in their own copy; the tests use `make -j` (plain `make` when that fails).
- Caches between runs, in `~/.cache/42next-*`: compiled test objects (`core.compile_objects`), mypy (`core.mypy_cache`), the list of parts (CLI).
- The owner's projects are on a Windows disk read through WSL (`/mnt/c`), where every file read and git command is slow: read the files from the workspace copy, not from the project; make a second copy from the first (`core.Workspace(..., source=ws)`); run git once (or several git commands at the same time).
- Ctrl-C must still stop at once: a flag that keeps new programs from starting (A-Maze-ing kills its pty programs, they are in their own session).

## CI/CD (2026-12-03, asked by the owner)

`.github/workflows/ci.yml` runs on every push: lint, Python 3.9 / 3.13 and Node 18 / 24, the battery (smoke cases only: no student project ever goes to the CI, its logs are public), install.sh on Ubuntu and macOS. When all of it passes on main, the commit is pushed to the `stable` branch, and installs update to `origin/stable` (`update()` in bin/42next.js, install.sh). After a push, check the run (`gh run list`): a red run means nobody gets the commit. `release.yml` makes a GitHub release for a `vX.Y.Z` tag.

## Checks before a commit

`flake8 testers dev`, `mypy --cache-dir /tmp/x --ignore-missing-imports <file>` on each run.py, `node --check bin/42next.js`, `bash -n` on the shell scripts. Then the battery, in WSL or Linux (about 3 min, 2 of them for the "gnl hang everywhere" case):

```
python3 -I dev/battery.py <the owner's projects folders>
```

(The folders are in the private notes of the Claude sessions, not here: the owner's projects must never appear in this public repository, its CI or its logs.) It runs every tester on the owner's projects (the submitted ones, then the work in progress), as they are and with injected bugs, plus smoke cases for the testers with no sample project. `dev/baseline.json` holds the RESULT line of each project as it is: after a change that adds or removes a check on purpose, check the new numbers, then run with `--update`. A new check or tester gets its own injected-bug case in `dev/battery.py`.
