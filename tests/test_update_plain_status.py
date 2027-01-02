"""#5677: what the update control says during rolling updates.

A recheck must not change the page until it has an answer, one failed check
must not throw away a verified waiting update, and no sentence may carry
exception text, a path, a revision or maintainer jargon. Fakes only: no
network, no service, no receivers.
"""
import errno
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import portal_persistent_update as persistent  # noqa: E402
import portal_update_details as details  # noqa: E402
import portal_update_status as status  # noqa: E402
import update_admission  # noqa: E402
import update_installed as U  # noqa: E402
import update_plain_words as words  # noqa: E402

RUNNING, TIP, NEWER = "b" * 40, "a" * 40, "c" * 40
JARGON = ("proof", "settlement", "supervisor", "admission", "claim", "candidate", "generation",
          "ancestry", "preflight", "bounce", "GitHub", "develop")
PRIVATE = "/home/owner/.cache/smoothcast/staged-develop/aaaaaaaaaaaa/src/x.py"


class World:
    """Everything outside the runner, changed by the test between checks."""

    def __init__(self, **changes):
        self.running, self.latest, self.stage_error = RUNNING, TIP, None
        self.qualified, self.preflight, self.scope = True, True, None
        self.busy, self.now, self.events, self.during = False, 1000.0, [], None
        self.settled, self.proof, self.prepared, self.claimed = False, True, True, True
        self.transaction_error = None
        self.__dict__.update(changes)


def installed(world, **kw):
    def latest():
        world.events.append("latest")
        if world.during is not None:
            world.during()
        if isinstance(world.latest, BaseException):
            raise world.latest
        return world.latest

    def stage(_root, tip):
        world.events.append(("stage", tip))
        if world.stage_error is not None:
            raise world.stage_error

    def scope(tip):
        if world.scope is None:
            return None
        return {"scope_for": tip, "scope_against": world.running, "scope": world.scope,
                "reason": "non_loaded_only" if world.scope == "none" else "loaded_path_changed"}

    class Transaction:
        def __enter__(self):
            if world.transaction_error is not None:
                raise world.transaction_error

        def __exit__(self, *_exc):
            return False

    return U.InstalledRunner(
        "/app", stage_root="/stage", installed_rev=lambda _root: world.running, latest=latest,
        stage=stage, spawn_apply=lambda tip, _pid: world.events.append(("spawn", tip)) or True,
        busy=lambda: world.busy, qualified=lambda _tip: world.qualified,
        preflight=lambda _tip: world.preflight, classify_scope=scope, transaction=Transaction,
        quit_app=lambda: world.events.append("quit"), activation=lambda: None, **kw)


def service(world, inner=None):
    update_admission.shared.release()
    inner = inner or installed(world)
    started = world.now - 1000.0  # well past the minimum uptime
    clock = lambda: world.now  # noqa: E731
    runner = persistent.PersistentStageRunner(
        inner, lambda: True, busy=lambda: world.busy, clock=clock,
        bounce=lambda tip: world.events.append(("claim", tip)) or world.claimed,
        quit_app=lambda: world.events.append("quit"),
        prepare=lambda tip: world.events.append(("prepare", tip)) or world.prepared,
        settle=lambda tip: world.events.append(("settle", tip)) or world.settled,
        baseline=lambda: world.running,
        restart_required=lambda tip: world.events.append(("proof", tip)) or world.proof,
        release_bounce=lambda _tip: None)
    runner._started = started
    return runner


def capture(world, runner):
    """Record what a page poll would read while the check is still running."""
    seen = []
    world.during = lambda: seen.append(runner.snapshot())
    return seen


# ---- an automatic recheck never changes what the page shows -----------------

@pytest.mark.parametrize("changes,state", [
    ({}, "available"), ({"qualified": False}, "waiting"), ({"latest": RUNNING}, "current")])
def test_a_recheck_keeps_showing_the_settled_answer_until_it_has_a_new_one(changes, state):
    world = World(**changes)
    runner = installed(world)
    first = runner.check()
    assert first["state"] == state and first["rechecking"] is False
    seen = capture(world, runner)
    again = runner.check()
    assert [snap["state"] for snap in seen] == [state]
    held = seen[0]
    assert held["rechecking"] is True and held["can_update"] is False
    for key in ("message", "target_version", "candidate_label", "running_revision",
                "latest_revision", "restart_scope", "behind"):
        assert held[key] == first[key], key
    assert again["state"] == state and again["rechecking"] is False
    assert again["can_update"] is (state == "available")


@pytest.mark.parametrize("changes", [{}, {"latest": None}, {"stage_error": RuntimeError("x")},
                                     {"preflight": False}])
def test_the_first_check_and_a_retry_after_failure_still_say_checking(changes):
    world = World(**changes)
    runner = installed(world)
    seen = capture(world, runner)
    runner.check()
    runner.check()
    expected = ["checking", "checking"] if changes else ["checking", "available"]
    assert [snap["state"] for snap in seen] == expected


def test_a_click_during_a_recheck_installs_nothing_and_the_check_runs_once():
    world = World()
    runner = installed(world)
    runner.check()
    world.events.clear()
    entered, release, replies = threading.Event(), threading.Event(), []
    world.during = lambda: (entered.set(), release.wait(5))
    worker = threading.Thread(target=runner.check)
    worker.start()
    try:
        assert entered.wait(5)
        replies.append(runner.apply(confirmed=True))
        replies.append(runner.check())
    finally:
        release.set()
        worker.join(5)
    assert not worker.is_alive()
    assert replies[0]["ok"] is False and replies[1]["rechecking"] is True
    assert world.events.count("latest") == 1
    assert not [event for event in world.events if event in ("quit",) or event[0] == "spawn"]
    assert runner.snapshot()["can_update"] is True  # the finished check restores the action


def test_shown_tip_names_the_candidate_on_screen_during_a_recheck():
    world = World()
    runner = installed(world)
    assert runner.shown_tip is None
    runner.check()
    assert runner.shown_tip == TIP
    seen = []
    world.during = lambda: seen.append((runner.tip, runner.shown_tip))
    runner.check()
    assert seen == [(None, TIP)] and runner.shown_tip == TIP


def test_a_recheck_that_finds_a_newer_build_shows_it_once_it_is_ready():
    world = World()
    runner = installed(world)
    runner.check()
    world.latest = NEWER
    seen = capture(world, runner)
    snap = runner.check()
    assert seen[0]["latest_revision"] == TIP
    assert snap["state"] == "available" and snap["latest_revision"] == NEWER and runner.tip == NEWER


def test_holding_never_hides_a_real_failure_of_the_new_answer():
    world = World()
    runner = installed(world)
    runner.check()
    world.stage_error = RuntimeError("boom")
    snap = runner.check()
    assert snap["state"] == "failed" and snap["failed_step"] == "prepare" and runner.tip is None
    assert snap["rechecking"] is False and snap["discovery_failed"] is False
    world.stage_error, world.preflight = None, False
    assert runner.check()["failed_step"] == "verify"


# ---- one failed check does not throw away a verified waiting update ---------

FAILED_DISCOVERY = [
    {"latest": None}, {"latest": RuntimeError("dns")}, {"latest": "not-a-revision"},
    {"latest": 7}, {"transaction_error": OSError("locked")},
    {"transaction_error": RuntimeError("odd")},
]


@pytest.mark.parametrize("failure", FAILED_DISCOVERY)
@pytest.mark.parametrize("ready", [True, False])
def test_a_verified_waiting_update_survives_a_failed_check(failure, ready):
    world = World(qualified=ready, scope="none")
    runner = installed(world)
    first = runner.check()
    state = "available" if ready else "waiting"
    assert first["state"] == state
    world.__dict__.update(failure)
    world.events.clear()
    kept = runner.check()
    assert kept["state"] == state and kept["discovery_failed"] is True
    assert kept["message"] == first["message"] and kept["latest_revision"] == TIP
    assert kept["target_version"] == first["target_version"] and runner.tip == TIP
    assert kept["can_update"] is False and kept["failed_step"] is None
    # The no-restart verdict was not proven again, so it is withdrawn.
    assert kept["restart_scope"] is None
    assert not [event for event in world.events if event != "latest"]
    world.latest, world.transaction_error = TIP, None
    fresh = runner.check()
    assert fresh["state"] == state and fresh["discovery_failed"] is False
    assert fresh["restart_scope"] == ("none" if ready else None)


@pytest.mark.parametrize("failure", FAILED_DISCOVERY)
def test_standalone_retained_candidate_requires_new_discovery(failure):
    world = World()
    runner = installed(world)
    assert runner.check()["can_update"] is True
    world.__dict__.update(failure)
    kept = runner.check()
    assert kept["discovery_failed"] is True and kept["can_update"] is False
    assert kept["state"] == "available" and runner.tip == TIP
    world.events.clear()
    for confirmed in (False, True):
        result = runner.apply(confirmed=confirmed)
        assert result["ok"] is False and "check" in result["message"].lower()
        assert not result.get("restarted") and not result.get("needs_confirmation")
    assert world.events == []
    for host in (True, False):
        home = status.home_status(kept, can_start=host)
        assert home["action"] == ("check" if host else None)
        assert not home["restarts"] and home["tone"] == "warn"
        assert "ready" not in home["headline"].lower()
        panel = details.details(kept, can_start=host)
        assert "restart" not in panel["summary"].lower()
        assert "check" in panel["summary"].lower()
    world.latest, world.transaction_error = TIP, None
    seen = capture(world, runner)
    assert runner.check()["can_update"] is True
    assert seen[0]["discovery_failed"] is True and seen[0]["can_update"] is False
    assert seen[0]["rechecking"] is True
    assert runner.apply()["restarted"] is True
    assert world.events.count(("spawn", TIP)) == 1
    assert world.events.count("quit") == 1


def test_a_kept_update_survives_repeated_failed_checks_and_then_a_current_answer():
    world = World()
    runner = installed(world)
    runner.check()
    world.latest = None
    for _ in range(5):
        assert runner.check()["state"] == "available" and runner.tip == TIP
    world.latest = world.running = TIP
    snap = runner.check()
    assert snap["state"] == "current" and runner.tip is None and snap["discovery_failed"] is False


@pytest.mark.parametrize("failure", FAILED_DISCOVERY)
def test_a_failed_check_with_nothing_waiting_says_the_check_failed(failure):
    world = World(latest=RUNNING)
    runner = installed(world)
    assert runner.check()["state"] == "current"
    world.__dict__.update(failure)
    snap = runner.check()
    assert snap["state"] == "failed" and snap["failed_step"] == "check"
    assert snap["discovery_failed"] is False and snap["can_update"] is False
    home = status.home_status(snap, can_start=True)
    assert home["headline"] == status.CHECK_FAILED and home["action"] == "check"
    assert "did not finish" not in home["headline"]
    panel = details.details(snap, identity={"version": "2.7.1", "revision": RUNNING}, can_start=True)
    assert panel["headline"] == status.CHECK_FAILED and panel["tone"] == "warn"
    assert [row[0] for row in panel["rows"]] == ["Installed", "Status", "Next"]
    assert "checks again by itself" in panel["summary"]
    for text in (snap["message"], home["detail"], *[row[1] for row in panel["rows"]]):
        assert not any(word in text for word in ("GitHub", "develop", "dns", "locked", "odd"))


def test_an_unverifiable_running_build_is_a_failed_check_not_a_failed_install():
    world = World(running="unknown")
    snap = installed(world).check()
    assert snap["state"] == "failed" and snap["failed_step"] == "check"
    assert world.events == []  # never asked the network with no proven baseline


# ---- no exception text, path or revision in the status line -----------------

class FetchError(Exception):
    pass


class StageError(Exception):
    pass


def _chained(outer, inner):
    try:
        try:
            raise inner
        except BaseException as cause:
            raise outer from cause
    except BaseException as exc:
        return exc


@pytest.mark.parametrize("error,expected", [
    (OSError(errno.ENOSPC, "No space left on device", PRIVATE), words.STAGE_DISK),
    (_chained(StageError("staging failed: OSError"), OSError(errno.ENOSPC, "full", PRIVATE)),
     words.STAGE_DISK),
    (OSError(errno.EDQUOT, "Disk quota exceeded", PRIVATE), words.STAGE_DISK),
    (OSError(errno.EROFS, "Read-only file system", PRIVATE), words.STAGE_READONLY),
    (_chained(StageError("staging failed: OSError"), OSError(errno.EROFS, "ro", PRIVATE)),
     words.STAGE_READONLY),
    (StageError("candidate has a bad signature; refusing"), words.STAGE_SIGNATURE),
    (FetchError("TimeoutError reading api.github.com"), words.STAGE_NETWORK),
    (_chained(StageError("staging failed: FetchError"), FetchError("rate limited")),
     words.STAGE_NETWORK),
    (TimeoutError("timed out"), words.STAGE_NETWORK),
    (ConnectionResetError("reset"), words.STAGE_NETWORK),
    (StageError("staged checkout could not be verified"), words.STAGE_OTHER),
    (RuntimeError(f"cannot write {PRIVATE}"), words.STAGE_OTHER),
    (OSError(errno.EACCES, "Permission denied", PRIVATE), words.STAGE_OTHER),
    (RuntimeError("the signature of this text is irrelevant"), words.STAGE_OTHER),
])
def test_a_staging_failure_is_named_in_plain_words(error, expected):
    world = World(stage_error=error)
    snap = installed(world).check()
    assert snap["state"] == "failed" and snap["message"] == expected
    assert snap["failed_step"] == "prepare" and snap["behind"] == 1
    assert snap["latest_revision"] == TIP and snap["running_revision"] == RUNNING
    shown = snap["message"] + " " + snap["failure_reason"]
    assert "/" not in shown and "Errno" not in shown
    assert TIP[:7] not in shown and RUNNING[:7] not in shown
    assert not any(word in snap["message"] for word in JARGON)


@pytest.mark.parametrize("error,reason", [
    (StageError("candidate is not on recent develop release history"),
     "candidate is not on recent develop release history"),
    (StageError(f"could not read {PRIVATE}"), "StageError"),
    (StageError("<script>alert(1)</script>"), "StageError"),
    (StageError(""), "StageError"),
    (StageError("x" * 400), "x" * 120),
    (RuntimeError("anything at all"), "RuntimeError"),
    (OSError(errno.EIO, "I/O error", PRIVATE), "OSError"),
])
def test_the_technical_reason_is_fixed_text_or_only_the_error_type(error, reason):
    assert words.technical_reason(error) == reason


def test_a_cyclic_or_very_long_cause_chain_is_bounded():
    first, second = RuntimeError("a"), RuntimeError("b")
    first.__cause__, second.__cause__ = second, first
    assert words.stage_failure(first) == words.STAGE_OTHER


def test_the_technical_reason_reaches_the_details_panel_only_for_a_failure():
    world = World(stage_error=StageError("candidate is not on recent develop release history"))
    runner = installed(world)
    snap = runner.check()
    panel = details.details(snap, identity={"version": "2.7.1", "revision": RUNNING}, can_start=True)
    assert panel["rows"][-1] == ["Technical detail", "candidate is not on recent develop release history"]
    assert panel["rows"][2] == ["Status", words.STAGE_OTHER]
    assert len(panel["rows"]) <= 6 and all(len(value) <= 300 for _label, value in panel["rows"])
    world.stage_error = None
    ready = runner.check()
    assert ready["failure_reason"] is None and ready["failed_step"] is None
    panel = details.details(ready, identity={"version": "2.7.1", "revision": RUNNING}, can_start=True)
    assert [row[0] for row in panel["rows"]] == ["Installed", "New version", "Status", "Next"]


@pytest.mark.parametrize("refusal", ["revision", "health", False])
def test_a_build_that_fails_its_local_checks_is_named_in_plain_words(refusal):
    world = World()
    runner = installed(world)
    if refusal:
        def refuse(_tip):
            raise U.PreflightRefused(refusal)
        runner._preflight = refuse
    else:
        world.preflight = False
    snap = runner.check()
    assert snap["state"] == "failed" and snap["message"] == U.NOT_VERIFIED
    assert snap["failed_step"] == "verify" and TIP[:7] not in snap["message"]
    assert not any(word in snap["message"] for word in JARGON)
    assert snap["failure_reason"] == (U.PreflightRefused.MESSAGES[refusal] if refusal else None)


# ---- the change count is only shown when it is known ------------------------

def test_an_installed_copy_never_claims_a_change_count():
    snap = installed(World()).check()
    assert snap["behind"] == 1 and snap["behind_known"] is False
    panel = details.details(snap, identity={"version": "2.7.1", "revision": RUNNING}, can_start=True)
    assert "change" not in dict(panel["rows"])["New version"]


@pytest.mark.parametrize("snap,shown", [
    ({"behind": 3}, True), ({"behind": 3, "behind_known": True}, True),
    ({"behind": 3, "behind_known": False}, False), ({"behind": 1, "behind_known": False}, False),
    ({"behind": 0}, False), ({"behind": True}, False),
])
def test_a_checkout_that_counted_its_changes_still_shows_the_count(snap, shown):
    panel = details.details({"state": "available", "target_version": "2.7.9", **snap})
    assert ("newer" in dict(panel["rows"])["New version"]) is shown


# ---- an old manual-update note is not appended once that build is running ---

def _receipt(path, phase, target):
    import json
    path.write_text(json.dumps({"schema": 1, "target": target, "phase": phase, "at": 1796092301}),
                    encoding="utf-8")
    path.chmod(0o600)


@pytest.mark.parametrize("phase", ["relaunching", "installing", "not_confirmed", "ready", "checking"])
def test_a_note_about_the_build_that_is_now_running_is_not_shown(tmp_path, phase):
    path = tmp_path / "last-manual-update.json"
    _receipt(path, phase, RUNNING)
    world = World(latest=RUNNING)
    snap = installed(world, outcome_path=path).check()
    assert snap["state"] == "current" and snap["message"] == "SmoothCast is up to date."


def test_a_failed_attempt_at_a_different_build_is_still_shown(tmp_path):
    path = tmp_path / "last-manual-update.json"
    _receipt(path, "install_failed", NEWER)
    snap = installed(World(), outcome_path=path).check()
    assert "Last manual update" in snap["message"] and "Installation failed" in snap["message"]


# ---- the service-owned runner: stable words, no wasted restart --------------

def test_the_service_keeps_one_message_on_screen_through_a_recheck():
    world = World(busy=True)
    runner = service(world)
    first = runner.check()
    assert first["state"] == "deferred" and first["casting"] is True
    seen = capture(world, runner)
    runner.check()
    assert [(snap["state"], snap["message"], snap["needs_restart"]) for snap in seen] == [
        ("deferred", first["message"], True)]
    panel = lambda snap: details.details(snap, identity={"version": "2.7.1"}, can_start=True)  # noqa: E731
    # #6014: while rechecking, the panel is check-only and never offers
    # ready/restart advice; the underlying candidate snapshot stays stable.
    assert panel(first)["headline"] == "Update ready, waiting to install"
    assert panel(seen[0])["headline"] == "Checking retained update"
    assert panel(seen[0])["tone"] == "busy"
    assert seen[0]["target_version"] == first["target_version"]
    home = status.home_status(seen[0], can_start=True)
    assert home["headline"] == "Checking retained update" and home["action"] is None


def test_a_proven_restart_stays_proven_on_screen_while_rechecking():
    """A no-restart label that a live proof overruled must not flip back mid-check."""
    world = World(scope="none", busy=True)
    runner = service(world)
    first = runner.check()
    assert first["needs_restart"] is True and first["restart_scope"] == "none"
    seen = capture(world, runner)
    runner.check()
    assert [snap["needs_restart"] for snap in seen] == [True]
    assert seen[0]["message"] == first["message"]


@pytest.mark.parametrize("failure", FAILED_DISCOVERY)
def test_the_service_shows_a_kept_update_but_never_acts_on_it(failure):
    world = World()
    runner = service(world)
    world.prepared = False  # ready, but not restarted yet
    first = runner.check()
    assert first["state"] == "deferred" and first["bounce_blocked"] == "prepare_refused"
    world.prepared = True
    world.__dict__.update(failure)
    world.events.clear()
    kept = runner.check()
    assert kept["state"] == "deferred" and kept["message"] == first["message"]
    assert kept["discovery_failed"] is True
    assert [event for event in world.events if event != "latest"] == []
    world.latest, world.transaction_error = TIP, None
    assert runner.check()["state"] == "restarting"
    assert ("claim", TIP) in world.events and world.events[-1] == "quit"


def test_a_click_on_a_kept_update_during_a_film_only_arms_it():
    world = World(busy=True)
    runner = service(world)
    runner.check()
    world.latest = None
    runner.check()
    world.events.clear()
    result = runner.apply(confirmed=True)
    assert result["ok"] is True and result["restarted"] is False and result["armed"] is True
    assert "quit" not in world.events and not [e for e in world.events if e[0] == "claim"]


@pytest.mark.parametrize("failure", FAILED_DISCOVERY)
@pytest.mark.parametrize("busy", [True, False])
def test_retained_candidate_click_cannot_advance_until_discovery_recovers(failure, busy):
    world = World(prepared=False, busy=busy)
    runner = service(world)
    assert runner.check()["state"] == "deferred"
    world.prepared = True
    world.__dict__.update(failure)
    assert runner.check()["discovery_failed"] is True
    world.events.clear()

    # Even a confirmed manual request cannot settle or prepare the stale tip.
    for confirmed in (False, True):
        result = runner.apply(confirmed=confirmed)
        assert result["ok"] is True and result["restarted"] is False
        assert world.events == []
        snap = runner.snapshot()
        assert snap["state"] == "deferred" and snap["discovery_failed"] is True
        assert snap["latest_revision"] == TIP

    world.latest, world.transaction_error, world.busy = TIP, None, False
    assert runner.check()["state"] == "restarting"
    assert world.events.count(("claim", TIP)) == 1
    assert world.events.count("quit") == 1


# ---- every waiting reason reads in plain words ------------------------------

REASONS = sorted({*words.FIRST, *words.WAITING})


def test_every_reason_the_runner_can_give_has_its_own_plain_sentence():
    known = {"restart_unproven", "not_wired", "candidate_changed", "no_candidate", "uptime",
             "prepare_refused", "prepare_busy", "admission_busy", "admission_changed",
             "claim_refused", "preparation_stale", "settlement_pending", "bounce_error", "page_open",
             "grouped"}
    assert set(REASONS) == known
    sentences = [words.deferred(reason, casting=False, needs_restart=True) for reason in REASONS]
    assert len(set(sentences)) == len(sentences)


@pytest.mark.parametrize("reason", REASONS)
@pytest.mark.parametrize("casting", [True, False])
def test_waiting_sentences_are_short_complete_and_free_of_jargon(reason, casting):
    text = words.deferred(reason, casting=casting, needs_restart=True)
    assert 20 <= len(text) <= 110 and text.endswith(".") and text[0].isupper()
    banned = [word for word in JARGON if word not in ("candidate",)] + ["two-minute", "local verification"]
    assert not any(word.lower() in text.lower() for word in banned), text
    if casting and reason not in words.FIRST:
        assert text == words.CASTING
    if reason == "not_wired":
        assert "unavailable" in text  # the page treats this one as needing a person


@pytest.mark.parametrize("reason", [None, "", "new_reason_from_a_later_build", 7, ["uptime"], {"a": 1}])
def test_an_unknown_reason_falls_back_to_a_safe_sentence(reason):
    assert words.deferred(reason, casting=False, needs_restart=True) == words.READY
    assert words.deferred(reason, casting=True, needs_restart=True) == words.CASTING
    assert words.deferred(reason, casting=True, needs_restart=False) == words.NO_RESTART


@pytest.mark.parametrize("setup,reason", [
    ({"proof": None}, "restart_unproven"), ({"prepared": False}, "prepare_refused"),
    ({"claimed": False}, "claim_refused"), ({"busy": True}, "prepare_busy"),
])
def test_the_runner_reports_the_matching_sentence_for_each_refusal(setup, reason):
    world = World(**setup)
    runner = service(world)
    snap = runner.check()
    assert snap["state"] == "deferred" and snap["bounce_blocked"] == reason
    assert snap["message"] == words.deferred(reason, casting=world.busy, needs_restart=True)
    assert "quit" not in world.events
    home = status.home_status(snap, can_start=True)
    assert home["detail"] == snap["message"] and home["action"] == "check"


def test_a_young_service_says_when_the_update_will_install():
    world = World()
    runner = service(world)
    runner._started = world.now - 5.0
    snap = runner.check()
    assert snap["bounce_blocked"] == "uptime" and snap["message"] == words.WAITING["uptime"]
    world.now += 200.0
    assert runner.check()["state"] == "restarting"


def test_a_no_restart_update_says_so_and_is_never_armed():
    world = World(scope="none", proof=None)
    runner = service(world)
    snap = runner.check()
    assert snap["needs_restart"] is False and snap["message"] == words.NO_RESTART
    assert runner.apply()["armed"] is False and "quit" not in world.events


@pytest.mark.parametrize("stderr,expected", [
    ("error: unable to write file x: No space left on device\nfatal: unpack failed", words.STAGE_DISK),
    ("error: Disk quota exceeded", words.STAGE_DISK),
    ("error: could not create work tree: Read-only file system", words.STAGE_READONLY),
    ("fatal: repository not found", words.STAGE_OTHER),
])
def test_a_git_subprocess_that_reports_a_full_disk_is_told_as_a_full_disk(stderr, expected):
    """#5144: git exits non-zero with no errno, so the cause text is the only evidence of capacity."""
    import subprocess

    failure = subprocess.CalledProcessError(128, ["git", "reset"], stderr=stderr)
    wrapped = StageError("staging failed: CalledProcessError")
    wrapped.__cause__ = failure
    assert words.stage_failure(wrapped) == expected
