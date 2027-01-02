"""Ring1: real magnet discovery, adapter and queue lifecycle; synthetic I/O only.

No network, native binaries, receiver, browser, threads or polling sleeps.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import link_acquisition as links
import link_sandbox_probe as probe
import link_worker_stand_in
import magnet_sources
import stremio_addons
import tracker_book

PAYLOAD = b"SmoothCast synthetic torrent"
TITLE = "SmoothCast fixture film"
NAME = "fixture.mp4"
OWNER = "fixture-owner"


def _bencode(value):
    if isinstance(value, int):
        return b"i" + str(value).encode() + b"e"
    if isinstance(value, bytes):
        return str(len(value)).encode() + b":" + value
    return b"d" + b"".join(_bencode(k) + _bencode(v) for k, v in sorted(value.items())) + b"e"


def _torrent(payload):
    info = _bencode({b"name": NAME.encode(), b"length": len(payload),
                     b"piece length": 16 * 1024, b"pieces": hashlib.sha1(payload).digest()})
    return (b"d8:announce" + _bencode(b"http://127.0.0.1/admin") +
            b"4:info" + info + b"8:url-list" + _bencode(b"http://localhost/secret") + b"e",
            hashlib.sha1(info).hexdigest(), info)
ADDON = "https://streams.example.org/manifest.json"


@pytest.fixture
def mock_torrent(monkeypatch, tmp_path):
    raw, digest, info = _torrent(PAYLOAD)
    provider = links.CommandProvider(("magnet",))
    # Real identity-bound receipt, without executing the host's actual qualifier.
    paths = {}
    for name in ("launcher", "aria2c", "ffprobe", "curl"):
        path = tmp_path / name
        path.write_text(name, encoding="utf-8")
        path.chmod(0o700)
        paths[name] = str(path)
    provider.launcher = paths.pop("launcher")
    provider.tools["magnet"] = paths["aria2c"]
    provider.probe = paths["ffprobe"]
    provider.search_curl = paths["curl"]
    monkeypatch.setattr(probe, "cache_path", lambda: tmp_path / "qualification.json")
    assert probe.save(provider.launcher, probe.Qualification(
        True, dict.fromkeys(probe.CHECKS, "pass"), "synthetic test receipt"), paths)
    policy = magnet_sources.Policy(tmp_path / "policy.json")
    policy.save({**magnet_sources.DEFAULT_POLICY, "trackers": []})
    addons = stremio_addons.Registry(tmp_path / "addons.json")
    addons.install(ADDON, stremio_addons.parse_manifest(json.dumps(
        {"id": "org.example.streams", "name": "Fixture Streams", "resources": ["stream"],
                   "types": ["movie", "series"], "idPrefixes": ["tt"]}).encode()))
    book = tracker_book.Book(tmp_path / "trackers.json")
    monkeypatch.setattr(magnet_sources, "Policy", lambda: policy)
    monkeypatch.setattr(stremio_addons, "Registry", lambda: addons)
    monkeypatch.setattr(tracker_book, "Book", lambda: book)

    fixture = SimpleNamespace(provider=provider, digest=digest, raw=raw, info=info,
                              failure=None, fetches=[], commands=[], probes=[], delivered=[],
                              scheduled=[], active=True)

    def fetch(launcher, curl, url, limit, cancelled, deadline, **options):
        assert launcher == provider.launcher and curl == provider.search_curl
        assert not cancelled()
        fixture.fetches.append(url)
        if "/catalog/" in url:   # Cinemeta names the work
            assert url.startswith("https://v3-cinemeta.strem.io/catalog/")
            return json.dumps({"metas": [{"id": "tt0000001", "name": TITLE}] if "/movie/" in url else []}).encode()
        assert url == "https://streams.example.org/stream/movie/tt0000001.json"
        return json.dumps({"streams": [{"infoHash": digest, "title": TITLE,
                                        "behaviorHints": {"videoSize": len(PAYLOAD)}}]}).encode()

    def run(tool, args, directory, cancelled, progress, deadline, watch=None, needed=0,
            retune=None, started=None, peers=None):
        assert tool == provider.tools["magnet"]
        assert not cancelled()
        assert "--enable-rpc=false" in args and "--seed-time=0" in args
        assert "--enable-dht6=false" in args and "--bt-enable-lpd=false" in args
        assert "--enable-dht=true" in args
        assert "127.0.0.1" not in " ".join(args) and "localhost" not in " ".join(args)
        if "--bt-metadata-only=true" in args:
            fixture.commands.append("metadata")
            assert args[-1] == "magnet:?xt=urn:btih:" + digest
            metadata = _torrent(b"wrong source")[0] if fixture.failure == "infohash" else raw
            (directory / (digest + ".torrent")).write_bytes(metadata)
            if fixture.failure == "revoked":
                fixture.active = False
        else:
            fixture.commands.append("payload")
            assert "--select-file=1" in args and "--check-integrity=true" in args
            assert Path(args[-1]).read_bytes() == b"d4:info" + info + b"e"
            assert not fixture.delivered
            payload = PAYLOAD[:-1] if fixture.failure == "size" else PAYLOAD
            (directory / "payload" / NAME).write_bytes(payload)
            progress(len(payload), len(PAYLOAD))
            peers(5, 2)
            row = fixture.jobs.snapshot(OWNER)[0]
            fixture.counted = (row["stage"], row["connections"], row["live_seeds"])

    def media_probe(command, cancel, **kwargs):
        fixture.probes.append(command)
        assert command[:2] == [provider.launcher, provider.probe]
        assert command[command.index("-protocol_whitelist") + 1] == "file,pipe"
        assert Path(command[-1]).read_bytes() == PAYLOAD
        return SimpleNamespace(returncode=1 if fixture.failure == "probe" else 0,
                               stdout='{"streams": [{"codec_type": "video"}]}')

    def forbidden(*args, **kwargs):
        pytest.fail("Ring1 fixture attempted real process or polling sleep")

    monkeypatch.setattr(links, "_https_fetch", fetch)
    monkeypatch.setattr(links.find_extras, "refresh_in_background", lambda fetch, **kw: False)  # no daily check here
    link_worker_stand_in.install(monkeypatch, provider, run)
    monkeypatch.setattr(links.media_probe_runner, "_ffprobe_cancellable", media_probe)
    monkeypatch.setattr(links.subprocess, "run", forbidden)
    monkeypatch.setattr(links.subprocess, "Popen", forbidden)
    monkeypatch.setattr(links.time, "sleep", forbidden)

    def deliver(owner, path):
        assert jobs.snapshot(owner)[0]["stage"] == "queueing"
        assert owner == OWNER and path.read_bytes() == PAYLOAD
        fixture.delivered.append((owner, path))

    jobs = links.LinkJobs(tmp_path / "jobs", provider, deliver, lambda owner: fixture.active and owner == OWNER)
    fixture.jobs = jobs
    # Capture scheduler admission, then execute the actual job loop inline.
    monkeypatch.setattr(jobs, "_start_worker", fixture.scheduled.append)
    try:
        yield fixture
    finally:
        jobs.close()


def _drain(fixture):
    assert len(fixture.scheduled) == 1
    scope = SimpleNamespace(cancelled=False)
    def cancel():
        scope.cancelled = True
    scope.cancel = cancel
    fixture.jobs._work(scope)
    assert scope.cancelled


def _search(fixture):
    rows = fixture.jobs.search_magnets(OWNER, TITLE)
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == fixture.digest and row["size"] == len(PAYLOAD)
    assert row["seeders"] is None
    assert len(fixture.fetches) == 3   # film and show catalogues, then the one stream addon
    assert not fixture.commands and not fixture.delivered
    return "magnet:?xt=urn:btih:" + row["id"]


@pytest.mark.parametrize("entry", ["find", "paste"])
def test_mock_torrent_reaches_queue_once(mock_torrent, entry):
    fixture = mock_torrent
    url = (_search(fixture) if entry == "find" else
           "magnet:?xt=urn:btih:" + fixture.digest + "&tr=http://127.0.0.1/admin")
    jobs = fixture.jobs
    receipt = jobs.submit(OWNER, url, "fixture-request")
    assert jobs.submit(OWNER, url, "fixture-request") == receipt
    pending = jobs.snapshot(OWNER)[0]
    assert pending["stage"] == "pending" and not fixture.delivered
    assert pending["title"] == (TITLE if entry == "find" else "BitTorrent media")
    assert pending["catalogue_size"] == (len(PAYLOAD) if entry == "find" else None)
    assert pending["search_seeds"] is None and pending["total"] is None
    assert fixture.digest not in json.dumps(pending)
    _drain(fixture)
    assert fixture.commands == ["metadata", "payload"]
    assert len(fixture.probes) == len(fixture.delivered) == 1
    row = jobs.snapshot(OWNER)[0]
    assert row["id"] == receipt and row["stage"] == "ready"
    assert row["received"] == row["total"] == len(PAYLOAD)
    assert fixture.digest not in json.dumps(row)
    assert jobs.submit(OWNER, url, "fixture-request") == receipt
    assert len(fixture.delivered) == 1 and len(fixture.scheduled) == 1


def test_mock_torrent_row_counts_its_peers_only_while_it_runs(mock_torrent):
    fixture = mock_torrent
    fixture.jobs.submit(OWNER, "magnet:?xt=urn:btih:" + fixture.digest, "fixture-request")
    _drain(fixture)
    assert fixture.counted == ("downloading", 5, 2)
    row = fixture.jobs.snapshot(OWNER)[0]
    assert row["stage"] == "ready" and row["connections"] is row["live_seeds"] is None


@pytest.mark.parametrize("failure,commands,probes,terminal", [
    ("infohash", ["metadata"], 0, "failed"),
    ("revoked", ["metadata"], 0, "cancelled"),
    ("size", ["metadata", "payload"], 0, "failed"),
    ("probe", ["metadata", "payload"], 1, "failed"),
])
def test_mock_torrent_failures_never_enter_queue(mock_torrent, failure, commands, probes, terminal):
    fixture = mock_torrent
    url = _search(fixture)
    fixture.failure = failure
    receipt = fixture.jobs.submit(OWNER, url, "fixture-request")
    _drain(fixture)
    assert fixture.commands == commands
    assert len(fixture.probes) == probes
    assert not fixture.delivered
    row = fixture.jobs.snapshot(OWNER)[0]
    assert row["id"] == receipt and row["stage"] == terminal
    assert row["error"]
    assert not (fixture.jobs.root / receipt).exists()


def test_mock_torrent_search_remains_available_when_worker_identity_changes(mock_torrent):
    fixture = mock_torrent
    Path(fixture.provider.tools["magnet"]).write_text("replaced engine", encoding="utf-8")
    url = _search(fixture)
    assert not fixture.jobs.capabilities()["magnet"]
    receipt = fixture.jobs.submit(OWNER, url, "fixture-request")
    # #10581: kept as one waiting row; the unverified engine is never started.
    (row,) = fixture.jobs.snapshot(OWNER)
    assert row["id"] == receipt and row["stage"] == "blocked" and row["error"]
    assert not fixture.scheduled and not fixture.commands and not fixture.delivered


@pytest.mark.parametrize("peer", [False, True])
def test_mock_torrent_setup_never_enables_unqualified_worker(monkeypatch, tmp_path, peer):
    """Use real wrapper installation with fake policy files and executables."""
    import link_provision as provision
    import link_setup

    root = tmp_path / "release"
    script = root / "scripts" / "link_sandbox_bwrap.py"
    egress = root / "src" / "link_egress.py"
    for path in (script, egress, script.with_name("link_sandbox_peer.py")):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"synthetic policy")
    wrapper = tmp_path / "wrapper"
    tools = {}
    for name in ("bwrap", *provision._PEER_TOOLS, "aria2c", "ffprobe", "curl"):
        path = tmp_path / name
        path.write_bytes(name.encode())
        path.chmod(0o700)
        tools[name] = str(path)
    monkeypatch.setattr(provision, "_SCRIPT", script)
    monkeypatch.setattr(provision, "wrapper_path", lambda: wrapper)
    monkeypatch.setattr(provision.sys, "platform", "linux")
    monkeypatch.setattr(provision.os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setattr(provision.shutil, "which", tools.get)
    monkeypatch.setattr(links.media_tools, "find_media_tool", tools.get)
    monkeypatch.setattr(probe, "cache_path", lambda: tmp_path / "receipt.json")
    monkeypatch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
    assert provision.install(peer=peer) == (True, str(wrapper))
    assert provision.default_launcher() == str(wrapper)
    assert provision.is_peer_launcher(str(wrapper)) is peer
    selected = wrapper.read_bytes()
    assert not links.CommandProvider(("magnet",)).capabilities()["magnet"]

    attempts = []

    def deny(launcher, *, python):
        attempts.append(launcher)
        return probe.Qualification(False, {}, "LAN reachable")

    def forbidden(*args, **kwargs):
        pytest.fail("failed isolation must not probe engines or write a receipt")

    monkeypatch.setattr(probe, "qualify", deny)
    monkeypatch.setattr(probe, "save", forbidden)
    monkeypatch.setattr(links.subprocess, "run", forbidden)
    monkeypatch.setattr(links.subprocess, "Popen", forbidden)
    ok, detail = link_setup.setup_and_qualify()
    assert not ok and "LAN reachable" in detail
    assert attempts == [str(wrapper)]
    assert wrapper.read_bytes() == selected
    assert not links.CommandProvider(("magnet",)).capabilities()["magnet"]


def test_expired_catalogue_row_not_used_at_admission(mock_torrent, monkeypatch):
    fixture = mock_torrent
    url = _search(fixture)
    cache = links._MAGNET_CACHE
    monkeypatch.setattr(cache, "clock", lambda: 1e12)
    fixture.jobs.submit(OWNER, url, "expired-request")
    pending = fixture.jobs.snapshot(OWNER)[0]
    assert pending["title"] == "BitTorrent media"
    assert pending["catalogue_size"] is None


def test_mock_torrent_replays_accepted_receipt_after_worker_identity_changes(mock_torrent):
    fixture = mock_torrent
    url = _search(fixture)
    jobs = fixture.jobs
    receipt = jobs.submit(OWNER, url, "fixture-request")
    before = jobs.revision()
    Path(fixture.provider.tools["magnet"]).write_text("replaced engine", encoding="utf-8")
    assert not jobs.capabilities()["magnet"]

    assert jobs.submit(OWNER, url, "fixture-request") == receipt
    assert jobs.revision() == before
    (pending,) = jobs.snapshot(OWNER)
    assert pending["id"] == receipt and pending["stage"] == "pending"
    assert len(fixture.scheduled) == 1 and not fixture.commands and not fixture.delivered

    # #10581: a second request for the same source joins its row and starts nothing more.
    assert jobs.submit(OWNER, url, "new-request") == receipt and len(jobs.snapshot(OWNER)) == 1

    different = "magnet:?xt=urn:btih:" + "f" * 40
    with pytest.raises(links.LinkError) as error:
        jobs.submit(OWNER, different, "fixture-request")
    assert error.value.status == 409

    fixture.active = False
    with pytest.raises(links.LinkError) as error:
        jobs.submit(OWNER, url, "fixture-request")
    assert error.value.status == 401
    assert len(fixture.scheduled) == 1 and not fixture.commands and not fixture.delivered
