"""Edge pins for the first-paint helpers (#4000): provisional length, remembered
lengths, known duration precedence, generic-title detection and title choice."""
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import cast_first_paint as fp  # noqa: E402

DAY = 24 * 3600.0


def test_provisional_length_accepts_only_a_plausible_number():
    assert fp.provisional_seconds(90) == 90.0 and fp.provisional_seconds(0.001) == 0.001
    assert fp.provisional_seconds(7 * DAY) == 7 * DAY
    assert fp.provisional_seconds(7 * DAY + 0.01) is None
    assert fp.provisional_seconds(6.5 * DAY) == 6.5 * DAY
    assert fp.provisional_seconds(0) is None and fp.provisional_seconds(-5) is None
    assert fp.provisional_seconds(float("nan")) is None and fp.provisional_seconds(float("inf")) is None
    assert fp.provisional_seconds(1e12) is None and fp.provisional_seconds(-1e12) is None
    for junk in (True, "90", None, [90], 3 + 0j):
        assert fp.provisional_seconds(junk) is None, junk


def test_provisional_length_is_rounded_to_milliseconds():
    assert fp.provisional_seconds(1.23456) == 1.235
    assert fp.provisional_seconds(10.0004) == 10.0


def test_remembered_upload_lengths_are_bounded_and_oldest_first():
    server = SimpleNamespace()
    for n in range(64):
        fp.remember_upload(server, f"u{n}", 10 + n)
    assert len(server.provisional_durations) == 64 and fp.upload_seconds(server, "u0") == 10.0
    fp.remember_upload(server, "new", 5)
    assert len(server.provisional_durations) == 64
    assert fp.upload_seconds(server, "u0") is None and fp.upload_seconds(server, "u1") == 11.0
    assert fp.upload_seconds(server, "new") == 5.0
    fp.remember_upload(server, "u1", 99)          # re-put moves it to newest
    fp.remember_upload(server, "newer", 6)
    assert fp.upload_seconds(server, "u1") == 99.0 and fp.upload_seconds(server, "u2") is None


def test_invalid_upload_hints_are_dropped():
    server = SimpleNamespace()
    fp.remember_upload(server, "a", -1)
    fp.remember_upload(server, "", 10)
    fp.remember_upload(server, None, 10)
    fp.remember_upload(server, 5, 10)
    assert not getattr(server, "provisional_durations", None)
    assert fp.upload_seconds(server, "a") is None and fp.upload_seconds(SimpleNamespace(), "a") is None
    server.provisional_durations = {"a": 3.0}
    assert fp.upload_seconds(server, "a") == 3.0 and fp.upload_seconds(server, None) is None
    assert fp.upload_seconds(server, ["a"]) is None  # unhashable ids are never looked up
    server.provisional_durations = "broken"
    fp.remember_upload(server, "b", 7)
    assert server.provisional_durations == {"b": 7.0}


def test_noted_path_lengths_are_stringified_and_invalid_ones_dropped():
    host = SimpleNamespace()
    fp.note(host, "/m/a.mkv", 0)
    assert not hasattr(host, "_portal_provisional_durations")
    fp.note(host, Path("/m/a.mkv"), 120)
    assert host._portal_provisional_durations == {"/m/a.mkv": 120.0}


def test_known_duration_prefers_the_hosts_own_probe():
    host = SimpleNamespace(queue_durations={"/m/a": 60.0}, _portal_provisional_durations={"/m/a": 99.0})
    assert fp.known_duration(host, "/m/a") == (60.0, False)
    crawler = SimpleNamespace(status=lambda key: {"duration": 70.0})
    host = SimpleNamespace(queue_durations={}, _queue_crawler=crawler, _portal_provisional_durations={"/m/a": 99.0})
    assert fp.known_duration(host, "/m/a") == (70.0, False)
    host = SimpleNamespace(queue_durations={"/m/a": 0}, _queue_crawler=SimpleNamespace(status=lambda key: None),
                           _portal_provisional_durations={"/m/a": 99.0})
    assert fp.known_duration(host, "/m/a") == (99.0, True)
    assert fp.known_duration(SimpleNamespace(), "/m/a") == (0.0, False)
    assert fp.known_duration(SimpleNamespace(_portal_provisional_durations={"/m/b": 1.0}), "/m/a") == (0.0, False)


def test_a_non_finite_or_non_numeric_probe_falls_back_to_the_provisional_length():
    for bad in (float("nan"), float("inf"), "60", -3.0):
        host = SimpleNamespace(queue_durations={"/m/a": bad}, _portal_provisional_durations={"/m/a": 5.0})
        assert fp.known_duration(host, "/m/a") == (5.0, True), bad
    host = SimpleNamespace(queue_durations={"/m/a": 61}, _portal_provisional_durations={})
    assert fp.known_duration(host, "/m/a") == (61.0, False)


def test_generic_titles_are_only_receiver_and_app_names():
    for generic in ("", "   ", None, 5, "Default Media Receiver", "  STYLED media receiver ",
                    "Media Receiver", "SmoothCast"):
        assert fp.is_generic(generic), generic
    for real in ("Untitled", "Unknown", "Film", "Default Media Receiver 2"):
        assert not fp.is_generic(real), real
    assert fp.is_generic("Living Room TV", "living room tv") and fp.is_generic(" my tv ", " My TV ")
    assert not fp.is_generic("Living Room TV", "Kitchen") and not fp.is_generic("Film", "", None, 5)
    assert fp.is_generic("Film", "") is False


def test_title_precedence_and_generic_names_never_win():
    choose = fp.choose_title
    assert choose(" Ours ", "Theirs", own=True) == "Ours"
    assert choose("Ours", " Theirs ", own=False) == "Theirs"
    assert choose("Default Media Receiver", "Theirs", own=True) == "Theirs"
    assert choose("Ours", "Styled Media Receiver", own=False) == "Ours"
    assert choose("", "", own=True) == "" and choose(None, None, own=False) == ""
    assert choose("Ours", None, own=False) == "Ours" and choose(None, "Theirs", own=True) == "Theirs"
    assert choose("Lounge", "Theirs", own=True, names=("lounge",)) == "Theirs"
    assert choose("Ours", "Lounge", own=False, names=("lounge",)) == "Ours"
    assert choose("Lounge", "Lounge", own=True, names=("lounge",)) == ""


def test_the_starting_cover_is_an_absolute_existing_regular_non_partial_file(tmp_path, monkeypatch):
    film = tmp_path / "film.mkv"
    film.write_bytes(b"x")
    assert fp.starting_cover_path(str(film)) == film
    monkeypatch.chdir(tmp_path)
    assert fp.starting_cover_path("film.mkv") is None and fp.starting_cover_path("") is None
    assert fp.starting_cover_path(None) is None and fp.starting_cover_path(film) is None
    assert fp.starting_cover_path(str(tmp_path / "gone.mkv")) is None and fp.starting_cover_path(str(tmp_path)) is None
    partial = tmp_path / "up.PARTIAL"
    partial.write_bytes(b"x")
    assert fp.starting_cover_path(str(partial)) is None
    link = tmp_path / "link.mkv"
    link.symlink_to(film)
    assert fp.starting_cover_path(str(link)) is None
