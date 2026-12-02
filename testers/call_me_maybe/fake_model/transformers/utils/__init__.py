"""Fake transformers.utils for the 42next test model."""

import logging as _logging
import types

import next42_fake as _f


def _noop(*a, **k):
    return None


logging = types.SimpleNamespace(
    set_verbosity_error=_noop, set_verbosity_warning=_noop,
    set_verbosity_info=_noop, set_verbosity=_noop,
    disable_progress_bar=_noop, enable_progress_bar=_noop,
    disable_default_handler=_noop, enable_default_handler=_noop,
    get_logger=_logging.getLogger, ERROR=40, WARNING=30, INFO=20)


def cached_file(path_or_repo_id, filename, *a, **k):
    return _f.model_file(filename)


def is_torch_available():
    return True


__getattr__ = _f.missing("transformers.utils")
