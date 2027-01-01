"""Opening a subtitle file from the room page for the film on the TV (Refs #8528)."""
import base64
from types import SimpleNamespace

import pytest

import cast_receiver_subtitles as subs
import paths
from portal_errors import PortalRequestError
import subtitle_open
import subtitle_opened_files

SRT = b"1\n00:00:01,000 --> 00:00:02,000\nHello\n"
FILM = "/films/A.mkv"


@pytest.fixture(autouse=True)
def private(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path)


def b64(data=SRT):
    return base64.b64encode(data).decode()


def kept():
    return sorted(subtitle_open.folder().glob("*")) if subtitle_open.folder().exists() else []


class Port(subs.CastReceiverSubtitlesMixin):
    def preview_media(self, media):
        return object()


def film(folder, name="Film.mkv"):
    path = folder / name
    path.write_bytes(b"x")
    return SimpleNamespace(path=path, subtitle_tracks=[], is_audio_only=False, browser_source=None)


def test_an_opened_file_is_shown_survives_restarts_and_ends_with_the_cast(tmp_path):
    info, port = film(tmp_path), Port()
    media = str(info.path)
    port._subtitle_args(media, info, {"subs": "auto"})
    assert port.subtitle_summary(media)["state"] == "none"
    path = subtitle_open.stage("My film.srt", b64())
    assert port.offer_opened(media, path, "My film.srt")
    assert port.subtitle_summary(media)["state"] == "available"  # offering selects nothing
    assert port.choose_subtitle(media, index=subs.OPENED)
    for _restart in range(2):
        args = port._subtitle_args(media, info, {"subs": "auto"})
        assert args["burn_subs"] is True and args["subs_file"] == path
    assert port.subtitle_summary(media)["showing"] == "Opened: My film.srt"
    port.forget_generated()  # a Stop or a new cast
    assert kept() == []
    assert port._subtitle_args(media, info, {"subs": "auto"})["burn_subs"] is False


def test_a_second_file_replaces_the_first_and_another_film_never_gets_it(tmp_path):
    info, port = film(tmp_path), Port()
    media = str(info.path)
    port._subtitle_args(media, info, {"subs": "auto"})
    first, second = subtitle_open.stage("a.srt", b64()), subtitle_open.stage("b.srt", b64())
    assert port.offer_opened(media, first, "a.srt") and port.offer_opened(media, second, "b.srt")
    assert kept() == [second]
    port.choose_subtitle(media, index=subs.OPENED)
    other = film(tmp_path, "Other.mkv")
    assert port._subtitle_args(str(other.path), other, {"subs": "auto"})["burn_subs"] is False
    assert port.offer_opened(media, second, "b.srt") is False  # no longer the loaded film


def test_names_and_contents_are_checked():
    assert subtitle_open.clean_name("C:\\x\\..\\My <b>film\x07.SRT") == "My bfilm.srt"
    for bad in (None, 3, "film.ass", "film", "srt"):
        with pytest.raises(PortalRequestError):
            subtitle_open.clean_name(bad)
    for bad in (None, "", "not base64!", b64(b"rubbish"), b64(SRT + b"\n2\n00:00:03,000 --> oops\nx")):
        with pytest.raises(PortalRequestError) as refused:
            subtitle_open.stage("a.srt", bad)
        assert refused.value.status == 400
        assert str(refused.value) in (subtitle_open.UNREAD, subtitle_open.UNUSABLE)  # never the checker's own words
    assert kept() == []


def test_a_full_disk_is_not_blamed_on_the_file(monkeypatch):
    def full(**_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(subtitle_open.subtitle_upload.tempfile, "NamedTemporaryFile", full)
    with pytest.raises(PortalRequestError) as refused:
        subtitle_open.stage("a.srt", b64())
    assert (refused.value.status, str(refused.value)) == (507, subtitle_open.UNSAVED)


def room(*, session="now", loading=False, offered=True, accepted=True):
    calls = []
    owner = SimpleNamespace(room=SimpleNamespace(snapshot=lambda: {"playback": {"item": FILM}}),
                            loading=lambda: loading,
                            offer_opened_subtitles=lambda *a: calls.append(a) or offered,
                            handle=lambda *a, **_k: calls.append(a) or {"accepted": accepted})
    return SimpleNamespace(owner=owner, fence=SimpleNamespace(snapshot=lambda: (session, 1, None)),
                           _publish_portal_status=lambda: None, calls=calls)


def test_only_the_film_the_person_saw_is_restarted():
    ask = {"path": "p", "name": "a.srt", "expected_session_id": "now"}
    w = room()
    assert subtitle_open.apply(w, ask) == subtitle_open.OPENED
    assert w.calls == [(FILM, "p", "a.srt"), ("subtitles", {"index": subs.OPENED})]
    assert subtitle_open.apply(room(accepted=False), ask) == subtitle_open.LISTED
    for w, reason in ((room(session="later"), subtitle_open.CHANGED),
                      (room(loading=True), subtitle_open.STARTING),
                      (room(offered=False), subtitle_open.UNSUPPORTED)):
        with pytest.raises(PortalRequestError) as refused:
            subtitle_open.apply(w, ask)
        assert str(refused.value) == reason
        assert not any(call[0] == "subtitles" for call in w.calls)


@pytest.mark.parametrize("status, left", [(409, 0), (504, 1)])
def test_a_refused_file_is_removed_but_one_still_in_flight_is_not(status, left):
    def dispatch(_operation, _payload):
        raise PortalRequestError(status, "no")
    sent = []
    handler = SimpleNamespace(
        _body=lambda max_bytes: {"name": "a.srt", "data": b64(), "expected_session_id": "now"},
        server=SimpleNamespace(dispatch=dispatch), _error=lambda status, _text, code: sent.append(status))
    subtitle_open.respond(handler)
    assert sent == [status] and len(kept()) == left


def test_startup_clears_only_our_leftovers():
    subtitle_open.stage("a.srt", b64())
    mine = subtitle_open.folder() / "notes.txt"
    mine.write_text("keep")
    subtitle_opened_files.sweep()
    assert kept() == [mine]
