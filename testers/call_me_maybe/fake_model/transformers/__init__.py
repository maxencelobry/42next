"""Fake transformers for the 42next test model (see next42_fake.py)."""

import next42_fake as _f

from . import utils
from .utils import logging

__version__ = "4.99.0+42next"

AutoTokenizer = PreTrainedTokenizer = PreTrainedTokenizerFast = \
    PreTrainedTokenizerBase = Qwen2Tokenizer = Qwen2TokenizerFast = \
    _f.Tokenizer
AutoModelForCausalLM = AutoModel = PreTrainedModel = Qwen3ForCausalLM = \
    Qwen2ForCausalLM = _f.CausalLM
BatchEncoding = _f.BatchEncoding


class AutoConfig:
    @classmethod
    def from_pretrained(cls, name="Qwen/Qwen3-0.6B", *a, **k):
        return _f.model_config(str(name))


class GenerationConfig(_f.Config):
    @classmethod
    def from_pretrained(cls, *a, **k):
        return cls(eos_token_id=[_f.EOS_ID, _f.PAD_ID])


PretrainedConfig = AutoConfig


def set_seed(*a, **k):
    return None


__all__ = ["utils", "logging"]
__getattr__ = _f.missing("transformers")
