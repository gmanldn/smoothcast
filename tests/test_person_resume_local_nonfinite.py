"""A local record() must refuse non-finite numbers, as a peer batch already does (#5764)."""
import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import person_resume as pr


@pytest.mark.parametrize("pos,dur,now", [
    (math.nan, 6000, 1.0), (600, math.inf, 1.0), (600, math.nan, 1.0), (math.inf, 6000, 1.0),
    (600, 6000, math.nan), (600, 6000, math.inf),
])
def test_non_finite_local_write_is_refused_and_not_persisted(tmp_path, pos, dur, now):
    path = tmp_path / "resume.json"
    s = pr.ResumeStore("A", path=path)
    assert s.record("sam", "film", 600, 6000, 0.5)
    assert s.record("sam", "film", pos, dur, now) is False
    assert s.get("sam", "film")["pos"] == 600           # the good row is untouched
    assert s.delta() == [r for r in s.delta() if all(math.isfinite(r[k]) for k in ("pos", "dur", "updated_at"))]
    text = path.read_text()
    assert "NaN" not in text and "Infinity" not in text
    assert pr.ResumeStore("A", path=path).get("sam", "film")["pos"] == 600
