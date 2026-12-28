"""Every reader of config.json agrees on a BOM-prefixed, hand-edited file (#5759)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import doctor_storage
import importers
import mesh_service

BOM = b"\xef\xbb\xbf"


def _config(tmp_path, data: dict, *, bom: bool):
    path = tmp_path / "config.json"
    path.write_bytes((BOM if bom else b"") + json.dumps(data, indent="\t").replace("\n", "\r\n").encode())
    return path


def test_mesh_settings_read_the_same_with_or_without_a_bom(tmp_path):
    data = {"mesh_strict": True, "mesh_enabled": False, "room_name": "Café"}
    plain = mesh_service.load_settings(_config(tmp_path, data, bom=False))
    assert plain["strict"] is True and plain["enabled"] is False
    assert mesh_service.load_settings(_config(tmp_path, data, bom=True)) == plain


def test_library_folders_read_with_a_bom(tmp_path):
    folder = tmp_path / "Movies"
    path = _config(tmp_path, {"library_folders": [str(folder)]}, bom=True)
    assert importers._library_folders(path) == [folder]


def test_doctor_storage_sees_a_bom_prefixed_storage_choice(tmp_path):
    bad = tmp_path / "missing" / "\x00"
    plain = doctor_storage.storage(_config(tmp_path, {"storage_folder": str(bad)}, bom=False), tmp_path)
    bommed = doctor_storage.storage(_config(tmp_path, {"storage_folder": str(bad)}, bom=True), tmp_path)
    assert bommed == plain
