import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal_command_ack as pa
import portal_commands as commands
from command_journal import CommandJournal

SESSION = "s" * 8


def _env(cid="c1", **kw):
    base = dict(client_id="cl", command_id=cid, expected_session_id=SESSION,
                expected_revision=0, action="seek", payload={"value": 1})
    base.update(kw)
    return commands.MutationEnvelope(**base)


def _dispatcher(path, calls, boom=None):
    def apply(item):
        calls.append(item.command_id)
        if boom:
            raise boom
        return commands.CommandReceipt(item.command_id, SESSION, 0, "done")
    journal = CommandJournal(path)
    d = commands.CommandDispatcher(apply, fence=commands.CommandFence(session_id=SESSION),
                                   ack=pa.PortalCommandAck(journal))
    return d, journal


def test_committed_command_replays_after_restart_without_rerun(tmp_path):
    path = str(tmp_path / "j.db")
    calls = []
    d, j = _dispatcher(path, calls)
    d.execute(_env(), participant_key="p")
    d.close()
    j.close()
    d2, j2 = _dispatcher(path, calls)  # fresh process: empty in-memory cache
    try:
        assert d2.execute(_env(), participant_key="p").message == "done"
        assert calls == ["c1"]
        with pytest.raises(commands.CommandError) as e:
            d2.execute(_env(payload={"value": 2}), participant_key="p")
        assert e.value.status == 409 and calls == ["c1"]
    finally:
        d2.close()
        j2.close()


def test_crash_mid_command_is_uncertain_after_restart_and_never_rerun(tmp_path):
    path = str(tmp_path / "j.db")
    j = CommandJournal(path)
    ack = pa.PortalCommandAck(j)
    env = _env()
    assert ack.begin("p", env.client_id, env.command_id, env.action, env.fingerprint())[0] == pa.NEW
    j.close()  # process died before commit
    calls = []
    d, j2 = _dispatcher(path, calls)
    try:
        assert len(pa.PortalCommandAck(j2).recover_uncertain()) == 1
        with pytest.raises(commands.CommandError) as e:
            d.execute(env, participant_key="p")
        assert e.value.status == 409 and e.value.code == "command.not_confirmed"
        assert calls == []
    finally:
        d.close()
        j2.close()


def test_failed_apply_is_journaled_failed_not_confirmed(tmp_path):
    path = str(tmp_path / "j.db")
    calls = []
    d, j = _dispatcher(path, calls, boom=RuntimeError("nope"))
    try:
        with pytest.raises(commands.CommandError):
            d.execute(_env(), participant_key="p")
        row = j.prefix()[0]
        assert row["status"] == "failed" and row["message"] == "command failed"
    finally:
        d.close()
        j.close()
