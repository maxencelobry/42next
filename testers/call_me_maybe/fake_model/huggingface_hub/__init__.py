"""Fake huggingface_hub for the 42next test model: nothing is downloaded,
the files come from the folder of the test model."""

import next42_fake as _f

__version__ = "0.99.0+42next"

hf_hub_download = _f.hf_hub_download
snapshot_download = _f.snapshot_download


def try_to_load_from_cache(repo_id=None, filename=None, *a, **k):
    try:
        return _f.model_file(filename)
    except _f.Unsupported:
        return None


def login(*a, **k):
    return None


logout = login

__getattr__ = _f.missing("huggingface_hub")
