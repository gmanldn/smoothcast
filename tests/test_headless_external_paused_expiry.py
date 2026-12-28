"""#8740: another app's paused card leaves after ten minutes, even across restarts."""
from __future__ import annotations

from headless_external import PAUSED_TTL, ExternalPlayback

SPOTIFY = {"player_state": "PAUSED", "current_time": 0.0, "title": "A podcast",
           "content_id": "spotify:episode:1", "media_session_id": 1}


def model(now, path=None):
    # No background lookups: a worker still importing would outlive its test.
    made = ExternalPlayback(wall=lambda: now[0], submit=lambda *a, **k: None)
    if path is not None:
        made.remember_pauses(path)
    return made


def see(made, **changes):
    made.observe("tv", {**SPOTIFY, **changes}, ours=False)
    return made.snapshot()


def test_paused_card_expires_and_resume_brings_it_back():
    now = [1000.0]
    made = model(now)
    assert see(made)["paused"]
    now[0] += PAUSED_TTL - 1
    assert see(made) is not None
    now[0] += 1
    assert see(made) is None and not made.active()
    assert see(made, player_state="PLAYING") is not None
    assert see(made) is not None  # a fresh pause starts a fresh ten minutes


def test_restart_and_brief_idle_keep_the_original_pause_time(tmp_path):
    now, path = [1000.0], tmp_path / "paused.json"
    assert see(model(now, path)) is not None
    now[0] += PAUSED_TTL
    restarted = model(now, path)
    restarted.observe("tv", {"player_state": "IDLE"}, ours=False)
    assert see(restarted) is None


def test_other_media_gets_its_own_timer_and_bad_file_is_ignored(tmp_path):
    now, path = [1000.0], tmp_path / "paused.json"
    path.write_text("[not a mapping", encoding="utf-8")
    made = model(now, path)
    see(made)
    now[0] += PAUSED_TTL
    assert see(made, content_id="spotify:episode:2") is not None

def test_deeply_nested_pause_history_is_ignored_and_replaced_with_valid_history(tmp_path):
    now, path = [1000.0], tmp_path / "paused.json"
    path.write_text("[" * 100_000 + "]" * 100_000, encoding="utf-8")
    made = model(now, path)
    assert see(made)["paused"]
    now[0] += PAUSED_TTL
    assert see(model(now, path)) is None
    assert see(made, player_state="PLAYING") is not None
