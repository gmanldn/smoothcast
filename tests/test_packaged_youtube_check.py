"""The hosted YouTube check must never reach YouTube itself (#10696)."""
import socket
import sys

import pytest

from scripts.ci import packaged_youtube as check

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Linux packages")
OURS = socket.inet_aton(check.ADDRESS)


def reply(*addresses):
    return b"\x10\x96\x81\x80\0\x01" + len(addresses).to_bytes(2, "big") + bytes(4) + b"q" + b"".join(addresses)


@pytest.mark.parametrize("four,six,safe", [
    (reply(OURS), reply(), True), (reply(b"\x08\x08\x08\x08"), reply(), False), (reply(), reply(), False),
    (reply(b"\x08\x08\x08\x08", OURS), reply(), False), (reply(OURS), reply(bytes(16)), False),
])
def test_only_our_own_address_is_accepted(monkeypatch, four, six, safe):
    monkeypatch.setattr(check, "asked_by_name", lambda _name, kind: four if kind == 1 else six)
    assert check.leads_only_here("www.youtube.com") is safe


def test_nothing_starts_while_the_resolver_leads_elsewhere(monkeypatch, tmp_path):
    started = []
    (tmp_path / "hosts").write_text("127.0.0.1 localhost\n")
    monkeypatch.setattr(check, "command", lambda *args: "")
    monkeypatch.setattr(check, "run_command", lambda args: started.append(args))
    monkeypatch.setattr(check.Stand, "append", lambda *args: None)
    monkeypatch.setattr(check.Stand, "resolver_of_our_own", lambda _self: None)
    monkeypatch.setattr(check.shutil, "copyfile", lambda *args: None)
    monkeypatch.setattr(check, "wait", lambda condition, seconds: condition())
    monkeypatch.setattr(check, "leads_only_here", lambda name: name != check.fixture.HOSTS[-1])
    monkeypatch.setattr(check.subprocess, "Popen", lambda *a, **k: pytest.fail("a program was started"))
    with pytest.raises(check.LifecycleError, match="still leads to YouTube"):
        check.Stand(tmp_path).__enter__()
    assert ["sudo", "ip", "netns", "del", check.NETNS] in started  # put back
