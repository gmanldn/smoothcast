"""Correlation tags are not signal authority; use synthetic identities only."""
from types import SimpleNamespace

import pytest

import process_identity as pi


def test_core_bounce_creates_new_cohort_and_workers_get_unique_instances():
    original = {"KEEP": "yes"}
    core = pi.tagged_environment("core", original)
    server = pi.tagged_environment("server", core)
    encoder = pi.tagged_environment("encoder", core)
    next_core = pi.tagged_environment("core", core)
    assert original == {"KEEP": "yes"}
    c, s, e, n = map(pi.parse_tag, (core, server, encoder, next_core))
    assert all(tag is not None for tag in (c, s, e, n))
    assert (c.role, s.role, e.role, n.role) == ("core", "server", "encoder", "core")
    assert c.cohort == s.cohort == e.cohort != n.cohort
    assert len({c.instance, s.instance, e.instance, n.instance}) == 4
    assert server["KEEP"] == "yes"


def test_bad_tags_are_never_promoted_to_owned_roles():
    valid = pi.tagged_environment("encoder", {})
    for key, value in ((pi.TAG_ROLE, "unknown"), (pi.TAG_INSTANCE, "bad"),
                       (pi.TAG_COHORT, "z" * 32)):
        assert pi.parse_tag({**valid, key: value}) is None
    with pytest.raises(ValueError):
        pi.tagged_environment("unrecognised", {})
    assert pi.parse_tag(pi.tagged_environment("monitor", {pi.TAG_ROLE: "core"})).role == "monitor"
    for key in (pi.TAG_INSTANCE, pi.TAG_COHORT):  # fullmatch: no trailing or leading extras
        assert pi.parse_tag({**valid, key: "a" * 33}) is None
        assert pi.parse_tag({**valid, key: "a" * 31}) is None


def test_default_launch_environment_is_copied_from_the_process_not_mutated(monkeypatch):
    monkeypatch.setenv("SC_TAG_TEST_MARKER", "kept")
    before = dict(pi.os.environ)
    tagged = pi.tagged_environment("probe")
    assert tagged["SC_TAG_TEST_MARKER"] == "kept" and pi.parse_tag(tagged).role == "probe"
    assert dict(pi.os.environ) == before and pi.TAG_ROLE not in pi.os.environ


def test_tag_read_requires_unchanged_independently_recognised_identity(monkeypatch):
    identity = pi.Identity(5000, 100.0, ("ffmpeg", "marker"), "owner")
    changed = pi.Identity(5000, 101.0, identity.argv, identity.username)
    env = pi.tagged_environment("encoder", {})
    monkeypatch.setattr(pi, "psutil", SimpleNamespace(Process=lambda _: SimpleNamespace(environ=lambda: env)))
    monkeypatch.setattr(pi, "snapshot", lambda _: identity)
    assert pi.inspect_tag(identity, expected_role="encoder") == pi.parse_tag(env)
    assert pi.inspect_tag(identity, expected_role="server") is None
    identities = iter((identity, changed))
    monkeypatch.setattr(pi, "snapshot", lambda _: next(identities))
    assert pi.inspect_tag(identity, expected_role="encoder") is None
    monkeypatch.setattr(pi, "snapshot", lambda _: changed)
    assert pi.inspect_tag(identity, expected_role="encoder") is None


def test_inaccessible_environment_is_unknown(monkeypatch):
    identity = pi.Identity(5000, 100.0, ("ffmpeg", "marker"), "owner")

    def denied():
        raise PermissionError("private environment")

    monkeypatch.setattr(pi, "snapshot", lambda _: identity)
    monkeypatch.setattr(pi, "psutil", SimpleNamespace(Process=lambda _: SimpleNamespace(environ=denied)))
    assert pi.inspect_tag(identity, expected_role="encoder") is None


def test_unknown_role_never_reads_a_process_environment(monkeypatch):
    identity = pi.Identity(5000, 100.0, ("ffmpeg", "marker"), "owner")
    reads = []
    monkeypatch.setattr(pi, "snapshot", lambda _: identity)
    monkeypatch.setattr(pi, "psutil", SimpleNamespace(
        Process=lambda pid: reads.append(pid) or SimpleNamespace(environ=lambda: {})))
    assert pi.inspect_tag(identity, expected_role="bogus") is None
    assert reads == []


def test_tag_and_inspection_paths_can_never_signal_any_process(monkeypatch):
    """Casting protection: tag creation/parse/inspection has no signalling capability."""
    import os
    import signal
    import subprocess

    calls = []

    def forbidden(name):
        def trap(*args, **kwargs):
            calls.append(name)
            raise AssertionError(f"{name} must not be reachable from tag code")
        return trap

    for owner, names in ((os, ("kill", "killpg", "abort")), (subprocess, ("Popen", "run", "call")),
                         (signal, ("raise_signal", "pthread_kill"))):
        for name in names:
            if hasattr(owner, name):
                monkeypatch.setattr(owner, name, forbidden(f"{owner.__name__}.{name}"))
    methods = ("terminate", "kill", "send_signal", "suspend", "resume", "wait")

    class Proc:
        def __init__(self, pid):
            self.pid = pid

        def oneshot(self):
            from contextlib import nullcontext
            return nullcontext()

        def cmdline(self): return ["ffmpeg", "marker"]
        def create_time(self): return 100.0
        def username(self): return "owner"
        def environ(self): return pi.tagged_environment("encoder", {})

    for method in methods:
        setattr(Proc, method, forbidden(f"Process.{method}"))
    monkeypatch.setattr(pi, "psutil", SimpleNamespace(Process=Proc))
    monkeypatch.setattr(pi.os, "getpid", lambda: 1234)

    identity = pi.snapshot(5000)
    assert identity == pi.Identity(5000, 100.0, ("ffmpeg", "marker"), "owner")
    assert pi.inspect_tag(identity, expected_role="encoder").role == "encoder"
    assert pi.inspect_tag(identity, expected_role="server") is None
    assert pi.start_time(5000) == 100.0
    assert pi.parse_tag(pi.tagged_environment("core", {})).role == "core"
    assert calls == []
    # Exercise role recognition and matching too while every signal API is trapped.
    progress = "/synthetic/progress"
    server = "/synthetic/server.py"
    assert pi.role_of(identity.argv, server_script=server, progress_file=progress) is None
    assert not pi.matches(identity, "encoder", expected_start=100.0,
                          server_script=server, progress_file=progress)
    owned = pi.Identity(5000, 100.0, ("ffmpeg", "-progress", progress), "owner")
    assert pi.role_of(owned.argv, server_script=server, progress_file=progress) == "encoder"
    assert pi.matches(owned, "encoder", expected_start=100.0, expected_argv=owned.argv,
                      server_script=server, progress_file=progress)
    assert not pi.matches(owned, "encoder", expected_start=101.0,
                          server_script=server, progress_file=progress)
    assert calls == []
