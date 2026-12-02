"""Fake torch.nn for the 42next test model."""

import next42_fake as _f

from . import functional  # noqa: F401


class Module:
    def __init__(self, *a, **k):
        pass

    def to(self, *a, **k):
        return self

    def eval(self):
        return self


__getattr__ = _f.missing("torch.nn")
