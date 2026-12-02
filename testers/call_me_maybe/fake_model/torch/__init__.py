"""Fake torch for the 42next test model (see next42_fake.py)."""

import types

import next42_fake as _f

__version__ = "2.0.0+42next"

Tensor = _f.Tensor
LongTensor = FloatTensor = IntTensor = Tensor
Size = _f.Size
dtype = _f.DType
device = _f.Device
tensor = _f.tensor
as_tensor = _f.tensor
no_grad = inference_mode = enable_grad = set_grad_enabled = _f.NoGrad
softmax = _f.softmax
log_softmax = _f.log_softmax

float32 = _f.float32
float16 = half = _f.float16
bfloat16 = _f.bfloat16
float64 = double = _f.float64
int64 = long = _f.int64
int32 = _f.int32
bool = _f.bool_

cuda = types.SimpleNamespace(
    is_available=lambda: False, device_count=lambda: 0,
    empty_cache=lambda: None, manual_seed=lambda *a: None,
    manual_seed_all=lambda *a: None, is_bf16_supported=lambda: False)
backends = types.SimpleNamespace(
    mps=types.SimpleNamespace(is_available=lambda: False,
                              is_built=lambda: False),
    cudnn=types.SimpleNamespace(enabled=False, benchmark=False,
                                deterministic=False))
mps = types.SimpleNamespace(is_available=lambda: False,
                            empty_cache=lambda: None)


def is_tensor(x):
    return isinstance(x, Tensor)


def from_numpy(a):
    return _f.tensor(a.tolist())


def manual_seed(*a, **k):
    return None


def set_num_threads(*a, **k):
    return None


def get_num_threads():
    return 1


def set_default_dtype(*a, **k):
    return None


def get_default_dtype():
    return float32


def compile(model, *a, **k):
    return model


def argmax(t, dim=None, keepdim=False):
    return _f.tensor(t).argmax(dim) if not isinstance(t, Tensor) \
        else t.argmax(dim)


def stack(tensors, dim=0):
    if dim != 0:
        raise _f.Unsupported(f"{_f.MARK}: torch.stack(dim={dim})")
    return Tensor([_f.plain(t) for t in tensors])


def cat(tensors, dim=0):
    parts = [_f.plain(t) for t in tensors]
    if all(not p or not isinstance(p[0], list) for p in parts):
        return Tensor([x for p in parts for x in p])
    if dim in (-1, 1):
        rows = [sum((p[i] for p in parts), []) for i in range(len(parts[0]))]
        return Tensor(rows)
    if dim == 0:
        return Tensor([r for p in parts for r in p])
    raise _f.Unsupported(f"{_f.MARK}: torch.cat(dim={dim})")


def _filled(value, shape, dt):
    if len(shape) == 1 and isinstance(shape[0], (tuple, list)):
        shape = tuple(shape[0])
    n = 1
    for s in shape:
        n *= s
    t = Tensor(_f.build([value] * n, list(shape)))
    return t._cast(dt) if dt is not None else t


def ones(*shape, dtype=None, **k):
    return _filled(1, shape, dtype)


def zeros(*shape, dtype=None, **k):
    return _filled(0, shape, dtype)


def ones_like(t, dtype=None, **k):
    return _filled(1, tuple(t.shape), dtype or t.dtype)


def zeros_like(t, dtype=None, **k):
    return _filled(0, tuple(t.shape), dtype or t.dtype)


def arange(start, end=None, step=1, **k):
    if end is None:
        start, end = 0, start
    return Tensor(list(range(start, end, step)))


__getattr__ = _f.missing("torch")
