"""Fast Web Store packaging contract; no network, store account or browser."""
import hashlib
import io
import json
from pathlib import Path
import sys
import zipfile

import pytest
import sender_companion_files

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_companion_store as store


@pytest.mark.unit
def test_store_package_is_rooted_deterministic_and_matches_canonical_files():
    files = sender_companion_files.files()
    archive, receipt = store.build_package(files)
    assert store.build_package(dict(reversed(list(files.items())))) == (archive, receipt)
    assert receipt["extension_version"] == sender_companion_files.VERSION
    assert receipt["archive_sha256"] == hashlib.sha256(archive).hexdigest()
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        assert bundle.namelist() == sorted(files)
        assert "manifest.json" in bundle.namelist()
        assert all("/" not in name for name in bundle.namelist())
        assert bundle.testzip() is None
        for name, body in files.items():
            assert bundle.read(name) == body
            assert receipt["files_sha256"][name] == hashlib.sha256(body).hexdigest()


@pytest.mark.unit
@pytest.mark.parametrize("change", [
    {"manifest_version": 2},
    {"permissions": ["activeTab", "scripting", "storage", "tabs"]},
    {"host_permissions": ["<all_urls>"]},
    {"optional_host_permissions": ["<all_urls>"]},
    {"background": {"service_worker": "https://example.org/worker.js"}},
    {"content_security_policy": {"extension_pages": "script-src 'unsafe-eval'"}},
    {"key": "unexpected"},
    {"version": "0"},
    {"version": "01.0"},
    {"version": "65536.1"},
    {"version": "1.2.3.4.5"},
])
def test_manifest_drift_fails_closed(change):
    files = sender_companion_files.files()
    manifest = json.loads(files["manifest.json"])
    manifest.update(change)
    files["manifest.json"] = json.dumps(manifest).encode()
    with pytest.raises(ValueError):
        store.build_package(files)


@pytest.mark.unit
@pytest.mark.parametrize("mutation", ["extra", "missing", "empty", "bad_icon"])
def test_inventory_drift_fails_closed(mutation):
    files = sender_companion_files.files()
    if mutation == "extra":
        files[".env"] = b"not for distribution"
    elif mutation == "missing":
        files.pop("worker.js")
    elif mutation == "empty":
        files["worker.js"] = b""
    else:
        files["icon-16.png"] = b"not a PNG"
    with pytest.raises(ValueError):
        store.build_package(files)


@pytest.mark.unit
def test_write_is_repeatable_and_refuses_same_version_different_bytes(tmp_path):
    files = sender_companion_files.files()
    archive, receipt = store.write_package(tmp_path, files)
    before = archive.read_bytes(), receipt.read_bytes()
    assert store.write_package(tmp_path, files) == (archive, receipt)
    files["worker.js"] += b"\n// changed"
    with pytest.raises(FileExistsError):
        store.write_package(tmp_path, files)
    assert (archive.read_bytes(), receipt.read_bytes()) == before
