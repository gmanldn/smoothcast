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
