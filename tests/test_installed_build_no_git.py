"""An installed (frozen) build never runs git or fetches updates (#533)."""
import subprocess
import sys

import pytest

import update_control


@pytest.fixture
def hostile_frozen(tmp_path, monkeypatch):
    (tmp_path / ".git" / "nested").mkdir(parents=True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.chdir(tmp_path)

    def boom(*a, **k):
        raise AssertionError(f"subprocess attempted: {a}")

    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(subprocess, "Popen", boom)
    return tmp_path


def test_frozen_flag_is_the_install_kind():
    assert update_control.is_installed_build() is False


def test_frozen_refresh_never_pulls(hostile_frozen):
    assert update_control.refresh_checkout(hostile_frozen, enabled=True) is None
    assert update_control.refresh_checkout(hostile_frozen, enabled=True, verify=True) is None


def test_frozen_candidate_never_probes(hostile_frozen):
    assert update_control.find_candidate(hostile_frozen, enabled=True) is None
