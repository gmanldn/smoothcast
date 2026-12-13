"""Consent and provisioning fences; never invoke a real privilege command."""
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))   # standalone runs have no earlier test to add it

import lan80_install as install  # noqa: E402


@pytest.fixture(autouse=True)
def linux(monkeypatch):
    monkeypatch.setattr(install.sys, "platform", "linux")
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)


def test_unattended_never_prompts_or_elevates(tmp_path, monkeypatch):
    ask, provision = Mock(), Mock()
    monkeypatch.setattr(install, "provision", provision)
    install.offer(tmp_path, interactive=False, ask=ask)
    ask.assert_not_called()
    provision.assert_not_called()


def test_decline_remembered(tmp_path, monkeypatch):
    ask, provision = Mock(return_value="n"), Mock()
    monkeypatch.setattr(install, "provision", provision)
    monkeypatch.setattr(install, "ready", lambda: False)
    install.offer(tmp_path, interactive=True, ask=ask)
    install.offer(tmp_path, interactive=True, ask=ask)
    assert (tmp_path / install.CHOICE).read_text() == "declined\n"
    ask.assert_called_once()
    provision.assert_not_called()


def test_opt_in_only_provisions_fixed_source(tmp_path, monkeypatch):
    provision = Mock()
    monkeypatch.setattr(install, "provision", provision)
    monkeypatch.setattr(install, "ready", lambda: False)
    install.offer(tmp_path, interactive=True, ask=lambda _: "yes")
    provision.assert_called_once_with(tmp_path / "setup" / "lan80_bind.c")
    assert not (tmp_path / install.CHOICE).exists()


def test_unknown_existing_binary_never_replaced(tmp_path, monkeypatch):
    helper = tmp_path / "lan80-bind"
    helper.write_text("unknown")
    monkeypatch.setattr(install, "HELPER", helper)
    monkeypatch.setattr(install, "ready", lambda: False)
    admin = Mock()
    monkeypatch.setattr(install, "_admin", admin)
    with pytest.raises(RuntimeError, match="Existing port-80 helper"):
        install.provision(Path("unused"))
    admin.assert_not_called()


def test_stage_capability_before_no_clobber_publication(tmp_path, monkeypatch):
    helper = tmp_path / "system" / "lan80-bind"
    monkeypatch.setattr(install, "HELPER", helper)
    monkeypatch.setattr(install, "_safe_ancestors", lambda _: True)
    monkeypatch.setattr(install, "_root_owned", lambda *a, **k: True)
    monkeypatch.setattr(install, "_tool", lambda name: name)
    monkeypatch.setattr(install, "ready", Mock(side_effect=[False, True]))
    admin = Mock()
    monkeypatch.setattr(install, "_admin", admin)

    def run(command, **kwargs):
        if command[0] == "getcap":
            return Mock(stdout=command[1] + " cap_net_bind_service=ep\n")
        assert command[0] == "cc"
        return Mock()

    monkeypatch.setattr(install.subprocess, "run", run)
    install.provision(Path("lan80_bind.c"))
    commands = [c.args[0] for c in admin.call_args_list]
    assert [c[0] for c in commands] == ["install", "install", "setcap", "ln", "rm"]
    staged = commands[2][-1]
    assert commands[2] == ["setcap", "cap_net_bind_service=ep", staged]
    assert commands[3] == ["ln", "-T", staged, str(helper)]
    assert commands[4] == ["rm", "-f", "--", staged]


def test_explicit_install_reoffers_declined_helper_but_never_implicit_elevation(tmp_path, monkeypatch):
    provision = Mock()
    ask = Mock(return_value="yes")
    monkeypatch.setattr(install, "provision", provision)
    monkeypatch.setattr(install, "ready", lambda: False)
    (tmp_path / install.CHOICE).write_text("declined\n", encoding="utf-8")
    install.offer(tmp_path, interactive=False, retry_declined=True, ask=ask)
    ask.assert_not_called()
    install.offer(tmp_path, interactive=True, retry_declined=True, ask=ask)
    ask.assert_called_once()
    provision.assert_called_once_with(tmp_path / "setup" / "lan80_bind.c")


def test_read_only_helper_status_distinguishes_missing_tool_and_capability(tmp_path, monkeypatch):
    helper = tmp_path / "lan-bind-v2"
    monkeypatch.setattr(install, "HELPER", helper)
    admin = Mock()
    monkeypatch.setattr(install, "_admin", admin)
    assert install.helper_status() == "missing_helper"
    helper.touch()
    monkeypatch.setattr(install, "_safe_ancestors", lambda _: True)
    monkeypatch.setattr(install, "_root_owned", lambda *a, **k: True)
    monkeypatch.setattr(install.os, "access", lambda *a: True)
    monkeypatch.setattr(install, "_tool", Mock(side_effect=RuntimeError("missing")))
    assert install.helper_status() == "capability_tool_unavailable"
    monkeypatch.setattr(install, "_tool", lambda _: "/usr/sbin/getcap")
    run = Mock(return_value=Mock(stdout=""))
    monkeypatch.setattr(install.subprocess, "run", run)
    assert install.helper_status() == "capability_mismatch"
    run.return_value.stdout = f"{helper} cap_net_bind_service=ep"
    assert install.helper_status() == "ready"
    assert run.call_args.args[0] == ["/usr/sbin/getcap", str(helper)]
    admin.assert_not_called()
