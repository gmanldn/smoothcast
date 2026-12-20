"""The macOS iconset must follow Apple's naming: ``@2x`` is double the base size."""
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
import shortcuts  # noqa: E402

EXPECTED = {
    "icon_16x16.png": 16, "icon_16x16@2x.png": 32,
    "icon_32x32.png": 32, "icon_32x32@2x.png": 64,
    "icon_128x128.png": 128, "icon_128x128@2x.png": 256,
    "icon_256x256.png": 256, "icon_256x256@2x.png": 512,
    "icon_512x512.png": 512, "icon_512x512@2x.png": 1024,
}


def test_iconset_has_every_apple_size_at_the_right_pixel_dimension(tmp_path):
    produced: dict[str, int] = {}

    def fake_tool(command, **_kwargs):
        if command[0] == "sips":
            produced[Path(command[-1]).name] = int(command[command.index("-z") + 1])
            Path(command[-1]).write_bytes(b"png")
        elif command[0] == "iconutil":
            Path(command[command.index("-o") + 1]).write_bytes(b"icns")

    with mock.patch.object(shortcuts, "sys", mock.Mock(platform="darwin", executable=sys.executable)), \
         mock.patch.object(shortcuts.subprocess, "run", side_effect=fake_tool):
        shortcuts.install_macos(home=tmp_path)
    assert produced == EXPECTED
