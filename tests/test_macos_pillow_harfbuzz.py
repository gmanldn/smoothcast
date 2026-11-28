from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ci.fix_macos_pillow_harfbuzz import replace_pillow_harfbuzz


def test_replaces_every_pillow_copy_in_onedir_and_app_bundle(tmp_path):
    dist = tmp_path / "dist"
    source = tmp_path / "brew" / "lib" / "libharfbuzz.0.dylib"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"gtk-compatible harfbuzz")
    targets = [
        dist / "SmoothCast" / "_internal" / "PIL" / ".dylibs" / source.name,
        dist / "SmoothCast.app" / "Contents" / "Frameworks" / "PIL" / ".dylibs" / source.name,
    ]
    for target in targets:
        target.parent.mkdir(parents=True)
        target.write_bytes(b"pillow harfbuzz without hb-glib")

    assert replace_pillow_harfbuzz(dist, source.parent.parent) == 2
    assert [target.read_bytes() for target in targets] == [source.read_bytes()] * 2
    assert not list(dist.rglob("*.smoothcast-tmp"))


def test_missing_homebrew_library_fails_closed(tmp_path):
    target = tmp_path / "dist" / "SmoothCast" / "_internal" / "PIL" / ".dylibs" / "libharfbuzz.0.dylib"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"unchanged")

    with pytest.raises(FileNotFoundError, match="Homebrew HarfBuzz dylib missing"):
        replace_pillow_harfbuzz(tmp_path / "dist", tmp_path / "missing")
    assert target.read_bytes() == b"unchanged"
