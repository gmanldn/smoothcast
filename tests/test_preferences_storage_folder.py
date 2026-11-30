"""#767: native Preferences storage-folder row and its persistence handlers.

No window or receiver is opened: the row wiring is checked by reading the
module, and the handlers run against fakes.
"""
from __future__ import annotations

from pathlib import Path

import preferences_room_ui
import storage_folder

SRC = Path(__file__).resolve().parents[1] / "src" / "preferences_room_ui.py"


def _source() -> str:
    return SRC.read_text(encoding="utf-8")


class _Row:
    def __init__(self) -> None:
        self.subtitle = ""

    def set_subtitle(self, text: str) -> None:
        self.subtitle = text


class _Owner:
    def __init__(self) -> None:
        self.cfg: dict = {}
        self.toasts: list[tuple[str, bool]] = []

    def toast(self, message: str, error: bool = False) -> None:
        self.toasts.append((message, error))


def _mixin(monkeypatch):
    saved: list[dict] = []
    monkeypatch.setattr(preferences_room_ui, "save_config", lambda cfg: saved.append(dict(cfg)))
    mixer = preferences_room_ui.RoomPreferencesMixin()
    mixer.owner = _Owner()
    mixer.storage_row = _Row()
    return mixer, saved


def test_room_preferences_builds_the_storage_row():
    source = _source()
    assert "self._build_storage_row(room)" in source
    for needle in ("Choose folder…", "Reset to default", "storage_folder.CONFIG_KEY",
                   "select_folder", "paths.cache_dir()"):
        assert needle in source, needle


def test_choosing_a_valid_folder_is_validated_and_persisted(tmp_path, monkeypatch):
    chosen = tmp_path / "big"
    chosen.mkdir(mode=0o700)
    mixer, saved = _mixin(monkeypatch)

    mixer._apply_storage_folder(str(chosen))

    assert mixer.owner.cfg[storage_folder.CONFIG_KEY] == str(chosen.resolve())
    assert saved and saved[-1][storage_folder.CONFIG_KEY] == str(chosen.resolve())
    assert mixer.owner.toasts and mixer.owner.toasts[-1][1] is False
    assert "portal-uploads" in mixer.storage_row.subtitle


def test_a_rejected_folder_keeps_the_current_one(tmp_path, monkeypatch):
    mixer, saved = _mixin(monkeypatch)

    mixer._apply_storage_folder("relative/path")

    assert storage_folder.CONFIG_KEY not in mixer.owner.cfg
    assert not saved
    assert mixer.owner.toasts and mixer.owner.toasts[-1][1] is True


def test_reset_removes_the_configured_folder(tmp_path, monkeypatch):
    mixer, saved = _mixin(monkeypatch)
    mixer.owner.cfg[storage_folder.CONFIG_KEY] = str(tmp_path)

    mixer._reset_storage_folder()

    assert storage_folder.CONFIG_KEY not in mixer.owner.cfg
    assert saved
    assert mixer.owner.toasts[-1][0] == "Storage folder reset to default"
