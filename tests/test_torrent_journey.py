"""Offline torrent journey: pasted magnet to verified queue delivery (#9126, parent #9122).

The real LinkJobs drives the real CommandProvider. Only aria2c and ffprobe are
faked: no network, processes or receivers. Torrents are synthetic; public-domain
titles are used as ordinary file names. The single-file happy path and worker
failures are in test_ring1_mock_torrent.py; this covers the rest of the journey.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import threading
import time
from types import SimpleNamespace

import pytest

import headless_links
import link_acquisition as acquisition
import link_worker_stand_in
import magnet_cache
import magnet_sources
import stremio_addons
import tracker_book

OWNER = "k" * 64
BUNNY = "Big Buck Bunny.mp4"


def _bencode(value):
    if isinstance(value, int):
        return b"i" + str(value).encode() + b"e"
    if isinstance(value, bytes):
        return str(len(value)).encode() + b":" + value
    if isinstance(value, list):
        return b"l" + b"".join(map(_bencode, value)) + b"e"
    return b"d" + b"".join(_bencode(k) + _bencode(v) for k, v in sorted(value.items())) + b"e"


def _torrent(name, files=None, *, size=None):
    """(metadata, magnet, info) for one file, or ``files`` as (path parts, bytes[, extra])."""
    info = {b"name": name.encode()}
    if files is None:
        total = info[b"length"] = len(_content(name)) if size is None else size
    else:
        info[b"files"] = [{b"length": len(data), b"path": [p if isinstance(p, bytes) else p.encode()
                           for p in parts], **(extra[0] if extra else {})}
                          for parts, data, *extra in files]
        total = sum(len(item[1]) for item in files)
    # Large torrents use large pieces: the hash list must stay under the metadata cap.
    piece = 1024 * 1024 if total < 1 << 36 else 16 * 1024 * 1024
    info[b"piece length"], info[b"pieces"] = piece, b"x" * (20 * ((total + piece - 1) // piece))
    raw = _bencode(info)
    magnet = "magnet:?xt=urn:btih:" + hashlib.sha1(raw).hexdigest()
    return b"d4:info" + raw + b"e", magnet, raw


def _content(name):
    return b"synthetic media: " + name.encode()


class Swarm:
    """Fake aria2c: answers metadata requests and writes only the selected file."""

    def __init__(self):
        self.torrents = {}
        self.commands = []
        self.needed = []
        self.selected = []
        self.hold = threading.Event()      # set to stall the payload download
        self.stalled = threading.Event()

    def add(self, name, files=None, **kw):
        raw, magnet, info = _torrent(name, files, **kw)
        self.torrents[magnet] = (raw, info, name, files)
        return magnet

    def run(self, tool, args, directory, cancelled, progress, deadline, watch=None, needed=0,
            retune=None, started=None, peers=None):
        self.needed.append(needed)
        if "--bt-metadata-only=true" in args:
            self.commands.append("metadata")
            raw = self.torrents[args[-1]][0]
            (directory / (args[-1].rsplit(":", 1)[1] + ".torrent")).write_bytes(raw)
            return
        self.commands.append("payload")
        clean = Path(args[-1]).read_bytes()
        _raw, _info, name, files = next(t for t in self.torrents.values() if clean == b"d4:info" + t[1] + b"e")
        index = int(next(a for a in args if a.startswith("--select-file=")).split("=")[1])
        self.selected.append(index)
        if files is None:
            relative, data = Path(name), _content(name)
        else:
            parts, data = files[index - 1][:2]
            relative = Path(name, *parts)
        target = Path(next(a for a in args if a.startswith("--dir="))[len("--dir="):]) / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data[:4])
        progress(4, len(data))
        self.stalled.set()
        end = time.monotonic() + 30
        while self.hold.is_set():
            if cancelled():
                raise acquisition.LinkError(409, "cancelled")
            assert time.monotonic() < end, "stalled download was never released"
            time.sleep(0.01)
        target.write_bytes(data)
        progress(len(data), len(data))
ADDON = "https://streams.example.org/manifest.json"


@pytest.fixture
def room(monkeypatch, tmp_path):
    swarm = Swarm()
    policy = magnet_sources.Policy(tmp_path / "policy.json")
    policy.save({**magnet_sources.DEFAULT_POLICY, "trackers": []})
    book = tracker_book.Book(tmp_path / "trackers.json")
    addons = stremio_addons.Registry(tmp_path / "addons.json")
    addons.install(ADDON, stremio_addons.parse_manifest(json.dumps(
        {"id": "org.example.streams", "name": "Fixture Streams", "resources": ["stream"],
                   "types": ["movie", "series"], "idPrefixes": ["tt"]}).encode()))
    monkeypatch.setattr(stremio_addons, "Registry", lambda: addons)
    monkeypatch.setattr(magnet_sources, "Policy", lambda: policy)
    monkeypatch.setattr(tracker_book, "Book", lambda: book)
    monkeypatch.setattr(acquisition, "_MAGNET_CACHE", magnet_cache.Cache())

    provider = acquisition.CommandProvider(("magnet",))
    provider.launcher, provider.probe = "/fixture/sandbox", "/fixture/ffprobe"
    provider.tools["magnet"] = "/fixture/aria2c"
    monkeypatch.setattr(provider, "_isolation_verified", lambda kind: True)
    link_worker_stand_in.install(monkeypatch, provider, swarm.run)
    monkeypatch.setattr(acquisition.media_probe_runner, "_ffprobe_cancellable",
                        lambda *args, **kw: SimpleNamespace(returncode=0, stdout='{"streams": [{"codec_type": "video"}]}'))
    spawned = []  # a failure raised on the job thread would only fail the job

    def popen(*args, **kw):
        spawned.append(args)
        raise OSError("the offline journey started a process")

    monkeypatch.setattr(acquisition.subprocess, "Popen", popen)

    opened, delivered = [], []

    def open_jobs(root=tmp_path / "jobs", deliver=None):
        jobs = acquisition.LinkJobs(root, provider, deliver or (lambda owner, path: delivered.append(path)),
                                    lambda owner: True)
        opened.append(jobs)
        return jobs

    yield SimpleNamespace(swarm=swarm, provider=provider, open=open_jobs, delivered=delivered,
                          root=tmp_path / "jobs", tmp=tmp_path)
    swarm.hold.clear()
    for jobs in opened:
        _close(jobs)
    assert not spawned


def _wait(predicate, seconds=30):
    end = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < end, "acquisition did not reach the expected state"
        time.sleep(0.01)


def _close(jobs):
    worker = jobs._worker  # it holds the journal lock until it exits
    jobs.close()
    if worker is not None:
        worker.join(30)
        assert not worker.is_alive()


def _row(jobs, ident):
    return next(row for row in jobs.snapshot(OWNER) if row["id"] == ident)


def _finish(jobs, ident):
    _wait(lambda: _row(jobs, ident)["stage"] in acquisition.TERMINAL)
    return _row(jobs, ident)


def _journal(root):
    return json.loads((root / "acquisition-journal.json").read_text())["jobs"]


@pytest.mark.parametrize("name, files, selected, expected", [
    (BUNNY, None, 1, BUNNY),
    ("Sintel", [(["Sintel.en.srt"], b"subtitle"), (["Sintel.mp4"], b"the film itself, largest"),
                (["poster.jpg"], b"p" * 200)], 2, "Sintel.mp4"),
    ("Blender Open Movies", [(["trailers", "Tears of Steel teaser.mp4"], b"teaser"),
                             (["films", "Elephants Dream (2006).mkv"], b"the whole feature")],
     2, "Elephants Dream (2006).mkv"),
])
def test_pasted_magnet_delivers_one_well_formed_queue_entry(room, name, files, selected, expected):
    """Single and multi-file torrents queue the chosen media under its own name."""
    magnet = room.swarm.add(name, files)
    dispatched = []
    server = SimpleNamespace(link_jobs=None, link_readiness_provider=None, stopping=threading.Event(),
                             dispatch=lambda action, payload: dispatched.append((action, payload)),
                             session_key_active=lambda key: key == OWNER)
    links = headless_links.DaemonLinks(server, room.tmp, {"portal_link_magnet": True},
                                       provider_factory=lambda kinds: room.provider,
                                      spawn=lambda name, work: None)  # no search qualification
    links.attach()
    jobs = server.link_jobs
    try:
        pasted = "  " + magnet + "&dn=ignored&tr=http%3A%2F%2F127.0.0.1%2F  "
        ident = jobs.submit(OWNER, pasted, "paste-1")
        row = _finish(jobs, ident)
        assert row["stage"] == "ready" and row["title"] == expected
        assert jobs.submit(OWNER, pasted, "paste-1") == ident  # a lost response adds nothing
    finally:
        _close(jobs)
        links.close()
    assert room.swarm.commands == ["metadata", "payload"] and room.swarm.selected == [selected]
    [(action, entry)] = dispatched
    path = Path(entry["path"])
    assert action == "queue_add" and entry["name"] == expected == path.name
    assert entry["_portal_source"] == "link" and entry["_portal_auth_key"] == OWNER
    assert path.is_absolute() and path.resolve().is_relative_to((jobs.root / ident).resolve())
    size = path.stat().st_size
    assert row["received"] == row["total"] == size
    [receipt] = _journal(jobs.root)
    assert receipt["kind"] == "magnet" and magnet.endswith(receipt["identity"])
    assert receipt["stage"] == "ready" and receipt["size"] == size
    assert receipt["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert expected not in json.dumps(receipt)


def _refused(room, jobs, ident):
    row = _finish(jobs, ident)
    assert row["stage"] == "failed" and row["can_retry"]
    assert room.swarm.commands == ["metadata"], "payload download must never start"
    assert not room.delivered and not (room.root / ident).exists()
    assert _journal(room.root)[-1]["stage"] == "failed"
    return row


@pytest.mark.parametrize("hostile", [
    (["..", "escape.mp4"], b"media"), (["/etc", "passwd.mp4"], b"media"), (["CON.mp4"], b"media"),
    (["bidi\u202e4pm.mp4"], b"media"), (["sintel.MP4"], b"media"),
    (["link.mp4"], b"media", {b"attr": b"l"}), ([b"bad\xff.mp4"], b"media"),
], ids=["traversal", "absolute", "device", "bidi", "case-duplicate", "symlink", "not-utf8"])
def test_hostile_file_name_in_a_multi_file_torrent_downloads_nothing(room, hostile):
    magnet = room.swarm.add("Sintel", [(["Sintel.mp4"], b"the film itself"), hostile])
    jobs = room.open()
    row = _refused(room, jobs, jobs.submit(OWNER, magnet, "hostile"))
    assert str(room.tmp) not in row["error"] and "passwd" not in row["error"]


@pytest.mark.parametrize("name", ["../escape.mp4", "CON.mp4", "bidi\u202e4pm.mp4"],
                         ids=["traversal", "device", "bidi"])
def test_hostile_name_on_a_single_file_torrent_downloads_nothing(room, name):
    magnet = room.swarm.add(name)
    jobs = room.open()
    row = _refused(room, jobs, jobs.submit(OWNER, magnet, "hostile"))
    assert str(room.tmp) not in row["error"] and "escape" not in row["error"]


@pytest.mark.parametrize("name, files, kwargs, reason", [
    (BUNNY, None, {"size": acquisition.MAX_BYTES + 1}, "larger than SmoothCast can handle"),
    ("Sintel", [([f"{n}.mp4"], b"x") for n in range(acquisition.MAX_FILES + 1)], {}, "metadata is invalid"),
    ("Sintel", [(["readme.txt"], b"text"), (["setup.exe"], b"binary")], {}, "no supported audio or video"),
], ids=["over-size", "over-file-count", "no-media"])
def test_over_limit_or_unplayable_torrent_is_refused_from_metadata(room, name, files, kwargs, reason):
    magnet = room.swarm.add(name, files, **kwargs)
    jobs = room.open()
    assert reason in _refused(room, jobs, jobs.submit(OWNER, magnet, "limit"))["error"]


def test_a_torrent_far_over_the_old_limit_is_downloaded_and_asks_for_its_own_space(room):
    size = 40 * 1024**3
    magnet = room.swarm.add(BUNNY, size=size)
    jobs = room.open()
    row = _finish(jobs, jobs.submit(OWNER, magnet, "large"))
    # The fake worker writes a tiny file, so only the final size check stops it.
    assert "size does not match" in row["error"]
    assert room.swarm.commands == ["metadata", "payload"] and room.swarm.needed == [0, size]


def test_speculative_prefetch_over_its_byte_cap_downloads_no_payload(room):
    magnet = room.swarm.add(BUNNY)
    jobs = room.open()
    row = _finish(jobs, jobs.submit_speculative(OWNER, magnet, len(_content(BUNNY)) - 1))
    assert row["stage"] == "failed" and "allowance" in row["error"]
    assert room.swarm.commands == ["metadata"] and not room.delivered


def test_cancel_mid_download_queues_nothing_and_retry_completes_once(room):
    magnet = room.swarm.add(BUNNY)
    room.swarm.hold.set()
    jobs = room.open()
    ident = jobs.submit(OWNER, magnet, "first")
    assert room.swarm.stalled.wait(30)
    assert _row(jobs, ident)["received"] == 4
    jobs.cancel(OWNER, ident)
    assert _finish(jobs, ident)["stage"] == "cancelled"
    _wait(lambda: not (room.root / ident).exists())
    assert not room.delivered
    room.swarm.hold.clear()
    again = jobs.retry(OWNER, ident)
    assert _finish(jobs, again)["stage"] == "ready"
    assert [path.name for path in room.delivered] == [BUNNY]


def test_room_restart_mid_download_waits_for_an_explicit_retry(room):
    magnet = room.swarm.add(BUNNY)
    room.swarm.hold.set()
    first = room.open()
    ident = first.submit(OWNER, magnet, "first")
    assert room.swarm.stalled.wait(30)
    _close(first)
    room.swarm.hold.clear()

    jobs = room.open()
    row = _row(jobs, ident)
    assert row["stage"] == "cancelled" and row["interrupted"] and row["can_retry"]
    assert room.swarm.commands == ["metadata", "payload"] and not room.delivered
    again = jobs.retry(OWNER, ident)
    assert _finish(jobs, again)["stage"] == "ready"
    assert [path.read_bytes() for path in room.delivered] == [_content(BUNNY)]


def test_crash_mid_download_never_resumes_or_queues_partial_bytes(room):
    magnet = room.swarm.add(BUNNY)
    room.swarm.hold.set()
    live = room.open()
    ident = live.submit(OWNER, magnet, "first")
    assert room.swarm.stalled.wait(30)
    crashed = room.tmp / "crashed"  # exactly what a killed process leaves on disk
    shutil.copytree(room.root, crashed, ignore=shutil.ignore_patterns(".acquisition.lock"))
    _close(live)
    room.swarm.hold.clear()

    jobs = room.open(crashed)
    assert _row(jobs, ident)["stage"] == "failed"
    assert room.swarm.commands == ["metadata", "payload"] and not room.delivered
    again = jobs.retry(OWNER, ident)
    assert again != ident and _finish(jobs, again)["stage"] == "ready"
    [path] = room.delivered
    assert path.read_bytes() == _content(BUNNY) and path.is_relative_to(crashed / again)


def test_finished_magnet_is_requeued_after_restart_without_downloading_again(room):
    magnet = room.swarm.add(BUNNY)
    first = room.open()
    assert _finish(first, first.submit(OWNER, magnet, "first"))["stage"] == "ready"
    _close(first)
    jobs = room.open()
    assert _finish(jobs, jobs.submit(OWNER, magnet, "later"))["stage"] == "ready"
    assert room.swarm.commands == ["metadata", "payload"]
    assert len(room.delivered) == 2 and room.delivered[0] == room.delivered[1]


def test_retained_file_that_no_longer_matches_its_hash_is_downloaded_again(room):
    magnet = room.swarm.add(BUNNY)
    first = room.open()
    assert _finish(first, first.submit(OWNER, magnet, "first"))["stage"] == "ready"
    _close(first)
    [kept] = room.delivered
    kept.write_bytes(bytes(len(_content(BUNNY))))  # same size, different bytes
    room.delivered.clear()

    jobs = room.open()
    assert _finish(jobs, jobs.submit(OWNER, magnet, "later"))["stage"] == "ready"
    assert room.swarm.commands == ["metadata", "payload"] * 2
    [path] = room.delivered
    assert path != kept and path.read_bytes() == _content(BUNNY)


@pytest.mark.parametrize("title", ["Big Buck Bunny", "Sintel", "Cosmos Laundromat", "Tears of Steel"])
def test_addon_title_search_to_verified_queue_delivery(room, monkeypatch, title):
    # A synthetic addon and torrent bytes, the real addon search and job path.
    # No direct/pasted test magnet enters the acquisition call.
    name = title + ".mp4"
    expected = room.swarm.add(name)
    requests = []
    digest = acquisition.parse_link(expected).identity

    def fetch(launcher, curl, url, limit, cancelled, deadline, **options):
        requests.append(url)
        assert not cancelled()
        if "/catalog/" in url:
            return json.dumps({"metas": [{"id": "tt0000001", "name": title}] if "/movie/" in url else []}).encode()
        assert url == "https://streams.example.org/stream/movie/tt0000001.json"
        return json.dumps({"streams": [{"infoHash": digest, "title": name}]}).encode()

    monkeypatch.setattr(acquisition, "_https_fetch", fetch)
    monkeypatch.setattr(acquisition, "_WEBTORRENT_FILMS", ())  # addon-only synthetic journey
    monkeypatch.setattr(acquisition.CommandProvider, "magnet_search_available", lambda self: True)
    monkeypatch.setattr(acquisition.CommandProvider, "_refresh_trackers", lambda self, **kw: None)
    events = []
    rows = room.provider.search_magnets(title, lambda: False,
                                        on_source=lambda source, found: events.append((source, found)))
    assert len(rows) == 1 and rows[0]["id"] == digest and rows[0]["source"] == "Fixture Streams"
    assert rows[0]["seeders"] is None and rows[0]["seed_provenance"] == "unknown"
    assert events == [("addons", list(rows))]
    assert len(requests) == 3   # film and show catalogues, then the stream addon
    jobs = room.open()
    ident = jobs.submit(OWNER, "magnet:?xt=urn:btih:" + rows[0]["id"], "found-title")
    result = _finish(jobs, ident)
    assert result["stage"] == "ready"
    assert room.swarm.commands == ["metadata", "payload"]
    [payload] = room.delivered
    assert Path(payload).read_bytes() == _content(name)
    [receipt] = _journal(jobs.root)
    assert receipt["identity"] == rows[0]["id"]
    assert receipt["sha256"] == hashlib.sha256(_content(name)).hexdigest()


@pytest.mark.parametrize("with_addon", [False, True])
def test_reviewed_publisher_search_to_verified_queue_without_stream_addon(room, monkeypatch, with_addon):
    """Real metainfo validation and queue path; fixed test publisher, never live network."""
    name = "Fixture Open Film.mp4"
    expected = room.swarm.add(name)
    digest = acquisition.parse_link(expected).identity
    raw, _, _ = room.swarm.torrents[expected][:3]
    monkeypatch.setattr(acquisition, "_WEBTORRENT_FILMS", (("Fixture Open Film", "fixture", digest),))
    monkeypatch.setattr(acquisition.stremio_addons.Registry(), "active", lambda: [
        {"url": "https://streams.example.org/manifest.json", "on": True, "manifest": {
            "id": "fixture", "name": "Fixture", "version": "", "search": [],
            "stream": {"types": ["movie"], "prefixes": []}}}] if with_addon else [])
    monkeypatch.setattr(acquisition.CommandProvider, "_addon_lane",
                        lambda self, text, addons, cancelled, on_source, cap:
                        lambda: ([{"id": digest, "title": "Duplicate", "seeders": None}] if with_addon else [], True))
    monkeypatch.setattr(acquisition.CommandProvider, "magnet_search_available", lambda self: True)
    monkeypatch.setattr(acquisition.CommandProvider, "_refresh_trackers", lambda self: None)
    monkeypatch.setattr(acquisition.CommandProvider, "_measure_seeds", lambda self, *args: None)
    asked = []

    def fetch(launcher, curl, url, limit, cancelled, deadline, **options):
        asked.append(url)
        assert options["redirects"] == 0
        return raw

    monkeypatch.setattr(acquisition, "_https_fetch", fetch)
    rows = room.provider.search_magnets("Fixture Open Film", lambda: False)
    assert rows.complete and len(rows) == 1
    assert rows.coverage == {"webtorrent": "searched", "addons": "searched" if with_addon else "not_configured"}
    assert rows[0]["id"] == digest and rows[0]["source"].startswith("WebTorrent")
    assert asked == ["https://webtorrent.io/torrents/fixture.torrent"]
    jobs = room.open()
    ident = jobs.submit(OWNER, "magnet:?xt=urn:btih:" + digest, "publisher-title")
    assert _finish(jobs, ident)["stage"] == "ready"
    assert room.swarm.commands == ["metadata", "payload"]


def test_reviewed_publisher_rejects_substituted_metainfo(room, monkeypatch):
    raw, _, _ = _torrent("Unrelated.mp4")
    monkeypatch.setattr(acquisition, "_WEBTORRENT_FILMS", (("Fixture Open Film", "fixture", "a" * 40),))
    monkeypatch.setattr(acquisition, "_https_fetch", lambda *args, **kw: raw)
    rows, complete = room.provider._publisher_results(acquisition._publisher_matches("Fixture Open Film"),
                                                     lambda: False, time.monotonic() + 5)
    assert rows == [] and not complete


@pytest.mark.parametrize("fail_publisher", [False, True])
def test_hybrid_discovery_relays_publisher_before_slow_addon(room, monkeypatch, fail_publisher):
    """A real addon lane waits for the publisher's request-thread event, not its worker."""
    name = "Fixture Open Film.mp4"
    expected = room.swarm.add(name)
    digest = acquisition.parse_link(expected).identity
    raw = room.swarm.torrents[expected][0]
    monkeypatch.setattr(acquisition, "_WEBTORRENT_FILMS", (("Fixture Open Film", "fixture", digest),))
    monkeypatch.setattr(acquisition.CommandProvider, "magnet_search_available", lambda self: True)
    monkeypatch.setattr(acquisition.CommandProvider, "_refresh_trackers", lambda self: None)
    monkeypatch.setattr(acquisition.CommandProvider, "_measure_seeds", lambda self, *args: None)
    publisher_seen, addon_finished = threading.Event(), threading.Event()
    events = []
    caller = threading.get_ident()

    def fetch(launcher, curl, url, limit, cancelled, deadline, **options):
        if url.startswith("https://webtorrent.io/"):
            if fail_publisher:
                raise acquisition.LinkError(502, "fixture unavailable")
            return raw
        if "/catalog/" in url:
            return json.dumps({"metas": [{"id": "tt0000001", "name": "Fixture Open Film"}]
                               if "/movie/" in url else []}).encode()
        if not fail_publisher:
            assert publisher_seen.wait(4), "publisher result was held behind the slow addon"
        addon_finished.set()
        return json.dumps({"streams": [{"infoHash": digest, "title": name}]}).encode()

    def relay(source, rows):
        events.append((source, [row["id"] for row in rows], threading.get_ident(), addon_finished.is_set()))
        if source == "webtorrent":
            publisher_seen.set()

    monkeypatch.setattr(acquisition, "_https_fetch", fetch)
    rows = room.provider.search_magnets("Fixture Open Film", lambda: False, on_source=relay)
    assert len(rows) == 1 and rows[0]["id"] == digest
    assert len(events) == 1 and events[0][1] == [digest] and events[0][2] == caller
    if fail_publisher:
        assert events[0][0] == "addons" and not rows.complete
        assert "open-film provider" in acquisition.magnet_search_response(rows)["discovery_error"]
        assert rows.coverage == {"webtorrent": "incomplete", "addons": "searched"}
    else:
        assert events[0][0] == "webtorrent" and not events[0][3] and rows.complete
        assert rows.coverage == {"webtorrent": "searched", "addons": "searched"}

def test_reviewed_publisher_cooldown_is_partial_and_recovers(room, monkeypatch):
    name = "Fixture Open Film.mp4"
    magnet = room.swarm.add(name)
    digest = acquisition.parse_link(magnet).identity
    raw = room.swarm.torrents[magnet][0]
    other_magnet = room.swarm.add("Another Open Film.mp4")
    other_digest = acquisition.parse_link(other_magnet).identity
    other_raw = room.swarm.torrents[other_magnet][0]
    entries = (("Fixture Open Film", "fixture", digest), ("Another Open Film", "other", other_digest))
    now, asked, failing = [100.0], [], [True]
    monkeypatch.setattr(room.provider, "_publisher_retry", magnet_cache.PublisherRetry(clock=lambda: now[0]))

    def fetch(launcher, curl, url, limit, cancelled, deadline, **options):
        asked.append(url)
        if url.endswith("/fixture.torrent"):
            if failing[0]:
                raise acquisition.LinkError(502, "fixture unavailable")
            return raw
        return other_raw

    monkeypatch.setattr(acquisition, "_https_fetch", fetch)
    def search():
        return room.provider._publisher_results(entries, lambda: False, time.monotonic() + 5)

    rows, complete = search()
    assert not complete and [row["id"] for row in rows] == [other_digest]
    assert len(asked) == 2
    rows, complete = search()
    assert not complete and [row["id"] for row in rows] == [other_digest]
    assert len(asked) == 3 and asked[-1].endswith("/other.torrent")
    now[0] += 15
    failing[0] = False
    rows, complete = search()
    assert complete and [row["id"] for row in rows] == [digest, other_digest]
    assert len(asked) == 5


def test_reviewed_publisher_cancellation_does_not_open_cooldown(room, monkeypatch):
    digest = "a" * 40
    stopped = [False]
    def fetch(*args, **kw):
        stopped[0] = True
        raise acquisition.LinkError(403, "cancelled")

    monkeypatch.setattr(acquisition, "_https_fetch", fetch)
    rows, complete = room.provider._publisher_results(
        (("Fixture", "fixture", digest),), lambda: stopped[0], time.monotonic() + 5)
    assert not rows and not complete
    assert room.provider._publisher_retry.ready(digest)


def _hybrid(room, monkeypatch, *, on_publisher=lambda: None, listed=None):
    """One pinned film and one addon listing it, or only ``listed``; returns the film's hash and asked URLs."""
    name = "Fixture Open Film.mp4"
    magnet = room.swarm.add(name)
    digest = acquisition.parse_link(magnet).identity
    raw = room.swarm.torrents[magnet][0]
    monkeypatch.setattr(acquisition, "_WEBTORRENT_FILMS", (("Fixture Open Film", "fixture", digest),))
    monkeypatch.setattr(acquisition.CommandProvider, "magnet_search_available", lambda self: True)
    monkeypatch.setattr(acquisition.CommandProvider, "_refresh_trackers", lambda self: None)
    monkeypatch.setattr(acquisition.CommandProvider, "_measure_seeds", lambda self, *args: None)
    asked = []

    def fetch(launcher, curl, url, limit, cancelled, deadline, **options):
        asked.append(url)
        if url.startswith("https://webtorrent.io/"):
            on_publisher()
            return raw
        if "/catalog/" in url:
            return json.dumps({"metas": [{"id": "tt0000001", "name": "Fixture Open Film"}]
                               if "/movie/" in url else []}).encode()
        return json.dumps({"streams": [{"infoHash": h, "title": name} for h in listed or (digest,)]}).encode()

    monkeypatch.setattr(acquisition, "_https_fetch", fetch)
    return digest, asked


@pytest.mark.parametrize("change,status", [("policy", 409), ("addons", 409), ("cancelled", 403)])
def test_hybrid_publisher_rows_are_dropped_when_the_search_is_no_longer_current(room, monkeypatch, change, status):
    cancelled, events = [False], []

    def changed():
        if change == "policy":
            policy = magnet_sources.Policy()
            policy.save({**policy.read(), "result_limit": 7})
        elif change == "addons":
            stremio_addons.Registry().install("https://other.example.org/manifest.json", stremio_addons.parse_manifest(
                json.dumps({"id": "org.example.other", "name": "Other", "resources": ["stream"],
                            "types": ["movie"], "idPrefixes": ["tt"]}).encode()))
        else:
            cancelled[0] = True

    digest, _ = _hybrid(room, monkeypatch, on_publisher=changed, listed=("b" * 40,))
    with pytest.raises(acquisition.LinkError) as refused:
        room.provider.search_magnets("Fixture Open Film", lambda: cancelled[0],
                                     on_source=lambda source, rows: events.append(source))
    assert refused.value.status == status
    assert "webtorrent" not in events
    assert acquisition._MAGNET_CACHE.lookup(digest) is None
    assert acquisition._MAGNET_SEARCH_SLOT.acquire(blocking=False)
    acquisition._MAGNET_SEARCH_SLOT.release()


def test_hybrid_lanes_share_one_result_cap_and_never_repeat_a_hash(room, monkeypatch):
    policy = magnet_sources.Policy()
    policy.save({**policy.read(), "result_limit": 2})
    _hybrid(room, monkeypatch, listed=("b" * 40, "c" * 40))   # three different hashes, room for two
    streamed = []
    rows = room.provider.search_magnets("Fixture Open Film", lambda: False,
                                        on_source=lambda source, found: streamed.extend(r["id"] for r in found))
    assert len(streamed) == len(set(streamed)) == 2
    assert len(rows) == len({row["id"] for row in rows}) == 2


def test_hybrid_answer_missing_the_publisher_is_never_replayed_as_complete(room, monkeypatch):
    failing = [True]

    def publisher():
        if failing[0]:
            raise acquisition.LinkError(502, "fixture unavailable")

    now = [100.0]
    monkeypatch.setattr(room.provider, "_publisher_retry", magnet_cache.PublisherRetry(clock=lambda: now[0]))
    digest, asked = _hybrid(room, monkeypatch, on_publisher=publisher)
    first = room.provider.search_magnets("Fixture Open Film", lambda: False)
    assert [row["id"] for row in first] == [digest] and not first.complete
    failing[0], now[0] = False, 115.0
    calls = len(asked)
    second = room.provider.search_magnets("Fixture Open Film", lambda: False)
    assert len(asked) > calls and second.complete
    assert second[0]["source"].startswith("WebTorrent")
    calls = len(asked)
    third = room.provider.search_magnets("Fixture Open Film", lambda: False)
    assert len(asked) == calls and third.coverage == {"webtorrent": "cached", "addons": "cached"}


@pytest.mark.parametrize("with_addon", [True, False])
def test_open_films_switched_off_are_never_asked_and_are_reported_off(room, monkeypatch, with_addon):
    """The host's opt-out (#10379): no publisher egress, addons unaffected, and Find says why."""
    name = "Fixture Open Film.mp4"
    digest = acquisition.parse_link(room.swarm.add(name)).identity
    monkeypatch.setattr(acquisition, "_WEBTORRENT_FILMS", (("Fixture Open Film", "fixture", digest),))
    monkeypatch.setattr(acquisition.CommandProvider, "magnet_search_available", lambda self: True)
    monkeypatch.setattr(acquisition.CommandProvider, "_refresh_trackers", lambda self: None)
    monkeypatch.setattr(acquisition.CommandProvider, "_measure_seeds", lambda self, *args: None)
    policy = magnet_sources.Policy()
    policy.save({**policy.read(), "webtorrent": False})
    if not with_addon:
        monkeypatch.setattr(stremio_addons.Registry(), "active", lambda: [])
    asked = []

    def fetch(launcher, curl, url, limit, cancelled, deadline, **options):
        asked.append(url)
        if "/catalog/" in url:
            return json.dumps({"metas": [{"id": "tt0000001", "name": "Fixture Open Film"}]
                               if "/movie/" in url else []}).encode()
        return json.dumps({"streams": [{"infoHash": digest, "title": name}]}).encode()

    monkeypatch.setattr(acquisition, "_https_fetch", fetch)
    if with_addon:
        rows = room.provider.search_magnets("Fixture Open Film", lambda: False)
        assert [row["id"] for row in rows] == [digest] and rows.complete
        assert rows.coverage == {"webtorrent": "switched_off", "addons": "searched"}
        assert room.provider.search_magnets("Fixture Open Film", lambda: False).coverage == {
            "webtorrent": "switched_off", "addons": "cached"}
    else:
        with pytest.raises(acquisition.LinkError) as refused:
            room.provider.search_magnets("Fixture Open Film", lambda: False)
        assert refused.value.message == acquisition.NO_SOURCE_ON
        assert refused.value.magnet_coverage == {"webtorrent": "switched_off", "addons": "not_configured"}
        assert acquisition.NO_SOURCE_ON.startswith("No addon that lists torrents is installed")
    assert not any(url.startswith("https://webtorrent.io/") for url in asked)
