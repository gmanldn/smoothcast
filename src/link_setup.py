"""Off-thread owner setup for link isolation: install the launcher, attack-test it (#588).

Never enables a provider. GTK-free so Preferences can call it from a worker thread.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import threading

import link_auto
import link_provision
import link_tools
import link_ubuntu_limit

_LOCK = threading.Lock()


def _qualify_builtin(provider, launcher: str, *, require_peer=False) -> tuple[bool, str]:
    """Only trust tools that actually execute through the isolated launcher."""
    import link_sandbox_probe as probe

    candidates = {
        name: (path, flag) for name, path, flag in (
            ("yt-dlp", provider.tools["youtube"], "--version"),
            ("ffprobe", provider.probe, "-version"),
            ("curl", provider.search_curl, "--version"),
        ) if path
    }
    packaged = launcher == link_provision.packaged_launcher()
    if packaged:
        candidates.pop("curl", None)  # only for magnet search, and not part of the package
    peer = link_provision.is_peer_launcher(launcher)
    if peer and provider.tools.get("magnet"):
        candidates["aria2c"] = (provider.tools["magnet"], "--version")
    peer_tools = {"aria2c", "curl", "ffprobe"}
    if require_peer and (not peer or not peer_tools.issubset(candidates)):
        return False, "BitTorrent setup needs the peer launcher, aria2c, curl and FFprobe."
    if not candidates:
        return False, "No search tools installed."
    required = {name: path for name, (path, _flag) in candidates.items()}
    if probe.is_verified(launcher, required):
        return True, ("BitTorrent worker already qualified; restart the room if downloads remain unavailable."
                      if require_peer else "Search isolation already qualified.")
    identity = probe._identity(launcher)
    result = probe.qualify(launcher, python="" if packaged else str(Path(link_provision.interpreter()).resolve()))
    if not result.verified:
        return False, "Search isolation failed: " + result.detail
    engines, observed = {}, {}
    # The launcher binds cwd writable. Never probe with cwd at the repository,
    # installation or user's home.
    with tempfile.TemporaryDirectory(prefix="smoothcast-engine-check-") as staging:
        for name, (path, flag) in candidates.items():
            before = probe._identity(path)
            if before is None:
                continue
            try:
                done = subprocess.run([launcher, path, flag], cwd=staging,
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL, timeout=40 if packaged else 10, check=False)
            except (OSError, subprocess.TimeoutExpired):
                continue
            if done.returncode == 0 and before == probe._identity(path):
                engines[name], observed[name] = path, before
    if identity is None or identity != probe._identity(launcher):
        return False, "Search launcher changed during qualification."
    if not probe.save(launcher, result, engines, observed):
        return False, "Could not save search isolation evidence."
    if require_peer:
        if not peer_tools.issubset(engines):
            return False, "BitTorrent worker qualification incomplete: " + ", ".join(sorted(peer_tools - engines.keys())) + "."
        return True, "BitTorrent worker qualified; restart the room if downloads remain unavailable."
    if not ({"yt-dlp", "curl"} & engines.keys()):
        return False, "Neither search engine passed isolation checks."
    return True, "Qualified search tools: " + ", ".join(sorted(engines)) + "."


def prepare_room(provider, *, metadata=False) -> tuple[bool, str]:
    """Prepare bundled isolation without changing any owner permission switches.

    Run off the UI thread. Respect explicit custom launchers; never replace or
    automatically execute them. A failed probe leaves capability gates closed.
    """
    if not provider.kinds and not metadata:
        return False, "External search disabled by owner."
    if os.environ.get("SMOOTHCAST_LINK_SANDBOX"):
        return bool(provider.search_available() or provider.magnet_search_available()), (
            "Using owner-configured link isolation.")
    with _LOCK:
        automatic = link_auto.wanted(provider.kinds)
        # A worker that already runs with the system's slirp4netns goes on; Keeper moves it to ours.
        ready = not link_tools.to_fetch() and (
            not link_tools.awaited() or link_provision.is_peer_launcher(str(link_provision.wrapper_path())))
        if automatic and ready and not link_auto.lacking(provider):
            ok, message = link_provision.install(peer=True)
            if ok:
                ok, message = _qualify_builtin(provider, message, require_peer=True)
            if ok:
                provider.launcher = link_provision.default_launcher()
                link_auto.say("ready")
                return ok, message
            link_auto.failed(message)
        # Until the peer launcher passes, the web-only one keeps search and YouTube working.
        ok, message = link_provision.install(peer=False) if automatic else link_provision.install()
        if not ok:
            if link_ubuntu_limit.namespace_block():
                provider.launcher = ""  # one set up before Ubuntu's limit came on cannot run now
            return False, message
        ok, message = _qualify_builtin(provider, message)
        if ok:
            provider.launcher = link_provision.default_launcher()
        return ok, message


def setup_and_qualify(*, peer=None) -> tuple[bool, str]:
    """Manual setup uses the same engine-bound qualification as startup."""
    import link_acquisition

    if peer is True and os.environ.get("SMOOTHCAST_LINK_SANDBOX"):
        return False, "Custom isolation launcher configured; qualify its BitTorrent worker separately."
    block = link_ubuntu_limit.namespace_block()
    if not block:
        try:  # before the lock: a slow connection must not keep the room from preparing search and YouTube
            link_tools.fetch_missing(link_tools.OWN if peer is True else ("bwrap",))
        except link_tools.FetchError as exc:
            return False, str(exc)
    with _LOCK:
        if peer is True and not block:  # else no package can help
            link_auto.choose_http(False)
            missing = link_acquisition.peer_engine_preflight(link_acquisition.CommandProvider())
            if missing:
                return False, missing
        ok, message = link_provision.install(peer=True) if peer is True else link_provision.install()
        if not ok:
            return False, message
        provider = link_acquisition.CommandProvider(launcher=message)
        if peer is not True:
            return _qualify_builtin(provider, message)
        ok, message = _qualify_builtin(provider, message, require_peer=True)
        link_auto.say("ready") if ok else link_auto.failed(message)
        return ok, message


def start_setup(on_done, *, peer=None) -> None:
    """Run ``setup_and_qualify`` on the bounded disk pool; ``on_done(ok, text)`` runs on a worker."""
    import task_runtime

    def finish(result, error) -> None:
        if error is not None:
            on_done(False, f"Setup failed: {type(error).__name__}.")
        else:
            on_done(*result)

    rt = task_runtime.shared()
    # The qualification may include a second 30s peer probe; leave a bound for
    # wrapper creation and cleanup while keeping shutdown cancellation owned.
    scope = rt.scope(deadline=110.0)
    # A closed runtime or cancelled scope rejects admission; report that here so
    # the caller's button/spinner is released instead of waiting for a worker
    # that was never queued.
    if rt.submit("disk", scope, lambda _s: setup_and_qualify(peer=True) if peer is True else setup_and_qualify(), finish) is None:
        on_done(False, "Setup could not start because SmoothCast is shutting down.")
