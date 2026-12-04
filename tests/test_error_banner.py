"""Headless contract for the failure banner model (#207); no GTK."""
from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

import error_banner
import error_banner_ui
import errors
import failure_boundary

ROOT = Path(__file__).resolve().parents[1]


def _failure(code, detail="OSError: /home/sam/secret/film.mkv: token=abc123"):
    spec = errors.CATALOGUE[code]
    return failure_boundary.UserFailure(spec.message, spec.steps, detail, True, code)


@pytest.mark.parametrize("code", sorted(errors.CATALOGUE))
def test_every_catalogued_code_builds_a_banner_with_details_and_a_documented_anchor(code):
    banner = error_banner.build(_failure(code))
    assert banner.code == code and banner.steps and banner.message
    text = error_banner.details_text(banner)
    assert "How to fix it:" in text and "1. " in text and f"Code: {code}" in text
    assert f'id="{banner.anchor}"' in (ROOT / "docs" / "ERRORS.md").read_text(encoding="utf-8")
    ids = [action for action, _ in banner.actions]
    assert ids[-2:] == ["details", "copy"] and "retry" not in ids


def test_try_again_needs_both_a_retryable_code_and_a_retry_action():
    retryable = next(c for c, s in errors.CATALOGUE.items() if s.retryable)
    fixed = next(c for c, s in errors.CATALOGUE.items() if not s.retryable)
    labels = lambda banner: [label for _id, label in banner.actions]  # noqa: E731
    assert labels(error_banner.build(_failure(retryable), can_retry=True)) == [
        "Try again", "Details", "Copy diagnostics"]
    assert "Try again" not in labels(error_banner.build(_failure(retryable)))
    assert "Try again" not in labels(error_banner.build(_failure(fixed), can_retry=True))


def test_unknown_code_falls_back_to_the_internal_entry():
    banner = error_banner.build(failure_boundary.UserFailure("Oops. Retry.", ("Retry.",), "", False, "nope.nothing"))
    assert banner.code == errors.FALLBACK.code


def test_copied_diagnostics_hold_codes_and_type_but_no_arguments_paths_or_tokens():
    code = "cast.receiver_offline"
    text = error_banner.diagnostics_text(_failure(code), recent=[
        {"at": 1, "code": "media.unavailable", "context": {"file": "/home/sam/private/a.mkv"}},
        {"at": 2, "code": "not.a.code"}, {"at": 3, "code": code}])
    assert "Code: cast.receiver_offline" in text and "Exception type: OSError" in text
    assert "- media.unavailable (file=.../a.mkv)" in text and "not.a.code" not in text
    for secret in ("secret", "film.mkv", "abc123", "/home/sam/private"):
        assert secret not in text
    assert "Traceback" not in text


def test_recent_history_is_bounded_to_the_last_few_codes():
    history = [{"at": n, "code": "media.unavailable"} for n in range(50)]
    text = error_banner.diagnostics_text(_failure("media.unavailable"), recent=history, limit=3)
    assert text.count("- media.unavailable") == 3


def test_ui_details_dialog_never_exposes_tracebacks_or_exception_arguments(monkeypatch):
    presented = []

    class Dialog:
        @classmethod
        def new(cls, title, body):
            return cls(title, body)

        def __init__(self, title, body):
            self.title, self.body = title, body

        def add_response(self, *_args):
            pass

        def set_default_response(self, *_args):
            pass

        def connect(self, *_args):
            pass

        def present(self, _window):
            presented.append((self.title, self.body))

    adw = SimpleNamespace(AlertDialog=Dialog,
                          ResponseAppearance=SimpleNamespace(SUGGESTED="suggested"))
    monkeypatch.setitem(sys.modules, "gi", SimpleNamespace(repository=SimpleNamespace(Adw=adw)))
    monkeypatch.setitem(sys.modules, "gi.repository", SimpleNamespace(Adw=adw))
    canary = "Traceback /home/sam/private-film.mkv token=secret-value"
    error_banner_ui.show_details(SimpleNamespace(), _failure("media.unavailable", canary))

    assert len(presented) == 1
    title, body = presented[0]
    assert title and "How to fix it:" in body and "Code: media.unavailable" in body
    assert all(value not in title + body for value in (
        "Traceback", "/home/sam", "private-film.mkv", "secret-value"))


@pytest.mark.parametrize("limit", [0, -1, -20])
def test_nonpositive_history_limit_omits_history(limit):
    history = [{"code": "media.unavailable"} for _ in range(8)]
    text = error_banner.diagnostics_text(_failure("media.unavailable"), recent=history, limit=limit)
    assert "Recent error codes" not in text
    assert "- media.unavailable" not in text


def test_unknown_diagnostic_code_uses_catalogue_fallback():
    failure = failure_boundary.UserFailure("Oops", (), "", False, "private.unknown")
    text = error_banner.diagnostics_text(failure, recent=[])
    assert f"Code: {errors.FALLBACK.code}" in text
    assert "private.unknown" not in text


def test_desktop_store_notice_toast_for_future_and_corrupt(monkeypatch):
    """Native-window glue for the set-aside notice, moved out of store_notice; goes with GTK (#3384)."""
    import store
    shown = []
    monkeypatch.setattr(error_banner_ui, "present", lambda w, f: shown.append(f.code))
    toasts = []
    window = SimpleNamespace(toast=lambda t, error=False: toasts.append(t))
    monkeypatch.setattr(store, "QUARANTINED", ["bad.json"])
    monkeypatch.setattr(store, "FUTURE_SET_ASIDE", [])
    error_banner_ui.announce_store_notice(window)
    assert shown == ["app.store_corrupt_set_aside"] and not toasts
    monkeypatch.setattr(store, "FUTURE_SET_ASIDE", ["new.json"])
    error_banner_ui.announce_store_notice(window)
    assert shown[-1] == "app.store_future_schema" and not toasts
    monkeypatch.setattr(store, "QUARANTINED", [])
    monkeypatch.setattr(store, "FUTURE_SET_ASIDE", [])
    error_banner_ui.announce_store_notice(window)
    assert len(shown) == 2


def test_store_notice_no_longer_imports_the_gtk_glue():
    import ast
    import store_notice
    tree = ast.parse(Path(store_notice.__file__).read_text(encoding="utf-8"))
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert "error_banner_ui" not in imported
