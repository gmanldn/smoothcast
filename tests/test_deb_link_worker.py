"""The hosted check of a package's link worker: order, evidence and honest failure (#9905)."""
import json
from pathlib import Path
import subprocess

import link_provision
import link_sandbox_probe
import paths
import pytest
import yaml

from scripts.ci import deb_link_worker as worker, ubuntu_link_evidence as gate
from scripts.ci.rolling_installers import Refused
from tests.test_swarm_cases import proved

ROOT = Path(__file__).resolve().parents[1]
GOOD = {"isolation_verified": True, "isolation_checks": {"loopback_denied": "pass", "peer_namespace_distinct": "pass"},
        "engines_via_launcher": dict.fromkeys(("aria2c", "curl", "ffprobe", "yt-dlp"), "executable"),
        "setup_launcher": "/home/x/link-sandbox"}


def fake(tmp_path, *, qualified=GOOD, repair="install aria2"):
    calls, state = [], {"tools": True}

    def run(args, env=None):
        calls.append(args)
        out, code = "", 0
        if "apt-get" in args and "install" in args:
            state["tools"] = True
        elif args[:3] == ["sudo", "dpkg", "--remove"]:
            state["tools"] = False
        elif args[0] == "dpkg-deb":
            out = "ffmpeg, aria2, bubblewrap, python3 (>= 3.10), slirp4netns\n"
        elif args[0] == "dpkg-query":
            out = "install ok installed" if state["tools"] else "unknown ok not-installed"
        elif args[0] == worker.APP:
            out = json.dumps(qualified if state["tools"] else {"repair": repair})
            code = 0 if state["tools"] else 1
        elif args[0] == "sh":
            out = 'tone.wav "audio"'
        return subprocess.CompletedProcess(args, code, out, "")
    (tmp_path / "work").mkdir()
    check = worker.LinkWorker(tmp_path / "x.deb", tmp_path / "work", run=run)
    check.files_are_root_owned = lambda: None
    return check, calls


def test_a_good_package_passes_every_step(tmp_path):
    check, calls = fake(tmp_path)
    report = check.execute()
    assert report["ok"], report["details"]
    assert tuple(report["steps"]) == worker.STEPS
    installs = [call for call in calls if "apt-get" in call and "install" in call]
    assert ["--no-install-recommends" in call for call in installs] == [True, False]  # the second one repairs what was forced out


@pytest.mark.parametrize("change, detail", [
    ({"isolation_verified": False, "isolation_detail": "launcher did not run the probe"}, "launcher did not run"),
    ({"isolation_checks": {"loopback_denied": "pass", "peer_namespace_distinct": "FAIL"}}, "peer_namespace_distinct"),
    ({"engines_via_launcher": {"aria2c": "launcher_refused", "curl": "executable", "ffprobe": "executable"}}, "aria2c"),
    ({"isolation_checks": {"loopback_denied": "pass"}}, "without the peer checks"),
])
def test_anything_less_than_a_full_qualification_fails_and_is_recorded(tmp_path, change, detail):
    check, _ = fake(tmp_path, qualified={**GOOD, **change})
    report = check.execute()
    assert not report["ok"] and report["steps"]["peer_worker_qualified"] == "fail"
    assert detail in report["details"]["peer_worker_qualified"]
    assert report["steps"]["tools_come_with_the_package"] == "pass"  # earlier evidence is kept


def test_a_package_that_does_not_name_its_tools_fails(tmp_path):
    check, _ = fake(tmp_path)
    run = check.run
    check.run = lambda args, env=None: (subprocess.CompletedProcess(args, 0, "ffmpeg, libc6\n", "")
                                        if args[0] == "dpkg-deb" else run(args, env))
    report = check.execute()
    assert "slirp4netns" in report["details"]["tools_come_with_the_package"] and not report["ok"]


def test_being_told_to_reinstall_fails(tmp_path):
    check, _ = fake(tmp_path, repair="a file is missing; reinstall SmoothCast")
    assert check.execute()["steps"]["without_tools"] == "fail"


@pytest.mark.parametrize("name", ["debian", "ubuntu"])
def test_every_deb_lane_checks_the_worker_without_softening_a_failure(name):
    text = (ROOT / f".github/workflows/{name}-test-deb.yml").read_text(encoding="utf-8")
    job = yaml.safe_load(text)["jobs"]["link-worker"]
    assert job["needs"] == name and "continue-on-error" not in json.dumps(job)
    commands = "\n".join(step.get("run", "") for step in job["steps"])
    assert "deb_link_worker.py" in commands and "|| true" not in commands
    # Ubuntu users have Ubuntu's own restriction, so that lane must keep it.
    assert ("apparmor_restrict" in commands) is (name == "debian")


def test_the_fixture_torrent_names_no_tracker_or_seed():
    data = worker.fixture_torrent("a.wav", b"x")
    assert data.startswith(b"d4:infod6:lengthi1e4:name5:a.wav") and data.endswith(b"7:privatei1eee")
    assert b"announce" not in data and b"url-list" not in data


def test_missing_tools_fail_but_later_steps_still_report(tmp_path):
    check, calls = fake(tmp_path)
    real = check.installed
    check.installed = lambda name: name != "aria2" and real(name)
    report = check.execute()
    assert report["steps"]["tools_come_with_the_package"] == "fail" and "aria2" in report["details"]["tools_come_with_the_package"]
    assert any(call[-2:] == ["-y", "aria2"] for call in calls) and "apt" in report["refusals"]
    assert report["steps"]["peer_worker_qualified"] == "pass" and not report["ok"]


UBUNTU = ("ubuntu-26.04", "ubuntu-24.04")
SWARM = {"expected_sha256": "c" * 64, "actual_sha256": "c" * 64, "queue_ready": True, "peer_payload_bytes": 9}


@pytest.fixture(autouse=True)
def unattended(monkeypatch):
    """Two downloads that nobody set up; a test may change them."""
    found = {"downloads": [dict(SWARM), dict(SWARM)]}
    monkeypatch.setattr(worker.unattended_swarm, "installed_package", lambda _app, _work: found)
    return found


@pytest.mark.parametrize("target", UBUNTU)
@pytest.mark.parametrize("downloads", [[], [SWARM], [SWARM, {**SWARM, "actual_sha256": "d" * 64}],
                                       [{**SWARM, "peer_payload_bytes": 0}, SWARM], None])
def test_a_package_that_needs_setup_never_satisfies_the_release_gate(ubuntu, unattended, target, downloads):
    unattended["downloads"] = downloads
    with pytest.raises(Refused, match="without setup"):
        gate.require_target(ubuntu[0](target), target, "a" * 40, "b" * 64)


@pytest.fixture
def ubuntu(tmp_path, monkeypatch):
    """A simulated Ubuntu: the package's helper qualifies; without its rights Ubuntu's limit is back."""
    monkeypatch.setattr(worker, "kernel_facts", lambda: {worker.LIMIT: state["setting"]})
    state = {"setting": "1", "unshare": worker.UNSHARE_DENIED, "launcher": worker.UNSHARE_DENIED,
             "cast": 0, "leaves": None, "exit": 1, "says": None, "helper": True, "swarm": SWARM,
             "peer": GOOD, "chmod": 0, "calls": [],
             "cases": {case: proved(case) for case in gate.CASES}}

    def acquire(app, work):
        if isinstance(state["swarm"], Exception):
            raise state["swarm"]
        return dict(state["swarm"])
    monkeypatch.setattr(worker.controlled_swarm, "acquire", acquire)

    def interrupt(app, work, case, facts):
        facts.update(state["cases"][case])
        if wrong := worker.swarm_cases.problems(case, facts):
            raise worker.LifecycleError(f"{case}: wrong {', '.join(wrong)}")
    monkeypatch.setattr(worker.swarm_cases, "run", interrupt)

    def make(target, steps=None):
        search, installed, home = target == "ubuntu-26.04", {"value": True}, tmp_path / "home"
        config = home / ".config" / paths.APP_DIR
        state.setdefault("bwrap", "" if search else worker.BWRAP_DENIED)

        def done(args, error="", out="", code=None):
            return subprocess.CompletedProcess(args, (1 if error else 0) if code is None else code, out, error)

        def app(args, mode):
            if not installed["value"]:
                return done(args, out=json.dumps({"repair": "install bubblewrap"}), code=1)
            if state["helper"] or (mode == "--setup-http" and search):
                config.mkdir(parents=True, exist_ok=True)
                (config / "link-sandbox").write_text("wrapper")
                (config / "link-qualification.json").write_text("receipt")
                return done(args, out=json.dumps(state["peer"] if mode == "--setup-peer" else GOOD))
            text = worker.NO_DOWNLOADS + worker.SEARCH_WORKS if search else worker.NOTHING
            if state["leaves"]:
                config.mkdir(parents=True, exist_ok=True)
                (config / state["leaves"]).write_text("half set up")
            return done(args, out=json.dumps({"setup": "unsupported_or_failed", "repair": state["says"] or text}),
                        code=state["exit"])

        def run(args, env=None):
            state["calls"].append(args)
            if args[:2] == ["sudo", "chmod"]:
                state["helper"] = args[2] == "4755"
                return done(args, code=state["chmod"])
            if "apt-get" in args and "install" in args:
                installed["value"] = True
            if args[:3] == ["sudo", "dpkg", "--remove"]:
                installed["value"] = False
            if args[0] == "dpkg-deb":
                return done(args, out="aria2, bubblewrap, slirp4netns")
            if args[0] == "dpkg-query":
                return done(args, out="install ok installed" if installed["value"] else "")
            if args[0] == worker.APP:
                return app(args, args[2])
            if args[0] in ("unshare", "bwrap"):
                return done(args, state[args[0]])
            if any("link_sandbox_peer.py" in part for part in args):
                return done(args, state["launcher"])
            if any("link_sandbox_bwrap.py" in part for part in args):
                return done(args, state["bwrap"])
            if str(worker.PACKAGED_CAST) in args:
                return done(args, code=state["cast"])
            return done(args, out='tone.wav "audio"')
        (tmp_path / "work").mkdir()
        check = worker.LinkWorker(tmp_path / "x.deb", tmp_path / "work", target=target, run=run)
        check.env["HOME"] = str(home)
        check.files_are_root_owned = lambda: None
        check.steps = steps or check.steps
        return {"schema": worker.SCHEMA, "target": target, "commit": "a" * 40, "sha256": "b" * 64,
                "kernel": worker.kernel_facts(), **check.execute()}
    return make, state


@pytest.mark.parametrize("target", UBUNTU)
def test_ubuntus_known_refusal_passes_and_claims_nothing_more(ubuntu, target):
    """That the system refuses plain programs is recorded, and is no evidence that downloads work."""
    report = ubuntu[0](target, steps=("ubuntu_limit_is_the_known_one",))
    assert report["ok"], report["details"]
    assert "Operation not permitted" in report["refusals"]["unshare"]
    assert report["swarm"] == {} == report["link_check"]
    with pytest.raises(Refused):
        gate.require_target(report, target, "a" * 40, "b" * 64)


@pytest.mark.parametrize("target", UBUNTU)
def test_ubuntu_qualifies_in_full_with_the_restriction_on_and_satisfies_the_release_gate(ubuntu, target):
    report = ubuntu[0](target)
    assert report["ok"], report["details"]
    assert tuple(report["steps"]) == worker.TARGET_STEPS[target] and set(gate.REQUIRED_STEPS) <= set(report["steps"])
    assert report["swarm"] == SWARM and report["link_check"]["--setup-peer"]["isolation_verified"] is True
    assert gate.require_target(report, target, "a" * 40, "b" * 64) is None
    # Taking the helper's rights away was seen, kept apart from the evidence, and undone.
    assert "Operation not permitted" in report["refusals"]["link_sandbox_peer.py"]
    assert report["without_helper_link_check"]["--setup-peer"]["exit"] == 1 and ubuntu[1]["helper"]


@pytest.mark.parametrize("target", UBUNTU)
@pytest.mark.parametrize("swarm", [
    {}, {**SWARM, "actual_sha256": "d" * 64}, {**SWARM, "actual_sha256": None}, {**SWARM, "queue_ready": False},
    {**SWARM, "peer_payload_bytes": 0}, {"refused": "Ubuntu's AppArmor setting"},
    worker.LifecycleError("the room refused the magnet"), AssertionError("login returned 500"), ValueError("no report")])
def test_a_missing_wrong_or_refused_swarm_never_satisfies_the_release_gate(ubuntu, target, swarm):
    make, state = ubuntu
    state["swarm"] = swarm
    report = make(target)
    if isinstance(swarm, Exception):
        assert not report["ok"] and str(swarm) in report["details"]["authorised_swarm_acquisition"]
        assert report["swarm"] == {} and report["steps"]["without_tools"] == "pass"  # the rest still ran
    with pytest.raises(Refused):
        gate.require_target(report, target, "a" * 40, "b" * 64)


@pytest.mark.parametrize("case", gate.CASES)
def test_an_interrupted_download_that_leaves_something_fails_alone_and_keeps_its_facts(ubuntu, case):
    make, state = ubuntu
    state["cases"][case]["processes_left"] = ["aria2c 7"]
    report = make(UBUNTU[0])
    assert [name for name, value in report["steps"].items() if value != "pass"] == [f"swarm_{case}"]
    assert "processes_left" in report["details"][f"swarm_{case}"]
    assert report["swarm_cases"][case]["processes_left"] == ["aria2c 7"] and not report["ok"]
    with pytest.raises(Refused):
        gate.require_target({**report, "ok": True, "steps": dict.fromkeys(report["steps"], "pass")},
                            UBUNTU[0], "a" * 40, "b" * 64)


@pytest.mark.parametrize("target", UBUNTU)
def test_a_refused_peer_worker_fails_on_ubuntu(ubuntu, target):
    make, state = ubuntu
    state["peer"] = {"setup": "unsupported_or_failed", "repair": worker.NO_DOWNLOADS + worker.SEARCH_WORKS}
    report = make(target)
    assert not report["ok"] and report["steps"]["peer_worker_qualified"] == "fail"
    assert report["steps"]["local_files_through_peer_worker"] == "fail"


@pytest.mark.parametrize("target", UBUNTU)
@pytest.mark.parametrize("change, step, detail", [
    ({"unshare": "unshare: unshare failed: No space left on device"}, "ubuntu_limit_is_the_known_one", "another reason"),
    ({"launcher": "Peer isolation refused: FileNotFoundError"}, "limit_explained_without_helper", "another reason"),
    ({"says": "install slirp4netns"}, "limit_explained_without_helper", "did not give Ubuntu's limit"),
    ({"exit": 0}, "limit_explained_without_helper", "did not give Ubuntu's limit"),
    ({"leaves": "link-sandbox"}, "limit_explained_without_helper", "changed the launcher"),
    ({"chmod": 1}, "limit_explained_without_helper", "chmod"),
    ({"cast": 1}, "casting_still_works", "packaged cast"),
    ({"setting": "0"}, "ubuntu_limit_is_the_known_one", "out of date"),
    ({"unshare": ""}, "ubuntu_limit_is_the_known_one", "out of date"),
    ({"launcher": ""}, "limit_explained_without_helper", "out of date"),
])
def test_any_other_ubuntu_outcome_fails(ubuntu, target, change, step, detail):
    make, state = ubuntu
    state.update(change)
    report = make(target)
    assert not report["ok"] and detail in report["details"][step]


def test_search_working_on_2404_is_noticed(ubuntu):
    make, state = ubuntu
    state["bwrap"] = ""
    report = make("ubuntu-24.04")
    assert "out of date" in report["details"]["ubuntu_limit_is_the_known_one"]
    assert "out of date" in report["details"]["limit_explained_without_helper"]


def test_search_refused_on_2604_fails(ubuntu):
    make, state = ubuntu
    state["bwrap"] = worker.BWRAP_DENIED
    assert "magnet search cannot" in make("ubuntu-26.04")["details"]["ubuntu_limit_is_the_known_one"]


def test_the_check_looks_for_the_files_the_app_really_writes(monkeypatch):
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)  # as in the check's own environment
    names = {link_provision.wrapper_path().name, link_sandbox_probe.cache_path().name}
    assert names == set(worker.LAUNCHER_FILES)
    monkeypatch.setattr(paths.sys, "platform", "linux")  # the check runs on Ubuntu and Debian only
    assert paths.config_dir(Path("/home/x")).is_relative_to("/home/x/.config")


def test_each_target_states_its_own_expectation():
    assert worker.TARGET_STEPS["debian-13"] == worker.STEPS  # in full
    with pytest.raises(KeyError):
        worker.LinkWorker(Path("x.deb"), Path("."), target="ubuntu-28.04")
    for target in UBUNTU:  # all that Debian must pass, and more; nothing is expected to be refused
        assert set(worker.STEPS) < set(worker.TARGET_STEPS[target])
        assert not any("refused" in step for step in worker.TARGET_STEPS[target])


def test_missing_dependency_checks_do_not_overwrite_positive_receipts(tmp_path):
    check, _ = fake(tmp_path)
    report = check.execute()
    assert report["ok"]
    for mode in ("--setup-http", "--setup-peer"):
        assert report["link_check"][mode]["exit"] == 0
        assert report["link_check"][mode]["isolation_verified"] is True
        assert report["without_tools_link_check"][mode]["exit"] == 1
        assert report["without_tools_link_check"][mode]["repair"] == "install aria2"


@pytest.mark.parametrize("mode", ["--setup-http", "--setup-peer"])
def test_nonzero_process_exit_cannot_be_overridden_by_report(tmp_path, mode):
    check, _ = fake(tmp_path)
    check.run = lambda *args, **kwargs: subprocess.CompletedProcess(
        args, 7, json.dumps({**GOOD, "exit": 0}), "")
    with pytest.raises(worker.LifecycleError, match="setup exit 7"):
        check.qualified(mode, ("curl", "ffprobe"))
    assert check.reports[mode]["exit"] == 7


@pytest.mark.parametrize("mode", ["--setup-http", "--setup-peer"])
def test_staged_engine_failure_is_a_qualification_failure(tmp_path, mode):
    check, _ = fake(tmp_path)
    original = check.run

    def run(args, env=None):
        if args[0] == "sh" and "/usr/bin/curl" in args:
            return subprocess.CompletedProcess(args, 2, "", "staged refusal")
        return original(args, env=env)

    check.run = run
    with pytest.raises(worker.LifecycleError, match="staged engines refused"):
        check.qualified(mode, ("curl", "ffprobe"))
    assert f"{mode} curl" in check.refusals


def test_missing_launcher_is_not_qualification(tmp_path):
    check, _ = fake(tmp_path, qualified={k: v for k, v in GOOD.items() if k != "setup_launcher"})
    with pytest.raises(worker.LifecycleError, match="missing launcher"):
        check.http_worker_qualified()


def test_the_packages_own_ytdlp_must_run_through_both_launchers(tmp_path):
    check, calls = fake(tmp_path)
    check.http_worker_qualified()
    check.peer_worker_qualified()
    assert sum("/usr/lib/smoothcast/yt-dlp" in call for call in calls) == 2
    assert not any("/usr/bin/yt-dlp" in call for call in calls)
    engines = {**GOOD["engines_via_launcher"], "yt-dlp": "launcher_refused"}
    (tmp_path / "other").mkdir()
    check, _ = fake(tmp_path / "other", qualified={**GOOD, "engines_via_launcher": engines})
    for step in (check.http_worker_qualified, check.peer_worker_qualified):
        with pytest.raises(worker.LifecycleError, match="yt-dlp"):
            step()


@pytest.mark.parametrize("payload", ["[]", "null", "42"])
def test_non_object_setup_receipt_is_rejected(tmp_path, payload):
    check, _ = fake(tmp_path)
    check.run = lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, payload, "")
    with pytest.raises(worker.LifecycleError, match="non-object"):
        check.link_check("--setup-http")


YTDLP_ONLY = {"tools": {"aria2c": "executable", "curl": "executable", "ffprobe": "executable", "yt-dlp": "missing"},
              "qualification_saved": True}


def test_search_worker_qualifies_when_only_the_unpackaged_ytdlp_is_missing(tmp_path):
    """What the packages reported while they left yt-dlp out (#10659). They carry it now, so it is refused (#10696)."""
    check, _ = fake(tmp_path)
    original = check.run

    def run(args, env=None):
        if args[0] == worker.APP:
            return subprocess.CompletedProcess(args, 1, json.dumps({**GOOD, **YTDLP_ONLY}), "")
        return original(args, env=env)

    check.run = run
    with pytest.raises(worker.LifecycleError, match="setup exit 1"):
        check.http_worker_qualified()
    assert check.reports["--setup-http"]["exit"] == 1  # recorded as it was, not tidied up
    with pytest.raises(worker.LifecycleError, match="setup exit 1"):
        check.qualified("--setup-peer", ("aria2c", "curl", "ffprobe"))


@pytest.mark.parametrize("code, change", [(7, {}), *((1, change) for change in [
    {"tools": {**YTDLP_ONLY["tools"], "curl": "missing"}}, {"tools": {**YTDLP_ONLY["tools"], "yt-dlp": "probe_failed"}},
    {"tools": {"yt-dlp": "missing"}}, {"tools": None}, {"qualification_saved": False}, {"isolation_verified": False}])])
def test_no_other_reason_for_a_failed_search_setup_is_excused(tmp_path, code, change):
    check, _ = fake(tmp_path)
    original, report = check.run, {**GOOD, **YTDLP_ONLY, **change}
    check.run = lambda args, env=None: subprocess.CompletedProcess(
        args, code, json.dumps(report), "") if args[0] == worker.APP else original(args, env=env)
    with pytest.raises(worker.LifecycleError):
        check.http_worker_qualified()
