"""Deterministic room-local explicit confirmation and persistence contracts (#7921)."""
from __future__ import annotations

from portal_external_memory import ConfirmedMatches, alias

ART = "https://is1-ssl.mzstatic.com/image/thumb/Video123/v4/aa/bb/cc/film.jpg/100x100bb.jpg"
FILM = {"kind": "film", "title": "Heaven Can Wait", "year": 1978, "runtime": 6060.0,
        "provider": "Apple", "provider_id": 123, "artwork": ART,
        "query": ("film", "heaven can wait", 1978, 0)}
QUERY = ("film", "heaven can wait", 1978, 0)


def test_explicit_confirmation_is_ranked_across_restarts_but_never_guessed(tmp_path):
    path = tmp_path / "private" / "confirmed.json"
    store = ConfirmedMatches(path)
    assert store.find("Heaven Can Wait") is None
    assert store.remember("Heaven Can Wait", FILM, "cast-a", store.generation())
    restarted = ConfirmedMatches(path)
    assert restarted.find("  heaven CAN wait ")["year"] == 1978
    assert restarted.find_qualified(QUERY)[0]["provider_id"] == 123
    assert restarted.find_qualified(("film", "heaven can wait", 1943, 0))[0] is None
    assert restarted.find_qualified(("programme", "heaven can wait", 0, 0))[0] is None
    assert restarted.find("Chrome Mirroring") is None


def test_room_rotation_clears_durable_memory_and_rejects_inflight_confirmation(tmp_path):
    path = tmp_path / "private" / "confirmed.json"
    store = ConfirmedMatches(path)
    old = store.generation()
    assert store.remember("Heaven Can Wait", FILM, "cast-a", old)
    store.reset()
    assert not store.remember("Heaven Can Wait", FILM, "cast-a", old)
    assert store.find("Heaven Can Wait") is None
    assert ConfirmedMatches(path).find("Heaven Can Wait") is None


def test_change_removes_only_the_current_confirmed_aliases():
    store = ConfirmedMatches()
    assert store.remember("Heaven Can Wait", FILM, "cast-a", 0)
    store.forget("cast-b")
    assert store.find("Heaven Can Wait")
    store.forget("cast-a")
    assert store.find("Heaven Can Wait") is None
    assert store.find_qualified(QUERY)[0] is None


def test_private_query_and_unqualified_candidate_are_not_persisted():
    store = ConfirmedMatches()
    for text in ("https://private.example/watch?token=secret", "www.private.example", "a=b", "a" * 32):
        assert alias(text) is None
        assert not store.remember(text, FILM, "cast-a", 0)
    assert not store.remember("Heaven Can Wait", {**FILM, "provider_id": None}, "cast-a", 0)
    assert store.find("Heaven Can Wait") is None


def test_memory_drops_non_catalogue_artwork():
    store = ConfirmedMatches()
    assert store.remember("Heaven Can Wait", {**FILM, "artwork": "http://127.0.0.1/private"}, "cast-a", 0)
    assert store.find("Heaven Can Wait")["artwork"] is None


def test_room_reset_does_not_advance_generation_if_private_file_cannot_be_removed(tmp_path, monkeypatch):
    import pytest
    from pathlib import Path

    path = tmp_path / "private" / "confirmed.json"
    store = ConfirmedMatches(path)
    assert store.remember("Heaven Can Wait", FILM, "cast-a", 0)

    def denied(*_args, **_kwargs):
        raise PermissionError("fixture")

    monkeypatch.setattr(Path, "unlink", denied)
    with pytest.raises(PermissionError):
        store.reset()
    assert store.generation() == 0
    assert store.find("Heaven Can Wait")
