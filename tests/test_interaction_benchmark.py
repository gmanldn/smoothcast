"""Driver contract for the isolated interaction benchmark (#683, part of #627).

GTK-free: the mixin's action map is exercised with a fake window, so a rename
of the volume control cannot silently drop the volume scenario again.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import interaction_benchmark as driver  # noqa: E402


class _Driver(driver.InteractionBenchmarkMixin):
    pass


def _window(**overrides):
    base = dict(toggle_play=lambda: None, seek_to=lambda *_: None,
                _rebuild_queue=lambda: None, _remove_queue=lambda *_: None,
                _nudge_volume=lambda *_: None)
    base.update(overrides)
    return SimpleNamespace(**base)


def test_driver_covers_every_budgeted_scenario():
    actions = _Driver()._interaction_actions(_window())
    assert set(actions) == {
        "play_pause", "seek", "volume", "queue_rebuild_1000", "queue_remove_1000",
    }


def test_driver_measures_volume_through_the_window_nudge():
    seen = []
    actions = _Driver()._interaction_actions(
        _window(_nudge_volume=lambda delta: seen.append(delta)))
    actions["volume"]()
    assert seen == [1]


def test_driver_only_runs_when_the_isolated_job_names_an_output_path():
    assert driver.samples_path({}) is None
    assert driver.samples_path({driver.SAMPLES_ENV: "   "}) is None
    assert driver.samples_path({driver.SAMPLES_ENV: "/tmp/s.json"}) == Path("/tmp/s.json")
    assert not driver.queue_controls_only({})
    assert driver.queue_controls_only({driver.QUEUE_CONTROLS_ENV: "1"})
    assert not driver.queue_controls_only({driver.QUEUE_CONTROLS_ENV: "true"})


def test_shared_queue_readback_check_uses_ordered_opaque_ids():
    paths = ["/media/one.mp4", "/media/two.mp4"]
    ids = [hashlib.sha256(path.encode("utf-8")).hexdigest()[:12] for path in paths]
    window = SimpleNamespace(_room_service=SimpleNamespace(snapshot=lambda: {
        "queue": {"revision": 8, "items": [{"item": item} for item in ids]},
    }))
    _Driver._assert_shared_queue(window, paths)

    window._room_service.snapshot = lambda: {
        "queue": {"revision": 9, "items": [{"item": item} for item in reversed(ids)]},
    }
    try:
        _Driver._assert_shared_queue(window, paths)
    except AssertionError as exc:
        assert "revision 9" in str(exc)
    else:
        raise AssertionError("queue readback check accepted reordered content")
