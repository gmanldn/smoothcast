"""The scrub preview refuses a malformed playback source and keeps the previous one (#2071)."""
from pathlib import Path

import pytest

from web_scrub_preview import ScrubPreview, Source

JPEG = b"\xff\xd8frame\xff\xd9"
GOOD = Source("a", Path.cwd() / "fixture.mkv", 100, 0)


def make():
    jobs = []
    preview = ScrubPreview(jobs.append, decoder=lambda s, p: JPEG, clock=lambda: 0.0)
    preview.set_source(GOOD)
    return preview, jobs


@pytest.mark.parametrize("bad", [
    Source("", Path.cwd() / "m.mkv", 100, 0),
    Source("a", Path("relative.mkv"), 100, 0),
    Source("a", Path.cwd() / "m.mkv", 0, 0),
    Source("a", Path.cwd() / "m.mkv", -5, 0),
    Source("a", Path.cwd() / "m.mkv", float("nan"), 0),
    Source("a", Path.cwd() / "m.mkv", float("inf"), 0),
    Source("a", Path.cwd() / "m.mkv", 100, -1),
    Source("a", Path.cwd() / "m.mkv", 100, True),
    Source("a", Path.cwd() / "m.mkv", 100, "0"),
])
def test_malformed_source_is_rejected_and_the_old_source_survives(bad):
    preview, jobs = make()
    with pytest.raises(ValueError, match="invalid preview source"):
        preview.set_source(bad)
    preview.request("a", 4)
    assert len(jobs) == 1, "the previous valid source must still serve requests"


def test_clearing_the_source_stops_all_previews():
    preview, jobs = make()
    preview.set_source(None)
    assert preview.request("a", 4) is None
    assert not jobs
