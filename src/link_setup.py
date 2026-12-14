"""Off-thread owner setup for link isolation: install the launcher, attack-test it (#588).

Never enables a provider. GTK-free so Preferences can call it from a worker thread.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

import link_provision

_LOCK = threading.Lock()


def _qualify_builtin(provider, launcher: str) -> tuple[bool, str]:
    """Only trust tools that actually execute through the isolated launcher."""
    import link_sandbox_probe as probe

    candidates = {
        name: (path, flag) for name, path, flag in (
            ("yt-dlp", provider.tools["youtube"], "--version"),
            ("ffprobe", provider.probe, "-version"),
            ("curl", provider.archive_curl, "--version"),
        ) if path
    }
    if link_provision.is_peer_launcher(launcher) and provider.tools.get("magnet"):
        candidates["aria2c"] = (provider.tools["magnet"], "--version")
    if not candidates:
        return False, "No search tools installed."
    required = {name: path for name, (path, _flag) in candidates.items()}
    if probe.is_verified(launcher, required):
        return True, "Search isolation already qualified."
    identity = probe._identity(launcher)
    result = probe.qualify(launcher, python=str(Path(sys.executable).resolve()))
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
                                      stderr=subprocess.DEVNULL, timeout=10, check=False)
            except (OSError, subprocess.TimeoutExpired):
                continue
            if done.returncode == 0 and before == probe._identity(path):
                engines[name], observed[name] = path, before
    if identity is None or identity != probe._identity(launcher):
        return False, "Search launcher changed during qualification."
    if not probe.save(launcher, result, engines, observed):
        return False, "Could not save search isolation evidence."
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
        ok, message = link_provision.install()
        if not ok:
            return False, message
        ok, message = _qualify_builtin(provider, message)
        if ok:
            provider.launcher = link_provision.default_launcher()
        return ok, message


def setup_and_qualify() -> tuple[bool, str]:
    """Manual setup uses the same engine-bound qualification as startup."""
    import link_acquisition

    with _LOCK:
        ok, message = link_provision.install()
        if not ok:
            return False, message
        provider = link_acquisition.CommandProvider(launcher=message)
        return _qualify_builtin(provider, message)


def start_setup(on_done) -> None:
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
    if rt.submit("disk", scope, lambda _s: setup_and_qualify(), finish) is None:
        on_done(False, "Setup could not start because SmoothCast is shutting down.")
