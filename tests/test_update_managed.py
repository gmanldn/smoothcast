"""The setup-module loader used by the installed updater (#579, #690)."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

import update_managed as um

SETUP = Path(um.__file__).resolve().parent.parent / "setup"


@pytest.fixture
def clean_modules():
    """Drop setup modules (and their bare names) the loader may add to sys.modules."""
    names = ("install_location", "managed_activation", "managed_generations",
             "checkout_refresh", "launch", "managed_probe", "managed_source",
             "managed_startup", "managed_archive", "managed_fetch", "install_summary", "bootstrap",
             "native_runtime", "auto_update")
    saved = {n: sys.modules.get(n) for n in names}
    yield
    for name, module in saved.items():
        if module is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = module


def test_loads_by_path_without_mutating_sys_path(clean_modules):
    before = list(sys.path)
    module = um._load_setup_module(SETUP, "install_location")
    assert sys.path == before                      # no sys.path edit
    assert module is sys.modules["install_location"]
    assert callable(getattr(module, "update_lock", None))


def test_is_order_independent_between_siblings(clean_modules):
    # managed_activation imports managed_generations at module level, but the
    # loader is told to load it first; the fixpoint pass retries it after the
    # sibling it needs is available.
    module = um._load_setup_module(SETUP, "managed_generations", "managed_activation")
    assert module is sys.modules["managed_generations"]
    assert "managed_activation" in sys.modules


def test_missing_module_raises_a_module_not_found_error(clean_modules):
    with pytest.raises(ImportError):
        um._load_setup_module(SETUP, "definitely_not_a_setup_module")
