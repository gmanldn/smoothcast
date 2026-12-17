"""Cast and queue requests resolve through the pnode cache before a peer (#1244, #414)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import cache_first
import fingerprint
import house_fetch
from cast_portal_queue import PortalQueueMixin
from portal_errors import PortalRequestError


def cached_file(directory: Path, content: bytes = b"film bytes", suffix: str = ".mkv"):
    source = directory / "src.bin"
    source.write_bytes(content)
    key = fingerprint.quick_hash(source)
    target = house_fetch.cache_path(directory / "house", key, suffix)
    target.parent.mkdir(exist_ok=True)
    target.write_bytes(content)
    return key, target


class Host(PortalQueueMixin):
    def __init__(self, cache_dir, *, peer=True):
        self.queue, self.queue_durations, self.busy = [], {}, False
        self.now_playing = None
        self.cast = []
        self.fetch_calls = []
        self._portal = SimpleNamespace(server=SimpleNamespace(session_key_active=lambda key: True))
        self._mesh_library = SimpleNamespace(
            cache_dir=cache_dir,
            remote_source=(lambda key: {"title": "Film", "name": "Peer"}) if peer else (lambda key: None),
            fetch_remote=lambda *a, **k: self.fetch_calls.append(a) or "/x")

    def _portal_run_async(self, work, done, failed):
        self.async_work = work

    def _enqueue(self, paths):
        self.queue.extend(paths)

    def _cast_path(self, path, position):
        self.cast.append(str(path))

    def toast(self, *args, **kwargs):
        pass


def test_cache_hit_queues_without_contacting_any_peer(tmp_path):
    key, target = cached_file(tmp_path)
    host = Host(tmp_path / "house", peer=False)          # peer asleep: no remote source at all
    message = host._portal_queue_action("queue_add_key", {"key": key})
    assert message == "Added to the queue from pnode cache."
    assert host.queue == [str(target)] and not host.fetch_calls
    assert not hasattr(host, "async_work")               # no copy was scheduled


def test_play_key_from_cache_starts_cast_and_reports_source(tmp_path):
    key, target = cached_file(tmp_path)
    host = Host(tmp_path / "house", peer=False)
    message = host._portal_queue_action("play_key", {"key": key})
    assert "from pnode cache" in message and host.cast == [str(target)]


def test_miss_with_peer_falls_through_to_remote_copy(tmp_path):
    (tmp_path / "house").mkdir()
    host = Host(tmp_path / "house")
    message = host._portal_queue_action("queue_add_key", {"key": "qh:" + "c" * 32})
    assert message.startswith("Copying") and hasattr(host, "async_work") and not host.queue


def test_miss_without_any_copy_is_honestly_unavailable(tmp_path):
    (tmp_path / "house").mkdir()
    host = Host(tmp_path / "house", peer=False)
    with pytest.raises(PortalRequestError) as caught:
        host._portal_queue_action("queue_add_key", {"key": "qh:" + "c" * 32})
    assert caught.value.status == 404
    with pytest.raises(PortalRequestError) as caught:
        host._portal_queue_action("play_key", {"key": "qh:" + "c" * 32})
    assert caught.value.status == 404 and not host.cast  # same honest answer as queue_add_key (#7893)


def test_corrupt_stale_cache_copy_is_removed_and_resolution_falls_through(tmp_path):
    key, target = cached_file(tmp_path)
    target.write_bytes(b"truncated")                     # same name, different bytes
    host = Host(tmp_path / "house")
    message = host._portal_queue_action("queue_add_key", {"key": key})
    assert message.startswith("Copying") and not target.exists() and not host.queue


def test_evicted_copy_is_not_resolved(tmp_path):
    key, target = cached_file(tmp_path)
    house_fetch.evict(tmp_path / "house", 0)
    assert cache_first.cached_copy(SimpleNamespace(cache_dir=tmp_path / "house"), key) is None


def test_queued_cache_files_survive_eviction(tmp_path):
    key, target = cached_file(tmp_path)
    house_fetch.evict(tmp_path / "house", 0, keep={str(target)})
    assert target.exists()


@pytest.mark.parametrize("bad", [None, 5, "../../etc/passwd", "qh:" + "G" * 32, "qh:/x"])
def test_invalid_keys_never_touch_the_filesystem(tmp_path, bad):
    assert cache_first.cached_copy(SimpleNamespace(cache_dir=tmp_path), bad) is None
    assert cache_first.cached_copy(None, "qh:" + "a" * 32) is None


def test_partial_copies_are_never_served(tmp_path):
    key = "qh:" + "d" * 32
    (tmp_path / "house").mkdir()
    (tmp_path / "house" / ("d" * 32 + ".mkv.part")).write_bytes(b"half")
    assert cache_first.cached_copy(SimpleNamespace(cache_dir=tmp_path / "house"), key) is None


@pytest.mark.parametrize("operation", ["play_key", "queue_play"])
@pytest.mark.parametrize("cast_target,detail", [(None, "Confirm Play to Device"),
                                                ("b" * 64, "playback device changed")])
def test_authenticated_device_play_is_verified_before_any_cast_or_queue_effect(
        tmp_path, operation, cast_target, detail):
    key, target = cached_file(tmp_path)
    host = Host(tmp_path / "house", peer=False)
    host._portal_upload_target = lambda: {"target_id": "a" * 64}
    if operation == "queue_play":
        host.queue = [str(target)]
    payload = {"_portal_auth_key": "session", "key": key, "id": "unused"}
    if cast_target is not None:
        payload["cast_target"] = cast_target
    queue_before = list(host.queue)
    host._portal_queue_index = lambda item_id: 0
    with pytest.raises(PortalRequestError) as caught:
        host._portal_queue_action(operation, payload)
    assert caught.value.status == 409 and detail in str(caught.value)
    assert host.cast == [] and host.queue == queue_before
