"""A real magnet download that is cancelled, cut off by a restart, or loses its source (#10498).

The swarm is ``controlled_swarm.py``'s own, with its seeder slowed, so that each case starts in the
middle of a download. Every case has a new profile and leaves its facts in the receipt, passed or
not. ``problems`` says what is wrong with them, here and again in the release gate.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import signal
import time

from controlled_swarm import App, Swarm, command, ended, make_film, need

CASES = ("cancel", "stop", "kill", "failure")
TOOLS = ("aria2c", "bwrap", "slirp4netns")
LAUNCHER = "link_sandbox_peer.py"
SEEN = [*TOOLS, "launcher"]
SLOW = "8192"  # bytes in a second: the film takes over a minute, far longer than GONE_WITHIN
GONE_WITHIN = 15.0
LATE = 60  # seconds over the app's own limit: aria2 counts from the last byte, and the app then clears up
# What the room must show, in the app's own words: stage and text.
SHOWS = {
    "cancel": ("cancelled", "That download was stopped before it finished. Choose the link again if you still want it."),
    "stop": ("cancelled", "Interrupted by a room restart. Use Retry to download it again."),
    "kill": ("failed", "Interrupted by a room restart. Any room participant can retry or remove it."),
    "failure": ("failed", "The download failed, or the source is unavailable."),
}
SIGKILL = 9  # by number: the release gate reads this module on Windows too, which has no such name
EXIT = {"stop": 0, "kill": -SIGKILL}
RECORDS = {".acquisition.lock", "acquisition-journal.json", "acquisition-journal.json.lock"}
SLOTS = "/run/smoothcast-link"  # packaging/ubuntu/link_namespace.c: one locked file for each launcher
SLOTS_HELD = 'for f in "$1".*; do [ ! -e "$f" ] || flock -n "$f" true || echo held; done'


def _whole(value, low: int, high: float = float("inf")) -> bool:
    return type(value) is int and low <= value <= high


def _finished(done: object, size: int) -> bool:
    if not isinstance(done, dict):
        return False
    digest = done.get("expected_sha256")
    return (isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest) is not None
            and done.get("actual_sha256") == digest and done.get("queue_ready") is True
            and size > 0 and _whole(done.get("peer_payload_bytes"), size))


def problems(case: str, facts: object) -> list[str]:
    """The names of the facts that are missing or wrong; none for a case that is proved."""
    if not isinstance(facts, dict):
        return ["facts"]
    size = facts["film_bytes"] if _whole(facts.get("film_bytes"), 2) else 0
    stage, message = SHOWS[case]
    good = {
        "film_bytes": size > 0,
        "received_bytes": _whole(facts.get("received_bytes"), 1, size - 1),
        # Less than the film by the time all was gone: nothing ended by simply finishing.
        "sent_bytes_at_end": _whole(facts.get("sent_bytes_at_end"), 1, size - 1),
        "processes_seen": facts.get("processes_seen") == SEEN,
        "processes_left": facts.get("processes_left") == [],
        "helper_slots_during": _whole(facts.get("helper_slots_during"), 1),
        "helper_slots_after": _whole(facts.get("helper_slots_after"), 0, 0),
        "files_left": facts.get("files_left") == [],
        "queue_rows": _whole(facts.get("queue_rows"), 0, 0),
        "stage": facts.get("stage") == stage,
        "message": facts.get("message") == message,
        "can_retry": facts.get("can_retry") is True,
    }
    if case in EXIT:
        good.update(exit_code=_whole(facts.get("exit_code"), EXIT[case], EXIT[case]),
                    journal_lock_free=facts.get("journal_lock_free") is True,
                    acted_alone=facts.get("acted_alone") is False)
    if case == "failure":
        limit = facts.get("app_limit_seconds")
        good.update(app_limit_seconds=_whole(limit, 1), seconds_to_failure=_whole(limit, 1)
                    and _whole(facts.get("seconds_to_failure"), 0, limit + LATE))
    else:
        good["finished"] = _finished(facts.get("finished"), size)
    return [name for name, ok in good.items() if not ok]


def processes(root: Path = Path("/proc")) -> dict[int, tuple[int, str, str, str]]:
    """Every process: parent, start time, state and name. Readable for all, whoever owns it."""
    table = {}
    for entry in root.glob("[0-9]*"):
        try:
            name, _, rest = (entry / "stat").read_text("utf-8", "replace").partition("(")[2].rpartition(")")
        except OSError:
            continue  # it has just ended
        fields = rest.split()
        table[int(entry.name)] = (int(fields[1]), fields[19], fields[0], name)
    return table


def arguments(pid: int) -> list[str]:
    try:
        return Path(f"/proc/{pid}/cmdline").read_text("utf-8", "replace").split("\0")
    except OSError:
        return []


class Worker:
    """The launcher the app has started, and everything below it, by number and start time."""

    def __init__(self, app: int):
        self.app, self.known = app, {}
        self.look()

    def look(self) -> dict:
        table = processes()
        below = {self.app}
        while more := {pid for pid, row in table.items() if row[0] in below} - below:
            below |= more
        for pid in below - {self.app}:
            if any(part.endswith("/" + LAUNCHER) for part in arguments(pid)[:4]):
                self.known.setdefault((pid, table[pid][1]), "launcher")
        grown = True
        while grown:
            alive = {pid for pid, start in self.known if pid in table and table[pid][1] == start}
            new = {(pid, row[1]): row[3] for pid, row in table.items() if row[0] in alive}
            grown = bool(new.keys() - self.known.keys())
            self.known = {**new, **self.known}
        return table

    def seen(self) -> list[str]:
        return [name for name in SEEN if name in self.known.values()]

    def option(self, name: str) -> str:
        """One of the download tool's own options, as it runs."""
        return next((part.partition("=")[2] for (pid, _), kind in self.known.items() if kind == "aria2c"
                     for part in arguments(pid) if part.startswith(name + "=")), "")

    def left(self) -> list[str]:
        table = self.look()
        return [f"{kind} {pid}" for (pid, start), kind in sorted(self.known.items())
                if pid in table and table[pid][1] == start and table[pid][2] not in "ZX"]

    def end(self) -> None:
        """Only what this run's own app should have ended."""
        for row in self.left():
            try:
                os.kill(int(row.split()[1]), SIGKILL)
            except OSError:
                pass


def slots_held() -> int:
    """This user's places in the package's helper that are taken now."""
    return command("sudo", "sh", "-c", SLOTS_HELD, "sh", f"{SLOTS}/{os.getuid()}").split().count("held")


def store(host: App) -> Path:
    return next(host.sandbox.root.rglob("acquisition-journal.json")).parent


def lock_is_free(folder: Path) -> bool:
    import fcntl  # the release gate reads this module on any system
    with (folder / ".acquisition.lock").open("rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True


def begin(host: App, facts: dict) -> tuple[str, Worker]:
    """A download that is under way: the seeder has sent part of the film, and every tool runs."""
    host.swarm.limit(SLOW)
    job = host.add("interrupted")
    row = host.wait(job, lambda row: ended(row) or row.get("stage") == "downloading" and row.get("received"), 120)
    worker = Worker(host.process.pid)
    facts.update(film_bytes=host.swarm.film.stat().st_size, received_bytes=row.get("received"),
                 processes_seen=worker.seen(), helper_slots_during=slots_held())
    need(row.get("stage") == "downloading" and worker.seen() == SEEN, f"no download under way: {json.dumps(facts)}")
    return job, worker


def cleared(host: App, worker: Worker, facts: dict, *, kept: str = "") -> None:
    """What is left of the download a moment after its end, apart from the app's own records."""
    deadline = time.monotonic() + GONE_WITHIN
    while (worker.left() or slots_held()) and time.monotonic() < deadline:
        time.sleep(0.25)
    facts.update(processes_left=worker.left(), helper_slots_after=slots_held(),
                 files_left=sorted(path.name for path in store(host).iterdir() if path.name not in RECORDS | {kept}))
    worker.end()


def shown(host: App, row: dict, facts: dict) -> None:
    facts.update(stage=row.get("stage"), message=row.get("error"), can_retry=row.get("can_retry"),
                 queue_rows=len(host.room.queue_ids()))


def finish(host: App, facts: dict, interrupted: str, again) -> None:
    """The same magnet once more, at full speed. Nothing was kept, so the whole film is sent again."""
    host.swarm.limit("0")
    before = host.swarm.sent()
    facts["finished"] = host.finish(again(), before, besides=interrupted)


def cancel(host: App, facts: dict) -> None:
    job, worker = begin(host, facts)
    host.ask("/cancel", id=job)
    row = host.wait(job, ended, 30)
    cleared(host, worker, facts)
    facts["sent_bytes_at_end"] = host.swarm.sent()
    shown(host, row, facts)
    finish(host, facts, job, lambda: host.add("again"))


def restart(host: App, facts: dict, number: int) -> None:
    job, worker = begin(host, facts)
    facts["exit_code"] = host.end(number)
    # After a kill the app keeps the interrupted folder: it never removes a file that may be in use.
    cleared(host, worker, facts, kept=job if number == SIGKILL else "")
    facts.update(sent_bytes_at_end=host.swarm.sent(), journal_lock_free=lock_is_free(store(host)),
                 interrupted_folder_kept=(store(host) / job).is_dir())
    host.start()
    shown(host, host.row(job), facts)
    facts["acted_alone"] = (len(host.room.state()["link_jobs"]) != 1 or facts["queue_rows"] != 0
                            or bool(Worker(host.process.pid).known))
    finish(host, facts, job, lambda: host.ask("/retry", id=job)["id"])


def stop(host: App, facts: dict) -> None:
    restart(host, facts, signal.SIGTERM)


def kill(host: App, facts: dict) -> None:
    restart(host, facts, SIGKILL)


def failure(host: App, facts: dict) -> None:
    job, worker = begin(host, facts)
    limit = int(worker.option("--bt-stop-timeout") or 0)  # how long the app lets a download stand still
    facts.update(app_limit_seconds=limit, sent_bytes_at_end=host.swarm.sent())
    host.swarm.seeder_leaves()
    began = time.monotonic()
    row = host.wait(job, ended, limit + LATE)
    facts["seconds_to_failure"] = round(time.monotonic() - began)
    cleared(host, worker, facts)
    shown(host, row, facts)


def run(app: str, work: Path, case: str, facts: dict) -> None:
    """One case in a swarm and a profile of its own. ``facts`` keeps what was seen, also on failure."""
    folder = work / f"swarm-{case}"
    (folder / "seed").mkdir(parents=True)
    try:
        with Swarm(folder, make_film(folder / "seed" / "controlled-swarm-film.mkv")) as swarm, App(app, swarm) as host:
            began = time.monotonic()
            host.set_up()
            host.start()
            {"cancel": cancel, "stop": stop, "kill": kill, "failure": failure}[case](host, facts)
            seen = swarm.seen()
            need(seen["denied_peer_connections"] == 0 and seen["info_hashes"] == [swarm.digest],
                 f"the worker asked for more than its own film: {seen}")
            facts["seconds"] = round(time.monotonic() - began)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    wrong = problems(case, facts)
    need(not wrong, f"{case}: wrong {', '.join(wrong)}: {json.dumps(facts)}")
