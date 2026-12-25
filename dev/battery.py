"""42next self-test: every tester on real projects, as they are and with
injected bugs, and a check of what it prints.

    python3 -I dev/battery.py PROJECTS... [--only TEXT] [--update] [-j N]

PROJECTS: folders that hold 42 projects (the owner's submitted projects,
their work in progress...). A project is found
by its folder name (ft_libft, ft_printf, ft_growing_code...) up to 3
levels down; the first folder given wins. A case whose project is not there
is skipped. The testers without a sample project still get smoke cases.

The RESULT line of each project as it is, is kept in dev/baseline.json.
--update writes it from this run (after a change that adds or removes a
check on purpose). Exit 0 when every case passes.

The projects are never modified: each case works on its own copy.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTERS = os.path.join(REPO, "testers")
SPECS = os.path.join(TESTERS, "py", "specs")
BASELINE = os.path.join(REPO, "dev", "baseline.json")
HDR = '#include "libft.h"\n'

# Python projects: folder name -> spec
PY = {
    "ft_growing_code": "growing_code", "ft_code_cultivation":
    "code_cultivation", "ft_garden_guardian": "garden_guardian",
    "ft_data_quest": "data_quest", "ft_data_archivist": "data_archivist",
    "ft_code_nexus": "code_nexus", "ft_codex": "the_codex",
    "ft_the_matrix": "the_matrix", "ft_data_deck": "datadeck",
    "ft_funcmage": "funcmage", "ft_cosmic_data": "cosmic_data",
}
# C (and non-spec) projects: folder name -> tester
C = {"ft_libft": "libft", "ft_printf": "printf", "ft_gnl": "gnl",
     "push_swap": "push_swap", "ft_a_maze_ing": "amazeing",
     "netpractice": "netpractice"}
# testers with no sample project: smoke cases only (netpractice has one,
# its smoke cases stay)
SMOKE = ["born2beroot", "netpractice", "inception", "pacman", "flyin",
         "codexion", "answer_protocol", "agent_smith", "transcendence",
         "rag", "call_me_maybe"]
TELEPORT = """import sys

if __name__ == "__main__":
    nb, end = 1, "goal"
    with open(sys.argv[1]) as fh:
        for line in fh:
            key, _, value = line.partition(":")
            if key.strip() == "nb_drones" and value.strip().isdigit():
                nb = int(value)
            elif key.strip() == "end_hub" and value.split():
                end = value.split()[0]
    print(" ".join(f"D{i}-{end}" for i in range(1, nb + 1)))
"""


CODEXION_FAKE = r"""#include <stdio.h>

int	main(int ac, char **av)
{
    (void)av;
    if (ac != 9)
        return (1);
    printf("0 1 has taken a dongle\n0 1 has taken a dongle\n"
        "0 1 is compiling\n");
    printf("0 2 has taken a dongle\n0 2 has taken a dongle\n"
        "0 2 is compiling\n");
    printf("100 1 is debugging\n100 2 is debugging\n");
    return (0);
}
"""
CODEXION_MAKEFILE = ("NAME = codexion\n\nall: $(NAME)\n\n$(NAME): main.c\n"
                     "\tcc -Wall -Wextra -Werror main.c -o $(NAME)\n\n"
                     "clean:\n\nfclean: clean\n\trm -f $(NAME)\n\n"
                     "re: fclean all\n")
FAKE_TAP = """import socket, sys, threading

def serve(c):
    c.sendall(b"OK hello proto=1\\n")
    buf = b""
    while True:
        data = c.recv(4096)
        if not data:
            return
        buf += data
        while b"\\n" in buf:
            _, _, buf = buf.partition(b"\\n")
            c.sendall(b"OK\\n")

s = socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("127.0.0.1", int(sys.argv[1])))
s.listen(8)
while True:
    threading.Thread(target=serve, args=(s.accept()[0],), daemon=True).start()
"""
SMITH_PYPROJECT = """[project]
name = "box"
requires-python = ">=3.10"

[project.scripts]
sandbox = "box:main"
"""
SMITH_BOX = """import json
import resource
import signal
import sys


def main():
    cfg = json.load(open(sys.argv[1])) if len(sys.argv) > 1 else {}
    mb = cfg.get("max_memory_mb", 512)
    try:
        resource.setrlimit(resource.RLIMIT_AS, (mb << 20, mb << 20))
    except (ValueError, OSError):
        pass    # macOS refuses it

    def stop(*_):
        raise TimeoutError("timed out")
    signal.signal(signal.SIGALRM, stop)
    for block in sys.stdin.read().split("\\n\\n"):
        if block.strip():
            signal.alarm(cfg.get("max_execution_time_seconds", 30))
            try:
                exec(block, {"final_answer": print})
            except Exception as exc:
                print(type(exc).__name__, exc)
            finally:
                signal.alarm(0)
    return 0
"""


RAG_FAKE = '''import json
import os
import sys


def opt(name, default=None):
    a = sys.argv
    return a[a.index(name) + 1] if name in a[:-1] else default


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "index":
        print("Ingestion complete!")
    elif cmd == "search_dataset":
        with open(opt("--dataset_path")) as fh:
            qs = json.load(fh)["rag_questions"]
        src = {"file_path": "README.md", "first_character_index": 0,
               "last_character_index": 999999}
        res = [{"question_id": q["question_id"], "question": q["question"],
                "retrieved_sources": [src]} for q in qs]
        out = opt("--save_directory")
        os.makedirs(out, exist_ok=True)
        name = os.path.basename(opt("--dataset_path"))
        with open(os.path.join(out, name), "w") as fh:
            json.dump({"search_results": res, "k": int(opt("--k", "10"))},
                      fh)
'''


# file_path without data/raw/, no "question" field (older example JSON)
RAG_FAKE_PATHS = RAG_FAKE.replace(
    '"file_path": "README.md", "first_character_index": 0,\n'
    '               "last_character_index": 999999}',
    '"file_path": "vllm-0.10.1/README.md",\n'
    '               "first_character_index": 0, "last_character_index": 20}'
).replace('"question": q["question"],\n                ', "")

RAG_MODELS = '''"""Data models and services."""
from typing import List

from pydantic import BaseModel


class MinimalSource:
    """Not a pydantic model."""

    file_path: str
    first_character_index: int
    last_character_index: int


class UnansweredQuestion(BaseModel):
    """A question."""

    question_id: str
    question: str


class AnsweredQuestion(UnansweredQuestion):
    """A question with its answer."""

    sources: List[MinimalSource]
    answer: str


class RagDataset(BaseModel):
    """Questions."""

    rag_questions: List[AnsweredQuestion | UnansweredQuestion]


class MinimalSearchResults(BaseModel):
    """Search results of one question."""

    question_id: str
    question: str
    retrieved_sources: List[MinimalSource]


class MinimalAnswer(MinimalSearchResults):
    """An answer."""

    answer: str


class StudentSearchResults(BaseModel):
    """Search results."""

    search_results: List[MinimalSearchResults]
    k: int


class StudentSearchResultsAndAnswer(BaseModel):
    """Answers."""

    search_results: List[MinimalAnswer]
    k: int


class Retriever:
    """A service class: no pydantic needed."""

    def __init__(self) -> None:
        """Nothing."""
        self.index: dict[str, int] = {}

    def search(self, query: str) -> list[str]:
        """Nothing."""
        return [query]
'''


CMM_NO_MODEL = '''import argparse
import json
import os

p = argparse.ArgumentParser()
p.add_argument("--functions_definition",
               default="data/input/functions_definition.json")
p.add_argument("--input", default="data/input/function_calling_tests.json")
p.add_argument("--output",
               default="data/output/function_calling_results.json")
a = p.parse_args()
with open(a.functions_definition) as fh:
    funcs = json.load(fh)
with open(a.input) as fh:
    tests = json.load(fh)
out = []
for t in tests:
    f = funcs[0]
    out.append({"prompt": t["prompt"], "name": f["name"],
                "parameters": {k: 0 for k in f["parameters"]}})
os.makedirs(os.path.dirname(a.output) or ".", exist_ok=True)
with open(a.output, "w") as fh:
    json.dump(out, fh)
'''


# Fly-in v2.6 fake: canned outputs for a few maps of the tester
FLY_V26 = """import sys

OUT = {
    "vault": "D1-start-vault\\nD1-vault D2-start-vault\\nD1-goal D2-vault\\n"
             "D2-goal",
    "storm": "D1-storm D2-p1\\nD2-p2\\nD1-goal D2-p3\\nD2-goal",
}

if __name__ == "__main__":
    with open(sys.argv[1]) as fh:
        text = fh.read()
    nb = int(text.split()[1])
    for word, out in OUT.items():
        if "hub: " + word in text:
            print(out)
            break
    else:
        if "connection: start-goal" in text:
            print("\\n".join(f"D{i}-goal" for i in range(1, nb + 1)))
        elif "connection: b-goal" not in text:
            print("Error: no path from start to goal")
"""

CODEXION_README_FR = (
    "# Codexion\n\nLe projet est une simulation de codeurs et de dongles. "
    "Les codeurs sont des threads et les dongles sont des ressources "
    "protégées par des mutex. Le programme est écrit en C et il utilise une "
    "file de priorité pour la planification, avec une politique fifo ou "
    "edf. Le moniteur vérifie les délais et il affiche un message quand un "
    "codeur est épuisé. Les messages sont protégés par un mutex pour que les "
    "lignes ne se mélangent pas dans la sortie du programme.\n")
PACMAN_NO_MLX = (
    '"""Game."""\nimport pygame as pg\n\n\n'
    'def play() -> None:\n    """Play."""\n    pg.mixer.quit()\n'
    '    pg.mixer.Sound("eat.wav").play()\n'
    '    pg.joystick.Joystick(0)\n    pg.draw.rect(None, (0, 0, 0), '
    '(0, 0, 1, 1))\n')

SMITH_MCP_MBPP = '''"""Plain-text run_tests, final_answer as a tool."""
import json
import sys

TOOLS = [{"name": "run_tests", "inputSchema": {"type": "object",
          "properties": {"code": {}, "test_list": {}}}},
         {"name": "final_answer", "inputSchema": {"type": "object",
          "properties": {"answer": {}}}}]
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    m = msg["method"]
    r = {}
    if m == "initialize":
        r = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
             "serverInfo": {"name": "fake", "version": "1"}}
    elif m == "tools/list":
        r = {"tools": TOOLS}
    elif m == "tools/call":
        r = {"content": [{"type": "text", "text": "all tests passed"}]}
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": r}),
          flush=True)
'''

TAP_CARGO = {
    "Cargo.toml": "[package]\nname = \"tap\"\nversion = \"0.1.0\"\n"
                  "edition = \"2021\"\n\n[[bin]]\nname = \"server\"\n"
                  "path = \"src/server.rs\"\n",
    "src/server.rs": "fn main() {}\n",
    ".cargo/config.toml": "[alias]\nlint = \"clippy\"\n",
}
CMM_OLD_SDK = """class Small_LLM_Model:
    def get_path_to_vocabulary_json(self) -> str:
        return ""
"""
CMM_OLD_MAIN = """from llm_sdk import Small_LLM_Model

print(Small_LLM_Model().get_path_to_vocabulary_json())
"""


def codexion_root_fake(d):
    os.makedirs(d + "/src")
    write(d + "/src/main.c", CODEXION_FAKE)
    write(d + "/Makefile", CODEXION_MAKEFILE.replace("main.c", "src/main.c"))


def smith_bench_fake(d):
    os.makedirs(d + "/runs")
    tasks = ("sympy__sympy-14711", "sympy__sympy-13480",
             "pydata__xarray-4629")
    for m in range(5):
        for t in tasks:
            step = {"step": 1, "input_tokens": 1, "output_tokens": 1,
                    "request_time_ms": 1.0,
                    "timestamp": "2026-12-01T10:00:00",
                    "api_url": "https://openrouter.ai/api/v1",
                    "model_name": f"org/model-{m}", "llm_output": "",
                    "sandbox_input": "", "sandbox_output": "", "retries": 0}
            sol = {"task_id": t, "benchmark": "swebench", "success": False,
                   "solution": "", "iterations": 1, "total_requests": 1,
                   "total_input_tokens": 1, "total_output_tokens": 1,
                   "total_time_seconds": 1.0, "system_prompt": "",
                   "error": None, "timestamp": "2026-12-01T10:00:00",
                   "steps": [step]}
            write(f"{d}/runs/{m}_{t}.json", json.dumps(sol))
    write(d + "/BENCHMARK_REPORT.md", "# Setup\n\nOpenRouter: "
          + ", ".join(tasks) + "\n")


def tap_cargo(d):
    os.makedirs(d + "/src")
    os.makedirs(d + "/.cargo")
    for name, text in TAP_CARGO.items():
        write(d + "/" + name, text)


# an llm_sdk of v1.2 reads the tokenizer's file names, as 42's package does
CMM_SDK_V12 = """from huggingface_hub import hf_hub_download
from transformers import AutoTokenizer


class Small_LLM_Model:
    def __init__(self, model_name: str = "Qwen/Qwen3-0.6B") -> None:
        self._name = model_name
        self._tokenizer = AutoTokenizer.from_pretrained(model_name)

    def get_path_to_vocab_file(self) -> str:
        name = self._tokenizer.vocab_files_names.get("vocab_file",
                                                     "vocab.json")
        return hf_hub_download(repo_id=self._name, filename=name)
"""
CMM_SDK_V12_MAIN = """import json
import os
import sys

from llm_sdk import Small_LLM_Model

with open(Small_LLM_Model().get_path_to_vocab_file()) as f:
    json.load(f)
out = "data/output/function_calling_results.json"
if "--output" in sys.argv:
    out = sys.argv[sys.argv.index("--output") + 1]
os.makedirs(os.path.dirname(out), exist_ok=True)
with open(out, "w") as f:
    f.write("[]")
"""


def cmm_old_sdk(d):
    os.makedirs(d + "/src")
    os.makedirs(d + "/llm_sdk")
    write(d + "/src/__init__.py", "")
    write(d + "/src/__main__.py", CMM_OLD_MAIN)
    write(d + "/llm_sdk/__init__.py", CMM_OLD_SDK)


def cmm_sdk_v12(d):
    os.makedirs(d + "/src")
    os.makedirs(d + "/llm_sdk")
    write(d + "/src/__init__.py", "")
    write(d + "/src/__main__.py", CMM_SDK_V12_MAIN)
    write(d + "/llm_sdk/__init__.py", CMM_SDK_V12)
    os.makedirs(d + "/data/input")
    write(d + "/data/input/function_calling_tests.json",
          '[{"prompt": "Greet john"}]')
    write(d + "/data/input/functions_definition.json",
          '[{"name": "fn_greet", "description": "Greet someone.", '
          '"parameters": {"name": {"type": "string"}}, '
          '"returns": {"type": "string"}}]')


def codexion_fake(d):
    os.makedirs(d + "/coders")
    write(d + "/coders/main.c", CODEXION_FAKE)
    write(d + "/coders/Makefile", CODEXION_MAKEFILE)


def smith_fake(d):
    write(d + "/pyproject.toml", SMITH_PYPROJECT)
    write(d + "/box.py", SMITH_BOX)


def transcendence_fake(d):
    write(d + "/README.md",
          "## Modules\n\n| Module | Type |\n|---|---|\n"
          "| Web-based game | Major |\n| Remote players | Major |\n"
          "| Use an ORM | Major |\n| Tournament system | Minor |\n\n"
          "Total: 8 points\n")
    write(d + "/docker-compose.yml",
          "services:\n  db:\n    image: postgres:16\n"
          "    environment:\n      POSTGRES_PASSWORD: hunter2pass\n")


# ---------------------------------------------------------------- mutations

def sub(path, old, new):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    if old not in text:
        raise MutationError(f"{old!r} not in {os.path.basename(path)}")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text.replace(old, new, 1))


def write(path, text):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def append(path, text):
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(text)


def remove(*paths):
    for p in paths:
        if os.path.isdir(p):
            shutil.rmtree(p)
        elif os.path.exists(p):
            os.remove(p)


class MutationError(Exception):
    """The injected bug does not apply any more (the project changed)."""


# ---------------------------------------------------------------- cases

class Case:
    def __init__(self, name, project, tester, args=(), mutate=None,
                 want=(), never=(), max_s=None, env=None, rc=None,
                 base=False, cli=None, stop=None):
        self.name, self.project, self.tester = name, project, tester
        self.args, self.mutate = list(args), mutate
        self.want, self.never = list(want), list(never)
        self.max_s, self.env, self.rc = max_s, env or {}, rc
        self.base = base        # compare the RESULT line with baseline.json
        self.cli = cli          # run bin/42next.js with these words instead
        self.stop = stop        # send this signal once a build has started


def cases():
    out = []
    add = out.append

    # ------------------------------------------------------------ libft
    for name, py in PY.items():
        add(Case(f"{name} as it is", name, "py", ["--spec", spec(py)],
                 base=True))
    for name, tester in C.items():
        add(Case(f"{name} as it is", name, tester, base=True))

    add(Case("libft strlen +1", "ft_libft", "libft", ["--only", "ft_strlen"],
             mutate=lambda d: sub(d + "/ft_strlen.c", "return (i);",
                                  "return (i + 1);"),
             want=[r"KO ft_strlen:"]))
    add(Case("libft memcpy calls libc", "ft_libft", "libft",
             ["--only", "functions"],
             mutate=lambda d: write(
                 d + "/ft_memcpy.c", HDR + "#include <string.h>\n"
                 "void\t*ft_memcpy(void *dst, const void *src, size_t n)\n"
                 "{\n\treturn (memcpy(dst, src, n));\n}\n"),
             want=[r"memcpy is called in ft_memcpy\.c"]))
    add(Case("libft optimizer memset is not a KO", "ft_libft", "libft",
             ["--only", "functions"],
             mutate=lambda d: sub(d + "/Makefile", "-Wall", "-O2 -Wall"),
             never=[r"memset is called", r"strlen is called",
                    r"ft_strlen\.o: strlen"]))
    add(Case("libft putnbr leak (quick)", "ft_libft", "libft",
             ["--only", "ft_putnbr_fd", "--quick"],
             mutate=lambda d: write(
                 d + "/ft_putnbr_fd.c", HDR + "void\tft_putnbr_fd(int n, int "
                 "fd)\n{\n\tft_putstr_fd(ft_itoa(n), fd);\n}\n"),
             want=[r"KO ft_putnbr_fd:"]))
    add(Case("libft isalpha exit(0)", "ft_libft", "libft",
             ["--only", "ft_isalpha"],
             mutate=lambda d: write(
                 d + "/ft_isalpha.c", HDR + "#include <stdlib.h>\n"
                 "int\tft_isalpha(int c)\n{\n\tif (c == 'z')\n\t\texit(0);\n"
                 "\treturn ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= "
                 "'Z'));\n}\n"),
             want=[r"exited the program", r"KO ft_isalpha:"]))
    add(Case("libft strlen infinite loop", "ft_libft", "libft",
             mutate=lambda d: sub(d + "/ft_strlen.c", "\t\ti++;\n",
                                  "\t\t;\n"),
             want=[r"KO ft_strlen:", r"OK ft_isalpha:", r"OK ft_atoi:"],
             max_s=300))
    add(Case("libft local static is no global", "ft_libft", "libft",
             ["--only", "functions"],
             mutate=lambda d: sub(d + "/ft_strlen.c", "\tsize_t\ti;\n",
                                  "\tstatic size_t\tcalls;\n\tsize_t\t\ti;\n"
                                  "\n\tcalls++;\n"),
             never=[r"calls"]))
    add(Case("libft file-scope global", "ft_libft", "libft",
             ["--only", "functions"],
             mutate=lambda d: append(d + "/ft_strlen.c", "\nint\tg_count;\n"),
             want=[r"g_count"]))
    add(Case("libft ${NAME} rule", "ft_libft", "libft",
             ["--only", "makefile"],
             mutate=lambda d: (sub(d + "/Makefile", "$(TARGET):", "${NAME}:"),
                               sub(d + "/Makefile", "all: $(TARGET)",
                                   "all: ${NAME}"),
                               subprocess.run(["sed", "-i", "s/TARGET/NAME/g",
                                               d + "/Makefile"])),
             never=[r"missing: \$\(NAME\)"]))
    add(Case("libft no valgrind -> ASan", "ft_libft", "libft",
             ["--only", "ft_lstmap,ft_strdup"],
             env={"NEXT42_NO_VALGRIND": "1"},
             want=[r"SKIP", r"KO ft_lstmap:"]))
    add(Case("libft quick", "ft_libft", "libft", ["--quick"],
             want=[r"^RESULT \d+/\d+"], max_s=120))
    add(Case("libft no Makefile, no libft.h: functions still tested",
             "ft_libft", "libft", ["--only", "ft_strlen,ft_strdup"],
             mutate=lambda d: remove(d + "/Makefile", d + "/libft.h"),
             want=[r"WARNING: NO MAKEFILE AND NO LIBFT\.H",
                   r"OK ft_strlen:", r"OK ft_strdup:",
                   r"^RESULT .*see the warning above"], rc=0))
    add(Case("libft no Makefile, full run is KO", "ft_libft", "libft",
             ["--quick"], mutate=lambda d: remove(d + "/Makefile"),
             want=[r"WARNING: NO MAKEFILE", r"KO .*Makefile",
                   r"OK ft_strlen:"], rc=1))
    add(Case("libft empty README", "ft_libft", "libft", ["--only", "readme"],
             mutate=lambda d: write(d + "/README.md", ""),
             want=[r"KO +README\.md has content"],
             never=[r'"Description" section']))
    add(Case("libft empty .c", "ft_libft", "libft", ["--only", "files"],
             mutate=lambda d: write(d + "/ft_strlen.c", ""),
             want=[r"not found: ft_strlen \(ft_strlen\.c is empty\)"]))

    # ------------------------------------------------------------ printf
    add(Case("printf wrong return", "ft_printf", "printf",
             ["--only", "return"],
             mutate=lambda d: sub(d + "/src/ft_printf.c", "return (l);",
                                  "return (l + 1);"),
             want=[r"KO"]))
    add(Case("printf hang on %u", "ft_printf", "printf",
             mutate=lambda d: sub(d + "/src/ft_printf.c", "\tif (c == 'c')\n",
                                  "\tif (c == 'u')\n\t\twhile (1)\n\t\t\t;\n"
                                  "\tif (c == 'c')\n"),
             want=[r"timeout", r"OK"], max_s=300))
    add(Case("printf memcpy in source", "ft_printf", "printf",
             ["--only", "functions"],
             mutate=lambda d: (
                 sub(d + "/src/ft_printf.c", '#include "printf.h"\n',
                     '#include "printf.h"\n#include <string.h>\n'),
                 sub(d + "/src/ft_printf.c", "\ti = 0;\n\tl = 0;\n",
                     "\ti = 0;\n\tl = 0;\n\tmemcpy(&s, &i, l + 1);\n")),
             want=[r"forbidden: .*memcpy"]))
    add(Case("printf test main.c with memcpy ignored", "ft_printf", "printf",
             ["--only", "functions"],
             mutate=lambda d: write(
                 d + "/main.c", "#include <string.h>\nint main(void){char "
                 "a[2]; memcpy(a, \"x\", 2); return a[0];}\n"),
             never=[r"forbidden"]))
    add(Case("printf empty ft_printf.c: one build KO", "ft_printf", "printf",
             ["--quick"], mutate=lambda d: write(d + "/src/ft_printf.c", ""),
             want=[r"KO +the test program builds",
                   r"SKIP the \d+ conversion groups"],
             never=[r"same error as above"]))

    # ------------------------------------------------------------ gnl
    add(Case("gnl global const", "ft_gnl", "gnl", ["--only", "functions"],
             mutate=lambda d: append(d + "/get_next_line_utils.c",
                                     "\nconst int\tg_answer = 42;\n"),
             want=[r"g_answer"]))
    add(Case("gnl memcpy in source", "ft_gnl", "gnl", ["--only", "functions"],
             mutate=lambda d: (
                 sub(d + "/get_next_line_utils.c",
                     '#include "get_next_line.h"\n',
                     '#include "get_next_line.h"\n#include <string.h>\n'),
                 append(d + "/get_next_line_utils.c",
                        "\nvoid\t*gnl_cp(void *d, const void *s, size_t n)\n"
                        "{\n\treturn (memcpy(d, s, n));\n}\n")),
             want=[r"forbidden: .*memcpy"]))
    add(Case("gnl hang everywhere", "ft_gnl", "gnl",
             mutate=lambda d: (
                 sub(d + "/get_next_line.c", "get_next_line(int fd)",
                     "gnl_real(int fd)"),
                 append(d + "/get_next_line.c",
                        "\nchar\t*get_next_line(int fd)\n{\n"
                        "\tvolatile int\tx = 1;\n\n\twhile (x)\n\t\t;\n"
                        "\treturn (gnl_real(fd));\n}\n")),
             want=[r"timeout", r"^RESULT"], max_s=420))
    add(Case("gnl bonus file is KO (v1.3)", "ft_gnl", "gnl",
             ["--only", "files"],
             mutate=lambda d: shutil.copy(d + "/get_next_line.c",
                                          d + "/get_next_line_bonus.c"),
             want=[r"KO +no \*_bonus file", r"older subject"]))

    # ------------------------------------------------------------ push_swap
    add(Case("push_swap make -s -C libft", "push_swap", "push_swap",
             ["--only", "makefile"],
             mutate=lambda d: sub(d + "/Makefile",
                                  "\t$(MAKE) -C $(LIBFTDIR)\n",
                                  "\tmake -s -C $(LIBFTDIR)\n"),
             never=[r"KO .*libft built"]))
    add(Case("push_swap ${MAKE} -C libft", "push_swap", "push_swap",
             ["--only", "makefile"],
             mutate=lambda d: sub(d + "/Makefile",
                                  "\t$(MAKE) -C $(LIBFTDIR)\n",
                                  "\t${MAKE} -C ${LIBFTDIR}\n"),
             never=[r"KO .*libft built"]))
    add(Case("push_swap memcpy in source", "push_swap", "push_swap",
             ["--only", "functions"],
             mutate=lambda d: (
                 sub(d + "/main.c", '#include "push_swap.h"\n',
                     '#include "push_swap.h"\n#include <string.h>\n'),
                 append(d + "/main.c",
                        "\nvoid\t*ps_cp(void *d, const void *s, size_t n)\n"
                        "{\n\treturn (memcpy(d, s, n));\n}\n")),
             want=[r"forbidden: .*memcpy"]))
    add(Case("push_swap empty Makefile", "push_swap", "push_swap",
             ["--quick"], mutate=lambda d: write(d + "/Makefile", ""),
             want=[r"KO +make builds push_swap",
                   r"nothing else can be tested"], rc=1))
    add(Case("push_swap quick: chosen skips are not 'not tested'",
             "push_swap", "push_swap", ["--quick", "--only", "leaks"],
             never=[r"not tested \(SKIP above\)"]))

    # ------------------------------------------------------------ A-Maze-ing
    add(Case("amazeing empty main file", "ft_a_maze_ing", "amazeing",
             ["--quick"], mutate=lambda d: write(d + "/a_maze_ing.py", ""),
             want=[r"KO"], rc=1))

    # ------------------------------------------------------------ python
    add(Case("py reworded message is WARN", "ft_garden_guardian", "py",
             ["--spec", spec("garden_guardian")],
             mutate=lambda d: sub(d + "/ex3/ft_custom_errors.py",
                                  "The tomato plant", "The rose plant"),
             want=[r"WARN", r"^RESULT 42/42"]))
    add(Case("py wrong value is KO", "ft_growing_code", "py",
             ["--spec", spec("growing_code")],
             mutate=lambda d: sub(d + "/ex2/ft_plot_area.py",
                                  "int(length) * int(width)",
                                  "int(length) * int(width) + 1"),
             want=[r"KO"], rc=1))
    add(Case("py required phrase is KO", "ft_growing_code", "py",
             ["--spec", spec("growing_code")],
             mutate=lambda d: sub(d + "/ex1/ft_garden_name.py",
                                  "Growing well!", "Growing fine!"),
             want=[r"KO"], rc=1))
    for name, py in PY.items():
        add(Case(f"py {name}: empty file is KO", name, "py",
                 ["--spec", spec(py), "--quick"],
                 mutate=lambda d, py=py: empty_first(d, py),
                 want=[r"KO +\S+ has code"], rc=1))
    add(Case("py cosmic data without pydantic: names still checked",
             "ft_cosmic_data", "py", ["--spec", spec("cosmic_data"),
                                      "--quick", "--only", "ex0"],
             mutate=lambda d: write(d + "/ex0/space_station.py",
                                    '"""Station."""\nx = 1\n'),
             # "defines" shows when pydantic is missing; with it, the
             # behaviour tests fail instead
             want=[r"KO +(defines SpaceStation|SpaceStation)"], rc=1))

    # ------------------------------------------------------------ 2026-12-02 b
    # testers with no sample project: fake programs they must flag
    add(Case("codexion neighbours compiling together are KO", "", "codexion",
             ["--only", "sim,burnout"], mutate=codexion_fake,
             want=[r"share a dongle and compile at the same time",
                   r"KO +1 coder, one dongle"]))
    add(Case("answer_protocol a server that says OK to everything", "",
             "answer_protocol", ["--only", "errors"],
             mutate=lambda d: (write(d + "/fake.py", FAKE_TAP),
                               write(d + "/Makefile",
                                     "PORT ?= 4242\nrun-server:\n"
                                     "\tpython3 fake.py $(PORT)\n")),
             want=[r"KO +unknown command XYZZY: an error reply",
                   r"KO +MOVE without a direction: an error reply"]))
    add(Case("agent_smith a sandbox that runs everything", "", "agent_smith",
             ["--only", "sandbox"], mutate=smith_fake,
             want=[r"KO\s+import os: blocked",
                   r"KO\s+a connection to 127\.0\.0\.1: blocked"]))
    add(Case("rag ranges outside the file and no recall are KO", "", "rag",
             ["--only", "dataset"],
             mutate=lambda d: write(d + "/rag.py", RAG_FAKE),
             want=[r"KO +docs: character range inside the file",
                   r"KO +docs recall@5 0\.00"]))
    add(Case("rag v2.1 file_path as in the corpus, a question field", "",
             "rag", ["--only", "dataset", "--quick"],
             mutate=lambda d: write(d + "/rag.py", RAG_FAKE_PATHS),
             want=[r"KO +docs: file_path written as in the corpus",
                   r"KO +docs: a \"question\" field in each result",
                   r"older subject"]))
    add(Case("rag v2.1 only the data models must be pydantic", "", "rag",
             ["--only", "models"],
             mutate=lambda d: (os.makedirs(d + "/src", exist_ok=True),
                               write(d + "/src/models.py", RAG_MODELS)),
             want=[r"KO +model MinimalSource is a pydantic model"],
             never=[r"every class", r"Retriever"]))
    add(Case("call_me_maybe no model, tracebacks, wrong types are KO", "",
             "call_me_maybe", ["--only", "errors,output,choice"],
             mutate=lambda d: (os.makedirs(d + "/src", exist_ok=True),
                               write(d + "/src/__init__.py", ""),
                               write(d + "/src/__main__.py", CMM_NO_MODEL)),
             want=[r"KO +--input: no such file: no crash",
                   r"KO +other function set: argument types match",
                   r"KO +the program calls the model"]))
    add(Case("inception v1.5 bind mount for the database is KO", "",
             "inception", ["--only", "compose"],
             mutate=lambda d: (os.makedirs(d + "/srcs"), write(
                 d + "/srcs/docker-compose.yml",
                 "services:\n  mariadb:\n    build: requirements/mariadb\n"
                 "    restart: always\n    volumes:\n"
                 "      - /home/wil/data/db:/var/lib/mysql\n")),
             want=[r"KO +mariadb volume .*: Docker named volume, not a bind",
                   r"older subject"]))
    # ------------------------------------------------------------ 2026-12-17
    # testers brought to the current version of their subject
    add(Case("flyin v2.6 restricted moves, disconnected map", "", "flyin",
             ["--only", "rules", "--verbose"],
             mutate=lambda d: write(d + "/fly.py", FLY_V26),
             want=[r"OK +restricted_queue .*: valid simulation, 4 turns",
                   r"OK +restricted_queue .*: restricted moves printed",
                   r"KO +restricted \(.*: restricted moves printed "
                   r"D<ID>-<connection>, then D<ID>-<zone>",
                   r"D1-storm on turn 1, the turn D1 leaves start",
                   r"older subject", r"v1\.2 output format",
                   r"OK +unsolvable map: stops and says",
                   r"KO +disconnected map: stops and says"],
             never=[r"max_link_capacity=1\): D1 D2",
                    r"KO +restricted_queue"]))
    add(Case("flyin v2.6 dash in a zone name, no class, no README example",
             "", "flyin", ["--only", "parser,lint,readme"],
             mutate=lambda d: (write(d + "/fly.py", TELEPORT), write(
                 d + "/README.md", "*This activity has been created as part "
                 "of the 42 curriculum by mlobry.*\n\n## Description\nDrones"
                 ".\n\n## Instructions\nmake run\n\n## Resources\nAI was not "
                 "used.\n\n## Algorithm\nA BFS, colored output.\n")),
             want=[r"KO +dash_name: refused with an error",
                   r"KO +object-oriented: 0 class",
                   r"KO +example input and expected output"]))
    # the best of each map file comes from an exact search; the subject's
    # table is compared too (its basic capacity optimum cannot be reached)
    add(Case("flyin v2.6 map files: exact best, the subject's table", "",
             "flyin", ["--only", "maps", "--verbose"],
             mutate=lambda d: (write(d + "/fly.py", FLY_V26),
                               os.makedirs(d + "/maps/easy"), write(
                 d + "/maps/easy/03_basic_capacity.txt",
                 "nb_drones: 4\nstart_hub: start 0 0\nend_hub: goal 1 0\n"
                 "connection: start-goal\n"), write(
                 d + "/maps/easy/wide.txt",
                 "nb_drones: 4\nstart_hub: start 0 0\nend_hub: goal 1 0\n"
                 "connection: start-goal [max_link_capacity=4]\n")),
             want=[r"OK +maps/easy/03_basic_capacity\.txt: fewest turns "
                   r"possible \(4\)",
                   r"the subject's table says 3 turns, the best possible on "
                   r"this map is 4 \(exact search: 3 cannot be reached\)",
                   r"WARN maps/easy/wide\.txt: 4 turns, 1 possible$"],
             never=[r"^ *KO "]))
    add(Case("flyin a big map gets its exact best quickly", "", "flyin",
             ["--only", "maps"], mutate=big_map, max_s=60,
             want=[r"WARN maps/grid\.txt: 2100 turns, 30 possible$"],
             never=[r"^ *KO "]))
    add(Case("codexion v1.4 Makefile in coders/ is KO, older subject", "",
             "codexion", ["--only", "files"], mutate=codexion_fake,
             want=[r"KO +Makefile at the root of the repository",
                   r"the Makefile is in coders/", r"older subject"]))
    add(Case("codexion v1.4 sources in any folder, README not in English",
             "", "codexion", ["--only", "files,readme,sim"],
             mutate=lambda d: (codexion_root_fake(d),
                               write(d + "/README.md", CODEXION_README_FR)),
             want=[r"KO +README.md written in English", r"older subject",
                   r"run: \./codexion "],
             never=[r"KO +Makefile at the root", r"cd coders"]))
    add(Case("pacman v1.0.0 sound and joystick have no MLX equivalent", "",
             "pacman", ["--only", "source"],
             mutate=lambda d: write(d + "/pac-man.py", PACMAN_NO_MLX),
             want=[r"Pacman +subject v1\.0\.0 \(same as 1\.5\)",
                   r"WARN +sound: no MLX equivalent \(pygame\.mixer\.Sound",
                   r"WARN +joystick / gamepad: no MLX equivalent"],
             never=[r"pygame\.mixer\.quit", r"pygame\.draw"]))
    add(Case("agent_smith v1.3 REPL: exit, a directory next to the allowed "
             "one", "", "agent_smith", ["--only", "sandbox"],
             mutate=smith_fake,
             want=[r"KO\s+exit: the sandbox exits",
                   r"KO\s+open\(\) in allowed-x/"]))
    add(Case("agent_smith v1.3 tools: run_tests JSON, no final_answer tool, "
             "TESTBED_PATH", "", "agent_smith", ["--only", "tools"],
             mutate=lambda d: (
                 write(d + "/mcp_tools_mbpp.py", SMITH_MCP_MBPP),
                 write(d + "/mcp_tools_swebench.py",
                       'import os\nROOT = os.environ.get("REPO_PATH")\n')),
             want=[r"KO\s+the SWE-bench tools read TESTBED_PATH",
                   r"KO\s+mcp_tools_mbpp\.py: no final_answer tool",
                   r"KO\s+run_tests\(the right function.*a JSON string"]))
    add(Case("agent_smith v1.3 benchmark: 5 models from one provider", "",
             "agent_smith", ["--only", "benchmark"], mutate=smith_bench_fake,
             want=[r"KO\s+at least 2 providers \(1 api_url host",
                   r"older subject"],
             never=[r"KO\s+at least 5 models"]))
    add(Case("answer_protocol v1.4 Cargo instead of a Makefile", "",
             "answer_protocol", ["--only", "files,makefile"],
             mutate=tap_cargo,
             want=[r"WARN +Cargo: no run-server, run-client, "
                   r"run-client-gui"],
             never=[r"KO +a building tool", r"KO +rules:",
                    r"KO +Cargo matches"]))
    add(Case("answer_protocol v1.4 Cargo for C sources is KO", "",
             "answer_protocol", ["--only", "files"],
             mutate=lambda d: (write(d + "/Cargo.toml",
                                     "[package]\nname = \"x\"\n"),
                               write(d + "/main.c", "int main(void) "
                                     "{ return (0); }\n")),
             want=[r"KO +Cargo matches the language of the sources"]))
    add(Case("call_me_maybe v1.2 llm_sdk of v1.1 is KO", "",
             "call_me_maybe", ["--only", "files,lint"],
             mutate=cmm_old_sdk,
             want=[r"KO +llm_sdk/ is the current package",
                   r"KO +no llm_sdk method of an older subject",
                   r"older subject"]))
    add(Case("call_me_maybe v1.2 llm_sdk runs on the test model", "",
             "call_me_maybe", ["--only", "inputs", "--verbose"],
             mutate=cmm_sdk_v12,
             want=[r"OK +data/input/ files: output file written"],
             never=[r"stops inside llm_sdk", r"vocab_files_names",
                    r"does not emulate"]))
    add(Case("transcendence 8 points and a compose password", "",
             "transcendence", ["--only", "modules,credentials"],
             mutate=transcendence_fake,
             want=[r"KO +14 points of modules",
                   r"KO +no credential written in the compose file"]))

    # ------------------------------------------------------------ 2026-12-02
    # no Fly-in sample project yet: a fake program that puts every drone
    # on the end zone at turn 1 (and accepts any map)
    add(Case("flyin teleported drones and a lax parser are KO", "",
             "flyin", ["--only", "rules,parser"],
             mutate=lambda d: write(d + "/fly.py", TELEPORT),
             want=[r"KO +linear .*: simulation follows the rules",
                   r"not connected", r"KO +bad_type: refused with an error"]))

    # ------------------------------------------------------------ 2026-12-01
    add(Case("netpractice bad IP is KO", "netpractice", "netpractice",
             ["--only", "values"],
             mutate=lambda d: sub(d + "/level1.json", '"104.99.23.11"',
                                  '"104.99.23.300"'),
             want=[r"KO +.*level1", r"104\.99\.23\.300"]))

    # ------------------------------------------------------------ 2026-11-30
    add(Case("libft gcc recipe: compiler is not cc", "ft_libft", "libft",
             ["--only", "makefile"],
             mutate=lambda d: sub(d + "/Makefile", "CC = cc", "CC = gcc"),
             want=[r"KO +compiler is cc", r"got: +gcc "]))
    add(Case("libft extra public function is a WARN", "ft_libft", "libft",
             ["--only", "functions"],
             mutate=lambda d: (
                 append(d + "/ft_strlen.c", "\nint\tft_strcmp(const char *a, "
                        "const char *b)\n{\n\twhile (*a && *a == *b)\n\t{\n"
                        "\t\ta++;\n\t\tb++;\n\t}\n\treturn ((unsigned char)*a"
                        " - (unsigned char)*b);\n}\n"),
                 sub(d + "/libft.h", "#endif", "int\tft_strcmp(const char *a,"
                     " const char *b);\n#endif")),
             want=[r"WARN extra public functions", r"ft_strcmp \(ft_strlen"],
             never=[r"not static: .*ft_strcmp"]))
    add(Case("libft file with several functions: allowed list", "ft_libft",
             "libft", ["--only", "functions"],
             mutate=lambda d: (
                 write(d + "/ft_is_utils.c", HDR + "#include <stdlib.h>\n\n"
                       "int\tft_isalpha(int c)\n{\n\tfree(malloc(1));\n"
                       "\treturn ((c >= 'a' && c <= 'z') || (c >= 'A' && "
                       "c <= 'Z'));\n}\n\nint\tft_isdigit(int c)\n{\n"
                       "\treturn (c >= '0' && c <= '9');\n}\n"),
                 remove(d + "/ft_isalpha.c", d + "/ft_isdigit.c"),
                 sub(d + "/Makefile", "ft_isalpha.c \\\n\t\tft_isdigit.c",
                     "ft_is_utils.c")),
             want=[r"ft_is_utils\.o: free, malloc \(allowed: none\)"]))
    add(Case("README setext headings and French 'ai'", "ft_libft", "libft",
             ["--only", "readme"],
             mutate=lambda d: write(
                 d + "/README.md", "*This activity has been created as part "
                 "of the 42 curriculum by mlobry.*\n\nDescription\n"
                 "===========\nA C library.\n\nInstructions\n------------\n"
                 "make\n\nResources\n---------\nJe n'ai rien utilise.\n"),
             want=[r"KO +Resources explain how AI was used"],
             never=[r'"Description" section', r'"Resources" section']))
    add(Case("printf prototype char const *", "ft_printf", "printf",
             ["--only", "files"],
             mutate=lambda d: (
                 shutil.move(d + "/includes/printf.h",
                             d + "/includes/ft_printf.h"),
                 sub(d + "/includes/ft_printf.h", "ft_printf(const char *str",
                     "ft_printf(char const *str")),
             never=[r"KO +contains the prototype"]))
    add(Case("printf file-scope static is a KO", "ft_printf", "printf",
             ["--only", "functions"],
             mutate=lambda d: append(d + "/src/ft_printf.c",
                                     "\nstatic int\tg_count;\n\nint\tpf_count"
                                     "(void)\n{\n\treturn (g_count++);\n}\n"),
             want=[r"KO +no global variable", r"g_count \(ft_printf\.o\)"]))
    add(Case("printf without -fPIC is only a note", "ft_printf", "printf",
             ["--only", "makefile"],
             mutate=lambda d: sub(d + "/Makefile", "FLAGS = -Wall",
                                  "FLAGS = -fno-pic -fno-pie -Wall"),
             want=[r"note: libftprintf\.a cannot be linked"],
             never=[r"KO .*shared object", r"WARN .*shared object"]))
    add(Case("gnl without bonus: all checks passed", "ft_gnl", "gnl",
             ["--only", "bonus,basic", "--quick"],
             want=[r"^RESULT \d+/\d+  all checks passed"], rc=0))
    add(Case("push_swap libft in lib/libft", "push_swap", "push_swap",
             ["--only", "makefile", "--verbose"],
             mutate=lambda d: (os.makedirs(d + "/lib"),
                               shutil.move(d + "/libft", d + "/lib/libft"),
                               sub(d + "/Makefile", "LIBFTDIR := libft",
                                   "LIBFTDIR := lib/libft")),
             want=[r"OK +libft built through its own Makefile"]))
    add(Case("datadeck act(creature, opponent)", "ft_data_deck", "py",
             ["--spec", spec("datadeck"), "--only", "ex2", "--quick"],
             mutate=lambda d: (
                 subprocess.run(["sed", "-i", "s/def act(self, creature: "
                                 "Creature) -> None:/def act(self, creature: "
                                 "Creature, opponent: Creature) -> None:/",
                                 d + "/ex2/strategy.py"], check=True),
                 sub(d + "/tournament.py", "first_strategy.act(first)",
                     "first_strategy.act(first, second)"),
                 sub(d + "/tournament.py", "second_strategy.act(second)",
                     "second_strategy.act(second, first)")),
             never=[r"KO +act\(\) on an invalid"], rc=0))
    add(Case("the matrix: a 'requests' string is not a use", "ft_the_matrix",
             "py", ["--spec", spec("the_matrix"), "--only", "ex1", "--quick"],
             mutate=lambda d: append(d + "/ex1/loading.py",
                                     '\nOPTIONAL = "requests"\n'),
             never=[r"missing: +requests"]))
    add(Case("cli commit from a folder above the project", "ft_libft", None,
             cli=["commit", "files"],
             mutate=lambda d: git_sub_project(d),
             want=[r"testing the last commit"],
             never=[r"KO +Makefile at the root", r"no file in"]))
    add(Case("cli lint on A-Maze-ing", "ft_a_maze_ing", None, cli=["lint"],
             want=[r"== lint =="], never=[r"has no lint check"]))
    add(Case("cli libft inside push_swap is a libft", "push_swap", None,
             cli=["list", "libft"], want=[r"^libft · "]))
    add(Case("cli a named pipe near the project does not block", "ft_libft",
             None, cli=["list"],
             mutate=lambda d: (write(d + "/x.py", ""), os.mkfifo(d + "/pipe")),
             want=[r"^libft · "], max_s=20))
    add(Case("cli a missing path is an error", "ft_libft", None,
             cli=["ft_nope.c"], want=[r"ft_nope\.c: no such file or folder"],
             rc=2))

    # ------------------------------------------------------------ smoke
    for tester in dict.fromkeys([*C.values(), "py", *SMOKE]):
        add(Case(f"{tester} --list", None, tester,
                 ["--list"] + (["--spec", spec("growing_code")]
                               if tester == "py" else []),
                 want=[r"^\w+\t"], rc=0))
    for tester in SMOKE + ["libft", "gnl"]:
        add(Case(f"{tester} on an empty folder", "", tester,
                 want=[r"\S"], never=[r"^RESULT \d+/\d+  all checks passed"]))

    # ------------------------------------------------------------ stopped
    # the build of SLOW_MAKEFILE sleeps for a minute: the run must end at
    # once, with no program nor temporary folder left (run_stopped)
    for sig, name, code in ((signal.SIGINT, "ctrl-c", 130),
                            (signal.SIGHUP, "closed terminal", 129),
                            (signal.SIGTERM, "kill", 143)):
        add(Case(f"{name} stops the tester at once", "", "libft",
                 mutate=slow_libft, stop=sig, rc=code))
    add(Case("ctrl-c with --keep leaves the build folder", "", "libft",
             ["--keep"], mutate=slow_libft, stop=signal.SIGINT, rc=130,
             want=[r"^build directory kept: "]))
    for sig, name, code in ((signal.SIGINT, "ctrl-c", 130),
                            (signal.SIGHUP, "closed terminal", 129)):
        add(Case(f"cli commit: {name}", "", None, cli=["commit"],
                 mutate=lambda d: (slow_libft(d), git_commit(d)),
                 stop=sig, rc=code))

    # ------------------------------------------------------------ CLI
    # a file touched since the commit: git would refresh its index
    add(Case("cli commit leaves the git index alone", "", None,
             cli=["commit", "files"],
             mutate=lambda d: (slow_libft(d), git_commit(d),
                               os.utime(d + "/libft.h", (1, 1))),
             want=[r"testing the last commit"]))
    add(Case("the repository checks leave the git index alone", "", "libft",
             ["--only", "repo"],
             mutate=lambda d: (slow_libft(d), git_commit(d),
                               os.utime(d + "/libft.h", (1, 1))),
             want=[r"== repo"]))
    add(Case("cli finds a project through links", "", None, cli=["list"],
             mutate=linked_maze, want=[r"^A-Maze-ing · "], rc=0))
    add(Case("cli help", None, None, cli=["help"], want=[r"42next failed"],
             rc=0))
    add(Case("cli lint on a Python project", "ft_growing_code", None,
             cli=["lint"], want=[r"^RESULT \d+/\d+  all checks passed"],
             never=[r"behaviour"], rc=0))
    add(Case("cli failed before any run", "ft_libft", None, cli=["failed"],
             want=[r"No finished run of libft yet"], rc=2))
    add(Case("cli libft folder without libft.h is found", "ft_libft", None,
             cli=["ft_strlen"],
             mutate=lambda d: remove(d + "/libft.h"),
             want=[r"^libft ", r"OK ft_strlen:"]))
    return out


SLOW_MAKEFILE = ("NAME = libft.a\n\nall: $(NAME)\n\n$(NAME):\n"
                 "\t@touch started\n\t@sleep 60\n\n"
                 "clean:\n\nfclean: clean\n\nre: fclean all\n")


def slow_libft(d):
    write(d + "/libft.h", "int\tft_isdigit(int c);\n")
    write(d + "/ft_isdigit.c", HDR + "\nint\tft_isdigit(int c)\n{\n"
          "\treturn (c >= '0' && c <= '9');\n}\n")
    write(d + "/Makefile", SLOW_MAKEFILE)


def git_commit(d):
    # no maintenance: git goes on with it in the background after the
    # commit, and its lock file comes and goes in .git
    git = ["git", "-C", d, "-c", "user.name=t", "-c", "user.email=t@t",
           "-c", "maintenance.auto=false", "-c", "gc.auto=0"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "x"]):
        subprocess.run(git + args, check=True, capture_output=True)


def big_map(d, w=20, h=10, drones=100):
    """A grid of 200 zones; the program sends the drones one by one."""
    cells = [(x, y) for x in range(w) for y in range(h)]
    lines = [f"nb_drones: {drones}", "start_hub: s 0 0",
             f"end_hub: e {w + 1} 0"]
    lines += [f"hub: z{x}_{y} {x + 1} {y}" for x, y in cells]
    lines += [f"connection: s-z0_{y}" for y in range(h)]
    lines += [f"connection: z{w - 1}_{y}-e" for y in range(h)]
    lines += [f"connection: z{x}_{y}-z{x + 1}_{y}" for x, y in cells
              if x + 1 < w]
    lines += [f"connection: z{x}_{y}-z{x}_{y + 1}" for x, y in cells
              if y + 1 < h]
    os.makedirs(d + "/maps")
    write(d + "/maps/grid.txt", "\n".join(lines) + "\n")
    write(d + "/fly.py", "import sys\n\nif __name__ == \"__main__\":\n"
          "    open(sys.argv[1]).close()\n"
          f"    for d in range(1, {drones + 1}):\n"
          f"        for x in range({w}):\n"
          "            print(f\"D{d}-z{x}_0\")\n"
          "        print(f\"D{d}-e\")\n")


def linked_maze(d):
    os.makedirs(d + "/shared")
    os.makedirs(d + "/repo")
    write(d + "/shared/maze.py", "print()\n")
    os.symlink("../shared/maze.py", d + "/repo/a_maze_ing.py")


def spec(name):
    return os.path.join(SPECS, name + ".json")


def git_sub_project(d):
    """d/proj holds the project, d is a git repository with one commit:
    42next commit, run from d, must export proj/ (not an empty tree)."""
    proj = os.path.join(d, "proj")
    os.makedirs(proj)
    for n in os.listdir(d):
        if n != "proj":
            shutil.move(os.path.join(d, n), os.path.join(proj, n))
    git_commit(d)


def empty_first(d, py):
    with open(spec(py), encoding="utf-8") as fh:
        first = json.load(fh)["exercises"][0]["file"]
    if not os.path.isfile(os.path.join(d, first)):
        raise MutationError(f"{first} not in the project")
    write(os.path.join(d, first), "# nothing yet\n")


# ---------------------------------------------------------------- running

def tree_files(d):
    """{path: md5 of its content} for every file under d."""
    out = {}
    for root, _, files in os.walk(d):
        for f in files:
            p = os.path.join(root, f)
            h = hashlib.md5()
            if os.path.islink(p):
                h.update(os.readlink(p).encode())
            elif os.path.isfile(p):     # a named pipe would block the open
                with open(p, "rb") as fh:
                    h.update(fh.read())
            out[os.path.relpath(p, d)] = h.hexdigest()
    return out


def find_projects(roots):
    """{folder name: path}, up to 3 levels under each root."""
    found = {}
    wanted = set(PY) | set(C)
    for root in roots:
        root = os.path.abspath(os.path.expanduser(root))
        for cur, dirs, _ in os.walk(root):
            depth = cur[len(root):].count(os.sep)
            dirs[:] = [x for x in sorted(dirs) if not x.startswith(".")]
            if depth >= 3:
                dirs[:] = []
            base = os.path.basename(cur)
            if base in wanted and base not in found:
                found[base] = cur
                dirs[:] = []
    return found


def tester_cmd(tester):
    path = ("py/run_tests.py" if tester == "py" else f"{tester}/run.py")
    return [sys.executable, "-B", os.path.join(TESTERS, path)]


def programs_of(tag):
    """The running programs whose environment holds tag (Linux only)."""
    found = []
    for pid in os.listdir("/proc") if os.path.isdir("/proc") else ():
        try:
            with open(f"/proc/{pid}/environ", "rb") as fh:
                if tag.encode() in fh.read():
                    with open(f"/proc/{pid}/comm", encoding="utf-8") as fh2:
                        found.append(fh2.read().strip())
        except OSError:
            pass            # not a process, ended, or not ours
    return found


def run_stopped(case, cmd, cwd, env, errs):
    """Run cmd, send case.stop once the build has started. (out, rc)."""
    tmp = env["TMPDIR"]
    p = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, env=env, start_new_session=True)
    end = time.time() + 60
    while time.time() < end and p.poll() is None and not any(
            "started" in files for _, _, files in os.walk(tmp)):
        time.sleep(0.05)
    if p.poll() is not None or time.time() >= end:
        errs.append("the build never started")
    t = time.time()
    # a terminal sends it to every program of the run, kill to one
    if case.stop == signal.SIGTERM:
        p.terminate()
    elif p.poll() is None:
        os.killpg(p.pid, case.stop)
    try:
        out = p.communicate(timeout=20)[0]
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        out = p.communicate()[0]
        errs.append("still running 20s after the signal")
    if time.time() - t > 3:
        errs.append(f"took {time.time() - t:.1f}s to stop")
    time.sleep(0.3)
    left = programs_of(tmp)
    if left:
        errs.append(f"programs still running: {', '.join(left)}")
    files = os.listdir(tmp)
    if bool(files) != ("--keep" in case.args):
        errs.append(f"left in the temporary folder: {files}")
    return out, p.returncode


def run_case(case, projects, baseline, work, logs):
    """(status, line, result): status PASS / FAIL / SKIP."""
    if case.project and case.project not in projects:
        return "SKIP", f"SKIP  {case.name}  (no {case.project} folder)", None
    d = os.path.join(work, re.sub(r"\W+", "_", case.name))
    if case.project:
        shutil.copytree(projects[case.project], d, symlinks=True,
                        ignore=shutil.ignore_patterns(".git"))
    else:
        os.makedirs(d)
    try:
        if case.mutate:
            case.mutate(d)
    except MutationError as exc:
        return "FAIL", (f"FAIL  {case.name}\n      the injected bug no "
                        f"longer applies: {exc}"), None
    before = tree_files(d)
    env = dict(os.environ, NO_COLOR="1", NEXT_NO_UPDATE="1", **case.env)
    env.pop("NEXT42_FAILED", None)
    if case.cli is not None:
        env["HOME"] = os.path.join(work, "home-" + os.path.basename(d))
        os.makedirs(env["HOME"], exist_ok=True)
        cmd = ["node", os.path.join(REPO, "bin", "42next.js"), *case.cli,
               "--no-color"]
        cwd = d
    elif case.project is None:
        cmd, cwd = [*tester_cmd(case.tester), *case.args], d
    else:
        cmd = [*tester_cmd(case.tester), "--project", d, "--no-color",
               *case.args]
        cwd = work
    errs = []
    t = time.time()
    try:
        if case.stop:
            env["TMPDIR"] = os.path.join(work, "tmp-" + os.path.basename(d))
            os.makedirs(env["TMPDIR"])
            out, rc = run_stopped(case, cmd, cwd, env, errs)
        else:
            p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                               env=env, timeout=900)
            out, rc = p.stdout + p.stderr, p.returncode
    except subprocess.TimeoutExpired as exc:
        out, rc = f"{exc.stdout or ''}{exc.stderr or ''}", None
    dt = time.time() - t
    if rc is None:
        errs.append("still running after 900s")
    for w in case.want:
        if not re.search(w, out, re.M):
            errs.append(f"missing /{w}/")
    for n in case.never:
        m = re.search(n, out, re.M)
        if m:
            errs.append(f"unexpected /{n}/: {m.group(0)[:100]}")
    if case.max_s and dt > case.max_s:
        errs.append(f"took {dt:.0f}s > {case.max_s}s")
    if case.rc is not None and rc != case.rc:
        errs.append(f"exit {rc}, expected {case.rc}")
    # a crash of 42next itself: a traceback at column 0 (the student's
    # tracebacks are quoted indented, as WARN / KO details)
    if re.search(r"^Traceback \(most recent call last\):", out, re.M):
        errs.append("Traceback in the output (42next crashed)")
    after = tree_files(d)
    if after != before:
        changed = sorted(p for p in {*before, *after}
                         if before.get(p) != after.get(p))
        errs.append("the project copy was modified: "
                    + ", ".join(changed[:5]))
    res = re.findall(r"^RESULT .*$", out, re.M)
    result = res[-1] if res else None
    if case.base:
        got = short_result(result)
        want = baseline.get(case.name)
        if want is None:
            errs.append(f"no baseline yet (got {got!r}): run with --update")
        elif got != want:
            errs.append(f"expected {want!r} (baseline), got {got!r}")
    status = "FAIL" if errs else "PASS"
    line = f"{status}  {case.name}  ({dt:.0f}s) {result or ''}".rstrip()
    if errs:
        line += "\n      " + "\n      ".join(errs)
        log = os.path.join(logs, re.sub(r"\W+", "_", case.name) + ".log")
        with open(log, "w", encoding="utf-8") as fh:
            fh.write(" ".join(cmd) + "\n\n" + out)
        line += f"\n      output: {log}"
    shutil.rmtree(d, ignore_errors=True)
    return status, line, short_result(result)


def short_result(line):
    """'RESULT 510/530' from the full RESULT line."""
    if not line:
        return None
    m = re.match(r"RESULT \d+/\d+", line)
    return m.group(0) if m else line


def main():
    # started in the background, it ignores ctrl-c, and so would the testers
    signal.signal(signal.SIGINT, signal.default_int_handler)
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("projects", nargs="+", help="folders with 42 projects")
    ap.add_argument("--only", default="", help="cases whose name has this")
    ap.add_argument("--update", action="store_true",
                    help="write the RESULT lines of this run as baselines")
    ap.add_argument("-j", type=int, default=max(2, (os.cpu_count() or 2) // 2))
    args = ap.parse_args()

    projects = find_projects(args.projects)
    try:
        with open(BASELINE, encoding="utf-8") as fh:
            baseline = json.load(fh)
    except (OSError, ValueError):
        baseline = {}
    todo = [c for c in cases() if args.only in c.name]
    work = tempfile.mkdtemp(prefix="42next-battery-")
    logs = tempfile.mkdtemp(prefix="42next-battery-logs-")
    print(f"{len(todo)} cases, {len(projects)} projects found, "
          f"{args.j} at a time")
    counts = {"PASS": 0, "FAIL": 0, "SKIP": 0}
    new = dict(baseline)
    t = time.time()
    try:
        with ThreadPoolExecutor(max_workers=args.j) as pool:
            futs = {pool.submit(run_case, c, projects, baseline, work, logs):
                    c for c in todo}
            for fut in as_completed(futs):
                case = futs[fut]
                status, line, result = fut.result()
                counts[status] += 1
                print(line, flush=True)
                if case.base and result:
                    new[case.name] = result
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if args.update:
        with open(BASELINE, "w", encoding="utf-8") as fh:
            json.dump(dict(sorted(new.items())), fh, indent=1)
            fh.write("\n")
        print(f"baselines written: {BASELINE}")
    if not counts["FAIL"]:
        shutil.rmtree(logs, ignore_errors=True)
    print(f"\n{counts['PASS']} passed, {counts['FAIL']} failed, "
          f"{counts['SKIP']} skipped ({time.time() - t:.0f}s)")
    return 1 if counts["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
