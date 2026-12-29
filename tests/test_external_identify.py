"""Typed title for an unrecognised external stream (#4241): search, confirm, show.

Catalogue answers are canned; every generated URL must still pass the pinned
catalogue allowlist. The journey runs in real Chromium against a loopback room.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import catalogue_https
import external_identify
from headless_external import ExternalPlayback
from test_portal import decode, login
from test_sender_companion import MIRROR, _live_shows, journey, room  # noqa: F401 - fixtures

FILMS = {"results": [
    {"kind": "feature-movie", "trackName": "Field of Dreams", "releaseDate": "1989-05-05T07:00:00Z",
     "trackTimeMillis": 6412000},
    {"kind": "feature-movie", "trackName": "Field of Dreams 2: Lockout", "releaseDate": "2011-01-01T08:00:00Z",
     "trackTimeMillis": 5400000},
    {"kind": "feature-movie", "trackName": "Dreams", "releaseDate": "1990-05-11T07:00:00Z"},
    {"kind": "song", "trackName": "Field of Dreams", "releaseDate": "2001-01-01T00:00:00Z"},
]}
SHOWS = [
    {"show": {"id": 1255, "name": "Curb Your Enthusiasm", "premiered": "2000-10-15", "averageRuntime": 30,
              "image": {"original": "https://static.tvmaze.com/uploads/images/original_untouched/1/2.jpg"}}},
    {"show": {"id": 9, "name": "Unrelated Programme", "premiered": "2010-01-01"}},
]
EPISODE = {"season": 5, "number": 9, "name": "The Korean Bookie", "runtime": 28}


def catalogue(url):
    catalogue_https.endpoint(url)  # only allowlisted catalogue routes are ever requested
    if url.startswith("https://itunes.apple.com/search?"):
        return FILMS
    if "/episodebynumber?" in url:
        return EPISODE if "/shows/1255/" in url else None
    return SHOWS if "q=curb" in url.lower() else []


@pytest.mark.parametrize("typed,expected", [
    ("Field of Dreams", ("Field of Dreams", None, None, None)),
    ("  field of dreams (1989) ", ("field of dreams", 1989, None, None)),
    ("Field of Dreams 1989", ("Field of Dreams", 1989, None, None)),
    ("curb your enthusiasm s05e09", ("curb your enthusiasm", None, 5, 9)),
    ("2001", ("2001", None, None, None)),
])
def test_parse_reads_title_year_and_episode(typed, expected):
    assert external_identify.parse(typed) == expected


@pytest.mark.parametrize("typed", ["", " ", "x", None, 7, "a" * 121, "Show S01E00", "//@@::"])
def test_parse_refuses_text_with_nothing_to_search(typed):
    assert external_identify.parse(typed) is None


def test_film_candidates_rank_the_exact_title_first_and_tolerate_a_typo():
    found = external_identify.candidates("field of dreams", catalogue)
    assert [c["label"] for c in found] == ["Movie: Field of Dreams (1989)", "Movie: Field of Dreams 2: Lockout (2011)"]
    assert found[0]["runtime"] == 6412.0 and found[0]["query"] == ("film", "field of dreams", 1989, 0)
    assert external_identify.candidates("feild of dreems", catalogue)[0]["label"] == "Movie: Field of Dreams (1989)"
    assert external_identify.candidates("field of dreams 2011", catalogue)[0]["year"] == 2011  # a typed year decides
    assert external_identify.candidates("zzzz qqqq", catalogue) == []


def test_episode_and_series_candidates_come_from_the_tv_catalogue():
    episode = external_identify.candidates("Curb Your Enthusiasm S05E09", catalogue)
    assert [c["label"] for c in episode] == ["Episode: Curb Your Enthusiasm S05E09 – The Korean Bookie"]
    assert episode[0]["runtime"] == 28 * 60
    assert episode[0]["query"] == ("episode", "curb your enthusiasm (2000)", 5, 9)
    series = external_identify.candidates("curb your enthusiasm", catalogue)[0]
    assert series["label"] == "TV series: Curb Your Enthusiasm (2000)" and series["runtime"] == 1800
    assert series["artwork"].startswith("https://static.tvmaze.com/")


def test_a_failing_or_cancelled_catalogue_yields_no_guess():
    def broken(_url):
        raise OSError("offline")

    assert external_identify.candidates("field of dreams", broken) == []
    assert external_identify.candidates("field of dreams", catalogue, lambda: True) == []


def _model(now):
    model = ExternalPlayback(clock=lambda: now[0], cfg=lambda: {
        "external_duration_lookup": False, "external_title_duration_lookup": False})
    model.observe("Living Room TV", {**MIRROR, "current_time": 409}, ours=False)
    return model


def test_confirmed_identity_gives_title_length_and_an_estimated_playhead_for_this_stream_only():
    now = [100.0]
    model = _model(now)
    view = model.snapshot()
    assert view["needs_identity"] and not view["identified"] and view["title"] == "Title unavailable"
    session = model.identity_session()
    assert not model.confirm_identity("other", "X", None, 60.0)
    assert model.confirm_identity(session, "Field of Dreams", ("film", "field of dreams", 1989, 0), 6412.0)
    view = model.snapshot()
    assert (view["title"], view["duration"], view["duration_label"]) == ("Field of Dreams", 6412.0, "1:46:52 (estimated)")
    assert view["catalogue_identity"] == ("film", "field of dreams", 1989, 0)
    assert view["identified"] and not view["needs_identity"] and view["can_seek"] is False
    assert view["duration_provenance"] == "provider" and view["position"] == 409  # counted from the cast start
    now[0] += 10
    assert model.snapshot()["position"] == 419

    assert model.confirm_identity(session, "Field of Dreams", None, 6412.0, position=3750)  # "now at 1:02:30"
    assert model.snapshot()["position"] == 3750
    now[0] += 5
    assert model.snapshot()["position"] == 3755
    now[0] += 7000
    assert model.snapshot()["position"] == 6412.0  # never past the end

    model.forget_identity()
    assert model.snapshot()["needs_identity"] and model.snapshot()["title"] == "Title unavailable"
    assert model.confirm_identity(session, "Field of Dreams", None, 6412.0)
    model.observe("Living Room TV", {**MIRROR, "receiver_session_id": "session-b"}, ours=False)
    view = model.snapshot()
    assert view["title"] == "Title unavailable" and view["needs_identity"]  # another cast starts clean


def test_recognised_streams_and_paired_tabs_are_never_asked():
    model = ExternalPlayback(cfg=lambda: {"external_duration_lookup": False,
                                          "external_title_duration_lookup": False})
    model.observe("TV", {"player_state": "PLAYING", "title": "Almost Famous (2000)", "current_time": 4,
                         "display_name": "Default Media Receiver", "duration": 7300,
                         "media_session_id": 3}, ours=False)
    assert not model.snapshot()["needs_identity"]
    model.observe("TV", MIRROR, ours=False)
    assert model.snapshot()["needs_identity"]
    token = model.bind_sender()
    assert model.report_sender(token, 1, {"title": "Shared tab", "duration": 60, "position": 1,
                                          "paused": False, "rate": 1})
    assert not model.snapshot()["needs_identity"]


def _call(room, path, body, cookie, csrf):  # noqa: F811
    status, raw, _ = room.rig.request("POST", path, body, cookie=cookie, csrf=csrf,
                                      origin=f"http://{room.rig.host}")
    return status, decode(raw)


def test_routes_search_confirm_and_forget_only_what_the_catalogue_returned(room):  # noqa: F811
    server = room.rig.server
    server.request_limiter.retry_after = lambda *_args: 0.0  # this case is not about the rate limit
    searched = []
    server.external_identify_search = lambda text: searched.append(text) or external_identify.candidates(text, catalogue)
    _, joined, cookie = login(room.rig)
    csrf = joined["csrf"]
    assert _call(room, "/api/external/identify", {"query": "field of dreams"}, cookie, "wrong")[0] == 403
    status, data = _call(room, "/api/external/identify", {"query": "field of dreams"}, cookie, csrf)
    assert (status, data["code"]) == (409, "portal.external_none") and not searched  # nothing playing: no lookup

    room.model.observe("Living Room TV", MIRROR, ours=False)
    assert _call(room, "/api/external/identify", {"query": "x"}, cookie, csrf)[0] == 400
    room.cfg["external_title_duration_lookup"] = False
    status, data = _call(room, "/api/external/identify", {"query": "field of dreams"}, cookie, csrf)
    assert (status, data["code"]) == (403, "portal.external_lookup_off") and not searched  # owner's switch wins
    room.cfg.clear()
    status, data = _call(room, "/api/external/identify", {"query": "zzzz qqqq"}, cookie, csrf)
    assert (status, data["code"]) == (404, "portal.external_no_match")
    assert _call(room, "/api/external/confirm", {"choice": 0}, cookie, csrf)[0] == 409  # nothing to confirm

    status, data = _call(room, "/api/external/identify", {"query": "field of dreams"}, cookie, csrf)
    assert status == 200 and data["candidates"][0] == {
        "label": "Movie: Field of Dreams (1989)", "kind": "film", "title": "Field of Dreams",
        "year": 1989, "runtime": 6412.0}
    for bad in ({"choice": 9}, {"choice": "0"}, {"choice": 0, "position": -1}, {"choice": 0, "position": "1"}):
        assert _call(room, "/api/external/confirm", bad, cookie, csrf)[0] in (400, 409), bad
    assert room.model.snapshot()["title"] == "Title unavailable"
    assert _call(room, "/api/external/confirm", {"choice": 0, "position": 3750}, cookie, csrf)[0] == 200
    view = room.model.snapshot()
    assert view["title"] == "Field of Dreams" and view["duration"] == 6412.0 and 3750 <= view["position"] < 3760
    assert _call(room, "/api/external/confirm", {"choice": 0}, cookie, csrf)[0] == 409  # one use
    assert _call(room, "/api/external/forget", {}, cookie, csrf)[0] == 200
    assert room.model.snapshot()["needs_identity"]

    _call(room, "/api/external/identify", {"query": "field of dreams"}, cookie, csrf)
    room.model.observe("Living Room TV", {**MIRROR, "receiver_session_id": "session-b"}, ours=False)
    status, data = _call(room, "/api/external/confirm", {"choice": 0}, cookie, csrf)
    assert (status, data["code"]) == (409, "portal.external_changed")  # a new cast never inherits the answer
    assert room.model.snapshot()["title"] == "Title unavailable"


def test_live_box_asks_proposes_and_applies_the_confirmed_film(journey):  # noqa: F811
    from playwright.sync_api import expect
    live, room = journey.live, journey.room  # noqa: F811
    room.rig.server.external_identify_search = lambda text: external_identify.candidates(text, catalogue)
    expect(live.locator("#identifyBox")).to_be_hidden()  # nothing unrecognised is playing yet
    room.model.observe("Living Room TV", MIRROR, ours=False)
    live.evaluate("refresh()")
    expect(live.locator("#identifyBox")).to_be_visible()
    live.evaluate("window.identifyJourney = document.querySelector('#playback')")

    live.locator("#identifyTitle").fill("field of dreams")
    live.locator("#identifyTitle").press("Enter")
    expect(live.locator("#identifyLabel")).to_have_text("Movie: Field of Dreams (1989)?")
    expect(live.locator("#identifyLength")).to_have_text("1:46:52")
    expect(live.locator("#identifyBox")).to_be_hidden()
    live.evaluate("refresh()")  # a status update must not disturb the question
    expect(live.locator("#identifyLabel")).to_have_text("Movie: Field of Dreams (1989)?")
    live.locator("#identifyNo").click()
    expect(live.locator("#identifyLabel")).to_have_text("Movie: Field of Dreams 2: Lockout (2011)?")
    live.locator("#identifyNo").click()
    expect(live.locator("#identifyStatus")).to_have_text("No other match. Check the spelling, or add the year.")
    expect(live.locator("#identifyBox")).to_be_visible()
    assert room.model.snapshot()["title"] == "Title unavailable"  # nothing applied without a Yes

    live.locator("#identifyFind").click()
    expect(live.locator("#identifyLabel")).to_have_text("Movie: Field of Dreams (1989)?")
    live.locator("#identifyAt").fill("soon")
    live.locator("#identifyYes").click()
    expect(live.locator("#identifyStatus")).to_have_text("Write the time like 1:02:30.")
    live.locator("#identifyAt").fill("1:02:30")
    live.locator("#identifyYes").click()
    expect(live.locator("#title")).to_have_text("Field of Dreams")
    expect(live.locator("#duration")).to_have_text("1:46:52 (estimated)")
    assert live.locator("#elapsed").text_content().startswith("1:02:3")
    expect(live.locator("#identifyBox")).to_be_hidden()
    expect(live.locator("#identifyGuess")).to_be_hidden()
    expect(live.locator("#identifyDone")).to_be_visible()
    assert live.locator("#seek").is_hidden()  # an estimate never grants seeking
    assert room.model.snapshot()["catalogue_identity"] == ("film", "field of dreams", 1989, 0)

    live.locator("#identifyForget").click()
    expect(live.locator("#title")).to_have_text("External Stream")
    expect(live.locator("#identifyBox")).to_be_visible()
    expect(live.locator("#identifyDone")).to_be_hidden()
    assert live.evaluate("window.identifyJourney === document.querySelector('#playback')")  # no reload
    assert not room.actions  # and no receiver command


def test_bare_title_retries_gb_when_default_storefront_has_no_exact_match():
    calls = []

    def regional(url):
        catalogue_https.endpoint(url)
        calls.append(url)
        if "api.tvmaze.com" in url:
            return []
        if "country=GB" in url:
            return {"results": [
                {"kind": "feature-movie", "trackName": "Heaven Can Wait",
                 "trackId": 101, "releaseDate": "1978-06-28", "trackTimeMillis": 6060000},
                {"kind": "feature-movie", "trackName": "Heaven Can Wait",
                 "trackId": 102, "releaseDate": "1943-08-11", "trackTimeMillis": 6720000},
            ]}
        return {"results": []}

    found = external_identify.candidates("heaven can wait", regional)
    assert {row["year"] for row in found} == {1943, 1978}
    assert len(calls) == 3
    assert external_identify.candidates("Heaven Can Wait 1943", regional)[0]["year"] == 1943


def test_default_storefront_exact_match_avoids_unnecessary_retry():
    calls = []

    def observed(url):
        calls.append(url)
        return catalogue(url)

    assert external_identify.candidates("Field of Dreams", observed)[0]["year"] == 1989
    assert not any("country=GB" in url for url in calls)


def test_unavailable_catalogue_is_not_a_no_match_and_invalidates_previous_choices(room, monkeypatch):  # noqa: F811
    import portal_external_identify

    server = room.rig.server
    server.request_limiter.retry_after = lambda *_args: 0.0
    _, joined, cookie = login(room.rig)
    csrf = joined["csrf"]
    room.model.observe("Living Room TV", MIRROR, ours=False)
    monkeypatch.setattr(portal_external_identify, "_fetcher", lambda *_: catalogue)
    assert _call(room, "/api/external/identify", {"query": "Field of Dreams"}, cookie, csrf)[0] == 200

    def offline(_url):
        raise OSError("simulated offline")

    monkeypatch.setattr(portal_external_identify, "_fetcher", lambda *_: offline)
    status, data = _call(room, "/api/external/identify", {"query": "Heaven Can Wait"}, cookie, csrf)
    assert (status, data["code"]) == (503, "portal.external_lookup_unavailable")
    assert _call(room, "/api/external/confirm", {"choice": 0}, cookie, csrf)[0] == 409
    assert room.model.snapshot()["title"] == "Title unavailable"

    monkeypatch.setattr(portal_external_identify, "_fetcher",
                        lambda *_: lambda url: {"results": []} if "itunes.apple.com" in url else [])
    status, data = _call(room, "/api/external/identify", {"query": "No such title"}, cookie, csrf)
    assert (status, data["code"]) == (404, "portal.external_no_match")



def test_mirror_card_shrinks_art_and_displays_all_ranked_matches(journey):  # noqa: F811
    from playwright.sync_api import expect
    live, room = journey.live, journey.room  # noqa: F811
    room.rig.server.external_identify_search = lambda text: external_identify.candidates(text, catalogue)
    room.model.observe("Living Room TV", MIRROR, ours=False)
    live.evaluate("refresh()")
    expect(live.locator("#playback")).to_have_attribute("data-mirror", "true")
    expect(live.locator("#title")).to_have_text("External Stream")
    for width in (1440, 390):
        live.set_viewport_size({"width": width, "height": 900})
        geometry = live.locator("#livePoster").evaluate("""e => {
            const p=e.getBoundingClientRect(), mark=e.querySelector('.lp-brand-mark svg').getBoundingClientRect();
            return {width:p.width,height:p.height,markHeight:mark.height,
                    contained:mark.top>=p.top+3&&mark.bottom<=p.bottom-3&&mark.left>=p.left&&mark.right<=p.right};
        }""")
        assert 80 <= geometry["width"] <= 145 and geometry["height"] >= 56, geometry
        assert geometry["markHeight"] >= 28 and geometry["contained"], geometry
    live.set_viewport_size({"width": 1440, "height": 900})
    live.locator("#identifyTitle").fill("Field of Dreams")
    live.locator("#identifyTitle").press("Enter")
    matches = live.locator("#identifyChoices button")
    expect(matches).to_have_count(2)
    expect(matches.nth(0)).to_contain_text("Field of Dreams (1989)")
    expect(matches.nth(1)).to_contain_text("Field of Dreams 2: Lockout (2011)")
    matches.nth(1).click()
    expect(matches.nth(1)).to_have_attribute("aria-pressed", "true")
    expect(live.locator("#identifyLabel")).to_have_text("Movie: Field of Dreams 2: Lockout (2011)?")
    live.locator("#identifyYes").click()
    expect(live.locator("#title")).to_have_text("Field of Dreams 2: Lockout")
    assert not room.actions
    room.model.observe("Living Room TV", {"player_state": "PLAYING", "title": "Different film",
                        "display_name": "Default Media Receiver", "media_session_id": 2}, ours=False)
    live.evaluate("refresh()")
    expect(live.locator("#playback")).to_have_attribute("data-mirror", "false")



def test_mirror_cast_elapsed_is_independent_of_confirmed_source_position():
    now = [100.0]
    model = _model(now)
    assert model.snapshot()["cast_elapsed"] == 409
    session = model.identity_session()
    assert model.confirm_identity(session, "Field of Dreams", None, 6412.0, position=3750)
    view = model.snapshot()
    assert view["cast_elapsed"] == 409 and view["position"] == 3750
    assert view["manual_position_explicit"] is True
    now[0] += 5
    view = model.snapshot()
    assert view["cast_elapsed"] == 414 and view["position"] == 3755
    assert model.confirm_identity(session, "Field of Dreams", None, 6412.0)
    assert model.snapshot()["manual_position_explicit"] is False
    model.observe("Living Room TV", {**MIRROR, "receiver_session_id": "session-b"}, ours=False)
    assert not model.snapshot().get("manual_position_explicit")


def test_opaque_mirror_clock_labels_do_not_claim_film_position(journey):  # noqa: F811
    from playwright.sync_api import expect
    live, room = journey.live, journey.room  # noqa: F811
    room.model.observe("Living Room TV", MIRROR, ours=False)
    live.evaluate("refresh()")
    expect(live.locator("#timelineStartLabel")).to_have_text("Cast elapsed")
    expect(live.locator("#timelineDurationLabel")).to_have_text("Media duration")
    expect(live.locator("#duration")).to_have_text("Unknown")
    expect(live.locator("#elapsed")).to_be_hidden()
    expect(live.locator("#progress")).to_be_hidden()
    session = room.model.identity_session()
    assert room.model.confirm_identity(session, "Field of Dreams", None, 6412.0, position=3750)
    live.evaluate("refresh()")
    expect(live.locator("#timelinePositionLabel")).to_have_text("Estimated position")
    expect(live.locator("#elapsed")).to_be_visible()
    expect(live.locator("#progress")).to_be_visible()
    expect(live.locator("#seek")).to_be_hidden()
    assert live.locator("#progress").evaluate("e => e.max === 6412 && e.value >= 3750")
    expect(live.locator("#progress")).to_have_attribute("title", "Estimated film position, based on your supplied time; read only.")
    assert not room.actions



_ART = "https://is1-ssl.mzstatic.com/image/thumb/Video123/v4/aa/bb/cc/film.jpg/100x100bb.jpg"
_FILM = {"label": "Movie: Heaven Can Wait (1978)", "kind": "film", "title": "Heaven Can Wait",
         "year": 1978, "runtime": 6060.0, "provider": "Apple", "provider_id": 123,
         "query": ("film", "heaven can wait", 1978, 0), "artwork": _ART}


def test_ranked_artwork_receipt_is_private_and_expires_on_new_cast(room, monkeypatch):  # noqa: F811
    import portal_catalogue_art
    from portal_cover import Art

    server = room.rig.server
    server.request_limiter.retry_after = lambda *_args: 0.0
    server.external_identify_search = lambda _text: [_FILM]
    calls = []

    def fetch(url, _provider, cancelled):
        assert not cancelled()
        calls.append(url)
        return Art(b"\xff\xd8\xfffixture", "image/jpeg")

    monkeypatch.setattr(portal_catalogue_art, "candidate_art", fetch)
    _, joined, cookie = login(room.rig)
    csrf = joined["csrf"]
    _, _, other = login(room.rig, name="Other")
    room.model.observe("Living Room TV", MIRROR, ours=False)
    status, data = _call(room, "/api/external/identify", {"query": "Heaven Can Wait"}, cookie, csrf)
    assert status == 200
    receipt = data["candidates"][0]["artwork"]
    assert receipt.startswith("/api/external/artwork?token=") and "mzstatic" not in receipt
    status, raw, _ = room.rig.request("GET", receipt, cookie=cookie)
    assert status == 200 and raw == b"\xff\xd8\xfffixture" and calls == [_ART]
    assert room.rig.request("GET", receipt, cookie=other)[0] == 404
    assert room.rig.request("GET", receipt)[0] in (401, 403)
    assert room.rig.request("GET", "/api/external/artwork?url=http://localhost", cookie=cookie)[0] == 400
    room.model.observe("Living Room TV", {**MIRROR, "receiver_session_id": "other-cast"}, ours=False)
    assert room.rig.request("GET", receipt, cookie=cookie)[0] == 404 and calls == [_ART]


def test_confirmed_match_is_shared_across_casts_without_auto_guessing(room):  # noqa: F811
    server = room.rig.server
    server.request_limiter.retry_after = lambda *_args: 0.0
    server.external_identify_search = lambda _text: [_FILM]
    _, joined, cookie = login(room.rig)
    csrf = joined["csrf"]
    room.model.observe("Living Room TV", MIRROR, ours=False)
    assert _call(room, "/api/external/identify", {"query": "Heaven Can Wait"}, cookie, csrf)[0] == 200
    assert _call(room, "/api/external/confirm", {"choice": 0}, cookie, csrf)[0] == 200
    room.model.observe("Living Room TV", {**MIRROR, "receiver_session_id": "second-cast"}, ours=False)
    assert room.model.snapshot()["title"] == "Title unavailable"
    server.external_identify_search = lambda _text: []
    _, second, other = login(room.rig, name="Other")
    status, data = _call(room, "/api/external/identify", {"query": "heaven can wait"}, other, second["csrf"])
    assert status == 200 and data["candidates"][0]["remembered"] is True
    assert data["candidates"][0]["year"] == 1978
    assert room.model.snapshot()["title"] == "Title unavailable"
    assert _call(room, "/api/external/confirm", {"choice": 0}, other, second["csrf"])[0] == 200
    assert room.model.snapshot()["title"] == "Heaven Can Wait"
    assert _call(room, "/api/external/forget", {}, other, second["csrf"])[0] == 200
    assert server.external_matches.find("heaven can wait") is None


def test_sender_catalogue_enrichment_is_single_flight_and_keeps_source_clock(monkeypatch):
    import link_acquisition
    jobs = []
    calls = []

    def submit(work, *, done):
        jobs.append((work, done))
        return True

    def metadata(query, cancelled, *, provider=None):
        assert not cancelled()
        calls.append(query)
        return {**_FILM, "confidence": 0.99, "match_basis": "exact_title_year_unique"}

    monkeypatch.setattr(link_acquisition, "catalogue_title_metadata", metadata)
    model = ExternalPlayback(cfg=lambda: {"external_duration_lookup": False,
                                          "external_title_duration_lookup": True},
                             submit=submit)
    model.observe("TV", MIRROR, ours=False)
    token = model.bind_sender()
    report = {"title": "Heaven Can Wait (1978)", "duration": 6100, "position": 300,
              "paused": True, "rate": 1}
    assert model.report_sender(token, 1, report)
    assert model.report_sender(token, 2, report)
    assert len(jobs) == 1
    work, done = jobs.pop()
    work()
    done()
    view = model.snapshot()
    assert view["rich_metadata"]["provider_id"] == 123
    assert view["duration"] == 6100 and view["position"] == 300 and not view["can_seek"]
    assert len(calls) == 1
    assert model.report_sender(token, 3, {**report, "title": "Other film (2001)"})
    work, done = jobs.pop()
    model.revoke_sender(token)
    work()
    done()
    assert not model.snapshot().get("rich_metadata")


def test_sender_manual_correction_is_fenced_to_title_and_never_overrides_source_clock():
    model = ExternalPlayback(cfg=lambda: {"external_duration_lookup": False,
                                          "external_title_duration_lookup": False})
    model.observe("TV", MIRROR, ours=False)
    token = model.bind_sender()
    report = {"title": "Shared title", "duration": 6100, "position": 300,
              "paused": True, "rate": 1}
    assert model.report_sender(token, 1, report)
    session = model.identity_session()
    assert model.confirm_identity(session, _FILM["title"], _FILM["query"], _FILM["runtime"], position=2000)
    view = model.snapshot()
    assert view["title"] == "Heaven Can Wait" and view["manual_identified"]
    assert view["position"] == 300 and view["duration"] == 6100 and not view["can_seek"]
    assert model.report_sender(token, 2, {**report, "title": "Another title"})
    assert not model.confirm_identity(session, "Stale title", None, 60)
    assert model.snapshot()["title"] == "Another title"


def test_ranked_candidate_artwork_is_rendered_as_same_origin_image(journey, monkeypatch):  # noqa: F811
    import base64
    import portal_catalogue_art
    from portal_cover import Art
    from playwright.sync_api import expect

    live, room = journey.live, journey.room  # noqa: F811
    data = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j2ioAAAAASUVORK5CYII=")
    monkeypatch.setattr(portal_catalogue_art, "candidate_art", lambda *_: Art(data, "image/png"))
    room.rig.server.external_identify_search = lambda _text: [_FILM]
    room.model.observe("Living Room TV", MIRROR, ours=False)
    live.evaluate("refresh()")
    live.locator("#identifyTitle").fill("Heaven Can Wait")
    live.locator("#identifyTitle").press("Enter")
    image = live.locator("#identifyChoices img")
    expect(image).to_be_visible()
    assert image.get_attribute("src").startswith("/api/external/artwork?token=")
    live.wait_for_function("() => document.querySelector('#identifyChoices img')?.naturalWidth > 0")
    expect(live.locator("#identifyChoices button")).to_contain_text("Heaven Can Wait (1978)")
    assert not room.actions


def test_catalogue_duration_fallback_never_invents_source_position():
    model = ExternalPlayback(cfg=lambda: {"external_duration_lookup": False,
                                          "external_title_duration_lookup": False})
    model.observe("TV", MIRROR, ours=False)
    token = model.bind_sender()
    report = {"title": "Heaven Can Wait (1978)", "duration": None, "position": 300,
              "paused": True, "rate": 1}
    assert model.report_sender(token, 1, report)
    assert model.confirm_identity(model.identity_session(), _FILM["title"], _FILM["query"], _FILM["runtime"])
    view = model.snapshot()
    assert view["duration"] == 6060 and view["duration_catalogue_estimate"]
    assert view["source_position_known"] and view["position"] == 300 and not view["can_seek"]
    assert model.report_sender(token, 2, {**report, "position": None})
    view = model.snapshot()
    assert view["duration"] == 6060 and view["position"] is None and not view["source_position_known"]
    assert model.report_sender(token, 3, {**report, "position": 6200})
    view = model.snapshot()
    assert view["duration"] is None and view["position"] == 6200 and view["catalogue_runtime"] == 6060
    assert model.report_sender(token, 4, {**report, "position": 6200, "duration": 6300})
    view = model.snapshot()
    assert view["duration"] == 6300 and not view.get("duration_catalogue_estimate")
