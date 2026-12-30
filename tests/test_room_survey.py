"""Room site survey (#710): merge, role redaction, TTL and bounds. Fakes only, no network."""
from __future__ import annotations

import json
import re
from types import SimpleNamespace


import room_survey
from test_portal import PortalRig

CAST = [SimpleNamespace(name="Lounge TV", host="192.168.1.50", port=8009, model="Chromecast Ultra",
                        manufacturer="Google", uuid="u-secret-1")]
DLNA = [SimpleNamespace(name="Bedroom Speaker", host="192.168.1.60", model="WiiM Mini")]
PEERS = [{"id": "a" * 32, "name": "study", "version": 1, "compatible": True,
          "capabilities": ["room"], "url": "http://192.168.1.20:8765/"},
         {"id": "b" * 32, "name": "loft", "version": 1, "compatible": True,
          "capabilities": [], "url": "http://8.8.8.8:8765/"}]
NODES = [SimpleNamespace(node_id="me", name="me", addresses=("192.168.1.10",), platform="linux", version="3.0.1"),
         SimpleNamespace(node_id="n2", name="Study", addresses=("10.0.0.7", "8.8.4.4"), platform="linux", version="3.0.1")]


def build(clock=None, **kw):
    t = clock or [0.0]
    survey = room_survey.Survey(lambda: t[0], **kw)
    return survey, t


def load(**kw):
    sources = dict(local_id="me", peers=PEERS, mesh_nodes=NODES, receivers=(CAST, DLNA))
    sources.update(kw)
    return lambda: room_survey.collect(**sources)


def test_host_sees_merged_entries_with_ip_and_what():
    survey, _ = build()
    doc = room_survey.redact(survey.snapshot(load()), host=True)
    groups = {g["id"]: g["entries"] for g in doc["groups"]}
    study = groups["smoothcast"][0]
    assert (study["name"], study["ip"], study["presence"]) == ("Study", "10.0.0.7", "mesh")
    assert [e["name"] for e in groups["smoothcast"]] == ["Study"]  # self and public-IP peer dropped
    tv = groups["cast"][0]
    assert tv["ip"] == "192.168.1.50" and tv["what"] == "Google Chromecast Ultra"
    assert groups["dlna"][0]["what"] == "WiiM Mini" and doc["state"] == "ok"


def test_guest_never_receives_an_address_model_or_other_devices():
    survey, _ = build()
    extra = load()
    entries, states = extra()
    entries["seen:other:x"] = {"name": "Kitchen Screen", "category": "other", "ip": "192.168.1.77",
                               "what": "screen", "presence": "mesh", "via": ["x"], "key": "seen:other:x"}
    snap = survey.snapshot(lambda: (entries, states))
    doc = room_survey.redact(snap, host=False)
    text = json.dumps(doc)
    assert not re.search(r"\b\d{1,3}(\.\d{1,3}){3}\b", text)
    for secret in ("Chromecast Ultra", "WiiM", "u-secret-1", "Kitchen Screen", "protocol"):
        assert secret not in text
    assert [g["id"] for g in doc["groups"]] == ["smoothcast", "cast", "dlna"]
    assert all(set(e) == set(room_survey.GUEST_FIELDS) for g in doc["groups"] for e in g["entries"])
    assert "Lounge TV" in text and "Study" in text
    host_text = json.dumps(room_survey.redact(snap, host=True))
    assert "Kitchen Screen" in host_text and "192.168.1.77" in host_text


def test_ids_do_not_reveal_the_address():
    survey, _ = build()
    snap = survey.snapshot(load())
    ids = {e["id"] for e in snap["entries"]}
    assert len(ids) == len(snap["entries"]) and all(re.fullmatch(r"[0-9a-f]{12}", i) for i in ids)
    other, _ = build()
    assert ids != {e["id"] for e in other.snapshot(load())["entries"]}  # salted per process


def test_only_rfc1918_addresses():
    assert room_survey.private_ip("172.16.5.5") == "172.16.5.5"
    for bad in ("172.32.0.1", "169.254.1.1", "127.0.0.1", "8.8.8.8", "fe80::1", "", None, "10.0.0"):
        assert room_survey.private_ip(bad) == ""


def test_peer_matching_a_mesh_node_is_on_mesh_and_unjoined_peer_is_seen_on_lan():
    peers = [{"name": "study", "url": "http://192.168.1.20:1/"}, {"name": "attic", "url": "http://192.168.1.21:1/"}]
    entries, _ = room_survey.collect(local_id="me", peers=peers, mesh_nodes=NODES, receivers=((), ()))
    by = {e["name"]: e for e in entries.values()}
    assert by["Study"]["presence"] == "mesh" and sorted(by["Study"]["via"]) == ["dns-sd", "mesh"]
    assert by["attic"]["presence"] == "lan"


def test_unavailable_sources_are_reported_not_shown_as_empty():
    survey, _ = build()
    doc = room_survey.redact(survey.snapshot(load(peers=None, mesh_nodes=None, receivers=None)), host=True)
    assert doc["state"] == "unavailable" and len(doc["notices"]) == 3
    part = room_survey.redact(build()[0].snapshot(load(peers=None)), host=True)
    assert part["state"] == "partial" and any("mDNS" in n for n in part["notices"])


def test_empty_group_note_never_claims_the_whole_scan_was_empty():
    survey, _ = build()
    doc = room_survey.redact(survey.snapshot(load(mesh_nodes=(), peers=())), host=True)
    groups = {g["id"]: g["entries"] for g in doc["groups"]}
    assert not groups["smoothcast"] and groups["cast"]  # an empty group beside a listed TV
    assert "Nothing was reported" not in doc["empty_note"] and "hide them" in doc["empty_note"]


def test_ttl_expiry_away_state_and_last_seen_age():
    survey, t = build(ttl=100.0, min_rebuild=1.0)
    survey.snapshot(load())
    t[0] = 50.0
    snap = survey.snapshot(load(receivers=((), ())))
    tv = next(e for e in snap["entries"] if e["name"] == "Lounge TV")
    assert tv["status"] == "online" and tv["age_s"] == 50  # unchanged age, not refreshed
    t[0] = 95.0
    snap = survey.snapshot(load(receivers=((), ())))
    assert next(e for e in snap["entries"] if e["name"] == "Lounge TV")["status"] == "away"
    t[0] = 200.0
    assert all(e["name"] != "Lounge TV" for e in survey.snapshot(load(receivers=((), ())))["entries"])


def test_rebuild_is_rate_limited_and_entries_bounded():
    survey, t = build(limit=3, min_rebuild=5.0)
    calls = []

    def many():
        calls.append(1)
        return room_survey.collect(receivers=([SimpleNamespace(name=f"tv{i}", host=f"192.168.1.{i + 1}")
                                              for i in range(10)], ()))
    assert len(survey.snapshot(many)["entries"]) == 3
    t[0] = 2.0
    survey.snapshot(many)
    assert len(calls) == 1
    t[0] = 6.0
    survey.snapshot(many)
    assert len(calls) == 2


def test_names_are_sanitised_and_bounded():
    dev = SimpleNamespace(name="TV\x00\n" + "x" * 200, host="192.168.1.9", model="M\x1b[31m", manufacturer="")
    entries, _ = room_survey.collect(receivers=([dev], ()))
    entry = next(iter(entries.values()))
    assert len(entry["name"]) <= room_survey.MAX_NAME and "\x00" not in entry["name"]
    assert "\x1b" not in entry["what"]


def test_endpoint_redacts_by_role_and_requires_auth():
    rig = PortalRig()
    try:
        rig.server.survey_receivers = lambda: (CAST, DLNA)
        rig.server.peer_directory = SimpleNamespace(snapshot=lambda: PEERS)
        host_tok, _, _ = rig.server.create_session("Host", is_host=True)
        rig.server._sessions[rig.server._session_key(host_tok)].is_host = True
        guest_tok, _, _ = rig.server.create_session("Guest", is_host=False)
        origin = f"http://{rig.host}"
        status, _, _ = rig.request("GET", "/api/survey", origin=origin)
        assert status in (401, 403)
        status, body, _ = rig.request("GET", "/api/survey", cookie=f"sc_portal_session={host_tok}", origin=origin)
        assert status == 200 and json.loads(body)["role"] == "host" and "192.168.1.50" in body.decode()
        status, body, _ = rig.request("GET", "/api/survey", cookie=f"sc_portal_session={guest_tok}", origin=origin)
        text = body.decode()
        assert status == 200 and json.loads(body)["role"] == "guest"
        assert not re.search(r"\d+\.\d+\.\d+\.\d+", text) and "Lounge TV" in text
    finally:
        rig.close()


def test_panel_renders_into_slot_with_text_content_only():
    import portal_survey_panel
    html = portal_survey_panel.panel_html()
    assert 'getElementById("roomSurvey")' in html and 'getElementById("meshLanSurvey")' in html
    assert 'getElementById("netMap")' in html and "/api/survey" in html
    assert '"On the mesh"' in html and '"Seen on LAN"' in html
    assert "Retry-After" in html and "innerHTML" not in html and "http" not in re.sub(r'"/api/survey"', "", html).replace("http-equiv", "")
