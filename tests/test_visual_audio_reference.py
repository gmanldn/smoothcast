"""Fast guards for role-specific Audio screenshot evidence, no browser or sockets."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import visual_audio_reference as ref

pytestmark = pytest.mark.unit


def test_reference_matrix_is_complete_and_role_names_never_collide():
    expected = {(w, h, theme, role) for w, h in ((1672, 941), (820, 900), (390, 844))
                for theme in ("dark", "light") for role in ("host", "guest")}
    rows = ref.scenarios()
    assert len(rows) == len(expected) == 12
    assert {row[:4] for row in rows} == expected
    assert len({row[-1] for row in rows}) == 12
    for w, h, theme, role, name in rows:
        assert name == f"web-{w}x{h}-{theme}-audioPanel-{role}"


@pytest.mark.parametrize("role", ["host", "guest"])
def test_role_oracle_requires_every_module_and_permission_gate(role):
    host = role == "host"
    assert ref.expected_state(role) == {
        "authorized": host, "shaping": host, "rest": host, "eq": host,
        "compressor": host, "master": True, "guest_note": not host,
    }


def test_unknown_role_fails_closed():
    with pytest.raises(ValueError):
        ref.expected_state("unknown")


def fixture(role):
    original = lambda client: False  # noqa: E731
    rig = SimpleNamespace(host="127.0.0.1:1234",
                          server=SimpleNamespace(is_host_client=original))
    browser = Mock()
    context = browser.new_context.return_value
    page = context.new_page.return_value

    def login(_selector):
        assert rig.server.is_host_client(None) == (role == "host")
        return Mock()

    page.locator.side_effect = login
    page.evaluate.side_effect = lambda js: ref.expected_state(role) if js == ref.ROLE_STATE else None
    return rig, original, browser, context, page


@pytest.mark.parametrize("role", ["host", "guest"])
def test_capture_requires_role_and_restores_fixture(monkeypatch, tmp_path, role):
    monkeypatch.setattr(ref, "scenarios", lambda: ((1672, 941, "dark", role, role),))
    rig, original, browser, context, page = fixture(role)
    ref.capture(browser, rig, tmp_path, "freeze")
    waits = [call for call in page.wait_for_function.call_args_list if "arg" in call.kwargs]
    assert len(waits) == 1 and waits[0].kwargs["arg"] == ref.expected_state(role)
    assert ref.ROLE_STATE in waits[0].args[0]
    page.screenshot.assert_called_once()
    assert page.screenshot.call_args.kwargs["path"] == str(tmp_path / f"{role}.png")
    context.close.assert_called_once()
    assert rig.server.is_host_client is original


@pytest.mark.parametrize("role", ["host", "guest"])
@pytest.mark.parametrize("field", ["authorized", "shaping", "rest", "eq", "compressor", "master", "guest_note"])
def test_each_role_or_visibility_regression_prevents_capture(monkeypatch, tmp_path, role, field):
    monkeypatch.setattr(ref, "scenarios", lambda: ((1672, 941, "dark", role, role),))
    rig, original, browser, context, page = fixture(role)
    wrong = ref.expected_state(role)
    wrong[field] = not wrong[field]
    page.evaluate.side_effect = lambda js: wrong if js == ref.ROLE_STATE else None
    with pytest.raises(AssertionError, match=role):
        ref.capture(browser, rig, tmp_path, "freeze")
    page.screenshot.assert_not_called()
    context.close.assert_called_once()
    assert rig.server.is_host_client is original


def test_wait_timeout_cannot_produce_reference_evidence(monkeypatch, tmp_path):
    monkeypatch.setattr(ref, "scenarios", lambda: ((1672, 941, "dark", "host", "host"),))
    rig, original, browser, context, page = fixture("host")
    page.wait_for_function.side_effect = TimeoutError("host state never arrived")
    with pytest.raises(TimeoutError):
        ref.capture(browser, rig, tmp_path, "freeze")
    page.screenshot.assert_not_called()
    context.close.assert_called_once()
    assert rig.server.is_host_client is original
