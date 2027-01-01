"""Owner-facing availability of the isolated link workers (#588).

Pure and GTK-free: turns ``CommandProvider.readiness()`` plus what the running
room reports into one row per provider with a status (``ready``, ``off``,
``restart``, ``missing`` or ``failed``) and platform repair steps. Only reads
PATH/file facts already gathered by the provider; never runs a program,
contacts a source or claims the isolation launcher is secure.
"""
from __future__ import annotations

import os
import sys

LABELS = {"youtube": "YouTube", "magnet": "BitTorrent magnets"}
ENGINE = {"youtube": "yt-dlp", "magnet": "aria2c"}
LAUNCHER = "owner-configured isolation launcher"
_INSTALL = {
    "linux": {"yt-dlp": "install yt-dlp with your package manager or 'pipx install yt-dlp'",
              "aria2c": "install aria2 with your package manager",
              "ffprobe": "install ffmpeg (it provides ffprobe) with your package manager"},
    "darwin": {"yt-dlp": "run 'brew install yt-dlp'", "aria2c": "run 'brew install aria2'",
               "ffprobe": "run 'brew install ffmpeg' (it provides ffprobe)"},
    "win32": {"yt-dlp": "run 'winget install yt-dlp.yt-dlp'",
              "aria2c": "run 'winget install aria2.aria2'",
              "ffprobe": "run 'winget install Gyan.FFmpeg' (it provides ffprobe)"},
}
_MAX_MISSING = 8
_MAX_NAME = 80
_PLATFORM = "supported platform (Linux, macOS or Windows)"
_PLATFORM_HELP = "link acquisition is not qualified on this operating system; use Linux, macOS or Windows"
_LAUNCHER_HELP = "run 'smoothcast --link-check --setup' to install and attack-test the bundled bubblewrap launcher (needs the 'bubblewrap' package); for BitTorrent, install slirp4netns, nftables and iproute2, then run 'smoothcast --link-check --setup-peer' as the unprivileged owner, or configure your own qualified launcher in SMOOTHCAST_LINK_SANDBOX"
_LAUNCHER_HELP_OTHER = "set SMOOTHCAST_LINK_SANDBOX to an executable launcher that blocks local and private network access and limits files, disk, processes and time; the shipped reference launcher uses bubblewrap and is Linux-only, so this platform needs its own launcher and 'smoothcast --link-check --qualify' must pass before it is trusted"
_QUALIFY = "qualified isolation (run smoothcast --link-check --qualify)"
_QUALIFY_STEP = "run 'smoothcast --link-check --qualify' to attack-test the launcher before it is trusted"


def _launcher_help(system: str) -> str:
    return _LAUNCHER_HELP if system == "linux" else _LAUNCHER_HELP_OTHER


def _platform(name: str | None) -> str:
    name = name if isinstance(name, str) and name else sys.platform
    if name.startswith(("win", "cygwin")):
        return "win32"
    if name.startswith("darwin"):
        return "darwin"
    if name.startswith("linux"):
        return "linux"
    return "unsupported"


def rows(readiness: dict, *, running: dict | None = None, platform: str | None = None) -> list[dict]:
    """One row per provider; ``running`` is the live room's ``LinkJobs.capabilities()``."""
    system = _platform(platform)
    running = running if isinstance(running, dict) else None
    out = []
    for kind in ("youtube", "magnet"):
        info = readiness.get(kind) if isinstance(readiness, dict) else None
        info = info if isinstance(info, dict) else {}
        raw_missing = info.get("missing", ())
        if isinstance(raw_missing, str):
            raw_missing = (raw_missing,)
        elif not isinstance(raw_missing, (list, tuple, set, frozenset)):
            raw_missing = ()
        # Names come from readiness facts: keep them short plain strings only.
        missing = []
        for name in list(raw_missing)[:_MAX_MISSING]:
            if isinstance(name, str) and name.strip():
                name = " ".join(name.split())[:_MAX_NAME]
                if name not in missing:
                    missing.append(name)
        if system == "unsupported" and _PLATFORM not in missing:
            missing.append(_PLATFORM)
        enabled = bool(info.get("enabled_by_owner"))
        verified = bool(info.get("isolation_verified"))
        live = bool(running and running.get(kind))
        if missing:
            status = "missing"
            summary = "Missing: " + ", ".join(missing) + "."
        elif not enabled:
            status = "off"
            summary = "Ready to enable. Owner permission is off."
        elif live:
            status = "ready"
            summary = ("Available. Isolation passed the attack-test probe (smoothcast --link-check --qualify)."
                       if verified else "Available. Isolation is set by your launcher; SmoothCast cannot verify it.")
        elif running is None:
            status = "restart"
            summary = "Enabled; restart the room to start the worker."
        else:
            status = "failed"
            summary = "Enabled but the room could not start the worker (check disk space and storage)."
        steps = [_launcher_help(system) if name == LAUNCHER else _QUALIFY_STEP if name == _QUALIFY
                 else _PLATFORM_HELP if name == _PLATFORM else
                 _INSTALL.get(system, {}).get(name, "install " + name) for name in missing]
        if enabled and not verified and _QUALIFY not in missing:
            steps.append(_QUALIFY_STEP)
        if system == "linux" and kind == "magnet" and not verified and _QUALIFY in missing:
            steps.append("for the bundled peer launcher, install slirp4netns, nftables and iproute2; run smoothcast --link-check --setup-peer as the unprivileged owner")
        out.append({"kind": kind, "label": LABELS[kind], "status": status,
                    "summary": summary, "repair": steps})
    return out


def download_tools_notice() -> str:
    """What a BitTorrent worker still needs installed here, and the command; else empty (#9905).

    An automatic update switches SmoothCast's own files and never installs system
    packages, so an older install stays without a tool that newer setups add.
    Only looks for files: never installs, runs a tool or selects the peer worker.
    """
    import link_provision
    import link_tools
    import link_ubuntu_limit
    if link_provision.unsupported_platform() or link_ubuntu_limit.namespace_block():
        return ""  # no package can help
    packages = {"aria2c": "aria2"}
    custom = os.environ.get("SMOOTHCAST_LINK_SANDBOX")
    if not custom:  # an owner's own launcher has its own needs
        packages.update({"bwrap": "bubblewrap", **link_provision._PEER_PACKAGES})
    missing = [package for tool, package in packages.items() if not link_provision._peer_tool(tool)
               and (custom or not link_tools.offered(tool))]  # the rest SmoothCast fetches itself
    if not missing:
        return ""
    return ("Magnet downloads need " + ", ".join(missing) + ". SmoothCast updates do not install system packages. "
            "Install on the SmoothCast computer (Debian or Ubuntu: sudo apt install " + " ".join(missing)
            + "); SmoothCast then turns downloads on by itself. Casting is not affected.")


def subtitle(row: dict) -> str:
    """Compact line for a settings row: status plus the first repair step."""
    return row["summary"] + (" To fix: " + row["repair"][0] + "." if row["repair"] else "")


def describe_switches(owner, cfg: dict, switches: dict) -> None:
    """Set the two Preferences switch subtitles from PATH/file facts (never launches tools)."""
    import link_acquisition
    provider = link_acquisition.CommandProvider(
        kind for kind in ("youtube", "magnet") if cfg.get("portal_link_" + kind) is True)
    jobs = getattr(getattr(getattr(owner, "_portal", None), "server", None), "link_jobs", None)
    try:
        running = jobs.capabilities() if jobs is not None else None
    except Exception:  # noqa: BLE001 - UI boundary on a duck-typed room object; a broken room must not break Preferences, show "restart"
        running = None
    notes = {"youtube": "Authorised single videos only.", "magnet": "Authorised public torrents only."}
    for row in rows(provider.readiness(), running=running):
        switches["portal_link_" + row["kind"]].set_subtitle(
            notes[row["kind"]] + " " + subtitle(row) + " Changes apply after a room restart.")
