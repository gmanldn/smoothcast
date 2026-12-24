"""Golden media examples always produce a properly formed result (#9006).

Offline: recorded catalogue replies drive the real Find routes. The same
assertions run against the real public catalogues with
SMOOTHCAST_GOLDEN_LIVE=1 python3 tests/golden_media.py (a script, because test
processes are fenced off from the network).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import golden_media as golden  # noqa: E402
import portal_external_identify  # noqa: E402
import portal_uploads  # noqa: E402
from test_find_regress_tmdb import Magnets  # noqa: E402
from test_portal import PIN, PortalRig  # noqa: E402


class Provider(Magnets):
    """Discovery with no downloads, allowed to read the public catalogues."""

    def _read_only_verified(self, name, executable):
        return True


def _call(rig, path, session, body):
    token, csrf, _ = session
    status, raw, _ = rig.request("POST", path, body, cookie=f"sc_portal_session={token}",
                                 csrf=csrf, origin=f"http://{rig.host}")
    text = raw.decode("utf-8")
    assert status == 200, text
    return text


def _events(text):
    events = []
    for block in text.split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in lines:
            events.append((lines["event"], json.loads(lines.get("data", "{}"))))
    return events


def _find(example, fetch, monkeypatch):
    """What the page receives: the progressive stream, the plain reply and suggestions."""
    monkeypatch.setattr(portal_external_identify, "_fetcher", lambda *args: fetch)
    rig = PortalRig()
    try:
        rig.server.link_readiness_provider = Provider()
        rig.server.title_lookup_enabled = lambda: True
        rig.server.find_suggest_fetch = fetch
        session = rig.server.login("127.0.0.1", PIN, "Host")
        body = {"q": example.query}
        events = _events(_call(rig, "/api/search/magnets/stream", session, body))
        plain = json.loads(_call(rig, "/api/search/magnets", session, body))
        suggestions = json.loads(_call(rig, "/api/find/suggest", session,
                                       {**body, "online": True}))["suggestions"]
    finally:
        rig.close()
    return events, plain, suggestions


def _check(example, events, plain, suggestions):
    names = [name for name, _ in events]
    assert names[-2:] == ["final", "done"] and "error" not in names, names
    final = events[-2][1]
    for payload in (final, plain, *(data for name, data in events if name == "works")):
        golden.assert_well_formed(example.query, payload.get("works", []))
    for name, data in events:
        if name == "works":  # published early: the final reply must not change them
            assert data["works"] == final["works"]
    for payload in (final, plain):
        assert payload["results"] == []
        golden.assert_expected(example, payload.get("works", []), payload["classification"])
    golden.assert_suggestions(example, suggestions)


@pytest.mark.parametrize("example", golden.EXAMPLES, ids=lambda e: e.query)
def test_golden_example_through_find(example, monkeypatch):
    replay = golden.Replay()
    events, plain, suggestions = _find(example, replay, monkeypatch)
    assert replay.missing == []
    for payload in (events[-2][1], plain):
        assert payload["metadata_coverage"] == dict.fromkeys(
            ("film", "show", "music", "book"), "searched")
    _check(example, events, plain, suggestions)


def _upload_picture(rig, session, data):
    token, csrf, _ = session
    auth = {"cookie": f"sc_portal_session={token}", "csrf": csrf, "origin": f"http://{rig.host}"}

    def call(method, path, body=None, **extra):
        status, raw, _ = rig.request(method, path, body, **auth, **extra)
        assert status in (200, 201, 202), raw
        return json.loads(raw)

    upload = call("POST", "/api/uploads", {
        "name": golden.PICTURE_NAME, "size": len(data), "storage_only": True,
        "expected_sha256": hashlib.sha256(data).hexdigest()})
    call("PUT", f"/api/uploads/{upload['id']}", data, content_type="application/octet-stream",
         extra_headers={"Content-Range": f"bytes 0-{len(data) - 1}/{len(data)}"})
    receipt = call("POST", f"/api/uploads/{upload['id']}/complete", {"storage_only": True})
    assert receipt["receipt_saved"] is True
    return call


def test_shared_union_jack_appears_once_under_pictures_and_is_never_played(tmp_path):
    data = golden.union_jack_png()
    rig = PortalRig(uploads=portal_uploads.UploadManager(tmp_path / "uploads"))
    try:
        session = rig.server.login("127.0.0.1", PIN, "Host")
        call = _upload_picture(rig, session, data)
        pool = call("GET", "/api/pool?kind=pictures&q=union%20jack")
        assert pool["counts"] == {"video": 0, "music": 0, "pictures": 1, "other": 0}
        [item] = pool["items"]
        assert (item["title"], item["kind"], item["state"], item["size"]) == (
            golden.PICTURE_NAME, "pictures", "ready", len(data))
        assert golden.clean_text(item["title"]) and item["storage_only"] is True
        assert str(tmp_path) not in json.dumps(pool) and "://" not in json.dumps(pool["items"])
        for other in ("video", "music", "other"):
            assert call("GET", f"/api/pool?kind={other}")["items"] == []
        [stored] = (tmp_path / "uploads").glob("*.png")
        assert stored.read_bytes() == data
        token, csrf, _ = session
        status, _, _ = rig.request("POST", "/api/pool", {"action": "play", "id": item["id"]},
                                   cookie=f"sc_portal_session={token}", csrf=csrf,
                                   origin=f"http://{rig.host}")
        assert status == 422 and not [c for c in rig.calls if c[0] == "queue_add"]
    finally:
        rig.close()
