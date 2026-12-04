"""Ratchet for the GTK retirement risk 1 (docs/GTK_DELETION_MANIFEST.md, PR 1).

Every test that reads the native GUI source through ``tests/gui_source.py`` must say what it does
when a GUI module is deleted: ``requires_gui_modules("cast_ui.py", ...)`` SKIPS it (with a reason)
once a named module is gone and still asserts in full while the module exists;
``requires_gui_modules()`` with no names declares that it reads only surviving ENGINE modules.
A new reader without the declaration fails here, so the deletion PR cannot be surprised again.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

import gui_source

TESTS = Path(__file__).resolve().parent
READS_GUI = re.compile(r"^\s*(?:from|import)\s+gui_source\b|\bGUI_MODULES\b|\bgui_paths\b", re.M)
DECLARES = re.compile(r"\brequires_gui_modules\(([^)]*)\)")
# Files allowed to be tolerance-skipped once the modules are gone.  Only shrinks.
MAX_TOLERANCE_SKIPPED_FILES = 48


def _readers() -> dict[str, list[str]]:
    """``{test file: [declared module names, one entry per declaration]}`` for every GUI-source reader."""
    found: dict[str, list[str]] = {}
    for path in sorted(TESTS.glob("test_*.py")):
        if path.name == Path(__file__).name:
            continue
        text = path.read_text(encoding="utf-8")
        if READS_GUI.search(text):
            found[path.name] = [m.group(1) for m in DECLARES.finditer(text)]
    return found


def test_every_gui_source_reader_declares_its_tolerance():
    undeclared = sorted(name for name, decls in _readers().items() if not decls)
    assert not undeclared, (
        f"{undeclared} read GUI source through tests/gui_source.py without "
        "gui_source.requires_gui_modules(...). Name the GUI modules the assertions need (the test then "
        "SKIPS with a reason once they are deleted), or call it with no names if it only reads surviving "
        "engine modules and passes under SMOOTHCAST_GUI_ABSENT=doomed. Never weaken an assertion.")


def test_tolerance_skipped_file_count_only_shrinks(record_property):
    tolerant = sorted(name for name, decls in _readers().items() if any(d.strip() for d in decls))
    engine_only = sorted(name for name, decls in _readers().items() if decls and not any(d.strip() for d in decls))
    record_property("tolerance_skipped_files", len(tolerant))
    record_property("engine_only_files", len(engine_only))
    print(f"gui_source tolerance: {len(tolerant)} files skip once their GUI modules are deleted, "
          f"{len(engine_only)} read only surviving engine modules")
    assert len(tolerant) <= MAX_TOLERANCE_SKIPPED_FILES, (
        f"{len(tolerant)} tolerance-skipped files exceeds the ratchet {MAX_TOLERANCE_SKIPPED_FILES}: "
        "retarget tests at the GTK-free module that now owns the behaviour instead of adding skips.")


@pytest.fixture
def simulated(monkeypatch):
    def apply(value: str):
        monkeypatch.setenv(gui_source.ABSENT_ENV, value)
        gui_source.reset_caches()
    yield apply
    monkeypatch.delenv(gui_source.ABSENT_ENV, raising=False)
    gui_source.reset_caches()


def test_doomed_and_surviving_sets_partition_gui_modules():
    assert gui_source.DOOMED_GUI_MODULES | gui_source.SURVIVING_GUI_MODULES == set(gui_source.GUI_MODULES)
    assert not gui_source.DOOMED_GUI_MODULES & gui_source.SURVIVING_GUI_MODULES
    assert "cast_session.py" in gui_source.SURVIVING_GUI_MODULES
    assert "cast_ui.py" in gui_source.DOOMED_GUI_MODULES


def _native_window_exists() -> bool:
    return "cast_ui.py" not in gui_source.absent_modules()


@pytest.mark.skipif(not _native_window_exists(), reason="cast_ui.py is gone: nothing left to assert in full")
def test_mark_asserts_in_full_while_modules_exist():
    mark = gui_source.requires_gui_modules("cast_ui.py", "cast_session.py")
    assert mark.name == "skipif" and mark.args == (False,)


def test_mark_skips_with_reason_when_a_named_module_is_gone(simulated):
    simulated("cast_ui.py")
    mark = gui_source.requires_gui_modules("cast_ui.py", "cast_session.py")
    assert mark.args == (True,)
    assert "cast_ui.py" in mark.kwargs["reason"] and "no longer exists" in mark.kwargs["reason"]
    assert gui_source.requires_gui_modules("cast_session.py").args == (False,)
    assert gui_source.requires_gui_modules().args == (False,)


def test_mark_rejects_unknown_module_names():
    with pytest.raises(ValueError, match="outside the native set"):
        gui_source.requires_gui_modules("cast_uii.py")


def test_simulated_deletion_keeps_the_engine_source_readable(simulated):
    if _native_window_exists():
        assert "class UiMixin" in gui_source.combined_source()
    simulated("doomed")
    assert gui_source.absent_modules() == gui_source.DOOMED_GUI_MODULES | gui_source.OTHER_NATIVE_MODULES
    text = gui_source.combined_source()
    assert "class UiMixin" not in text and "class PreferencesWindow" not in text
    methods = gui_source.main_window_methods()
    assert methods, "the surviving engine mixins must still reassemble a MainWindow"
    assert "_build_ui" not in methods
    assert set(gui_source.gui_paths()) == {
        gui_source.ROOT / "src" / name for name in gui_source.SURVIVING_GUI_MODULES}


def test_unknown_simulated_names_fail_loudly(simulated):
    simulated("nope.py")
    with pytest.raises(ValueError, match="outside the native set"):
        gui_source.absent_modules()


def test_doomed_token_skips_when_any_doomed_module_is_gone_and_reads_degrade_to_empty(simulated):
    simulated("cast_av.py")
    assert gui_source.requires_gui_modules(gui_source.ANY_DOOMED).args == (True,)
    assert gui_source.read_native_source("cast_av.py") == ""
    assert "class SessionMixin" in gui_source.read_native_source("cast_session.py")
    simulated("")
    assert gui_source.requires_gui_modules(gui_source.ANY_DOOMED).args == (not _native_window_exists(),)
