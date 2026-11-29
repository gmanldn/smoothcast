import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
import install_summary as S  # noqa: E402


def test_summary_for_this_checkout_has_all_four_facts():
    text = "\n".join(S.lines(ROOT))
    assert text.startswith("SUCCESS: SmoothCast is installed and ready.")
    f = S.facts(ROOT)
    assert f["location"] == str(ROOT) and f["version"].startswith("v")
    for label in ("Install location", "Install version", "Latest commit", "Install name"):
        assert label in text


def test_unreadable_install_still_reports_without_raising(tmp_path):
    f = S.facts(tmp_path)
    assert f["name"] == S.UNKNOWN and f["commit_date"] == S.UNKNOWN
    assert "verified" in S.lines(tmp_path, checked=True)[0]


def test_sys_path_is_restored(tmp_path):
    before = list(sys.path)
    S.facts(tmp_path)
    assert sys.path == before
