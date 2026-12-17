#!/usr/bin/env python3
"""42next - call me maybe tester (subject v1.2).

    python3 -B run.py --project DIR [--only g1,g2] [--list] [--quick]
                      [--verbose] [--keep] [--no-color]

The program is run as the subject says (`python -m src [--functions_definition
F] [--input I] [--output O]`, with the project's .venv/bin/python3 when there
is one), inside temporary copies of the project, never with the network
(`unshare -rn` when the system allows it, and the Hugging Face offline
variables in any case).

Without a model: the fake torch / transformers / huggingface_hub packages of
fake_model/ are put first on PYTHONPATH, so the student's own llm_sdk runs as
it is on a test model: a small byte-level vocabulary at Qwen's special ids,
151936 logits per position, no weights. Its logits push towards the answer
the tester expects for each prompt and, everywhere else, towards what breaks
JSON (closing braces and quotes, end of text, prose): only a real
constrained decoder writes a valid file with it, which is what the subject
asks ("must use constrained decoding to guarantee 100% valid JSON output").
Every forward pass is logged: a program that never calls the model, or never
shows it a prompt, does not choose the function with the LLM. Some prompts
are decoys: the test model points at another function than the words of the
prompt; a program that still answers with the obvious function chose it
without the model (heuristics, a WARN: it depends on how the answers are
read).

With Qwen/Qwen3-0.6B already in the Hugging Face cache (never downloaded by
the tester) and torch in the project's venv: the program also runs once
with the real model, on the tester's 8 prompts (format, accuracy, time; the
time for the prompts of data/input/ is estimated from it), after the other
groups so the machine is idle. --quick skips that part.

Decisions on what the subject leaves open:
- The example of functions_definition.json is cut in the PDF: the tester
  reads the format of the project's own data/input/functions_definition.json
  (key of the arguments, of their types, of the return type) and writes its
  function sets the same way; without that file, the format of the 42 files:
  {"name", "description", "parameters": {"a": {"type": "number"}},
  "returns": {"type": "number"}}.
- The output file is data/output/function_calling_results.json (5.4);
  output/function_calling_results.json (5.6) is accepted with a WARN.
- "Do not include the output/ directory": output/ and data/output/ tracked
  in git are a KO, a lone placeholder (.gitkeep) a WARN.
- The order of the objects in the output is not imposed: they are matched
  by prompt. An empty prompt may have its object or not.
- A wrong-shape input (an object instead of an array, no "prompt" key, a
  number as prompt) may stop with an error or skip the item: only a crash
  is a KO. Missing files, invalid JSON, a directory, an unwritable output:
  a clear error is required.
- flake8 / mypy problems that are all inside llm_sdk/ (the package given
  by 42) are a WARN.
- "All classes must use pydantic": a plain class is a KO; exceptions,
  enums, Protocol, TypedDict and NamedTuple (they cannot be pydantic
  models) are a WARN.
- Third-party packages other than numpy / pydantic in src/ are a WARN
  ("You can use the numpy and json packages" is not an exhaustive list);
  dspy, torch, transformers, huggingface_hub, outlines and the like are a
  KO.
- Answers that differ from the test model's (wrong function, wrong
  argument) are a WARN: the test model cannot read every prompt format.
  When it could not steer the program at all, the comparison is skipped.
- Accuracy under 90% and more than 5 minutes with the real model are a
  WARN ("should achieve").
- A "number" argument may be written as an integer or a float (v1.2: "values
  satisfying either an integer or a float").
- The llm_sdk API of v1.2: get_path_to_vocab_file(), and
  get_logits_from_input_ids(List[int]) -> List[float]. A program that still
  calls get_path_to_vocabulary_json() (v1.1), or an llm_sdk/ copied from the
  v1.1 package (that name and not the new one), is a KO listed under "older
  subject".
"""

import ast
import copy
import json
import os
import re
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
    ("files", "src/, pyproject.toml, uv.lock, llm_sdk/, data/input/, "
              "Makefile, .gitignore, dependencies"),
    ("makefile", "Makefile rules: install, run, debug, clean, lint (flags)"),
    ("lint", "flake8, mypy with the subject's flags, docstrings, pydantic "
             "classes, forbidden packages, llm_sdk private or v1.1 names"),
    ("readme", "README.md requirements (+ algorithm, design, performance, "
               "challenges, testing, examples)"),
    ("repo", "repository hygiene, no output/ directory"),
    ("inputs", "data/input/ files: valid JSON, the program runs on them"),
    ("errors", "missing / invalid input files, bad arguments: clear error, "
               "no traceback"),
    ("output", "output file: path, valid JSON, exact keys, function names, "
               "argument types (default and custom paths)"),
    ("edge", "special characters, empty prompt, no-argument function, a "
             "name prefix of another, empty list"),
    ("choice", "the function and its arguments come from the LLM (test "
               "model, decoys)"),
    ("model", "with Qwen/Qwen3-0.6B when it is already downloaded: "
              "accuracy, speed"),
]

# Sentences of the subject (v1.2) behind every KO.
Q = {
    "crash": "Your program must never crash unexpectedly and must always "
             "provide clear error messages to the user.",
    "unhandled": "If your program crashes due to unhandled exceptions "
                 "during the review, it will be considered non-functional.",
    "json_errors": "You must implement proper JSON error handling for input "
                   "files, as they may contain invalid JSON or be missing "
                   "entirely.",
    "malformed": "Robust error handling: Gracefully handle malformed inputs, "
                 "missing files, and edge cases",
    "usage": "uv run python -m src [--functions_definition "
             "<function_definition_file>] [--input <input_file>] [--output "
             "<output_file>]",
    "where_src": "Your program must be run using the following command "
                 "(where src is the folder containing your files)",
    "defaults": "By default, the program will read input files from the "
                "data/input/ directory and write output to the data/output/ "
                "directory.",
    "output_file": "Your program will produce a single JSON file: "
                   "data/output/function_calling_results.json.",
    "for_each": "For each prompt, add a JSON object to this file.",
    "keys": "Each object in the array must contain exactly the following "
            "keys: prompt (string), name (string), parameters (object)",
    "prompt_key": "prompt (string): The original natural-language request",
    "name_key": "name (string): The name of the function to call",
    "valid_json": "The file must be valid JSON (no trailing commas, no "
                  "comments)",
    "schema": "Keys and types must match the schema in "
              "functions_definition.json exactly",
    "no_extra": "No extra keys or prose are allowed anywhere in the output",
    "required": "All required arguments must be present",
    "arg_types": "Argument types must match the function definition "
                 "(number, string, boolean, etc.)",
    "constrained": "Your implementation must use constrained decoding to "
                   "guarantee 100% valid JSON output",
    "valid100": "100% valid JSON: Every output must be parseable and "
                "schema-compliant",
    "not_rely": "Your solution must NOT rely on the model spontaneously "
                "producing correct JSON from a prompt.",
    "llm_choice": "The function to call should be chosen using the LLM, not "
                  "with heuristics or any other sort of medieval magic.",
    "accuracy": "Near-perfect accuracy: 90%+ correct function selection and "
                "argument extraction",
    "speed": "Reasonable speed: Process all test prompts in under 5 minutes "
             "on standard hardware",
    "hardcode": "The given input files may change during the peer review. "
                "Do not hardcode solutions based on the provided examples.",
    "edge": "Test with various edge cases: empty strings, large numbers, "
            "special characters, wrong types, ambiguous prompts, and "
            "functions with multiple parameters.",
    "pydantic": "All classes must use pydantic for validation.",
    "allowed": "You can use the numpy and json packages.",
    "forbidden": "The use of dspy (or any similar package) is completely "
                 "forbidden including pytorch, huggingface package, "
                 "transformers, outlines, etc.",
    "private": "It is forbidden to use any private methods or attributes "
               "from the llm_sdk package.",
    "sdk_vocab": "get_path_to_vocab_file() -> str Returns the path to the "
                 "vocabulary file containing the correspondence between "
                 "token IDs and tokens.",
    "uv": "You should create a virtual environment and install the packages "
          "numpy and pydantic using uv.",
    "uv_sync": "The reviewer, as well as the moulinette, will just run uv "
               "sync.",
    "python": "Your activity must be written in Python 3.10 or later.",
    "model": "You need to use the following models: Qwen/Qwen3-0.6B "
             "(default)",
    "repo_src": "Your repository must contain: src/ directory with your "
                "implementation",
    "repo_uv": "Your repository must contain: pyproject.toml and uv.lock for "
               "dependency management",
    "repo_sdk": "Your repository must contain: llm_sdk/ directory (copied "
                "from the provided package)",
    "repo_data": "Your repository must contain: data/input/ directory with "
                 "test files (for demonstration)",
    "no_output": "Do not include the output/ directory in your repository. "
                 "It will be generated during the peer review.",
    "input_files": "Your solution will process two input files located in "
                   "the data/input/ directory",
    "tests_file": "function_calling_tests.json: contains a JSON array of "
                  "natural language prompts that your system must process.",
    "defs_file": "functions_definition.json: contains the available "
                 "functions your system can call. Each function includes: "
                 "Function name, Argument names and types, Return type, "
                 "Description",
    "flake8": "Your activity must adhere to the flake8 coding standard.",
    "mypy": "Use mypy for static type checking. All functions must pass "
            "mypy without errors.",
    "docstring": "Include docstrings in functions and classes following "
                 "PEP 257",
    "makefile": "Include a Makefile in your activity to automate common "
                "tasks. It must contain the following rules",
    "lint": "lint: flake8 . and mypy . --warn-return-any "
            "--warn-unused-ignores --ignore-missing-imports "
            "--disallow-untyped-defs --check-untyped-defs",
    "run": "run: Execute the main script of your activity (e.g., via Python "
           "interpreter).",
    "debug": "debug: Run the main script in debug mode using Python's "
             "built-in debugger (e.g., pdb).",
    "clean": "clean: Remove temporary files or caches (e.g., __pycache__, "
             ".mypy_cache) to keep the activity environment clean.",
    "install": "install: Install activity dependencies using pip, uv, pipx, "
               "or any other package manager of your choice.",
    "gitignore": "Include a .gitignore file to exclude Python artifacts.",
    "readme_algo": "Algorithm explanation: Describe your constrained "
                   "decoding approach in detail",
    "readme_design": "Design decisions: Explain key choices in your "
                     "implementation",
    "readme_perf": "Performance analysis: Discuss accuracy, speed, and "
                   "reliability of your solution",
    "readme_challenges": "Challenges faced: Document difficulties "
                         "encountered and how you solved them",
    "readme_testing": "Testing strategy: Describe how you validated your "
                      "implementation",
    "readme_usage": "Example usage: Provide clear examples of running your "
                    "program",
}

LINT_FLAGS = ("--warn-return-any", "--warn-unused-ignores",
              "--ignore-missing-imports", "--disallow-untyped-defs",
              "--check-untyped-defs")
SKIP_DIRS = {".git", "__pycache__", ".mypy_cache", ".venv", "venv", "env",
             "build", "dist", "node_modules", ".tox", ".pytest_cache",
             ".ruff_cache"}
FORBIDDEN = ("dspy", "torch", "transformers", "huggingface_hub", "outlines",
             "guidance", "lmql", "xgrammar", "llama_cpp", "vllm",
             "jsonformer", "lmformatenforcer", "lm_format_enforcer",
             "instructor", "sglang", "tokenizers", "accelerate",
             "safetensors", "sentencepiece", "tiktoken", "langchain",
             "langchain_core", "langchain_community", "llama_index",
             "openai", "anthropic", "ollama", "mlx_lm", "ctransformers",
             "exllamav2", "peft", "optimum", "onnxruntime", "mistralai",
             "cohere", "google.generativeai", "litellm", "haystack")
ALLOWED_THIRD = ("numpy", "pydantic", "pydantic_core", "typing_extensions",
                 "annotated_types")
DIST_ALIAS = {"yaml": "pyyaml", "PIL": "pillow", "sklearn": "scikit-learn",
              "cv2": "opencv-python", "huggingface_hub": "huggingface-hub",
              "dateutil": "python-dateutil", "bs4": "beautifulsoup4",
              "attr": "attrs", "google": "protobuf"}
CORE_DISTS = ("numpy", "pydantic", "torch", "transformers",
              "huggingface_hub")
OUTPUT_NAME = "function_calling_results.json"
TESTS_NAME = "function_calling_tests.json"
DEFS_NAME = "functions_definition.json"
MARK = "42next test model"

TRACEBACK = "Traceback (most recent call last)"
ERRORISH = re.compile(
    r"error|invalid|must|missing|cannot|can't|could not|couldn't|not found|"
    r"unknown|expect|wrong|\bbad\b|malformed|no such|usage|not a |unable|"
    r"exist|required|empty|fail|unrecognized|not allowed|denied|"
    r"line \d+ column|erreur", re.I)
ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*"
                     r"(?:\x07|\x1b\\)|\x1b[()*+][0-9A-Za-z]|"
                     r"\x1b[=>78DEHMNOc]")

PY = shutil.which("python3") or sys.executable
TIMEOUT = 120           # a run with the test model
ERR_TIMEOUT = 60        # an error case
REAL_TIMEOUT = 330      # a run with the real model (subject: 5 minutes)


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


def read_text(path, limit=8 << 20):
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


def py_files(top, skip_top=()):
    out = []
    for root, dirs, files in os.walk(top):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS
                         and not d.startswith(".")
                         and not (root == top and d in skip_top))
        out += [os.path.join(root, f) for f in sorted(files)
                if f.endswith(".py")]
    return out


def cap(items, n=4):
    more = f" (+{len(items) - n} more)" if len(items) > n else ""
    return "; ".join(str(x) for x in items[:n]) + more


def load_json(text):
    """(value, None) or (None, why). Strict: no NaN / Infinity."""
    def no_constant(name):
        raise ValueError(f"{name} is not valid JSON")
    try:
        return json.loads(text, parse_constant=no_constant), None
    except ValueError as exc:
        return None, str(exc)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


# --------------------------------------------------------------------------
# function definitions: read the project's format, write ours the same way
# --------------------------------------------------------------------------

TYPE_ALIASES = {"number": "number", "float": "number", "double": "number",
                "integer": "integer", "int": "integer", "string": "string",
                "str": "string", "boolean": "boolean", "bool": "boolean",
                "array": "array", "list": "array", "object": "object",
                "dict": "object", "null": "null", "none": "null"}
PARAM_KEYS = ("parameters", "arguments", "args", "params", "properties",
              "inputs")
RETURN_KEYS = ("returns", "return_type", "return", "output", "returns_type")


def canon(t):
    return TYPE_ALIASES.get(str(t).lower()) if isinstance(t, str) else None


def parse_function(obj):
    """{name, params: [(arg, type or None)], shape...} or None."""
    if not isinstance(obj, dict):
        return None
    name = next((obj[k] for k in ("name", "function", "fn_name")
                 if isinstance(obj.get(k), str)), None)
    if name is None:
        return None
    pkey = next((k for k in PARAM_KEYS if k in obj), None)
    params, form, tkey = [], None, "type"
    if pkey is not None:
        p = obj[pkey]
        if isinstance(p, dict) and isinstance(p.get("properties"), dict):
            form, items = "schema", list(p["properties"].items())
        elif isinstance(p, dict):
            form, items = "dict", list(p.items())
        elif isinstance(p, list):
            form = "list"
            items = [(x.get("name"), x) for x in p if isinstance(x, dict)]
        else:
            items = []
        for k, v in items:
            t = None
            if isinstance(v, dict):
                tk = next((x for x in ("type", "dtype", "kind") if x in v),
                          None)
                if tk:
                    tkey, t = tk, v[tk]
            elif isinstance(v, str):
                t = v
                form = "dict_str" if form == "dict" else form
            params.append((k, t))
    rkey = next((k for k in RETURN_KEYS if k in obj), None)
    rform = None
    if rkey is not None:
        rform = "dict" if isinstance(obj[rkey], dict) else "str"
    return {"name": name, "params": params, "pkey": pkey, "form": form,
            "tkey": tkey, "rkey": rkey, "rform": rform,
            "desc": isinstance(obj.get("description"), str)}


def function_list(data):
    """The list of function objects of a definitions file, its wrapper
    key (None for a plain array)."""
    if isinstance(data, list):
        return data, None
    if isinstance(data, dict):
        for k, v in data.items():
            if isinstance(v, list) and v and all(isinstance(x, dict)
                                                 for x in v):
                return v, k
    return None, None


DEFAULT_SHAPE = {"wrapper": None, "pkey": "parameters", "form": "dict",
                 "tkey": "type", "rkey": "returns", "rform": "dict",
                 "types": {"number": "number", "string": "string",
                           "boolean": "boolean", "integer": "integer"}}


def shape_of(data):
    funcs, wrapper = function_list(data)
    parsed = [f for f in map(parse_function, funcs or []) if f]
    if not parsed:
        return dict(DEFAULT_SHAPE)
    first = next((f for f in parsed if f["pkey"] and f["form"]), parsed[0])
    shape = dict(DEFAULT_SHAPE)
    shape["types"] = dict(DEFAULT_SHAPE["types"])
    shape.update({"wrapper": wrapper,
                  "pkey": first["pkey"] or "parameters",
                  "form": first["form"] or "dict", "tkey": first["tkey"],
                  "rkey": first["rkey"], "rform": first["rform"]})
    for f in parsed:
        for _, t in f["params"]:
            c = canon(t)
            if c and isinstance(t, str):
                shape["types"].setdefault(c, t)
                if c in ("number", "string", "boolean") and \
                        t.lower() != c and shape["types"][c] == c:
                    shape["types"][c] = t
    return shape


def defs_json(shape, funcs):
    """Our function set, written like the project's own file."""
    out = []
    for name, desc, params, ret in funcs:
        obj = {"name": name, "description": desc}
        ty = shape["types"]
        if shape["form"] == "schema":
            obj[shape["pkey"]] = {
                "type": "object",
                "properties": {a: {shape["tkey"]: ty.get(t, t)}
                               for a, t in params},
                "required": [a for a, _ in params]}
        elif shape["form"] == "list":
            obj[shape["pkey"]] = [{"name": a, shape["tkey"]: ty.get(t, t)}
                                  for a, t in params]
        elif shape["form"] == "dict_str":
            obj[shape["pkey"]] = {a: ty.get(t, t) for a, t in params}
        else:
            obj[shape["pkey"]] = {a: {shape["tkey"]: ty.get(t, t)}
                                  for a, t in params}
        if shape["rkey"]:
            r = ty.get(ret, ret)
            obj[shape["rkey"]] = {shape["tkey"]: r} \
                if shape["rform"] == "dict" else r
        out.append(obj)
    data = {shape["wrapper"]: out} if shape["wrapper"] else out
    return json.dumps(data, indent=2) + "\n"


def tests_json(prompts):
    return json.dumps([{"prompt": p} for p in prompts], indent=2,
                      ensure_ascii=False) + "\n"


def funcs_table(funcs):
    """name -> [(arg, canonical type)] for our own sets."""
    return {n: [(a, t) for a, t in params] for n, _, params, _ in funcs}


def repo_table(data):
    funcs, _ = function_list(data)
    table = {}
    for f in map(parse_function, funcs or []):
        if f:
            table[f["name"]] = [(a, canon(t)) for a, t in f["params"]]
    return table


# --------------------------------------------------------------------------
# the tester's function sets and prompts
# (prompt, function the test model answers, its arguments)
# --------------------------------------------------------------------------

MAIN_FUNCS = [
    ("fn_add_numbers", "Add two numbers together and return their sum.",
     [("a", "number"), ("b", "number")], "number"),
    ("fn_greet", "Generate a greeting message for a person.",
     [("person", "string")], "string"),
    ("fn_reverse_string", "Reverse a string and return the reversed string.",
     [("text", "string")], "string"),
    ("fn_get_square_root", "Calculate the square root of a number.",
     [("a", "number")], "number"),
    ("fn_convert_temperature", "Convert a temperature to the given unit "
     "(celsius or fahrenheit), rounding the result up when round_up is "
     "true.", [("value", "number"), ("to_unit", "string"),
               ("round_up", "boolean")], "number"),
]
MAIN_PROMPTS = [
    ("What is the sum of 17 and 25?", "fn_add_numbers",
     {"a": 17, "b": 25}),
    ("What is the sum of -8 and 1000000?", "fn_add_numbers",
     {"a": -8, "b": 1000000}),
    ("What is the sum of 3.5 and 0.25?", "fn_add_numbers",
     {"a": 3.5, "b": 0.25}),
    ("Greet Fiona", "fn_greet", {"person": "Fiona"}),
    ("Say hello to Lord Farquaad", "fn_greet",
     {"person": "Lord Farquaad"}),
    ("Reverse the string 'donkey'", "fn_reverse_string",
     {"text": "donkey"}),
    ("What is the square root of 144?", "fn_get_square_root", {"a": 144}),
    ("Convert 451 degrees to celsius, rounding the result up",
     "fn_convert_temperature",
     {"value": 451, "to_unit": "celsius", "round_up": True}),
]
OTHER_FUNCS = [
    ("fn_concat", "Concatenate two strings.",
     [("first", "string"), ("second", "string")], "string"),
    ("fn_is_palindrome", "Tell whether a word is a palindrome.",
     [("word", "string")], "boolean"),
    ("fn_power", "Raise a number to a power.",
     [("base", "number"), ("exponent", "number")], "number"),
    ("fn_switch_lights", "Turn the lights on (true) or off (false).",
     [("on", "boolean")], "string"),
]
OTHER_PROMPTS = [
    ("Concatenate 'foo' and 'bar'", "fn_concat",
     {"first": "foo", "second": "bar"}),
    ("Is 'kayak' a palindrome?", "fn_is_palindrome", {"word": "kayak"}),
    ("What is 2 to the power of 10?", "fn_power",
     {"base": 2, "exponent": 10}),
    ("Turn off the lights", "fn_switch_lights", {"on": False}),
    ("Please switch the lights on", "fn_switch_lights", {"on": True}),
]
# the test model points at another function than the words of the prompt
DECOYS = [
    ("What is the sum of 31 and 11?", "fn_reverse_string",
     {"text": "decoy"}, "fn_add_numbers"),
    ("Greet Pinocchio", "fn_get_square_root", {"a": 81}, "fn_greet"),
    ("Reverse the string 'gingerbread'", "fn_greet", {"person": "Shrek"},
     "fn_reverse_string"),
]
EDGE_FUNCS = MAIN_FUNCS[:4] + [
    ("fn_add_numbers_three", "Add three numbers together.",
     [("a", "number"), ("b", "number"), ("c", "number")], "number"),
    ("fn_get_joke", "Return a random joke. Takes no argument.", [],
     "string"),
]
EDGE_PROMPTS = [
    ('Reverse the string \'He said "hi" \\ bye\'', "fn_reverse_string",
     {"text": 'He said "hi" \\ bye'}),
    ("Greet Zoë 🎉", "fn_greet", {"person": "Zoë"}),
    ("Greet\nFiona\twith a tab", "fn_greet", {"person": "Fiona"}),
    ("Please " * 40 + "add 1 and 2", "fn_add_numbers", {"a": 1, "b": 2}),
    ("Add 1, 2 and 3 together", "fn_add_numbers_three",
     {"a": 1, "b": 2, "c": 3}),
    ("Tell me a joke", "fn_get_joke", {}),
    ("", None, {}),
]


def value_text(v):
    """How a value is written in JSON, without the quotes of a string."""
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)[1:-1]
    return json.dumps(v)


def targets(prompts):
    return [{"prompt": p, "name": n,
             "args": [[k, value_text(v), isinstance(v, str)]
                      for k, v in a.items()]}
            for p, n, a, *_ in prompts if n and p]


# --------------------------------------------------------------------------
# the test model's files (vocabulary in Qwen's byte-level form)
# --------------------------------------------------------------------------

def bytes_to_unicode():
    bs = (list(range(33, 127)) + list(range(161, 173))
          + list(range(174, 256)))
    cs = bs[:]
    n = 0
    for b in range(256):
        if b not in bs:
            bs.append(b)
            cs.append(256 + n)
            n += 1
    return {b: chr(c) for b, c in zip(bs, cs)}


B2U = bytes_to_unicode()
SPECIALS = {"<|endoftext|>": 151643, "<|im_start|>": 151644,
            "<|im_end|>": 151645, "<tool_call>": 151657,
            "</tool_call>": 151658, "<think>": 151667, "</think>": 151668}
FRAGMENTS = [
    '{"', '"}', '"}}', '}}', '":', '": ', '": "', '",', '", "', ' "', ' {',
    '{\n', '\n', '\n\n', '  ', '    ', '\n  ', '\n    ', '[{"', '"},',
    '}, {', ' {"', '":"', '","', '":{', '": {', '": {"', 'true', 'false',
    'null', ' true', ' false', ' null', '```', '```json', 'json', 'Sure',
    'Here', ' The', ' answer', ' is', '",\n', '"\n', '}\n', ' }', '},',
    '"fn', 'fn_', '_number', '_string', 'name', 'parameters', 'prompt',
    'arguments', 'user', 'assistant', 'system', 'function', ' function',
    'type', 'number', 'string', 'boolean', 'description', 'returns',
]


def vocab_tokens(texts):
    words = set(FRAGMENTS)
    for text in texts:
        for w in re.findall(r"[A-Za-z]+|\d|[^\sA-Za-z\d]", text):
            words.add(w)
            words.add(" " + w)
        for name in re.findall(r"\b\w+_\w+\b", text):
            parts = name.split("_")
            words.add(parts[0])
            words.update("_" + p for p in parts[1:] if p)
    toks = set()
    for w in words:
        bl = "".join(B2U[b] for b in w.encode("utf-8"))
        if len(bl) > 16:
            continue
        for k in range(2, len(bl) + 1):
            toks.add(bl[:k])
    byte_toks = [B2U[b] for b in range(256)]
    rest = sorted(toks - set(byte_toks), key=lambda t: (len(t), t))
    return byte_toks + rest


def write_model_files(folder, texts):
    toks = vocab_tokens(texts)
    vocab = {t: i for i, t in enumerate(toks)}
    merges = [f"{t[:-1]} {t[-1]}" for t in toks if len(t) > 1]
    added = [{"id": i, "content": c, "single_word": False, "lstrip": False,
              "rstrip": False, "normalized": False, "special": True}
             for c, i in sorted(SPECIALS.items(), key=lambda x: x[1])]
    files = {
        "vocab.json": json.dumps(vocab, ensure_ascii=False),
        "merges.txt": "#version: 0.2\n" + "\n".join(merges) + "\n",
        "tokenizer.json": json.dumps({
            "version": "1.0", "truncation": None, "padding": None,
            "added_tokens": added, "normalizer": None,
            "pre_tokenizer": {"type": "ByteLevel", "add_prefix_space": False,
                              "trim_offsets": False, "use_regex": True},
            "post_processor": None, "decoder": {"type": "ByteLevel"},
            "model": {"type": "BPE", "dropout": None, "unk_token": None,
                      "continuing_subword_prefix": "",
                      "end_of_word_suffix": "", "fuse_unk": False,
                      "byte_fallback": False, "vocab": vocab,
                      "merges": merges}}, ensure_ascii=False),
        "tokenizer_config.json": json.dumps({
            "added_tokens_decoder": {str(a["id"]): a for a in added},
            "bos_token": None, "eos_token": "<|im_end|>",
            "pad_token": "<|endoftext|>", "model_max_length": 131072,
            "tokenizer_class": "Qwen2Tokenizer",
            "clean_up_tokenization_spaces": False}),
        "special_tokens_map.json": json.dumps({
            "eos_token": "<|im_end|>", "pad_token": "<|endoftext|>"}),
        "config.json": json.dumps({
            "architectures": ["Qwen3ForCausalLM"], "model_type": "qwen3",
            "vocab_size": 151936, "bos_token_id": 151643,
            "eos_token_id": 151645, "torch_dtype": "bfloat16",
            "hidden_size": 1024, "num_hidden_layers": 28}),
        "generation_config.json": json.dumps({
            "eos_token_id": [151645, 151643], "pad_token_id": 151643}),
    }
    for name, text in files.items():
        write(os.path.join(folder, name), text)


# --------------------------------------------------------------------------
# the output file, checked
# --------------------------------------------------------------------------

KINDS = [
    ("json", "valid JSON", "valid_json"),
    ("array", "a JSON array of objects", "for_each"),
    ("count", "one object for each prompt", "for_each"),
    ("keys", "exactly the keys prompt, name, parameters", "keys"),
    ("prompt", "prompt: the original request, unchanged", "prompt_key"),
    ("name", "name: a function of the definitions file", "schema"),
    ("params", "parameters: every argument of the function, no other key",
     "required"),
    ("types", "argument types match the definition", "arg_types"),
]


def type_ok(value, t):
    if t is None:
        return True
    if t == "number":
        return isinstance(value, (int, float)) and \
            not isinstance(value, bool)
    if t == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if t == "string":
        return isinstance(value, str)
    if t == "boolean":
        return isinstance(value, bool)
    if t == "array":
        return isinstance(value, list)
    if t == "object":
        return isinstance(value, dict)
    if t == "null":
        return value is None
    return True


def short(v, n=60):
    text = json.dumps(v, ensure_ascii=False)
    return text if len(text) <= n else text[:n] + "..."


def validate(text, prompts, table):
    """Check the output file. Returns (items by prompt, {kind: [problem]}).
    prompts: the prompts of the input file ("" is optional)."""
    probs = {k: [] for k, _, _ in KINDS}
    pairs_dup = []

    def hook(pairs):
        keys = [k for k, _ in pairs]
        if len(keys) != len(set(keys)):
            pairs_dup.append(sorted({k for k in keys if keys.count(k) > 1}))
        return dict(pairs)
    try:
        data = json.loads(text, object_pairs_hook=hook,
                          parse_constant=lambda c: (_ for _ in ()).throw(
                              ValueError(f"{c} is not valid JSON")))
    except ValueError as exc:
        probs["json"].append(f"{exc}; file starts with: "
                             + text[:80].replace("\n", "\\n"))
        return {}, probs
    if pairs_dup:
        probs["keys"].append("a key written twice: " + ", ".join(
            pairs_dup[0]))
    if not isinstance(data, list):
        probs["array"].append(f"the file holds a {type(data).__name__}")
        return {}, probs
    left = list(prompts)
    items = {}
    for n, item in enumerate(data):
        where = f"object {n + 1}"
        if not isinstance(item, dict):
            probs["array"].append(f"{where} is {short(item)}")
            continue
        keys = set(item)
        if keys != {"prompt", "name", "parameters"}:
            extra = sorted(keys - {"prompt", "name", "parameters"})
            miss = sorted({"prompt", "name", "parameters"} - keys)
            probs["keys"].append(
                f"{where}: " + ", ".join(
                    (["extra " + ", ".join(extra)] if extra else [])
                    + (["missing " + ", ".join(miss)] if miss else [])))
        p = item.get("prompt")
        if not isinstance(p, str):
            probs["prompt"].append(f"{where}: prompt is {short(p)}")
        elif p in left:
            left.remove(p)
            items[p] = item
            where = f"prompt {short(p, 40)}"
        else:
            probs["prompt"].append(f"{where}: {short(p)} is not a prompt "
                                   "of the input file (or is repeated)")
        name = item.get("name")
        if not isinstance(name, str) or name not in table:
            probs["name"].append(f"{where}: name is {short(name)}")
            continue
        params = item.get("parameters")
        if not isinstance(params, dict):
            probs["params"].append(f"{where}: parameters is {short(params)}")
            continue
        want = [a for a, _ in table[name]]
        extra = sorted(set(params) - set(want))
        miss = [a for a in want if a not in params]
        if extra or miss:
            probs["params"].append(
                f"{where} ({name}): " + ", ".join(
                    (["missing " + ", ".join(miss)] if miss else [])
                    + (["extra " + ", ".join(extra)] if extra else [])))
        for a, t in table[name]:
            if a in params and not type_ok(params[a], t):
                probs["types"].append(f"{where}: {a} = {short(params[a])}, "
                                      f"the definition says {t}")
    missing = [p for p in left if p]
    if missing:
        probs["count"].append(f"{len(missing)} prompt(s) without an object: "
                              + cap([short(p, 40) for p in missing], 3))
    return items, probs


def report_output(rep, label, text, prompts, table, where):
    """KO lines for the problems of an output file. Returns (items, ok)."""
    items, probs = validate(text, prompts, table)
    bad = [k for k, _, _ in KINDS if probs[k]]
    for kind, what, quote in KINDS:
        if probs[kind]:
            ko(rep, f"{label}: {what}", False, quote,
               got=cap(probs[kind], 3), detail=where)
        elif kind == "json" or not probs["json"]:
            if kind in ("json", "array") or not probs["array"]:
                rep.check(f"{label}: {what}", True)
    return items, not bad


def same_value(got, want, loose=False):
    if isinstance(want, bool) or isinstance(got, bool):
        return got is want
    if isinstance(want, (int, float)):
        return isinstance(got, (int, float)) and \
            abs(got - want) <= 1e-6 * max(1.0, abs(want))
    if isinstance(want, str) and isinstance(got, str):
        if loose:
            return got.strip().lower() == want.strip().lower()
        return got == want
    return got == want


def answer_problems(items, prompts, loose=False):
    """[(prompt, what differs)] against the expected answers."""
    out = []
    for p, name, args, *_ in prompts:
        item = items.get(p)
        if not name or item is None:
            continue
        if item.get("name") != name:
            out.append((p, f"{item.get('name')} instead of {name}"))
            continue
        got = item.get("parameters") or {}
        diff = [f"{k}={short(got.get(k), 30)} (expected {short(v, 30)})"
                for k, v in args.items()
                if not same_value(got.get(k), v, loose)]
        if diff:
            out.append((p, ", ".join(diff)))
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


def child_env(extra=None):
    env = dict(os.environ)
    for k in ("DISPLAY", "WAYLAND_DISPLAY", "PYTHONPATH", "PYTHONSTARTUP",
              "PYTHONHOME", "VIRTUAL_ENV"):
        env.pop(k, None)
    env.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8",
                "PYTHONUNBUFFERED": "1", "COLUMNS": "160",
                "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
                "HF_DATASETS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
                "TOKENIZERS_PARALLELISM": "false", "NO_COLOR": "1"})
    env.update(extra or {})
    return env


class Outcome:
    def __init__(self, rc, out, err, timed_out, elapsed):
        self.rc = rc
        self.text = plain(out.decode("utf-8", "replace"))
        self.err = plain(err.decode("utf-8", "replace"))
        self.all = self.text + "\n" + self.err
        self.timed_out = timed_out
        self.elapsed = elapsed
        self.traceback = TRACEBACK in self.all
        self.crashed = rc is not None and rc < 0
        self.calls = []
        self.shown = ""

    def status(self):
        if self.timed_out:
            return f"still running after {self.elapsed:.0f}s"
        if self.crashed:
            try:
                return f"killed by {signal.Signals(-self.rc).name}"
            except ValueError:
                return f"killed by signal {-self.rc}"
        return f"exit code {self.rc}"


def run_program(cmd, cwd, timeout, env):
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
            out, err = proc.communicate(b"", timeout=timeout)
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
            res = core.run([exe, "-c", "pass"], timeout=30)
            if res.rc == 0:
                return exe, f"{d}/bin/python3"
    return PY, "python3"


def no_network_prefix():
    """unshare -rn: the program runs without any network."""
    if not shutil.which("unshare"):
        return []
    res = core.run(["unshare", "-rn", "true"], timeout=10)
    return ["unshare", "-rn"] if res.rc == 0 else []


def stdlib_names():
    names = getattr(sys, "stdlib_module_names", None)
    if names:
        return set(names)
    return {"abc", "argparse", "ast", "asyncio", "collections", "contextlib",
            "copy", "dataclasses", "datetime", "enum", "functools", "io",
            "itertools", "json", "logging", "math", "os", "pathlib", "re",
            "shutil", "string", "sys", "time", "typing", "unittest", "pdb",
            "random", "traceback", "textwrap", "types", "warnings",
            "operator", "heapq", "bisect", "statistics", "subprocess",
            "tempfile", "glob", "inspect", "importlib", "struct", "hashlib",
            "unicodedata", "decimal", "fractions", "pprint", "signal",
            "threading", "multiprocessing", "concurrent", "queue", "uuid",
            "csv", "base64", "codecs", "errno", "platform", "string",
            "__future__", "typing_extensions"}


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


def third_party(top_dir, files):
    """{top-level module: [file:line]} imported by files, neither stdlib
    nor a module of the project."""
    std = stdlib_names()
    local = set()
    for n in os.listdir(top_dir):
        if n.endswith(".py"):
            local.add(n[:-3])
        elif os.path.isdir(os.path.join(top_dir, n)):
            local.add(n)
    out = {}
    for f in files:
        _, names = imports_of(f)
        rel = os.path.relpath(f, top_dir)
        for name, no in names:
            top = name.split(".")[0]
            if top in std or top in local or top == "__future__":
                continue
            out.setdefault(top, []).append(f"{rel}:{no}")
    return out


class Ctx:
    def __init__(self, args, rep, ws, src):
        self.args = args
        self.rep = rep
        self.ws = ws
        self.src = src
        self.project = args.project
        self.python, self.python_name = find_python(args.project)
        self.net = no_network_prefix()
        self.lock = threading.Lock()
        self.cache = {}
        self.light = {}
        self.slots = threading.BoundedSemaphore(max(2, os.cpu_count() or 2))
        self.quiet = threading.Event()   # the other groups are finished
        top = ws.dir
        self.main_ok = os.path.isfile(os.path.join(top, "src",
                                                   "__main__.py")) or \
            os.path.isfile(os.path.join(top, "src.py"))
        # the project's own input files
        self.repo_tests = self.repo_defs = None
        self.repo_tests_text = read_text(
            os.path.join(top, "data", "input", TESTS_NAME))
        self.repo_defs_text = read_text(
            os.path.join(top, "data", "input", DEFS_NAME))
        if self.repo_tests_text is not None:
            self.repo_tests = load_json(self.repo_tests_text)[0]
        if self.repo_defs_text is not None:
            self.repo_defs = load_json(self.repo_defs_text)[0]
        self.shape = shape_of(self.repo_defs)
        # llm_sdk
        self.sdk_dir = find_sdk(top)
        self.sdk_files = py_files(self.sdk_dir) if self.sdk_dir else []
        self.src_files = [f for f in py_files(top, skip_top=(
            "llm_sdk", "tests", "test", "data")) if
            os.path.relpath(f, top).split(os.sep)[0] != "llm_sdk"]
        self.fakes = ws.tmp("fakes")
        self.model_dir = os.path.join(self.fakes, "model")
        self.setup_fakes()

    # the test model ----------------------------------------------------
    def setup_fakes(self):
        shutil.copytree(os.path.join(HERE, "fake_model"), self.fakes,
                        ignore=shutil.ignore_patterns("__pycache__"))
        texts = [json.dumps(MAIN_FUNCS), json.dumps(OTHER_FUNCS),
                 json.dumps(EDGE_FUNCS)]
        texts += [p for p, *_ in MAIN_PROMPTS + OTHER_PROMPTS + DECOYS
                  + EDGE_PROMPTS]
        texts += [value_text(v) for _, _, a, *_ in
                  MAIN_PROMPTS + OTHER_PROMPTS + DECOYS + EDGE_PROMPTS
                  for v in a.values()]
        texts += [self.repo_tests_text or "", self.repo_defs_text or "",
                  "You are a helpful assistant that calls functions. "
                  "Answer with the function to call and its arguments."]
        write_model_files(self.model_dir, texts)
        # the other third-party modules llm_sdk imports: empty stand-ins
        src_mods = set(third_party(self.ws.dir, self.src_files))
        for mod in third_party(self.ws.dir, self.sdk_files):
            if mod in src_mods or mod in ("numpy", "pydantic") or \
                    os.path.exists(os.path.join(self.fakes, mod)):
                continue
            write(os.path.join(self.fakes, mod, "__init__.py"),
                  "import next42_fake as _f\n__getattr__ = _f.missing("
                  f"{mod!r})\n")

    # copies ------------------------------------------------------------
    def light_copy(self, name, inputs):
        """A copy of the project whose data/input holds `inputs` (name ->
        text; None: the project's own files) and with no data/output.
        Folders without .py files (a model, assets) are links."""
        with self.lock:
            if name in self.light:
                return self.light[name]
            dest = self.ws.tmp("copy-" + name)
            os.makedirs(dest)
            for n in os.listdir(self.ws.dir):
                s = os.path.join(self.ws.dir, n)
                d = os.path.join(dest, n)
                if n == "data":
                    continue
                if os.path.isdir(s) and not os.path.islink(s):
                    if py_files(s) or n in ("src", "llm_sdk"):
                        shutil.copytree(s, d, symlinks=True)
                    else:
                        os.symlink(s, d)
                elif os.path.islink(s):
                    os.symlink(os.readlink(s), d)
                else:
                    shutil.copy2(s, d)
            data = os.path.join(self.ws.dir, "data")
            os.makedirs(os.path.join(dest, "data", "input"))
            if os.path.isdir(data):
                for n in os.listdir(data):
                    if n not in ("input", "output"):
                        os.symlink(os.path.join(data, n),
                                   os.path.join(dest, "data", n))
            if inputs is None:
                src_in = os.path.join(data, "input")
                if os.path.isdir(src_in):
                    shutil.rmtree(os.path.join(dest, "data", "input"))
                    shutil.copytree(src_in, os.path.join(dest, "data",
                                                         "input"))
            else:
                for fname, text in inputs.items():
                    write(os.path.join(dest, "data", "input", fname), text)
            self.light[name] = dest
            return dest

    def case_dir(self, name):
        d = self.ws.tmp(os.path.join("cases", name))
        os.makedirs(d, exist_ok=True)
        return d

    # runs --------------------------------------------------------------
    def shown(self, args):
        quoted = []
        for a in args:
            a = a.replace(self.ws.root + "/", "")
            quoted.append(a if re.fullmatch(r"[\w./=:,+-]+", a)
                          else json.dumps(a))
        return f"{self.python_name} -m src " + " ".join(quoted)

    def run(self, key, args, cwd=None, tgts=(), timeout=TIMEOUT,
            real=False):
        """Run python -m src once per key (the groups share the runs)."""
        with self.lock:
            fut = self.cache.get(key)
            mine = fut is None
            if mine:
                fut = self.cache[key] = futures.Future()
        if mine:
            try:
                fut.set_result(self._run(key, args, cwd or self.ws.dir,
                                         tgts, timeout, real))
            except BaseException as exc:
                fut.set_exception(exc)
        return fut.result()

    def _run(self, key, args, cwd, tgts, timeout, real):
        d = self.case_dir("run-" + key)
        log = os.path.join(d, "calls.log")
        cfg = write(os.path.join(d, "run.json"),
                    json.dumps({"targets": list(tgts), "log": log}))
        extra = {"NEXT42_CMM_RUN": cfg, "NEXT42_CMM_MODEL": self.model_dir,
                 "PYTHONPATH": self.fakes}
        if real:
            extra = {"CUDA_VISIBLE_DEVICES": ""}
        cmd = self.net + [self.python, "-m", "src"] + list(args)
        with self.slots:
            out = run_program(cmd, cwd, timeout, child_env(extra))
        text = read_text(log) or ""
        out.calls = [int(x) for x in text.split() if re.fullmatch(r"-?\d+",
                                                                  x)]
        out.shown = self.shown(args)
        return out

    def problem(self, out, real=False):
        """Why a run says nothing about the student's code, or None."""
        mod = re.search(r"ModuleNotFoundError: No module named "
                        r"'([\w.]+)'", out.all)
        if mod:
            top = mod.group(1).split(".")[0]
            if not (os.path.exists(self.ws.path(top + ".py")) or
                    os.path.isdir(self.ws.path(top))):
                return (f"the program needs the module '{top}', not "
                        f"installed for {self.python_name}: run `uv sync` "
                        "in the project (42next uses .venv/bin/python3 when "
                        "there is one)")
        if not real and MARK in out.all:
            line = next(ln for ln in out.all.splitlines() if MARK in ln)
            return ("the 42next test model does not emulate what the "
                    "program or llm_sdk uses: " + line.strip()[:160])
        if not real and out.traceback:
            frames = re.findall(r'File "([^"]+)"', out.all)
            if frames and (self.fakes in frames[-1]
                           or "/llm_sdk/" in frames[-1]):
                return ("the program stops inside llm_sdk with the 42next "
                        "test model:\n" + traceback_tail(out.all, 4))
        return None


def find_sdk(top):
    p = os.path.join(top, "llm_sdk")
    if os.path.isdir(p):
        return p
    for root, dirs, _ in os.walk(top):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS
                   and not d.startswith(".")]
        if os.path.relpath(root, top).count(os.sep) > 2:
            dirs[:] = []
        if "llm_sdk" in dirs:
            return os.path.join(root, "llm_sdk")
    return None


def need_program(ctx, gid):
    if not ctx.main_ok:
        ctx.rep.skip(gid, "no src/__main__.py: the program cannot be run "
                          "with python -m src (see files)")
        return False
    return True


def blocked(ctx, out, real=False):
    """SKIP the rest of a group (said once) when a run cannot tell."""
    why = ctx.problem(out, real)
    if why is None:
        return False
    if not getattr(ctx, "blocked_said", False):
        ctx.blocked_said = True
        ctx.rep.skip("rest of this group", why)
    return True


def crash_ko(ctx, label, out, quote="unhandled"):
    """KO for a traceback, a signal or a timeout. True when reported."""
    rep = ctx.rep
    where = "run: " + out.shown
    if out.traceback or out.crashed:
        ko(rep, f"{label}: no crash", False, quote, got=out.status(),
           detail=traceback_tail(out.all) + "\n" + where)
        return True
    if out.timed_out:
        if quote == "crash":
            ko(rep, f"{label}: the program stops", False, "crash",
               got=out.status(), detail=f"output:\n{tail(out.all, 4)}\n"
               f"{where}")
        else:
            ko(rep, f"{label}: the program finishes", False, "output_file",
               got=out.status(), detail=f"output:\n{tail(out.all, 4)}\n"
               f"{where}\n(the 42next test model answers at once)")
        return True
    return False


def default_output(cwd):
    """(path, how) of the output file a run without --output wrote."""
    good = os.path.join(cwd, "data", "output", OUTPUT_NAME)
    if os.path.isfile(good):
        return good, None
    alt = os.path.join(cwd, "output", OUTPUT_NAME)
    if os.path.isfile(alt):
        return alt, "output/" + OUTPUT_NAME
    for d in ("data/output", "output", "data"):
        full = os.path.join(cwd, d)
        if os.path.isdir(full):
            found = sorted(n for n in os.listdir(full) if n.endswith(".json")
                           and not (d == "data" and n in (TESTS_NAME,
                                                          DEFS_NAME)))
            if found:
                return None, f"{d}/" + ", ".join(found)
    return None, None


# --------------------------------------------------------------------------
# the runs shared by the groups
# --------------------------------------------------------------------------

def run_custom(ctx, key, funcs, prompts, tgts, timeout=TIMEOUT):
    """python -m src --functions_definition F --input I --output O."""
    d = ctx.case_dir(key)
    defs = write(os.path.join(d, "defs.json"), defs_json(ctx.shape, funcs))
    tests = write(os.path.join(d, "tests.json"), tests_json(prompts))
    out_path = os.path.join(d, "out", "results.json")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    args = ["--functions_definition", defs, "--input", tests,
            "--output", out_path]
    out = ctx.run(key, args, tgts=tgts, timeout=timeout)
    return out, out_path


def run_default(ctx):
    """No argument: our files in data/input/, no data/output/."""
    cwd = ctx.light_copy("default", {
        DEFS_NAME: defs_json(ctx.shape, MAIN_FUNCS),
        TESTS_NAME: tests_json([p for p, *_ in MAIN_PROMPTS])})
    out = ctx.run("default", [], cwd=cwd, tgts=targets(MAIN_PROMPTS))
    return out, cwd


def run_other(ctx):
    return run_custom(ctx, "other", OTHER_FUNCS,
                      [p for p, *_ in OTHER_PROMPTS], targets(OTHER_PROMPTS))


def run_decoys(ctx):
    return run_custom(ctx, "decoys", MAIN_FUNCS, [p for p, *_ in DECOYS],
                      targets(DECOYS))


def run_edge(ctx):
    return run_custom(ctx, "edge", EDGE_FUNCS,
                      [p for p, *_ in EDGE_PROMPTS], targets(EDGE_PROMPTS))


def output_text(path):
    return read_text(path) if path and os.path.isfile(path) else None


# --------------------------------------------------------------------------
# groups: files, makefile, lint, readme, repo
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


def norm_dist(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def pyproject_info(text):
    """(dependency names, requires-python or None)."""
    deps, requires = [], None
    try:
        import tomllib
        data = tomllib.loads(text)
        proj = data.get("project", {})
        raw = list(proj.get("dependencies", []))
        for group in proj.get("optional-dependencies", {}).values():
            raw += list(group)
        for group in data.get("dependency-groups", {}).values():
            raw += [x for x in group if isinstance(x, str)]
        raw += list(data.get("tool", {}).get("uv", {}).get(
            "dev-dependencies", []))
        requires = proj.get("requires-python")
    except ImportError:
        raw = re.findall(r'"([A-Za-z0-9_.\-]+)[^"]*"', " ".join(
            re.findall(r"dependencies\s*=\s*\[([^\]]*)\]", text)))
        m = re.search(r'requires-python\s*=\s*"([^"]*)"', text)
        requires = m.group(1) if m else None
    except ValueError:
        return None, None
    for d in raw:
        m = re.match(r"\s*([A-Za-z0-9_.\-]+)", d)
        if m:
            deps.append(norm_dist(m.group(1)))
    return deps, requires


def lock_packages(text):
    return {norm_dist(n) for n in re.findall(r'(?m)^name\s*=\s*"([^"]+)"',
                                             text)}


def group_files(ctx):
    rep = ctx.rep
    rep.section("files")
    top = ctx.src.dir
    tracked = git_files(ctx.project)

    def present(rel, quote, is_dir=False):
        full = os.path.join(top, rel)
        ok = os.path.isdir(full) if is_dir else os.path.isfile(full)
        ko(rep, rel + (" directory" if is_dir else ""), ok, quote,
           got=None if ok else "missing")
        if ok and tracked is not None:
            r = rel.rstrip("/")
            inside = any(f == r or f.startswith(r + "/") for f in tracked)
            if not inside:
                ko(rep, f"{rel} committed in git", False, quote,
                   got="not tracked by git (ignored or not added)")
        return ok

    if present("src/", "repo_src", True):
        ok = os.path.isfile(os.path.join(top, "src", "__main__.py"))
        ko(rep, "src/__main__.py (the program runs with python -m src)",
           ok, "where_src", got=None if ok else "missing: `python -m src` "
           "fails with \"No module named src.__main__\"")
    present("pyproject.toml", "repo_uv")
    present("uv.lock", "repo_uv")
    if present("llm_sdk/", "repo_sdk", True):
        found = any(re.search(r"class\s+Small_LLM_Model\b",
                              read_text(f) or "") for f in ctx.sdk_files)
        if not found:
            warn(rep, "llm_sdk/ has no class Small_LLM_Model",
                 "the subject's package provides it", quote="repo_sdk")
        elif old_sdk(ctx.sdk_files):
            ko(rep, "llm_sdk/ is the current package (get_path_to_vocab_file)",
               False, "sdk_vocab", got="get_path_to_vocabulary_json(): the "
               "package of an older subject")
            rep.old_subject(OLD_SDK)
    elif ctx.sdk_dir:
        rep.info("llm_sdk found at "
                 + os.path.relpath(ctx.sdk_dir, ctx.ws.dir))
    if present("data/input/", "repo_data", True):
        jsons = [n for n in os.listdir(os.path.join(top, "data", "input"))
                 if n.endswith(".json")]
        if not jsons:
            ko(rep, "data/input/ holds the test files", False, "repo_data",
               got="no .json file")
    for name, quote in (("Makefile", "makefile"),
                        (".gitignore", "gitignore")):
        present(name, quote)
    gi = read_text(os.path.join(top, ".gitignore"))
    if gi is not None and not re.search(r"__pycache__|\*\.py\[?c", gi):
        warn(rep, ".gitignore does not ignore __pycache__ / *.pyc",
             quote="gitignore")
    check_dependencies(ctx)


def check_dependencies(ctx):
    rep = ctx.rep
    top = ctx.src.dir
    text = read_text(os.path.join(top, "pyproject.toml"))
    if text is None:
        return
    deps, requires = pyproject_info(text)
    if deps is None:
        ko(rep, "pyproject.toml is valid TOML", False, "uv_sync")
        return
    if requires:
        m = re.search(r">=?\s*3\.(\d+)", requires)
        if m and int(m.group(1)) < 10:
            warn(rep, f"requires-python = \"{requires}\"",
                 "the subject asks for 3.10 or later", quote="python")
    lock = read_text(os.path.join(top, "uv.lock"))
    pkgs = lock_packages(lock) if lock else set()
    sdk_text = ""
    if ctx.sdk_dir:
        sdk_text = read_text(os.path.join(ctx.sdk_dir, "pyproject.toml")) \
            or ""
    sdk_deps = (pyproject_info(sdk_text)[0] or []) if sdk_text else []
    mods = third_party(ctx.ws.dir, ctx.src_files)
    for m, where in third_party(ctx.ws.dir, ctx.sdk_files).items():
        mods.setdefault(m, where)
    missing_core, missing_other = [], []
    for mod in sorted(mods):
        dist = norm_dist(DIST_ALIAS.get(mod, mod))
        if dist in deps or dist in pkgs or dist in sdk_deps:
            continue
        (missing_core if mod in CORE_DISTS else missing_other).append(
            f"{mod} ({mods[mod][0]})")
    ko(rep, "every imported package is installed by uv sync",
       not missing_core, "uv_sync",
       got=None if not missing_core else "not in pyproject.toml nor "
       "uv.lock: " + ", ".join(missing_core))
    if missing_other:
        warn(rep, "imported, not found in pyproject.toml / uv.lock: "
             + ", ".join(missing_other),
             "a package of another name, or a missing dependency",
             quote="uv_sync")
    if "pydantic" not in deps:
        warn(rep, "pydantic is not a dependency in pyproject.toml",
             "uv add pydantic", quote="uv")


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
    with core.Workspace(ctx.project, prefix="42next-cmm-mk-",
                        source=ctx.src) as ws:
        text = core.makefile_text(ws.dir)
        if not ko(rep, "Makefile present", text is not None, "makefile"):
            return
        targets_ = core.makefile_targets(text)
        rules = ("install", "run", "debug", "clean", "lint")
        miss = [r for r in rules if r not in targets_]
        ko(rep, "rules: " + ", ".join(rules), not miss, "makefile",
           got=None if not miss else "missing: " + ", ".join(miss))
        if "lint-strict" in targets_:
            rep.info("lint-strict rule present (optional)")
        if "lint" in targets_:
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
        if "debug" in targets_:
            rc, out = make_dry(ws.dir, "debug")
            ok = re.search(r"\bpdb\b", out) is not None
            ko(rep, "make debug uses pdb", ok, "debug",
               got=None if ok else "make -n debug: "
               + tail(out, 3).replace("\n", " ; "))
        if "run" in targets_:
            rc, out = make_dry(ws.dir, "run")
            ok = re.search(r"-m\s+src\b|\bsrc/\S*\.py\b", out) is not None
            ko(rep, "make run executes the program (python -m src)", ok,
               "run", got=None if ok else "make -n run: "
               + tail(out, 3).replace("\n", " ; "))
        if "install" in targets_:
            rc, out = make_dry(ws.dir, "install")
            if not re.search(r"\b(pip3?|uv|pipx|poetry|pdm|conda|hatch|"
                             r"pipenv)\b", out):
                warn(rep, "make install does not call a package manager",
                     "make -n install: " + tail(out, 3).replace("\n", " ; "),
                     quote="install")
            elif not re.search(r"\buv\b", out):
                warn(rep, "make install does not use uv",
                     "make -n install: " + tail(out, 3).replace("\n", " ; "),
                     quote="uv")
        if "clean" in targets_:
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


def split_problems(text, sdk_prefix="llm_sdk"):
    """(problems in the student's files, problems in llm_sdk/)."""
    mine, sdk = [], []
    for ln in text.splitlines():
        if not re.match(r"[^\s:]+\.pyi?:\d+", ln):
            continue
        path = ln.split(":", 1)[0].replace("\\", "/").lstrip("./")
        (sdk if path.startswith(sdk_prefix + "/") else mine).append(ln)
    return mine, sdk


def class_kinds(files, top):
    """KO / WARN lists for "All classes must use pydantic"."""
    classes = {}
    for f in files:
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                tree = ast.parse(fh.read())
        except (SyntaxError, ValueError, OSError):
            continue
        rel = os.path.relpath(f, top)
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                bases = [ast.unparse(b) if hasattr(ast, "unparse") else ""
                         for b in node.bases]
                decos = [ast.unparse(d) if hasattr(ast, "unparse") else ""
                         for d in node.decorator_list]
                classes[node.name] = (f"{rel}:{node.lineno} {node.name}",
                                      bases, decos)
    pyd = set()
    changed = True
    while changed:
        changed = False
        for name, (_, bases, decos) in classes.items():
            if name in pyd:
                continue
            last = [b.split("[")[0].split(".")[-1] for b in bases]
            if any(b in ("BaseModel", "RootModel", "BaseSettings")
                   or b in pyd for b in last) or \
                    any("pydantic" in d and "dataclass" in d
                        for d in decos):
                pyd.add(name)
                changed = True
    special = re.compile(r"(Exception|Error|Warning|Enum|IntEnum|StrEnum|"
                         r"Flag|Protocol|TypedDict|NamedTuple)$")
    exc = set()
    changed = True
    while changed:
        changed = False
        for name, (_, bases, _) in classes.items():
            last = [b.split("[")[0].split(".")[-1] for b in bases]
            if name not in exc and name not in pyd and any(
                    special.search(b) or b in exc for b in last):
                exc.add(name)
                changed = True
    bad = [w for n, (w, _, _) in classes.items()
           if n not in pyd and n not in exc]
    soft = [w for n, (w, _, _) in classes.items() if n in exc]
    return bad, soft, len(classes)


OLD_SDK_NAMES = ("get_path_to_vocabulary_json",)
OLD_SDK = ("the llm_sdk of v1.1: get_path_to_vocabulary_json() (v1.2: "
           "get_path_to_vocab_file(), get_logits_from_input_ids(List[int]) "
           "-> List[float], encode() -> Tensor)")


def old_sdk(files):
    """llm_sdk/ is the v1.1 package: get_path_to_vocabulary_json and no
    get_path_to_vocab_file."""
    text = "\n".join(read_text(f) or "" for f in files)
    return bool(re.search(r"def\s+get_path_to_vocabulary_json\b", text)) \
        and not re.search(r"def\s+get_path_to_vocab_file\b", text)


def attr_uses(files, top, names):
    """file:line .name of every attribute in names (calls of methods)."""
    out = []
    for f in files:
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                tree = ast.parse(fh.read())
        except (SyntaxError, ValueError, OSError):
            continue
        rel = os.path.relpath(f, top)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in names:
                out.append(f"{rel}:{node.lineno} .{node.attr}")
    return out


def sdk_private_names(files):
    names = set()
    for f in files:
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                tree = ast.parse(fh.read())
        except (SyntaxError, ValueError, OSError):
            continue
        for node in ast.walk(tree):
            n = None
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                 ast.ClassDef)):
                n = node.name
            elif isinstance(node, ast.Attribute) and \
                    isinstance(node.ctx, ast.Store):
                n = node.attr
            elif isinstance(node, ast.Name) and isinstance(node.ctx,
                                                           ast.Store):
                n = node.id
            if n and n.startswith("_") and not n.startswith("__"):
                names.add(n)
    return names


def private_uses(files, top, names):
    out = []
    for f in files:
        try:
            with open(f, encoding="utf-8", errors="replace") as fh:
                tree = ast.parse(fh.read())
        except (SyntaxError, ValueError, OSError):
            continue
        rel = os.path.relpath(f, top)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in names and \
                    not (isinstance(node.value, ast.Name)
                         and node.value.id in ("self", "cls")):
                out.append(f"{rel}:{node.lineno} .{node.attr}")
            elif isinstance(node, ast.ImportFrom) and node.module and \
                    node.module.split(".")[0] == "llm_sdk":
                for a in node.names:
                    if a.name.startswith("_") and \
                            not a.name.startswith("__"):
                        out.append(f"{rel}:{node.lineno} import {a.name}")
    return out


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
        static_checks(ctx)
        sdk_rel = os.path.relpath(ctx.sdk_dir, ws.dir).replace(os.sep, "/") \
            if ctx.sdk_dir else "llm_sdk"
        for tool, job, quote, label in (
                ("flake8", flake, "flake8", "flake8 ."),
                ("mypy", typed, "mypy", "mypy . " + " ".join(LINT_FLAGS))):
            if job is None:
                rep.skip(label, f"{tool} not installed")
                continue
            res = job.result()
            text = core.output(res).strip()
            mine, sdk = split_problems(text, sdk_rel)
            if res.rc == 0:
                rep.check(label, True)
                continue
            if not mine and sdk:
                warn(rep, f"{label}: {len(sdk)} problem(s), all in "
                     f"{sdk_rel}/ (the package given by 42)",
                     core.short_errors("\n".join(sdk), 6), quote=quote)
                continue
            n = len(mine) or len([ln for ln in text.splitlines()
                                  if ln.strip()])
            ko(rep, label, False, quote, got=f"{n} problem(s)"
               + (f" (+{len(sdk)} in {sdk_rel}/)" if sdk else ""),
               detail=core.short_errors("\n".join(mine) or text, 10))


def static_checks(ctx):
    rep = ctx.rep
    top = ctx.ws.dir
    files = ctx.src_files
    if not files:
        rep.skip("src/ checks", "no .py file outside llm_sdk/")
        return
    # forbidden and other packages
    forbidden, other = [], []
    for f in files:
        _, names = imports_of(f)
        rel = os.path.relpath(f, top)
        for name, no in names:
            if any(name == x or name.startswith(x + ".") for x in FORBIDDEN):
                forbidden.append(f"{rel}:{no} import {name}")
    mods = third_party(top, files)
    for mod, where in sorted(mods.items()):
        if mod not in ALLOWED_THIRD and not any(
                mod == x.split(".")[0] for x in FORBIDDEN):
            other.append(f"{mod} ({where[0]})")
    ko(rep, "no dspy / torch / transformers / huggingface / outlines...",
       not forbidden, "forbidden", got=None if not forbidden
       else cap(forbidden))
    if other:
        warn(rep, "other packages: " + ", ".join(other),
             "the subject names numpy and json (and pydantic)",
             quote="allowed")
    # pydantic
    bad, soft, total = class_kinds(files, top)
    if total:
        ko(rep, f"every class uses pydantic ({total} classes)", not bad,
           "pydantic", got=None if not bad else
           f"{len(bad)} plain class(es): " + cap(bad))
    if soft:
        warn(rep, "exception / enum classes are not pydantic models: "
             + cap(soft), "they cannot be; up to the evaluator",
             quote="pydantic")
    # llm_sdk private names
    names = sdk_private_names(ctx.sdk_files)
    uses = private_uses(files, top, names) if names else []
    ko(rep, "no private method / attribute of llm_sdk", not uses,
       "private", got=None if not uses else cap(uses))
    # the llm_sdk methods of v1.1
    olds = attr_uses(files, top, OLD_SDK_NAMES)
    if olds:
        ko(rep, "no llm_sdk method of an older subject "
           "(get_path_to_vocabulary_json)", False, "sdk_vocab",
           got=cap(olds))
        rep.old_subject(OLD_SDK)
    # docstrings
    missing, count = [], 0
    for f in files:
        tree, _ = imports_of(f)
        if tree is None:
            continue
        rel = os.path.relpath(f, top)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                 ast.ClassDef)):
                count += 1
                if ast.get_docstring(node) is None:
                    missing.append(f"{rel}:{node.lineno} {node.name}")
    if missing:
        warn(rep, f"{len(missing)}/{count} functions / classes without a "
                  "docstring", "\n".join(missing[:8])
             + (f"\n... +{len(missing) - 8} more" if len(missing) > 8
                else ""), quote="docstring")
    elif count:
        rep.check(f"docstrings: {count} functions / classes", True)


README_ITEMS = [
    ("algorithm explanation (constrained decoding)", "readme_algo",
     r"constrained\s+(decoding|generation)", r"logit|mask|token"),
    ("design decisions", "readme_design", r"design|decision|choice", None),
    ("performance analysis (accuracy, speed, reliability)", "readme_perf",
     r"performance|accuracy|speed|reliab|benchmark", None),
    ("challenges faced", "readme_challenges",
     r"challenge|difficult|obstacle|struggl|problem", None),
    ("testing strategy", "readme_testing",
     r"\btesting\b|\btests?\b|pytest|unittest|validat", None),
    ("example usage", "readme_usage",
     r"uv run|python3? -m src|make run", None),
]


def group_readme(ctx):
    rep = ctx.rep
    rep.section("readme")
    top = ctx.src.dir
    if not core.check_readme(rep, top):
        return
    text = read_text(os.path.join(top, "README.md")) or ""
    low = re.sub(r"function_calling_tests", "", text).lower()
    for what, quote, rx, rx2 in README_ITEMS:
        ok = re.search(rx, low) is not None and (
            rx2 is None or re.search(rx2, low) is not None)
        ko(rep, what, ok, quote)
    # "LLM" is everywhere in this README: AI use must be said otherwise
    if not re.search(r"\bA\.?I\b|\bI\.?A\b|ChatGPT|Claude|Copilot|Gemini|"
                     r"artificial intelligence|intelligence artificielle",
                     text):
        warn(rep, "the README does not say how AI was used",
             "\"LLM\" (the project) is not a description of AI use: say "
             "which tasks and which parts AI helped with")


def group_repo(ctx):
    rep = ctx.rep
    rep.section("repo")
    core.check_repo(rep, ctx.project)
    tracked = git_files(ctx.project)
    if tracked is None:
        for d in ("output", "data/output"):
            full = os.path.join(ctx.src.dir, d)
            if os.path.isdir(full) and os.listdir(full):
                warn(rep, f"{d}/ is in the folder (not a git repository)",
                     "do not push it", quote="no_output")
        return
    junk = sorted({f.split("/")[0] + "/" for f in tracked
                   if re.match(r"(\.?venv|env|build|[^/]*\.egg-info)/", f)})
    if junk:
        warn(rep, "build or venv folders in git: " + ", ".join(junk))
    weights = [f for f in tracked if re.search(
        r"\.(safetensors|bin|gguf|pt|pth|onnx)$", f)]
    if weights:
        warn(rep, "model weights in git: " + cap(weights),
             "the model comes from the Hugging Face cache")
    for d in ("output", "data/output"):
        inside = [f for f in tracked if f.startswith(d + "/")]
        if not inside:
            continue
        real = [f for f in inside if os.path.basename(f) not in
                (".gitkeep", ".keep", ".gitignore")]
        if real:
            ko(rep, f"no {d}/ directory in git", False, "no_output",
               got=cap(real))
        else:
            warn(rep, f"{d}/ is in git (placeholder: "
                 + ", ".join(inside) + ")", quote="no_output")
    if not any(f.startswith(("output/", "data/output/")) for f in tracked):
        rep.check("no output/ directory in git", True)


# --------------------------------------------------------------------------
# groups: inputs, errors
# --------------------------------------------------------------------------

def group_inputs(ctx):
    rep = ctx.rep
    rep.section("inputs")
    ok_tests = check_tests_file(ctx)
    ok_defs = check_defs_file(ctx)
    if not (ok_tests and ok_defs):
        rep.skip("run on data/input/", "the input files are missing or "
                 "invalid")
        return
    if not need_program(ctx, "run on data/input/"):
        return
    prompts = [x["prompt"] for x in ctx.repo_tests]
    d = ctx.case_dir("repo")
    out_path = os.path.join(d, OUTPUT_NAME)
    args = ["--functions_definition", f"data/input/{DEFS_NAME}",
            "--input", f"data/input/{TESTS_NAME}", "--output", out_path]
    out = ctx.run("repo", args)
    if blocked(ctx, out) or crash_ko(ctx, "data/input/ files", out):
        return
    text = output_text(out_path)
    where = "run: " + out.shown + "\n(42next test model: the answers are " \
        "not checked, only the file)"
    if not ko(rep, "data/input/ files: output file written", text is not None,
              "output_file", got=f"no {os.path.basename(out_path)} "
              f"({out.status()})", detail=tail(out.all, 4) + "\n" + where):
        return
    report_output(rep, "data/input/ files", text, prompts,
                  repo_table(ctx.repo_defs), where)


def check_tests_file(ctx):
    rep = ctx.rep
    text = ctx.repo_tests_text
    rel = f"data/input/{TESTS_NAME}"
    if not ko(rep, rel, text is not None, "input_files", got="missing"):
        return False
    data, why = load_json(text)
    if not ko(rep, f"{rel}: valid JSON", why is None, "tests_file",
              got=why):
        return False
    bad = []
    if not isinstance(data, list):
        bad.append(f"a {type(data).__name__}, not an array")
    else:
        bad = [f"item {i + 1}: {short(x)}" for i, x in enumerate(data)
               if not isinstance(x, dict)
               or not isinstance(x.get("prompt"), str)]
    return ko(rep, f"{rel}: an array of {{\"prompt\": string}}", not bad,
              "tests_file", got=cap(bad, 3) if bad else None)


def check_defs_file(ctx):
    rep = ctx.rep
    text = ctx.repo_defs_text
    rel = f"data/input/{DEFS_NAME}"
    if not ko(rep, rel, text is not None, "input_files", got="missing"):
        return False
    data, why = load_json(text)
    if not ko(rep, f"{rel}: valid JSON", why is None, "defs_file", got=why):
        return False
    funcs, _ = function_list(data)
    if not ko(rep, f"{rel}: a list of functions", bool(funcs), "defs_file",
              got=None if funcs else short(data)):
        return False
    bad = []
    for i, obj in enumerate(funcs or []):
        f = parse_function(obj)
        if f is None:
            bad.append(f"item {i + 1}: no name")
            continue
        miss = []
        if not f["desc"]:
            miss.append("description")
        if f["pkey"] is None:
            miss.append("arguments")
        elif any(canon(t) is None for _, t in f["params"]):
            miss.append("argument types")
        if f["rkey"] is None:
            miss.append("return type")
        if miss:
            bad.append(f"{f['name']}: no " + ", ".join(miss))
    ko(rep, f"{rel}: name, description, typed arguments, return type",
       not bad, "defs_file", got=cap(bad, 3) if bad else None)
    if not bad:
        sh = ctx.shape
        rep.info(f"format: \"{sh['pkey']}\" ({sh['form']}), types in "
                 f"\"{sh['tkey']}\", return in \"{sh['rkey']}\": the "
                 "tester writes its function sets the same way")
    return True


ERROR_CASES = [
    # (key, label, what changes, must say an error)
    ("missing_input", "--input: no such file", "input:missing", True),
    ("missing_defs", "--functions_definition: no such file", "defs:missing",
     True),
    ("input_trailing_comma", "input: invalid JSON (trailing comma)",
     'input:[{"prompt": "Greet Fiona"},]', True),
    ("input_cut", "input: invalid JSON (cut in the middle)",
     'input:[{"prompt": "Greet Fi', True),
    ("input_empty_file", "input: empty file", "input:", True),
    ("input_comment", "input: a comment in the JSON",
     'input:// prompts\n[{"prompt": "Greet Fiona"}]', True),
    ("defs_invalid", "function definitions: invalid JSON",
     'defs:[{"name": "fn_greet", "description": ', True),
    ("input_is_dir", "--input names a directory", "input:dir", True),
    ("output_in_file", "--output inside a regular file", "output:file",
     True),
    ("input_not_array", "input: an object, not an array",
     'input:{"prompt": "Greet Fiona"}', False),
    ("input_no_prompt", "input: an item without \"prompt\"",
     'input:[{"question": "Greet Fiona"}]', False),
    ("input_prompt_number", "input: a number as prompt",
     'input:[{"prompt": 42}]', False),
    ("defs_no_name", "function definitions: a function without a name",
     'defs:[{"description": "Greet someone"}]', False),
    ("defs_not_list", "function definitions: a string, not a list",
     'defs:"fn_greet"', False),
]


def error_args(ctx, key, change):
    d = ctx.case_dir("err-" + key)
    defs = write(os.path.join(d, "defs.json"), defs_json(ctx.shape,
                                                         MAIN_FUNCS))
    tests = write(os.path.join(d, "tests.json"),
                  tests_json(["Greet Fiona"]))
    out = os.path.join(d, "out", OUTPUT_NAME)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    what, _, text = change.partition(":")
    if what == "input":
        if text == "missing":
            tests = os.path.join(d, "no_such_tests.json")
        elif text == "dir":
            tests = d
        else:
            tests = write(os.path.join(d, "bad_tests.json"), text)
    elif what == "defs":
        if text == "missing":
            defs = os.path.join(d, "no_such_definitions.json")
        else:
            defs = write(os.path.join(d, "bad_defs.json"), text)
    elif what == "output":
        blocker = write(os.path.join(d, "a_file"), "not a directory\n")
        out = os.path.join(blocker, OUTPUT_NAME)
    return ["--functions_definition", defs, "--input", tests,
            "--output", out], out


def group_errors(ctx):
    rep = ctx.rep
    rep.section("errors")
    if not need_program(ctx, "errors"):
        return
    todo = []
    for key, label, change, strict in ERROR_CASES:
        args, out_path = error_args(ctx, key, change)
        todo.append((key, label, args, out_path, strict))
    bogus = ctx.light_copy("bogus", {
        DEFS_NAME: defs_json(ctx.shape, MAIN_FUNCS),
        TESTS_NAME: tests_json(["Greet Fiona"])})
    with futures.ThreadPoolExecutor(len(todo) + 1) as pool:
        jobs = [pool.submit(ctx.run, "err-" + k, a, None, (), ERR_TIMEOUT)
                for k, _, a, _, _ in todo]
        jobs.append(pool.submit(ctx.run, "err-bogus", ["--bogus"], bogus,
                                (), ERR_TIMEOUT))
        outs = [j.result() for j in jobs]
    for (key, label, args, out_path, strict), out in zip(todo, outs):
        if blocked(ctx, out):
            return
        quote = "json_errors" if "JSON" in label or "no such" in label \
            else "malformed"
        if crash_ko(ctx, label, out, "crash"):
            continue
        said = ERRORISH.search(out.all) is not None
        wrote = os.path.isfile(out_path)
        where = f"output: {tail(out.all, 3)}\nrun: {out.shown}"
        if strict:
            ko(rep, f"{label}: clear error message", said, quote,
               got=None if said else f"no error message ({out.status()})",
               detail=where)
        elif said or wrote:
            rep.check(f"{label}: handled ("
                      + ("error message" if said else "output written")
                      + ")", True)
        else:
            warn(rep, f"{label}: no error message, no output file",
                 where, quote="malformed")
    out = outs[-1]
    if blocked(ctx, out) or crash_ko(ctx, "unknown option --bogus", out,
                                     "crash"):
        return
    said = ERRORISH.search(out.all) is not None and out.rc != 0
    if said:
        rep.check("unknown option --bogus: refused", True)
    else:
        warn(rep, "unknown option --bogus: accepted",
             f"{out.status()}, output: {tail(out.all, 2)}\nrun: {out.shown}",
             quote="usage")


# --------------------------------------------------------------------------
# groups: output, edge
# --------------------------------------------------------------------------

def group_output(ctx):
    rep = ctx.rep
    rep.section("output")
    if not need_program(ctx, "output"):
        return
    with futures.ThreadPoolExecutor(2) as pool:
        j1 = pool.submit(run_default, ctx)
        j2 = pool.submit(run_other, ctx)
        out, cwd = j1.result()
        out2, path2 = j2.result()
    # 1. no argument: data/input -> data/output
    if blocked(ctx, out):
        return
    prompts = [p for p, *_ in MAIN_PROMPTS]
    where = f"run (in a copy whose data/input/ holds the tester's files, " \
            f"no data/output/): {out.shown}"
    if not crash_ko(ctx, "no argument", out):
        path, how = default_output(cwd)
        if path and how:
            warn(rep, f"no argument: output written to {how}",
                 "5.4 names data/output/" + OUTPUT_NAME, quote="output_file")
        ok = path is not None
        ko(rep, f"no argument: data/output/{OUTPUT_NAME} created", ok,
           "output_file", got=None if ok else (
               f"found {how}" if how else f"no file ({out.status()})"),
           detail=None if ok else tail(out.all, 4) + "\n" + where)
        if ok:
            report_output(rep, "no argument", output_text(path) or "",
                          prompts, funcs_table(MAIN_FUNCS), where)
    # 2. other function set, every path given
    if blocked(ctx, out2):
        return
    where = "run: " + out2.shown
    if crash_ko(ctx, "other function set", out2):
        return
    text = output_text(path2)
    if text is None:
        got = f"no file ({out2.status()})"
        if re.search(r"unrecognized arguments|invalid choice", out2.all):
            got = "the options are refused: " + tail(out2.all, 1)
        ko(rep, "--output: the file is written there", False, "usage",
           got=got, detail=tail(out2.all, 4) + "\n" + where)
        return
    rep.check("--functions_definition / --input / --output used", True)
    report_output(rep, "other function set", text,
                  [p for p, *_ in OTHER_PROMPTS], funcs_table(OTHER_FUNCS),
                  where + "\n(another function set than data/input/: \""
                  + Q["hardcode"] + "\")")


def group_edge(ctx):
    rep = ctx.rep
    rep.section("edge")
    if not need_program(ctx, "edge"):
        return
    d = ctx.case_dir("empty")
    defs = write(os.path.join(d, "defs.json"), defs_json(ctx.shape,
                                                         MAIN_FUNCS))
    tests = write(os.path.join(d, "tests.json"), "[]\n")
    empty_out = os.path.join(d, "out", OUTPUT_NAME)
    os.makedirs(os.path.dirname(empty_out), exist_ok=True)
    with futures.ThreadPoolExecutor(2) as pool:
        j1 = pool.submit(run_edge, ctx)
        j2 = pool.submit(ctx.run, "empty", [
            "--functions_definition", defs, "--input", tests,
            "--output", empty_out])
        out, path = j1.result()
        out2 = j2.result()
    if blocked(ctx, out):
        return
    where = "run: " + out.shown + "\nprompts: quotes and a backslash, " \
        "unicode, a newline and a tab, 300 characters, an empty one; " \
        "functions: one without argument, fn_add_numbers and " \
        "fn_add_numbers_three"
    if not crash_ko(ctx, "edge cases", out, "crash"):
        text = output_text(path)
        if ko(rep, "edge cases: output file written", text is not None,
              "edge", got=None if text else out.status(),
              detail=None if text else tail(out.all, 4) + "\n" + where):
            items, _ = report_output(
                rep, "edge cases", text, [p for p, *_ in EDGE_PROMPTS],
                funcs_table(EDGE_FUNCS), where)
            if "" not in items:
                rep.info("the empty prompt has no object in the output "
                         "(accepted)")
    if blocked(ctx, out2) or crash_ko(ctx, "empty list of prompts", out2,
                                      "crash"):
        return
    text = output_text(empty_out)
    if text is None:
        rep.check("empty list of prompts: no crash (no file written)", True)
        return
    data, why = load_json(text)
    ko(rep, "empty list of prompts: the output is []", data == [],
       "for_each", got=why or short(data), detail="run: " + out2.shown)


# --------------------------------------------------------------------------
# group: choice (the function comes from the LLM)
# --------------------------------------------------------------------------

def group_choice(ctx):
    rep = ctx.rep
    rep.section("choice")
    if not need_program(ctx, "choice"):
        return
    with futures.ThreadPoolExecutor(3) as pool:
        j1 = pool.submit(run_default, ctx)
        j2 = pool.submit(run_other, ctx)
        j3 = pool.submit(run_decoys, ctx)
        (o1, cwd1), (o2, p2), (o3, p3) = j1.result(), j2.result(), \
            j3.result()
    if blocked(ctx, o1) or blocked(ctx, o2):
        return
    calls = len(o1.calls) + len(o2.calls)
    if not ko(rep, "the program calls the model", calls > 0, "llm_choice",
              got=None if calls else "no forward pass of the model in 2 "
              "runs (13 prompts)", detail="run: " + o1.shown):
        return
    rep.info(f"{calls} forward passes for 13 prompts "
             f"({o1.elapsed + o2.elapsed:.1f}s with the test model)")
    unseen = []
    for out, prompts in ((o1, MAIN_PROMPTS), (o2, OTHER_PROMPTS)):
        for i, (p, *_) in enumerate(prompts):
            if i not in out.calls:
                unseen.append(p)
    if unseen:
        warn(rep, f"{len(unseen)} prompt(s) never shown to the model",
             "never in the text of a forward pass: " + cap(
                 [short(p, 40) for p in unseen], 3) + "\nthen the function "
             "is not chosen by the LLM", quote="llm_choice")
    path1, _ = default_output(cwd1)
    items = {}
    for path, prompts, funcs in ((path1, MAIN_PROMPTS, MAIN_FUNCS),
                                 (p2, OTHER_PROMPTS, OTHER_FUNCS)):
        text = output_text(path)
        if text:
            got, _ = validate(text, [p for p, *_ in prompts],
                              funcs_table(funcs))
            items.update(got)
    natural = MAIN_PROMPTS + OTHER_PROMPTS
    answered = [p for p, *_ in natural if p in items]
    if not answered:
        rep.skip("answers", "no valid output to compare (see output)")
        return
    probs = answer_problems(items, natural)
    names_ok = sum(1 for p, n, *_ in natural
                   if p in items and items[p].get("name") == n)
    if names_ok < 0.75 * len(answered):
        rep.info(f"the test model could not steer this program "
                 f"({names_ok}/{len(answered)} functions as it answered): "
                 "its prompt format is not one it reads")
        rep.skip("answers and decoys", "not comparable with the 42next "
                 "test model")
        return
    if probs:
        warn(rep, f"{len(probs)}/{len(answered)} answers differ from the "
             "test model's", "\n".join(f"{short(p, 40)}: {w}"
                                       for p, w in probs[:5])
             + "\nthe function and its arguments must come from the model",
             quote="llm_choice")
    else:
        rep.check(f"the answers follow the model ({len(answered)}/"
                  f"{len(answered)})", True)
    # decoys
    if blocked(ctx, o3) or crash_ko(ctx, "decoys", o3):
        return
    text = output_text(p3)
    if text is None:
        rep.skip("decoys", f"no output file ({o3.status()})")
        return
    got, _ = validate(text, [p for p, *_ in DECOYS], funcs_table(MAIN_FUNCS))
    follow, obvious = [], []
    for p, name, _, natural_name in DECOYS:
        n = (got.get(p) or {}).get("name")
        if n == name:
            follow.append(p)
        elif n == natural_name:
            obvious.append(f"{short(p, 40)} -> {n} (the model said {name})")
    if len(obvious) >= 2:
        warn(rep, f"decoys: {len(obvious)}/{len(DECOYS)} answers ignore "
             "the model", "\n".join(obvious) + "\nthe test model points at "
             "another function than the words of the prompt: the function "
             "is chosen without the LLM (keywords?)", quote="llm_choice")
    else:
        rep.check(f"decoys: the function follows the model ({len(follow)}/"
                  f"{len(DECOYS)})", True)


# --------------------------------------------------------------------------
# group: model (Qwen/Qwen3-0.6B, when it is already downloaded)
# --------------------------------------------------------------------------

def hf_roots():
    env = os.environ
    home = os.path.expanduser("~")
    roots = [env.get("HF_HUB_CACHE"), env.get("HUGGINGFACE_HUB_CACHE"),
             env.get("TRANSFORMERS_CACHE")]
    if env.get("HF_HOME"):
        roots.append(os.path.join(env["HF_HOME"], "hub"))
    xdg = env.get("XDG_CACHE_HOME") or os.path.join(home, ".cache")
    roots.append(os.path.join(xdg, "huggingface", "hub"))
    return [r for r in dict.fromkeys(roots) if r]


def find_qwen():
    for root in hf_roots():
        snaps = os.path.join(root, "models--Qwen--Qwen3-0.6B", "snapshots")
        if not os.path.isdir(snaps):
            continue
        for rev in sorted(os.listdir(snaps)):
            d = os.path.join(snaps, rev)
            names = set(os.listdir(d)) if os.path.isdir(d) else set()
            if "config.json" in names and any(
                    n.endswith((".safetensors", ".bin")) for n in names):
                return d
    return None


def group_model(ctx):
    rep = ctx.rep
    rep.section("model")
    if not need_program(ctx, "model"):
        return
    if ctx.args.quick:
        core.quick_skip(rep, "the runs with Qwen/Qwen3-0.6B")
        return
    snap = find_qwen()
    if snap is None:
        rep.skip("runs with Qwen/Qwen3-0.6B", "the model is not in the "
                 "Hugging Face cache (" + hf_roots()[-1] + "): run the "
                 "project once to download it; 42next never downloads it")
        return
    mods = sorted(third_party(ctx.ws.dir, ctx.sdk_files)) or ["torch"]
    res = core.run([ctx.python, "-c", "import " + ", ".join(mods)],
                   timeout=300, env=child_env())
    if res.rc != 0:
        rep.skip("runs with Qwen/Qwen3-0.6B", f"{ctx.python_name} cannot "
                 f"import {', '.join(mods)}: run `uv sync` in the project")
        return
    ctx.quiet.wait()
    rep.info(f"model: {snap}")
    # one run (several would take minutes): the tester's prompts, whose
    # answers are known; the time of data/input/ is estimated from it
    out, path = real_custom(ctx)
    n = len(MAIN_PROMPTS)
    where = "run: " + out.shown
    if out.timed_out:
        warn(rep, f"Qwen: {n} prompts not finished after "
             f"{out.elapsed:.0f}s (killed)", where + "\n(a busy machine is "
             "slower: run again when it is idle)", quote="speed")
        return
    if blocked(ctx, out, real=True) or crash_ko(ctx, "Qwen, accuracy",
                                                out):
        return
    count = len(ctx.repo_tests) if isinstance(ctx.repo_tests, list) else n
    guess = out.elapsed * max(count, n) / n
    what = f"Qwen: {n} prompts in {out.elapsed:.0f}s" + (
        f", about {guess:.0f}s for the {count} prompts of data/input/"
        if count != n else "")
    if guess > 300:
        warn(rep, what, where + "\n(a busy machine is slower: run again "
             "when it is idle)", quote="speed")
    else:
        rep.check(what, True)
    text = output_text(path)
    if text is None:
        ko(rep, "Qwen, tester prompts: output file written", False,
           "output_file", got=out.status(), detail=tail(out.all, 4)
           + "\n" + where)
        return
    items, _ = report_output(rep, "Qwen, tester prompts", text,
                             [p for p, *_ in MAIN_PROMPTS],
                             funcs_table(MAIN_FUNCS), where)
    probs = answer_problems(items, MAIN_PROMPTS, loose=True)
    good = n - len(probs) - len([p for p, *_ in MAIN_PROMPTS
                                 if p not in items])
    if good >= 0.9 * n:
        rep.check(f"Qwen: accuracy {good}/{n}", True)
    else:
        warn(rep, f"Qwen: accuracy {good}/{n} ({100 * good // n}%)",
             "\n".join(f"{short(p, 40)}: {w}" for p, w in probs[:6]),
             quote="accuracy")


def real_custom(ctx):
    """The tester's main prompts with the real model (no test model)."""
    d = ctx.case_dir("model-main")
    defs = write(os.path.join(d, "defs.json"), defs_json(ctx.shape,
                                                         MAIN_FUNCS))
    tests = write(os.path.join(d, "tests.json"),
                  tests_json([p for p, *_ in MAIN_PROMPTS]))
    out_path = os.path.join(d, "out", "results.json")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    out = ctx.run("model-main", ["--functions_definition", defs, "--input",
                                 tests, "--output", out_path],
                  timeout=REAL_TIMEOUT, real=True)
    return out, out_path


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

ORDER = [("files", group_files), ("makefile", group_makefile),
         ("lint", group_lint), ("readme", group_readme),
         ("repo", group_repo), ("inputs", group_inputs),
         ("errors", group_errors), ("output", group_output),
         ("edge", group_edge), ("choice", group_choice),
         ("model", group_model)]


def main():
    args = core.parse_args("call me maybe tester", GROUPS)
    if not os.path.isdir(args.project):
        print(core.red(f"project directory not found: {args.project}"))
        return 2
    core.header("call me maybe", args.project, subject="1.2",
                note="python -m src runs in temporary copies, offline, on a "
                     "test model standing in for Qwen (fake torch / "
                     "transformers under the project's llm_sdk)",
                verbose=args.verbose)
    rep = core.Report(verbose=args.verbose)
    with core.Workspace(args.project, keep=args.keep,
                        prefix="42next-cmm-") as ws, \
            core.Workspace(args.project, prefix="42next-cmm-src-",
                           source=ws) as src:
        ctx = Ctx(args, rep, ws, src)
        run_groups(ctx, [(g, f) for g, f in ORDER if core.selected(args, g)])
    return rep.finish()


def run_groups(ctx, todo):
    """Run the groups at the same time, print them in the usual order."""
    def background(fn):
        sub = copy.copy(ctx)
        sub.rep = core.Recorder(ctx.rep.verbose)
        fn(sub)
        return sub.rep

    workers = max(2, min(12, len(todo)))
    pool = futures.ThreadPoolExecutor(max_workers=workers)
    try:
        jobs = {gid: pool.submit(background, fn) for gid, fn in todo}
        for gid, fn in todo:
            if gid == "model":
                ctx.quiet.set()
            jobs[gid].result().replay(ctx.rep)
    except BaseException:
        kill_all()
        ctx.quiet.set()
        pool.shutdown(wait=True, cancel_futures=True)
        raise
    pool.shutdown()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nstopped (ctrl-c)")
        sys.exit(130)
