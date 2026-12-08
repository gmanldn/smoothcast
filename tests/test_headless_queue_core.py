"""GTK-free queue and cast-upload services run with ``gi`` blocked (#2007 step 2).

``queue_core`` (enqueue, remove, clear, room checkpoint) and ``portal_cast_upload``
(``cast_upload`` and ``command``) take a window-shaped host plus injected ports,
so a headless owner can run them. The probe uses fakes only: no GTK, receiver,
network or real clock.
"""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

PROBE = r'''
import itertools
import json
import pathlib
import sys
import tempfile

BLOCKED = {"gi", "cast_control", "cast_ui", "cast_widgets", "find_ui", "panel_ui",
           "preferences_ui", "cast_queue", "cast_portal"}


class RejectGUI:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in BLOCKED:
            raise ImportError("GUI dependency in the headless path: " + fullname)
        return None


sys.meta_path.insert(0, RejectGUI())
sys.path.insert(0, sys.argv[1])
MEDIA_ROOT = pathlib.Path(sys.argv[2])
MEDIA_A, MEDIA_B, MEDIA_C, MEDIA_N = (str(MEDIA_ROOT / f"{name}.mkv") for name in ("a", "b", "c", "n"))
assert MEDIA_ROOT.is_absolute()

import portal_cast_upload
import portal_dispatch  # noqa: F401
import queue_core
import room_events
from portal_errors import PortalRequestError


class Host:
    """Window-shaped fake: only the attributes the services touch."""

    _closing = False
    busy = False
    external = False
    session = None
    now_playing = None
    selected_index = None

    def __init__(self):
        self.queue = []
        self.store = room_events.QueueStore(self.queue)
        self.queue_durations = {}
        self.toasts, self.rebuilds, self.selected, self.prewarms = [], 0, [], 0
        self._ids = itertools.count()
        self._portal = None

    def toast(self, message, error=False):
        self.toasts.append((message, error))

    def _rebuild_queue(self):
        self.rebuilds += 1

    def set_selection(self, path):
        self.selected.append(path)

    def _cancel_queue_prewarm(self):
        pass

    def _retire_unqueued_preview(self):
        pass

    def _prewarm_queue_media(self):
        self.prewarms += 1

    def _queue_duration_paths(self, paths):
        return tuple(p for p in dict.fromkeys(paths) if p not in self.queue_durations)

    def _console(self, message):
        pass


host = Host()
jobs, released, warmed, pins = [], [], [], []


def submit(kind, *args, expected_revision=None):
    return host.store.submit(f"c{next(host._ids)}", kind, *args,
                             expected_revision=expected_revision)


ports = queue_core.QueuePorts(
    submit=submit, pin_paths=lambda paths: pins.append(paths) or True,
    release_pins=lambda: released.append(1),
    run_async=lambda work, done=None, **kw: jobs.append((work, done, kw)),
    duration_of=lambda path: 42.0, warm_key=warmed.append)

# enqueue: items land, selection/probe happen through ports only.
queue_core.enqueue(host, ports, [MEDIA_A, MEDIA_B])
assert host.queue == [MEDIA_A, MEDIA_B] and host.selected == [MEDIA_A]
assert host.toasts[-1] == ("Added 2 media items to the queue", False) and warmed == host.queue
work, done, kw = jobs.pop()
assert kw["domain"] == "media" and kw["valid"]() is True
done(work())
assert host.queue_durations == {MEDIA_A: 42.0, MEDIA_B: 42.0}
# duplicates add nothing and release upload pins
queue_core.enqueue(host, ports, [MEDIA_A])
assert released == [1] and host.queue == [MEDIA_A, MEDIA_B] and not jobs

# remove: stale revision refused, valid removal moves selection and prewarms.
host.selected_index = 1
assert queue_core.remove(host, ports, 5) is False
assert queue_core.remove(host, ports, 0, expected_revision=-1) is False
assert host.queue == [MEDIA_A, MEDIA_B]
assert queue_core.remove(host, ports, 0) is True
assert host.queue == [MEDIA_B] and host.selected_index == 0 and host.prewarms == 1

# clear: fenced no-op on a stale revision, then a real clear.
assert queue_core.clear(host, ports, expected_revision=-1) is False
assert queue_core.clear(host, ports) is True
assert host.queue == [] and host.selected_index is None and host.toasts[-1][0] == "Queue cleared"

# checkpoint: no live room -> nothing written; live room writes and re-confirms pins.
with tempfile.TemporaryDirectory() as tmp:
    target = pathlib.Path(tmp) / "room.json"
    queue_core.save_checkpoint(host, target)
    assert not target.exists()
    host._portal = object()
    queue_core.enqueue(host, ports, [MEDIA_C])
    queue_core.save_checkpoint(host, target)
    assert json.loads(target.read_text())["items"] == [MEDIA_C]
    bad = pathlib.Path(tmp) / "no" / "dir" / "x.json"
    host._room_checkpoint_file = bad
    host._room_checkpoint_last = None
    bad.parent.parent.write_text("a file, not a directory")
    queue_core.save_checkpoint(host, target)
    assert host._room_checkpoint_error_shown
    assert host.toasts[-1] == ("Shared room recovery could not be saved", True)


# cast_upload and command through portal_dispatch, the real queue controller and a fence.
import cast_portal_queue
import portal_commands
import room_service


class ImmediateScheduler:
    def idle_add(self, callback):
        callback()
        return 1

    def source_remove(self, token):
        return False


class UploadHost(Host):
    _portal_early = False
    device_state = "PLAYING"
    tracker = None

    def __init__(self):
        super().__init__()
        self._room_service = room_service.RoomService(queue_store=self.store)
        cast_portal_queue.PortalQueueController.install(self)
        # The validated-upload lookup needs a live portal and is not under test.
        self._portal_upload_path = lambda payload: pathlib.Path(payload["path"])
        self.target = "tgt"
        self.cast = []
        self.stopped = 0
        self.clock = [7.5]
        self._portal_fence = portal_commands.CommandFence(owner=lambda: "TV")

    def _device(self):
        return "TV"

    def _portal_upload_target(self):
        return {"target_id": self.target}

    def _cast_path(self, path, start):
        self.cast.append((str(path), start, self._portal_early))
        return self.refuse

    def stop_stream(self):
        self.stopped += 1

    def _portal_handle(self, operation, payload):
        if operation == "cast_upload":
            return portal_cast_upload.cast_upload(self, payload, clock=lambda: self.clock[0])
        if operation == "command":
            return portal_cast_upload.command(self, payload)
        return self._portal_queue_action(operation, payload)


up = UploadHost()
up.refuse = None
up.external = True
up.queue[:] = [MEDIA_A, MEDIA_B, MEDIA_C]
up.store.sync(up.queue)


def call(operation, payload):
    return portal_dispatch.dispatch(up, operation, payload, scheduler=ImmediateScheduler())


message = call("cast_upload", {"upload_id": "u1", "path": MEDIA_C, "early": True, "name": "C"})
assert message == portal_cast_upload.ACCEPTED_MESSAGE
assert up.cast == [(MEDIA_C, 0, True)] and up._portal_early is False
assert up.queue == [MEDIA_C, MEDIA_A, MEDIA_B], up.queue  # fenced move to the front
assert up._portal_cast_uploads == {"u1": (MEDIA_C, 7.5)} and up.selected == [MEDIA_C]
assert call("cast_upload", {"upload_id": "u1", "path": MEDIA_C}) \
    == portal_cast_upload.DUPLICATE_MESSAGE and len(up.cast) == 1
# A new, unqueued upload is noted (display name) and not moved.
call("cast_upload", {"upload_id": "u2", "path": MEDIA_N, "name": "Nice name"})


def expect(status, operation, payload):
    try:
        call(operation, payload)
    except PortalRequestError as exc:
        assert exc.status == status, (exc.status, payload)
    else:
        raise AssertionError("accepted " + repr(payload))


expect(409, "cast_upload", {"upload_id": "u3", "path": MEDIA_N, "cast_target": "other"})
up.busy = True
expect(409, "cast_upload", {"upload_id": "u3", "path": MEDIA_N})
up.busy = False
up.refuse = "Receiver refused"
expect(409, "cast_upload", {"upload_id": "u4", "path": MEDIA_N, "early": True})
# A refused cast is not an accepted one: the dedupe entry is undone for a retry.
assert "u4" not in up._portal_accepted_uploads and "u4" not in up._portal_cast_uploads
assert up._portal_early is False
up.refuse = None
assert call("cast_upload", {"upload_id": "u4", "path": MEDIA_N}) \
    == portal_cast_upload.ACCEPTED_MESSAGE

# Queue reorder through the same dispatch path; a stale revision is refused.
item = cast_portal_queue.portal_queue_id(MEDIA_B)
revision = up._portal_observe_queue()
call("queue_move", {"id": item, "position": 0, "queue_revision": revision})
assert up.queue[0] == MEDIA_B
expect(409, "queue_move", {"id": item, "position": 1, "queue_revision": revision})

# command: a real envelope through the fence; stale fences are refused with no effect.
session_id, fence_revision, _owner = up._portal_fence.snapshot()
envelope = portal_commands.MutationEnvelope(
    client_id="c1", command_id="k1", expected_session_id=session_id,
    expected_revision=fence_revision, action="stop", payload={})
receipt = call("command", {"envelope": envelope})
assert up.stopped == 1, receipt
stale = portal_commands.MutationEnvelope(
    client_id="c1", command_id="k2", expected_session_id="old",
    expected_revision=fence_revision, action="stop", payload={})
try:
    call("command", {"envelope": stale})
except portal_commands.CommandError as exc:
    assert exc.status == 409
else:
    raise AssertionError("stale envelope accepted")
assert up.stopped == 1
for payload in ({}, {"envelope": {"action": "stop"}}):
    expect(400, "command", payload)

leaked = sorted(name for name in sys.modules if name.split(".")[0] in BLOCKED)
assert not leaked, leaked
print("OK")
'''


def test_queue_core_and_cast_upload_run_without_gi(tmp_path):
    result = subprocess.run([sys.executable, "-I", "-c", PROBE, str(SRC), str(tmp_path)],
                            capture_output=True, text=True, timeout=60, cwd=ROOT)
    assert result.returncode == 0 and result.stdout.strip() == "OK", result.stderr[-2500:]
