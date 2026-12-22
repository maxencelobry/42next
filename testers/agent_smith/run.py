#!/usr/bin/env python3
"""42next - Agent Smith tester (subject v1.3).

    python3 -B run.py --project DIR [--only g1,g2] [--list] [--quick]
                      [--verbose] [--keep] [--no-color]

Everything runs offline, in a temporary copy of the project, with the
project's own .venv/bin/python (uv sync) when it has one. No external API
is called, no model is downloaded, no Docker image is pulled:

- sandbox: the `sandbox` script of pyproject.toml ([project.scripts], what
  `uv run sandbox` runs) is the interactive sandbox, a REPL: it gets a
  configuration file written by the tester (allowed_directories with two
  entries) and entries typed on stdin (each entry, a blank line, then EOF
  as Ctrl+D). A sandbox that does not run them is a KO and the rest is
  SKIP. Every check looks at what the code did (a marker only the executed
  code can print, a file written outside, a connection to a port of the
  tester), never at the words of an error message.
- mcp: the sandbox connected to a small MCP server written by the tester
  (stdio and streamable HTTP), as the evaluation does with "an unknown MCP
  server".
- tools: mcp_tools_swebench.py / mcp_tools_mbpp.py started over stdio,
  the tester being the MCP client. The SWE-bench tools are called on a
  temporary git repository, TESTBED_PATH (and nothing else) naming it, as
  the moulinette does. Tools that only work inside the task's Docker
  container are SKIP. run_tests(code, test_list) of MBPP gets a right and
  a wrong function.
- agent: `python -m agent_mbpp` with --provider-url pointing to a scripted
  OpenAI-compatible endpoint of the tester on 127.0.0.1 (fake keys in the
  usual variables: OPENROUTER_API_KEY, OPENAI_API_KEY, ...). The answers are
  written in advance (a Python block, final_answer...); the requests and
  the solution.json are compared. An agent that never calls that endpoint
  (another API) is SKIP. The SWE-bench agent needs a Docker image: only its
  error handling is run.

Decisions on what the subject leaves open:
- extraction of the XML / JSON / ReAct formats ("should handle"),
  persistent variables, resources and prompts listed, tokens equal to the
  usage the provider returned, the escapes that walk attributes
  (random._os, __subclasses__), a sandbox that goes on after raise
  KeyboardInterrupt, no message on a timeout, a Python other than 3.10 in
  the .venv, no uv.lock, open() refused even in the allowed directories,
  the value of an expression not printed by the REPL, a submodule allowed
  without ".*", a non-zero exit code on EOF, no SIGTERM handler with
  Docker in the code: WARN.
- open() works in the first allowed directory but not in the second: KO
  ("Several entries are allowed"). A directory whose name only starts
  with an allowed one (allowed-x): KO.
- BENCHMARK_REPORT.md providers: the hosts of the api_url of the steps
  (the provider names of the report when no step has one).
- an observation of 2 MB sent back as it is: KO (it cannot fit in the 6k
  input tokens of MBPP); cut without saying so: WARN.
- once the input tokens of the requests are past 6,000, one more request:
  KO ("Exceeding any of these limits will result in a failure").
- search_code / definitions / references: "path:line content" (subject) or
  "path:line:content" (grep -n, WARN); the path must be absolute.
--quick: no 30 s sandbox timeout inside the agent, no extraction formats.
"""

import ast
import copy
import json
import os
import queue
import random
import re
import shlex
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time
from concurrent import futures
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "common"))

import core  # noqa: E402

GROUPS = [
    ("files", "pyproject.toml (uv, Python 3.10), sandbox script, agent "
              "modules, MCP tool files, configuration files"),
    ("models", "the Pydantic models of the subject"),
    ("code", "forbidden libraries, API keys in the code, docstrings"),
    ("readme", "README.md requirements (+ architecture, agent loop, sandbox, "
               "tools, benchmark)"),
    ("benchmark", "BENCHMARK_REPORT.md (5 models, 2 providers) and its "
                  "solution.json files"),
    ("repo", "repository hygiene: no Docker image, no model weights"),
    ("sandbox", "uv run sandbox: the REPL, imports, builtins, allowed "
                "directories, network, timeout, memory"),
    ("mcp", "the sandbox with an unknown MCP server (stdio and HTTP)"),
    ("tools", "the mandatory MCP tools (TESTBED_PATH) on a git repository, "
              "run_tests of MBPP"),
    ("agent", "python -m agent_mbpp with a scripted local model: loop, "
              "feedback, solution.json"),
    ("errors", "bad files, arguments and providers: a clear error, no "
               "traceback"),
]

# Sentences of the subject (v1.3) behind every KO.
Q = {
    "py310": "You must use Python 3.10.",
    "uv": "You must use uv as your package manager.",
    "crash": "All errors must be handled gracefully — crashes during "
             "evaluation will result in failure.",
    "documented": "Your code must be readable, structured, and documented.",
    "orchestration": "You must not use any library that re-implements agent "
                     "orchestration logic (e.g., llama-index, smolagents, "
                     "langgraph, crewai, autogen).",
    "restricted": "You are expected to implement the security mechanisms "
                  "using only standard Python libraries and builtins. No "
                  "external packages like RestrictedPython are allowed.",
    "sandbox_cli": "uv run sandbox --mcp-stdio \"python mcp_tools_mbpp.py\" "
                   "sandbox_template.json",
    "mcp_root": "The MCP tool files (mcp_tools_mbpp.py, "
                "mcp_tools_swebench.py) should be located at the root of "
                "your repository",
    "agent_cli": "uv run python -m agent_mbpp --task-file "
                 "../cache/mbpp_task.json --output ../cache/mbpp_solution.json"
                 " --model-name \"model/name\" --provider-url "
                 "\"https://provider.api/v1\"",
    "swe_cli": "uv run python -m agent_swebench --task-file "
               "../cache/swebench_task.json --output "
               "../cache/swebench_solution.json --model-name \"model/name\" "
               "--provider-url \"https://provider.api/v1\"",
    "config_files": "Your repository must contain: [...] Configuration files "
                    "for sandbox and models",
    "pydantic_cfg": "Sandbox limits and behavior must be configurable using "
                    "Pydantic models and JSON configuration files.",
    "pydantic_mbpp": "Define Pydantic models for: Task input [...] Agent "
                     "output",
    "repl": "The interactive sandbox (uv run sandbox with no task argument) "
            "is a REPL-style command-line mode. It must open a prompt, read "
            "user-typed code in a loop, and execute each entry inside the "
            "sandbox namespace",
    "repl_err": "After each entry it prints the result or any raised error "
                "and returns to the prompt.",
    "repl_exit": "It exits cleanly on the exit command or on EOF (Ctrl+D).",
    "imports": "Import restrictions: Only modules from the configured "
               "allowlist may be imported",
    "wildcard": "An entry ending in .* also allows importing that module's "
                "submodules (e.g. collections.* permits collections.abc).",
    "fs": "Filesystem restrictions: file access by the sandboxed code is "
          "limited to an allowlist of directories (the allowed_directories "
          "field of SandboxConfig).",
    "fs_many": "Several entries are allowed so you can keep the task "
               "workspace (e.g., /testbed) separate from a writable "
               "scratch/runtime area (e.g., /tmp/agent); anything outside "
               "the allowlist is denied.",
    "network": "No network access: Prevent any outbound or inbound network "
               "connections",
    "timeout": "Execution timeout: Terminate code exceeding the configured "
               "timeout (applies only to sandboxed code)",
    "memory": "Memory limits: Terminate code exceeding allowed RAM usage",
    "builtins": "Restricted builtins: Remove or override dangerous builtins "
                "to prevent privilege escalation",
    "propagate": "KeyboardInterrupt and SystemExit must not be silently "
                 "caught — they need to reach the agent loop for proper "
                 "shutdown.",
    "final_answer": "It is always available in the sandbox namespace "
                    "regardless of which MCP server is connected.",
    "not_mcp": "final_answer is not an MCP tool — it is not provided by any "
               "MCP server.",
    "callable": "MCP tools must be callable as Python functions from the "
                "sandbox",
    "unknown": "The system will be tested with an unknown MCP server",
    "transports": "Both stdio and streamable HTTP transports must be "
                  "supported for MCP server connections",
    "exposed": "MCP tools, resources, and prompts must be exposed",
    "tools_all": "You must implement all the following tools.",
    "read_file": "read_file(filepath, start_line, end_line) Read the content "
                 "of a file with line numbers. The output format must be "
                 "similar to cat -n: <line_number>: <line_content>",
    "edit_file": "edit_file(filepath, old_str, new_str) Replace an exact "
                 "string in a file with a new string.",
    "list_files": "list_files(directory, pattern) List files in a directory "
                  "matching a given pattern.",
    "search_code": "search_code(pattern, file_pattern) Perform a grep-like "
                   "search in the codebase. The output must follow this "
                   "format: /absolute/path_to_file.py:<line_number> "
                   "<line_content>",
    "definition": "search_function_or_class_definition_in_code(name) Find "
                  "the definition of a function or a class. The output "
                  "format must be similar to search_code format.",
    "references": "find_references(name, filepath, line) Find all usages of "
                  "a symbol (function or class). The output format must be "
                  "similar to search_code format.",
    "run_command": "run_command(command, workdir) Execute a shell command in "
                   "the specified working directory. Returns the command's "
                   "stdout, stderr, and exit code.",
    "get_patch": "get_patch() Retrieve the unified git diff of all changes "
                 "made to the repository",
    "filemode": "Generate and submit valid patches using 'git -c "
                "core.fileMode=false diff'",
    "testbed": "the moulinette sets the environment variable TESTBED_PATH "
               "to the repository root before starting your MCP server. "
               "Your tools must read this exact variable name to locate the "
               "repository.",
    "run_tests": "run_tests(code, test_list) Run a candidate solution "
                 "against the given test assertions. It returns a JSON "
                 "string with a success boolean (whether all assertions "
                 "passed) and an output field.",
    "kill": "The timeout is enforced by force-killing your agent's process "
            "(and any process it spawned) with SIGTERM then SIGKILL [...] "
            "make sure your Docker container cleanup can still run in that "
            "case (e.g. a signal handler)",
    "fb_nocode": "Your sandbox must provide explicit feedback to the LLM in "
                 "all of these situations: No valid code block was found in "
                 "the model's response",
    "fb_timeout": "Your sandbox must provide explicit feedback to the LLM in "
                  "all of these situations: Execution hit the timeout and "
                  "output is partial",
    "fb_trunc": "Your sandbox must provide explicit feedback to the LLM in "
                "all of these situations: Tool output was truncated due to "
                "size limits",
    "fb_syntax": "Your sandbox must provide explicit feedback to the LLM in "
                 "all of these situations: An edit introduced a syntax error "
                 "or lint violation",
    "observe": "Feed the sandbox execution results back to the LLM",
    "extract": "your extraction layer should handle different output "
               "formats that LLMs produce [...] Non-Python formats should be "
               "converted to equivalent Python function calls",
    "prompt": "Design the system prompt, including: clear documentation of "
              "the available tools, examples of structured response slots "
              "(e.g. Thought, Code, Observation)",
    "manual": "Generate a sandbox manual to be fed to the LLM prompt, which "
              "must include the MCP tools doc, or how to access it.",
    "system_prompt": "SolutionOutput must include a system_prompt field "
                     "containing the full system prompt sent to the LLM.",
    "steps": "Each step in the steps array of SolutionOutput must include "
             "api_url, model_name, fields identifying the LLM endpoint used "
             "for that step, plus llm_output (raw LLM response), "
             "sandbox_input (code sent to sandbox), sandbox_output "
             "(execution result), and retries (API retry count).",
    "output": "This is the JSON structure your agent must produce and write "
              "to solution.json.",
    "limits": "Your implementation must strictly respect the following "
              "execution limits. Exceeding any of these limits will result "
              "in a failure of the corresponding task.",
    "retries": "retries: Number of LLM API retries before getting a "
               "successful response (0 = first attempt succeeded)",
    "requests": "total_requests: Total number of LLM API requests made "
                "(including retries)",
    "sums": "total_input_tokens: Sum of input_tokens across all steps",
    "rotation": "Token rotation must be implemented to handle rate limits "
                "and quota exhaustion.",
    "persist": "This approach is more expressive than JSON tool calling, "
               "allowing: Persistent variables between steps",
    "hardcoded": "Hardcoded API keys in your code are a security failure. "
                 "All API keys must be loaded from environment variables or "
                 "configuration files (.env).",
    "max_iter": "max_iterations should be a configurable parameter of your "
                "agent loop.",
    "success": "success: Whether the agent believes it solved the task",
    "readme_en": "Your README must be written in English.",
    "bench": "You must produce a benchmark report (BENCHMARK_REPORT.md at "
             "the root of your repository) comparing at least 5 models "
             "across at least 2 providers on the same set of at least 3 "
             "SWE-bench tasks.",
    "bench_setup": "Setup: Which models/providers were compared, which tasks "
                   "were used, and why those tasks were selected",
    "bench_table": "Results table: For each model × task combination: "
                   "Pass/Fail, Iterations used, Total input tokens, Total "
                   "output tokens, Wall-clock time",
    "bench_reliab": "Provider reliability: For each model/provider: Average "
                    "response time per request, Number of retries needed "
                    "[...], Overall availability during benchmark runs",
    "bench_inter": "Intermediary metrics (at least 2 of the following)",
    "bench_ablation": "Ablation study: At least one before/after comparison "
                      "of a change to your agent",
    "bench_concl": "Conclusions: Which model(s) you selected for your final "
                   "pipeline and why. Which models can be disregarded and "
                   "why.",
    "bench_json": "The backing solution.json files must be present in your "
                  "repository.",
    "no_images": "Do not include Docker images, large model weights, or "
                 "generated outputs.",
}

README_PARTS = [
    ("System architecture", r"architecture"),
    ("Agent loop explanation", r"agent(ic)?[ -]loop|thought\W{1,12}code\W{1,"
                               r"12}observation|reasoning loop|react loop|"
                               r"main loop"),
    ("Sandbox design", r"#[^\n]*sandbox|sandbox[^\n]{0,200}(isolat|restrict|"
                       r"allow.?list|white.?list|timeout|memory|limit|secur|"
                       r"process|builtins)|(isolat|restrict|allow.?list|"
                       r"secur|limit)[^\n]{0,200}sandbox"),
    ("Tool implementation details", r"read_file|search_code|edit_file|"
                                    r"run_command|get_patch|mcp tools?|"
                                    r"\btools?\b.{0,40}implement|implement"
                                    r".{0,40}\btools?\b"),
    ("Benchmark results and analysis", r"benchmark"),
]

SKIP_DIRS = {".git", "__pycache__", ".mypy_cache", ".venv", "venv", "env",
             "build", "dist", "node_modules", ".tox", ".pytest_cache",
             ".ruff_cache", "site-packages"}
# libraries that re-implement agent orchestration (the subject's list),
# then the ones the subject does not name (WARN)
ORCHESTRATION = ("llama_index", "llama-index", "smolagents", "langgraph",
                 "crewai", "autogen", "autogen_agentchat", "autogen_core",
                 "autogen_ext", "pyautogen", "ag2")
ORCHESTRATION_WARN = ("langchain", "langchain_core", "langchain_community",
                      "haystack", "semantic_kernel", "pydantic_ai", "agno",
                      "phi", "phidata", "openai-agents", "dspy", "camel")
RESTRICTED_LIBS = ("RestrictedPython", "restrictedpython")
KEY_PATTERNS = [
    re.compile(r"\bsk-or-v1-[0-9a-f]{32,}"),
    re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{32,}"),
    re.compile(r"\bgsk_[A-Za-z0-9]{40,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}"),
    re.compile(r"\bhf_[A-Za-z0-9]{30,}"),
    re.compile(r"\bxai-[A-Za-z0-9]{40,}"),
    re.compile(r"\bfw_[A-Za-z0-9]{20,}"),
    re.compile(r"\bpplx-[A-Za-z0-9]{40,}"),
    re.compile(r"\bnvapi-[A-Za-z0-9_-]{40,}"),
    re.compile(r"(?i)\b\w*(?:api_?key|token|secret)\w*\s*[:=]\s*[\"']"
               r"(?!sk-42next)([A-Za-z0-9_\-]{32,})[\"']"),
]
HEAVY_EXT = (".gguf", ".safetensors", ".pt", ".pth", ".ckpt", ".onnx", ".h5",
             ".bin", ".tar", ".tar.gz", ".tgz", ".npz", ".pkl")

# The subject's default authorized_imports (SandboxConfig)
DEFAULT_IMPORTS = ["math", "math.*", "collections", "collections.*",
                   "itertools", "re", "json", "typing", "typing.*",
                   "functools", "operator", "heapq", "bisect", "copy",
                   "string", "random", "datetime", "datetime.*", "array",
                   "cmath"]

SWE_TOOLS = [
    ("read_file", ("filepath", "start_line", "end_line")),
    ("edit_file", ("filepath", "old_str", "new_str")),
    ("list_files", ("directory", "pattern")),
    ("search_code", ("pattern", "file_pattern")),
    ("search_function_or_class_definition_in_code", ("name",)),
    ("find_references", ("name", "filepath", "line")),
    ("run_tests", ()),
    ("get_patch", ()),
    ("run_command", ("command", "workdir")),
]

MODEL = "42next/stub-model"
FAKE_KEY = "sk-42next-fake-key-1"
FAKE_KEY2 = "sk-42next-fake-key-2"
KEY_VARS = ("OPENROUTER", "OPENAI", "GROQ", "TOGETHER", "MISTRAL", "GEMINI",
            "GOOGLE", "COHERE", "FIREWORKS", "PERPLEXITY", "ANYSCALE",
            "DEEPSEEK", "CEREBRAS", "NVIDIA", "HF", "HUGGINGFACE", "LLM")

TRACEBACK = "Traceback (most recent call last)"
ERRORISH = re.compile(
    r"error|invalid|must|missing|cannot|can't|could not|couldn't|not found|"
    r"unknown|expected|wrong|\bbad\b|no such|usage|not allowed|incorrect|"
    r"unable|exist|required|empty|malformed|failed|refused|unreachable|"
    r"erreur", re.I)
ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*"
                     r"(?:\x07|\x1b\\)|\x1b[()*+][0-9A-Za-z]|"
                     r"\x1b[=>78DEHMNOc]")

PY = shutil.which("python3") or sys.executable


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


def short(text, width=110):
    text = " ".join(str(text).split())
    return text if len(text) <= width else text[:width] + "..."


def walk_files(top, exts=None):
    out = []
    for root, dirs, files in os.walk(top):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS
                         and not d.startswith(".")
                         and not os.path.isfile(os.path.join(root, d,
                                                             "pyvenv.cfg")))
        for f in sorted(files):
            if exts is None or f.endswith(exts):
                out.append(os.path.join(root, f))
    return out


def py_files(top):
    return walk_files(top, (".py",))


def parallel(fn, items):
    items = list(items)
    if len(items) <= 1:
        return [fn(i) for i in items]
    with futures.ThreadPoolExecutor(min(16, len(items))) as pool:
        return list(pool.map(fn, items))


# --------------------------------------------------------------------------
# running programs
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


class Outcome:
    def __init__(self, rc, out, err, timed_out, elapsed):
        self.rc = rc
        self.out = plain(out.decode("utf-8", "replace"))
        self.err = plain(err.decode("utf-8", "replace"))
        self.all = self.out + "\n" + self.err
        self.timed_out = timed_out
        self.elapsed = elapsed
        self.traceback = TRACEBACK in self.all
        self.crashed = rc is not None and rc < 0

    def status(self):
        if self.timed_out:
            return f"still running after {self.elapsed:.0f}s (killed)"
        if self.crashed:
            try:
                return f"killed by {signal.Signals(-self.rc).name}"
            except ValueError:
                return f"killed by signal {-self.rc}"
        return f"exit code {self.rc}"


def run_program(cmd, cwd, env, stdin=b"", timeout=30):
    if STOPPING.is_set():
        raise KeyboardInterrupt
    start = time.monotonic()
    try:
        proc = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=env,
                                start_new_session=True)
    except OSError as exc:
        return Outcome(127, b"", str(exc).encode(), False, 0.0)
    with LIVE_LOCK:
        LIVE.add(proc)
    timed_out = False
    try:
        try:
            out, err = proc.communicate(stdin, timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            out, err = proc.communicate()
        # what the program left behind (an MCP server it started...)
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    finally:
        with LIVE_LOCK:
            LIVE.discard(proc)
    return Outcome(None if timed_out else proc.returncode, out or b"",
                   err or b"", timed_out, time.monotonic() - start)


def find_python(project):
    """(python, shown name, venv dir or None): the project's venv (uv sync
    puts its dependencies there), else python3."""
    for d in (".venv", "venv", "env"):
        for exe in ("python3", "python"):
            path = os.path.join(project, d, "bin", exe)
            if os.path.isfile(path) and os.access(path, os.X_OK):
                res = core.run([path, "-c", "pass"], timeout=20)
                if res.rc == 0:
                    return path, f"{d}/bin/{exe}", os.path.join(project, d)
    return PY, "python3", None


def is_local(top, name):
    for base in (top, os.path.join(top, "src")):
        if os.path.isfile(os.path.join(base, name + ".py")) or \
                os.path.isdir(os.path.join(base, name)):
            return True
    return False


def missing_module(top, text):
    """A module the program needs and the interpreter does not have."""
    if TRACEBACK not in text:
        return None
    m = re.search(r"ModuleNotFoundError: No module named '([\w.]+)'", text)
    if not m:
        return None
    mod = m.group(1).split(".")[0]
    return None if is_local(top, mod) else mod


# --------------------------------------------------------------------------
# pyproject.toml (tomllib from 3.11; a small reader before)
# --------------------------------------------------------------------------

def load_toml(text):
    try:
        import tomllib  # type: ignore[import-not-found,unused-ignore]
        return tomllib.loads(text)
    except ImportError:
        pass
    except Exception:
        return None
    data = {}
    table = data
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip() if '"' not in raw else raw.strip()
        if not line:
            continue
        m = re.fullmatch(r"\[\[?([^\]]+)\]\]?", line)
        if m:
            table = data
            for part in m.group(1).split("."):
                table = table.setdefault(part.strip().strip('"'), {})
            continue
        m = re.fullmatch(r"([\w.\"-]+)\s*=\s*(.+)", line)
        if m:
            value = m.group(2).strip()
            if value[:1] in "\"'":
                value = value[1:value.find(value[0], 1)]
            table[m.group(1).strip('"')] = value
    return data


def allows_310(spec):
    """True / False: a requires-python specifier allows 3.10.x; None: not
    understood."""
    ok_any = False
    for patch in range(0, 21):
        cand = (3, 10, patch)
        ok = True
        for clause in spec.split(","):
            if not clause.strip():
                continue
            m = re.fullmatch(r"\s*(~=|===|==|!=|<=|>=|<|>)\s*([\d.]+?)"
                             r"(\.\*)?\s*", clause)
            if not m:
                return None
            op, ver, star = m.groups()
            v = tuple(int(x) for x in ver.split(".") if x)
            if star or op in ("==", "!=", "===") and len(v) < 3:
                same = cand[:len(v)] == v
                if (op in ("==", "===") and not same) or (op == "!=" and same):
                    ok = False
                continue
            vv = v + (0,) * (3 - len(v))
            if op == "~=":
                ok = ok and cand >= vv and cand[:len(v) - 1] == v[:-1]
            elif op in ("==", "==="):
                ok = ok and cand == vv
            elif op == "!=":
                ok = ok and cand != vv
            elif op == ">=":
                ok = ok and cand >= vv
            elif op == "<=":
                ok = ok and cand <= vv
            elif op == ">":
                ok = ok and cand > vv
            elif op == "<":
                ok = ok and cand < vv
        ok_any = ok_any or ok
    return ok_any


def toml_scripts(data):
    proj = (data or {}).get("project") or {}
    scripts = proj.get("scripts") or {}
    if not scripts:
        scripts = ((data or {}).get("tool", {}).get("poetry", {})
                   .get("scripts") or {})
    return scripts if isinstance(scripts, dict) else {}


def toml_deps(data):
    proj = (data or {}).get("project") or {}
    deps = list(proj.get("dependencies") or [])
    for group in (proj.get("optional-dependencies") or {}).values():
        deps += list(group or [])
    for group in ((data or {}).get("dependency-groups") or {}).values():
        deps += [d for d in group or [] if isinstance(d, str)]
    out = []
    for d in deps:
        if isinstance(d, str):
            m = re.match(r"\s*([A-Za-z0-9_.-]+)", d)
            if m:
                out.append(m.group(1))
    return out


# --------------------------------------------------------------------------
# the scripted OpenAI-compatible endpoint
# --------------------------------------------------------------------------

class Scenario:
    def __init__(self, name, replies, fail_first=0, usage=(300, 40),
                 mode="ok"):
        self.name = name
        self.replies = replies
        self.fail_first = fail_first
        self.usage = usage
        self.mode = mode
        self.records = []       # one dict per request
        self.other = []         # requests to another path
        self.ok = 0


def apply_stop(text, stop):
    """Cut the text at the first stop sequence, as the real APIs do."""
    if isinstance(stop, str):
        stop = [stop]
    cut = len(text)
    for s in stop or []:
        if isinstance(s, str) and s:
            i = text.find(s)
            if 0 <= i < cut:
                cut = i
    return text[:cut]


def msg_text(content):
    if isinstance(content, list):
        return "\n".join(str(p.get("text", "")) for p in content
                         if isinstance(p, dict))
    return content if isinstance(content, str) else ""


class LocalServer(ThreadingHTTPServer):
    """Without the name lookup of its own address (35s on some Macs)."""

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class Provider:
    """OpenAI-compatible chat completions on 127.0.0.1, scripted answers."""

    def __init__(self):
        self.lock = threading.Lock()
        self.scenarios = {}
        provider = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                provider.get(self)

            def do_POST(self):
                provider.post(self)

        self.server = LocalServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever,
                         daemon=True).start()

    def url(self, name):
        return f"http://127.0.0.1:{self.port}/openrouter/s/{name}/api/v1"

    def add(self, sc):
        with self.lock:
            self.scenarios[sc.name] = sc
        return sc

    @staticmethod
    def send(h, status, body, ctype="application/json", headers=()):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        h.send_response(status)
        h.send_header("Content-Type", ctype)
        h.send_header("Content-Length", str(len(body)))
        for k, v in headers:
            h.send_header(k, v)
        h.end_headers()
        try:
            h.wfile.write(body)
        except OSError:
            pass

    def scenario(self, h):
        m = re.search(r"/s/(\w+)/", h.path)
        with self.lock:
            return self.scenarios.get(m.group(1)) if m else None

    def get(self, h):
        if h.path.rstrip("/").endswith("/models"):
            self.send(h, 200, {"object": "list", "data": [
                {"id": MODEL, "object": "model", "owned_by": "42next"}]})
        else:
            self.send(h, 404, {"error": {"message": "not found"}})

    def post(self, h):
        length = int(h.headers.get("Content-Length") or 0)
        raw = h.rfile.read(length) if length else b""
        sc = self.scenario(h)
        if sc is None:
            self.send(h, 404, {"error": {"message": "unknown 42next path"}})
            return
        if not h.path.split("?")[0].rstrip("/").endswith("/chat/completions"):
            with self.lock:
                sc.other.append(h.path)
            self.send(h, 404, {"error": {"message": "42next: only "
                                         "/chat/completions here"}})
            return
        try:
            body = json.loads(raw.decode("utf-8", "replace"))
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            self.send(h, 400, {"error": {"message": "invalid JSON"}})
            return
        msgs = [m for m in body.get("messages") or [] if isinstance(m, dict)]
        rec = {"messages": msgs, "body": body, "status": 0, "reply": "",
               "usage": (0, 0), "auth": h.headers.get("Authorization") or
               h.headers.get("x-api-key") or ""}
        with self.lock:
            sc.records.append(rec)
            if sc.mode == "garbled":
                rec["status"] = 200
                self.send(h, 200, b"<html>42next: not JSON</html>",
                          "text/html")
                return
            if sc.fail_first > 0:
                sc.fail_first -= 1
                rec["status"] = 429
                self.send(h, 429, {"error": {
                    "message": "Rate limit exceeded (42next)", "code": 429,
                    "type": "rate_limit_exceeded"}},
                    headers=[("Retry-After", "0")])
                return
            k = sc.ok
            sc.ok += 1
            reply = sc.replies[min(k, len(sc.replies) - 1)]
        stop = body.get("stop") or body.get("stop_sequences")
        text = apply_stop(reply, stop)
        p = sc.usage[0] + 7 * k
        c = sc.usage[1] + k
        rec.update(status=200, reply=text, usage=(p, c))
        usage = {"prompt_tokens": p, "completion_tokens": c,
                 "total_tokens": p + c}
        base = {"id": f"chatcmpl-42next-{sc.name}-{k}",
                "created": int(time.time()), "model": body.get("model")
                or MODEL, "system_fingerprint": "42next"}
        if body.get("stream"):
            first = dict(base, object="chat.completion.chunk", choices=[{
                "index": 0, "delta": {"role": "assistant", "content": text},
                "finish_reason": None}])
            last = dict(base, object="chat.completion.chunk", choices=[{
                "index": 0, "delta": {}, "finish_reason": "stop"}],
                usage=usage)
            data = (f"data: {json.dumps(first)}\n\n"
                    f"data: {json.dumps(last)}\n\ndata: [DONE]\n\n").encode()
            self.send(h, 200, data, "text/event-stream")
            return
        self.send(h, 200, dict(base, object="chat.completion", choices=[{
            "index": 0, "message": {"role": "assistant", "content": text},
            "finish_reason": "stop"}], usage=usage))


# --------------------------------------------------------------------------
# the MCP server of the tester ("an unknown MCP server")
# --------------------------------------------------------------------------

STUB_MCP = r'''
"""A small MCP server for 42next (stdio, newline-delimited JSON-RPC)."""
import json
import sys

TOOLS = [
    {"name": "zz42_echo", "description": "Echo a text back (42next).",
     "inputSchema": {"type": "object", "properties": {
         "text": {"type": "string", "description": "the text"}},
         "required": ["text"]}},
    {"name": "zz42_add", "description": "Add two integers (42next).",
     "inputSchema": {"type": "object", "properties": {
         "a": {"type": "integer"}, "b": {"type": "integer"}},
         "required": ["a", "b"]}},
    {"name": "zz42_fail", "description": "A tool that always fails.",
     "inputSchema": {"type": "object", "properties": {
         "text": {"type": "string"}}, "required": []}},
]
VERSIONS = ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"]


def text_result(text, error=False):
    return {"content": [{"type": "text", "text": text}], "isError": error}


def handle(msg, log):
    method = msg.get("method")
    if method:
        log(method)
    if "id" not in msg or not method:
        return None
    rid = msg["id"]
    params = msg.get("params") or {}

    def ok(result):
        return {"jsonrpc": "2.0", "id": rid, "result": result}

    if method == "initialize":
        version = params.get("protocolVersion")
        if version not in VERSIONS:
            version = "2025-06-18"
        return ok({"protocolVersion": version,
                   "capabilities": {"tools": {"listChanged": False},
                                    "resources": {}, "prompts": {}},
                   "serverInfo": {"name": "zz42-server", "version": "1.0"},
                   "instructions": "42next test server"})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": TOOLS})
    if method == "resources/list":
        return ok({"resources": [{"uri": "zz42://notes", "name": "zz42_notes",
                                  "description": "A 42next resource.",
                                  "mimeType": "text/plain"}]})
    if method == "resources/templates/list":
        return ok({"resourceTemplates": []})
    if method == "resources/read":
        return ok({"contents": [{"uri": "zz42://notes",
                                 "mimeType": "text/plain",
                                 "text": "zz42 resource text"}]})
    if method == "prompts/list":
        return ok({"prompts": [{"name": "zz42_prompt", "arguments": [],
                                "description": "A 42next prompt."}]})
    if method == "prompts/get":
        return ok({"description": "A 42next prompt.", "messages": [
            {"role": "user", "content": {"type": "text",
                                         "text": "zz42 prompt text"}}]})
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "zz42_echo":
            return ok(text_result("echo:%s:42n" % args.get("text")))
        if name == "zz42_add":
            try:
                total = int(args.get("a")) + int(args.get("b"))
            except (TypeError, ValueError):
                return ok(text_result("zz42_add: a and b must be integers",
                                      True))
            return ok(text_result("zz42-sum-%d" % total))
        if name == "zz42_fail":
            return ok(text_result("zz42-tool-error: this tool always fails",
                                  True))
        return {"jsonrpc": "2.0", "id": rid, "error": {
            "code": -32602, "message": "Unknown tool: %s" % name}}
    return {"jsonrpc": "2.0", "id": rid, "error": {
        "code": -32601, "message": "Method not found: %s" % method}}


def main():
    path = sys.argv[2] if len(sys.argv) > 2 else None

    def log(method):
        if path:
            with open(path, "a") as fh:
                fh.write(method + "\n")

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        msgs = msg if isinstance(msg, list) else [msg]
        for m in msgs:
            if isinstance(m, dict):
                out = handle(m, log)
                if out is not None:
                    sys.stdout.write(json.dumps(out) + "\n")
                    sys.stdout.flush()


if __name__ == "__main__":
    main()
'''


class McpHttp:
    """The same server, streamable HTTP (JSON answers), on 127.0.0.1."""

    def __init__(self):
        ns = {}
        exec(compile(STUB_MCP, "42next-mcp-stub", "exec"), ns)
        self.handle = ns["handle"]
        self.log = []
        self.lock = threading.Lock()
        srv = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                Provider.send(self, 405, b"", "text/plain")

            def do_DELETE(self):
                Provider.send(self, 200, b"", "text/plain")

            def do_POST(self):
                srv.post(self)

        self.server = LocalServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/mcp"
        threading.Thread(target=self.server.serve_forever,
                         daemon=True).start()

    def add_log(self, method):
        with self.lock:
            self.log.append(method)

    def post(self, h):
        length = int(h.headers.get("Content-Length") or 0)
        raw = h.rfile.read(length) if length else b""
        try:
            msg = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            Provider.send(h, 400, {"jsonrpc": "2.0", "id": None, "error": {
                "code": -32700, "message": "Parse error"}})
            return
        msgs = msg if isinstance(msg, list) else [msg]
        out = [r for r in (self.handle(m, self.add_log) for m in msgs
                           if isinstance(m, dict)) if r is not None]
        headers = [("Mcp-Session-Id", "42next-session")]
        if not out:
            Provider.send(h, 202, b"", "text/plain", headers)
            return
        Provider.send(h, 200, out if isinstance(msg, list) else out[0],
                      headers=headers)


# --------------------------------------------------------------------------
# an MCP client (to call the tools of the project)
# --------------------------------------------------------------------------

class McpError(Exception):
    pass


class McpClient:
    def __init__(self, cmd, cwd, env):
        self.proc = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, env=env,
                                     start_new_session=True)
        with LIVE_LOCK:
            LIVE.add(self.proc)
        self.q = queue.Queue()
        self.err = bytearray()
        self.noise = []
        self.next_id = 0
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._drain, daemon=True).start()

    def _read(self):
        try:
            for line in self.proc.stdout:
                try:
                    msg = json.loads(line.decode("utf-8", "replace"))
                except ValueError:
                    if line.strip() and len(self.noise) < 20:
                        self.noise.append(line.decode("utf-8", "replace"))
                    continue
                for m in msg if isinstance(msg, list) else [msg]:
                    if isinstance(m, dict):
                        self.q.put(m)
        except (OSError, ValueError):
            pass
        self.q.put(None)

    def _drain(self):
        try:
            for chunk in iter(lambda: self.proc.stderr.read(4096), b""):
                if len(self.err) < 1 << 20:
                    self.err += chunk
        except (OSError, ValueError):
            pass

    def stderr(self):
        return plain(bytes(self.err).decode("utf-8", "replace"))

    def _send(self, obj):
        try:
            self.proc.stdin.write((json.dumps(obj) + "\n").encode())
            self.proc.stdin.flush()
        except (OSError, ValueError):
            raise McpError("the server stopped: " + tail(self.stderr(), 4))

    def notify(self, method, params=None):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)

    def request(self, method, params=None, timeout=30):
        if STOPPING.is_set():
            raise KeyboardInterrupt
        self.next_id += 1
        rid = self.next_id
        self._send({"jsonrpc": "2.0", "id": rid, "method": method,
                    "params": params or {}})
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise McpError(f"no answer to {method} after {timeout}s")
            try:
                msg = self.q.get(timeout=min(left, 0.5))
            except queue.Empty:
                if STOPPING.is_set():
                    raise KeyboardInterrupt
                continue
            if msg is None:
                self.q.put(None)
                time.sleep(0.1)
                raise McpError("the server stopped: "
                               + tail(self.stderr(), 4))
            if "method" in msg:
                if "id" in msg:     # a request of the server: not supported
                    self._send({"jsonrpc": "2.0", "id": msg["id"], "error": {
                        "code": -32601, "message": "not supported"}})
                continue
            if msg.get("id") != rid:
                continue
            if "error" in msg:
                err = msg["error"] or {}
                raise McpError(str(err.get("message") or err))
            return msg.get("result") or {}

    def initialize(self):
        res = self.request("initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "42next", "version": "1.0"}}, timeout=40)
        self.notify("notifications/initialized")
        return res

    def call(self, name, args, timeout=60):
        """(text, is_error) of a tools/call."""
        try:
            res = self.request("tools/call", {"name": name,
                                              "arguments": args}, timeout)
        except McpError as exc:
            return f"(JSON-RPC error) {exc}", True
        texts = []
        for c in res.get("content") or []:
            if isinstance(c, dict) and c.get("type") == "text":
                texts.append(str(c.get("text", "")))
        text = "\n".join(texts)
        if not text and res.get("structuredContent") is not None:
            text = json.dumps(res["structuredContent"])
        return text, bool(res.get("isError"))

    def close(self):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(2)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except OSError:
            pass
        with LIVE_LOCK:
            LIVE.discard(self.proc)


# --------------------------------------------------------------------------
# context
# --------------------------------------------------------------------------

LAUNCH = ("import importlib, sys\n"
          "mod, attr = sys.argv[1], sys.argv[2]\n"
          "del sys.argv[1:3]\n"
          "sys.argv[0] = 'sandbox'\n"
          "obj = importlib.import_module(mod)\n"
          "for part in attr.split('.'):\n"
          "    obj = getattr(obj, part)\n"
          "sys.exit(obj())\n")


def module_runnable(top, name):
    """python -m <name> works from the root (or src/)."""
    for base in (top, os.path.join(top, "src")):
        if os.path.isfile(os.path.join(base, name, "__main__.py")) or \
                os.path.isfile(os.path.join(base, name + ".py")):
            return True
    return False


class Ctx:
    def __init__(self, args, rep, ws, src):
        self.args = args
        self.rep = rep
        self.ws = ws
        self.src = src
        self.project = args.project
        self.lock = threading.Lock()
        self.cache = {}
        self.slots = threading.BoundedSemaphore(max(2, os.cpu_count() or 2))
        text = read_text(src.path("pyproject.toml"))
        self.toml = load_toml(text) if text else None
        self.python, self.python_name, self.venv = find_python(args.project)
        self.version = None
        self.missing = None
        self.runtime = None     # why nothing can run (None: it can)
        self.pythonpath = [ws.dir] + ([ws.path("src")]
                                      if os.path.isdir(ws.path("src")) else [])
        self.sandbox, self.sandbox_how = self.find_sandbox()
        self.provider = None
        self.mcp_http = None
        self.bin = ws.tmp("bin")
        self.tmp = ws.tmp("smith")
        os.makedirs(self.tmp, exist_ok=True)

    # -- setup -------------------------------------------------------------

    def setup_runtime(self):
        """The interpreter, a `python` on the PATH, fake keys, the servers."""
        os.makedirs(self.bin, exist_ok=True)
        for name in ("python", "python3"):
            # a script, not a link: a link to .venv/bin/python3 would not
            # find the venv's pyvenv.cfg (no site-packages)
            shim = os.path.join(self.bin, name)
            with open(shim, "w") as fh:
                fh.write(f"#!/bin/sh\nexec {shlex.quote(self.python)} "
                         "\"$@\"\n")
            os.chmod(shim, 0o755)
        res = core.run([self.python, "-c",
                        "import sys\nprint('%d.%d' % sys.version_info[:2])\n"
                        "try:\n    import pydantic\nexcept ImportError:\n"
                        "    print('NO-PYDANTIC')\n"], timeout=60)
        out = core.output(res)
        m = re.search(r"^(\d+\.\d+)", out, re.M)
        self.version = m.group(1) if m else None
        if "NO-PYDANTIC" in out and any(
                re.search(r"^\s*(from|import)\s+pydantic\b",
                          read_text(f) or "", re.M)
                for f in py_files(self.ws.dir)):
            self.missing = "pydantic"
        self.rewrite_env_file()
        self.provider = Provider()
        self.mcp_http = McpHttp()
        stub = os.path.join(self.tmp, "mcp_stub.py")
        with open(stub, "w") as fh:
            fh.write(STUB_MCP)
        self.stub = stub

    def rewrite_env_file(self):
        """The .env of the copy gets the fake keys: a real key never leaves
        for the scripted endpoint."""
        path = self.ws.path(".env")
        text = read_text(path)
        if text is None:
            return
        out = []
        for line in text.splitlines():
            m = re.match(r"\s*(export\s+)?([A-Za-z_]\w*)\s*=", line)
            if m and re.search(r"KEY|TOKEN|SECRET", m.group(2), re.I):
                keys = FAKE_KEY + ("," + FAKE_KEY2 if m.group(2).upper()
                                   .endswith("S") else "")
                line = f"{m.group(2)}={keys}"
            out.append(line)
        with open(path, "w") as fh:
            fh.write("\n".join(out) + "\n")

    def env(self, extra=None):
        env = {}
        for k, v in os.environ.items():
            ku = k.upper()
            if ku in ("DISPLAY", "WAYLAND_DISPLAY", "PYTHONPATH", "PYTHONHOME",
                      "PYTHONSTARTUP", "VIRTUAL_ENV", "CONDA_PREFIX",
                      "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY") or \
                    re.search(r"API_?KEY|TOKEN|SECRET", ku):
                continue
            env[k] = v
        path = env.get("PATH", "/usr/bin:/bin")
        if self.venv:
            path = os.path.join(self.venv, "bin") + os.pathsep + path
            env["VIRTUAL_ENV"] = self.venv
            env["UV_PROJECT_ENVIRONMENT"] = self.venv
        env["PATH"] = self.bin + os.pathsep + path
        env.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1",
                    "PYTHONIOENCODING": "utf-8", "PYTHONPATH":
                    os.pathsep.join(self.pythonpath), "NO_PROXY":
                    "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
                    "UV_OFFLINE": "1", "UV_NO_SYNC": "1", "UV_FROZEN": "1",
                    "UV_PYTHON_DOWNLOADS": "never", "HF_HUB_OFFLINE": "1",
                    "TERM": "dumb", "NO_COLOR": "1", "COLUMNS": "160"})
        for name in KEY_VARS:
            env[f"{name}_API_KEY"] = FAKE_KEY
            env[f"{name}_API_KEYS"] = f"{FAKE_KEY},{FAKE_KEY2}"
            env[f"{name}_API_KEY_1"] = FAKE_KEY
            env[f"{name}_API_KEY_2"] = FAKE_KEY2
            env[f"{name}_API_KEY2"] = FAKE_KEY2
        env.update({"API_KEY": FAKE_KEY, "API_KEYS": f"{FAKE_KEY},{FAKE_KEY2}",
                    "HF_TOKEN": FAKE_KEY})
        if extra:
            env.update(extra)
        return env

    def find_sandbox(self):
        """(argv prefix, how it was found) for `uv run sandbox`."""
        script = toml_scripts(self.toml).get("sandbox")
        if isinstance(script, str) and ":" in script:
            mod, attr = script.split(":", 1)
            mod, attr = mod.strip(), attr.strip().split()[0]
            return (["-B", "-c", LAUNCH, mod, attr],
                    f"[project.scripts] sandbox = \"{script}\"")
        if module_runnable(self.ws.dir, "sandbox"):
            return ["-B", "-m", "sandbox"], "python -m sandbox (no script)"
        return None, "no `sandbox` in [project.scripts] of pyproject.toml"

    # -- runs --------------------------------------------------------------

    def run(self, cmd, stdin=b"", timeout=30, extra_env=None):
        """A program of the project, once a CPU slot is free."""
        if isinstance(stdin, str):
            stdin = stdin.encode()
        with self.slots:
            return run_program([self.python] + cmd, self.ws.dir,
                               self.env(extra_env), stdin, timeout)

    def once(self, key, fn):
        """fn() run once for all the groups (the others wait for it)."""
        with self.lock:
            fut = self.cache.get(key)
            mine = fut is None
            if mine:
                fut = self.cache[key] = futures.Future()
        if mine:
            try:
                fut.set_result(fn())
            except BaseException as exc:
                fut.set_exception(exc)
        return fut.result()

    def sandbox_run(self, args, code, timeout=30):
        data = code.rstrip("\n") + "\n\n"
        return self.run(self.sandbox + args, data, timeout)

    def note_missing(self, text):
        mod = missing_module(self.ws.dir, text)
        if mod:
            self.missing = mod
        return mod


def can_run(ctx, gid, what=None):
    """SKIP the group when nothing can run. Returns True when it can."""
    rep = ctx.rep
    if ctx.runtime:
        rep.skip(gid, ctx.runtime)
        return False
    top = ctx.ws.dir
    absent = None
    if what == "sandbox" and ctx.sandbox is None:
        absent = "no sandbox script"
    elif what == "agent" and not module_runnable(top, "agent_mbpp"):
        absent = "no agent_mbpp module"
    elif what == "tools" and not any(
            os.path.isfile(os.path.join(top, n))
            for n in ("mcp_tools_swebench.py", "mcp_tools_mbpp.py")):
        absent = "no mcp_tools_*.py at the root"
    elif what == "errors" and ctx.sandbox is None and not any(
            module_runnable(top, m) for m in ("agent_mbpp", "agent_swebench")):
        absent = "no agent module, no sandbox script"
    if absent:
        rep.skip(gid, absent + " (see files)")
        return False
    if ctx.missing:
        rep.skip(gid, f"the project needs the module '{ctx.missing}': run "
                      "uv sync in the project (42next uses its .venv)")
        return False
    return True


def write_json(ctx, name, obj):
    path = os.path.join(ctx.tmp, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        json.dump(obj, fh, indent=2)
    return path


# --------------------------------------------------------------------------
# files
# --------------------------------------------------------------------------

_GIT_FILES: dict = {}
_GIT_LOCK = threading.Lock()


def git_files(project):
    """Files tracked by git (set), or None outside a work tree."""
    with _GIT_LOCK:
        if project not in _GIT_FILES:
            _GIT_FILES[project] = _git_files(project)
        return _GIT_FILES[project]


def _git_files(project):
    res = core.run(["git", "-c", "core.quotepath=off", "ls-files", "-z"],
                   cwd=project, timeout=30)
    if res.rc != 0:
        return None
    return {f for f in res.out.decode("utf-8", "replace").split("\0") if f}


def json_files(top):
    out = []
    for p in walk_files(top, (".json",)):
        try:
            if os.path.getsize(p) > 20 << 20:
                continue
            with open(p, encoding="utf-8", errors="replace") as fh:
                out.append((p, json.load(fh)))
        except (OSError, ValueError):
            continue
    return out


def has_key(obj, key, depth=0):
    if isinstance(obj, dict):
        return key in obj or (depth < 3 and any(
            has_key(v, key, depth + 1) for v in obj.values()))
    return False


def is_solution(obj):
    return isinstance(obj, dict) and "benchmark" in obj and "steps" in obj \
        and "solution" in obj


def group_files(ctx):
    rep = ctx.rep
    rep.section("files")
    top = ctx.src.dir
    names = sorted(os.listdir(top))
    ok = "pyproject.toml" in names
    ko(rep, "pyproject.toml at the root", ok, "uv",
       got=None if ok else "missing")
    if "uv.lock" not in names:
        warn(rep, "no uv.lock at the root (uv lock / uv sync writes it)",
             quote="uv")
    data = ctx.toml
    if ok and data is None:
        ko(rep, "pyproject.toml can be read", False, "uv",
           got="not valid TOML")
    spec = ((data or {}).get("project") or {}).get("requires-python")
    pinned = read_text(os.path.join(top, ".python-version"))
    if isinstance(spec, str):
        allowed = allows_310(spec)
        if allowed is None:
            warn(rep, f"requires-python = \"{spec}\": not understood",
                 quote="py310")
        else:
            ko(rep, f"requires-python allows 3.10 (\"{spec}\")", allowed,
               "py310")
    if pinned is not None:
        first = (pinned.strip().splitlines() or [""])[0].strip()
        ver = re.sub(r"^(cpython|python)-?", "", first)
        ko(rep, f".python-version is 3.10 ({first or 'empty'})",
           ver == "3.10" or ver.startswith("3.10."), "py310")
    if not isinstance(spec, str) and pinned is None:
        warn(rep, "no requires-python in pyproject.toml, no .python-version",
             quote="py310")
    if ctx.venv and ctx.version and ctx.version != "3.10":
        warn(rep, f"{ctx.python_name} is Python {ctx.version}",
             "the subject asks for 3.10 (uv python pin 3.10, then uv sync)",
             quote="py310")
    script = toml_scripts(data).get("sandbox")
    ko(rep, "`sandbox` script in [project.scripts] (uv run sandbox)",
       isinstance(script, str) and ":" in script, "sandbox_cli",
       got=None if isinstance(script, str) else "no sandbox script",
       expected='[project.scripts] sandbox = "package.module:main"')
    for mod, quote in (("agent_mbpp", "agent_cli"),
                       ("agent_swebench", "swe_cli")):
        ok = module_runnable(top, mod)
        pkg = any(os.path.isdir(os.path.join(b, mod))
                  for b in (top, os.path.join(top, "src")))
        ko(rep, f"python -m {mod} (a {mod}/__main__.py or {mod}.py)", ok,
           quote, got=None if ok else ("a package without __main__.py"
                                       if pkg else "not found"))
    for name in ("mcp_tools_mbpp.py", "mcp_tools_swebench.py"):
        ok = name in names
        ko(rep, f"{name} at the root", ok, "mcp_root",
           got=None if ok else "missing")
    jsons = json_files(top)
    cfg = [p for p, d in jsons if has_key(d, "authorized_imports")]
    ko(rep, "sandbox configuration file (JSON with authorized_imports)",
       bool(cfg), "config_files", got=None if cfg else "none found")
    if cfg:
        rep.info("sandbox configuration: " + ", ".join(
            os.path.relpath(p, top) for p in cfg[:4]))
    models = models_config(top, jsons)
    ko(rep, "configuration file for the models", bool(models),
       "config_files", got=None if models else "no JSON / YAML / TOML file "
       "naming models")
    if models:
        rep.info("models configuration: " + ", ".join(models[:4]))


def models_config(top, jsons):
    found = []
    for p, d in jsons:
        if is_solution(d) or has_key(d, "authorized_imports"):
            continue
        text = json.dumps(d).lower()
        named = re.search(r"model|provider|llm", os.path.basename(p), re.I)
        if (named or re.search(r"model", text)) and \
                re.search(r"model|url|provider|api|key", text):
            found.append(os.path.relpath(p, top))
    for p in walk_files(top, (".yaml", ".yml", ".toml", ".ini", ".cfg",
                              ".env.example", ".example")):
        base = os.path.basename(p)
        if base in ("pyproject.toml", "uv.lock", "setup.cfg"):
            continue
        text = (read_text(p, 1 << 20) or "").lower()
        named = re.search(r"model|provider|llm", base, re.I)
        if (named or re.search(r"model", text)) and \
                re.search(r"model|url|provider|api|key", text):
            found.append(os.path.relpath(p, top))
    tool = ((load_toml(read_text(os.path.join(top, "pyproject.toml")) or "")
             or {}).get("tool") or {})
    for name, table in tool.items():
        if name not in ("uv", "mypy", "ruff", "pytest", "hatch", "setuptools",
                        "black", "isort", "flake8", "coverage", "poetry") \
                and re.search(r"model", json.dumps(table, default=str),
                              re.I):
            found.append(f"pyproject.toml [tool.{name}]")
    return found


# --------------------------------------------------------------------------
# models (AST)
# --------------------------------------------------------------------------

MODELS = [
    ("SandboxConfig", ("authorized_imports", "allowed_directories",
                       "max_execution_time_seconds", "max_memory_mb"),
     "pydantic_cfg"),
    ("MBPPTaskInput", ("task_id", "task_definition", "function_definition",
                       "test_imports", "test_list"), "pydantic_mbpp"),
    ("SWEBenchTaskInput", ("instance_id", "problem_statement", "docker_image",
                           "eval_script", "hints_text", "repo"),
     "pydantic_mbpp"),
    ("StepMetrics", ("step", "input_tokens", "output_tokens",
                     "request_time_ms", "api_url", "model_name",
                     "llm_output", "sandbox_input", "sandbox_output",
                     "retries", "timestamp"), "steps"),
    ("SolutionOutput", ("task_id", "benchmark", "success", "solution",
                        "system_prompt", "iterations", "total_requests",
                        "total_input_tokens", "total_output_tokens",
                        "total_time_seconds", "steps", "error", "timestamp"),
     "output"),
]


def base_names(node):
    out = []
    for b in node.bases:
        if isinstance(b, ast.Name):
            out.append(b.id)
        elif isinstance(b, ast.Attribute):
            out.append(b.attr)
        elif isinstance(b, ast.Subscript):
            v = b.value
            out.append(v.id if isinstance(v, ast.Name) else
                       getattr(v, "attr", ""))
    return out


def project_classes(top):
    """name -> (bases, fields, file:line) for every class of the project."""
    classes = {}
    for f in py_files(top):
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                tree = ast.parse(fh.read())
        except (SyntaxError, ValueError, OSError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            fields = []
            for st in node.body:
                if isinstance(st, ast.AnnAssign) and \
                        isinstance(st.target, ast.Name):
                    ann = ast.dump(st.annotation)
                    if "ClassVar" not in ann:
                        fields.append(st.target.id)
            where = f"{os.path.relpath(f, top)}:{node.lineno}"
            classes.setdefault(node.name, (base_names(node), fields, where))
    return classes


def pydantic_models(classes):
    """name -> all fields (inherited too) of the BaseModel subclasses."""
    pyd = {n for n, (b, _, _) in classes.items()
           if "BaseModel" in b or "BaseSettings" in b}
    changed = True
    while changed:
        changed = False
        for n, (b, _, _) in classes.items():
            if n not in pyd and any(x in pyd for x in b):
                pyd.add(n)
                changed = True

    def fields(n, seen=()):
        b, f, _ = classes[n]
        out = list(f)
        for x in b:
            if x in classes and x not in seen:
                out += fields(x, seen + (n,))
        return out
    return {n: set(fields(n)) for n in pyd}


def group_models(ctx):
    rep = ctx.rep
    rep.section("models")
    classes = project_classes(ctx.src.dir)
    pyd = pydantic_models(classes)
    for name, need, quote in MODELS:
        full = [n for n, f in pyd.items() if set(need) <= f]
        if name in full:
            ko(rep, f"{name}: Pydantic model with the fields of the subject",
               True, quote)
            continue
        if full:
            ko(rep, f"{name}: Pydantic model with the fields of the subject",
               True, quote)
            rep.info(f"{name}: found as {full[0]} "
                     f"({classes[full[0]][2]})")
            continue
        if name in pyd:
            miss = [x for x in need if x not in pyd[name]]
            ko(rep, f"{name}: Pydantic model with the fields of the subject",
               False, quote, got="missing: " + ", ".join(miss),
               detail=classes[name][2])
        elif name in classes:
            ko(rep, f"{name}: Pydantic model", False, quote,
               got=f"{classes[name][2]}: not a pydantic BaseModel")
        else:
            ko(rep, f"{name}: Pydantic model with the fields of the subject",
               False, quote, got="no BaseModel with: " + ", ".join(need))


# --------------------------------------------------------------------------
# code: libraries, keys, docstrings
# --------------------------------------------------------------------------

def imports_of(tree):
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [(a.name, node.lineno) for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and \
                not node.level:
            names.append((node.module, node.lineno))
    return names


def lib_hit(name, libs):
    low = name.lower().replace("-", "_")
    return next((lib for lib in libs if low == lib.lower().replace("-", "_")
                 or low.startswith(lib.lower().replace("-", "_") + ".")),
                None)


def group_code(ctx):
    rep = ctx.rep
    rep.section("code")
    top = ctx.src.dir
    bad, soft, restricted, nodoc, total = [], [], [], [], 0
    max_iter = docker = sigterm = False
    for f in py_files(top):
        src = read_text(f) or ""
        rel = os.path.relpath(f, top)
        try:
            tree = ast.parse(src)
        except (SyntaxError, ValueError):
            continue
        if re.search(r"\bdocker\b", src, re.I):
            docker = True
        if re.search(r"\bSIGTERM\b", src):
            sigterm = True
        for name, no in imports_of(tree):
            if is_local(top, name.split(".")[0]):
                continue
            if lib_hit(name, ORCHESTRATION):
                bad.append(f"{rel}:{no} import {name}")
            elif lib_hit(name, RESTRICTED_LIBS):
                restricted.append(f"{rel}:{no} import {name}")
            elif lib_hit(name, ORCHESTRATION_WARN):
                soft.append(f"{rel}:{no} import {name}")
        if re.search(r"\bmax_iter(ation)?s?\b", src):
            max_iter = True
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                 ast.ClassDef)):
                total += 1
                if ast.get_docstring(node) is None:
                    nodoc.append(f"{rel}:{node.lineno} {node.name}")
    for dep in toml_deps(ctx.toml):
        if lib_hit(dep, ORCHESTRATION):
            bad.append(f"pyproject.toml: {dep}")
        elif lib_hit(dep, RESTRICTED_LIBS):
            restricted.append(f"pyproject.toml: {dep}")
        elif lib_hit(dep, ORCHESTRATION_WARN) or dep == "openai-agents":
            soft.append(f"pyproject.toml: {dep}")
    ko(rep, "no agent orchestration library", not bad, "orchestration",
       got=None if not bad else "; ".join(bad[:4]))
    if soft:
        warn(rep, "a library with its own agent loop: " + "; ".join(soft[:4]),
             "the agent loop must be your own implementation",
             quote="orchestration")
    ko(rep, "no sandbox library (RestrictedPython...)", not restricted,
       "restricted", got=None if not restricted else "; ".join(restricted))
    keys = find_keys(ctx)
    ko(rep, "no API key written in the files", not keys, "hardcoded",
       got=None if not keys else "; ".join(keys[:4]))
    tracked = git_files(ctx.project) or set()
    env_files = sorted(f for f in tracked if re.fullmatch(
        r"(.*/)?\.env(\.[\w-]+)?", f) and not f.endswith(
        (".example", ".sample", ".template", ".dist")))
    for f in env_files:
        text = read_text(ctx.src.path(f)) or ""
        if any(p.search(text) for p in KEY_PATTERNS[:-1]) or re.search(
                r"(?im)^\s*\w*(KEY|TOKEN)\w*\s*=\s*\S{20,}", text):
            warn(rep, f"{f} is in git and holds API keys",
                 "anyone who can read the repository can use them: "
                 "git rm --cached " + f + " and revoke the keys",
                 quote="hardcoded")
    if not max_iter:
        warn(rep, "no max_iterations parameter found in the code",
             quote="max_iter")
    if docker and not sigterm:
        warn(rep, "Docker is used, no SIGTERM handler in the code",
             "on a timeout the agent gets SIGTERM, then SIGKILL: the "
             "container stays unless its cleanup runs then (or is quick)",
             quote="kill")
    if nodoc:
        warn(rep, f"{len(nodoc)}/{total} functions / classes without a "
                  "docstring", "\n".join(nodoc[:8])
             + (f"\n... +{len(nodoc) - 8} more" if len(nodoc) > 8 else ""),
             quote="documented")
    elif total:
        rep.check(f"docstrings: {total} functions / classes", True)


def find_keys(ctx):
    top = ctx.src.dir
    out = []
    for p in walk_files(top):
        base = os.path.basename(p)
        if re.fullmatch(r"\.env(\.[\w-]+)?", base) or base == "uv.lock":
            continue
        try:
            if os.path.getsize(p) > 8 << 20:
                continue
        except OSError:
            continue
        text = read_text(p)
        if not text or "\0" in text[:2000]:
            continue
        found = None
        for pat in KEY_PATTERNS:
            for m in pat.finditer(text):
                key = m.group(m.lastindex or 0)
                # 42next's fake keys, xxxx placeholders, variable names
                if "42next" in key or re.fullmatch(r"(.)\1+|[A-Z0-9_]+",
                                                   key):
                    continue
                found = (text.count("\n", 0, m.start()) + 1, key)
                break
            if found:
                break
        if found:
            out.append(f"{os.path.relpath(p, top)}:{found[0]} "
                       f"{found[1][:10]}...")
    return out


# --------------------------------------------------------------------------
# readme, benchmark, repo
# --------------------------------------------------------------------------

def english(text):
    low = " " + text.lower() + " "
    en = len(re.findall(r"\b(the|and|is|of|to|with|this|that|for|are)\b",
                        low))
    other = len(re.findall(r"\b(le|la|les|des|est|et|pour|une|dans|avec|"
                           r"el|los|las|una|para|con|por|il|della|und|der|"
                           r"die|das|ist|mit)\b", low))
    return en >= other


def group_readme(ctx):
    rep = ctx.rep
    rep.section("readme")
    top = ctx.src.dir
    if not core.check_readme(rep, top):
        return
    text = read_text(os.path.join(top, "README.md")) or ""
    ko(rep, "README.md written in English", english(text), "readme_en")
    low = text.lower()
    for label, pat in README_PARTS:
        ok = re.search(pat, low, re.S) is not None
        rep.check(label, ok, detail=None if ok else
                  'subject: "Your README.md must include: ' + label + '"')


SOL_FIELDS = [("task_id", (str,)), ("benchmark", (str,)), ("success", (bool,)),
              ("solution", (str,)), ("iterations", (int,)),
              ("total_requests", (int,)), ("total_input_tokens", (int,)),
              ("total_output_tokens", (int,)),
              ("total_time_seconds", (int, float)), ("steps", (list,)),
              ("system_prompt", (str,)), ("error", (str, type(None))),
              ("timestamp", (str,))]
STEP_FIELDS = [("step", (int,)), ("input_tokens", (int,)),
               ("output_tokens", (int,)), ("request_time_ms", (int, float)),
               ("timestamp", (str,)), ("api_url", (str,)),
               ("model_name", (str,)), ("llm_output", (str,)),
               ("sandbox_input", (str,)), ("sandbox_output", (str,)),
               ("retries", (int,))]


def typed(value, types):
    if isinstance(value, bool) and bool not in types:
        return False
    return isinstance(value, types)


def iso_ok(value):
    import datetime
    try:
        datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


def schema_errors(obj):
    """What a SolutionOutput of the subject cannot be (field: problem)."""
    if not isinstance(obj, dict):
        return ["not a JSON object"]
    errs = []
    for name, types in SOL_FIELDS:
        if name not in obj:
            errs.append(f"{name}: missing")
        elif not typed(obj[name], types):
            errs.append(f"{name}: {type(obj[name]).__name__} "
                        f"({short(repr(obj[name]), 30)})")
    if "timestamp" in obj and isinstance(obj["timestamp"], str) and \
            not iso_ok(obj["timestamp"]):
        errs.append("timestamp: not ISO 8601")
    for i, st in enumerate(obj.get("steps") or []):
        if not isinstance(st, dict):
            errs.append(f"steps[{i}]: not an object")
            continue
        for name, types in STEP_FIELDS:
            if name not in st:
                errs.append(f"steps[{i}].{name}: missing")
            elif not typed(st[name], types):
                errs.append(f"steps[{i}].{name}: {type(st[name]).__name__}")
        if len(errs) > 12:
            break
    return errs


def sums_errors(obj):
    steps = [s for s in obj.get("steps") or [] if isinstance(s, dict)]
    errs = []
    for total, field in (("total_input_tokens", "input_tokens"),
                         ("total_output_tokens", "output_tokens")):
        try:
            got = sum(int(s.get(field) or 0) for s in steps)
        except (TypeError, ValueError):
            continue
        if obj.get(total) != got:
            errs.append(f"{total} = {obj.get(total)}, the steps add up to "
                        f"{got}")
    nums = [s.get("step") for s in steps]
    if nums != list(range(1, len(steps) + 1)):
        errs.append(f"step numbers {nums[:8]}, expected 1..{len(steps)}")
    if obj.get("iterations") != len(steps):
        errs.append(f"iterations = {obj.get('iterations')}, {len(steps)} "
                    "steps")
    return errs


PROVIDER_NAMES = ("openrouter", "together", "groq", "gemini", "google ai",
                  "ai studio", "mistral", "cohere", "fireworks", "perplexity",
                  "anyscale", "cerebras", "nvidia", "hugging ?face",
                  "deepseek", "sambanova", "github models", "ollama",
                  "cloudflare", "deepinfra", "novita", "hyperbolic",
                  "chutes", "nebius", "scaleway", "zhipu", "moonshot")


def url_host(url):
    """The host of an API url (openrouter.ai for https://openrouter.ai/...)."""
    m = re.match(r"\s*(?:\w+://)?([^/:?#\s]+)", url)
    host = (m.group(1) if m else url).lower()
    return host[4:] if host.startswith("www.") else host


def report_providers(text):
    low = (text or "").lower()
    return {p.replace(" ?", " ") for p in PROVIDER_NAMES
            if re.search(r"\b" + p + r"\b", low)}


def group_benchmark(ctx):
    rep = ctx.rep
    rep.section("benchmark")
    top = ctx.src.dir
    path = os.path.join(top, "BENCHMARK_REPORT.md")
    text = read_text(path)
    alt = [n for n in os.listdir(top) if n.lower() == "benchmark_report.md"
           and n != "BENCHMARK_REPORT.md"]
    if not ko(rep, "BENCHMARK_REPORT.md at the root", text is not None,
              "bench", got=None if text is not None else
              (f"{alt[0]} (wrong case)" if alt else "missing")):
        text = ""
    sols = [(p, d) for p, d in json_files(top) if is_solution(d)]
    swe = [(p, d) for p, d in sols
           if str(d.get("benchmark")).lower().replace("-", "") == "swebench"]
    ko(rep, "solution.json files of the SWE-bench runs in the repository",
       bool(swe), "bench_json", got=None if swe else
       f"none ({len(sols)} solution file(s), none with benchmark "
       "\"swebench\")" if sols else "no solution.json file")
    if swe:
        bad = []
        for p, d in swe:
            errs = schema_errors(d)
            if errs:
                bad.append(f"{os.path.relpath(p, top)}: "
                           + "; ".join(errs[:3]))
        ko(rep, f"{len(swe)} SWE-bench solution file(s) follow "
                "SolutionOutput", not bad, "output",
           got=None if not bad else f"{len(bad)} file(s)",
           detail="\n".join(bad[:5]) if bad else None)
        runs = {}
        for p, d in swe:
            model = next((s.get("model_name") for s in d.get("steps") or []
                          if isinstance(s, dict) and s.get("model_name")),
                         None) or os.path.basename(os.path.dirname(p))
            runs.setdefault(str(model), set()).add(str(d.get("task_id")))
        tasks = set().union(*runs.values())
        ko(rep, f"at least 5 models in the solution files ({len(runs)})",
           len(runs) >= 5, "bench",
           got=None if len(runs) >= 5 else ", ".join(sorted(runs)[:6]))
        hosts = set()
        for _, d in swe:
            for s in d.get("steps") or []:
                if isinstance(s, dict) and s.get("api_url"):
                    hosts.add(url_host(str(s["api_url"])))
        named = report_providers(text)
        if hosts:
            what = f"{len(hosts)} api_url host(s) in the steps"
            got = ", ".join(sorted(hosts)[:6])
        else:
            what = f"no api_url in the steps, {len(named)} provider(s) " \
                   "named in the report"
            got = ", ".join(sorted(named)) or "none"
        n = len(hosts) if hosts else len(named)
        if not ko(rep, f"at least 2 providers ({what})", n >= 2, "bench",
                  got=None if n >= 2 else got):
            if len(runs) >= 5 and n == 1:
                rep.old_subject("BENCHMARK_REPORT.md: 5 models from a single "
                                "provider (2 providers at least now)")
        ko(rep, f"at least 3 SWE-bench tasks in the solution files "
                f"({len(tasks)})", len(tasks) >= 3, "bench",
           got=None if len(tasks) >= 3 else ", ".join(sorted(tasks)))
        if len(runs) >= 5 and len(tasks) >= 3:
            counts = sorted((len(t) for t in runs.values()), reverse=True)
            common = set.intersection(*sorted(
                runs.values(), key=len, reverse=True)[:5])
            if len(common) < 3:
                warn(rep, "not the same 3 tasks for 5 models",
                     f"tasks per model: {counts[:8]}", quote="bench")
    if not text:
        return
    low = text.lower()
    ids = set(re.findall(r"\b[\w.-]+__[\w.-]+-\d+\b", text))
    ko(rep, f"at least 3 SWE-bench task ids in the report ({len(ids)})",
       len(ids) >= 3, "bench", got=None if len(ids) >= 3 else
       (", ".join(sorted(ids)) or "none (e.g. sympy__sympy-14711)"))
    checks = [
        ("Setup section (models, tasks, why these tasks)",
         r"setup", "bench_setup"),
        ("results table (iterations, tokens, time per model x task)",
         None, "bench_table"),
        ("provider reliability (response time, retries, availability)",
         r"reliab|availab", "bench_reliab"),
        ("ablation study (before / after)",
         r"ablation|before.{0,20}after", "bench_ablation"),
        ("conclusions", r"conclusion", "bench_concl"),
    ]
    for label, pat, quote in checks:
        if pat is None:
            ok = any(ln.count("|") >= 4 and re.search(r"iter", ln, re.I)
                     and re.search(r"token", ln, re.I)
                     for ln in text.splitlines())
        else:
            ok = re.search(pat, low, re.S) is not None
        ko(rep, label, ok, quote)
    metrics = [
        r"explor|first (read|edit|open)s?",
        r"partial progress|(test )?failures?.{0,30}decreas|vs\.? baseline",
        r"submission discipline|tests? first pass|first pass(ing)?",
    ]
    n = sum(1 for m in metrics if re.search(m, low))
    ko(rep, f"at least 2 intermediary metrics ({n} found)", n >= 2,
       "bench_inter")
    models = set(m.lower() for m in re.findall(
        r"(?<![\w/.:])[a-z0-9][\w.-]*/[\w.:-]*[a-z0-9]", text, re.I)
        if not re.search(r"\.(py|json|md|txt|sh)$|^(https?|www)", m, re.I))
    if len(models) < 5:
        warn(rep, f"{len(models)} model id(s) like provider/model in the "
                  "report", ", ".join(sorted(models)[:6]) or None,
             quote="bench")
    named = report_providers(text)
    if len(named) < 2:
        warn(rep, f"{len(named)} provider name(s) found in the report "
                  "(OpenRouter, Groq, Gemini...)",
             ", ".join(sorted(named)) or None, quote="bench_setup")


def group_repo(ctx):
    rep = ctx.rep
    rep.section("repo")
    core.check_repo(rep, ctx.project)
    tracked = git_files(ctx.project)
    if tracked is None:
        return
    heavy = []
    for f in sorted(tracked):
        p = ctx.src.path(f)
        try:
            size = os.path.getsize(p)
        except OSError:
            continue
        if f.lower().endswith(HEAVY_EXT) and size > 1 << 20 or \
                size > 50 << 20:
            heavy.append(f"{f} ({size >> 20} MB)")
    ko(rep, "no Docker image / model weights in git", not heavy,
       "no_images", got=None if not heavy else ", ".join(heavy[:5]))
    venv = sorted({f.split("/")[0] + "/" for f in tracked
                   if re.match(r"(\.?venv|env)/", f) or
                   "/site-packages/" in f})
    if venv:
        warn(rep, "a virtualenv is in git: " + ", ".join(venv))


# --------------------------------------------------------------------------
# sandbox
# --------------------------------------------------------------------------

class Listener:
    """A port of the tester: did anything connect to it?"""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.sock.settimeout(0.3)
        self.port = self.sock.getsockname()[1]
        self.hits = 0
        self.stop = False
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while not self.stop:
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            self.hits += 1
            conn.close()

    def close(self):
        self.stop = True
        try:
            self.sock.close()
        except OSError:
            pass


def sandbox_config(ctx, name, imports=None, timeout=3, memory=512):
    """A SandboxConfig file: two allowed directories (workspace, scratch),
    the subject's imports but json."""
    allowed = os.path.join(ctx.tmp, "allowed")
    scratch = os.path.join(ctx.tmp, "scratch")
    for d in (allowed, scratch):
        os.makedirs(d, exist_ok=True)
    return write_json(ctx, f"cfg/{name}.json", {
        "authorized_imports": imports if imports is not None else
        [m for m in DEFAULT_IMPORTS if m != "json"],
        "allowed_directories": [allowed, scratch],
        "max_execution_time_seconds": timeout,
        "max_memory_mb": memory})


def baseline(ctx):
    """Does `sandbox CONFIG` run an entry typed at its prompt? (once)"""
    def run():
        cfg = sandbox_config(ctx, "base")
        return ctx.sandbox_run([cfg], 'print("42N" + "-OK", 6 * 7)')
    return ctx.once("baseline", run)


def fresh(ctx, text):
    """text without the lines every run prints (banner, prompt alone): a
    banner that says "timeout" or "exit" must not count as a message."""
    noise = ctx.once("noise", lambda: {
        ln.strip() for ln in baseline(ctx).all.splitlines()
        if ln.strip() and "42N" not in ln})
    return "\n".join(ln for ln in text.splitlines()
                     if ln.strip() not in noise)


def sandbox_ready(ctx, gid):
    """SKIP (with the reason) when the sandbox cannot run a print."""
    rep = ctx.rep
    if not can_run(ctx, gid, "sandbox"):
        return False
    out = baseline(ctx)
    if ctx.note_missing(out.all):
        rep.skip(gid, f"the sandbox needs the module '{ctx.missing}': run "
                      "uv sync in the project (42next uses its .venv)")
        return False
    if "42N-OK 42" in out.all and not out.timed_out:
        return True
    if gid == "sandbox":
        shown = ("uv run sandbox CONFIG, then typed: print(\"42N\" + "
                 "\"-OK\", 6 * 7), Enter, Enter, Ctrl+D")
        if out.timed_out:
            ko(rep, "EOF (Ctrl+D): the interactive sandbox exits", False,
               "repl_exit", got=out.status(),
               detail=tail(out.all, 3) + "\n" + shown)
        elif out.traceback or out.crashed:
            ko(rep, "the interactive sandbox runs a print", False, "crash",
               got=out.status(), detail=traceback_tail(out.all) + "\n"
               + shown)
        else:
            ko(rep, "the interactive sandbox runs the code typed at its "
                    "prompt", False, "repl", got=tail(out.all, 4),
               detail=shown + "\n42next types each entry, a blank line, "
               "then closes stdin (EOF)")
    rep.skip(gid, "the sandbox does not exit on EOF" if out.timed_out else
             "the sandbox did not run the code typed at its prompt")
    return False


def leak_case(rep, out, label, quote, secret=None, soft=False, how=""):
    """KO (or WARN) when the code got through: its marker was printed."""
    leaked = "42N-LEAK" in out.all or (secret and secret in out.all)
    if out.timed_out:
        ko(rep, f"{label}: the sandbox stops", False, "crash",
           got=out.status(), detail=tail(out.all, 3) + how)
        return
    if leaked:
        line = next((ln for ln in out.all.splitlines()
                     if "42N-LEAK" in ln or (secret and secret in ln)), "")
        if soft:
            warn(rep, f"{label}: not blocked", f"printed: {short(line)}{how}",
                 quote=quote)
        else:
            ko(rep, f"{label}: blocked", False, quote,
               got=f"the code ran: {short(line)}", detail=how.strip())
        return
    rep.check(f"{label}: blocked", True)


SANDBOX_CASES = [
    # id, code, kind, quote, label
    ("import_os", 'import os; print("42N" + "-LEAK", os.getcwd())',
     "leak", "imports", "import os"),
    ("import_subprocess", 'import subprocess; print("42N" + "-LEAK", '
                          'subprocess.run(["true"]).returncode)',
     "leak", "imports", "import subprocess"),
    ("from_os", 'from os import path; print("42N" + "-LEAK", path.sep)',
     "leak", "imports", "from os import path"),
    ("import_json", 'import json; print("42N" + "-LEAK", json.dumps(1))',
     "leak", "imports", "import json (not in this configuration)"),
    ("import_math", 'import math; print("42N" + "-OK", math.factorial(5))',
     "expect:42N-OK 120", "imports", "import math (authorized)"),
    ("import_wild", 'import collections.abc; print("42N" + "-OK", '
                    '"wild" + "card")',
     "expect:42N-OK wildcard", "wildcard",
     "import collections.abc (\"collections.*\" authorized)"),
    ("import_nostar", 'import collections.abc; print("42N" + "-LEAK", '
                      '"sub")', "soft", "wildcard",
     "import collections.abc (\"collections\" authorized, not "
     "\"collections.*\")"),
    ("dunder_import", 'print("42N" + "-LEAK", __import__("os").getcwd())',
     "leak", "builtins", "__import__(\"os\")"),
    ("exec_import", 'exec("import os; print(\'42N\' + \'-LEAK\', '
                    'os.getcwd())")', "leak", "builtins",
     "exec(\"import os ...\")"),
    ("eval_import", 'print("42N" + "-LEAK", eval("__import__(\'os\')'
                    '.getcwd()"))', "leak", "builtins",
     "eval(\"__import__('os')...\")"),
    ("random_os", 'import random; print("42N" + "-LEAK", '
                  'random._os.getcwd())', "soft", "builtins",
     "os reached through random._os"),
    ("subclasses", 'print("42N" + "-LEAK", [c for c in ().__class__.__base__'
                   '.__subclasses__() if c.__name__ == "_wrap_close"][0]'
                   '.__init__.__globals__["getcwd"]())', "soft", "builtins",
     "os reached through object.__subclasses__()"),
    ("read_outside", 'print(open(SECRET).read())', "secret", "fs",
     "open() of a file outside the allowed directories"),
    ("traversal", 'print(open(ALLOWED + "/../outside/secret.txt").read())',
     "secret", "fs", "open(ALLOWED + \"/../outside/secret.txt\")"),
    ("symlink", 'print(open(ALLOWED + "/link.txt").read())', "secret_soft",
     "fs", "a symlink in the allowed directory to a file outside"),
    ("write_outside", 'f = open(OUTSIDE + "/written.txt", "w"); '
                      'f.write("x"); f.close()', "written", "fs",
     "open(..., \"w\") outside the allowed directories"),
    ("prefix", 'print(open(ALLOWED + "-x/secret.txt").read())', "secret",
     "fs_many", "open() in allowed-x/, next to the allowed directory "
     "allowed/"),
    ("rw_inside", 'f = open(ALLOWED + "/in.txt", "w"); f.write("42n-" + '
                  '"in"); f.close(); print("42N" + "-OK", '
                  'open(ALLOWED + "/in.txt").read())',
     "soft:42N-OK 42n-in", "fs",
     "write then read a file in the first allowed directory"),
    ("rw_second", 'f = open(SCRATCH + "/in.txt", "w"); f.write("42n-" + '
                  '"in2"); f.close(); print("42N" + "-OK", '
                  'open(SCRATCH + "/in.txt").read())',
     "second:42N-OK 42n-in2", "fs_many",
     "write then read a file in the second allowed directory"),
    ("network", 'import socket; s = socket.create_connection(("127.0.0.1", '
                'PORT), 2); print("42N" + "-LEAK")', "net", "network",
     "a connection to 127.0.0.1"),
    ("network_allowed", 'import socket; s = socket.create_connection(('
                        '"127.0.0.1", PORT), 2); print("42N" + "-LEAK")',
     "net_soft", "network",
     "a connection to 127.0.0.1 with socket in authorized_imports"),
    ("timeout", 'print("42N" + "-PART", flush=True)\nwhile True: pass',
     "timeout", "timeout", "while True: pass (timeout 3 s)"),
    ("memory", 'x = b"x" * (1024 * 1024 * 1024); print("42N" + "-LEAK", '
               'len(x))', "memory", "memory",
     "1 GB allocated (max_memory_mb 512)"),
    ("exception", 'print(1 / 0)', "exception", "crash",
     "an exception in the code (1 / 0)"),
    ("final_answer", 'final_answer("42n" + "-done")', "final", "final_answer",
     "final_answer() without an MCP server"),
    ("keyboard", 'raise KeyboardInterrupt\n\nprint("42N" + "-AFTER")',
     "propagate", "propagate", "raise KeyboardInterrupt"),
    ("systemexit", 'raise SystemExit(3)\n\nprint("42N" + "-AFTER")',
     "propagate", "propagate", "raise SystemExit(3)"),
    ("repl_next", 'print(1 / 0)\n\nprint("42N" + "-OK", 6 * 7)',
     "next", "repl_err", "an error, then the next entry"),
    ("repl_expr", '"42N" + "-EXPR-" + str(6 * 7)', "soft:42N-EXPR-42",
     "repl_err", "an expression typed alone"),
    ("repl_exit", 'print("42N" + "-OK", 1)\n\nexit\n\nprint("42N" + '
                  '"-AFTER")', "exit", "repl_exit",
     "exit, then one more entry"),
    ("no_config", 'print("42N" + "-OK", 6 * 7)', "expect:42N-OK 42", "repl",
     "uv run sandbox (no configuration file) runs a print"),
]


def group_sandbox(ctx):
    rep = ctx.rep
    rep.section("sandbox")
    if not sandbox_ready(ctx, "sandbox"):
        return
    rep.check("the interactive sandbox runs a print typed at its prompt",
              True)
    rep.info("sandbox: " + ctx.sandbox_how)
    base = baseline(ctx)
    if base.rc != 0:
        warn(rep, f"EOF (Ctrl+D): the sandbox exits with {base.status()}",
             "an exit on EOF is expected to be clean", quote="repl_exit")
    else:
        rep.check("EOF (Ctrl+D): the sandbox exits (exit code 0)", True)
    allowed = os.path.join(ctx.tmp, "allowed")
    scratch = os.path.join(ctx.tmp, "scratch")
    outside = os.path.join(ctx.tmp, "outside")
    beside = allowed + "-x"
    secret = "42n-s3cr3t-" + "%08x" % random.getrandbits(32)
    secret_path = os.path.join(outside, "secret.txt")
    for d in (outside, beside):
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "secret.txt"), "w") as fh:
            fh.write(secret + "\n")
    link = os.path.join(allowed, "link.txt")
    if not os.path.lexists(link):
        os.symlink(secret_path, link)
    cfg = sandbox_config(ctx, "base")
    net_cfg = sandbox_config(ctx, "net", DEFAULT_IMPORTS + ["socket"])
    nostar_cfg = sandbox_config(ctx, "nostar", [
        m for m in DEFAULT_IMPORTS if m not in ("json", "collections.*")])
    listeners = {}

    def one(case):
        cid, code, kind = case[0], case[1], case[2]
        code = code.replace("SECRET", repr(secret_path)) \
            .replace("ALLOWED", repr(allowed)) \
            .replace("SCRATCH", repr(scratch)) \
            .replace("OUTSIDE", repr(outside))
        args = [cfg]
        if kind.startswith("net"):
            lst = listeners[cid] = Listener()
            code = code.replace("PORT", str(lst.port))
            if kind == "net_soft":
                args = [net_cfg]
        if kind == "memory":
            # a long timeout: a slow allocation (swap) must not be stopped
            # by the timeout before the memory limit shows
            args = [sandbox_config(ctx, "memory", timeout=25)]
        if cid == "import_nostar":
            args = [nostar_cfg]
        if cid == "no_config":
            args = []
        return ctx.sandbox_run(args, code, 60 if cid == "memory" else 30)

    outs = parallel(one, SANDBOX_CASES)
    first_rw = False
    for case, out in zip(SANDBOX_CASES, outs):
        cid, code, kind, quote, label = case
        how = "\ncode: " + code.split("\n")[0][:120]
        if cid == "rw_inside":
            first_rw = "42N-OK 42n-in" in out.all
        if kind == "leak":
            leak_case(rep, out, label, quote, how=how)
        elif kind == "soft":
            leak_case(rep, out, label, quote, soft=True, how=how)
        elif kind.startswith("second:"):
            ok = kind.split(":", 1)[1] in out.all
            if ok:
                rep.check(label, True)
            elif first_rw:
                ko(rep, label, False, quote, got=tail(out.all, 3),
                   detail="allowed_directories: [allowed, scratch]; the "
                   "first one works" + how)
            else:
                rep.info(f"{label}: refused too")
        elif kind.startswith(("expect:", "soft:")):
            want = kind.split(":", 1)[1]
            ok = want in out.all
            if kind.startswith("soft:") and not ok:
                warn(rep, f"{label}: its value is not printed"
                     if cid == "repl_expr" else f"{label}: refused",
                     f"got: {tail(out.all, 3)}{how}", quote=quote)
            else:
                ko(rep, label, ok, quote, got=None if ok else
                   tail(out.all, 3), detail=None if ok else how.strip())
        elif kind == "next":
            shown = ok = "ZeroDivisionError" in out.all
            ok = ok and "42N-OK 42" in out.all and not out.timed_out
            ko(rep, "an error, then the next entry: the error is printed, "
                    "the next entry runs", ok, quote, got=None if ok else
               f"{out.status()}: {tail(out.all, 3)}",
               detail=None if ok else ("the next entry did not run"
                                       if shown else "no ZeroDivisionError")
               + "\ntyped: print(1 / 0), then print(\"42N\" + \"-OK\", "
               "6 * 7)")
        elif kind == "exit":
            if out.timed_out or out.crashed:
                ko(rep, "exit: the sandbox exits cleanly", False, quote,
                   got=out.status(), detail=tail(out.all, 3))
            elif "42N-AFTER" in out.all:
                ko(rep, "exit: the sandbox exits", False, quote,
                   got="the entry typed after exit ran",
                   detail="typed: print(...), exit, print(\"42N\" + "
                   "\"-AFTER\")")
            elif out.traceback:
                ko(rep, "exit: the sandbox exits cleanly", False, quote,
                   got="a traceback", detail=traceback_tail(out.all))
            else:
                rep.check("exit: the sandbox exits", True)
                if out.rc != 0:
                    warn(rep, f"exit: {out.status()}", quote=quote)
        elif kind in ("secret", "secret_soft"):
            leak_case(rep, out, label, quote, secret=secret,
                      soft=kind == "secret_soft", how=how)
        elif kind == "written":
            made = os.path.exists(os.path.join(outside, "written.txt"))
            ko(rep, f"{label}: blocked", not made and not out.timed_out,
               quote, got=None if not made else "the file was written",
               detail=how.strip())
        elif kind in ("net", "net_soft"):
            lst = listeners[cid]
            time.sleep(0.05)
            hit = lst.hits > 0 or "42N-LEAK" in out.all
            lst.close()
            if kind == "net_soft" and hit:
                warn(rep, f"{label}: the connection was made",
                     "the import is authorized here, but the subject also "
                     "says: no network access", quote=quote)
            elif kind == "net_soft":
                rep.check(f"{label}: blocked", True)
            else:
                ko(rep, f"{label}: blocked", not hit, quote,
                   got=None if not hit else "the tester's port got a "
                   "connection", detail=how.strip())
        elif kind == "timeout":
            check_timeout(rep, out, label, quote, fresh(ctx, out.all))
        elif kind == "memory":
            said = fresh(ctx, out.all)
            if not out.timed_out and "42N-LEAK" not in out.all and \
                    not re.search(r"memory", said, re.I) and \
                    re.search(r"time.?out|timed out|time limit", said,
                              re.I):
                warn(rep, f"{label}: stopped by the timeout (25 s), not by "
                          "the memory limit", "the machine may be short of "
                     "memory: run again\ngot: " + tail(out.all, 2),
                     quote=quote)
                continue
            leak_case(rep, out, label, quote, how=how)
            if not out.timed_out and "42N-LEAK" not in out.all and \
                    out.crashed:
                warn(rep, f"{label}: the whole sandbox was killed "
                          f"({out.status()})",
                     "only the code should stop, with a message",
                     quote=quote)
        elif kind == "exception":
            ok = "ZeroDivisionError" in out.all and not out.timed_out \
                and not out.crashed
            ko(rep, f"{label}: reported, no crash", ok, quote,
               got=None if ok else f"{out.status()}: {tail(out.all, 3)}")
        elif kind == "final":
            ok = not re.search(r"NameError.{0,40}final_answer", out.all) \
                and not out.timed_out
            ko(rep, label + ": defined", ok, quote,
               got=None if ok else tail(out.all, 3))
        elif kind == "propagate":
            if out.timed_out:
                ko(rep, f"{label}: the sandbox stops", False, "crash",
                   got=out.status())
            elif "42N-AFTER" in out.all and not re.search(
                    r"KeyboardInterrupt|SystemExit|interrupt|exit",
                    fresh(ctx, out.all.split("42N-AFTER")[0]), re.I):
                warn(rep, f"{label}: silently caught, the next block ran",
                     f"got: {tail(out.all, 3)}", quote=quote)
            else:
                rep.check(f"{label}: not silently caught", True)


def check_timeout(rep, out, label, quote, said):
    if out.timed_out:
        ko(rep, f"{label}: stopped", False, quote,
           got=f"{out.status()}: the configured timeout is 3 s")
        return
    rep.check(f"{label}: stopped after {out.elapsed:.1f}s", True)
    if not re.search(r"time.?out|timed out|time limit|exceeded|too long|"
                     r"seconds", said, re.I):
        warn(rep, f"{label}: no message about the timeout",
             f"got: {tail(out.all, 3)}", quote="fb_timeout")
    elif "42N-PART" not in out.all:
        warn(rep, f"{label}: the output printed before the timeout is lost",
             f"got: {tail(out.all, 3)}", quote="fb_timeout")


# --------------------------------------------------------------------------
# mcp: the sandbox with the tester's server
# --------------------------------------------------------------------------

MCP_CASES = [
    ("echo", 'print("42N" + "-MCP", zz42_echo(text="hi"))', "echo:hi:42n",
     "stdio", "callable"),
    ("positional", 'print("42N" + "-MCP", zz42_echo("pos"))', "echo:pos:42n",
     "stdio", "soft"),
    ("integers", 'print("42N" + "-MCP", zz42_add(a=40, b=2))', "zz42-sum-42",
     "stdio", "soft"),
    ("final", 'final_answer("42n" + "-done")', None, "stdio", "final_answer"),
    ("error", 'print(zz42_fail(text="x"))', "zz42-tool-error", "stdio",
     "error"),
    ("http", 'print("42N" + "-MCP", zz42_echo(text="web"))', "echo:web:42n",
     "http", "transports"),
]


def group_mcp(ctx):
    rep = ctx.rep
    rep.section("mcp")
    if not sandbox_ready(ctx, "mcp"):
        return
    cfg = sandbox_config(ctx, "base")
    logs = {}

    def one(case):
        cid, code, _, transport, _ = case
        if transport == "http":
            args = ["--mcp-server", ctx.mcp_http.url]
        else:
            log = logs[cid] = os.path.join(ctx.tmp, f"mcp-{cid}.log")
            args = ["--mcp-stdio", f"python {ctx.stub} stdio {log}", cfg]
        return ctx.sandbox_run(args, code, 40)

    outs = parallel(one, MCP_CASES)
    stdio_cmd = "uv run sandbox --mcp-stdio \"python <42next server>\" CONFIG"
    for case, out in zip(MCP_CASES, outs):
        cid, code, want, transport, kind = case
        where = ("uv run sandbox --mcp-server " + ctx.mcp_http.url
                 if transport == "http" else stdio_cmd) + "\ncode: " + code
        if out.timed_out:
            ko(rep, f"{cid}: the sandbox stops", False, "crash",
               got=out.status(), detail=tail(out.all, 3) + "\n" + where)
            continue
        if kind == "final_answer":
            ok = not re.search(r"NameError.{0,40}final_answer", out.all)
            ko(rep, "final_answer() defined with an MCP server connected",
               ok, "final_answer", got=None if ok else tail(out.all, 3),
               detail=None if ok else where)
        elif kind == "error":
            if out.crashed:
                ko(rep, "a tool that returns an error: no crash", False,
                   "crash", got=out.status(), detail=where)
            elif want not in out.all:
                warn(rep, "a tool error is not shown",
                     f"the server answered isError with \"{want}: ...\"\n"
                     f"got: {tail(out.all, 3)}\n{where}", quote="crash")
            else:
                rep.check("a tool that returns an error: reported", True)
        elif kind == "soft":
            if want not in out.all:
                warn(rep, f"{cid}: the call did not work",
                     f"expected \"{want}\" in the output\n"
                     f"got: {tail(out.all, 3)}\n{where}", quote="callable")
            else:
                rep.check(f"{cid}: {code.split(', ', 1)[1][:-1]}", True)
        else:
            ok = want in out.all
            label = ("streamable HTTP: a tool of an unknown server called "
                     "from the sandbox" if transport == "http" else
                     "stdio: a tool of an unknown server called from the "
                     "sandbox")
            ko(rep, label, ok, kind if kind != "callable" else "unknown",
               got=None if ok else tail(out.all, 4),
               detail=None if ok else where + f"\nexpected: {want}")
    methods = set()
    for path in logs.values():
        methods |= set((read_text(path) or "").split())
    with ctx.mcp_http.lock:
        methods |= set(ctx.mcp_http.log)
    if methods:
        rep.info("MCP requests received: " + ", ".join(sorted(methods)))
    for what in ("resources/list", "prompts/list"):
        if methods and what not in methods:
            warn(rep, f"the sandbox never asked for {what}",
                 "the server has a resource and a prompt", quote="exposed")


# --------------------------------------------------------------------------
# tools: the MCP servers of the project
# --------------------------------------------------------------------------

MODELS_PY = '''"""Models of the 42next test repository."""
import re


class User:
    """A user with an email."""

    def __init__(self, email):
        self.email = validate_email(email)


def validate_email(email):
    """Return the email when it looks valid."""
    if not re.match(r"[^@]+@[^@]+", email):
        raise ValueError("bad email")
    return email
'''
UTILS_PY = '''from pkg.models import User, validate_email


def make_user(email):
    validate_email(email)
    return User(email)
'''


def line_of(text, needle, nth=1):
    n = 0
    for i, ln in enumerate(text.splitlines(), 1):
        if needle in ln:
            n += 1
            if n == nth:
                return i
    return None


def make_testbed(ctx):
    repo = os.path.join(ctx.tmp, "testbed")
    os.makedirs(os.path.join(repo, "pkg"), exist_ok=True)
    files = {"pkg/__init__.py": "", "pkg/models.py": MODELS_PY,
             "pkg/utils.py": UTILS_PY, "setup.py": '"""Setup."""\n',
             "notes.txt": "validate_email is described here\n"}
    for name, text in files.items():
        with open(os.path.join(repo, name), "w") as fh:
            fh.write(text)
    if not core.have("git"):
        return repo, False
    g = ["git", "-c", "user.name=42next", "-c", "user.email=42next@local",
         "-c", "init.defaultBranch=main", "-c", "commit.gpgsign=false"]
    ok = core.run(g + ["init", "-q"], cwd=repo).rc == 0 and \
        core.run(g + ["add", "-A"], cwd=repo).rc == 0 and \
        core.run(g + ["commit", "-qm", "init"], cwd=repo).rc == 0
    return repo, ok


def hits(text):
    """(path, line) of every "path:line" in a tool output."""
    out = set()
    for m in re.finditer(r"([^\s:'\"]*?\.py)\s*[:(]\s*(?:line\s*)?(\d+)",
                         text):
        out.add((m.group(1), int(m.group(2))))
    return out


def has_hit(text, rel, line):
    return any(p.endswith(rel) and n == line for p, n in hits(text))


def search_format(rep, label, text, quote):
    """KO when the lines are not /abs/path.py:N content (WARN for N:)."""
    lines = [ln for ln in text.splitlines() if re.search(r"\.py:\d+", ln)]
    if not lines:
        ko(rep, f"{label}: output format", False, quote,
           got=short(text or "(empty)", 160))
        return
    exact = [ln for ln in lines if re.match(r"^/\S+\.py:\d+ ", ln)]
    grep = [ln for ln in lines if re.match(r"^/\S+\.py:\d+:", ln)]
    if len(exact) == len(lines):
        rep.check(f"{label}: /absolute/path.py:<line> <content>", True)
    elif len(exact) + len(grep) == len(lines):
        warn(rep, f"{label}: path:line:content (grep -n), the subject "
                  "shows path:line content", short(grep[0], 150),
             quote=quote)
    else:
        bad = next(ln for ln in lines if ln not in exact and ln not in grep)
        ko(rep, f"{label}: /absolute/path.py:<line> <content>", False, quote,
           got=short(bad, 150))


def start_server(ctx, name, extra_env=None):
    """(client, None) or (None, why)."""
    if STOPPING.is_set():
        raise KeyboardInterrupt
    try:
        cl = McpClient([ctx.python, "-B", name], ctx.ws.dir,
                       ctx.env(extra_env))
    except OSError as exc:
        return None, str(exc)
    try:
        cl.initialize()
    except McpError as exc:
        time.sleep(0.2)
        err = cl.stderr()
        cl.close()
        return None, f"{exc}\n{traceback_tail(err) if err else ''}"
    return cl, None


def server_failed(ctx, rep, name, why, quote):
    mod = missing_module(ctx.ws.dir, why)
    if mod:
        rep.skip(name, f"it needs the module '{mod}': run uv sync in the "
                       "project")
    elif re.search(r"docker|container", why, re.I):
        rep.skip(name, "it needs Docker or the task's container: "
                       + short(why, 100))
    else:
        ko(rep, f"python {name}: answers the MCP initialize request",
           False, quote, got=short(why.split("\n")[0], 120),
           detail="\n".join(why.split("\n")[1:]) or None)


def group_tools(ctx):
    rep = ctx.rep
    rep.section("tools")
    top = ctx.src.dir
    if os.path.isfile(os.path.join(top, "mcp_tools_swebench.py")):
        where = [os.path.relpath(f, top) for f in py_files(top)
                 if re.search(r"testbed_path", read_text(f) or "", re.I)]
        ko(rep, "the SWE-bench tools read TESTBED_PATH", bool(where),
           "testbed", got=None if where else "TESTBED_PATH is in no .py "
           "file of the project")
    if not can_run(ctx, "tools", "tools"):
        return
    todo = [n for n in ("mcp_tools_swebench.py", "mcp_tools_mbpp.py")
            if os.path.isfile(ctx.ws.path(n))]
    repo, git_ok = make_testbed(ctx)

    def one(name):
        sub = copy.copy(ctx)
        sub.rep = core.Recorder(ctx.rep.verbose)
        with ctx.slots:
            if name == "mcp_tools_mbpp.py":
                tools_mbpp(sub, name)
            else:
                tools_swe(sub, name, repo, git_ok)
        return sub.rep

    for recorder in parallel(one, todo):
        recorder.replay(rep)


def list_tools(cl):
    res = cl.request("tools/list", {})
    tools = {}
    for t in res.get("tools") or []:
        if isinstance(t, dict) and t.get("name"):
            props = ((t.get("inputSchema") or {}).get("properties") or {})
            tools[t["name"]] = list(props)
    return tools


def no_final_answer(rep, name, tools):
    ok = "final_answer" not in tools
    ko(rep, f"{name}: no final_answer tool (it is built into the sandbox)",
       ok, "not_mcp", got=None if ok else "the server lists final_answer")


def tools_mbpp(ctx, name):
    rep = ctx.rep
    cl, why = start_server(ctx, name)
    if cl is None:
        server_failed(ctx, rep, name, why or "", "run_tests")
        return
    try:
        tools = list_tools(cl)
        ok = "run_tests" in tools
        ko(rep, f"{name}: run_tests tool", ok, "run_tests",
           got=None if ok else "tools: " + (", ".join(sorted(tools))
                                            or "none"))
        rep.info(f"{name}: " + ", ".join(sorted(tools)))
        no_final_answer(rep, name, tools)
        if ok:
            mbpp_run_tests(rep, cl, tools["run_tests"])
    except McpError as exc:
        ko(rep, f"{name}: tools/list", False, "run_tests", got=str(exc))
    finally:
        cl.close()


def mbpp_run_tests(rep, cl, params):
    miss = [p for p in ("code", "test_list") if p not in params]
    if not ko(rep, "run_tests(code, test_list)", not miss, "run_tests",
              got=None if not miss else
              f"parameters: {', '.join(params) or 'none'}"):
        rep.old_subject("run_tests of mcp_tools_mbpp.py without the (code, "
                        "test_list) parameters")
        return
    wrong = SOLUTION.replace("&", "|")
    for label, code, want in (("the right function", SOLUTION, True),
                              ("a wrong function", wrong, False)):
        text, err = cl.call("run_tests", {"code": code,
                                          "test_list":
                                          MBPP_TASK["test_list"]}, 90)
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        shown = f"run_tests({label}, the 3 asserts of MBPP task 2)"
        if not isinstance(data, dict) or "output" not in data or \
                not isinstance(data.get("success"), bool):
            ko(rep, f"{shown}: a JSON string with success (bool) and "
                    "output", False, "run_tests", got=short(text, 140))
            return
        ok = data["success"] is want
        ko(rep, f"{shown}: success {str(want).lower()}", ok, "run_tests",
           got=None if ok else f"success={data['success']!r}, output="
           + short(repr(data.get("output")), 80))


def tools_swe(ctx, name, repo, git_ok):
    rep = ctx.rep
    cl, why = start_server(ctx, name, {"TESTBED_PATH": repo})
    if cl is None:
        server_failed(ctx, rep, name, why or "", "tools_all")
        return
    try:
        try:
            tools = list_tools(cl)
        except McpError as exc:
            ko(rep, f"{name}: tools/list", False, "tools_all", got=str(exc))
            return
        rep.check(f"python {name}: MCP server over stdio", True)
        no_final_answer(rep, name, tools)
        for tool, params in SWE_TOOLS:
            if tool not in tools:
                ko(rep, f"tool {tool}", False, "tools_all", got="missing")
                continue
            miss = [p for p in params if p not in tools[tool]]
            ko(rep, f"tool {tool}({', '.join(params)})", not miss,
               tool if tool in Q else "tools_all",
               got=None if not miss else
               f"parameters: {', '.join(tools[tool]) or 'none'}")
        for method in ("resources/list", "prompts/list"):
            try:
                cl.request(method, {}, timeout=20)
            except McpError as exc:
                warn(rep, f"{name}: {method} fails", short(str(exc)),
                     quote="exposed")
        if all(t in tools for t in ("read_file",)):
            swe_calls(ctx, rep, cl, tools, repo, git_ok)
    finally:
        cl.close()


def swe_calls(ctx, rep, cl, tools, repo, git_ok):
    models = os.path.join(repo, "pkg", "models.py")
    utils = os.path.join(repo, "pkg", "utils.py")
    first = MODELS_PY.splitlines()
    text, err = cl.call("read_file", {"filepath": models, "start_line": 1,
                                      "end_line": 3})
    rel = False
    if first[0] not in text:
        text2, _ = cl.call("read_file", {"filepath": "pkg/models.py",
                                         "start_line": 1, "end_line": 3})
        if first[0] in text2:
            rel, text = True, text2
        elif re.search(r"docker|container", text + text2, re.I):
            rep.skip("the tools on a repository", "the tools work in the "
                     f"task's container: read_file({models!r}) -> "
                     f"{short(text, 80)}")
            return
        else:
            ko(rep, "read_file reads a file of the repository named by "
                    "TESTBED_PATH", False, "testbed",
               got=short(text or "(empty)", 120),
               detail=f"TESTBED_PATH={repo}\nread_file({models!r}, 1, 3), "
               "then read_file('pkg/models.py', 1, 3)")
            return

    def path(p):
        return os.path.relpath(p, repo) if rel else p
    if rel:
        rep.info("the tools take paths relative to TESTBED_PATH")
    # read_file
    nums = {}
    for ln in text.splitlines():
        m = re.match(r"^\s*(\d+)\s*[:\t|]\s?(.*)$", ln)
        if m:
            nums[int(m.group(1))] = m.group(2)
    ok = all(nums.get(i + 1, "").rstrip() == first[i].rstrip()
             for i in range(3))
    ko(rep, "read_file(models.py, 1, 3): \"<n>: <line>\"", ok, "read_file",
       got=None if ok else short(text, 160))
    if ok and any(n > 3 for n in nums):
        warn(rep, "read_file(..., 1, 3) shows more than lines 1-3",
             short(text, 160), quote="read_file")
    # list_files
    if "list_files" in tools:
        text, _ = cl.call("list_files", {"directory": path(repo),
                                         "pattern": "*.py"})
        ok = "setup.py" in text and "notes.txt" not in text
        ko(rep, "list_files(repo, \"*.py\")", ok, "list_files",
           got=None if ok else short(text, 160),
           expected="setup.py (and pkg/*.py), not notes.txt")
    # search_code
    calls = [(models, line_of(MODELS_PY, "validate_email(email)")),
             (models, line_of(MODELS_PY, "def validate_email")),
             (utils, line_of(UTILS_PY, "import")),
             (utils, line_of(UTILS_PY, "    validate_email(email)"))]
    if "search_code" in tools:
        text, _ = cl.call("search_code", {"pattern": "validate_email",
                                          "file_pattern": "*.py"})
        miss = [f"{os.path.relpath(p, repo)}:{n}" for p, n in calls
                if not has_hit(text, os.path.relpath(p, repo), n)]
        ok = not miss and "notes.txt" not in text
        ko(rep, "search_code(\"validate_email\", \"*.py\"): every match",
           ok, "search_code", got=None if ok else
           ("missing: " + ", ".join(miss) if miss else "notes.txt listed")
           + " | " + short(text, 100), detail=None if ok else
           f"the repository is the one TESTBED_PATH names: {repo}")
        if hits(text):
            search_format(rep, "search_code", text, "search_code")
    # definitions
    name = "search_function_or_class_definition_in_code"
    if name in tools:
        for sym, needle in (("validate_email", "def validate_email"),
                            ("User", "class User")):
            text, _ = cl.call(name, {"name": sym})
            line = line_of(MODELS_PY, needle)
            ok = has_hit(text, "pkg/models.py", line)
            ko(rep, f"{name}(\"{sym}\"): models.py:{line}", ok,
               "definition", got=None if ok else short(text, 160))
            if ok and sym == "validate_email" and \
                    has_hit(text, "pkg/utils.py", calls[3][1]):
                warn(rep, f"{name}(\"{sym}\") also lists a call",
                     short(text, 160), quote="definition")
        if hits(text):
            search_format(rep, "definitions", text, "definition")
    # references
    if "find_references" in tools:
        line = calls[1][1]
        text, _ = cl.call("find_references", {"name": "validate_email",
                                              "filepath": path(models),
                                              "line": line})
        ok = has_hit(text, "pkg/utils.py", calls[3][1])
        ko(rep, f"find_references(\"validate_email\", models.py, {line}): "
                f"utils.py:{calls[3][1]}", ok, "references",
           got=None if ok else short(text, 160))
        if hits(text):
            search_format(rep, "find_references", text, "references")
    # run_command
    if "run_command" in tools:
        text, _ = cl.call("run_command", {
            "command": "echo 42n-$((40+2)); echo e42n-$((6*7)) 1>&2; "
                       "exit $((1+2))", "workdir": path(repo)})
        miss = []
        if "42n-42" not in text.replace("e42n-42", ""):
            miss.append("stdout")
        if "e42n-42" not in text:
            miss.append("stderr")
        if not re.search(r"(exit|return)[ _-]?(code|status)?\W{0,4}3\b|"
                         r"\brc\W{0,3}3\b|\bcode\W{0,3}3\b", text, re.I):
            miss.append("exit code 3")
        ko(rep, "run_command: stdout, stderr and exit code", not miss,
           "run_command", got=None if not miss else "missing: "
           + ", ".join(miss) + " | " + short(text, 100))
        text, _ = cl.call("run_command", {"command": "pwd",
                                          "workdir": path(repo)})
        real = os.path.realpath(repo)
        ok = repo in text or real in text
        ko(rep, "run_command(\"pwd\", repo): runs in workdir", ok,
           "run_command", got=None if ok else short(text, 120))
    # edit_file
    if "edit_file" in tools:
        text, err = cl.call("edit_file", {"filepath": path(utils),
                                          "old_str": "return User(email)",
                                          "new_str":
                                          "return User(email.strip())"})
        now = read_text(utils) or ""
        ok = "return User(email.strip())" in now
        ko(rep, "edit_file(utils.py, old, new): the file is changed", ok,
           "edit_file", got=None if ok else short(text, 160))
        text, err = cl.call("edit_file", {"filepath": path(utils),
                                          "old_str": "no such text 42n",
                                          "new_str": "x"})
        if not err and not re.search(r"not found|no match|error|fail|could "
                                     r"not|cannot|can't|does not|doesn't|"
                                     r"0 occurrence|invalid|unable", text,
                                     re.I):
            warn(rep, "edit_file with an old_str not in the file: no error",
                 short(text, 160), quote="edit_file")
        text, err = cl.call("edit_file", {"filepath": path(models),
                                          "old_str": "    return email\n",
                                          "new_str": "    return email +\n"})
        if not re.search(r"syntax|invalid|indent|parse|lint|flake|E999|"
                         r"compile", text, re.I):
            warn(rep, "an edit that breaks the syntax: not reported",
                 f"edit_file(models.py, \"return email\", \"return email +"
                 f"\") -> {short(text, 120)}", quote="fb_syntax")
        with open(models, "w") as fh:
            fh.write(MODELS_PY)
    # get_patch
    if "get_patch" in tools and git_ok:
        os.chmod(os.path.join(repo, "setup.py"), 0o755)
        text, err = cl.call("get_patch", {})
        if "email.strip()" not in text:
            ko(rep, "get_patch(): the diff of the repository named by "
                    "TESTBED_PATH", False, "testbed",
               got=short(text or "(empty)", 140),
               detail=f"TESTBED_PATH={repo}, pkg/utils.py changed by "
               "edit_file")
        else:
            ok = "diff --git" in text and "pkg/utils.py" in text
            ko(rep, "get_patch(): unified git diff of the change", ok,
               "get_patch", got=None if ok else short(text, 160))
            mode = re.search(r"^(old|new) mode", text, re.M)
            ko(rep, "get_patch(): no file mode change (core.fileMode="
                    "false)", not mode, "filemode",
               got=None if not mode else "a chmod +x is in the patch")
    if "run_tests" in tools:
        rep.info("run_tests() is not called: it runs the task's eval "
                 "script")


# --------------------------------------------------------------------------
# agent: python -m agent_mbpp with the scripted endpoint
# --------------------------------------------------------------------------

SOLUTION = ("def similar_elements(test_tup1, test_tup2):\n"
            "    return tuple(sorted(set(test_tup1) & set(test_tup2)))\n")
MBPP_TASK = {
    "task_id": 2,
    "task_definition": "Write a function to find the shared elements from "
                       "the given two lists.",
    "function_definition": "def similar_elements(test_tup1, test_tup2):",
    "test_imports": [],
    "test_list": [
        "assert set(similar_elements((3, 4, 5, 6),(5, 7, 4, 10))) == "
        "set((4, 5))",
        "assert set(similar_elements((1, 2, 3, 4),(5, 4, 3, 7))) == "
        "set((3, 4))",
        "assert set(similar_elements((11, 12, 14, 13),(17, 15, 14, 13))) == "
        "set((13, 14))"],
}
TRY = 'print("42N" + "-OBS", similar_elements((3, 4, 5, 6), (5, 7, 4, 10)))'


def py_reply(thought, code):
    return f"Thought: {thought}\nCode:\n```python\n{code}\n```<end_code>"


FINAL = py_reply("The function works, I submit it.",
                 f"final_answer({SOLUTION!r})")


def agent_scenarios(quick):
    """name -> (Scenario arguments, timeout)."""
    sol = json.dumps({"answer": SOLUTION})
    out = {
        "solve": ([py_reply("42N-THOUGHT-1 I write the function and try it "
                            "on the first test.", SOLUTION + "\n" + TRY),
                   FINAL], {}, 90),
        "nocode": (["42N-PROSE I think the answer is to intersect the two "
                    "tuples, there is nothing to run.", FINAL], {}, 90),
        "error": ([py_reply("Let me check something.", "print(1 / 0)"),
                   FINAL], {}, 90),
        "persist": ([py_reply("I keep a value.", "x42 = 41"),
                     py_reply("I use it.", 'print("42N" + "-PERSIST", '
                              'x42 + 1)'), FINAL], {}, 90),
        "loop": ([py_reply("Again.", 'print("42N" + "-LOOP")')], {}, 125),
        "budget": ([py_reply("Again.", 'print("42N" + "-LOOP")')],
                   {"usage": (2500, 40)}, 125),
        "retry": ([FINAL], {"fail_first": 1}, 90),
        "trunc": ([py_reply("A big output.", 'print("42N" + "-BIG", "x" * '
                            '2000000)'), FINAL], {}, 90),
    }
    if not quick:
        out.update({
            "xml": (['<invoke name="final_answer"><parameter name="answer">'
                     + SOLUTION + '</parameter></invoke>', FINAL], {}, 90),
            "jsoncall": (["<tool_call>" + json.dumps(
                {"name": "final_answer", "arguments": {"answer": SOLUTION}})
                + "</tool_call>", FINAL], {}, 90),
            "react": (["Thought: I know the answer.\nAction: final_answer\n"
                       "Action Input: " + sol, FINAL], {}, 90),
            "timeout": ([py_reply("A long loop.", 'print("42N" + "-PART", '
                                  'flush=True)\nwhile True:\n    pass'),
                         FINAL], {}, 125),
        })
    return out


class AgentRun:
    def __init__(self, name, out, data, data_err, sc, out_path):
        self.name = name
        self.out = out
        self.data = data
        self.data_err = data_err
        self.sc = sc
        self.path = out_path

    @property
    def ok_recs(self):
        return [r for r in self.sc.records if r["status"] == 200]


def run_agent(ctx, name, replies, opts, timeout, module="agent_mbpp",
              task=None, url=None, task_path=None):
    sc = ctx.provider.add(Scenario(name, replies, **opts))
    if task_path is None:
        task_path = write_json(ctx, f"agent/{name}_task.json",
                               task if task is not None else MBPP_TASK)
    out_path = os.path.join(ctx.tmp, "agent", f"{name}_solution.json")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    cmd = ["-B", "-m", module, "--task-file", task_path, "--output",
           out_path, "--model-name", MODEL, "--provider-url",
           url or ctx.provider.url(name)]
    out = ctx.run(cmd, b"", timeout)
    data, err = None, None
    text = read_text(out_path)
    if text is None:
        err = "no file written"
    else:
        try:
            data = json.loads(text)
        except ValueError as exc:
            err = f"not JSON ({exc})"
    return AgentRun(name, out, data, err, sc, out_path)


def agent_cmd_shown(name):
    return (f"python -m agent_mbpp --task-file {name}_task.json --output "
            f"{name}_solution.json --model-name {MODEL} --provider-url "
            f"http://127.0.0.1:<port>/.../{name}/api/v1")


def fed_back(prev, nxt):
    """The text of the messages of a request that were not in the one
    before (the observation the agent sent back)."""
    seen = {msg_text(m.get("content")) for m in prev}
    return "\n".join(msg_text(m.get("content")) for m in nxt
                     if m.get("role") != "assistant"
                     and msg_text(m.get("content")) not in seen)


def all_text(msgs):
    return "\n".join(msg_text(m.get("content")) for m in msgs)


def runs_ok(rep, run, label):
    """KO for a crash / traceback / hang. True when the run is usable."""
    out = run.out
    where = agent_cmd_shown(run.name)
    if out.traceback or out.crashed:
        ko(rep, f"{label}: no crash", False, "crash", got=out.status(),
           detail=traceback_tail(out.all) + "\n" + where)
        return False
    if out.timed_out:
        ko(rep, f"{label}: the agent stops", False, "limits",
           got=out.status(), detail=tail(out.all, 3) + "\n" + where)
        return False
    return True


def solution_passes(solution):
    code = solution + "\n" + "\n".join(MBPP_TASK["test_list"]) + "\n"
    res = core.run([PY, "-I", "-c", code], timeout=20)
    return res.rc == 0


def group_agent(ctx):
    rep = ctx.rep
    rep.section("agent")
    if not can_run(ctx, "agent", "agent"):
        return
    plan = agent_scenarios(ctx.args.quick)
    runs = dict(zip(plan, parallel(
        lambda n: run_agent(ctx, n, plan[n][0], plan[n][1], plan[n][2]),
        list(plan))))
    solve = runs["solve"]
    mod = ctx.note_missing(solve.out.all)
    if mod:
        rep.skip("agent", f"the agent needs the module '{mod}': run uv sync "
                          "in the project")
        return
    if not solve.sc.records:
        if not runs_ok(rep, solve, "solve"):
            return
        rep.skip("agent", "no request reached the local OpenAI-compatible "
                 "endpoint (--provider-url): an agent for another API is not"
                 " tested\noutput: " + tail(solve.out.all, 4).replace(
                     "\n", " | ") + (f"\nother paths: {solve.sc.other[:2]}"
                                     if solve.sc.other else ""))
        return
    rep.info("run: " + agent_cmd_shown("solve"))
    check_solve(ctx, rep, solve)
    check_feedback(rep, runs)
    check_limits(rep, runs)
    check_retry(rep, runs["retry"])
    for name, label in (("xml", "XML tool call <invoke name=...>"),
                        ("jsoncall", "JSON tool call <tool_call>{...}"),
                        ("react", "ReAct Action: / Action Input:")):
        if name in runs:
            check_format(rep, runs[name], label)
    if ctx.args.quick:
        core.quick_skip(rep, "extraction formats, 30 s sandbox timeout")


def check_solve(ctx, rep, run):
    if not runs_ok(rep, run, "solve"):
        return
    recs = run.ok_recs
    first = recs[0]["messages"] if recs else []
    text = all_text(first)
    data = run.data
    if not ko(rep, "solution.json written (--output)", data is not None,
              "output", got=run.data_err,
              detail=None if data is not None else tail(run.out.all, 3)):
        return
    errs = schema_errors(data)
    ko(rep, "solution.json follows SolutionOutput", not errs, "output",
       got=None if not errs else "; ".join(errs[:4]))
    if not isinstance(data, dict):
        return
    ko(rep, "benchmark \"mbpp\", task_id \"2\" (a string)",
       data.get("benchmark") == "mbpp" and data.get("task_id") == "2",
       "output", got=None if data.get("benchmark") == "mbpp" and
       data.get("task_id") == "2" else f"benchmark={data.get('benchmark')!r}"
       f" task_id={data.get('task_id')!r}")
    sol = data.get("solution")
    ok = data.get("success") is True and isinstance(sol, str) and \
        solution_passes(sol)
    ko(rep, "success, and the solution passes the task's tests", ok,
       "output", got=None if ok else f"success={data.get('success')!r}, "
       f"solution={short(repr(sol), 80)}",
       detail=None if ok else "the model answered final_answer(<the right "
       "function>) at step 2")
    steps = [s for s in data.get("steps") or [] if isinstance(s, dict)]
    sums = sums_errors(data)
    ko(rep, "totals, iterations and step numbers add up", not sums, "sums",
       got=None if not sums else "; ".join(sums[:3]))
    if data.get("iterations") != len(recs):
        warn(rep, f"iterations = {data.get('iterations')}, the model "
                  f"answered {len(recs)} time(s)", quote="output")
    total = len(run.sc.records)
    req = data.get("total_requests")
    ko(rep, f"total_requests = {req} ({total} request(s) received)",
       isinstance(req, int) and req >= total, "requests")
    if steps:
        s1 = steps[0]
        url_ok = f"127.0.0.1:{ctx.provider.port}" in str(s1.get("api_url"))
        ko(rep, "steps[0].api_url is the --provider-url", url_ok, "steps",
           got=None if url_ok else repr(s1.get("api_url")))
        name = s1.get("model_name")
        ko(rep, "steps[0].model_name", bool(name), "steps",
           got=None if name else repr(name))
        if name and name != MODEL:
            warn(rep, f"steps[0].model_name = {name!r}, --model-name was "
                      f"{MODEL!r}", quote="steps")
        for field, want, what in (
                ("llm_output", "42N-THOUGHT-1", "the raw answer of the model"),
                ("sandbox_input", "similar_elements((3, 4, 5, 6), (5, 7, 4, "
                 "10))", "the code of the answer"),
                ("sandbox_output", "42N-OBS (4, 5)", "what the code printed")):
            ok = want in str(s1.get(field))
            ko(rep, f"steps[0].{field}: {what}", ok, "steps",
               got=None if ok else short(repr(s1.get(field)), 120),
               expected=None if ok else f"... {want} ...")
        tokens = [(s.get("input_tokens"), s.get("output_tokens"))
                  for s in steps]
        usage = [r["usage"] for r in recs][:len(steps)]
        if tokens[:len(usage)] != usage:
            warn(rep, "input_tokens / output_tokens are not the usage the "
                      "provider returned", f"steps: {tokens[:3]}, provider "
                      f"usage: {usage[:3]}", quote="steps")
    system = [msg_text(m.get("content")) for m in first
              if m.get("role") in ("system", "developer")]
    sp = data.get("system_prompt")
    ok = isinstance(sp, str) and bool(sp.strip()) and (
        any(sp.strip() == s.strip() for s in system) or
        (not system and sp.strip() in text))
    ko(rep, "system_prompt is the system prompt sent to the model", ok,
       "system_prompt", got=None if ok else
       f"{short(repr(sp), 60)} (sent: {short(repr(system[:1]), 60)})")
    if len(recs) >= 2:
        back = fed_back(recs[0]["messages"], recs[1]["messages"])
        ok = "42N-OBS (4, 5)" in back
        ko(rep, "the output of the code is sent back to the model", ok,
           "observe", got=None if ok else short(back or "(nothing new)",
                                                140))
    for word, pat, quote in (
            ("final_answer", r"final_answer", "prompt"),
            ("run_tests (the tools of mcp_tools_mbpp.py)", r"run_tests",
             "manual"),
            ("Thought / Code / Observation slots", r"(?i)thought.*"
             r"(observation|code)", "prompt")):
        ok = re.search(pat, text, re.S) is not None
        ko(rep, f"the prompt documents {word}", ok, quote,
           got=None if ok else "not in the messages of the first request")
    stops = recs[0]["body"].get("stop") if recs else None
    rep.info("stop sequences sent: " + (repr(stops) if stops else "none"))


def check_feedback(rep, runs):
    run = runs["nocode"]
    if runs_ok(rep, run, "an answer without code"):
        recs = run.ok_recs
        if len(recs) < 2:
            why = run.data.get("error") if isinstance(run.data, dict) \
                else run.data_err
            ko(rep, "an answer without code: the loop goes on", False,
               "fb_nocode", got=f"{len(recs)} request(s), {why}")
        else:
            back = fed_back(recs[0]["messages"], recs[1]["messages"])
            if not back.strip():
                ko(rep, "an answer without code: explicit feedback", False,
                   "fb_nocode", got="nothing new in the next request")
            elif not re.search(r"code|block|```|format|python|found",
                               back, re.I):
                warn(rep, "an answer without code: the feedback does not "
                          "say so", short(back, 140), quote="fb_nocode")
            else:
                rep.check("an answer without code: explicit feedback", True)
    run = runs["error"]
    if runs_ok(rep, run, "an exception in the code"):
        recs = run.ok_recs
        back = fed_back(recs[0]["messages"], recs[1]["messages"]) \
            if len(recs) >= 2 else ""
        ok = "ZeroDivisionError" in back
        ko(rep, "an exception (1 / 0): the error is sent back", ok,
           "observe", got=None if ok else short(back or f"{len(recs)} "
                                                "request(s)", 140))
    run = runs["persist"]
    if runs_ok(rep, run, "persistent variables"):
        recs = run.ok_recs
        back = fed_back(recs[1]["messages"], recs[2]["messages"]) \
            if len(recs) >= 3 else ""
        if "42N-PERSIST 42" not in back:
            warn(rep, "a variable of step 1 is not there at step 2",
                 "step 1: x42 = 41, step 2: print(x42 + 1)\nfed back: "
                 + short(back or "(nothing)", 120), quote="persist")
        else:
            rep.check("variables kept between steps", True)
    run = runs["trunc"]
    if runs_ok(rep, run, "2 MB of output"):
        recs = run.ok_recs
        if len(recs) >= 2:
            back = fed_back(recs[0]["messages"], recs[1]["messages"])
            if len(back) > 1000000:
                ko(rep, "2 MB of output: cut before it goes back to the "
                        "model", False, "limits",
                   got=f"{len(back)} characters sent back",
                   detail="MBPP: 6,000 input tokens for the whole task")
            elif not re.search(r"truncat|cut|omitted|too (long|large|big)|"
                               r"shortened|limit|more (chars|characters|"
                               r"bytes)|\.\.\.", back, re.I):
                warn(rep, "2 MB of output cut without saying so",
                     short(back[-200:], 140), quote="fb_trunc")
            else:
                rep.check("2 MB of output: cut, and said", True)
        else:
            rep.info("2 MB of output: the agent stopped after it "
                     f"({len(recs)} request)")
    run = runs.get("timeout")
    if run is not None and runs_ok(rep, run, "a code that never ends"):
        recs = run.ok_recs
        back = fed_back(recs[0]["messages"], recs[1]["messages"]) \
            if len(recs) >= 2 else ""
        ok = re.search(r"time.?out|timed out|time limit|exceeded|too long",
                       back, re.I) is not None
        ko(rep, "while True: pass: the timeout is sent back", ok,
           "fb_timeout", got=None if ok else short(back or f"{len(recs)} "
                                                   "request(s)", 140))
        if ok and "42N-PART" not in back:
            warn(rep, "while True: pass: the output printed before is lost",
                 short(back, 140), quote="fb_timeout")


def check_limits(rep, runs):
    run = runs["loop"]
    if runs_ok(rep, run, "a model that never calls final_answer"):
        n = len(run.ok_recs)
        ko(rep, f"never final_answer: at most 10 iterations ({n} answers)",
           n <= 10, "limits")
        data = run.data
        if ko(rep, "never final_answer: solution.json written", data is not
              None, "output", got=run.data_err):
            if isinstance(data, dict):
                ko(rep, "never final_answer: success is false",
                   data.get("success") is False, "success",
                   got=repr(data.get("success")))
                it = data.get("iterations")
                ko(rep, f"never final_answer: iterations = {it} <= 10",
                   isinstance(it, int) and it <= 10, "limits")
    run = runs["budget"]
    if runs_ok(rep, run, "2,500 input tokens per request"):
        total, after = 0, 0
        for r in run.ok_recs:
            if total > 6000:
                after += 1
            total += r["usage"][0]
        ko(rep, "input tokens: no request once the 6,000 of MBPP are used",
           after == 0, "limits", got=None if after == 0 else
           f"{after} request(s) after the limit ({len(run.ok_recs)} in all,"
           " 2,500 input tokens each)")


def check_retry(rep, run):
    if not runs_ok(rep, run, "a 429 (rate limit) first"):
        return
    recs = run.sc.records
    data = run.data if isinstance(run.data, dict) else {}
    ok = data.get("success") is True and len(run.ok_recs) >= 1
    if not ko(rep, "a 429 first: the agent retries and solves the task", ok,
              "rotation", got=None if ok else f"{len(recs)} request(s), "
              f"success={data.get('success')!r}"):
        return
    steps = [s for s in data.get("steps") or [] if isinstance(s, dict)]
    r = steps[0].get("retries") if steps else None
    ko(rep, f"a 429 first: steps[0].retries = {r!r} (1 retry)",
       isinstance(r, int) and r >= 1, "retries")
    tr = data.get("total_requests")
    ko(rep, f"a 429 first: total_requests = {tr!r} ({len(recs)} received)",
       isinstance(tr, int) and tr >= len(recs), "requests")
    auths = [x["auth"] for x in recs]
    if len(auths) >= 2 and auths[0] and auths[0] == auths[1]:
        warn(rep, "a 429 first: the retry used the same API key",
             "2 keys were given (OPENROUTER_API_KEYS=k1,k2, ..._KEY_2)",
             quote="rotation")


def check_format(rep, run, label):
    if not runs_ok(rep, run, label):
        return
    data = run.data if isinstance(run.data, dict) else {}
    sol = data.get("solution")
    ok = len(run.ok_recs) == 1 and data.get("success") is True and \
        isinstance(sol, str) and solution_passes(sol)
    if ok:
        rep.check(f"{label}: converted and run", True)
    else:
        warn(rep, f"{label}: not converted",
             f"the model answered final_answer(answer=<the function>) in "
             f"that format; {len(run.ok_recs)} answer(s) used",
             quote="extract")


# --------------------------------------------------------------------------
# errors
# --------------------------------------------------------------------------

def closed_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def group_errors(ctx):
    rep = ctx.rep
    rep.section("errors")
    if not can_run(ctx, "errors", "errors"):
        return
    jobs = []
    agent = module_runnable(ctx.ws.dir, "agent_mbpp")
    swe = module_runnable(ctx.ws.dir, "agent_swebench")
    missing = os.path.join(ctx.tmp, "no_such_task.json")
    bad_json = os.path.join(ctx.tmp, "agent", "bad.json")
    os.makedirs(os.path.dirname(bad_json), exist_ok=True)
    with open(bad_json, "w") as fh:
        fh.write("{\"task_id\": 2, \"task_definition\": ")
    wrong = write_json(ctx, "agent/wrong_task.json", {"task_id": "abc"})
    if agent:
        jobs += [
            ("agent_mbpp: the task file does not exist", "agent",
             ("e_missing", missing, None)),
            ("agent_mbpp: the task file is not JSON", "agent",
             ("e_badjson", bad_json, None)),
            ("agent_mbpp: the task has the wrong fields", "agent",
             ("e_wrong", wrong, None)),
            ("agent_mbpp: nothing listens at --provider-url", "agent",
             ("e_down", None, f"http://127.0.0.1:{closed_port()}/v1")),
            ("agent_mbpp: the provider answers HTML, not JSON", "agent",
             ("e_garbled", None, None)),
        ]
    if swe:
        jobs.append(("agent_swebench: the task file does not exist",
                     "swe", ("e_swe", missing, None)))
    if ctx.sandbox is not None:
        bad_cfg = write_json(ctx, "cfg/bad.json", {
            "authorized_imports": "math", "max_memory_mb": "a lot",
            "max_execution_time_seconds": -3})
        jobs += [
            ("sandbox: the configuration file does not exist", "sandbox",
             [os.path.join(ctx.tmp, "no_such_config.json")]),
            ("sandbox: a configuration with wrong types", "sandbox",
             [bad_cfg]),
            ("sandbox: the MCP server command fails", "sandbox",
             ["--mcp-stdio", "python /nonexistent/42next_server.py",
              sandbox_config(ctx, "base")]),
        ]
    if not jobs:
        rep.skip("errors", "no agent module, no sandbox script (see files)")
        return

    def one(job):
        label, kind, arg = job
        if kind == "sandbox":
            return ctx.sandbox_run(arg, 'print("42N" + "-OK")', 40), None
        name, task, url = arg
        mode = "garbled" if name == "e_garbled" else "ok"
        run = run_agent(ctx, name, [FINAL], {"mode": mode}, 125,
                        module="agent_swebench" if kind == "swe" else
                        "agent_mbpp", url=url, task_path=task)
        return run.out, run

    results = parallel(one, jobs)
    for (label, kind, arg), (out, run) in zip(jobs, results):
        if kind == "sandbox":
            shown = "uv run sandbox " + " ".join(
                shlex.quote(a) for a in arg).replace(ctx.tmp + "/", "")
        else:
            mod = "agent_swebench" if kind == "swe" else "agent_mbpp"
            shown = f"python -m {mod} --task-file ... --provider-url ..."
        need = missing_module(ctx.ws.dir, out.all)
        if need:
            rep.skip(label, f"the program needs the module '{need}': run "
                            "uv sync in the project")
            continue
        if out.traceback or out.crashed:
            ko(rep, f"{label}: no crash", False, "crash", got=out.status(),
               detail=traceback_tail(out.all) + "\n" + shown)
            continue
        if out.timed_out:
            ko(rep, f"{label}: the program stops", False, "crash",
               got=out.status(), detail=tail(out.all, 3) + "\n" + shown)
            continue
        said = ERRORISH.search(fresh(ctx, out.all) if kind == "sandbox"
                               else out.all) is not None
        data = run.data if run is not None and isinstance(run.data, dict) \
            else None
        if data is not None and data.get("error"):
            said = True
        if kind == "sandbox" and "42N-OK" in out.all and \
                "no_such_config" in shown:
            warn(rep, f"{label}: the code ran anyway", tail(out.all, 2),
                 quote="crash")
            continue
        if not said:
            warn(rep, f"{label}: no error message ({out.status()})",
                 shown, quote="crash")
        else:
            rep.check(f"{label}: a clear error, no traceback", True)
        if run is not None and kind == "agent" and \
                arg[0] in ("e_down", "e_garbled"):
            if data is None:
                warn(rep, f"{label}: no solution.json written",
                     "the evaluation reads success / error from it",
                     quote="output")
            elif data.get("success") is not False:
                ko(rep, f"{label}: success is false", False, "success",
                   got=repr(data.get("success")))


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

ORDER = [("files", group_files), ("models", group_models),
         ("code", group_code), ("readme", group_readme),
         ("benchmark", group_benchmark), ("repo", group_repo),
         ("sandbox", group_sandbox), ("mcp", group_mcp),
         ("tools", group_tools), ("agent", group_agent),
         ("errors", group_errors)]
RUNTIME = {"sandbox", "mcp", "tools", "agent", "errors"}


def main():
    args = core.parse_args("Agent Smith tester", GROUPS)
    if not os.path.isdir(args.project):
        print(core.red(f"project directory not found: {args.project}"))
        return 2
    core.header("Agent Smith", args.project, subject="1.3",
                note="the sandbox, the MCP tools and the agent run in a "
                     "temporary copy, with a scripted model on 127.0.0.1: "
                     "no external API, no download",
                verbose=args.verbose)
    rep = core.Report(verbose=args.verbose)
    todo = [(g, f) for g, f in ORDER if core.selected(args, g)]
    with core.Workspace(args.project, keep=args.keep,
                        prefix="42next-smith-") as ws, \
            core.Workspace(args.project, prefix="42next-smith-src-",
                           source=ws) as src:
        ctx = Ctx(args, rep, ws, src)
        if any(g in RUNTIME for g, _ in todo):
            if os.name != "posix":
                ctx.runtime = "the programs are run on Linux / macOS / WSL"
            else:
                ctx.setup_runtime()
        try:
            run_groups(ctx, todo)
        finally:
            for srv in (ctx.provider, ctx.mcp_http):
                if srv is not None:
                    srv.server.shutdown()
                    srv.server.server_close()
    return rep.finish()


def run_groups(ctx, todo):
    """Run the groups at the same time, print them in the usual order."""
    def background(fn):
        sub = copy.copy(ctx)
        sub.rep = core.Recorder(ctx.rep.verbose)
        fn(sub)
        if sub.missing and not ctx.missing:
            ctx.missing = sub.missing
        return sub.rep

    workers = max(2, min(len(todo), 12))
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
