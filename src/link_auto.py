"""Magnet downloads set themselves up on Linux and repair themselves (#10788).

``link_setup.prepare_room`` tries the peer launcher at every start. ``Keeper`` runs beside the room: it
fetches our own programs where the system has none, looks every ten minutes whether the worker is still
qualified, and sets it up again when something changed. The attack test decides, as it always did. The
host's magnet switch turns all of this off, and an explicit ``--setup-http`` is remembered.
"""
from __future__ import annotations

from collections.abc import Callable
import os
import re
import sys
import threading
import time

import error_log
import link_provision
import link_tools
import link_ubuntu_limit
import paths
import store
import task_runtime

LOOK_AGAIN = 600.0  # also how soon a program the host installs is noticed
GAPS = (60.0, 300.0, 1800.0, 7200.0, 21600.0)  # after a failed download or attack test
BUSY = 60.0
PREPARING = "Getting magnet downloads ready…"
HTTP_CHOSEN = ("Magnet downloads are off because this computer was set up with --setup-http. "
               "Choose Check again to turn them on.")
_lock = threading.Lock()
_state = {"state": "", "message": ""}


def status() -> dict:
    """``state`` is "", "preparing", "ready" or "failed"; ``message`` is one sentence for the host."""
    with _lock:
        return dict(_state)


def without_paths(text: str) -> str:
    """*text* for the host's page. A path names the account, and the launcher or the system may put one in."""
    return re.sub(r"""(['"])/.*?\1|(?<![\w./:])/[^\s'",;)]+""", "a file", text)


def say(state: str, message: str = "") -> None:
    shown = without_paths(message)
    if shown != message:
        error_log.log("Magnet download setup: " + message, code="cast.backend_failure")
    with _lock:
        _state.update(state=state, message=shown)


def _choice():
    return paths.config_dir() / "link-launcher-choice"


def choose_http(chosen: bool) -> None:
    """Remember that the host asked for the web-only launcher by name, or forget it."""
    if chosen:
        store.replace_bytes(_choice(), b"http\n", mode=0o600)
    else:
        _choice().unlink(missing_ok=True)


def http_chosen() -> bool:
    return _choice().is_file()


def wanted(kinds) -> bool:
    """Whether this computer should have the peer launcher without anybody asking."""
    return ("magnet" in kinds and sys.platform.startswith("linux") and link_tools.user_id() != 0
            and not os.environ.get("SMOOTHCAST_LINK_SANDBOX") and not http_chosen()
            and not link_ubuntu_limit.namespace_block())


def lacking(provider) -> str:
    """One sentence naming the programs only the host can add; empty when there are none."""
    packages = {name: link_tools.PACKAGES[name] for name in link_tools.missing()}
    for name, path, package in (("curl", provider.search_curl, "curl"), ("ffprobe", provider.probe, "ffmpeg")):
        if not path:
            packages[name] = package
    if not packages:
        return ""
    return (f"Magnet downloads are off: this computer has no {' or '.join(packages)}. Install "
            f"{', '.join(packages.values())} with its package manager, and SmoothCast turns downloads on by itself.")


def failed(reason: str) -> None:
    say("failed", "Magnet downloads are off: the safety check did not pass ("
        + " ".join(reason.split())[:300].rstrip(" .") + "). Search and casting still work.")


def _files(provider) -> tuple:
    """Changes whenever a program, the launcher or its policy changes."""
    facts = []
    for path in (provider.tools.get("magnet"), provider.search_curl, provider.probe):
        try:
            info = os.stat(path or "")
            facts.append((path, info.st_size, info.st_mtime_ns))
        except OSError:
            facts.append((path, 0, 0))
    try:
        return (link_provision._wrapper_body(peer=True), *facts)
    except OSError:
        return tuple(facts)


class Keeper:
    """One look at a time; ``step`` returns how long to wait for the next."""

    def __init__(self, room: Callable[[], object], fresh: Callable[[], object], refresh: Callable[[], object],
                 busy: Callable[[], bool], prepare: Callable[[object], tuple[bool, str]],
                 cancelled: Callable[[], bool] = lambda: False) -> None:
        self._room, self._fresh, self._refresh = room, fresh, refresh
        self._busy, self._prepare, self._cancelled = busy, prepare, cancelled
        self._failures, self._next = 0, 0.0
        self._tried: tuple = ()
        self._refusals, self._ask_again = 0, 0.0

    @staticmethod
    def _ready(provider) -> bool:
        return provider.capabilities().get("magnet") is True

    def _later(self, provider) -> float:
        """Wait longer after every failure, unless a program or the policy changes first."""
        files = _files(provider)
        self._failures = self._failures + 1 if files == self._tried else 1
        gap = GAPS[min(self._failures, len(GAPS)) - 1]
        self._tried, self._next = files, time.monotonic() + gap
        return min(gap, LOOK_AGAIN)

    def _moved(self) -> bool:
        """Bring our own slirp4netns for a worker that runs with the system's. A new download stops this."""
        if not link_tools.to_prefer() or self._busy() or time.monotonic() < self._ask_again:
            return False
        if link_tools.fetch_preferred(lambda: self._cancelled() or self._busy()):
            self._refusals = 0
            return True
        if not self._busy():
            self._refusals += 1
            self._ask_again = time.monotonic() + GAPS[min(self._refusals, len(GAPS)) - 1]
        return False

    def step(self) -> float:
        room = self._room()
        if not wanted(getattr(room, "kinds", ())):
            say("", HTTP_CHOSEN if "magnet" in getattr(room, "kinds", ()) and http_chosen() else "")
            return LOOK_AGAIN
        provider = self._fresh()
        if self._ready(provider):
            if not self._ready(room):
                self._refresh()  # a running download defers this; the next look asks again
            self._failures, self._tried = 0, ()
            say("ready")
            link_tools.prune()
            if not self._moved():
                return BUSY if link_tools.to_prefer() and self._busy() else LOOK_AGAIN
            provider = self._fresh()  # the launcher names our copy now, and has to pass the attack test with it
        if self._busy():
            return BUSY  # a download still uses the launcher that is there
        left = self._next - time.monotonic()
        if left > 0 and _files(provider) == self._tried:
            return min(left, LOOK_AGAIN)
        if reason := lacking(provider):
            say("failed", reason)
            return LOOK_AGAIN
        say("preparing", PREPARING)
        try:
            link_tools.fetch_missing(cancelled=self._cancelled)
        except link_tools.FetchError as exc:
            say("failed", f"Magnet downloads are off for now and SmoothCast tries again by itself: {exc}")
            return self._later(self._fresh())
        provider = self._fresh()
        ok, message = self._prepare(provider)
        self._refresh()
        provider = self._fresh()
        if ok and self._ready(provider):
            say("ready")
            return LOOK_AGAIN
        if status()["state"] != "failed":
            failed(message)
        return self._later(provider)

    def run(self, scope: task_runtime.Scope) -> None:
        # The room's own start tries first when every program is there already.
        delay = 1.0 if link_tools.to_fetch() or link_tools.to_prefer() else BUSY
        while not scope.wait(delay):
            try:
                delay = self.step()
            except Exception:  # noqa: BLE001 - magnet downloads never stop the room
                error_log.log("Magnet download setup failed", exc_info=True, code="cast.backend_failure")
                delay = LOOK_AGAIN


def start(links, prepare, provider) -> task_runtime.Scope | None:
    """Look after the worker of this room until the returned scope is cancelled; *provider* makes a new one."""
    if not sys.platform.startswith("linux") or os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
        return None
    runtime = task_runtime.shared()
    scope = runtime.scope()

    def busy() -> bool:
        jobs = getattr(links.server, "link_jobs", None)
        asked = getattr(jobs, "rebind_busy", None)
        return bool(callable(asked) and asked())

    keeper = Keeper(lambda: links.provider, lambda: provider(links.provider.kinds),
                    links.refresh_readiness, busy, prepare, lambda: scope.cancelled)
    if runtime.spawn_daemon("magnet-setup", scope, keeper.run) is None:
        return None
    return scope
