"""Extra branch coverage for the sandbox port (#703): argv shapes, probes and selection."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import sandbox_port as sp


def which_only(*names):
    return lambda n: f"/usr/bin/{n}" if n in names else None


def test_policy_defaults_are_closed_and_frozen():
    p = sp.Policy()
    assert (p.read, p.write, p.network) == ((), (), False)
    with pytest.raises(AttributeError):
        p.network = True  # type: ignore[misc]


@pytest.mark.parametrize("platform,have,ok,fragment", [
    ("linux", True, True, "found"),
    ("linux2", True, True, "found"),
    ("linux", False, False, "not installed"),
    ("darwin", True, False, "Linux-only"),
    ("win32", True, False, "platform win32"),
])
def test_bubblewrap_available(platform, have, ok, fragment):
    b = sp.Bubblewrap(which=which_only("bwrap") if have else which_only(), platform=platform)
    got_ok, why = b.available()
    assert got_ok is ok and fragment in why


def test_bubblewrap_wrap_default_is_offline_and_ends_with_argv():
    argv = sp.Bubblewrap().wrap(["ffmpeg", "-i", "in"], sp.Policy())
    assert argv[0] == "bwrap" and "--unshare-all" in argv and "--share-net" not in argv
    assert argv[-4:] == ["--", "ffmpeg", "-i", "in"]
    assert argv[argv.index("--tmpfs") + 1] == "/tmp"


def test_bubblewrap_wrap_binds_read_only_then_writable_and_shares_net():
    argv = sp.Bubblewrap().wrap(["x"], sp.Policy(read=("/media",), write=("/out", "/cache"), network=True))
    assert "--share-net" in argv
    ro = argv.index("--ro-bind", argv.index("--dev"))
    assert argv[ro:ro + 3] == ["--ro-bind", "/media", "/media"]
    assert ["--bind", "/out", "/out"] == argv[argv.index("--bind"):argv.index("--bind") + 3]
    assert argv.index("/media") < argv.index("/out") < argv.index("/cache") < argv.index("--")
    assert argv.count("--bind") == 2


def test_bubblewrap_wrap_does_not_mutate_input_argv():
    a = ["cmd"]
    sp.Bubblewrap().wrap(a, sp.Policy())
    assert a == ["cmd"]


@pytest.mark.parametrize("platform,have,ok", [("darwin", True, True), ("darwin", False, False),
                                              ("linux", True, False)])
def test_sandbox_exec_available(platform, have, ok):
    s = sp.SandboxExec(which=which_only("sandbox-exec") if have else which_only(), platform=platform)
    got, why = s.available()
    assert got is ok
    if not ok:
        assert ("macOS-only" in why) or ("not installed" in why)


def test_sandbox_exec_profile_rules_and_escaping():
    s = sp.SandboxExec()
    base = s.profile(sp.Policy())
    assert base.splitlines()[:3] == ["(version 1)", "(deny default)", "(allow process-exec)"]
    assert "network" not in base
    prof = s.profile(sp.Policy(read=('/a "b"',), write=("/c\\d",), network=True))
    assert '(allow file-read* (subpath "/a \\"b\\""))' in prof
    assert '(allow file-read* file-write* (subpath "/c\\\\d"))' in prof
    assert prof.splitlines()[-1] == "(allow network*)"


def test_sandbox_exec_cannot_be_escaped_by_quote_injection():
    plain = sp.SandboxExec().profile(sp.Policy())
    prof = sp.SandboxExec().profile(sp.Policy(read=('/x") (allow default) (subpath "',)))
    added = prof[len(plain):]
    assert added.count("\n") == 1                      # still exactly one injected rule line
    assert added == '\n(allow file-read* (subpath "/x\\") (allow default) (subpath \\""))'


def test_sandbox_exec_wrap_prefix_and_argv_order():
    argv = sp.SandboxExec().wrap(["ls", "-l"], sp.Policy())
    assert argv[:2] == ["sandbox-exec", "-p"] and argv[3:] == ["ls", "-l"]
    assert argv[2].startswith("(version 1)")


def test_quote_helper():
    assert sp._q('a\\b"c') == 'a\\\\b\\"c'
    assert sp._q("plain") == "plain"


@pytest.mark.parametrize("platform,fragment", [("win32", "not implemented"), ("windows", "not implemented"),
                                               ("linux", "Windows-only")])
def test_job_object_never_claims_availability(platform, fragment):
    ok, why = sp.JobObject(platform=platform).available()
    assert ok is False and fragment in why


def test_job_object_wrap_refuses():
    with pytest.raises(NotImplementedError):
        sp.JobObject().wrap(["x"], sp.Policy())


def test_fake_backend():
    f = sp.Fake(ok=False, why="because")
    assert f.available() == (False, "because")
    assert sp.Fake().available() == (True, "fake")
    assert sp.Fake().wrap(["a", "b"], sp.Policy()) == ["fake-sandbox", "a", "b"]


def test_select_picks_first_usable_and_records_earlier_skips():
    ranked = [sp.Fake(name="one", ok=False, why="no"), sp.Fake(name="two"), sp.Fake(name="three")]
    sel = sp.select(ranked)
    assert sel.chosen is ranked[1] and sel.skipped == [("one", "no")]
    assert sel.reason == "sandboxed with two"


def test_select_with_nothing_usable_is_loudly_unsandboxed():
    sel = sp.select([sp.Fake(name="a", ok=False, why="x"), sp.Fake(name="b", ok=False, why="y")])
    assert sel.chosen is None
    assert sel.reason == "NO SANDBOX (a: x; b: y)"


def test_select_empty_list():
    sel = sp.select([])
    assert sel.chosen is None and sel.skipped == []
    assert sel.reason == "NO SANDBOX (no backends)"


def test_select_survives_a_raising_probe():
    class Broken:
        name = "broken"

        def available(self):
            raise RuntimeError("probe exploded")

    good = sp.Fake(name="good")
    sel = sp.select([Broken(), good])
    assert sel.chosen is good
    assert sel.skipped == [("broken", "probe failed: probe exploded")]


def test_selection_default_skipped_lists_are_independent():
    a, b = sp.Selection(None), sp.Selection(None)
    a.skipped.append(("x", "y"))
    assert b.skipped == []


def test_select_on_this_platform_with_real_backends_and_no_binaries():
    ranked = [sp.Bubblewrap(), sp.SandboxExec(), sp.JobObject()]
    sel = sp.select(ranked)
    assert sel.chosen is None and len(sel.skipped) == 3
