"""Offline contracts for identity polling and fast-gate registration (#7440)."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "ci"))
import fast_gate
import integration_queue as q

SHA = "a" * 40


@pytest.mark.parametrize("states,budget,expected_times,expected_result", [
    (("pass",), 90, (0,), "pass"),
    (("fail",), 90, (0,), "fail"),
    (("pending",), 0, (0,), "pending"),
    (("pending", "pass"), 90, (0, 2), "pass"),
    (("pending", "pending", "pass"), 90, (0, 2, 4), "pass"),
    (("pending", "pending", "pending", "fail"), 90, (0, 2, 4, 7), "fail"),
    (("pending", "pending"), 0.25, (0, 0.25), "pending"),
    (("pending", "pending", "pending"), 3, (0, 2, 3), "pending"),
])
def test_identity_poll_contract(monkeypatch, states, budget, expected_times, expected_result):
    now = 0.0
    reads, advisory = [], []
    responses = iter(states)

    def observe(sha):
        assert sha == SHA
        reads.append(now)
        return next(responses)  # unexpected extra polls fail rather than silently repeat

    def sleep(seconds):
        nonlocal now
        assert 0 < seconds <= budget - now
        now += seconds

    monkeypatch.setattr(q, "hosted_identity_state", observe)
    result = q.await_identity(SHA, budget, lambda: advisory.append(now),
                              clock=lambda: now, sleep=sleep)
    assert result == expected_result
    assert reads == list(expected_times)
    assert next(responses, None) is None
    assert advisory == ([0] if states[0] == "pending" and budget > 0 else [])


def test_historical_early_warning_guards_remain_registered():
    guards = fast_gate.EARLY_WARNING_TESTS
    assert len(guards) == len(set(guards)) <= fast_gate.MAX_EARLY_WARNING_TESTS
    assert {"tests/test_ring1_identity_contract.py", "tests/test_store.py",
            "tests/test_module_import_graph.py", "tests/test_no_raw_replace.py",
            "tests/test_request_path_file_openers_ratchet.py",
            "tests/test_managed_fetch.py"} <= set(guards)


def test_visual_approval_notice_is_durable_and_bound_to_head_and_digest(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(q, "gh", lambda *args: calls.append(args))
    path = tmp_path / "notices.json"
    reason = "visual acceptance oracle changed; owner approval required: " + "d" * 64
    q.visual_approval_notice(42, SHA, reason, path=path)
    q.visual_approval_notice(42, SHA, reason, path=path)
    assert len(calls) == 1
    assert calls[0][:4] == ("pr", "comment", "42", "--body")
    assert SHA in calls[0][4] and reason in calls[0][4]
    assert "does not grant approval" in calls[0][4]
    assert q.conflicts_load(path) == {"42": {"head": SHA, "reason": reason}}
    q.visual_approval_notice(42, "b" * 40, reason, path=path)
    changed = reason[:-64] + "e" * 64
    q.visual_approval_notice(42, "b" * 40, changed, path=path)
    assert len(calls) == 3
    assert q.conflicts_load(path) == {"42": {"head": "b" * 40, "reason": changed}}


def test_visual_approval_notice_retries_failed_delivery(tmp_path, monkeypatch):
    calls = []
    path = tmp_path / "notices.json"
    reason = "invalid coordinator visual approval configuration"

    def post(*args):
        calls.append(args)
        if len(calls) == 1:
            raise q.Refused("temporary GitHub failure")

    monkeypatch.setattr(q, "gh", post)
    q.visual_approval_notice(42, SHA, reason, path=path)
    assert not path.exists()
    q.visual_approval_notice(42, SHA, reason, path=path)
    q.visual_approval_notice(42, SHA, reason, path=path)
    assert len(calls) == 2
    assert q.conflicts_load(path)["42"]["reason"] == reason


@pytest.mark.parametrize("apply", [False, True])
def test_visual_approval_refusal_notifies_only_live_coordinator(monkeypatch, apply):
    reason = "visual acceptance oracle changed; owner approval required: " + "d" * 64
    notices = []
    monkeypatch.delenv("SC_INTEGRATION_SERVICE_REFRESH", raising=False)
    monkeypatch.setattr(q, "require_lease", lambda _holder: None)
    monkeypatch.setattr(q, "inspect", lambda _n: {"headRefName": "sc/issue-42-x", "headRefOid": SHA})
    monkeypatch.setattr(q, "remembered_conflict", lambda *args: False)
    monkeypatch.setattr(q, "refresh_ticket", lambda *args: "b" * 40)
    monkeypatch.setattr(q.review_handoff, "report_test_impact", lambda *args: None)
    monkeypatch.setattr(q, "visual_approval_notice", lambda *args: notices.append(args))
    monkeypatch.setattr(q, "gh", lambda *args: pytest.fail("unexpected merge or publication"))
    monkeypatch.setattr(q, "git", lambda *args, **kwargs: pytest.fail("unexpected Git mutation"))

    def reject(*args):
        raise q.VisualApprovalRequired(reason)

    monkeypatch.setattr(q, "prepare", reject)
    with pytest.raises(q.VisualApprovalRequired, match="owner approval required"):
        q.integrate(42, apply, "holder")
    assert notices == ([(42, SHA, reason)] if apply else [])


@pytest.mark.parametrize("selected,changed,expected", [
    (["heavy", "guard-b", "own", "guard-a", "other"], ["own"],
     ["own", "guard-b", "guard-a", "heavy", "other"]),
    (["heavy", "guard-a", "guard-b"], ["guard-b"],
     ["guard-b", "guard-a", "heavy"]),
    (["other", "heavy"], ["unselected"], ["other", "heavy"]),
    ([], ["own"], []),
])
def test_ship_order_prioritises_author_and_ring1_without_changing_selection(selected, changed, expected):
    from collections import Counter
    original = selected.copy()
    result = fast_gate.ship_order(selected, changed, ("guard-a", "guard-b"))
    assert result == expected
    assert Counter(result) == Counter(original)
    assert selected == original


@pytest.mark.parametrize("mode,expected", [
    ("complete", ["tests/test_a.py", "tests/test_b.py"]),
    ("skip", ["tests/test_a.py"]),
    ("missing", []),
    ("contradiction", []),
    ("deselected", []),
    ("failed", []),
    ("timeout", []),
])
def test_ship_cache_requires_positive_case_and_junit_evidence(tmp_path, mode, expected):
    import json
    import subprocess
    import ship_impact as si

    files = ["tests/test_a.py", "tests/test_b.py"]
    command = [sys.executable, "-m", "pytest", "-q", "-x", *files]
    calls = []

    def run(cmd, timeout):
        calls.append(cmd)
        assert cmd[:3] == command[:3] and cmd[-2:] == files and timeout == 12
        report = Path(cmd[cmd.index("--junitxml") + 1])
        receipt = Path(cmd[cmd.index("--sc-positive-receipt") + 1])
        if mode == "timeout":
            return None, "budget"
        if mode != "missing":
            a = '<testcase classname="tests.test_a" name="test_a"/>'
            b = '<testcase classname="tests.test_b" name="test_b"/>'
            if mode in ("skip", "contradiction"):
                b = b.replace("/>", "><skipped/></testcase>")
            report.write_text("<testsuite>" + a + b + "</testsuite>", encoding="utf-8")
            claims = files[:1] if mode == "skip" else files
            receipt.write_text(json.dumps({"version": 1, "passed": dict.fromkeys(claims, 1)}),
                               encoding="utf-8")
        output = "2 passed, 1 deselected" if mode == "deselected" else "2 passed"
        return subprocess.CompletedProcess(cmd, int(mode == "failed"), output, ""), ""

    result, reason = si.receipted_check(command, 12, run)
    assert len(calls) == 1
    assert si.positive_files(result, files) == expected
    assert reason == ("budget" if mode == "timeout" else "")
    if result is not None:
        assert result.returncode == int(mode == "failed")
    assert not Path(calls[0][calls[0].index("--sc-positive-receipt") + 1]).exists()


def test_exit_code_only_local_cache_records_are_invalidated(tmp_path):
    import json
    import result_cache as rc

    cache = tmp_path / "cache.json"
    cache.write_text(json.dumps({"version": 4, "passed": {"tests/test_a.py": "old"}}),
                     encoding="utf-8")
    assert rc.ResultCache(cache).passed == {}


def test_all_ring1_guards_run_even_with_cached_passes(monkeypatch):
    from types import SimpleNamespace
    import ship_impact as si

    guards = list(fast_gate.EARLY_WARNING_TESTS)
    ordinary = "tests/test_non_guard_example.py"
    calls = []
    cache = SimpleNamespace(hit=lambda name, idx: calls.append(name) or True)
    monkeypatch.setattr(si, "_shared_cache", lambda root: (cache, SimpleNamespace(broken=False)))
    assert si.reuse(guards) == ([], guards, "")
    assert not calls
    proven, run, note = si.reuse([ordinary, *guards])
    assert proven == [ordinary] and run == guards and note
    assert calls == [ordinary]
    assert si.record_passes(guards) == 0


@pytest.mark.parametrize("before,after,branch,allowed", [
    ((2, 7, 9), (2, 8, 0), "release/v2.8.0", True),
    ((2, 7, 9), (2, 8, 1), "release/v2.8.0", True),
    ((2, 7, 9), (2, 8, 9), "release/v2.8.0", True),
    ((2, 7, 9), (3, 0, 1), "release/v3.0.0", True),
    ((2, 7, 9), (3, 0, 0), "release/v2.8.0", False),
    ((2, 7, 9), (2, 8, 1), "release/v2.7.0", False),
    ((2, 7, 9), (2, 8, 1), "release/v2.08.0", False),
    ((2, 7, 9), (2, 8, 1), "release/v02.8.0", False),
    ((2, 7, 9), (2, 8, 1), "release/v2.8.1", False),
    ((2, 7, 9), (2, 8, 1), "sc/issue-7-x", False),
    ((2, 7, 9), (2, 8, 1), None, False),
    ((2, 7, 9), (2, 7, 10), "sc/issue-7-x", True),
    ((2, 7, 9), (2, 7, 9), None, True),
])
def test_release_branch_matches_target_minor_or_major(before, after, branch, allowed):
    from check_release_authority import authority_error

    result = authority_error(before, after, branch)
    assert (result is None) == allowed
    if not allowed:
        assert f"release/v{after[0]}.{after[1]}.0" in result


@pytest.mark.parametrize("stage", ["decode", "encode"])
def test_promotion_mailbox_depth_failure_isolated(tmp_path, monkeypatch, stage):
    import json
    import os
    import promotion_handoff as h
    from promotion_mailbox import Mailbox, MailboxError

    if not hasattr(os, "O_DIRECTORY"):
        pytest.skip("POSIX directory descriptors required by mailbox")
    directory = tmp_path / "mailbox"
    directory.mkdir(mode=0o700)
    box = Mailbox(directory, b"x" * 32, clock=lambda: 1000)
    request = h.make_request("a" * 40, "b" * 40, clock=lambda: 1000)
    box.submit(request)
    bad = b'{"mac":"invalid","payload":[]}'
    bad_id = "0" * 32
    path = directory / (bad_id + ".request.json")
    path.write_bytes(bad)
    path.chmod(0o600)
    real_loads, real_dumps = json.loads, json.dumps

    def loads(raw, *args, **kwargs):
        if stage == "decode" and raw == bad:
            raise RecursionError("decoder nesting budget")
        return real_loads(raw, *args, **kwargs)

    def dumps(value, *args, **kwargs):
        if stage == "encode" and value == {"mac": "invalid", "payload": []}:
            raise RecursionError("encoder nesting budget")
        return real_dumps(value, *args, **kwargs)

    monkeypatch.setattr(json, "loads", loads)
    monkeypatch.setattr(json, "dumps", dumps)
    with pytest.raises(MailboxError, match="malformed promotion message"):
        box.claim(bad_id)
    assert not (directory / (bad_id + ".claim.json")).exists()
    assert box.claim(request["request_id"]) == request


@pytest.mark.parametrize("message", [
    "not json", "null", '[]', '[["holder","host-a:1"],["expires",0]]',
    '{"holder":"host-a:1","expires":"0"}',
    '{"holder":"host-a:1","expires":false}',
    '{"holder":"host-a:1","expires":0.5}',
    '{"holder":"host-a:1","expires":-1}',
    '{"holder":"host-a:1","expires":9223372036854775808}',
    '{"holder":"host-a:1","holder":"host-b:2","expires":0}',
    '{"holder":"host-a:1","expires":1000,"expires":0}',
    '{"holder":"","expires":0}',
    '{"holder":"host a","expires":0}',
    '{"holder":7,"expires":0}',
    '{"holder":"host-a:1","expires":0,"extra":1}',
    '{"holder":"host-a:1"}',
    "[" * 2000 + "]" * 2000,
])
def test_malformed_lease_cannot_authorise_mutation(monkeypatch, message):
    def git(*args, **kwargs):
        if args[0] == "ls-remote":
            return f"{SHA}\t{q.LEASE_REF}"
        if args[0] == "show":
            return message
        pytest.fail(f"unexpected lease mutation: {args}")

    monkeypatch.setattr(q, "git", git)
    assert q.lease_read() == (SHA, None)
    assert not q.lease_acquire("host-b:2", now=1000)
    q.lease_release("host-a:1", now=1000)
    with pytest.raises(q.LeaseLost):
        q.lease_transfer("host-a:1", "promotion:request", SHA, now=1000)


@pytest.mark.parametrize("expires", [0, 999, 1120])
def test_canonical_lease_record_retains_exact_expiry(expires):
    import json

    data = {"holder": "host-a:1", "expires": expires}
    assert q._parse_lease_record(json.dumps(data)) == data
