"""A path cannot add directives to the ffmpeg concat listing (#6695)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import photo_slideshow as ps  # noqa: E402


@pytest.mark.parametrize("bad", ["/t/a\nfile '/etc/passwd'.jpg", "/t/a\r.jpg", "/t/a\0.jpg"])
def test_line_breaking_paths_are_refused(bad):
    with pytest.raises(ValueError):
        ps.concat_list(["/t/ok.jpg", bad], 6)


def test_every_line_is_a_file_or_duration_directive():
    names = ["/t/café [1] %41 #x?.jpg", "/t/it's.jpg", "/t/-dash.jpg", "/t/’q.jpg"]
    for line in ps.concat_list(names, 6).splitlines():
        assert line.startswith(("file '", "duration "))
