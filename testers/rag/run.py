#!/usr/bin/env python3
"""42next - RAG against the machine tester (subject v2.1).

    python3 -B run.py --project DIR [--only g1,g2] [--list] [--quick]
                      [--verbose] [--keep] [--no-color]

The program runs with the project's own virtualenv (.venv/bin/python3,
made by `make install` / `uv sync`): 42next installs nothing and never
downloads a model (HF_HUB_OFFLINE=1, no API key in the environment).
Without the dependencies (fire, pydantic...) the runtime groups are
skipped.

The command is `python -m src` (the subject's form). Without
src/__main__.py (a KO), the tester still runs what it finds: a `student`
package (older subject), what `make -n run` runs, a [project.scripts]
entry, a package with a __main__.py. It runs in temporary copies of the
project, with src/ and the root on PYTHONPATH.

The tester writes its own small repository at data/raw/vllm-0.10.1 in the
copy (Markdown docs and Python files, a binary file, empty files,
non-ASCII text) and 10 docs + 10 code questions whose source (file and
character range) it knows. It runs index, search, search_dataset, evaluate
(and answer / answer_dataset when Qwen/Qwen3-0.6B is already in the
Hugging Face cache), checks the JSON files against the subject's pydantic
models, every source (written data/raw/vllm-0.10.1/<path>, the range is
inside the file, at most max_chunk_size characters) and the recall@5: a
correct source is found when a retrieved range overlaps at least 5% of it.
With the vLLM attachment and the public datasets in data/ (they are not
part of the repository), the "vllm" group does the moulinette's run:
indexing time, recall@5 on docs and code, 200 questions.

Decisions on what the subject leaves open:
- The recall thresholds (80% docs, 50% code) are a KO on the tester's
  corpus too: its questions share rare words with their source.
- The 5% overlap is measured on the correct source; last_character_index
  may be inclusive or not. The recall is computed even when file_path has
  the wrong form (that is its own KO).
- The output of `search` (one query) is only "ranked source locations": no
  crash, a WARN when the right file is not shown.
- A degenerate argument (missing file, malformed JSON...) must not crash;
  an exit without any error message is a WARN.
- The 90 s for 200 questions are measured on the whole search_dataset run
  (index loading included).
- Only the 8 models of the subject must be pydantic. Other classes that
  only hold data (dataclass, NamedTuple, TypedDict, fields only) are a
  WARN; service classes are not reported.
- Chunk boundaries (Python chunks at line starts, text chunks at word
  starts) are a WARN.
- The subject sets no time per answer: the time is shown, and a run this
  machine is too slow for is a SKIP.
- requires-python that allows no version from 3.10 on, a module imported
  but missing from the pyproject.toml dependencies: WARN.
--quick: no 500-character index, no 200 questions, no answer, no vllm.
"""

import ast
import copy
import json
import os
import random
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from concurrent import futures

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "common"))

import core  # noqa: E402

GROUPS = [
    ("files", "README.md, pyproject.toml, uv.lock, src/, Makefile, "
              ".gitignore, dependencies"),
    ("makefile", "Makefile rules: install (uv), run, debug, clean, lint "
                 "(flags)"),
    ("lint", "flake8, mypy with the subject's flags, docstrings, tqdm"),
    ("models", "pydantic classes, the 8 data models and their fields"),
    ("readme", "README.md requirements (+ architecture, chunking, "
               "retrieval, performance...)"),
    ("repo", "repository hygiene, no data / weights / outputs committed"),
    ("cli", "Fire CLI, the 6 commands, degenerate arguments: no traceback"),
    ("index", "index on the tester's corpus, TF-IDF / BM25, "
              "max_chunk_size, chunking"),
    ("search", "search: one query"),
    ("dataset", "search_dataset: StudentSearchResults JSON, sources, "
                "recall@5, 200 questions in 90 s"),
    ("evaluate", "evaluate: recall@k against the ground truth"),
    ("answer", "answer / answer_dataset with Qwen/Qwen3-0.6B (when "
               "cached)"),
    ("vllm", "the vLLM attachment in data/: indexing time, recall@5, "
             "throughput"),
]

# Sentences of the subject (v2.1) behind every KO.
Q = {
    "crash": "If your program crashes due to unhandled exceptions during "
             "the review, it will be considered non-functional.",
    "cli_errors": "handle degenerate inputs (empty query, nonsensical "
                  "query, k=0, missing files, malformed JSON) gracefully. "
                  "The CLI is tested with such edge cases and must never "
                  "crash with an unhandled traceback.",
    "fire": "Your system must expose a Command-Line Interface (CLI) built "
            "with Python Fire",
    "commands": "Every command is invoked as uv run python -m src <command> "
                "[options]. The following commands are required: index, "
                "search, search_dataset, answer, answer_dataset, evaluate",
    "tqdm": "Include progress bars (tqdm) for long-running operations",
    "pydantic": "Your data models must use pydantic for validation and type "
                "safety: the structures you exchange between stages, such "
                "as those in the Data Models section. Service or "
                "orchestration classes (indexer, retriever, pipeline, etc.) "
                "do not have to be pydantic.",
    "models": "Implement the following pydantic models; they validate the "
              "data exchanged between the stages.",
    "uv": "You must use uv as your project and package manager: the "
          "reviewer and the moulinette only run uv sync.",
    "python": "Your activity must be written in Python 3.10 or later.",
    "repo_files": "Your repository must contain: src/ directory with your "
                  "implementation, pyproject.toml and uv.lock for "
                  "dependency management, a Makefile, README.md with "
                  "comprehensive documentation",
    "src_module": "src/: your Python module, runnable as uv run python -m "
                  "src <command>.",
    "no_data": "Do not include large data files, model weights, or "
               "generated outputs in your repository.",
    "method": "For retrieval itself, implement at least one of the two "
              "classic lexical methods. The choice is yours: TF-IDF, BM25.",
    "qwen": "You need to use the following model: Qwen/Qwen3-0.6B (default)",
    "chunk_size": "Chunk size is configurable through a CLI argument "
                  "(--max_chunk_size), with a default of 2000 characters. "
                  "Do not go above it",
    "chunking": "your program must implement two distinct chunking "
                "strategies: Python code chunking, Markdown / text chunking.",
    "ingest": "Read the files you judge useful from the vLLM repository "
              "shipped in the attachments, split each one into chunks, and "
              "persist an index",
    "index_time": "Indexing time: at most 5 minutes for the whole corpus.",
    "warm": "Retrieval throughput: at most 90 seconds for 200 questions.",
    "recall": "Recall@5: at least 80% on docs questions and 50% on code "
              "questions.",
    "fields": "Each result is a source location: a file_path and the "
              "character range (first_character_index, "
              "last_character_index) it covers",
    "topk": "Given a question, your system returns the top-k most relevant "
            "snippets.",
    "search_out": "For search operations: Use StudentSearchResults model "
                  "with: search_results: List of MinimalSearchResults "
                  "containing question_id, question and retrieved_sources; "
                  "k: Number of results requested",
    "answer_out": "For answer generation: Use StudentSearchResultsAndAnswer "
                  "model with: search_results: List of MinimalAnswer "
                  "containing question_id, question, retrieved_sources, and "
                  "answer",
    "source": "file_path: path to the source file, relative to your project "
              "root and written exactly as in the ingested corpus (e.g. "
              "data/raw/vllm-0.10.1/...); it is compared verbatim to the "
              "reference",
    "index_cmd": "uv run python -m src index --max_chunk_size 2000",
    "search_cmd": "search <query> --k <int>: Return the top-k sources for a "
                  "single query.",
    "search_dataset_cmd": "uv run python -m src search_dataset "
                          "--dataset_path data/datasets/UnansweredQuestions/"
                          "dataset_docs_public.json --k 10 --save_directory "
                          "data/output/search_results/UnansweredQuestions",
    "saved": "Saved student_search_results to data/output/search_results/"
             "UnansweredQuestions/dataset_docs_public.json",
    "answer_cmd": "answer <query> --k <int>: Answer a single query using "
                  "the retrieved context.",
    "answer_dataset_cmd": "uv run python -m src answer_dataset "
                          "--student_search_results_path data/output/"
                          "search_results/UnansweredQuestions/"
                          "dataset_docs_public.json --save_directory "
                          "data/output/search_results_and_answer/"
                          "UnansweredQuestions",
    "processed": "Ingestion complete! Indices saved under data/processed/",
    "evaluate": "evaluate --student_search_results_path <path> "
                "--dataset_path <path>: Report your own recall@k against a "
                "ground-truth dataset, for your own testing.",
    "generate": "With the right snippets retrieved, the system generates a "
                "natural-language answer using Qwen/Qwen3-0.6B.",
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
    "run": "run: Execute the main script of your activity",
    "debug": "debug: Run the main script in debug mode using Python's "
             "built-in debugger (e.g., pdb).",
    "clean": "clean: Remove temporary files or caches (e.g., __pycache__, "
             ".mypy_cache)",
    "gitignore": "Include a .gitignore file to exclude Python artifacts.",
    "english": "Your README must be written in English.",
    "readme_arch": "System architecture: Describe your RAG pipeline "
                   "components and how they interact",
    "readme_chunk": "Chunking strategy: Explain your approach to document "
                    "segmentation",
    "readme_retrieval": "Retrieval method: Detail the retrieval algorithm "
                        "and ranking mechanism",
    "readme_perf": "Performance analysis: Discuss recall@k scores and "
                   "system performance",
    "readme_design": "Design decisions: Explain key implementation choices",
    "readme_challenges": "Challenges faced: Document difficulties "
                         "encountered and solutions",
    "readme_usage": "Example usage: Provide clear examples of running your "
                    "system",
}

COMMANDS = ("index", "search", "search_dataset", "answer", "answer_dataset",
            "evaluate")
LINT_FLAGS = ("--warn-return-any", "--warn-unused-ignores",
              "--ignore-missing-imports", "--disallow-untyped-defs",
              "--check-untyped-defs")
SKIP_DIRS = {".git", "__pycache__", ".mypy_cache", ".venv", "venv", "env",
             "build", "dist", "node_modules", ".tox", ".pytest_cache",
             ".ruff_cache", ".uv-cache"}
# left out of the copies: the attachment, the index and the outputs (made
# again by the runs, maybe big)
GENERATED = ("data/raw", "data/processed", "data/output")
BIG_FILE = 20 << 20

TRACEBACK = "Traceback (most recent call last)"
ERRORISH = re.compile(
    r"error|invalid|must|missing|cannot|can't|could not|couldn't|not found|"
    r"unknown|expected|wrong|\bbad\b|no such|usage|not a |not allowed|"
    r"incorrect|illegal|unable|exist|required|empty|malformed|failed|"
    r"validation|positive|should|erreur", re.I)
ERROR_LINE = re.compile(r"(?im)^\W*(\w+ )?(error|exception)\b")
FIRE_ERR = re.compile(r"ERROR: (Could not consume arg|The function received "
                      r"no value for the required argument)")
OFFLINE_RE = re.compile(
    r"HF_HUB_OFFLINE|offline mode|OfflineModeIsEnabled|LocalEntryNotFound|"
    r"couldn't connect to '?https://huggingface\.co|Cannot find the "
    r"requested files in the (local|disk) cache|outgoing traffic has been "
    r"disabled|We couldn't connect to|is not a local folder and is not a "
    r"valid model identifier", re.I)
ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*"
                     r"(?:\x07|\x1b\\)|\x1b[()*+][0-9A-Za-z]|"
                     r"\x1b[=>78DEHMNOc]")

PY = shutil.which("python3") or sys.executable
TIMEOUT = 60
INDEX_TIMEOUT = 330
MODEL_SKIP = ("the program needs a model that is not in the local cache "
              "(42next never downloads a model)")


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


def tail(text, n=6, width=150):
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


def short_json(value, width=120):
    try:
        text = json.dumps(value)
    except (TypeError, ValueError):
        text = repr(value)
    return text if len(text) <= width else text[:width] + "..."


def is_test_file(rel):
    parts = rel.replace(os.sep, "/").split("/")
    name = parts[-1]
    return any(p in ("tests", "test") for p in parts[:-1]) or \
        name.startswith("test_") or name.endswith("_test.py") or \
        name == "conftest.py"


def py_files(top):
    out = []
    for root, dirs, files in os.walk(top):
        rel = os.path.relpath(root, top).replace(os.sep, "/")
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS
                         and not d.startswith(".")
                         and (f"{rel}/{d}" if rel != "." else d)
                         not in GENERATED)
        out += [os.path.join(root, f) for f in sorted(files)
                if f.endswith(".py")]
    return out


# --------------------------------------------------------------------------
# the tester's corpus: a small repository laid out like vLLM, with known
# answers
# --------------------------------------------------------------------------

DOC_SENTENCES = [
    "This page describes how the server handles incoming requests.",
    "Each request is placed in a queue before it reaches the model.",
    "The configuration file controls the number of workers and the batch "
    "size.",
    "Logs are written to the standard output unless a file is given.",
    "You can change the default port with a command line option.",
    "The scheduler groups requests that share the same prompt prefix.",
    "Memory usage grows with the length of the context window.",
    "Most options have sensible defaults and can be left unchanged.",
    "The examples below assume a Linux machine with a recent Python.",
    "Errors are reported with a short message and a status code.",
    "A single process can serve several models at the same time.",
    "Metrics help you understand the throughput of the system.",
    "The tokenizer converts text into a list of integer identifiers.",
    "Long prompts are split into blocks of a fixed number of tokens.",
    "Restart the service after you change the configuration.",
    "The documentation of each option lists its type and default value.",
    "Requests that take too long are cancelled after a timeout.",
    "Use the health endpoint to check that the server is running.",
    "Batching improves the use of the hardware for small requests.",
    "Every component can be replaced by a custom implementation.",
]

MB_LINES = (
    "> Überblick: café, naïve façade, déjà vu, Ærøskøbing → ✓ ★ «résumé»\n"
    "> 日本語のドキュメントは翻訳中です。中文文档正在翻译中。"
    "한국어 문서도 준비 중입니다.\n")
MB_COMMENT = ("# Ünïcödé © 2025 — 日本語のコメント、中文注释 → ✓\n"
              "# Überblick: café, naïve façade, déjà vu ★\n\n")

# (path, title, section title, fact, question, words of the question)
DOCS = [
    ("docs/serving/zephyr_gateway.md", "Zephyr gateway",
     "Zephyr gateway tokens",
     "The zephyr gateway rotates its marmalade tokens every 47 minutes. A "
     "rotated marmalade token stays valid for a short grace window so that "
     "open zephyr sessions are not dropped.",
     "How often does the zephyr gateway rotate its marmalade tokens?",
     ("zephyr", "marmalade")),
    ("docs/features/quokka_cache.md", "Quokka cache", "Enabling the cache",
     "Enable the quokka cache with the flag --quokka-cache-blocks. The "
     "quokka cache reuses prefilled blocks across requests that share a "
     "pumpernickel prefix.",
     "Which flag enables the quokka cache for pumpernickel prefixes?",
     ("quokka", "pumpernickel")),
    ("docs/models/lantern_adapter.md", "Lantern adapters",
     "Registering a lantern adapter",
     "A lantern adapter must declare the field glimmer_rank before it can "
     "be registered. Without glimmer_rank the lantern registry refuses the "
     "adapter at startup.",
     "Which field must a lantern adapter declare before it can be "
     "registered?", ("lantern", "glimmer_rank")),
    ("docs/deployment/tundra_cluster.md", "Tundra clusters",
     "Coordinator election",
     "Tundra clusters elect a walrus coordinator with the pebble consensus "
     "protocol. The walrus coordinator keeps its role until it misses three "
     "pebble rounds.",
     "Which protocol do tundra clusters use to elect the walrus "
     "coordinator?", ("tundra", "walrus", "pebble")),
    ("docs/usage/saffron_metrics.md", "Saffron metrics", "Exporting metrics",
     "Saffron metrics are exported on port 9147 under the /saffron path. "
     "Each saffron gauge carries a lagoon label with the name of the "
     "replica.",
     "On which port are saffron metrics exported?", ("saffron", "9147")),
    ("docs/design/orchid_scheduler.md", "Orchid scheduler", "Preemption",
     "The orchid scheduler preempts a request when its velvet budget drops "
     "below twelve percent. Preempted requests go back to the orchid "
     "waiting list with their velvet budget refilled.",
     "When does the orchid scheduler preempt a request with its velvet "
     "budget?", ("orchid", "velvet")),
    ("docs/getting_started/cobalt_install.md", "Installing cobalt",
     "Building cobalt wheels",
     "To build cobalt wheels you must export COBALT_FORGE_JOBS before "
     "running the installer. The cobalt forge then compiles the anvil "
     "kernels in parallel.",
     "Which variable must be exported to build cobalt wheels?",
     ("cobalt", "cobalt_forge_jobs", "anvil")),
    ("docs/contributing/nebula_tests.md", "Nebula tests",
     "Regression tests",
     "Nebula regression tests are skipped unless the marker nebula_slow is "
     "given to pytest. They replay the stardust traces recorded on the "
     "reference machine.",
     "Which pytest marker runs the nebula regression tests?",
     ("nebula", "nebula_slow", "stardust")),
    ("docs/features/harbor_quantization.md", "Harbor quantization",
     "Storage format",
     "Harbor quantization stores weights in the kelp4 format, packing four "
     "values per byte. The harbor loader unpacks kelp4 weights lazily on "
     "first use.",
     "In which format does harbor quantization store weights?",
     ("harbor", "kelp4")),
    ("docs/serving/meadow_streaming.md", "Meadow streaming",
     "Partial outputs",
     "Meadow streaming flushes partial outputs after every ninth token when "
     "the trellis option is set. Without trellis the meadow stream waits "
     "for the whole sentence.",
     "When does meadow streaming flush partial outputs with trellis?",
     ("meadow", "trellis")),
]

# (path, module docstring, code, first line of the answer, question,
# words of the question, answer)
CODE = [
    ("vllm/engine/pelican_router.py", "Routing of batches.", '''\
def route_pelican_batch(batch: list[int], workers: dict[str, int]) -> str:
    """Route a pelican batch to the least loaded cinder worker.

    The cinder worker with the smallest pelican load receives the batch.
    """
    cinder = min(workers, key=lambda name: workers[name])
    workers[cinder] += len(batch)
    return cinder
''', "def route_pelican_batch",
     "Which function routes a pelican batch to the least loaded cinder "
     "worker?", ("pelican", "cinder")),
    ("vllm/core/glacier_allocator.py", "Block allocation.", '''\
class GlacierBlockAllocator:
    """Allocate memory blocks for the cache."""

    def __init__(self, size: int) -> None:
        self.size = size
        self.frozen: list[int] = []

    def thaw_glacier_blocks(self, frost_counter: int) -> list[int]:
        """Thaw frozen glacier blocks when the frost counter reaches zero."""
        if frost_counter > 0:
            return []
        thawed = list(self.frozen)
        self.frozen.clear()
        return thawed
''', "    def thaw_glacier_blocks",
     "How are frozen glacier blocks thawed when the frost counter reaches "
     "zero?", ("glacier", "frost")),
    ("vllm/model_executor/sparrow_sampler.py", "Sampling helpers.", '''\
def apply_sparrow_penalty(logits: list[float], repeated: set[int],
                          sparrow: float = 1.3) -> list[float]:
    """Apply the sparrow penalty to the logits of repeated tokens."""
    out = list(logits)
    for token in repeated:
        if out[token] > 0:
            out[token] /= sparrow
        else:
            out[token] *= sparrow
    return out
''', "def apply_sparrow_penalty",
     "Where is the sparrow penalty applied to the logits of repeated "
     "tokens?", ("sparrow",)),
    ("vllm/entrypoints/falcon_api.py", "HTTP routes.", '''\
def register_falcon_routes(app: Any) -> None:
    """Register the falcon health route and the lumen route on the app."""
    app.add_route("/falcon/health", lambda: {"status": "ok"})
    app.add_route("/falcon/lumen", lambda: {"lumen": True})
''', "def register_falcon_routes",
     "Which function registers the falcon lumen route on the HTTP app?",
     ("falcon", "lumen")),
    ("vllm/worker/badger_worker.py", "Worker process.", '''\
def send_badger_heartbeat(burrow_id: str, interval: float) -> dict[str, Any]:
    """Send a badger heartbeat with the burrow identifier every interval."""
    return {"burrow": burrow_id, "badger_interval": interval,
            "alive": True}
''', "def send_badger_heartbeat",
     "How does a worker send a badger heartbeat with its burrow "
     "identifier?", ("badger", "burrow")),
    ("vllm/distributed/otter_comm.py", "Collective operations.", '''\
def otter_allreduce(tensors: list[list[float]], ranks: int) -> list[float]:
    """Reduce tensors across otter ranks with the ripple ring algorithm.

    Each ripple step adds the partial sums of the neighbouring otter rank.
    """
    ripple = [0.0] * len(tensors[0])
    for step in range(ranks):
        for i, value in enumerate(tensors[step % len(tensors)]):
            ripple[i] += value
    return ripple
''', "def otter_allreduce",
     "How are tensors reduced across otter ranks with the ripple ring "
     "algorithm?", ("otter", "ripple")),
    ("vllm/config/heron_config.py", "Configuration values.", '''\
HERON_MAX_WINGSPAN = 384


def validate_heron_wingspan(wingspan: int) -> int:
    """Check that the heron wingspan is at most HERON_MAX_WINGSPAN."""
    if wingspan > HERON_MAX_WINGSPAN:
        raise ValueError("heron wingspan too large")
    return wingspan
''', "HERON_MAX_WINGSPAN",
     "What is the maximum heron wingspan accepted by the configuration?",
     ("heron", "wingspan")),
    ("vllm/lora/mantis_loader.py", "Adapter loading.", '''\
def load_mantis_adapter(path: str, rank: int = 8) -> dict[str, Any]:
    """Load a mantis LoRA adapter from a chrysalis checkpoint."""
    chrysalis = {"path": path, "rank": rank, "format": "chrysalis"}
    return {"mantis": chrysalis, "loaded": True}
''', "def load_mantis_adapter",
     "How is a mantis adapter loaded from a chrysalis checkpoint?",
     ("mantis", "chrysalis")),
    ("vllm/utils/ferret_hash.py", "Hashing helpers.", '''\
FERRET_TUMBLE = 0x9E3779B1


def ferret_digest(prompt: str) -> int:
    """Compute the ferret digest of a prompt with the tumble constant."""
    digest = 0
    for char in prompt:
        digest = (digest * 31 + ord(char)) ^ FERRET_TUMBLE
    return digest & 0xFFFFFFFF
''', "FERRET_TUMBLE",
     "How is the ferret digest of a prompt computed with the tumble "
     "constant?", ("ferret", "tumble")),
    ("vllm/transformers_utils/ibis_tokenizer.py", "Tokenizer helpers.", '''\
def detokenize_ibis(tokens: list[str], keep_papyrus: bool = True) -> str:
    """Detokenize ibis tokens while keeping the papyrus markers."""
    words = []
    for token in tokens:
        if token.startswith("<papyrus") and keep_papyrus:
            words.append(token)
        elif not token.startswith("<"):
            words.append(token.replace("_ibis", ""))
    return " ".join(words)
''', "def detokenize_ibis",
     "How are ibis tokens detokenized while keeping papyrus markers?",
     ("ibis", "papyrus")),
]

FILLER_FUNCS = [
    '''\
def {name}(values: list[float], factor: float = 1.0) -> float:
    """Return the scaled total of the values."""
    total = 0.0
    for value in values:
        if value > 0:
            total += value * factor
        else:
            total -= value / 2
    return total
''', '''\
def {name}(items: dict[str, Any]) -> list[str]:
    """Return the keys of the items that are set."""
    keys = []
    for key, item in sorted(items.items()):
        if item is not None:
            keys.append(key)
    return keys
''', '''\
def {name}(size: int, limit: int = 16) -> int:
    """Round the size up to the next multiple of the limit."""
    if size <= 0:
        return 0
    return int(math.ceil(size / limit) * limit)
''', '''\
def {name}(text: str, width: int = 80) -> list[str]:
    """Split the text into lines of at most width characters."""
    lines = []
    current = ""
    for word in text.split():
        if len(current) + len(word) + 1 > width:
            lines.append(current)
            current = word
        else:
            current = (current + " " + word).strip()
    if current:
        lines.append(current)
    return lines
''', '''\
class {cname}:
    """Keep simple counters for the requests."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {{}}

    def add(self, name: str, amount: int = 1) -> None:
        """Add an amount to a counter."""
        self.counts[name] = self.counts.get(name, 0) + amount

    def total(self) -> int:
        """Return the sum of every counter."""
        return sum(self.counts.values())
''', '''\
def {name}(matrix: list[list[float]]) -> list[float]:
    """Return the mean of each row of the matrix."""
    means = []
    for row in matrix:
        means.append(sum(row) / len(row) if row else 0.0)
    return means
''']
FILLER_NAMES = ["normalize_batch", "merge_results", "compute_average",
                "split_sequence", "update_counters", "format_report",
                "collect_stats", "reset_state", "build_index_map",
                "clamp_values", "scale_inputs", "count_items",
                "prepare_inputs", "finalize_outputs"]
FILLER_CLASSES = ["RequestCounter", "UsageTracker", "StepCounter",
                  "BatchCounter"]


class Question:
    def __init__(self, qid, kind, text, rel, first, last, words, answer):
        self.qid = qid
        self.kind = kind            # docs / code
        self.text = text
        self.rel = rel
        self.first = first
        self.last = last
        self.words = words
        self.answer = answer


def _para(rnd, n):
    return " ".join(rnd.sample(DOC_SENTENCES, n))


def _fillers(rnd, n):
    out = []
    for _ in range(n):
        tpl = rnd.choice(FILLER_FUNCS)
        name = rnd.choice(FILLER_NAMES) + f"_{rnd.randint(2, 99)}"
        cname = rnd.choice(FILLER_CLASSES) + str(rnd.randint(2, 99))
        out.append(tpl.format(name=name, cname=cname))
    return "\n\n".join(out)


def build_corpus():
    """({path: text or bytes}, [Question]) - always the same."""
    rnd = random.Random(4242)
    files = {}
    questions = []
    for i, (rel, title, sec, fact, question, words) in enumerate(DOCS):
        head = f"# {title}\n\n"
        if i % 2 == 0:
            head += MB_LINES * 3 + "\n"
        head += (f"## Overview\n\n{_para(rnd, 6)}\n\n## Details\n\n"
                 f"{_para(rnd, 6)}\n\n{_para(rnd, 5)}\n\n## {sec}\n\n")
        files[rel] = (head + fact + f"\n\n## Notes\n\n{_para(rnd, 6)}\n\n"
                      f"{_para(rnd, 5)}\n")
        questions.append(Question(f"docs_{i + 1:02d}", "docs", question,
                                  rel, len(head), len(head) + len(fact),
                                  words, fact.split(". ")[0] + "."))
    for i, (rel, doc, code, mark, question, words) in enumerate(CODE):
        head = f'"""{doc}"""\n\n'
        if i % 2:
            head += MB_COMMENT
        head += ("from __future__ import annotations\n\nimport math\n"
                 "from typing import Any\n\n\n" + _fillers(rnd, 3)
                 + "\n\n")
        files[rel] = head + code + "\n\n" + _fillers(rnd, 3)
        start = len(head) + code.index(mark)
        doc_line = re.search(r'"""(.+?)(?:"""|\n)', code[code.index(mark):])
        questions.append(Question(
            f"code_{i + 1:02d}", "code", question, rel, start,
            len(head) + len(code.rstrip("\n")), words,
            doc_line.group(1).strip() if doc_line else question))
    files["README.md"] = ("# vLLM\n\nvLLM is a fast library for serving "
                          "language models.\n\n" + _para(rnd, 6) + "\n\n## "
                          "Getting started\n\n" + _para(rnd, 6) + "\n")
    files["CONTRIBUTING.md"] = ("# Contributing\n\n" + _para(rnd, 6)
                                + "\n\n" + _para(rnd, 5) + "\n")
    files["docs/index.md"] = ("# Welcome\n\n" + MB_LINES + "\n"
                              + _para(rnd, 7) + "\n\n## Next steps\n\n"
                              + _para(rnd, 6) + "\n")
    files["vllm/__init__.py"] = ('"""A fast inference engine."""\n\n'
                                 '__version__ = "0.10.1"\n')
    files["vllm/py.typed"] = ""
    files["vllm/empty_module.py"] = ""
    files["examples/offline_inference.py"] = (
        '"""Offline inference example."""\n\nimport math\nfrom typing '
        'import Any\n\n\n' + _fillers(rnd, 4))
    files["tests/test_utils.py"] = ('"""Tests."""\n\nimport math\nfrom '
                                    'typing import Any\n\n\n'
                                    + _fillers(rnd, 3))
    files["setup.py"] = ('"""Setup."""\n\nimport math\nfrom typing import '
                         'Any\n\n\n' + _fillers(rnd, 2))
    files["requirements/common.txt"] = "numpy\ntorch\ntransformers\n"
    files["csrc/cache_kernels.cu"] = (
        "#include <cstdint>\n\n// Copy blocks of the cache.\n"
        "__global__ void copy_blocks(int64_t* src, int64_t* dst, int n) {\n"
        "  int i = blockIdx.x * blockDim.x + threadIdx.x;\n"
        "  if (i < n) dst[i] = src[i];\n}\n")
    files[".github/workflows/test.yml"] = ("name: test\non: [push]\njobs:\n"
                                           "  test:\n    runs-on: ubuntu\n")
    files["docs/assets/logo.png"] = (b"\x89PNG\r\n\x1a\n" + bytes(range(256))
                                     * 8 + b"\xff\xfe\x00\xc3\x28")
    return files, questions


CORPUS, QUESTIONS = build_corpus()
RAW_REL = "data/raw/vllm-0.10.1"


def write_corpus(dest):
    for rel, text in CORPUS.items():
        path = os.path.join(dest, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if isinstance(text, bytes):
            with open(path, "wb") as fh:
                fh.write(text)
        else:
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)


def zip_corpus(src_dir, zip_path):
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, _, files in os.walk(src_dir):
            for f in sorted(files):
                p = os.path.join(root, f)
                zf.write(p, os.path.join("vllm-0.10.1",
                                         os.path.relpath(p, src_dir)))


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)


def unanswered(questions):
    return {"rag_questions": [{"question_id": q.qid, "question": q.text}
                              for q in questions]}


def answered(questions, prefix):
    return {"rag_questions": [
        {"question_id": q.qid, "question": q.text,
         "sources": [{"file_path": prefix + q.rel,
                      "first_character_index": q.first,
                      "last_character_index": q.last}],
         "answer": q.answer} for q in questions]}


INPUTS = {"docs": "42next_data/UnansweredQuestions/dataset_docs_public.json",
          "code": "42next_data/UnansweredQuestions/dataset_code_public.json"}


def write_inputs(top):
    for kind, rel in INPUTS.items():
        write_json(os.path.join(top, rel),
                   unanswered([q for q in QUESTIONS if q.kind == kind]))


# --------------------------------------------------------------------------
# sources, ranges and recall
# --------------------------------------------------------------------------

def norm_path(p):
    p = p.replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p


class Corpus:
    """The files of a repository: given as {rel: text}, or read from a
    folder when asked."""

    def __init__(self, files=None, root=None, prefix=RAW_REL + "/"):
        self.files = {}
        self.root = root
        self.prefix = prefix    # file_path = prefix + path in the repository
        self.lock = threading.Lock()
        rels = []
        if files is not None:
            for rel, text in files.items():
                self.files[rel] = text if isinstance(text, str) else \
                    text.decode("utf-8", "replace")
            rels = list(files)
        elif root:
            for d, dirs, names in os.walk(root):
                dirs[:] = [x for x in dirs if x != ".git"]
                for n in names:
                    rels.append(norm_path(os.path.relpath(
                        os.path.join(d, n), root)))
        self.rels = set(rels)
        self.by_base = {}
        for rel in rels:
            self.by_base.setdefault(rel.rsplit("/", 1)[-1], []).append(rel)

    def resolve(self, path):
        """The file of the corpus a file_path names (by its end), or
        None."""
        if not isinstance(path, str) or not path:
            return None
        p = norm_path(path)
        for rel in self.by_base.get(p.rsplit("/", 1)[-1], []):
            if p == rel or p.endswith("/" + rel):
                return rel
        return None

    def text(self, rel):
        with self.lock:
            if rel not in self.files:
                self.files[rel] = read_text(os.path.join(self.root, rel)) \
                    or ""
            return self.files[rel]


class Problems:
    """Problems of a results file, one line per kind."""

    def __init__(self):
        self.items = {}         # label -> [severity, quote, count, examples]
        self.old = []           # notes for rep.old_subject

    def add(self, sev, label, quote, example):
        it = self.items.setdefault(label, [sev, quote, 0, []])
        it[2] += 1
        if len(it[3]) < 3:
            it[3].append(example)

    def kos(self):
        return [lb for lb, it in self.items.items() if it[0] == "KO"]

    def report(self, rep, prefix):
        for what in self.old:
            rep.old_subject(what)
        for label, (sev, quote, n, ex) in self.items.items():
            detail = "\n".join(ex) + (f"\n... {n} in all" if n > len(ex)
                                      else "")
            if sev == "KO":
                ko(rep, prefix + label, False, quote, detail=detail)
            else:
                warn(rep, prefix + label, detail, quote)


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def validate(data, qids, k, corpus, answers=False):
    """(Problems, {question_id: [(rel or None, first, last, file_path)]})
    of a StudentSearchResults (answers: ...AndAnswer) file."""
    pb = Problems()
    parsed = {}
    out_q = "answer_out" if answers else "search_out"
    if not isinstance(data, dict) or \
            not isinstance(data.get("search_results"), list):
        pb.add("KO", "a JSON object with a search_results list", out_q,
               "got: " + short_json(data))
        return pb, parsed
    kk = data.get("k")
    if not is_int(kk):
        pb.add("KO", "k: an integer", out_q, f"got: {short_json(kk)}")
    elif kk != k:
        pb.add("KO", f"k is the number of results requested ({k})", out_q,
               f"got: {kk}")
    for i, r in enumerate(data["search_results"]):
        where = f"search_results[{i}]"
        if not isinstance(r, dict):
            pb.add("KO", "each result is an object", out_q,
                   f"{where}: {short_json(r)}")
            continue
        qid = r.get("question_id")
        if not isinstance(qid, str):
            pb.add("KO", "question_id: a string", out_q,
                   f"{where}: {short_json(qid)}")
            continue
        if qid not in qids:
            pb.add("KO", "question_id of a question of the dataset", out_q,
                   f"{where}: {qid!r}")
        elif qid in parsed:
            pb.add("KO", "one result per question", out_q,
                   f"{where}: {qid!r} again")
            continue
        if "question" not in r:
            pb.add("KO", "a \"question\" field in each result", out_q,
                   f"{where}: keys " + ", ".join(sorted(r)))
            if "results without a \"question\" field" not in pb.old:
                pb.old.append("results without a \"question\" field")
        elif not isinstance(r["question"], str):
            pb.add("KO", "question: a string", out_q,
                   f"{where}: {short_json(r['question'])}")
        if answers:
            ans = r.get("answer")
            if not isinstance(ans, str):
                pb.add("KO", "answer: a string", "answer_out",
                       f"{where}: {short_json(ans)}")
            elif not ans.strip():
                pb.add("KO", "answer not empty", "generate",
                       f"{where}: {qid}")
        srcs = r.get("retrieved_sources")
        if not isinstance(srcs, list):
            pb.add("KO", "retrieved_sources: a list", out_q,
                   f"{where}: {short_json(srcs)}")
            continue
        if len(srcs) > k:
            pb.add("KO", f"at most k ({k}) retrieved sources", "topk",
                   f"{where}: {len(srcs)} sources")
        got = []
        spans = set()
        for j, s in enumerate(srcs):
            sw = f"{where}.retrieved_sources[{j}]"
            fp = s.get("file_path") if isinstance(s, dict) else None
            a = s.get("first_character_index") if isinstance(s, dict) \
                else None
            b = s.get("last_character_index") if isinstance(s, dict) \
                else None
            if not (isinstance(fp, str) and is_int(a) and is_int(b)):
                pb.add("KO", "sources: file_path (str), "
                       "first_character_index (int), last_character_index "
                       "(int)", "fields", f"{sw}: {short_json(s)}")
                continue
            rel = corpus.resolve(fp)
            if rel is None:
                pb.add("KO", "file_path names a file of the repository",
                       "source", f"{sw}: {fp!r}")
                got.append((None, a, b, fp))
                continue
            n = len(corpus.text(rel))
            if a < 0 or b > n or a >= b:
                pb.add("KO", "character range inside the file "
                       "(0 <= first < last <= length)", "source",
                       f"{sw}: {fp} [{a}, {b}], the file has {n} "
                       "characters")
            if fp != corpus.prefix + rel:
                pb.add("KO", f"file_path written as in the corpus "
                       f"({corpus.prefix}<path>)", "source",
                       f"{sw}: {fp!r}, expected {corpus.prefix + rel!r}")
                if os.path.isabs(fp) and \
                        "an absolute file_path" not in pb.old:
                    pb.old.append("an absolute file_path")
            if (rel, a, b) in spans:
                pb.add("WARN", "the same range twice in one result",
                       "topk", f"{sw}: {fp} [{a}, {b}]")
            spans.add((rel, a, b))
            got.append((rel, a, b, fp))
        if qid in qids:
            parsed[qid] = got
    missing = [q for q in qids if q not in parsed and q not in
               {r.get("question_id") for r in data["search_results"]
                if isinstance(r, dict)}]
    if missing:
        pb.add("KO", "a result for every question of the dataset", out_q,
               f"{len(missing)} missing: " + ", ".join(sorted(missing)[:5]))
    return pb, parsed


def recall_at(parsed, truth, k):
    """Mean over the questions of found / correct sources. A correct
    source is found when one of the first k retrieved ranges of the same
    file overlaps at least 5% of it."""
    scores = []
    for qid, srcs in truth.items():
        got = parsed.get(qid, [])[:k]
        found = 0
        for rel, a, b in srcs:
            need = 0.05 * max(1, b - a)
            if any(r == rel and min(b, gb + 1) - max(a, ga) >= need
                   for r, ga, gb, _ in got):
                found += 1
        scores.append(found / len(srcs) if srcs else 0.0)
    return sum(scores) / len(scores) if scores else 0.0


def prefix_of(parsed):
    """The most common text before the repository path in file_path."""
    count = {}
    for srcs in parsed.values():
        for rel, _, _, fp in srcs:
            if rel:
                p = norm_path(fp)
                pre = p[:len(p) - len(rel)]
                count[pre] = count.get(pre, 0) + 1
    return max(count, key=lambda x: count[x]) if count else ""


# --------------------------------------------------------------------------
# the copies of the project
# --------------------------------------------------------------------------

class Copy:
    """A throwaway copy of the project, like core.Workspace, without the
    attachment, the index and the outputs (data/raw, data/processed,
    data/output) nor venvs. Files over 20 MB (model weights) become links
    to the original: only read."""

    def __init__(self, project, prefix, keep=False, source=None):
        self.project = project
        self.keep = keep
        self.root = tempfile.mkdtemp(prefix=prefix)
        if keep:
            core.keep_temp(self.root)
        self.dir = os.path.join(self.root, "project")
        try:
            if source is not None:
                shutil.copytree(source.dir, self.dir, symlinks=True)
            else:
                self._copy()
        except (OSError, shutil.Error) as exc:
            shutil.rmtree(self.root, ignore_errors=True)
            print(core.red("cannot copy the project to a temporary folder: "
                           + core._copy_error(exc)))
            sys.exit(2)

    def _copy(self):
        big = []
        top = self.project

        def ignore(d, names):
            rel = norm_path(os.path.relpath(d, top))
            out = []
            for n in names:
                p = os.path.join(d, n)
                r = n if rel == "." else f"{rel}/{n}"
                if n in SKIP_DIRS and n not in ("build", "dist", "env") or \
                        r in GENERATED:
                    out.append(n)
                elif os.path.isdir(p) and not os.path.islink(p):
                    if os.path.isfile(os.path.join(p, "pyvenv.cfg")):
                        out.append(n)
                elif os.path.isfile(p) and not os.path.islink(p):
                    try:
                        if os.path.getsize(p) > BIG_FILE:
                            out.append(n)
                            big.append(r)
                    except OSError:
                        pass
            return out

        shutil.copytree(top, self.dir, symlinks=True, ignore=ignore)
        core._detach_links(top, self.dir)
        for r in big:
            try:
                os.symlink(os.path.join(top, r), os.path.join(self.dir, r))
            except OSError:
                pass

    def path(self, *parts):
        return os.path.join(self.dir, *parts)

    def tmp(self, name):
        return os.path.join(self.root, name)

    def close(self):
        if self.keep:
            print(core.dim(f"\nbuild directory kept: {self.root}"))
        else:
            shutil.rmtree(self.root, ignore_errors=True)


# --------------------------------------------------------------------------
# the program: which command, which python, how it runs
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
        self.text = plain(out.decode("utf-8", "replace"))
        self.err = plain(err.decode("utf-8", "replace"))
        self.all = self.text + "\n" + self.err
        self.timed_out = timed_out
        self.elapsed = elapsed
        self.traceback = TRACEBACK in self.all
        self.crashed = rc is not None and rc < 0
        self.offline = OFFLINE_RE.search(self.all) is not None
        self.fire_error = FIRE_ERR.search(self.all) is not None

    def broken(self):
        return self.traceback or self.crashed or self.timed_out

    def ok(self):
        return not self.broken() and self.rc == 0 and not self.fire_error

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
        proc = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL,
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
            out, err = proc.communicate(timeout=timeout)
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
    """The project's own venv (uv sync makes .venv): its dependencies are
    there. Else python3."""
    for d in (".venv", "venv", "env"):
        exe = os.path.join(project, d, "bin", "python3")
        if os.path.isfile(exe) and os.access(exe, os.X_OK):
            res = core.run([exe, "-c", "pass"], timeout=20)
            if res.rc == 0:
                return exe, f"{d}/bin/python3"
    return PY, "python3"


def load_toml(path):
    text = read_text(path)
    if text is None:
        return None, None
    try:
        import tomllib
        return tomllib.loads(text), text
    except ImportError:
        return {}, text
    except ValueError:
        return {}, text


def project_scripts(top):
    data, text = load_toml(os.path.join(top, "pyproject.toml"))
    if not text:
        return {}
    if data:
        return dict(data.get("project", {}).get("scripts", {}) or {})
    m = re.search(r"^\[project\.scripts\]\s*$(.*?)(?=^\[|\Z)", text,
                  re.M | re.S)
    out = {}
    for line in (m.group(1).splitlines() if m else []):
        kv = re.match(r"\s*([\w.-]+)\s*=\s*[\"']([\w.:]+)[\"']", line)
        if kv:
            out[kv.group(1)] = kv.group(2)
    return out


def module_exists(top, mod):
    first = mod.split(".")[0]
    return any(os.path.isdir(os.path.join(top, b, first)) or
               os.path.isfile(os.path.join(top, b, first + ".py"))
               for b in ("src", "."))


def entry_head(name, entry):
    mod, _, func = entry.partition(":")
    if not func:
        return ["-m", mod], f"python -m {mod}"
    code = (f"import sys; from {mod} import {func.split('.')[0]} as _e; "
            f"sys.argv[0] = {name!r}; sys.exit(_e())")
    return ["-c", code], f"{name} (from {entry})"


def find_command(top):
    """(argv after python, shown form, how found) or (None, None, why)."""
    if os.path.isfile(os.path.join(top, "src", "__main__.py")):
        return ["-m", "src"], "python -m src", "src/__main__.py"
    for base in ("src", "."):
        if os.path.isfile(os.path.join(top, base, "student",
                                       "__main__.py")):
            return ["-m", "student"], "python -m student", \
                "the student package"
    scripts = project_scripts(top)
    text = core.makefile_text(top)
    if text and "run" in core.makefile_targets(text) and core.have("make"):
        res = core.run(["make", "-n", "run"], cwd=top, timeout=30,
                       env={"MAKEFLAGS": ""})
        for line in core.output(res).splitlines():
            try:
                toks = shlex.split(line)
            except ValueError:
                continue
            for i, tok in enumerate(toks):
                if tok == "-m" and i + 1 < len(toks) and \
                        module_exists(top, toks[i + 1]):
                    mod = toks[i + 1]
                    return ["-m", mod], f"python -m {mod}", "make -n run"
                if tok.endswith(".py") and os.path.isfile(
                        os.path.join(top, tok)):
                    return [tok], f"python {tok}", "make -n run"
                if tok in scripts and i and toks[i - 1] == "run":
                    head, shown = entry_head(tok, scripts[tok])
                    return head, shown, "make -n run"
    if len(scripts) == 1:
        name, entry = next(iter(scripts.items()))
        head, shown = entry_head(name, entry)
        return head, shown, "[project.scripts] of pyproject.toml"
    for base in ("src", "."):
        try:
            names = sorted(os.listdir(os.path.join(top, base)))
        except OSError:
            continue
        for d in names:
            if d not in SKIP_DIRS and os.path.isfile(
                    os.path.join(top, base, d, "__main__.py")):
                return ["-m", d], f"python -m {d}", \
                    f"{base}/{d}/__main__.py".replace("./", "")
    mains = []
    for f in py_files(top):
        rel = norm_path(os.path.relpath(f, top))
        if is_test_file(rel) or rel.count("/") > 2:
            continue
        if re.search(r"__name__\s*==\s*['\"]__main__['\"]",
                     read_text(f) or ""):
            mains.append(rel)
    if mains:
        mains.sort(key=lambda n: (not re.search(r"main|cli|rag", n), n))
        return [mains[0]], f"python {mains[0]}", \
            f"{mains[0]} (has a __main__ block)"
    return None, None, "no src/__main__.py, no `run` rule running " \
        "Python, no [project.scripts], no __main__.py"


def child_env(cwd):
    env = dict(os.environ)
    for k in list(env):
        if k.endswith(("_API_KEY", "_TOKEN")) or k in (
                "DISPLAY", "WAYLAND_DISPLAY", "PYTHONPATH", "PYTHONSTARTUP",
                "PYTHONHOME", "VIRTUAL_ENV", "CONDA_PREFIX"):
            env.pop(k, None)
    env.update({
        "PYTHONPATH": os.pathsep.join([os.path.join(cwd, "src"), cwd]),
        "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8",
        "PYTHONUNBUFFERED": "1", "COLUMNS": "160", "PAGER": "cat",
        "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
        "HF_DATASETS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
        "UV_OFFLINE": "1", "TOKENIZERS_PARALLELISM": "false",
        "MPLBACKEND": "Agg"})
    return env


class Ctx:
    def __init__(self, args, rep, ws):
        self.args = args
        self.rep = rep
        self.ws = ws
        self.project = args.project
        self.head, self.shown_head, self.how = find_command(ws.dir)
        self.python, self.python_name = find_python(args.project)
        self.slots = threading.BoundedSemaphore(max(2, os.cpu_count() or 2))
        self.lock = threading.Lock()
        self.jobs = {}
        self.copies = []
        self.state = {"missing": None}

    @property
    def missing(self):
        return self.state["missing"]

    def once(self, name, fn):
        """fn() run once, its result shared by every group."""
        with self.lock:
            fut = self.jobs.get(name)
            mine = fut is None
            if mine:
                fut = self.jobs[name] = futures.Future()
        if mine:
            try:
                fut.set_result(fn())
            except BaseException as exc:
                fut.set_exception(exc)
        return fut.result()

    def copy(self, name):
        def make():
            c = Copy(self.project, f"42next-rag-{name}-", keep=self.args.keep,
                     source=self.ws)
            with self.lock:
                self.copies.append(c)
            return c
        return self.once("copy:" + name, make)

    def shown(self, args):
        return f"{self.python_name} {self.shown_head.split(' ', 1)[-1]} " \
            + " ".join(shlex.quote(a) for a in args)

    def run(self, cwd, args, timeout=TIMEOUT):
        if STOPPING.is_set():
            raise KeyboardInterrupt
        with self.slots:
            out = run_program([self.python] + self.head + args, cwd, timeout,
                              child_env(cwd))
        mod = re.search(r"ModuleNotFoundError: No module named "
                        r"'([\w.]+)'", out.all)
        if mod and not module_exists(cwd, mod.group(1)):
            self.state["missing"] = mod.group(1).split(".")[0]
        return out

    def probe(self):
        """`--help` once: is the program runnable at all?"""
        return self.once("probe", lambda: self.run(self.copy("cli").dir,
                                                   ["--help"]))


def ready(ctx, gid):
    """The program can run (else one SKIP for the group)."""
    rep = ctx.rep
    if ctx.head is None:
        rep.skip(gid, "no command found to run the program (see files)")
        return False
    ctx.probe()
    return not missing_skip(ctx, gid)


def missing_skip(ctx, what="rest of this group"):
    if ctx.missing:
        ctx.rep.skip(what, f"the program needs the module '{ctx.missing}': "
                     "run make install (uv sync) in the project, 42next "
                     "uses its .venv")
        return True
    return False


def outcome_skip(ctx, out, what):
    """SKIP for a run that could not work here (module, model)."""
    if out.offline and (out.broken() or out.rc):
        ctx.rep.skip(what, MODEL_SKIP)
        return True
    return missing_skip(ctx, what)


# --------------------------------------------------------------------------
# reading the sources
# --------------------------------------------------------------------------

class Static:
    """The project's Python files, parsed once."""

    def __init__(self, top):
        self.top = top
        self.trees = {}
        self.texts = {}
        self.broken = []
        for f in py_files(top):
            rel = norm_path(os.path.relpath(f, top))
            text = read_text(f) or ""
            self.texts[rel] = text
            try:
                self.trees[rel] = ast.parse(text)
            except (SyntaxError, ValueError):
                self.broken.append(rel)

    def code(self):
        """(rel, tree) of the files that are not tests."""
        return [(r, t) for r, t in self.trees.items()
                if not is_test_file(r)]

    def imports(self):
        out = []
        for rel, tree in self.code():
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    out += [(a.name, rel, node.lineno) for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module and \
                        not node.level:
                    out.append((node.module, rel, node.lineno))
        return out

    def imported(self, *names):
        return [x for x in self.imports()
                if x[0].split(".")[0] in names]

    def strings(self):
        out = []
        for _, tree in self.code():
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and \
                        isinstance(node.value, str):
                    out.append(node.value)
        return out

    def classes(self):
        """{name: (node, rel)} of every class (the last one wins)."""
        out = {}
        for rel, tree in self.code():
            for node in ast.walk(tree):
                if isinstance(node, ast.ClassDef):
                    out[node.name] = (node, rel)
        return out

    def functions(self):
        """{name: [FunctionDef]}"""
        out = {}
        for _, tree in self.code():
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out.setdefault(node.name, []).append(node)
        return out

    def fire_commands(self):
        """{command: FunctionDef or None} of what fire.Fire() exposes."""
        cls = self.classes()
        funcs = self.functions()
        out = {}
        for _, tree in self.code():
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                f = node.func
                name = f.attr if isinstance(f, ast.Attribute) else \
                    f.id if isinstance(f, ast.Name) else None
                if name != "Fire" or not node.args:
                    continue
                arg = node.args[0]
                if isinstance(arg, ast.Call):
                    arg = arg.func
                if isinstance(arg, ast.Name) and arg.id in cls:
                    for item in cls[arg.id][0].body:
                        if isinstance(item, (ast.FunctionDef,
                                             ast.AsyncFunctionDef)) and \
                                not item.name.startswith("_"):
                            out[item.name] = item
                elif isinstance(arg, ast.Dict):
                    for k, v in zip(arg.keys, arg.values):
                        if isinstance(k, ast.Constant) and \
                                isinstance(k.value, str):
                            fn = funcs.get(v.id, [None])[0] \
                                if isinstance(v, ast.Name) else None
                            out[k.value] = fn
        return out


def static(ctx):
    return ctx.once("static", lambda: Static(ctx.ws.dir))


# --------------------------------------------------------------------------
# the pipeline on the tester's corpus (index once, then the searches)
# --------------------------------------------------------------------------

def place_corpus(ctx, top):
    """The corpus where the program reads it: data/raw/vllm-0.10.1 (the
    subject), and any other vllm path written in the sources."""
    write_corpus(os.path.join(top, RAW_REL))
    st = static(ctx)
    more = set()
    for s in st.strings():
        p = norm_path(s.strip()).rstrip("/")
        if "vllm" in p.lower() and "/" in p and len(p) < 100 and \
                re.fullmatch(r"[\w.\-/]+", p) and not \
                p.lower().endswith((".zip", ".json", ".py", ".md", ".txt",
                                    ".pkl", ".npy")) and \
                not p.startswith("..") and \
                not RAW_REL.startswith(p) and not p.startswith(RAW_REL):
            more.add(p)
    for p in sorted(more)[:3]:
        if not os.path.exists(os.path.join(top, p)):
            write_corpus(os.path.join(top, p))
    if any("zipfile" in t or ".zip" in t for t in st.texts.values()):
        zip_corpus(os.path.join(top, RAW_REL),
                   os.path.join(top, "data", "raw", "vllm-0.10.1.zip"))


class Result:
    """One search_dataset / answer_dataset run and the file it wrote."""

    def __init__(self, out, path, how, data, err):
        self.out = out
        self.path = path
        self.how = how
        self.data = data
        self.err = err


def load_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh), None
    except (OSError, ValueError) as exc:
        return None, str(exc)[:200]


def saved_file(top, save_rel, input_rel):
    """The JSON file a *_dataset command wrote: save_directory/<input file
    name> (the subject's example), else the newest JSON file in it."""
    want = os.path.join(top, save_rel, os.path.basename(input_rel))
    if os.path.isfile(want):
        return want, "same name"
    found = []
    for d, _, names in os.walk(os.path.join(top, save_rel)):
        found += [os.path.join(d, n) for n in names if n.endswith(".json")]
    if found:
        return max(found, key=os.path.getmtime), "other name"
    return None, None


def run_dataset(ctx, top, cmd, input_flag, input_rel, save_rel, k=None,
                timeout=300):
    args = [cmd, input_flag, input_rel]
    if k is not None:
        args += ["--k", str(k)]
    args += ["--save_directory", save_rel]
    out = ctx.run(top, args, timeout)
    path, how = saved_file(top, save_rel, input_rel)
    data, err = load_json(path) if path else (None, None)
    res = Result(out, path, how, data, err)
    res.args = args
    return res


def report_result(ctx, label, res, cmd_quote, slow_ok=False):
    """KO / SKIP for a *_dataset run; the JSON data when there is one.
    slow_ok: a timeout is a SKIP (a model on this machine's CPU)."""
    rep = ctx.rep
    out = res.out
    where = "run: " + ctx.shown(res.args)
    if outcome_skip(ctx, out, label):
        return None
    if out.traceback or out.crashed:
        ko(rep, f"{label}: no crash", False, "crash", got=out.status(),
           detail=traceback_tail(out.all) + "\n" + where)
        return None
    if out.timed_out and slow_ok:
        rep.skip(label, f"{out.status()}: the model is too slow on this "
                 "machine's CPU (the subject sets no time per answer)")
        return None
    if out.timed_out:
        ko(rep, f"{label}: finishes", False, "crash", got=out.status(),
           detail=where)
        return None
    if out.fire_error:
        ko(rep, f"{label}: the subject's arguments accepted", False,
           cmd_quote, got=tail(out.all, 3), detail=where)
        return None
    if res.path is None:
        ko(rep, f"{label}: results saved in the save_directory", False,
           cmd_quote, got=f"{out.status()}, no JSON file in "
           f"{res.args[-1]}", detail=f"output:\n{tail(out.all, 4)}\n{where}")
        return None
    if res.how == "other name":
        warn(rep, f"{label}: saved as {os.path.basename(res.path)}, the "
             "subject keeps the name of the input file", where, "saved")
    if res.err:
        ko(rep, f"{label}: a JSON file", False, "search_out", got=res.err,
           detail=where)
        return None
    return res.data


class Pipe:
    def __init__(self, top):
        self.top = top
        self.index = None
        self.cold = None
        self.res = {}           # docs / code -> Result
        self.checked = {}       # docs / code -> (Problems, parsed) or None
        self.prefix = ""


def index_ok(out):
    return out is not None and out.ok() and not out.offline


def pipe(ctx):
    def build():
        c = ctx.copy("pipe")
        place_corpus(ctx, c.dir)
        write_inputs(c.dir)
        p = Pipe(c.dir)
        p.index = ctx.run(c.dir, ["index", "--max_chunk_size", "2000"],
                          INDEX_TIMEOUT)
        if not index_ok(p.index):
            return p
        with futures.ThreadPoolExecutor(3) as pool:
            cold = pool.submit(ctx.run, c.dir,
                               ["search", QUESTIONS[0].text, "--k", "5"], 90)
            jobs = {kind: pool.submit(
                run_dataset, ctx, c.dir, "search_dataset", "--dataset_path",
                INPUTS[kind], "data/output/search_results"
                + ("" if kind == "docs" else "_code"), 10)
                for kind in INPUTS}
            p.cold = cold.result()
            p.res = {kind: j.result() for kind, j in jobs.items()}
        corpus = Corpus(CORPUS)
        for kind, res in p.res.items():
            if res.data is not None and res.out.ok():
                qids = {q.qid for q in QUESTIONS if q.kind == kind}
                p.checked[kind] = validate(res.data, qids, 10, corpus)
        p.prefix = prefix_of({q: s for chk in p.checked.values()
                              for q, s in chk[1].items()})
        return p
    return ctx.once("pipe", build)


def report_index(ctx, out, label):
    """KO / SKIP for an index run. True when it worked."""
    rep = ctx.rep
    where = "run: " + ctx.shown(["index", "--max_chunk_size", "2000"])
    if outcome_skip(ctx, out, label):
        return False
    if out.traceback or out.crashed:
        ko(rep, f"{label}: no crash", False, "crash", got=out.status(),
           detail=traceback_tail(out.all) + "\n" + where)
    elif out.timed_out:
        ko(rep, f"{label}: done in 5 minutes", False, "index_time",
           got=out.status(), detail=where)
    elif out.fire_error:
        ko(rep, f"{label}: --max_chunk_size accepted", False, "index_cmd",
           got=tail(out.all, 3), detail=where)
    elif out.rc != 0:
        ko(rep, f"{label}: exit code 0", False, "index_cmd",
           got=out.status(), detail=f"output:\n{tail(out.all, 4)}\n{where}")
    else:
        return True
    return False


def need_index(ctx, p, what):
    if p.index is None or not index_ok(p.index):
        if p.index is None or not outcome_skip(ctx, p.index, what):
            ctx.rep.skip(what, "index failed on the tester's corpus "
                         "(see index)")
        return False
    return True


# --------------------------------------------------------------------------
# groups: files, makefile, lint, models, readme, repo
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


IMPORT_TO_DIST = {"sklearn": "scikit-learn", "yaml": "pyyaml",
                  "rank_bm25": "rank-bm25", "PIL": "pillow",
                  "dotenv": "python-dotenv", "cv2": "opencv-python",
                  "faiss": "faiss-cpu", "bs4": "beautifulsoup4",
                  "Levenshtein": "python-levenshtein", "attr": "attrs",
                  "google": "protobuf", "jwt": "pyjwt"}
STDLIB = set(getattr(sys, "stdlib_module_names", ())) | {
    "__future__", "typing", "os", "sys", "re", "json", "pathlib", "time",
    "math", "uuid", "collections", "dataclasses", "abc", "enum", "functools",
    "itertools", "logging", "argparse", "zipfile", "shutil", "pickle",
    "subprocess", "contextlib", "string", "heapq", "hashlib", "glob",
    "tomllib", "ast", "io", "textwrap", "unicodedata", "statistics",
    "concurrent", "threading", "multiprocessing", "random", "tempfile",
    "datetime", "warnings", "traceback", "copy", "csv", "operator"}


def canon_dist(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def py_allows(spec, minor):
    """Does a requires-python specifier allow Python 3.<minor>?"""
    want = f"3.{minor}"
    for part in spec.split(","):
        m = re.match(r"\s*(~=|==|!=|<=|>=|<|>)\s*([\d.*]+)", part)
        if not m:
            continue
        op, ver = m.groups()
        if "*" in ver:
            pre = ver.replace(".*", "")
            hit = want == pre or want.startswith(pre + ".") or pre == "3"
            if (op == "==") != hit:
                return False
            continue
        v = tuple(int(x) for x in ver.split(".") if x.isdigit())
        me = (3, minor, 99) if op in ("<=", ">") else (3, minor, 0)
        cmp = (me > v) - (me < v)
        if op == ">=" and cmp < 0 or op == ">" and cmp <= 0 or \
                op == "<" and cmp >= 0 or \
                op == "<=" and (3, minor) > v[:2] or \
                op == "==" and v[:2] != (3, minor) or \
                op == "~=" and (3, minor) < v[:2]:
            return False
    return True


def py310_ok(spec):
    """Does a requires-python specifier allow Python 3.10 or later?"""
    return any(py_allows(spec, minor) for minor in range(10, 16))


def group_files(ctx):
    rep = ctx.rep
    rep.section("files")
    top = ctx.ws.dir
    try:
        names = sorted(os.listdir(top))
    except OSError:
        names = []
    tracked = git_files(ctx.project)
    for name, quote in (("README.md", "repo_files"),
                        ("pyproject.toml", "repo_files"),
                        ("uv.lock", "uv"), ("Makefile", "makefile"),
                        (".gitignore", "gitignore")):
        ok = name in names
        alt = [n for n in names if n.lower() == name.lower() and n != name]
        ko(rep, f"{name} at the root", ok, quote,
           got=None if ok else (f"{alt[0]} (wrong case)" if alt
                                else "missing"))
        if ok and tracked is not None and name not in tracked:
            ko(rep, f"{name} committed in git", False, quote,
               got="not tracked by git (ignored or not added)")
    src = os.path.join(top, "src")
    src_py = py_files(src) if os.path.isdir(src) else []
    ko(rep, "src/ with the implementation", bool(src_py), "repo_files",
       got=None if src_py else ("src/ has no .py file" if os.path.isdir(src)
                                else "no src/ folder"))
    if tracked is not None and src_py and not any(
            f.startswith("src/") and f.endswith(".py") for f in tracked):
        ko(rep, "src/ committed in git", False, "repo_files",
           got="no file of src/ tracked by git")
    if ".gitignore" in names:
        text = read_text(os.path.join(top, ".gitignore")) or ""
        if not re.search(r"__pycache__|\*\.py\[?c", text):
            warn(rep, ".gitignore does not ignore __pycache__ / *.pyc",
                 quote="gitignore")
    ok = ctx.head == ["-m", "src"]
    ko(rep, "src/__main__.py: runs as `python -m src <command>`", ok,
       "src_module", got=None if ok else (
           f"no src/__main__.py, found: {ctx.shown_head} ({ctx.how})"
           if ctx.head else ctx.how))
    if ctx.head == ["-m", "student"]:
        rep.old_subject("the commands run as `python -m student` (now "
                        "`python -m src`)")
    if ctx.head is not None:
        rep.info(f"program: {ctx.shown(['<command>'])}  (from {ctx.how})")
    if ctx.python_name == "python3":
        rep.info("no .venv in the project: the program runs with python3 "
                 "(make install / uv sync makes .venv)")
    check_pyproject(ctx, top)


def check_pyproject(ctx, top):
    rep = ctx.rep
    data, text = load_toml(os.path.join(top, "pyproject.toml"))
    if text is None:
        return
    proj = (data or {}).get("project", {}) if data else {}
    req = proj.get("requires-python") if proj else None
    if req is None:
        m = re.search(r"requires-python\s*=\s*[\"']([^\"']+)", text)
        req = m.group(1) if m else None
    pin = read_text(os.path.join(top, ".python-version"))
    if req and not py310_ok(req):
        warn(rep, f"requires-python = \"{req}\" allows no Python from 3.10 "
             "on", quote="python")
    if pin and re.match(r"\s*3\.(\d+)", pin) and \
            int(re.match(r"\s*3\.(\d+)", pin).group(1)) < 10:
        warn(rep, f".python-version: {pin.strip()} (older than 3.10)",
             quote="python")
    deps = proj.get("dependencies") if proj else None
    if deps is None:
        m = re.search(r"^dependencies\s*=\s*\[(.*?)\]", text, re.M | re.S)
        deps = re.findall(r"[\"']([^\"']+)[\"']", m.group(1)) if m else []
    declared = set()
    for d in deps or []:
        m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", str(d))
        if m:
            declared.add(canon_dist(m.group(1)))
    st = static(ctx)
    local = set()
    for rel in st.texts:
        parts = rel.split("/")
        local.add(parts[0][:-3] if parts[0].endswith(".py") else parts[0])
        if parts[0] == "src" and len(parts) > 1:
            local.add(parts[1][:-3] if parts[1].endswith(".py")
                      else parts[1])
    undeclared = {}
    for name, rel, no in st.imports():
        first = name.split(".")[0]
        if first in STDLIB or first in local or first.startswith("_"):
            continue
        dist = canon_dist(IMPORT_TO_DIST.get(first, first))
        if dist not in declared and canon_dist(first) not in declared:
            undeclared.setdefault(first, f"{rel}:{no}")
    if undeclared:
        warn(rep, "imported but not in the pyproject.toml dependencies: "
             + ", ".join(sorted(undeclared)),
             "\n".join(f"{m}: {w}" for m, w in sorted(undeclared.items())[:6])
             + "\nuv sync / make install would not install them", "uv")


def make_dry(top, target):
    res = core.run(["make", "-n", target], cwd=top, timeout=30,
                   env={"MAKEFLAGS": ""})
    return res.rc, core.output(res)


def group_makefile(ctx):
    rep = ctx.rep
    rep.section("makefile")
    if not core.have("make"):
        rep.skip("makefile", "make not installed")
        return
    ws = ctx.copy("make")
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
        _, out = make_dry(ws.dir, "lint")
        has_f = re.search(r"\bflake8\b", out)
        has_m = re.search(r"\bmypy\b", out)
        ko(rep, "make lint runs flake8 and mypy", bool(has_f and has_m),
           "lint", got="make -n lint: " + tail(out, 4).replace("\n", " ; "))
        mypy_lines = [ln for ln in out.splitlines()
                      if re.search(r"\bmypy\b", ln)]
        joined = " ".join(mypy_lines)
        missing = [f for f in LINT_FLAGS if f not in joined]
        ko(rep, "make lint: mypy with the subject's flags", not missing,
           "lint", got=None if not missing else "missing: "
           + " ".join(missing), detail="mypy line: "
           + (mypy_lines[0].strip()[:200] if mypy_lines else "none"))
    if "debug" in targets:
        _, out = make_dry(ws.dir, "debug")
        ok = re.search(r"\bpdb\b", out) is not None
        ko(rep, "make debug uses pdb", ok, "debug",
           got=None if ok else "make -n debug: "
           + tail(out, 3).replace("\n", " ; "))
    if "run" in targets:
        _, out = make_dry(ws.dir, "run")
        ok = re.search(r"\.py\b|-m\s+\w|\buv\s+run\b", out) is not None
        ko(rep, "make run executes the main script", ok, "run",
           got=None if ok else "make -n run: "
           + tail(out, 3).replace("\n", " ; "))
    if "install" in targets:
        _, out = make_dry(ws.dir, "install")
        ok = re.search(r"\buv\b", out) is not None
        ko(rep, "make install uses uv", ok, "uv",
           got=None if ok else "make -n install: "
           + tail(out, 3).replace("\n", " ; "))
    if "clean" in targets:
        check_clean(rep, ws)


def check_clean(rep, ws):
    made = ["__pycache__", ".mypy_cache"]
    for f in py_files(ws.dir):
        d = os.path.relpath(os.path.dirname(f), ws.dir)
        if d != ".":
            made.append(os.path.join(d, "__pycache__").replace(os.sep, "/"))
    made = list(dict.fromkeys(made))[:40]
    for d in made:
        os.makedirs(ws.path(d), exist_ok=True)
        with open(os.path.join(ws.path(d), "x.cpython-3.pyc"), "wb") as fh:
            fh.write(b"\0")
    res = core.run(["make", "clean"], cwd=ws.dir, timeout=60)
    left = [d for d in made if os.path.exists(ws.path(d))]
    ko(rep, "make clean removes __pycache__ and .mypy_cache",
       res.rc == 0 and not left, "clean",
       got=("still there: " + ", ".join(left[:6])) if left else
       (None if res.rc == 0 else
        "make clean failed: " + tail(core.output(res), 3)))


def group_lint(ctx):
    rep = ctx.rep
    rep.section("lint")
    top = ctx.ws.dir
    if not py_files(top):
        rep.skip("lint", "no .py file")
        return
    st = static(ctx)
    with futures.ThreadPoolExecutor(2) as pool:
        flake = pool.submit(core.run, ["flake8", "."], cwd=top,
                            timeout=300) if core.have("flake8") else None

        def mypy():
            with core.mypy_cache(ctx.ws.tmp("mypy-cache")) as cache:
                return core.run(["mypy", "."] + list(LINT_FLAGS)
                                + ["--cache-dir", cache], cwd=top,
                                timeout=600)
        typed = pool.submit(mypy) if core.have("mypy") else None
        missing, total = [], 0
        for rel, tree in st.trees.items():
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
    if missing:
        warn(rep, f"{len(missing)}/{total} functions / classes without a "
                  "docstring", "\n".join(missing[:8])
             + (f"\n... +{len(missing) - 8} more" if len(missing) > 8
                else ""), quote="docstring")
    elif total:
        rep.check(f"docstrings: {total} functions / classes", True)
    if st.imported("tqdm"):
        rep.check("tqdm imported (progress bars)", True)
    else:
        warn(rep, "tqdm never imported: no progress bar", quote="tqdm")


# the subject's models: name -> {field: type}
MODELS = {
    "MinimalSource": {"file_path": "str", "first_character_index": "int",
                      "last_character_index": "int"},
    "UnansweredQuestion": {"question_id": "str", "question": "str"},
    "AnsweredQuestion": {"question_id": "str", "question": "str",
                         "sources": "List[MinimalSource]", "answer": "str"},
    "RagDataset": {"rag_questions":
                   "List[AnsweredQuestion | UnansweredQuestion]"},
    "MinimalSearchResults": {"question_id": "str", "question": "str",
                             "retrieved_sources": "List[MinimalSource]"},
    "MinimalAnswer": {"question_id": "str", "question": "str",
                      "retrieved_sources": "List[MinimalSource]",
                      "answer": "str"},
    "StudentSearchResults": {"search_results": "List[MinimalSearchResults]",
                             "k": "int"},
    "StudentSearchResultsAndAnswer": {"search_results":
                                      "List[MinimalAnswer]", "k": "int"},
}
PYDANTIC_BASES = {"BaseModel", "RootModel", "BaseSettings", "GenericModel"}
NOT_A_MODEL = re.compile(r"Exception|Error|Warning|Enum|Protocol|TypedDict|"
                         r"NamedTuple|TestCase|Thread|Generic$")


def canon_type(node):
    """A type annotation written one way: List -> list, Optional and Union
    -> sorted a|b, typing. dropped."""
    if node is None:
        return ""
    if isinstance(node, ast.Constant):
        if node.value is None:
            return "None"
        if isinstance(node.value, str):
            try:
                return canon_type(ast.parse(node.value, mode="eval").body)
            except SyntaxError:
                return node.value
        return repr(node.value)
    if isinstance(node, ast.Name):
        return {"List": "list", "Dict": "dict", "Tuple": "tuple",
                "Set": "set"}.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        return canon_type(ast.Name(id=node.attr))
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        parts = canon_type(node.left).split("|") + \
            canon_type(node.right).split("|")
        return "|".join(sorted(set(parts)))
    if isinstance(node, ast.Subscript):
        base = canon_type(node.value)
        sl = node.slice
        items = sl.elts if isinstance(sl, ast.Tuple) else [sl]
        args = [canon_type(x) for x in items]
        if base == "Union":
            return "|".join(sorted({p for a in args for p in a.split("|")}))
        if base == "Optional":
            return "|".join(sorted(set(args[0].split("|")) | {"None"}))
        if base == "Annotated":
            return args[0]
        return f"{base}[{','.join(args)}]"
    return ast.unparse(node)


def class_fields(classes, name, seen=None):
    """{field: annotation node} of a class, with the fields of its
    project bases."""
    seen = seen or set()
    if name in seen or name not in classes:
        return {}
    seen.add(name)
    node = classes[name][0]
    out = {}
    for b in node.bases:
        bn = b.id if isinstance(b, ast.Name) else \
            b.attr if isinstance(b, ast.Attribute) else None
        if bn:
            out.update(class_fields(classes, bn, seen))
    for item in node.body:
        if isinstance(item, ast.AnnAssign) and \
                isinstance(item.target, ast.Name):
            out[item.target.id] = item.annotation
    return out


def pydantic_kind(classes, name, pyd_dataclass, seen=None):
    """"model", "other" (cannot be a model: exception, Enum...) or None."""
    seen = seen or set()
    if name in seen or name not in classes:
        return None
    seen.add(name)
    node, rel = classes[name]
    for d in node.decorator_list:
        text = ast.unparse(d)
        if "pydantic" in text or (rel in pyd_dataclass and
                                  re.match(r"dataclass\b", text)):
            return "model"
    other = None
    for b in node.bases:
        bn = b.id if isinstance(b, ast.Name) else \
            b.attr if isinstance(b, ast.Attribute) else ast.unparse(b)
        if bn in PYDANTIC_BASES or bn.split("[")[0] in PYDANTIC_BASES:
            return "model"
        sub = pydantic_kind(classes, bn, pyd_dataclass, seen)
        if sub == "model":
            return "model"
        if sub == "other" or NOT_A_MODEL.search(bn):
            other = "other"
    return other


def data_only(node):
    """A class that only holds data: a (non pydantic) dataclass, a
    NamedTuple / TypedDict, or a body of annotated fields only."""
    bases = {ast.unparse(b).split(".")[-1] for b in node.bases}
    if bases & {"NamedTuple", "TypedDict"}:
        return True
    if any(re.match(r"(dataclasses\.)?dataclass\b", ast.unparse(d))
           for d in node.decorator_list):
        return True
    if bases - {"object"}:
        return False
    body = [x for x in node.body if not (
        isinstance(x, ast.Expr) and isinstance(x.value, ast.Constant))]
    return bool(body) and all(isinstance(x, ast.AnnAssign) for x in body)


def group_models(ctx):
    rep = ctx.rep
    rep.section("models")
    st = static(ctx)
    if not st.trees:
        rep.skip("models", "no .py file")
        return
    classes = st.classes()
    pyd_dc = {rel for rel, tree in st.code()
              for node in ast.walk(tree)
              if isinstance(node, ast.ImportFrom) and node.module and
              node.module.startswith("pydantic.dataclasses")}
    plain = []
    for name, (node, rel) in sorted(classes.items(),
                                    key=lambda x: (x[1][1], x[1][0].lineno)):
        if name not in MODELS and data_only(node) and \
                pydantic_kind(classes, name, pyd_dc) != "model":
            plain.append(f"{rel}:{node.lineno} class {name}")
    if plain:
        warn(rep, f"{len(plain)} data class(es) that are not pydantic "
             "models", "\n".join(plain[:6]) + "\nthey only hold data: if "
             "they go from one stage to another, the subject wants pydantic",
             "pydantic")
    for model, fields in MODELS.items():
        if model not in classes:
            ko(rep, f"model {model}", False, "models", got="no such class")
            continue
        node, rel = classes[model]
        if pydantic_kind(classes, model, pyd_dc) != "model":
            ko(rep, f"model {model} is a pydantic model", False, "models",
               got="not a pydantic BaseModel", detail=f"{rel}:{node.lineno}")
            continue
        have = class_fields(classes, model)
        miss = [f for f in fields if f not in have]
        if miss:
            ko(rep, f"model {model}: fields " + ", ".join(fields), False,
               "models", got="missing: " + ", ".join(miss),
               detail=f"{rel}:{node.lineno}")
            continue
        diff = []
        for f, want in fields.items():
            exp = canon_type(ast.parse(want, mode="eval").body)
            got = canon_type(have[f])
            if exp != got:
                diff.append(f"{f}: {ast.unparse(have[f])} (subject: {want})")
        if diff:
            warn(rep, f"model {model}: other field types", "\n".join(diff)
                 + f"\n{rel}:{node.lineno}", "models")
        else:
            rep.check(f"model {model}", True)


README_EXTRA = [
    ("System architecture", r"architecture|pipeline|component",
     "readme_arch"),
    ("Chunking strategy", r"chunk", "readme_chunk"),
    ("Retrieval method", r"retriev|bm25|tf-?idf|ranking", "readme_retrieval"),
    ("Performance analysis", r"recall|performance|latency", "readme_perf"),
    ("Design decisions", r"design|decision|choice|trade-?off",
     "readme_design"),
    ("Challenges faced", r"challenge|difficult|problem|issue",
     "readme_challenges"),
]
EN_WORDS = {"the", "and", "is", "of", "to", "with", "this", "for", "are",
            "it", "in", "you", "your"}
OTHER_WORDS = {"le", "la", "les", "des", "est", "et", "une", "pour", "avec",
               "dans", "du", "el", "los", "las", "del", "que", "con", "por",
               "una", "para", "um", "uma", "não", "il", "di", "che", "der",
               "die", "und", "ist"}


def group_readme(ctx):
    rep = ctx.rep
    rep.section("readme")
    top = ctx.ws.dir
    if not core.check_readme(rep, top):
        return
    text = read_text(os.path.join(top, "README.md")) or ""
    low = text.lower()
    heads = " ".join(core.readme_headings(text.splitlines()))
    for name, pattern, quote in README_EXTRA:
        in_head = re.search(pattern, heads)
        ok = in_head or re.search(pattern, low)
        ko(rep, f"{name} ({'a heading' if in_head else 'in the text'})"
           if ok else name, bool(ok), quote)
    usage = re.search(r"usage|example", low) and re.search(
        r"python3? -m|uv run|\bmake \w", text)
    ko(rep, "Example usage (with commands)", bool(usage), "readme_usage",
       got=None if usage else "no usage / example with a command line")
    words = re.findall(r"[a-zà-ÿ]+", low)
    en = sum(w in EN_WORDS for w in words)
    oth = sum(w in OTHER_WORDS for w in words)
    ko(rep, "written in English", not (oth > en and oth >= 20), "english",
       got=None if not (oth > en and oth >= 20) else
       f"{oth} French / Spanish / ... words, {en} English ones")


WEIGHTS = (".safetensors", ".bin", ".pt", ".pth", ".gguf", ".onnx", ".ckpt",
           ".h5", ".npy", ".npz", ".pkl", ".pickle", ".faiss", ".parquet")


def group_repo(ctx):
    rep = ctx.rep
    rep.section("repo")
    core.check_repo(rep, ctx.project)
    tracked = git_files(ctx.project)
    if tracked is None:
        return
    bad = []
    for f in sorted(tracked):
        low = f.lower()
        why = None
        if re.match(r"data/(raw|processed|output)/", f):
            why = "generated or attachment"
        elif re.search(r"(^|/)vllm-[\d.]+(/|\.zip$)", f):
            why = "the vLLM attachment"
        elif low.endswith(WEIGHTS):
            why = "weights / index"
        elif re.search(r"(^|/)(bm25_index|chunks|search_results|"
                       r"search_results_and_answer)/", f):
            why = "generated output"
        else:
            try:
                if os.path.getsize(ctx.ws.path(f)) > 5 << 20:
                    why = "over 5 MB"
            except OSError:
                pass
        if why:
            bad.append(f"{f} ({why})")
    ko(rep, "no data, model weights or generated output in git", not bad,
       "no_data", got=None if not bad else f"{len(bad)} file(s)",
       detail="\n".join(bad[:8]) + (f"\n... +{len(bad) - 8} more"
                                    if len(bad) > 8 else "")
       if bad else None)
    junk = sorted({f.split("/")[0] + "/" for f in tracked
                   if re.match(r"(\.?venv|env|build|[^/]*\.egg-info)/", f)})
    if junk:
        warn(rep, "build or venv folders in git: " + ", ".join(junk))


# --------------------------------------------------------------------------
# group: cli
# --------------------------------------------------------------------------

def EVAL_ARGS(results_rel, truth_rel):
    """evaluate's arguments, as the subject writes them."""
    return ["--student_search_results_path", results_rel, "--dataset_path",
            truth_rel]


def eval_args(ctx, results_rel, truth_rel, k=10):
    """The arguments of evaluate, guessed from its signature: None when
    they cannot be."""
    st = static(ctx)
    fn = st.fire_commands().get("evaluate") or \
        (st.functions().get("evaluate") or [None])[0]
    if fn is None:
        return None
    params = [a.arg for a in fn.args.args + fn.args.kwonlyargs
              if a.arg not in ("self", "cls")]
    n_def = len(fn.args.defaults)
    pos = [a.arg for a in fn.args.args if a.arg not in ("self", "cls")]
    required = set(pos[:len(pos) - n_def] if n_def else pos)
    required |= {a.arg for a, d in zip(fn.args.kwonlyargs,
                                       fn.args.kw_defaults) if d is None}
    args = []
    used = set()
    for p in params:
        low = p.lower()
        if re.search(r"student|result|search|pred|retriev|output|answer_"
                     r"path", low) and "results" not in used:
            args += [f"--{p}", results_rel]
            used.add("results")
        elif re.search(r"dataset|truth|ground|gold|answered|reference|"
                       r"expected|label", low) and "truth" not in used:
            args += [f"--{p}", truth_rel]
            used.add("truth")
        elif low in ("k", "top_k", "topk"):
            args += [f"--{p}", str(k)]
        elif re.search(r"context|chunk", low) and p in required:
            args += [f"--{p}", "2000"]
        elif p in required:
            return None
    return args if used == {"results", "truth"} else None


BAD_DATASETS = {
    "invalid.json": "{this is not json",
    "shape.json": json.dumps({"questions": [{"id": 1, "text": "x"}]}),
    "no_question.json": json.dumps({"rag_questions": [
        {"question_id": "q1"}]}),
    "empty.json": json.dumps({"rag_questions": []}),
}


def cli_cases(ctx):
    """(label, where, args, strict). strict: an error message is needed;
    else no traceback is enough."""
    q = QUESTIONS[0].text
    bad = "42next_data/bad/"
    cases = [
        ("search_dataset, dataset_path does not exist", "pipe",
         ["search_dataset", "--dataset_path", bad + "missing.json", "--k",
          "5", "--save_directory", "42next_out/c1"], True),
        ("search_dataset, file that is not JSON", "pipe",
         ["search_dataset", "--dataset_path", bad + "invalid.json", "--k",
          "5", "--save_directory", "42next_out/c2"], True),
        ("search_dataset, JSON without rag_questions", "pipe",
         ["search_dataset", "--dataset_path", bad + "shape.json", "--k", "5",
          "--save_directory", "42next_out/c3"], True),
        ("search_dataset, a question without \"question\"", "pipe",
         ["search_dataset", "--dataset_path", bad + "no_question.json",
          "--k", "5", "--save_directory", "42next_out/c4"], True),
        ("search_dataset, no question", "pipe",
         ["search_dataset", "--dataset_path", bad + "empty.json", "--k", "5",
          "--save_directory", "42next_out/c5"], False),
        ("search_dataset --k 0", "pipe",
         ["search_dataset", "--dataset_path", INPUTS["docs"], "--k", "0",
          "--save_directory", "42next_out/c6"], False),
        ("search_dataset --k abc", "pipe",
         ["search_dataset", "--dataset_path", INPUTS["docs"], "--k", "abc",
          "--save_directory", "42next_out/c7"], False),
        ("search_dataset, save_directory is a file", "pipe",
         ["search_dataset", "--dataset_path", INPUTS["docs"], "--k", "5",
          "--save_directory", bad + "a_file"], False),
        ("search with an empty query", "pipe", ["search", "", "--k", "5"],
         False),
        ("search with a nonsensical query", "pipe",
         ["search", "%%% ??? ### qzxv", "--k", "5"], False),
        ("search --k 0", "pipe", ["search", q, "--k", "0"], False),
        ("search --k -3", "pipe", ["search", q, "--k", "-3"], False),
        ("search --k abc", "pipe", ["search", q, "--k", "abc"], False),
        ("search --k 100000", "pipe", ["search", q, "--k", "100000"], False),
        ("search without a query", "pipe", ["search"], False),
        ("unknown command", "pipe", ["frobnicate"], False),
        ("answer_dataset, file does not exist", "pipe",
         ["answer_dataset", "--student_search_results_path",
          bad + "missing.json", "--save_directory", "42next_out/c8"], True),
    ]
    cases.append(("evaluate, files do not exist", "pipe",
                  ["evaluate"] + EVAL_ARGS(bad + "missing.json",
                                           bad + "missing2.json"), True))
    return cases


NOINDEX_CASES = [
    ("search before index", ["search", QUESTIONS[0].text, "--k", "5"],
     False),
    ("index --max_chunk_size 0", ["index", "--max_chunk_size", "0"], False),
    ("index --max_chunk_size -5", ["index", "--max_chunk_size", "-5"],
     False),
    ("index --max_chunk_size abc", ["index", "--max_chunk_size", "abc"],
     False),
]


def run_noindex(ctx):
    """In the cli copy: a search with no index, then index with bad sizes
    (each may write an index: a copy of its own)."""
    c = ctx.copy("cli")
    out = [ctx.run(c.dir, NOINDEX_CASES[0][1])]
    place_corpus(ctx, c.dir)
    for _, args, _ in NOINDEX_CASES[1:]:
        out.append(ctx.run(c.dir, args, 120))
    return out


def report_case(ctx, label, out, args, strict):
    rep = ctx.rep
    where = "run: " + ctx.shown(args)
    if outcome_skip(ctx, out, label):
        return
    if out.traceback or out.crashed:
        ko(rep, f"{label}: no traceback", False, "crash", got=out.status(),
           detail=traceback_tail(out.all) + "\n" + where)
    elif out.timed_out:
        ko(rep, f"{label}: the program stops", False, "cli_errors",
           got=out.status(), detail=where)
    elif strict and not ERRORISH.search(out.all):
        warn(rep, f"{label}: no error message ({out.status()})",
             f"output: {tail(out.all, 2)}\n{where}", "cli_errors")
    else:
        rep.check(f"{label}: " + ("error message" if strict else
                                  "no traceback") + f" ({out.status()})",
                  True)


def group_cli(ctx):
    rep = ctx.rep
    rep.section("cli")
    st = static(ctx)
    fire = st.imported("fire")
    ko(rep, "Python Fire imported", bool(fire), "fire",
       got=None if fire else "no `import fire` in the sources")
    if not ready(ctx, "cli"):
        return
    probe = ctx.probe()
    statics = st.fire_commands()
    is_fire = re.search(r"^(NAME|SYNOPSIS|COMMANDS)\s*$", probe.text, re.M)
    missing = []
    for cmd in COMMANDS:
        listed = is_fire and re.search(rf"^\s+{cmd}\s*$|^\s+{cmd}\s",
                                       probe.text, re.M)
        if not listed and cmd not in statics:
            missing.append(cmd)
    ko(rep, "commands: " + ", ".join(COMMANDS), not missing, "commands",
       got=None if not missing else "missing: " + ", ".join(missing),
       detail=None if not missing else
       f"--help: {tail(probe.all, 3)}\nrun: {ctx.shown(['--help'])}")
    if probe.traceback:
        ko(rep, "--help: no traceback", False, "crash",
           got=probe.status(), detail=traceback_tail(probe.all))
    p = pipe(ctx)
    with futures.ThreadPoolExecutor(2) as pool:
        noindex = pool.submit(run_noindex, ctx)
        cases = cli_cases(ctx)
        outs = {}
        if index_ok(p.index):
            bad = os.path.join(p.top, "42next_data", "bad")
            os.makedirs(bad, exist_ok=True)
            for name, text in BAD_DATASETS.items():
                with open(os.path.join(bad, name), "w") as fh:
                    fh.write(text)
            with open(os.path.join(bad, "a_file"), "w") as fh:
                fh.write("x\n")
            with futures.ThreadPoolExecutor(len(cases)) as cpool:
                jobs = [cpool.submit(ctx.run, p.top, args)
                        for _, _, args, _ in cases]
                outs = {i: j.result() for i, j in enumerate(jobs)}
        no = noindex.result()
    for (label, args, strict), out in zip(NOINDEX_CASES, no):
        report_case(ctx, label, out, args, strict)
    if not outs:
        need_index(ctx, p, "the other degenerate arguments")
        return
    for i, (label, _, args, strict) in enumerate(cases):
        report_case(ctx, label, outs[i], args, strict)


# --------------------------------------------------------------------------
# groups: index, search, dataset
# --------------------------------------------------------------------------

METHOD_LIBS = ("bm25s", "rank_bm25", "sklearn", "gensim", "retriv",
               "pyserini", "llama_index", "langchain_community")


def small_index(ctx):
    """index --max_chunk_size 500 in a copy of its own, then the
    searches."""
    def build():
        c = ctx.copy("small")
        place_corpus(ctx, c.dir)
        write_inputs(c.dir)
        out = ctx.run(c.dir, ["index", "--max_chunk_size", "500"],
                      INDEX_TIMEOUT)
        res = {}
        if index_ok(out):
            with futures.ThreadPoolExecutor(2) as pool:
                jobs = {kind: pool.submit(
                    run_dataset, ctx, c.dir, "search_dataset",
                    "--dataset_path", INPUTS[kind],
                    "data/output/small_" + kind, 10) for kind in INPUTS}
                res = {kind: j.result() for kind, j in jobs.items()}
        return out, res
    return ctx.once("small", build)


def spans(parsed):
    return [(rel, a, b) for srcs in parsed.values()
            for rel, a, b, _ in srcs if rel]


def check_sizes(ctx, label, parsed, size):
    sp = spans(parsed)
    big = sorted({(b - a, rel, a, b) for rel, a, b in sp if b - a > size},
                 reverse=True)
    ko(ctx.rep, f"{label}: every retrieved range has at most {size} "
       "characters", not big, "chunk_size",
       got=None if not big else f"{len(big)} longer, up to {big[0][0]}",
       detail="\n".join(f"{rel} [{a}, {b}]: {n} characters"
                        for n, rel, a, b in big[:3]) if big else None)


def check_boundaries(ctx, parsed, corpus):
    pyr, txt = [0, 0], [0, 0]
    for rel, a, _ in spans(parsed):
        text = corpus.text(rel)
        if not 0 <= a < len(text):
            continue
        if rel.endswith(".py"):
            pyr[1] += 1
            line = text[text.rfind("\n", 0, a) + 1:a]
            pyr[0] += not line.strip()
        elif rel.endswith(".md"):
            txt[1] += 1
            txt[0] += a == 0 or not (text[a - 1].isalnum() and
                                     text[a].isalnum())
    if pyr[1] >= 5 and pyr[0] < 0.8 * pyr[1]:
        warn(ctx.rep, f"Python chunks: {pyr[1] - pyr[0]}/{pyr[1]} start in "
             "the middle of a line", "a chunking that follows the code "
             "(functions, classes, lines) cuts between lines", "chunking")
    elif pyr[1] >= 5:
        ctx.rep.check(f"Python chunks start at a line ({pyr[0]}/{pyr[1]})",
                      True)
    if txt[1] >= 5 and txt[0] < 0.8 * txt[1]:
        warn(ctx.rep, f"Markdown chunks: {txt[1] - txt[0]}/{txt[1]} start "
             "in the middle of a word", "a text chunking cuts between "
             "words, lines or paragraphs", "chunking")
    elif txt[1] >= 5:
        ctx.rep.check(f"Markdown chunks start at a word ({txt[0]}/{txt[1]})",
                      True)


def group_index(ctx):
    rep = ctx.rep
    rep.section("index")
    st = static(ctx)
    libs = [m for m, _, _ in st.imports()
            if m.split(".")[0] in METHOD_LIBS]
    named = any(re.search(r"bm25|tf.?idf|\bidf\b|inverse.document", t, re.I)
                for t in st.texts.values())
    ok = bool(libs) or named
    ko(rep, "TF-IDF or BM25 in the sources", ok, "method",
       got=None if ok else "no bm25 / tf-idf / idf in the code, no "
       "bm25s / rank_bm25 / sklearn import")
    if not ready(ctx, "index"):
        return
    p = pipe(ctx)
    label = f"index --max_chunk_size 2000 ({len(CORPUS)} files)"
    if not report_index(ctx, p.index, label):
        return
    ko(rep, f"{label} ({p.index.elapsed:.1f}s)",
       p.index.elapsed <= 300, "index_time")
    if ERROR_LINE.search(p.index.all) and p.res and \
            not any(r.path for r in p.res.values()):
        ko(rep, "index works on the tester's corpus", False, "ingest",
           got="an error, and search_dataset finds no index afterwards",
           detail="index output:\n" + tail(p.index.all, 4)
           + "\nthe corpus has Markdown, Python, a binary file, empty files "
           "and non-ASCII text")
    proc = os.path.join(p.top, "data", "processed")
    if os.path.isdir(proc) and os.listdir(proc):
        rep.check("index saved under data/processed/", True)
    else:
        warn(rep, "nothing under data/processed/ after index",
             quote="processed")
    for kind in INPUTS:
        chk = p.checked.get(kind)
        if chk:
            check_sizes(ctx, f"{kind} search (2000)", chk[1], 2000)
    if ctx.args.quick:
        core.quick_skip(rep, "index --max_chunk_size 500")
        return
    out, res = small_index(ctx)
    where = "run: " + ctx.shown(["index", "--max_chunk_size", "500"])
    if outcome_skip(ctx, out, "index --max_chunk_size 500"):
        return
    if out.broken():
        ko(rep, "index --max_chunk_size 500: no crash", False, "crash",
           got=out.status(), detail=traceback_tail(out.all) + "\n" + where)
        return
    if not out.ok():
        warn(rep, "index --max_chunk_size 500 refused", tail(out.all, 3)
             + "\n" + where, "chunk_size")
        return
    corpus = Corpus(CORPUS)
    merged = {}
    for kind, r in res.items():
        data = report_result(ctx, f"search_dataset after the 500 index "
                             f"({kind})", r, "search_dataset_cmd")
        if data is None:
            continue
        qids = {q.qid for q in QUESTIONS if q.kind == kind}
        merged.update(validate(data, qids, 10, corpus)[1])
    if merged:
        check_sizes(ctx, "max_chunk_size 500", merged, 500)
        check_boundaries(ctx, merged, corpus)


def group_search(ctx):
    rep = ctx.rep
    rep.section("search")
    if not ready(ctx, "search"):
        return
    p = pipe(ctx)
    if not need_index(ctx, p, "search"):
        return
    out = p.cold
    args = ["search", QUESTIONS[0].text, "--k", "5"]
    where = "run: " + ctx.shown(args)
    if outcome_skip(ctx, out, "search"):
        return
    if out.traceback or out.crashed:
        ko(rep, "search: no crash", False, "crash", got=out.status(),
           detail=traceback_tail(out.all) + "\n" + where)
        return
    if out.timed_out:
        warn(rep, f"search: {out.status()} (stopped)", where, "search_cmd")
        return
    if out.fire_error or out.rc != 0:
        ko(rep, "search \"<question>\" --k 5 works", False, "search_cmd",
           got=f"{out.status()}: {tail(out.all, 3)}", detail=where)
        return
    rep.check(f"search \"<question>\" --k 5: {out.elapsed:.1f}s", True)
    base = os.path.basename(QUESTIONS[0].rel)
    if base in out.all:
        rep.check(f"search shows the file of the answer ({base})", True)
    else:
        warn(rep, f"search does not show the file of the answer ({base})",
             f"output: {tail(out.all, 3)}\n{where}", "search_cmd")


def keyword_check(ctx, parsed, corpus):
    """The first range of each question holds a word of the question;
    when it does only once read as bytes, the indices are bytes."""
    by_id = {q.qid: q for q in QUESTIONS}
    chars = byts = n = 0
    for qid, srcs in parsed.items():
        q = by_id.get(qid)
        if not q or not srcs or not srcs[0][0]:
            continue
        rel, a, b, _ = srcs[0]
        text = corpus.text(rel)
        n += 1
        piece = text[a:b + 1].lower()
        chars += any(w in piece for w in q.words)
        raw = text.encode("utf-8")[a:b + 1].decode("utf-8", "replace")
        byts += any(w in raw.lower() for w in q.words)
    if n < 5:
        return
    if chars < 0.5 * n and byts >= 0.8 * n:
        ko(ctx.rep, "first/last_character_index count characters", False,
           "source", got=f"read as bytes, {byts}/{n} first ranges hold a "
           f"word of the question; as characters {chars}/{n}",
           detail="the files have non-ASCII text: a byte offset is not a "
           "character index")
    elif chars < 0.7 * n:
        warn(ctx.rep, f"only {chars}/{n} first ranges hold a word of their "
             "question", "do the indices point at the chunk text in the "
             "original file?", "source")
    else:
        ctx.rep.check(f"the first ranges hold the question's words "
                      f"({chars}/{n})", True)


def truth_of(kind):
    return {q.qid: [(q.rel, q.first, q.last)] for q in QUESTIONS
            if q.kind == kind}


def group_dataset(ctx):
    rep = ctx.rep
    rep.section("dataset")
    if not ready(ctx, "dataset"):
        return
    p = pipe(ctx)
    if not need_index(ctx, p, "search_dataset"):
        return
    corpus = Corpus(CORPUS)
    merged = {}
    for kind in INPUTS:
        res = p.res[kind]
        label = f"search_dataset {kind} (k=10)"
        data = report_result(ctx, label, res, "search_dataset_cmd")
        if data is None:
            continue
        if not res.out.ok():
            ko(rep, f"{label}: exit code 0", False, "search_dataset_cmd",
               got=res.out.status(), detail=tail(res.out.all, 3))
        pb, parsed = p.checked.get(kind) or validate(
            data, {q.qid for q in QUESTIONS if q.kind == kind}, 10, corpus)
        pb.report(rep, f"{kind}: ")
        if not pb.kos():
            rep.check(f"{label}: StudentSearchResults, {len(parsed)} "
                      "results, every source in its file", True)
        merged.update(parsed)
        truth = truth_of(kind)
        r1, r5, r10 = (recall_at(parsed, truth, k) for k in (1, 5, 10))
        need = 0.8 if kind == "docs" else 0.5
        ko(rep, f"{kind} recall@5 {r5:.2f} (at least {need:.1f}; @1 "
           f"{r1:.2f}, @10 {r10:.2f})", r5 >= need, "recall",
           detail=None if r5 >= need else missed(parsed, truth))
    if merged:
        keyword_check(ctx, merged, corpus)
        rep.info(f"file_path form: {p.prefix or ''}<path in the "
                 "repository>")
    if ctx.args.quick:
        core.quick_skip(rep, "200 questions")
        return
    throughput(ctx, p)


def missed(parsed, truth):
    out = []
    for qid, srcs in sorted(truth.items()):
        if recall_at(parsed, {qid: srcs}, 5) < 1:
            q = next(x for x in QUESTIONS if x.qid == qid)
            got = parsed.get(qid, [])[:2]
            out.append(f"{qid} \"{q.text}\" -> {q.rel} [{q.first}, "
                       f"{q.last}]; got: " + ", ".join(
                           f"{fp} [{a}, {b}]" for _, a, b, fp in got))
    return "\n".join(out[:4])


def throughput(ctx, p):
    rep = ctx.rep
    rel = "42next_data/UnansweredQuestions/dataset_200.json"
    qs = [{"question_id": f"t{i:03d}",
           "question": QUESTIONS[i % len(QUESTIONS)].text}
          for i in range(200)]
    write_json(os.path.join(p.top, rel), {"rag_questions": qs})
    res = run_dataset(ctx, p.top, "search_dataset", "--dataset_path", rel,
                      "data/output/search_200", 10, timeout=150)
    label = "search_dataset, 200 questions"
    if res.out.timed_out:
        ko(rep, f"{label} in 90 s", False, "warm", got=res.out.status(),
           detail="run: " + ctx.shown(res.args))
        return
    data = report_result(ctx, label, res, "search_dataset_cmd")
    if data is None:
        return
    ko(rep, f"{label}: {res.out.elapsed:.1f}s (at most 90 s)",
       res.out.elapsed <= 90, "warm")
    pb, parsed = validate(data, {q["question_id"] for q in qs}, 10,
                          Corpus(CORPUS))
    if len(parsed) != 200:
        ko(rep, f"{label}: 200 results", False, "search_out",
           got=f"{len(parsed)}")


# --------------------------------------------------------------------------
# groups: evaluate, answer
# --------------------------------------------------------------------------

RECALL_RE = re.compile(r"recall\s*@?\s*(\d+)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(%?)",
                       re.I)


def group_evaluate(ctx):
    rep = ctx.rep
    rep.section("evaluate")
    if not ready(ctx, "evaluate"):
        return
    p = pipe(ctx)
    if not need_index(ctx, p, "evaluate"):
        return
    res = p.res.get("docs")
    if res is None or not p.checked.get("docs"):
        rep.skip("evaluate", "no valid search_dataset results (see dataset)")
        return
    truth_rel = "42next_data/AnsweredQuestions/dataset_docs_public.json"
    write_json(os.path.join(p.top, truth_rel),
               answered([q for q in QUESTIONS if q.kind == "docs"],
                        p.prefix))
    results_rel = os.path.relpath(res.path, p.top)
    args = EVAL_ARGS(results_rel, truth_rel)
    out = ctx.run(p.top, ["evaluate"] + args, 120)
    if not out.fire_error:
        rep.check("evaluate --student_search_results_path --dataset_path "
                  "accepted", True)
    elif outcome_skip(ctx, out, "evaluate"):
        return
    else:
        ko(rep, "evaluate --student_search_results_path --dataset_path "
           "accepted", False, "evaluate", got=tail(out.all, 2),
           detail="run: " + ctx.shown(["evaluate"] + args))
        args = eval_args(ctx, results_rel, truth_rel)
        if args is not None and args != EVAL_ARGS(results_rel, truth_rel):
            out = ctx.run(p.top, ["evaluate"] + args, 120)
    if args is None:
        st = static(ctx)
        fn = st.fire_commands().get("evaluate") or \
            (st.functions().get("evaluate") or [None])[0]
        sig = ", ".join(a.arg for a in fn.args.args) if fn else "not found"
        rep.skip("evaluate", f"its arguments could not be guessed: "
                 f"evaluate({sig})")
        return
    where = "run: " + ctx.shown(["evaluate"] + args)
    if outcome_skip(ctx, out, "evaluate"):
        return
    if out.broken():
        ko(rep, "evaluate: no crash", False, "crash", got=out.status(),
           detail=traceback_tail(out.all) + "\n" + where)
        return
    if out.fire_error:
        rep.skip("evaluate", "the guessed arguments were refused: "
                 + tail(out.all, 1))
        return
    shown = re.search(r"recall", out.all, re.I) is not None
    ko(rep, "evaluate shows recall@k", shown, "evaluate",
       got=None if shown else f"{out.status()}: {tail(out.all, 3)}",
       detail=None if shown else where)
    if not shown:
        return
    mine = {k: recall_at(p.checked["docs"][1], truth_of("docs"), k)
            for k in (1, 3, 5, 10)}
    values = {}
    for m in RECALL_RE.finditer(out.all):
        k, v, pct = int(m.group(1)), float(m.group(2)), m.group(3)
        values[k] = v / 100 if pct or v > 1 else v
    common = [k for k in values if k in mine]
    if not common:
        rep.info("evaluate: no `recall@k: value` line to compare: "
                 + tail(out.all, 2).replace("\n", " ; "))
        return
    far = [f"recall@{k}: {values[k]:.2f}, the tester finds {mine[k]:.2f}"
           for k in common if abs(values[k] - mine[k]) > 0.15]
    if far:
        warn(rep, "evaluate: recall far from the tester's (5% overlap of "
             "the correct source)", "\n".join(far) + "\n" + where,
             "evaluate")
    else:
        rep.check("evaluate: " + ", ".join(
            f"recall@{k} {values[k]:.2f}" for k in sorted(common))
            + " (the tester agrees)", True)


def hf_caches():
    out = []
    for var in ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE"):
        if os.environ.get(var):
            out.append(os.environ[var])
    if os.environ.get("HF_HOME"):
        out.append(os.path.join(os.environ["HF_HOME"], "hub"))
    xdg = os.environ.get("XDG_CACHE_HOME") or \
        os.path.join(os.path.expanduser("~"), ".cache")
    out.append(os.path.join(xdg, "huggingface", "hub"))
    return out


def find_model(top):
    """Where Qwen/Qwen3-0.6B is, already downloaded, or None."""
    for c in hf_caches():
        snaps = os.path.join(c, "models--Qwen--Qwen3-0.6B", "snapshots")
        try:
            for s in os.listdir(snaps):
                if os.path.isfile(os.path.join(snaps, s, "config.json")):
                    return os.path.join(snaps, s)
        except OSError:
            continue
    for d, dirs, names in os.walk(top):
        if d[len(top):].count(os.sep) >= 3:
            dirs[:] = []
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
        if "config.json" in names and any(n.endswith(".safetensors")
                                          for n in names):
            if "qwen3" in (read_text(os.path.join(d, "config.json"))
                           or "").lower():
                return d
    return None


def group_answer(ctx):
    rep = ctx.rep
    rep.section("answer")
    st = static(ctx)
    files = list(st.texts.values())
    for name in ("pyproject.toml", "config.yaml", "config.yml",
                 "config.json", ".env.example"):
        t = read_text(ctx.ws.path(name))
        if t:
            files.append(t)
    qwen = any("Qwen3-0.6B" in t for t in files)
    ko(rep, "Qwen/Qwen3-0.6B in the sources", qwen, "qwen",
       got=None if qwen else "the model name is nowhere")
    if not ready(ctx, "answer"):
        return
    model = find_model(ctx.ws.dir)
    if model is None:
        rep.skip("answer, answer_dataset", "Qwen/Qwen3-0.6B is not in the "
                 "Hugging Face cache (~/.cache/huggingface/hub): 42next "
                 "never downloads a model", count=2)
        return
    if ctx.args.quick:
        core.quick_skip(rep, "answer, answer_dataset (model)")
        return
    p = pipe(ctx)
    if not need_index(ctx, p, "answer"):
        return
    rep.info(f"model: {model}")
    q = QUESTIONS[0]
    args = ["answer", q.text, "--k", "5"]
    one = ctx.run(p.top, args, 240)
    where = "run: " + ctx.shown(args)
    if outcome_skip(ctx, one, "answer"):
        return
    if one.timed_out:
        rep.skip("answer, answer_dataset", f"answer: {one.status()}, the "
                 "model is too slow on this machine's CPU (the subject sets "
                 "no time per answer)", count=2)
        return
    if one.broken():
        ko(rep, "answer: no crash", False, "crash", got=one.status(),
           detail=traceback_tail(one.all) + "\n" + where)
    elif one.fire_error or one.rc != 0 or not one.text.strip():
        ko(rep, "answer \"<question>\" --k 5 prints an answer", False,
           "answer_cmd", got=f"{one.status()}: {tail(one.all, 3)}",
           detail=where)
    else:
        rep.check(f"answer: {one.elapsed:.1f}s", True)
        rep.info("answer: " + tail(one.text, 2).replace("\n", " ")[:200])
    res = p.res.get("docs")
    if res is None or res.data is None or not p.checked.get("docs"):
        rep.skip("answer_dataset", "no valid search_dataset results")
        return
    data = dict(res.data)
    data["search_results"] = list(res.data["search_results"])[:2]
    k = res.data.get("k") if is_int(res.data.get("k")) else 10
    in_rel = "42next_data/search_results/dataset_docs_public.json"
    write_json(os.path.join(p.top, in_rel), data)
    ans = run_dataset(ctx, p.top, "answer_dataset",
                      "--student_search_results_path", in_rel,
                      "data/output/search_results_and_answer", None, 300)
    got = report_result(ctx, "answer_dataset (2 questions)", ans,
                        "answer_dataset_cmd", slow_ok=True)
    if got is None:
        return
    qids = {r.get("question_id") for r in data["search_results"]
            if isinstance(r, dict)}
    pb, parsed = validate(got, qids, k, Corpus(CORPUS), answers=True)
    pb.report(rep, "answer_dataset: ")
    if not pb.kos():
        rep.check("answer_dataset: StudentSearchResultsAndAnswer, "
                  f"{len(parsed)} answers", True)
    per = max(0.0, (ans.out.elapsed - one.elapsed)) if one.ok() else \
        ans.out.elapsed / 2
    rep.info(f"about {per:.1f}s per answer on this machine (model load "
             "left out; the subject sets no limit)")


# --------------------------------------------------------------------------
# group: vllm (the attachment, when it is in data/)
# --------------------------------------------------------------------------

def find_attachment(project):
    """(vllm folder or None, zip or None, {docs / code: (unanswered,
    answered)}) from the project's data/ folder."""
    raw = os.path.join(project, "data", "raw")
    folder = zipf = None
    try:
        names = sorted(os.listdir(raw))
    except OSError:
        names = []
    for n in names:
        p = os.path.join(raw, n)
        if "vllm" in n.lower() and os.path.isdir(p) and folder is None:
            folder = p
        elif "vllm" in n.lower() and n.endswith(".zip") and zipf is None:
            zipf = p
    sets = {}
    base = os.path.join(project, "data", "datasets")
    for kind in ("docs", "code"):
        un = os.path.join(base, "UnansweredQuestions",
                          f"dataset_{kind}_public.json")
        an = os.path.join(base, "AnsweredQuestions",
                          f"dataset_{kind}_public.json")
        if os.path.isfile(un) and os.path.isfile(an):
            sets[kind] = (un, an)
    return folder, zipf, sets


def repo_root(d):
    """The folder of the repository (holds docs/ or vllm/)."""
    for _ in range(3):
        if os.path.isdir(os.path.join(d, "vllm")) or \
                os.path.isdir(os.path.join(d, "docs")):
            return d
        subs = [x for x in os.listdir(d) if os.path.isdir(os.path.join(d, x))]
        if len(subs) != 1:
            return d
        d = os.path.join(d, subs[0])
    return d


def group_vllm(ctx):
    rep = ctx.rep
    rep.section("vllm")
    folder, zipf, sets = find_attachment(ctx.project)
    if (folder is None and zipf is None) or not sets:
        rep.skip("vllm", "the vLLM attachment (data/raw/vllm-0.10.1) and "
                 "the public datasets (data/datasets/) are not in the "
                 "project folder: they are not part of the repository")
        return
    if ctx.args.quick:
        core.quick_skip(rep, "the vLLM attachment (several minutes)")
        return
    if not ready(ctx, "vllm"):
        return
    c = ctx.copy("vllm")
    raw = os.path.join(c.dir, "data", "raw")
    os.makedirs(raw, exist_ok=True)
    start = time.monotonic()
    if folder:
        shutil.copytree(folder, os.path.join(raw, os.path.basename(folder)),
                        symlinks=True)
    if zipf:
        shutil.copy2(zipf, raw)
        if not folder:
            with zipfile.ZipFile(zipf) as zf:
                zf.extractall(raw)
    names = [n for n in os.listdir(raw) if os.path.isdir(os.path.join(raw,
                                                                      n))]
    root = repo_root(os.path.join(raw, names[0])) if names else raw
    corpus = Corpus(root=root, prefix=norm_path(os.path.relpath(
        root, c.dir)) + "/")
    rep.info(f"attachment: {len(corpus.rels)} files, copied in "
             f"{time.monotonic() - start:.0f}s")
    out = ctx.run(c.dir, ["index", "--max_chunk_size", "2000"],
                  INDEX_TIMEOUT)
    if not report_index(ctx, out, "index of the attachment"):
        return
    ko(rep, f"index of the attachment: {out.elapsed:.0f}s (at most 300 s)",
       out.elapsed <= 300, "index_time")
    cold = ctx.run(c.dir, ["search", "How to configure OpenAI server?",
                           "--k", "10"], 90)
    if cold.broken() or cold.rc != 0:
        ko(rep, "search on the attachment", False, "crash",
           got=cold.status(), detail=traceback_tail(cold.all))
    else:
        rep.info(f"search on the attachment: {cold.elapsed:.1f}s")
    questions = {}
    for kind, (un, an) in sorted(sets.items()):
        rel_un = os.path.relpath(un, ctx.project)
        res = run_dataset(ctx, c.dir, "search_dataset", "--dataset_path",
                          rel_un, "data/output/search_results", 10, 300)
        data = report_result(ctx, f"search_dataset {kind}", res,
                             "search_dataset_cmd")
        ds, _ = load_json(un)
        truth_ds, _ = load_json(an)
        qs = [q for q in (ds or {}).get("rag_questions", [])
              if isinstance(q, dict) and "question_id" in q]
        questions[kind] = qs
        if data is None:
            continue
        pb, parsed = validate(data, {q["question_id"] for q in qs}, 10,
                              corpus)
        pb.report(rep, f"{kind}: ")
        truth = {}
        for q in (truth_ds or {}).get("rag_questions", []):
            srcs = []
            for s in q.get("sources", []) if isinstance(q, dict) else []:
                rel = corpus.resolve(s.get("file_path")) \
                    if isinstance(s, dict) else None
                if rel and is_int(s.get("first_character_index")) and \
                        is_int(s.get("last_character_index")):
                    srcs.append((rel, s["first_character_index"],
                                 s["last_character_index"]))
            if srcs:
                truth[q["question_id"]] = srcs
        r = {k: recall_at(parsed, truth, k) for k in (1, 3, 5, 10)}
        need = 0.8 if kind == "docs" else 0.5
        ko(rep, f"{kind}: recall@5 {r[5]:.3f} (at least {need:.1f}; @1 "
           f"{r[1]:.3f}, @3 {r[3]:.3f}, @10 {r[10]:.3f}, "
           f"{len(truth)} questions)", r[5] >= need, "recall")
    qs = [q for kind in questions for q in questions[kind]]
    if not qs:
        return
    rel = "42next_data/dataset_200.json"
    write_json(os.path.join(c.dir, rel), {"rag_questions": [
        {"question_id": f"t{i:03d}", "question": qs[i % len(qs)]["question"]}
        for i in range(200)]})
    res = run_dataset(ctx, c.dir, "search_dataset", "--dataset_path", rel,
                      "data/output/search_200", 10, 150)
    if res.out.broken() or not res.out.ok():
        ko(rep, "200 questions of the attachment", False, "warm",
           got=res.out.status(), detail=tail(res.out.all, 3))
        return
    ko(rep, f"200 questions of the attachment: {res.out.elapsed:.0f}s (at "
       "most 90 s)", res.out.elapsed <= 90, "warm")


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

ORDER = [("files", group_files), ("makefile", group_makefile),
         ("lint", group_lint), ("models", group_models),
         ("readme", group_readme), ("repo", group_repo),
         ("cli", group_cli), ("index", group_index),
         ("search", group_search), ("dataset", group_dataset),
         ("evaluate", group_evaluate), ("answer", group_answer),
         ("vllm", group_vllm)]


def main():
    args = core.parse_args("RAG against the machine tester", GROUPS)
    if not os.path.isdir(args.project):
        print(core.red(f"project directory not found: {args.project}"))
        return 2
    core.header("RAG against the machine", args.project, subject="2.1",
                note="runs index / search_dataset / evaluate on a small "
                     "repository written by the tester, in temporary "
                     "copies, with the project's .venv; no download",
                verbose=args.verbose)
    rep = core.Report(verbose=args.verbose)
    ws = Copy(args.project, "42next-rag-", keep=args.keep)
    ctx = Ctx(args, rep, ws)
    try:
        run_groups(ctx, [(g, f) for g, f in ORDER if core.selected(args, g)])
    finally:
        for c in ctx.copies:
            c.close()
        ws.close()
    return rep.finish()


def run_groups(ctx, todo):
    """Run the groups at the same time, print them in the usual order."""
    def background(fn):
        sub = copy.copy(ctx)
        sub.rep = core.Recorder(ctx.rep.verbose)
        fn(sub)
        return sub.rep

    workers = max(2, min(len(todo), 16))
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
