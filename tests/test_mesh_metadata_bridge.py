"""Rules of the public catalogue exchange, without sockets, threads or waiting (#10786)."""
from __future__ import annotations

import json
from types import SimpleNamespace as NS

import pytest

import cast_mesh
import external_metadata_exchange as exchange
from external_metadata_cache import TTL, MetadataCache, resolve_public_catalogue
import mesh_membership as membership
import mesh_metadata_bridge as bridge_module
import mesh_service
import peer_protocol as protocol

NOW = 1_800_000_000.0
DAY = 86400
QUERY = ("film", "Quiet Harbour", 2021, 0)
ID = "apple:movie:1"
ART = "https://is1-ssl.mzstatic.com/image/thumb/Video/v4/poster/600x600bb.jpg"
ASK = {"v": 1, "want": [[ID, ["description"]]]}


def film(**facts):
    return {"kind": "film", "title": "Quiet Harbour", "year": 2021, "provider": "Apple", "provider_id": 1,
            "confidence": 0.99, "match_basis": "exact_title_year_unique", **facts}


def store(path, now=None, observed=NOW - DAY, **facts):
    now = now or [NOW]
    cache = MetadataCache(path, clock=lambda: now[0])
    assert cache.put(QUERY, film(**facts), observed_at=observed)
    return cache


def fact(value, **changes):
    return {"value": value, "source": "Apple", "confidence": 0.99, "observed_at": NOW - 5 * DAY,
            "expires_at": NOW - 5 * DAY + TTL, **changes}


class House:
    """Computers joined by a serial in-memory transport and one clock."""

    def __init__(self):
        self.now, self.timers, self.nodes, self.calls = 10.0, [], {}, []

    def monotonic(self):
        return self.now

    def call_later(self, delay, callback):
        timer = NS(at=self.now + delay, callback=callback, cancelled=False)
        timer.cancel = lambda: setattr(timer, "cancelled", True)
        self.timers.append(timer)
        return timer

    def add(self, name, cache, consent=lambda: True, capabilities=(bridge_module.HINT,)):
        ident, number = name * 32, len(self.nodes) + 2
        row = NS(node_id=ident, boot_id=name * 31 + "0", address=f"192.168.1.{number}",
                 endpoint=f"192.168.1.{number}:9000", status=membership.ALIVE, capabilities=capabilities,
                 disabled=frozenset(), handler=None, intercept=None)
        self.nodes[ident] = row

        def call(endpoint, kind, body, callback, timeout):
            assert kind == bridge_module.RPC_KIND and timeout <= 3.0
            target = next(item for item in self.nodes.values() if item.endpoint == endpoint)
            self.calls.append((self.now, ident, target.node_id))
            if target.intercept is not None:
                target.intercept(body, callback)
                return
            reply = target.handler(row.address, json.loads(json.dumps(body)))
            callback(json.loads(json.dumps(reply)) if reply is not None else None, None)

        def register(_kind, handler, *, protected):
            assert protected
            row.handler = handler

        row.bridge = bridge_module.MetadataBridge(
            clock=self, rpc=NS(register=register, call=call),
            members=lambda: [item for item in self.nodes.values() if item is not row],
            record=self.nodes.get, own=lambda: row, version="1.2.0", call_soon=lambda f: f(),
            cache=lambda: cache, consent=consent, disabled=lambda _node: row.disabled)
        row.bridge._work = lambda fn, done: done(fn())
        return row

    def run(self, seconds):
        end = self.now + seconds
        while True:
            due = [timer for timer in self.timers if not timer.cancelled and timer.at <= end]
            if not due:
                self.now = end
                return
            timer = min(due, key=lambda item: item.at)
            self.timers.remove(timer)
            self.now = max(self.now, timer.at)
            timer.callback()


def request(house, sender, target, **changes):
    return {"node": sender.node_id, "boot": sender.boot_id, "target": target.node_id,
            "target_boot": target.boot_id, "hello": sender.bridge.hello.wire(), "msg": ASK, **changes}


@pytest.fixture
def house(tmp_path):
    world = House()
    world.a = world.add("a", store(tmp_path / "a.db", observed=NOW - 5 * DAY, description="Known here.",
                                   genres=["Drama"], artwork=ART))
    world.b_cache = store(tmp_path / "b.db")
    world.b = world.add("b", world.b_cache)
    return world


# -- who may ask ---------------------------------------------------------------

def test_only_a_current_member_with_the_capability_is_answered(house):
    a, b = house.a, house.b
    good = request(house, b, a)
    for source, body in [
            ("192.168.1.99", good), (b.address, {**good, "boot": "f" * 32}), (b.address, {**good, "node": "f" * 32}),
            (b.address, {**good, "target": b.node_id}), (b.address, {**good, "target_boot": "f" * 32}),
            (b.address, {**good, "hello": None}), (b.address, []), (b.address, None),
            (b.address, {**good, "hello": protocol.local_handshake("1.2.0").wire()})]:
        assert a.handler(source, body) is None
    b.status = membership.SUSPECT
    assert a.handler(b.address, good) is None
    b.status, a.disabled = membership.ALIVE, frozenset({bridge_module.CAPABILITY})
    assert a.handler(b.address, good) is None
    a.disabled = frozenset()
    assert a.handler(b.address, good)["reply"] == {"state": "pending"}
    ready = a.handler(b.address, good)["reply"]
    assert ready["state"] == "ready" and [row[0] for row in ready["offers"]] == [ID]
    a.bridge.close()
    assert a.handler(b.address, good) is None


@pytest.mark.parametrize("message", [
    None, [], {}, {"v": 1}, {"v": 2, "want": [[ID, ["genres"]]]}, {"v": True, "want": [[ID, ["genres"]]]},
    {"v": 1, "want": []}, {"v": 1, "want": [[ID, ["genres"]]] * 2}, {"v": 1, "want": [[ID, []]]},
    {"v": 1, "want": [[ID, ["runtime"]]]}, {"v": 1, "want": [[ID, ["title"]]]}, {"v": 1, "want": [[ID, [[]]]]},
    {"v": 1, "want": [["Quiet Harbour", ["genres"]]]}, {"v": 1, "want": [["/home/x/film.mkv", ["genres"]]]},
    {"v": 1, "want": [[ID + "\n", ["genres"]]]}, {"v": 1, "want": [[7, ["genres"]]]}, {"v": 1, "want": [[ID]]},
    {"v": 1, "want": [[ID, ["genres"]]], "room": "x"},
    {"v": 1, "want": [[f"apple:movie:{n}", ["genres"]] for n in range(1, 10)]},
])
def test_a_request_outside_the_closed_bounded_schema_gets_no_answer(house, message):
    assert house.a.handler(house.b.address, request(house, house.b, house.a, msg=message)) is None


def test_one_computer_cannot_take_every_answer(house):
    a, b = house.a, house.b
    work = []
    a.bridge._work = lambda fn, done: work.append((fn, done))
    assert a.handler(b.address, request(house, b, a))["reply"] == {"state": "pending"}
    for number in range(2, 40):
        other = {"v": 1, "want": [[f"apple:movie:{number}", ["genres"]]]}
        assert a.handler(b.address, request(house, b, a, msg=other))["reply"] == {"state": "busy"}
    assert len(work) == 1
    c = house.add("c", None)
    assert a.handler(c.address, request(house, c, a))["reply"] == {"state": "pending"}
    assert len(work) == 2


def test_the_owner_switch_stops_both_asking_and_answering(tmp_path):
    for consents in ((False, True), (True, False)):
        world = House()
        place = tmp_path / str(consents)
        world.add("a", store(place / "a.db", description="Known here."), consent=lambda c=consents[0]: c)
        cache = store(place / "b.db")
        world.add("b", cache, consent=lambda c=consents[1]: c).bridge.start()
        world.run(120)
        assert cache.get(QUERY)["description"] is None
        assert bool(world.calls) is consents[1]


# -- what may be stored ----------------------------------------------------------

def test_a_gap_is_filled_once_and_the_computers_then_stay_quiet(house):
    house.b.bridge.start()
    house.run(60)
    record = house.b_cache.get(QUERY)
    assert (record["description"], record["genres"], record["artwork"]) == ("Known here.", ["Drama"], ART)
    assert record["field_observed_at"]["description"] == NOW - 5 * DAY
    assert record["observed_at"] == NOW - DAY
    asked = len(house.calls)
    assert asked <= 2
    house.run(3600)
    assert len(house.calls) == asked


@pytest.mark.parametrize("offers", [
    "text", [["apple:movie:2", "{}"]], [[ID, "{}"], [ID, "{}"]], [[ID, 5]], [[ID]], [[ID, "\ud800"]],
    [[ID, "x" * 5000]], [[ID, "{}"]], [[ID, "[" * 3000]],
    [[ID, json.dumps({"version": 1, "identity_id": "apple:movie:2", "fields": {"description": fact("No.")}})]],
    *([[ID, json.dumps({"version": 1, "identity_id": ID, "fields": fields})]] for fields in (
        {"description": fact("Too old.", observed_at=NOW - TTL - 1, expires_at=NOW + 5)},
        {"description": fact("From later.", observed_at=NOW + 60)},
        {"description": fact("Expired.", expires_at=NOW - 1)},
        {"description": fact("Prolonged.", expires_at=NOW + TTL)},
        {"description": fact("See https://evil.invalid/x now.")},
        {"description": fact("Unknown source.", source="Somebody")},
        {"artwork": fact("http://192.168.1.1/admin.jpg")},
        {"artwork": fact("https://evil.invalid/image/thumb/a.jpg")},
        {"artwork": fact("https://is1-ssl.mzstatic.com.evil.invalid/image/thumb/a.jpg")},
        {"runtime": fact(60)},
        {"title": fact("Renamed")},
        {"description": fact("Kept?"), "path": fact("/home/x")})),
])
def test_bad_data_is_refused_and_only_that_computer_waits(house, tmp_path, offers):
    def reply(body, callback):
        callback({"node": house.a.node_id, "boot": house.a.boot_id, "hello": house.a.bridge.hello.wire(),
                  "reply": {"state": "ready", "offers": offers}}, None)

    before = house.b_cache.get(QUERY)
    house.a.intercept = reply
    house.b.bridge.start()
    house.run(21)
    row = house.b.bridge._peers[house.a.node_id]
    assert house.b_cache.get(QUERY) == before
    assert row.failures == 1 and row.due >= house.now + bridge_module.FAILURE_SECONDS - 5
    house.add("c", store(tmp_path / "c.db", observed=NOW - 2 * DAY, description="From the third."))
    house.run(40)
    assert house.b_cache.get(QUERY)["description"] == "From the third."


def test_a_computer_that_never_answers_is_asked_less_and_less(house, tmp_path):
    house.a.intercept = lambda _body, _callback: None
    house.add("c", store(tmp_path / "c.db", description="From the third."))
    house.b.bridge.start()
    house.run(30)
    assert house.b_cache.get(QUERY)["description"] == "From the third."
    house.run(6 * 3600)
    times = [when for when, _sender, target in house.calls if target == house.a.node_id]
    gaps = [later - earlier for earlier, later in zip(times, times[1:])]
    assert gaps == sorted(gaps) and len(times) < 15 and gaps[-1] >= 3600


def test_an_endless_pending_answer_ends_the_exchange(house):
    house.a.intercept = lambda body, callback: callback(
        {"node": house.a.node_id, "boot": house.a.boot_id, "hello": house.a.bridge.hello.wire(),
         "reply": {"state": "pending"}}, None)
    house.b.bridge.start()
    house.run(50)
    assert len(house.calls) == bridge_module.MAX_POLLS
    assert house.b.bridge._peers[house.a.node_id].failures == 1


@pytest.mark.parametrize("change", ["restart", "left", "closed", "other"])
def test_a_late_or_foreign_reply_is_ignored(house, change):
    waiting = []
    house.a.intercept = lambda _body, callback: waiting.append(callback)
    house.b.bridge.start()
    house.run(21)
    offer = exchange.build_offer(MetadataCache(house.a.bridge.cache().path, clock=lambda: NOW).get(QUERY), ID,
                                 authorised=True, eligible_fields=frozenset({"description"}), now=NOW)
    value = {"node": house.a.node_id, "boot": house.a.boot_id, "hello": house.a.bridge.hello.wire(),
             "reply": {"state": "ready", "offers": [[ID, offer.decode()]]}}
    if change == "restart":
        house.a.boot_id = "9" * 32
    elif change == "left":
        house.a.status = membership.DEAD
    elif change == "closed":
        house.b.bridge.close()
    else:
        value["node"] = "9" * 32
    waiting[0](value, None)
    assert house.b_cache.get(QUERY)["description"] is None


def test_an_older_computer_is_never_asked(house):
    house.a.capabilities = ("room", "screens")
    house.b.bridge.start()
    house.run(3600)
    assert not house.calls and not house.b.bridge._peers


# -- how a fact from another computer ranks ----------------------------------------

def test_own_evidence_is_never_replaced_and_always_replaces(tmp_path):
    cache = store(tmp_path / "own.db", description="My own words.")
    strong = {"description": fact("Theirs.", confidence=1.0, observed_at=NOW, expires_at=NOW + TTL)}
    assert cache.fill_from_peer(ID, strong) is False
    assert cache.get(QUERY)["description"] == "My own words."

    gap = store(tmp_path / "gap.db")
    assert gap.fill_from_peer(ID, strong)
    assert gap.fill_from_peer(ID, {"description": fact("Another.", confidence=1.0)}) is False
    assert gap.get(QUERY)["mesh_fields"] == {"description": int(NOW + TTL)}
    # An older, less certain look-up of its own still wins.
    assert gap.put(QUERY, film(confidence=0.95, description="My own words."), observed_at=NOW - 2 * DAY)
    record = gap.get(QUERY)
    assert record["description"] == "My own words." and "mesh_fields" not in record
    assert gap.search("own words") and not gap.search("theirs")


def test_a_peer_fact_is_not_passed_on_and_does_not_stop_the_own_look_up(tmp_path):
    cache = store(tmp_path / "b.db")
    assert cache.fill_from_peer(ID, {"description": fact("Theirs."), "genres": fact(["Drama"])})
    assert cache.search("theirs")[0]["identity_id"] == ID
    assert exchange.build_offer(cache.get(QUERY), ID, authorised=True,
                                eligible_fields=frozenset({"description", "genres"}), now=NOW) is None
    asked = []

    def lookup(query, _cancelled):
        asked.append(query)
        return film(description="Looked up here.", genres=["Comedy"])

    record = resolve_public_catalogue(QUERY, cache=cache, lookup=lookup, cancelled=lambda: False, network=True)
    assert asked == [QUERY]
    assert record["description"] == "Looked up here." and "mesh_fields" not in record


def test_a_peer_fact_ends_at_its_original_expiry(tmp_path):
    now = [NOW]
    cache = store(tmp_path / "b.db", now)
    ends = int(NOW + 3600)
    assert cache.fill_from_peer(ID, {"description": fact("Theirs.", expires_at=ends)})
    now[0] = ends - 1
    assert cache.get(QUERY)["description"] == "Theirs."
    now[0] = ends
    record = cache.get(QUERY)
    assert record["description"] is None and "mesh_fields" not in record and not cache.search("theirs")


def test_works_are_listed_by_identity_and_an_unknown_work_is_not_created(tmp_path):
    cache = MetadataCache(tmp_path / "many.db", clock=lambda: NOW)
    assert cache.incomplete() == ([], "")
    for number in (5, 3, 9, 1):
        assert cache.put(("film", f"Film {number}", 2021, 0),
                         film(title=f"Film {number}", provider_id=number), observed_at=NOW - number)
    first, after = cache.incomplete(limit=3)
    assert [row[0] for row in first] == ["apple:movie:1", "apple:movie:3", "apple:movie:5"]
    assert cache.incomplete(after, limit=3) == ([("apple:movie:9", ("description", "genres", "artwork"))], "")
    assert cache.fill_from_peer("apple:movie:77", {"description": fact("New.")}) is False
    assert cache.get_identity("apple:movie:77") is None


# -- the product uses it -------------------------------------------------------------

def test_the_room_gives_the_mesh_its_own_cache_and_the_owners_switch(tmp_path, monkeypatch):
    made = []

    class Service:
        def __init__(self, config):
            made.append(config)
            self.primary_listeners, self.node_id = [], ""

        def control_pressure(self):
            return False

        def start(self):
            return False

        def retire(self):
            pass

        def stop(self, graceful=True):
            pass

    settings = tmp_path / "config.json"
    settings.write_text(json.dumps({"acquisition_defaults_applied": True, "mesh_remote_acquisition": False,
                                    "mesh_accept_acquisition": False}), encoding="utf-8")
    monkeypatch.setattr(mesh_service, "config_path", lambda: settings)
    monkeypatch.setattr(mesh_service, "MeshService", Service)
    path = tmp_path / "metadata.sqlite3"
    window = NS(cfg={}, owner=NS(external=NS(duration_cache=NS(path=path))),
                _entry_name=NS(follow=lambda _on: None, close=lambda: None))
    cast_mesh.start(window, "127.0.0.1")
    try:
        config = made[0]
        assert config.metadata_cache().path == path
        assert config.metadata_consent() is True
        settings.write_text(json.dumps({"external_title_duration_lookup": False}), encoding="utf-8")
        assert config.metadata_consent() is False
        window.owner.external.duration_cache = None
        assert config.metadata_cache() is None
    finally:
        cast_mesh.stop(window)
