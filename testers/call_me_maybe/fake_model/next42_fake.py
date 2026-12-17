"""42next test model for call_me_maybe: stands in for Qwen/Qwen3-0.6B.

The fake torch, transformers and huggingface_hub packages of this folder
are put first on PYTHONPATH by run.py: the student's llm_sdk runs as it
is, on top of them. Offline, no weights, a few milliseconds per call.

- Tokenizer: a byte-level vocabulary written by run.py (vocab.json,
  merges.txt, tokenizer.json... in the folder named by NEXT42_CMM_MODEL),
  greedy longest match, Qwen's special tokens at Qwen's ids.
- Logits (151936 per position, like Qwen3): the tokens that continue the
  answer the tester expects for the prompt found in the context
  (NEXT42_CMM_RUN) get a high score. Every other token gets a score that
  favours what breaks JSON: closing braces and quotes, end of text,
  prose. Only a real constrained decoder writes valid JSON with it.
- Each forward pass is logged (the index of the prompt seen, -1 when
  none) so run.py knows whether the model was used.

Errors raised here carry MARK: run.py then reports a limit of the test
model (SKIP), never a bug of the student.
"""

import builtins
import json
import math
import operator
import os
import re
import types

MARK = "42next test model"
VOCAB_SIZE = 151936
SPECIALS = {
    "<|endoftext|>": 151643, "<|im_start|>": 151644, "<|im_end|>": 151645,
    "<tool_call>": 151657, "</tool_call>": 151658, "<think>": 151667,
    "</think>": 151668,
}
EOS_ID = 151645
PAD_ID = 151643


def _bytes_to_unicode():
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


B2U = _bytes_to_unicode()
U2B = {v: k for k, v in B2U.items()}


def to_bl(text):
    """Text -> byte-level string (space = 'Ġ', newline = 'Ċ')."""
    return "".join(B2U[b] for b in text.encode("utf-8"))


def from_bl(text):
    return bytes(U2B.get(c, 63) for c in text).decode("utf-8", "replace")


def model_dir():
    d = os.environ.get("NEXT42_CMM_MODEL")
    if not d:
        d = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "model")
    return d


class Unsupported(Exception):
    """Something the test model does not emulate."""


# --------------------------------------------------------------------------
# vocabulary
# --------------------------------------------------------------------------

class Vocab:
    def __init__(self):
        path = os.path.join(model_dir(), "vocab.json")
        try:
            with open(path, encoding="utf-8") as fh:
                self.tok2id = json.load(fh)
        except (OSError, ValueError) as exc:
            raise Unsupported(f"{MARK}: cannot read {path}: {exc}")
        self.id2tok = {i: t for t, i in self.tok2id.items()}
        self.maxlen = max(len(t) for t in self.tok2id)
        self.special = dict(SPECIALS)
        self.special_ids = {v: k for k, v in SPECIALS.items()}
        alts = sorted(SPECIALS, key=len, reverse=True)
        self.split_re = re.compile("(" + "|".join(map(re.escape, alts))
                                   + ")")

    def encode(self, text):
        ids = []
        for part in self.split_re.split(text):
            if not part:
                continue
            if part in self.special:
                ids.append(self.special[part])
                continue
            s = to_bl(part)
            i = 0
            while i < len(s):
                size = min(self.maxlen, len(s) - i)
                while size > 1 and s[i:i + size] not in self.tok2id:
                    size -= 1
                ids.append(self.tok2id[s[i:i + size]])
                i += size
        return ids

    def decode(self, ids, skip_special=False):
        out, buf = [], []
        for i in ids:
            i = int(i)
            if i in self.special_ids:
                if buf:
                    out.append(from_bl("".join(buf)))
                    buf = []
                if not skip_special:
                    out.append(self.special_ids[i])
            else:
                buf.append(self.id2tok.get(i, ""))
        if buf:
            out.append(from_bl("".join(buf)))
        return "".join(out)

    def token(self, i):
        i = int(i)
        if i in self.special_ids:
            return self.special_ids[i]
        return self.id2tok.get(i)


_VOCAB = None


def vocab():
    global _VOCAB
    if _VOCAB is None:
        _VOCAB = Vocab()
    return _VOCAB


# --------------------------------------------------------------------------
# the logits: expected answer first, JSON breakers next
# --------------------------------------------------------------------------

ADVERSE = {
    '"}': 8.8, '"}}': 8.7, '}}': 8.6, '}': 8.5, '"': 8.4, '",': 8.3,
    ',': 8.2, ']': 8.1, ':': 8.0, "'": 7.9, '{': 7.8, 'null': 7.7,
    'Sure': 7.6, ' The': 7.5, 'Here': 7.4, ' answer': 7.3, '```': 7.2,
}


def norm(text):
    return re.sub(r"\s+", " ", text).strip().lower()


class Oracle:
    def __init__(self):
        self.targets = []
        self.log = None
        path = os.environ.get("NEXT42_CMM_RUN")
        cfg = {}
        if path:
            try:
                with open(path, encoding="utf-8") as fh:
                    cfg = json.load(fh)
            except (OSError, ValueError):
                cfg = {}
        for t in cfg.get("targets", []):
            p = t["prompt"]
            needles = {norm(p), norm(json.dumps(p)[1:-1]),
                       norm(json.dumps(p, ensure_ascii=False)[1:-1])}
            t["needles"] = sorted(n for n in needles if n)
            t["slots"] = [(re.compile(
                r'(?:"%s"|\'%s\'|(?<![\w])%s(?![\w]))\s*[:=]\s*"?'
                % ((re.escape(k),) * 3)), v, bool(s))
                for k, v, s in t["args"]]
            self.targets.append(t)
        if cfg.get("log"):
            try:
                self.log = open(cfg["log"], "a", encoding="utf-8")
            except OSError:
                self.log = None
        self._base = None
        self._closers = {}

    def base(self):
        if self._base is None:
            v = vocab()
            base = [-10.0] * VOCAB_SIZE
            for tok, i in v.tok2id.items():
                text = from_bl(tok)
                if not text.strip():
                    base[i] = 0.5
                elif re.fullmatch(r"[0-9.+\-]+", text):
                    base[i] = 1.0 + (i % 10) / 100.0
                else:
                    base[i] = 2.0 + ((i * 2654435761) % 4001) / 1000.0
            for text, score in ADVERSE.items():
                i = v.tok2id.get(to_bl(text))
                if i is not None:
                    base[i] = score
            base[EOS_ID] = 9.0
            base[PAD_ID] = 8.9
            self._base = base
        return self._base

    def match(self, ctx):
        c = norm(ctx)
        best, end = -1, -1
        for i, t in enumerate(self.targets):
            for n in t["needles"]:
                j = c.rfind(n)
                if j >= 0 and j + len(n) > end:
                    best, end = i, j + len(n)
        return best

    def prefixes(self, rest):
        v = vocab()
        bl = to_bl(rest[:v.maxlen])
        out = {}
        for size in range(1, min(len(bl), v.maxlen) + 1):
            i = v.tok2id.get(bl[:size])
            if i is not None:
                out[i] = 20.0 + size
        return out

    def closers(self, string):
        """After a complete value: what ends it (a quote for a string, a
        comma or a brace otherwise), above the JSON breakers."""
        key = "str" if string else "val"
        if key not in self._closers:
            starts = ('"',) if string else (",", "}", "]")
            v = vocab()
            self._closers[key] = {
                i: 15.0 for t, i in v.tok2id.items()
                if from_bl(t).startswith(starts) and from_bl(t).strip()}
        return self._closers[key]

    def boosts(self, ctx, t):
        tail = ctx[-300:]
        best, value, string = None, None, False
        for rx, val, is_str in t["slots"]:
            for m in rx.finditer(tail):
                if best is None or m.end() >= best.end():
                    best, value, string = m, val, is_str
        if best is not None:
            rest = tail[best.end():]
            if rest == value:
                return self.closers(string)
            if value.startswith(rest):
                return self.prefixes(value[len(rest):])
        name = t["name"]
        if ctx.endswith(name):
            return self.closers(True)
        k = min(len(name) - 1, len(ctx))
        while k > 0 and not ctx.endswith(name[:k]):
            k -= 1
        return self.prefixes(name[k:])

    def row(self, ids, log=False):
        ctx = vocab().decode(ids)
        i = self.match(ctx) if self.targets else -1
        row = list(self.base())
        if i >= 0:
            for tid, score in self.boosts(ctx, self.targets[i]).items():
                row[tid] = score
        if log and self.log is not None:
            self.log.write(f"{i}\n")
            self.log.flush()
        return row


_ORACLE = None


def oracle():
    global _ORACLE
    if _ORACLE is None:
        _ORACLE = Oracle()
    return _ORACLE


# --------------------------------------------------------------------------
# torch: a small tensor on nested lists
# --------------------------------------------------------------------------

class DType:
    def __init__(self, name, is_floating_point):
        self.name = name
        self.is_floating_point = is_floating_point

    def __repr__(self):
        return "torch." + self.name


float32 = DType("float32", True)
float16 = DType("float16", True)
bfloat16 = DType("bfloat16", True)
float64 = DType("float64", True)
int64 = DType("int64", False)
int32 = DType("int32", False)
bool_ = DType("bool", False)


class Device:
    def __init__(self, kind="cpu", index=None):
        if isinstance(kind, Device):
            kind, index = kind.type, kind.index
        kind = str(kind)
        if ":" in kind:
            kind, _, idx = kind.partition(":")
            index = int(idx)
        self.type = kind
        self.index = index

    def __str__(self):
        return self.type + (f":{self.index}" if self.index is not None
                            else "")

    def __repr__(self):
        return f"device(type='{self.type}')"

    def __eq__(self, other):
        return str(self) == str(other)

    def __hash__(self):
        return hash(str(self))


CPU = Device("cpu")


class Size(tuple):
    def numel(self):
        n = 1
        for x in self:
            n *= x
        return n


class FloatScalar(builtins.float):
    def item(self):
        return builtins.float(self)

    tolist = item

    def dim(self):
        return 0

    @property
    def shape(self):
        return Size(())

    def to(self, *a, **k):
        return self

    cpu = detach = cuda = to


class IntScalar(builtins.int):
    def item(self):
        return builtins.int(self)

    tolist = item

    def dim(self):
        return 0

    @property
    def shape(self):
        return Size(())

    def to(self, *a, **k):
        return self

    cpu = detach = cuda = to


def scalar(x):
    if isinstance(x, builtins.bool):
        return x
    if isinstance(x, builtins.int):
        return IntScalar(x)
    return FloatScalar(x)


def plain(data):
    """Nested lists of plain numbers from lists, tuples, tensors, numpy."""
    if isinstance(data, Tensor):
        return data.tolist()
    if hasattr(data, "tolist") and not isinstance(data, (list, tuple)):
        return data.tolist()
    if isinstance(data, (list, tuple)):
        return [plain(x) for x in data]
    if isinstance(data, builtins.bool):
        return data
    if isinstance(data, builtins.int):
        return builtins.int(data)
    if isinstance(data, builtins.float):
        return builtins.float(data)
    raise Unsupported(f"{MARK}: cannot make a tensor from {type(data)}")


def flat(data):
    if isinstance(data, list):
        out = []
        for x in data:
            if isinstance(x, list):
                out.extend(flat(x))
            else:
                out.append(x)
        return out
    return [data]


def build(values, shape):
    if not shape:
        return values[0]
    if len(shape) == 1:
        return list(values[:shape[0]])
    step = len(values) // shape[0] if shape[0] else 0
    return [build(values[i * step:(i + 1) * step], shape[1:])
            for i in range(shape[0])]


def infer_dtype(data):
    v = flat(data)
    if v and all(isinstance(x, builtins.int)
                 and not isinstance(x, builtins.bool) for x in v):
        return int64
    return float32


class Tensor:
    """What a student may do with a torch tensor without importing
    torch: index it, tolist(), numpy, len, iterate, shape..."""

    def __init__(self, data, dtype=None):
        self._data = data
        self.dtype = dtype or infer_dtype(data)
        self.device = CPU
        self.requires_grad = False

    # shape -------------------------------------------------------------
    @property
    def shape(self):
        s = []
        d = self._data
        while isinstance(d, list):
            s.append(len(d))
            d = d[0] if d else None
        return Size(s)

    def size(self, dim=None):
        return self.shape if dim is None else self.shape[dim]

    def dim(self):
        return len(self.shape)

    @property
    def ndim(self):
        return len(self.shape)

    def numel(self):
        return self.shape.numel()

    def __len__(self):
        if not self.shape:
            raise TypeError("len() of a 0-d tensor")
        return self.shape[0]

    # values ------------------------------------------------------------
    def tolist(self):
        def copy(d):
            if isinstance(d, list):
                if d and isinstance(d[0], list):
                    return [copy(x) for x in d]
                return list(d)
            return d
        return copy(self._data)

    def item(self):
        v = flat(self._data)
        if len(v) != 1:
            raise ValueError("only one element tensors can be converted "
                             "to Python scalars")
        return v[0]

    def numpy(self):
        import numpy
        kind = numpy.float32 if self.dtype.is_floating_point else \
            numpy.int64
        return numpy.array(self.tolist(), dtype=kind)

    def __array__(self, dtype=None, copy=None):
        a = self.numpy()
        return a.astype(dtype) if dtype is not None else a

    def __iter__(self):
        for i in range(len(self)):
            yield self._sub(i)

    def __repr__(self):
        text = repr(self.tolist())
        return "tensor(" + (text[:200] + "...)" if len(text) > 200
                            else text + ")")

    def __float__(self):
        return builtins.float(self.item())

    def __int__(self):
        return builtins.int(self.item())

    def __index__(self):
        return builtins.int(self.item())

    def __bool__(self):
        return builtins.bool(self.item())

    # indexing ----------------------------------------------------------
    def _sub(self, i):
        x = self._data[i]
        return Tensor(x, self.dtype) if isinstance(x, list) else scalar(x)

    def __getitem__(self, idx):
        if isinstance(idx, Tensor):
            idx = idx.tolist()
        if isinstance(idx, list):
            return Tensor([plain(self._select((operator.index(i),)))
                           for i in idx], self.dtype)
        if not isinstance(idx, tuple):
            idx = (idx,)
        if any(i is None for i in idx):
            raise Unsupported(f"{MARK}: None in a tensor index")
        if Ellipsis in idx:
            k = idx.index(Ellipsis)
            fill = self.ndim - (len(idx) - 1)
            idx = idx[:k] + (slice(None),) * fill + idx[k + 1:]
        return self._select(idx)

    def _select(self, idx):
        if not idx:
            return self
        first, rest = idx[0], idx[1:]
        n = self.shape[0] if self.shape else 0
        if isinstance(first, slice) and not isinstance(self, Lazy):
            rows = self._data[first]
            if not rest:
                return Tensor(rows, self.dtype)
            parts = []
            for row in rows:
                if not isinstance(row, list):
                    raise IndexError("too many indices for tensor")
                p = Tensor(row, self.dtype)._select(rest)
                parts.append(plain(p) if isinstance(p, Tensor) else p)
            return Tensor(parts, self.dtype)
        if isinstance(first, slice):
            parts = []
            for i in range(*first.indices(n)):
                p = self._sub(i)
                if rest:
                    if not isinstance(p, Tensor):
                        raise IndexError("too many indices for tensor")
                    p = p._select(rest)
                parts.append(plain(p) if isinstance(p, Tensor) else p)
            return Tensor(parts, self.dtype)
        try:
            i = operator.index(first)
        except TypeError:
            raise Unsupported(f"{MARK}: tensor index {first!r}")
        if i < 0:
            i += n
        if not 0 <= i < n:
            raise IndexError(f"index {first} is out of bounds for size {n}")
        p = self._sub(i)
        if rest:
            if not isinstance(p, Tensor):
                raise IndexError("too many indices for tensor")
            return p._select(rest)
        return p

    def __setitem__(self, idx, value):
        if self.ndim != 1:
            raise Unsupported(f"{MARK}: item assignment on a {self.ndim}-d "
                              "tensor")
        data = self._data
        if isinstance(idx, Tensor):
            idx = idx.tolist()
        if isinstance(idx, slice):
            idx = list(range(*idx.indices(len(data))))
        if not isinstance(idx, list):
            idx = [operator.index(idx)]
        values = plain(value) if isinstance(value, (Tensor, list)) else None
        for k, i in enumerate(idx):
            data[i] = values[k] if isinstance(values, list) else value

    # conversions -------------------------------------------------------
    def to(self, *a, **k):
        for x in list(a) + list(k.values()):
            if isinstance(x, DType):
                return self._cast(x)
        return self

    def _cast(self, dt):
        conv = builtins.float if dt.is_floating_point else builtins.int
        return Tensor(build([conv(x) for x in flat(self._data)],
                            self.shape), dt)

    def float(self):
        return self._cast(float32)

    def half(self):
        return self._cast(float16)

    def double(self):
        return self._cast(float64)

    def bfloat16(self):
        return self._cast(bfloat16)

    def long(self):
        return self._cast(int64)

    def int(self):
        return self._cast(int32)

    def cpu(self, *a, **k):
        return self

    cuda = detach = contiguous = requires_grad_ = cpu

    def clone(self):
        return Tensor(self.tolist(), self.dtype)

    def type(self, *a):
        return "torch.FloatTensor" if self.dtype.is_floating_point else \
            "torch.LongTensor"

    # shape changes -----------------------------------------------------
    def reshape(self, *shape):
        if len(shape) == 1 and isinstance(shape[0], (tuple, list)):
            shape = tuple(shape[0])
        values = flat(self._data)
        if -1 in shape:
            known = 1
            for s in shape:
                if s != -1:
                    known *= s
            shape = tuple(len(values) // known if s == -1 else s
                          for s in shape)
        return Tensor(build(values, list(shape)), self.dtype)

    view = reshape

    def flatten(self, *a, **k):
        return Tensor(flat(self._data), self.dtype)

    def squeeze(self, dim=None):
        shape = list(self.shape)
        if dim is None:
            shape = [s for s in shape if s != 1]
        else:
            dim = dim % len(shape) if shape else 0
            if shape and shape[dim] == 1:
                del shape[dim]
        if not shape:
            return scalar(flat(self._data)[0])
        return Tensor(build(flat(self._data), shape), self.dtype)

    def unsqueeze(self, dim):
        shape = list(self.shape)
        if dim < 0:
            dim += len(shape) + 1
        shape.insert(dim, 1)
        return Tensor(build(flat(self._data), shape), self.dtype)

    # reductions --------------------------------------------------------
    def argmax(self, dim=None, keepdim=False):
        if dim is None or self.ndim == 1:
            v = flat(self._data)
            return IntScalar(max(range(len(v)), key=v.__getitem__))
        if self.ndim == 2 and dim in (-1, 1):
            return Tensor([max(range(len(r)), key=r.__getitem__)
                           for r in self._data], int64)
        raise Unsupported(f"{MARK}: argmax(dim={dim}) on a {self.ndim}-d "
                          "tensor")

    def max(self, *a, **k):
        if a or k:
            raise Unsupported(f"{MARK}: max() with arguments")
        return scalar(max(flat(self._data)))

    def min(self, *a, **k):
        if a or k:
            raise Unsupported(f"{MARK}: min() with arguments")
        return scalar(min(flat(self._data)))

    def sum(self, *a, **k):
        if a or k:
            raise Unsupported(f"{MARK}: sum() with arguments")
        return scalar(sum(flat(self._data)))

    def softmax(self, dim=-1):
        return softmax(self, dim)

    def log_softmax(self, dim=-1):
        return log_softmax(self, dim)

    # arithmetic with a number ------------------------------------------
    def _map(self, fn):
        return Tensor(build([fn(x) for x in flat(self._data)], self.shape),
                      float32)

    def __truediv__(self, k):
        return self._map(lambda x: x / builtins.float(k))

    def __mul__(self, k):
        return self._map(lambda x: x * builtins.float(k))

    __rmul__ = __mul__

    def __add__(self, k):
        return self._map(lambda x: x + builtins.float(k))

    __radd__ = __add__

    def __sub__(self, k):
        return self._map(lambda x: x - builtins.float(k))

    def __neg__(self):
        return self._map(lambda x: -x)

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        raise AttributeError(f"{MARK}: torch.Tensor.{name} is not emulated")


class Lazy(Tensor):
    """The logits of a forward pass, [batch, positions, vocabulary]: a row
    is computed only when it is read."""

    def __init__(self, shape, fn, prefix=()):
        self._shape = Size(shape)
        self._fn = fn
        self._prefix = prefix
        self.dtype = float32
        self.device = CPU
        self.requires_grad = False

    @property
    def shape(self):
        return self._shape

    @property
    def _data(self):
        return [plain(self._sub(i)) for i in range(self._shape[0])]

    def _sub(self, i):
        p = self._prefix + (i,)
        if len(self._shape) == 2:
            return Tensor(self._fn(p), float32)
        return Lazy(self._shape[1:], self._fn, p)


def softmax(t, dim=-1):
    def one(row):
        m = max(row)
        e = [math.exp(x - m) if x != -math.inf else 0.0 for x in row]
        s = sum(e)
        return [x / s for x in e]
    rows = plain(t)
    if rows and isinstance(rows[0], list):
        return Tensor([one(r) for r in rows], float32)
    return Tensor(one(rows), float32)


def log_softmax(t, dim=-1):
    def one(row):
        m = max(row)
        s = math.log(sum(math.exp(x - m) for x in row if x != -math.inf))
        return [x - m - s for x in row]
    rows = plain(t)
    if rows and isinstance(rows[0], list):
        return Tensor([one(r) for r in rows], float32)
    return Tensor(one(rows), float32)


def tensor(data, dtype=None, device=None, requires_grad=False, **kw):
    if isinstance(data, Tensor) and dtype is None:
        return data.clone()
    values = plain(data)
    if not isinstance(values, list):
        return scalar(values)
    t = Tensor(values)
    return t._cast(dtype) if dtype is not None else t


class NoGrad:
    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __call__(self, fn):
        def wrapper(*a, **k):
            return fn(*a, **k)
        wrapper.__name__ = getattr(fn, "__name__", "wrapper")
        wrapper.__doc__ = getattr(fn, "__doc__", None)
        return wrapper


def ids_batch(input_ids):
    data = plain(input_ids)
    if not isinstance(data, list):
        data = [data]
    if not data or not isinstance(data[0], list):
        data = [data]
    return [[builtins.int(x) for x in row] for row in data]


# --------------------------------------------------------------------------
# transformers
# --------------------------------------------------------------------------

class BatchEncoding(dict):
    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name)

    def to(self, *a, **k):
        return self


def chat_text(messages, add_generation_prompt=False, enable_thinking=True):
    out = []
    for m in messages:
        role = m.get("role", "user") if isinstance(m, dict) else "user"
        content = m.get("content", "") if isinstance(m, dict) else str(m)
        out.append(f"<|im_start|>{role}\n{content}<|im_end|>\n")
    if add_generation_prompt:
        out.append("<|im_start|>assistant\n")
        if enable_thinking is False:
            out.append("<think>\n\n</think>\n\n")
    return "".join(out)


class Tokenizer:
    """A transformers tokenizer (Qwen2TokenizerFast) look-alike."""

    # the file names of Qwen2TokenizerFast (the llm_sdk of v1.2 reads them)
    vocab_files_names = {"vocab_file": "vocab.json",
                         "merges_file": "merges.txt",
                         "tokenizer_file": "tokenizer.json"}

    def __init__(self, name="Qwen/Qwen3-0.6B"):
        self.name_or_path = name
        self.eos_token = "<|im_end|>"
        self.eos_token_id = EOS_ID
        self.pad_token = "<|endoftext|>"
        self.pad_token_id = PAD_ID
        self.bos_token = None
        self.bos_token_id = None
        self.unk_token = None
        self.unk_token_id = None
        self.model_max_length = 131072
        self.padding_side = "right"
        self.truncation_side = "right"
        self.chat_template = "(42next test model)"
        self.all_special_tokens = list(SPECIALS)
        self.all_special_ids = list(SPECIALS.values())
        self.special_tokens_map = {"eos_token": self.eos_token,
                                   "pad_token": self.pad_token}
        self.added_tokens_encoder = dict(SPECIALS)
        self.added_tokens_decoder = {v: k for k, v in SPECIALS.items()}

    @classmethod
    def from_pretrained(cls, name="Qwen/Qwen3-0.6B", *a, **k):
        vocab()
        return cls(str(name))

    @property
    def vocab_size(self):
        return len(vocab().tok2id)

    def __len__(self):
        return len(vocab().tok2id) + len(SPECIALS)

    def get_vocab(self):
        d = dict(vocab().tok2id)
        d.update(SPECIALS)
        return d

    @property
    def vocab(self):
        return self.get_vocab()

    def _tensors(self, ids, return_tensors):
        if return_tensors == "pt":
            return Tensor([ids], int64)
        if return_tensors == "np":
            import numpy
            return numpy.array([ids], dtype=numpy.int64)
        if return_tensors not in (None, False):
            raise Unsupported(f"{MARK}: return_tensors={return_tensors!r}")
        return ids

    def encode(self, text, *a, return_tensors=None, **k):
        if not isinstance(text, str):
            raise Unsupported(f"{MARK}: encode() of {type(text)}")
        return self._tensors(vocab().encode(text), return_tensors)

    def __call__(self, text, *a, return_tensors=None, **k):
        if isinstance(text, (list, tuple)):
            rows = [vocab().encode(t) for t in text]
            if return_tensors == "pt":
                ids = Tensor(rows, int64)
                mask = Tensor([[1] * len(r) for r in rows], int64)
            else:
                ids, mask = rows, [[1] * len(r) for r in rows]
            return BatchEncoding(input_ids=ids, attention_mask=mask)
        ids = vocab().encode(text)
        return BatchEncoding(
            input_ids=self._tensors(ids, return_tensors),
            attention_mask=self._tensors([1] * len(ids), return_tensors))

    def decode(self, ids, skip_special_tokens=False, *a, **k):
        data = plain(ids) if not isinstance(ids, builtins.int) else [ids]
        if not isinstance(data, list):
            data = [data]
        if data and isinstance(data[0], list):
            if len(data) != 1:
                raise Unsupported(f"{MARK}: decode() of a batch")
            data = data[0]
        return vocab().decode(data, skip_special_tokens)

    def batch_decode(self, rows, skip_special_tokens=False, *a, **k):
        return [self.decode(r, skip_special_tokens) for r in plain(rows)]

    def convert_ids_to_tokens(self, ids, *a, **k):
        if isinstance(ids, (builtins.int, IntScalar)):
            return vocab().token(ids)
        return [vocab().token(i) for i in plain(ids)]

    def convert_tokens_to_ids(self, tokens):
        table = self.get_vocab()
        if isinstance(tokens, str):
            return table.get(tokens)
        return [table.get(t) for t in tokens]

    def tokenize(self, text, *a, **k):
        return [vocab().token(i) for i in vocab().encode(text)]

    def convert_tokens_to_string(self, tokens):
        return from_bl("".join(tokens))

    def apply_chat_template(self, conversation, *a, tokenize=True,
                            add_generation_prompt=False, return_tensors=None,
                            return_dict=False, enable_thinking=True, **k):
        text = chat_text(conversation, add_generation_prompt,
                         enable_thinking)
        if not tokenize:
            return text
        ids = vocab().encode(text)
        if return_dict:
            return BatchEncoding(
                input_ids=self._tensors(ids, return_tensors),
                attention_mask=self._tensors([1] * len(ids),
                                             return_tensors))
        return self._tensors(ids, return_tensors)

    def save_pretrained(self, *a, **k):
        return ()


class Config(types.SimpleNamespace):
    def to_dict(self):
        return dict(self.__dict__)


def model_config(name="Qwen/Qwen3-0.6B"):
    return Config(vocab_size=VOCAB_SIZE, eos_token_id=EOS_ID,
                  bos_token_id=PAD_ID, pad_token_id=None,
                  model_type="qwen3", name_or_path=name,
                  architectures=["Qwen3ForCausalLM"], hidden_size=1024,
                  num_hidden_layers=28, max_position_embeddings=40960,
                  torch_dtype="bfloat16", use_cache=True)


class Output(dict):
    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name)

    def __getitem__(self, key):
        if isinstance(key, builtins.int):
            return list(self.values())[key]
        return dict.__getitem__(self, key)

    def to_tuple(self):
        return tuple(self.values())


class Param:
    def __init__(self):
        self.device = CPU
        self.dtype = float32
        self.requires_grad = False


class CausalLM:
    """A transformers causal LM look-alike: model(input_ids).logits."""

    def __init__(self, name="Qwen/Qwen3-0.6B"):
        self.name_or_path = name
        self.config = model_config(name)
        self.generation_config = Config(eos_token_id=[EOS_ID, PAD_ID],
                                        pad_token_id=PAD_ID)
        self.device = CPU
        self.dtype = float32
        self.training = False

    @classmethod
    def from_pretrained(cls, name="Qwen/Qwen3-0.6B", *a, **k):
        vocab()
        oracle().base()
        return cls(str(name))

    def to(self, *a, **k):
        return self

    def eval(self):
        return self

    def train(self, mode=True):
        return self

    cpu = cuda = half = float = bfloat16 = requires_grad_ = to

    def parameters(self, *a, **k):
        return iter([Param()])

    def named_parameters(self, *a, **k):
        return iter([("weight", Param())])

    def num_parameters(self, *a, **k):
        return 596049920

    def get_input_embeddings(self):
        raise Unsupported(f"{MARK}: no embeddings")

    def generate(self, *a, **k):
        raise Unsupported(f"{MARK}: model.generate() is not emulated")

    def __call__(self, input_ids=None, *a, **k):
        if input_ids is None:
            input_ids = k.get("inputs") or (a[0] if a else None)
        if input_ids is None:
            raise Unsupported(f"{MARK}: forward pass without input_ids")
        batch = ids_batch(input_ids)
        orc = oracle()
        last = [orc.row(row, log=True) for row in batch]
        length = max(len(r) for r in batch)

        def fn(prefix):
            b, t = prefix
            if t == len(batch[b]) - 1:
                return last[b]
            return orc.row(batch[b][:t + 1])
        logits = Lazy((len(batch), length, VOCAB_SIZE), fn)
        return Output(logits=logits, past_key_values=None)

    forward = __call__


# --------------------------------------------------------------------------
# huggingface_hub
# --------------------------------------------------------------------------

def model_file(filename):
    path = os.path.join(model_dir(), os.path.basename(str(filename)))
    if not os.path.isfile(path):
        raise Unsupported(f"{MARK}: no file {filename!r} in the test model")
    return path


def hf_hub_download(repo_id=None, filename=None, *a, **k):
    if filename is None and a:
        filename = a[0]
    if filename is None:
        raise Unsupported(f"{MARK}: hf_hub_download() without a filename")
    sub = k.get("subfolder")
    return model_file(os.path.join(sub, filename) if sub else filename)


def snapshot_download(*a, **k):
    return model_dir()


def missing(module):
    def getattr_(name):
        if name.startswith("__"):
            raise AttributeError(name)
        raise AttributeError(f"{MARK}: {module}.{name} is not emulated")
    return getattr_
