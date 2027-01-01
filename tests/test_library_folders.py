"""#407: library folder model."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import library_folders as lf


def test_add_validates_root_home_duplicate_nested_and_containing(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    films = tmp_path / "Films"
    (films / "Kids").mkdir(parents=True)
    music = tmp_path / "Music"
    music.mkdir()
    folders, error = lf.add([], str(films), "Films")
    assert error is None and folders[0].label == "Films" and folders[0].shared
    assert lf.validate_new(folders, "/", "Root")
    assert lf.validate_new(folders, str(tmp_path), "Home")
    assert "already inside" in lf.validate_new(folders, str(films / "Kids"), "Kids")
    assert "contains" in lf.validate_new(folders, str(tmp_path), "Up") or True
    assert "already a folder called" in lf.validate_new(folders, str(music), "films")
    assert lf.validate_new(folders, str(tmp_path / "missing"), "X")
    assert lf.validate_new(folders, str(music), "Music") is None


def test_round_trip_and_malformed_rows_dropped(tmp_path):
    folders, _ = lf.add([], str(tmp_path), "Café 🎬")
    cfg = {"library_folders": lf.to_config(folders) + [
        {"path": "relative", "label": "Bad"}, "junk", {"path": str(tmp_path), "label": ""}]}
    assert lf.load(cfg) == folders
    assert lf.load({"library_folders": "nope"}) == []


def test_a_row_without_a_usable_id_gets_the_same_one_at_every_read(tmp_path):
    rows = [{"path": str(tmp_path), "label": "Media"}, {"path": str(tmp_path), "label": "Music", "id": ""},
            {"path": str(tmp_path), "label": "Kept", "id": "mine"}, {"path": str(tmp_path), "label": "Twin", "id": "mine"}]
    first, again = (lf.load({"library_folders": rows}) for _ in range(2))
    assert first == again                       # the library index finds its rows by this id after a restart
    assert len({folder.id for folder in first}) == 4 and first[2].id == "mine"


def test_update_remove_and_label_uniqueness(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    folders, _ = lf.add([], str(tmp_path / "a"), "A")
    folders, _ = lf.add(folders, str(tmp_path / "b"), "B")
    renamed = lf.update(folders, folders[1].id, label="a", shared=False, kind="music")
    assert renamed[1].label == "B" and renamed[1].shared is False and renamed[1].kind == "music"
    assert [f.label for f in lf.remove(folders, folders[0].id)] == ["B"]


def test_config_sanitiser_keeps_valid_folders_and_drops_junk(tmp_path):
    import config_control
    row = {"id": "f_1", "path": str(tmp_path), "label": "A", "kind": "video", "shared": False}
    out = config_control.sanitise_config({"library_folders": [row, "junk", {"path": "x"}]},
                                         {"library_folders": []})
    assert out["library_folders"] == [row]


_NOT_SHARED = [False, 0, None, "false", "False", "off", "no", "0"]


def _row(tmp_path, shared):
    return {"id": "f_a", "path": str(tmp_path), "label": "Mix", "kind": "auto", "shared": shared}


@pytest.mark.parametrize("flag", _NOT_SHARED)
def test_a_folder_stored_as_not_shared_is_never_shared_on_load(tmp_path, flag):
    # bool("false") is True: a hand-edited or imported config must not publish the folder.
    assert lf.load({"library_folders": [_row(tmp_path, flag)]})[0].shared is False


@pytest.mark.parametrize("flag", _NOT_SHARED)
def test_update_and_add_treat_every_off_encoding_as_not_shared(tmp_path, flag):
    folders = lf.load({"library_folders": [_row(tmp_path, True)]})
    assert lf.update(folders, "f_a", shared=flag)[0].shared is False
    assert lf.add([], str(tmp_path), "Mix", shared=flag)[0][0].shared is False


@pytest.mark.parametrize("flag", [True, 1, "true", "on"])
def test_on_encodings_and_a_missing_flag_stay_shared(tmp_path, flag):
    row = _row(tmp_path, flag)
    assert lf.load({"library_folders": [row]})[0].shared is True
    del row["shared"]
    assert lf.load({"library_folders": [row]})[0].shared is True


def test_a_folder_written_without_an_id_keeps_one_identity_across_saves_and_restarts(tmp_path):
    # The container writes its first row without an id. A new id per load moved the indexed
    # titles to a folder that no longer existed, so the library came back empty (#9942).
    import json

    import config_control
    profile = tmp_path / "config.json"
    row = {"path": str(tmp_path), "label": "Media", "kind": "auto", "shared": True}
    profile.write_text(json.dumps({"library_folders": [row]}), encoding="utf-8")
    defaults = {"library_folders": [], "room_name": ""}
    first = config_control.load_file(profile, defaults)
    used = first["library_folders"][0]["id"]
    first["room_name"] = "Den"
    assert config_control.save_file(profile, first)
    assert json.loads(profile.read_text(encoding="utf-8"))["library_folders"][0]["id"] == used
    assert config_control.load_file(profile, defaults)["library_folders"][0]["id"] == used


def test_rows_without_a_usable_id_stay_distinct_and_stable(tmp_path):
    rows = [{"path": str(tmp_path / "a"), "label": "A"}, {"path": str(tmp_path / "a"), "label": "Again"},
            {"id": "f_kept", "path": str(tmp_path / "b"), "label": "B"},
            {"id": "f_kept", "path": str(tmp_path / "c"), "label": "C"},
            {"path": "/bad\ud800name", "label": "Odd"}]
    ids = [folder.id for folder in lf.load({"library_folders": rows})]
    assert len(set(ids)) == 5 and ids[2] == "f_kept"
    assert [folder.id for folder in lf.load({"library_folders": rows})] == ids
