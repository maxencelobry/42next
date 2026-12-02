"""Fake torch.nn.functional for the 42next test model."""

import next42_fake as _f

softmax = _f.softmax
log_softmax = _f.log_softmax

__getattr__ = _f.missing("torch.nn.functional")
