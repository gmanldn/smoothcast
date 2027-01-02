"""Two real mesh nodes on loopback share public film facts and keep them (#10786)."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from external_metadata_cache import TTL, MetadataCache
from media_knowledge import MediaKnowledge
from test_mesh_service import LOOP, link, make, wait_for

DAY = 86400
FILM = ("film", "Quiet Harbour", 2021, 0)
OTHER = ("film", "Second Harbour", 2022, 0)
ART = "https://is1-ssl.mzstatic.com/image/thumb/Video/v4/poster/600x600bb.jpg"
SYNOPSIS = "A lighthouse keeper returns home."


def film(number, title, year, **facts):
    return {"kind": "film", "title": title, "year": year, "provider": "Apple", "provider_id": number,
            "confidence": 0.99, "match_basis": "exact_title_year_unique", **facts}


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    """Shorter pauses. Without the bridge there is nothing to shorten and the tests just fail."""
    bridge = sys.modules.get("mesh_metadata_bridge")
    for name, value in dict(FIRST_SECONDS=0.1, TICK_SECONDS=0.1, POLL_SECONDS=0.1, BATCH_SECONDS=0.2,
                            SWEEP_SECONDS=0.5, FAILURE_SECONDS=0.3, ANSWER_GAP_SECONDS=0.05).items():
        if bridge is not None:
            monkeypatch.setattr(bridge, name, value)


def node(tmp_path, name, path, readers=None, consent=lambda: True):
    service = make(tmp_path, name)

    def cache():
        if readers is not None:
            readers.append(threading.current_thread().name)
        return MetadataCache(path)

    service.config.metadata_cache = cache
    service.config.metadata_consent = consent
    return service


def listen(service):
    """Everything *service* is asked, with what it answers."""
    seen, handler = [], service._http._handler

    def spy(source, payload):
        reply = handler(source, payload)
        seen.append((payload, reply))
        return reply

    service._http.set_handler(spy)
    return seen


def learned(path, query=FILM, key="description"):
    return lambda: (MetadataCache(path).get(query) or {}).get(key)


def test_a_film_learned_from_the_other_computer_survives_a_restart_with_its_age(tmp_path):
    now = time.time()
    first_seen, own_seen = now - 5 * DAY, now - DAY
    a_path, b_path = tmp_path / "a.sqlite3", tmp_path / "b.sqlite3"
    a_cache, b_cache = MetadataCache(a_path), MetadataCache(b_path)
    assert a_cache.put(FILM, film(1, "Quiet Harbour", 2021, description=SYNOPSIS, genres=["Drama"],
                                  artwork=ART, runtime=5400), observed_at=first_seen)
    assert b_cache.put(FILM, film(1, "Quiet Harbour", 2021), observed_at=own_seen)
    # Each computer knows one half of the second film.
    assert a_cache.put(OTHER, film(2, "Second Harbour", 2022, description="Half one."), observed_at=first_seen)
    assert b_cache.put(OTHER, film(2, "Second Harbour", 2022, genres=["Comedy"]), observed_at=own_seen)
    MediaKnowledge(a_path).record_observation("youtube:abcdefghijk", json.dumps({"app": "Private TV"}))

    readers = []
    a, b = node(tmp_path, "alpha", a_path, readers), node(tmp_path, "beta", b_path, readers)
    try:
        assert a.start() and b.start()
        asked = listen(a)
        link(a, b)
        assert wait_for(learned(b_path)), (a.diagnostics(), b.diagnostics())
        assert wait_for(learned(b_path, OTHER))
        assert wait_for(learned(a_path, OTHER, "genres"))
        assert a.errors == b.errors == 0
    finally:
        a.stop()
        b.stop()
    assert readers and not [name for name in readers if name.startswith("smoothcast-mesh")]

    # Only public facts crossed: no title, name, address, file, receiver or running time.
    talk = [(json.loads(payload.partition(b"\n")[2]), json.loads(reply) if reply else None)
            for payload, reply in asked if payload.startswith(b"public_metadata\n")]
    assert talk
    for request, reply in talk:
        assert set(request) == {"hello", "node", "boot", "target", "target_boot", "msg"}
        assert set(request["msg"]) == {"v", "want"}
        for identity, fields in request["msg"]["want"]:
            assert identity in {"apple:movie:1", "apple:movie:2"}
            assert set(fields) <= {"description", "genres", "artwork"}
        for _identity, offer in reply["reply"].get("offers", []):
            doc = json.loads(offer)
            assert set(doc) == {"version", "identity_id", "fields"}
            assert all(set(fact) == {"value", "source", "confidence", "observed_at", "expires_at"}
                       for fact in doc["fields"].values())
    text = json.dumps(talk).casefold()
    for private in ("harbour", "private tv", "alpha", "beta", LOOP, str(tmp_path).casefold(), "runtime",
                    "youtube", "sqlite"):
        assert private not in text

    # A new process, with the other computer gone, still knows it and how old it is.
    code = ("import json,sys; sys.path.insert(0, sys.argv[1]); from external_metadata_cache import MetadataCache;"
            "print(json.dumps(MetadataCache(sys.argv[2]).get(('film', 'Quiet Harbour', 2021, 0))))")
    src = Path(__file__).resolve().parents[1] / "src"
    done = subprocess.run([sys.executable, "-c", code, str(src), str(b_path)],
                          capture_output=True, text=True, timeout=60, check=True)
    record = json.loads(done.stdout)
    assert (record["description"], record["genres"], record["artwork"]) == (SYNOPSIS, ["Drama"], ART)
    assert record["runtime"] is None
    for key in ("description", "genres", "artwork"):
        assert record["field_observed_at"][key] == first_seen
        assert record["mesh_fields"][key] == int(first_seen + TTL)
        assert record["provenance"][key] == "Apple"
    assert record["observed_at"] == own_seen and record["expires_at"] == own_seen + TTL

    # The restarted node joins again and nothing about the age moves.
    looked = []
    a, b = node(tmp_path, "alpha", a_path), node(tmp_path, "beta", b_path, looked)
    try:
        assert a.start() and b.start()
        link(a, b)
        # One exchange with a computer at a time: the second look means the first is over.
        assert wait_for(lambda: a.node_id in b.metadata_bridge._peers and len(looked) >= 2)
    finally:
        a.stop()
        b.stop()
    assert MetadataCache(b_path).get(FILM) == record


def test_an_older_computer_is_left_alone_and_a_hostile_one_does_not_stop_the_others(tmp_path):
    paths = {name: tmp_path / f"{name}.sqlite3" for name in ("good", "bad", "asker")}
    MetadataCache(paths["good"]).put(FILM, film(1, "Quiet Harbour", 2021, description=SYNOPSIS, genres=["Drama"],
                                                artwork=ART), observed_at=time.time() - DAY)
    MetadataCache(paths["asker"]).put(FILM, film(1, "Quiet Harbour", 2021), observed_at=time.time() - DAY)
    good, bad, asker = (node(tmp_path, name, path) for name, path in paths.items())
    old = make(tmp_path, "older")  # no catalogue exchange at all, as in an earlier release
    everyone = (good, bad, asker, old)
    try:
        assert all(service.start() for service in everyone)

        def evil(want):
            stamp = time.time() - 10
            fact = {"value": "https://evil.invalid/image/thumb/a.jpg", "source": "Apple", "confidence": 1.0,
                    "observed_at": stamp, "expires_at": stamp + TTL}
            lie = dict(fact, value="Hostile words.")
            return [[identity, json.dumps({"version": 1, "identity_id": identity,
                                           "fields": {"artwork": fact, "description": lie}})]
                    for identity, _fields in want]

        bad.metadata_bridge._offers = evil
        heard = listen(old)
        # The good computer joins only after the hostile one was asked first.
        for service in (bad, asker, old):
            service._udp.stand_in_peers = [f"{LOOP}:{other._udp.port}" for other in (bad, asker, old)
                                           if other is not service]
        assert wait_for(lambda: getattr(asker.metadata_bridge._peers.get(bad.node_id), "failures", 0) >= 1)
        assert learned(paths["asker"])() is None and learned(paths["asker"], key="artwork")() is None
        assert wait_for(lambda: len(asker.view.nodes) == 3 and len(old.view.nodes) == 3)
        for service in everyone:
            service._udp.stand_in_peers = [f"{LOOP}:{other._udp.port}" for other in everyone if other is not service]
        assert wait_for(learned(paths["asker"]))
        record = MetadataCache(paths["asker"]).get(FILM)
        assert record["description"] == SYNOPSIS and record["artwork"] == ART
        assert "evil" not in json.dumps(record)
        assert wait_for(lambda: len(old.view.nodes) == 4)
        kinds = {payload.partition(b"\n")[0] for payload, _reply in heard}
        assert b"ping" in kinds or b"sync" in kinds
        assert b"public_metadata" not in kinds
        assert old.healthy() and old.errors == asker.errors == 0
        assert old.node_id not in asker.metadata_bridge._peers
    finally:
        for service in everyone:
            service.stop()
