"""What counts as proof that an interrupted download ended well, and how the hosted check finds out (#10498)."""
import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

import guest_messages
import link_acquisition

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "scripts" / part) for part in ("ci", "")]
from deb_lifecycle import LifecycleError
import swarm_cases as cases

FILM = 500_000


def proved(case):
    """The facts of a good hosted run."""
    stage, message = cases.SHOWS[case]
    facts = {"film_bytes": FILM, "received_bytes": 16384, "sent_bytes_at_end": 32768,
             "processes_seen": list(cases.SEEN), "processes_left": [], "helper_slots_during": 1,
             "helper_slots_after": 0, "files_left": [], "queue_rows": 0, "stage": stage, "message": message,
             "can_retry": True}
    if case in cases.EXIT:
        facts.update(exit_code=cases.EXIT[case], journal_lock_free=True, acted_alone=False)
    if case == "failure":
        return {**facts, "app_limit_seconds": 120, "seconds_to_failure": 131}
    return {**facts, "finished": {"expected_sha256": "c" * 64, "actual_sha256": "c" * 64,
                                  "queue_ready": True, "peer_payload_bytes": FILM}}


@pytest.mark.parametrize("case", cases.CASES)
def test_every_missing_fact_is_named(case):
    facts = proved(case)
    assert cases.problems(case, facts) == []
    for name in facts:
        assert name in cases.problems(case, {key: value for key, value in facts.items() if key != name})
    for nothing in (None, "skipped", "refused by Ubuntu", []):
        assert cases.problems(case, nothing) == ["facts"]


WRONG = {
    "film_bytes": (0, True, "500000"), "received_bytes": (0, FILM, None, True), "sent_bytes_at_end": (0, FILM, None),
    "processes_seen": ([], ["aria2c"], None), "processes_left": (["slirp4netns 7"], None, False),
    "helper_slots_during": (0, None, True), "helper_slots_after": (1, None, False), "files_left": (["a" * 24], None),
    "queue_rows": (1, None, False), "stage": ("ready", "downloading", None), "message": ("", "Cancelled"),
    "can_retry": (False, 1), "exit_code": (1, None, False, -15), "journal_lock_free": (False, None),
    "acted_alone": (True, None, 0), "app_limit_seconds": (0, None, True), "seconds_to_failure": (181, None, -1),
}


@pytest.mark.parametrize("case", cases.CASES)
def test_every_wrong_fact_is_named(case):
    facts = proved(case)
    assert facts.keys() <= WRONG.keys() | {"finished"}
    for name in facts.keys() & WRONG.keys():
        for value in WRONG[name]:
            assert name in cases.problems(case, {**facts, name: value}), (name, value)
    if case != "failure":
        good = facts["finished"]
        for change in ({"actual_sha256": "d" * 64}, {"actual_sha256": None}, {"expected_sha256": "c"},
                       {"queue_ready": False}, {"peer_payload_bytes": FILM - 1}, {"peer_payload_bytes": None}):
            assert cases.problems(case, {**facts, "finished": {**good, **change}}) == ["finished"]
        assert cases.problems(case, {**facts, "finished": "skipped"}) == ["finished"]


def test_the_words_and_the_limit_are_the_apps_own(tmp_path):
    assert cases.SHOWS["cancel"][1] == guest_messages.DOWNLOAD_CANCELLED
    assert cases.SHOWS["stop"][1] == link_acquisition.INTERRUPTED_MESSAGE
    (tmp_path / "acquisition-journal.json").write_text(json.dumps({"schema": 1, "jobs": [
        {"id": "a" * 24, "kind": "magnet", "identity": "b" * 40, "stage": "downloading"}]}), encoding="utf-8")
    journal = link_acquisition._JobJournal(tmp_path)
    try:
        (job,) = journal.load()
    finally:
        journal.close()
    assert cases.SHOWS["kill"] == (job.stage, job.error)
    assert cases.RECORDS >= {path.name for path in tmp_path.iterdir()}
    source = Path(link_acquisition.__file__).read_text(encoding="utf-8")
    assert f'"{cases.SHOWS["failure"][1]}"' in source and '"--bt-stop-timeout=120"' in source


@pytest.fixture
def family(tmp_path):
    """An app, its launcher, and a tool in a session of its own, as the real launcher starts them."""
    launcher = tmp_path / cases.LAUNCHER
    launcher.write_text("import subprocess, sys, time\n"
                        "tool = subprocess.Popen(['sleep', '60'], start_new_session=True)\n"
                        "print(tool.pid, flush=True)\ntime.sleep(60)\n", encoding="utf-8")
    app = subprocess.Popen([sys.executable, "-c", "import subprocess, sys\nsubprocess.run(sys.argv[1:])",
                            sys.executable, "-EsB", str(launcher)], stdout=subprocess.PIPE, text=True)
    tool = int(app.stdout.readline())
    worker = cases.Worker(app.pid)
    yield app, worker, tool
    worker.end()
    app.kill()
    app.wait(10)
    app.stdout.close()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads Linux /proc and file locks")
def test_a_tool_that_outlives_its_launcher_is_found_by_what_this_run_started(family):
    _app, worker, tool = family
    (launcher,) = (pid for (pid, _), kind in worker.known.items() if kind == "launcher")
    assert sorted(worker.left()) == sorted([f"launcher {launcher}", f"sleep {tool}"])
    cases.os.kill(launcher, cases.signal.SIGKILL)
    deadline = time.monotonic() + 10
    while len(worker.left()) > 1 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert worker.left() == [f"sleep {tool}"]  # its parent is gone, and it still counts
    worker.end()
    while worker.left() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert worker.left() == []


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads Linux /proc and file locks")
def test_another_process_with_a_used_number_is_not_ours(family):
    _app, worker, tool = family
    worker.known = {(tool, "1"): "aria2c"}  # the same number, another start time
    worker.app = -1
    assert worker.left() == []


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads Linux /proc and file locks")
def test_a_held_place_and_a_held_journal_are_seen_and_free_ones_are_not(tmp_path, monkeypatch):
    import fcntl
    monkeypatch.setattr(cases, "SLOTS", str(tmp_path))
    monkeypatch.setattr(cases, "command", lambda *args: subprocess.run(
        args[1:], capture_output=True, text=True, timeout=30, check=True).stdout)  # as it is, without sudo
    assert cases.slots_held() == 0
    uid = cases.os.getuid()
    for name in (f"{uid}.0", f"{uid}.1", f"{uid + 1}.0", ".acquisition.lock"):
        (tmp_path / name).write_bytes(b"")
    assert cases.slots_held() == 0 and cases.lock_is_free(tmp_path)
    with (tmp_path / f"{uid}.1").open() as mine, (tmp_path / f"{uid + 1}.0").open() as other, \
            (tmp_path / ".acquisition.lock").open() as journal:
        for lock in (mine, other, journal):
            fcntl.flock(lock, fcntl.LOCK_EX)
        assert cases.slots_held() == 1 and not cases.lock_is_free(tmp_path)
    assert cases.slots_held() == 0 and cases.lock_is_free(tmp_path)


class Host:
    """An app and seeder that do what the real ones do, or what ``faults`` says."""

    def __init__(self, tmp_path, faults):
        self.faults, self.did = faults, []
        self.store = tmp_path / "link-acquisitions"
        self.store.mkdir()
        (tmp_path / "film.mkv").write_bytes(b"x" * FILM)
        for name in cases.RECORDS:
            (self.store / name).write_bytes(b"")
        self.sandbox, self.room, self.swarm, self.process = self, self, self, self
        self.root, self.film, self.pid = tmp_path, tmp_path / "film.mkv", 1
        self.digest, self.now = "d" * 40, {"stage": "downloading", "received": 16384}

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.did.append("closed")

    def set_up(self):
        self.did.append("set up")

    def start(self):
        self.did.append("started")

    def limit(self, rate):
        self.did.append(f"limit {rate}")

    def sent(self):
        return 32768

    def seen(self):
        return {"denied_peer_connections": 0, "info_hashes": [self.digest], **self.faults.get("seen", {})}

    def queue_ids(self):
        return []

    def state(self):
        return {"link_jobs": [self.now] * self.faults.get("rows", 1)}

    def add(self, request):
        if request == "interrupted":
            (self.store / "job").mkdir()
        self.did.append(f"add {request}")
        return "job"

    def ended_as(self, case, *, keep=False):
        stage, message = cases.SHOWS[case]
        self.now = {"stage": stage, "error": message, "can_retry": True, **self.faults.get("row", {})}
        if not keep and not self.faults.get("folder"):
            (self.store / "job").rmdir()

    def ask(self, path, **body):
        self.did.append(path)
        if path == "/cancel":
            self.ended_as("cancel")
        return {"id": "job"}

    def end(self, number):
        self.did.append(f"signal {number}")
        self.ended_as("kill" if number == 9 else "stop", keep=number == 9)
        return -9 if number == 9 else 0

    def seeder_leaves(self):
        self.did.append("seeder leaves")
        self.ended_as("failure")

    def row(self, _job):
        return self.now

    def wait(self, _job, _done, _seconds):
        return self.now

    def finish(self, _job, _before, besides=""):
        self.did.append(f"finish besides {besides}")
        return proved("cancel")["finished"]


@pytest.fixture
def play(monkeypatch, tmp_path):
    """One case, as the hosted check runs it, with a pretended app; returns the facts and the host."""
    def run(case, **faults):
        host, facts = Host(tmp_path, faults), {}
        slots = iter([1, *[faults.get("slots", 0)] * 1000])

        class Worker:
            def __init__(self, _app):
                # Asked again after a restart, when nothing may have been started.
                self.known = {} if "started" in host.did[2:] and not faults.get("alone") else {1: 1}
                self.gone = []

            def seen(self):
                return faults.get("tools", list(cases.SEEN))

            def option(self, name):
                return {"--bt-stop-timeout": "120"}[name]

            def left(self):
                return faults.get("left", [])

            def end(self):
                host.did.append("cleared")
        monkeypatch.setattr(cases, "Worker", Worker)
        monkeypatch.setattr(cases, "slots_held", lambda: next(slots))
        monkeypatch.setattr(cases, "GONE_WITHIN", 0.0)
        monkeypatch.setattr(cases, "lock_is_free", lambda _folder: not faults.get("locked"))
        monkeypatch.setattr(cases, "make_film", lambda _path: host.film)
        monkeypatch.setattr(cases, "Swarm", lambda *_: host)
        monkeypatch.setattr(cases, "App", lambda *_: host)
        try:
            cases.run("/app", tmp_path, case, facts)
        finally:
            assert not (tmp_path / f"swarm-{case}").exists() and host.did[-1] == "closed"
        return facts, host
    return run


AFTER = {"cancel": ["/cancel", "cleared", "limit 0", "add again"],
         "stop": ["signal 15", "cleared", "started", "limit 0", "/retry"],
         "kill": ["signal 9", "cleared", "started", "limit 0", "/retry"],
         "failure": ["seeder leaves", "cleared"]}


@pytest.mark.parametrize("case", cases.CASES)
def test_each_case_runs_in_mid_download_and_leaves_its_proof(play, case):
    facts, host = play(case)
    assert cases.problems(case, facts) == []
    last = [] if case == "failure" else ["finish besides job"]
    assert host.did == ["set up", "started", f"limit {cases.SLOW}", "add interrupted", *AFTER[case], *last,
                        "closed", "closed"]


@pytest.mark.parametrize("fault, wrong", [
    ({"left": ["aria2c 7"]}, "processes_left"), ({"slots": 1}, "helper_slots_after"), ({"folder": True}, "files_left"),
    ({"row": {"error": "Something else"}}, "message"), ({"row": {"can_retry": False}}, "can_retry"),
    ({"tools": ["aria2c"]}, "no download under way"), ({"seen": {"denied_peer_connections": 1}}, "more than its own film"),
])
@pytest.mark.parametrize("case", ["cancel", "stop", "failure"])
def test_a_case_that_leaves_something_fails(play, case, fault, wrong):
    with pytest.raises(LifecycleError, match=wrong):
        play(case, **fault)


@pytest.mark.parametrize("fault, wrong", [({"locked": True}, "journal_lock_free"), ({"rows": 2}, "acted_alone"),
                                          ({"alone": True}, "acted_alone")])
@pytest.mark.parametrize("case", ["stop", "kill"])
def test_a_restart_that_holds_a_lock_or_acts_by_itself_fails(play, case, fault, wrong):
    with pytest.raises(LifecycleError, match=wrong):
        play(case, **fault)
