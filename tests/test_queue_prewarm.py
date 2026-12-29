"""Queue prewarming reads metadata in workers and never owns a receiver."""
from __future__ import annotations

import ast
import pathlib
import threading
from types import SimpleNamespace
from unittest import mock

import media_probe_runner
import playback_state
import queue_metadata
import queue_successor
import settings


def load_mixin(async_jobs, ffprobe):
    source = pathlib.Path(__file__).parents[1] / "src" / "queue_prewarm_ui.py"
    tree = ast.parse(source.read_text())
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef))
    namespace = {
        "pathlib": pathlib,
        "threading": threading,
        "media_probe_runner": media_probe_runner,
        "playback_state": playback_state,
        "queue_metadata": queue_metadata,
        "queue_successor": queue_successor,
        "settings": settings,
        "streamer": SimpleNamespace(ffprobe=ffprobe),
        "Async": SimpleNamespace(run=async_jobs),
    }
    module = ast.Module(body=[cls], type_ignores=[])
    exec(compile(module, str(source), "exec"), namespace)
    namespace[cls.name].w = property(lambda self: self)
    return namespace[cls.name]


def _portal_move(window, paths, direction):
    """A browser queue_move through the real portal queue handler bound on this window double."""
    import cast_portal_queue
    ids = [cast_portal_queue.portal_queue_id(path) for path in paths]
    return window._portal_queue_action("queue_move", {
        "ids": ids, "direction": direction, "queue_revision": window._portal_observe_queue()}) is not None


class Window:
    def __init__(self):
        self.queue = []
        self.now_playing = None
        self._local_video_path = None
        self.cfg = {"autonext": True, "loop": False, "loop_all": False}
        self._media_cache = {}
        self.queue_durations = {}
        self._closing = False
        self._rebuild_queue = mock.Mock()
        self._console = mock.Mock()


def test_next_item_is_prepared_without_receiver_work_and_published_on_main_thread(tmp_path):
    path = tmp_path / "next.mkv"
    path.write_bytes(b"video")
    jobs = []
    media = SimpleNamespace(duration=93.0)
    ffprobe = mock.Mock(return_value=media)
    mixin = load_mixin(
        lambda work, done=None, failed=None, **options:
            jobs.append((work, done, failed, options)), ffprobe,
    )
    window = Window()
    window.__class__ = type("Window", (mixin, Window), {})
    window.queue = ["current.mkv", str(path)]
    window.now_playing = "current.mkv"

    window._prewarm_queue_media()
    work, done, _, options = jobs.pop()
    assert options["domain"] == "media"
    assert options["valid"]()
    results = work()
    assert ffprobe.call_args.args[0] == path
    assert "cancel" in ffprobe.call_args.kwargs
    assert window._media_cache == {}
    done(results)
    assert window._media_cache[str(path)][1] is media
    assert window.queue_durations[str(path)] == 93.0
    window._rebuild_queue.assert_called_once_with()


def test_cancellation_invalidates_worker_and_cancellable_probe(tmp_path):
    path = tmp_path / "next.mkv"
    path.write_bytes(b"video")
    jobs = []
    ffprobe = mock.Mock(return_value=SimpleNamespace(duration=10.0))
    mixin = load_mixin(
        lambda work, done=None, failed=None, **options:
            jobs.append((work, done, failed, options)), ffprobe,
    )
    window = Window()
    window.__class__ = type("Window", (mixin, Window), {})
    window.queue = ["current.mkv", str(path)]
    window.now_playing = "current.mkv"
    window._prewarm_queue_media()
    _, _, _, options = jobs[0]
    cancel = window._queue_prewarm_cancel
    window._cancel_queue_prewarm()
    assert cancel.is_set()
    assert not options["valid"]()
    assert not ffprobe.called


def test_replaced_queue_item_ignores_stale_completion_and_prewarms_replacement(tmp_path):
    old_path = tmp_path / "old.mkv"
    new_path = tmp_path / "new.mkv"
    old_path.write_bytes(b"old media")
    new_path.write_bytes(b"new media")
    jobs = []

    def ffprobe(path, *, cancel):
        return SimpleNamespace(duration=20.0 if pathlib.Path(path) == old_path else 35.0)

    mixin = load_mixin(
        lambda work, done=None, failed=None, **options:
            jobs.append((work, done, failed, options)), ffprobe,
    )
    window = Window()
    window.__class__ = type("Window", (mixin, Window), {})
    window.queue = ["current.mkv", str(old_path)]
    window.now_playing = "current.mkv"

    window._prewarm_queue_media()
    old_work, old_done, _, old_options = jobs.pop(0)
    old_cancel = window._queue_prewarm_cancel
    old_results = old_work()

    # Replace B with C at the same queue position through the normal prewarm entry point.
    window.queue[1] = str(new_path)
    window._prewarm_queue_media()
    new_work, new_done, _, _new_options = jobs.pop(0)
    new_cancel = window._queue_prewarm_cancel
    assert old_cancel.is_set() and not old_options["valid"]()

    old_done(old_results)
    assert window._media_cache == {}
    assert window.queue_durations == {}
    window._rebuild_queue.assert_not_called()
    assert window._queue_prewarm_cancel is new_cancel and not new_cancel.is_set()

    new_results = new_work()
    new_done(new_results)
    assert list(window._media_cache) == [str(new_path)]
    assert str(old_path) not in window._media_cache
    assert window.queue_durations == {str(new_path): 35.0}
    window._rebuild_queue.assert_called_once_with()


def test_reordering_next_item_cancels_old_prewarm_and_warms_actual_successor(tmp_path):
    old_path = tmp_path / "b.mkv"
    next_path = tmp_path / "c.mkv"
    old_path.write_bytes(b"B")
    next_path.write_bytes(b"C")
    jobs = []
    probes = []

    def ffprobe(path, *, cancel):
        probes.append(pathlib.Path(path))
        return SimpleNamespace(duration=12.0)

    mixin = load_mixin(
        lambda work, done=None, failed=None, **options:
            jobs.append((work, done, failed, options)), ffprobe,
    )
    window = Window()
    import cast_portal_queue
    window.__class__ = type("Window", (mixin, cast_portal_queue.PortalQueueMixin, Window), {})
    window._portal = SimpleNamespace(server=SimpleNamespace(uploads=SimpleNamespace(root=tmp_path)))
    window._room_service = None
    window.queue = ["a-playing.mkv", str(old_path), str(next_path)]
    window.now_playing = "a-playing.mkv"
    window.busy = False
    window.selected_index = 1
    window._room_move = lambda: _portal_move(window, [str(next_path)], "earlier")
    window._cast_path = mock.Mock()
    window._advance_queue = mock.Mock()

    window._prewarm_queue_media()
    old_work, _old_done, _, old_options = jobs.pop(0)
    old_cancel = window._queue_prewarm_cancel

    # Ordinary queue move: move C ahead of B while B's metadata worker is pending.
    assert window._room_move()
    assert window.queue == ["a-playing.mkv", str(next_path), str(old_path)]
    assert old_cancel.is_set() and not old_options["valid"]()
    new_work, new_done, _, new_options = jobs.pop(0)
    assert new_options["valid"]()

    result = new_work()
    assert probes == [next_path]
    new_done(result)
    assert list(window._media_cache) == [str(next_path)]
    assert str(old_path) not in window._media_cache
    assert window._next_queue_item() == str(next_path)
    window._cast_path.assert_not_called()
    window._advance_queue.assert_not_called()

def test_empty_queue_cancels_pending_prewarm(tmp_path):
    path = tmp_path / "next.mkv"
    path.write_bytes(b"video")
    jobs = []
    mixin = load_mixin(
        lambda work, done=None, failed=None, **options:
            jobs.append((work, done, failed, options)), mock.Mock(),
    )
    window = Window()
    window.__class__ = type("Window", (mixin, Window), {})
    window.queue = ["current.mkv", str(path)]
    window.now_playing = "current.mkv"

    window._prewarm_queue_media()
    pending_cancel = window._queue_prewarm_cancel
    window.queue[:] = ["current.mkv"]
    window._prewarm_queue_media()

    assert pending_cancel.is_set()
    assert window._queue_prewarm_cancel is None
    assert len(jobs) == 1
    assert not jobs[0][3]["valid"]()


def test_auto_next_off_and_repeat_current_do_not_prewarm(tmp_path):
    path = tmp_path / "next.mkv"
    path.write_bytes(b"video")
    jobs = []
    mixin = load_mixin(
        lambda work, done=None, failed=None, **options:
            jobs.append((work, done, failed, options)), mock.Mock(),
    )
    window = Window()
    window.__class__ = type("Window", (mixin, Window), {})
    window.queue = ["current.mkv", str(path)]
    window.now_playing = "current.mkv"
    window.cfg["autonext"] = False
    window._prewarm_queue_media()
    assert jobs == []

    window.cfg.update(autonext=True, loop=True)
    window._prewarm_queue_media()
    assert jobs == []


def test_removed_playing_item_prewarms_its_remembered_successor(tmp_path):
    current = str(tmp_path / "current.mkv")
    first, successor = tmp_path / "first.mkv", tmp_path / "next.mkv"
    first.write_bytes(b"first")
    successor.write_bytes(b"next")
    jobs = []
    media = SimpleNamespace(duration=45.0)
    ffprobe = mock.Mock(return_value=media)
    mixin = load_mixin(
        lambda work, done=None, failed=None, **options:
            jobs.append((work, done, failed, options)), ffprobe,
    )
    window = Window()
    window.__class__ = type("Window", (mixin, Window), {})
    memory = queue_successor.SuccessorMemory()
    memory.note([str(first), current, str(successor)], [str(first), str(successor)])
    window._room_service = SimpleNamespace(successors=memory)
    window.queue = [str(first), str(successor)]
    window.now_playing = current

    window._prewarm_queue_media()
    assert len(jobs) == 1
    work, done, _, options = jobs.pop()
    assert options["valid"]()
    done(work())
    assert ffprobe.call_args.args[0] == successor
    assert list(window._media_cache) == [str(successor)]
    assert window.queue_durations == {str(successor): 45.0}
