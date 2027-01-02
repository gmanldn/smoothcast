"""The hosted check of the real download tells a wrong answer from no connection (#10881)."""
from __future__ import annotations

import ssl

import pytest

from scripts.ci import fetch_link_tools as check

HTTPS = check.catalogue_https._PinnedHTTPS


@pytest.fixture
def github(monkeypatch, tmp_path):
    """Changeable: what each fetch does, and what a connection does."""
    does = {"fetch": None, "connect": None, "asked": []}

    def fetch(name):
        does["asked"].append(name)
        if does["fetch"] and name == "slirp4netns":
            raise check.link_tools.FetchError(f"no {name}") from does["fetch"]
        (tmp_path / name).write_bytes(b"program")
        return str(tmp_path / name)

    def connect(_self):
        if does["connect"]:
            raise does["connect"]
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(check.link_tools, "fetch", fetch)
    monkeypatch.setattr(HTTPS, "connect", connect)
    monkeypatch.setattr(check.time, "sleep", lambda _seconds: None)
    return does


def test_every_program_is_fetched(github, capsys):
    assert check.main() == 0 and github["asked"] == list(check.link_tools.OWN)
    assert "::error" not in capsys.readouterr().out


@pytest.mark.parametrize("connect", [None, ssl.SSLError("certificate")])
def test_a_wrong_answer_fails_as_such(github, capsys, connect):
    github.update(fetch=OSError("the server answered 302"), connect=connect)
    assert check.main() == check.WRONG
    said = capsys.readouterr().out
    assert "no longer gives the pinned file" in said and "answered 302" in said and "not reached" not in said


def test_no_connection_says_that_nothing_was_checked(github, capsys):
    github.update(fetch=OSError("offline"), connect=OSError("no route"))
    assert check.main() == check.NOT_REACHED
    said = capsys.readouterr().out
    assert "GitHub was not reached" in said and "slirp4netns was not checked" in said and "pinned file::" not in said
    assert github["asked"].count("slirp4netns") == check.ATTEMPTS
