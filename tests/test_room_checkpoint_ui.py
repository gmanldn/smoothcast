"""GTK-free automatic queue recovery and checkpoint wiring tests."""
from __future__ import annotations

import textwrap
import json
from types import SimpleNamespace

from gui_source import main_window_methods, requires_gui_modules
import queue_core
import room_checkpoint
import room_checkpoint_ui
import room_events


def recovery_type():
    methods = main_window_methods()
    names = ("_save_room_checkpoint",)
    source = "class Recovery:\n" + "\n\n".join(
        textwrap.indent(textwrap.dedent(methods[name]), "    ") for name in names
    )
    namespace = {
        "room_checkpoint": room_checkpoint,
        "queue_core": queue_core,
        "ROOM_CHECKPOINT_FILE": None,
    }
    exec(compile(source, "<room-recovery-test>", "exec"), namespace)
    return namespace["Recovery"]


class _TestQueueController:
    """Mirrors production: the window has no ``_submit_queue``; its controller does.

    ``cast_control`` exposes the queue as ``self._queue_ctl``, so a harness that
    defines the method on the window cannot catch a caller using the wrong shape
    (#1903).
    """

    def __init__(self, window):
        self._w = window

    def _submit_queue(self, kind, *args, expected_revision=None):
        self._w._queue_commands += 1
        return self._w._queue_store.submit(
            f"test:{self._w._queue_commands}", kind, *args,
            expected_revision=expected_revision,
        )


def window(checkpoint, *, selftest=False, live_room=True):
    class TestWindow(recovery_type()):
        def __init__(self):
            self.app = SimpleNamespace(selftest=selftest)
            self._room_checkpoint_file = checkpoint
            self._portal = object() if live_room else None
            self.session = object()
            self.tracker = object()
            self._room_checkpoint_last = None
            self._room_checkpoint_error_shown = False
            self.queue = []
            self._queue_store = room_events.QueueStore(self.queue)
            self._queue_commands = 0
            self.queue_durations = {}
            self.selected_index = None
            self.rebuilds = 0
            self.toasts = []
            self.logs = []
            ctl = room_checkpoint_ui.RoomCheckpointController(self)
            self._queue_ctl = _TestQueueController(self)
            self._offer_room_recovery = ctl.offer_recovery
            self._recover_room_checkpoint = ctl.recover
            self._discard_room_checkpoint = ctl.discard

        def _rebuild_queue(self):
            self.rebuilds += 1

        def toast(self, message, error=False):
            self.toasts.append((message, error))

        def _console(self, message):
            self.logs.append(message)

    return TestWindow()


@requires_gui_modules("cast_queue.py")
def test_startup_restores_paths_automatically_without_prompt_or_playback(tmp_path):
    files = []
    for index in range(10):
        media = tmp_path / f"{index}.mkv"
        media.write_bytes(b"film")
        files.append(str(media))
    checkpoint = tmp_path / "room.json"
    room_checkpoint.write_checkpoint(checkpoint, files)
    host = window(checkpoint)
    queue_list = host.queue

    owned_session, tracker = host.session, host.tracker
    host._offer_room_recovery()

    assert host.queue == files
    assert host.queue is queue_list
    assert host._queue_store.log[-1].kind == "replaced"
    assert host.selected_index is None
    assert host.queue_durations == {}
    assert host.rebuilds == 1
    assert host.toasts == [("Recovered 10 queued item(s)", False)]
    assert host.session is owned_session and host.tracker is tracker


@requires_gui_modules("cast_queue.py")
def test_startup_recovers_available_items_and_reports_missing_ones(tmp_path):
    present = tmp_path / "present.mkv"
    present.write_bytes(b"film")
    missing = tmp_path / "missing.mkv"
    checkpoint = tmp_path / "room.json"
    room_checkpoint.write_checkpoint(checkpoint, [str(present), str(missing)])
    host = window(checkpoint)

    host._offer_room_recovery()

    assert host.queue == [str(present)]
    assert host.rebuilds == 1
    assert host.toasts == [("Recovered 1 item(s); skipped 1 unavailable item(s)", False)]


@requires_gui_modules("cast_queue.py")
def test_damaged_checkpoint_is_kept_for_inspection_without_a_prompt(tmp_path):
    checkpoint = tmp_path / "room.json"
    checkpoint.write_text("{bad json", encoding="utf-8")
    host = window(checkpoint)

    host._offer_room_recovery()

    assert checkpoint.exists()
    assert host.queue == []
    assert host.rebuilds == 0
    assert host.toasts == []
    assert "kept for inspection" in host.logs[0].lower()


@requires_gui_modules("cast_queue.py")
def test_guest_and_queue_auth_state_are_not_checkpointed(tmp_path):
    checkpoint = tmp_path / "room.json"
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"film")
    host = window(checkpoint)
    host.queue = [str(media)]

    host._save_room_checkpoint()
    host._save_room_checkpoint()

    assert host._room_checkpoint_last == (str(media),)
    assert host.logs == []
    assert host.toasts == []
    assert host.rebuilds == 0
    stored = json.loads(checkpoint.read_text(encoding="utf-8"))
    assert set(stored) == {"schema_version", "items"}


@requires_gui_modules("cast_queue.py")
def test_selftest_mode_never_reads_or_writes_room_state(tmp_path):
    checkpoint = tmp_path / "room.json"
    saved = tmp_path / "film.mkv"
    saved.write_bytes(b"film")
    room_checkpoint.write_checkpoint(checkpoint, [str(saved)])
    host = window(checkpoint, selftest=True)
    host._offer_room_recovery()
    assert host.queue == []
    host.queue = [str(saved)]
    host._save_room_checkpoint()
    assert host.rebuilds == 0
    assert room_checkpoint.load_checkpoint(checkpoint).items == (str(saved),)


@requires_gui_modules("cast_queue.py")
def test_empty_or_local_only_queue_does_not_create_a_room_checkpoint(tmp_path):
    checkpoint = tmp_path / "room.json"
    host = window(checkpoint, live_room=False)
    host.queue = [str(tmp_path / "film.mkv")]
    host._save_room_checkpoint()
    assert not checkpoint.exists()

    host.queue.clear()
    host._portal = object()
    host._save_room_checkpoint()
    assert not checkpoint.exists()


@requires_gui_modules("cast_queue.py")
def test_name_only_change_is_saved_and_restored_before_queue_rebuild(tmp_path):
    checkpoint = tmp_path / "room.json"
    media = tmp_path / "opaque.mp4"
    media.write_bytes(b"film")
    host = window(checkpoint)
    host.queue = [str(media)]
    host._save_room_checkpoint()
    host._portal_queue_display_names = {str(media): "Original movie.mp4"}
    host._save_room_checkpoint()
    assert room_checkpoint.load_checkpoint(checkpoint).display_names == (
        (str(media), "Original movie.mp4"),
    )
    restored = window(checkpoint)
    def rebuild():
        assert restored._portal_queue_display_names == {str(media): "Original movie.mp4"}
        restored.rebuilds += 1
    restored._rebuild_queue = rebuild
    restored._recover_room_checkpoint()
    assert restored.rebuilds == 1


@requires_gui_modules("cast_queue.py")
def test_discard_clears_saved_room(tmp_path):
    checkpoint = tmp_path / "room.json"
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"film")
    room_checkpoint.write_checkpoint(checkpoint, [str(media)])
    host = window(checkpoint)

    host._discard_room_checkpoint()

    assert room_checkpoint.load_checkpoint(checkpoint).items == ()


@requires_gui_modules("cast_queue.py")
def test_injected_checkpoint_path_never_needs_gtk(tmp_path, monkeypatch):
    """All controller operations must use the injected path before a GUI import."""
    import pytest

    def unexpected_default():
        pytest.fail("injected recovery path consulted GUI-only default")

    monkeypatch.setattr(room_checkpoint_ui, "_default_checkpoint", unexpected_default)
    checkpoint = tmp_path / "injected-room.json"
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"film")
    room_checkpoint.write_checkpoint(checkpoint, [str(media)])
    host = window(checkpoint)
    host._offer_room_recovery()
    assert host.queue == [str(media)]
    host._discard_room_checkpoint()
    assert room_checkpoint.load_checkpoint(checkpoint).items == ()


@requires_gui_modules("cast_queue.py")
def test_recovery_survives_a_window_without_a_queue_controller(tmp_path):
    """#1903: recovery must not require a window-level _submit_queue."""
    checkpoint = tmp_path / "room.json"
    item = tmp_path / "film.mkv"
    item.write_bytes(b"media")
    room_checkpoint.write_checkpoint(checkpoint, [str(item)])

    controlled = window(checkpoint)
    assert not hasattr(controlled, "_submit_queue")   # production shape
    controlled._recover_room_checkpoint()
    assert tuple(controlled.queue) == (str(item),)

    fallback = window(checkpoint)
    fallback._queue_ctl = None                        # no controller installed
    fallback._recover_room_checkpoint()
    assert tuple(fallback.queue) == (str(item),)


@requires_gui_modules("cast_queue.py")
def test_recovery_follows_the_room_journal_and_discard_never_drops_its_mark(tmp_path):
    """#10315: the saved copy can be older than the journal beside it."""
    import room_journal
    import room_store

    checkpoint = tmp_path / "room.json"
    films = [tmp_path / "saved.mkv", tmp_path / "later.mkv"]
    journal = room_journal.RoomJournal(tmp_path / room_journal.JOURNAL_NAME)
    for seq, film in enumerate(films, 1):
        film.write_bytes(b"film")
        assert journal.append(room_store.Event(seq, room_store.ADD, str(film), film.stem, -1), f"k{seq}")
    room_checkpoint.write_checkpoint(checkpoint, [str(films[0])], journaled=True)

    host = window(checkpoint)
    host._offer_room_recovery()
    assert host.queue == [str(film) for film in films]
    host._discard_room_checkpoint()
    assert room_checkpoint.load_checkpoint(checkpoint).journaled and host.toasts[-1][1]

    journal.path.write_bytes(b"not a journal")
    doubtful = window(checkpoint)
    doubtful._offer_room_recovery()
    doubtful._recover_room_checkpoint()
    assert doubtful.queue == [] and doubtful.toasts[-1][1]
