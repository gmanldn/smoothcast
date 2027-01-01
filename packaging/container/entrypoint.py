#!/usr/bin/env python3
"""Container entry point for the windowless SmoothCast room (#9942). Standard library only.

Chooses where the room listens, seeds the media folder on first run, prints how to reach the
room and what to type into the Jellyfin app on a TV, then replaces itself with ``smoothcast
--core``. ``--healthcheck`` asks the running room for its page and exits 0 when it answers.
"""
from __future__ import annotations

import errno
import ipaddress
import json
import os
import secrets
import socket
import sys
import urllib.request
from pathlib import Path

DEFAULT_PORT = 8666
TV_APPS_PORT = 8096               # what every Jellyfin app tries first
PIN_LENGTH = 6                    # the room's sign-in takes six digits
MEDIA = Path("/media")
FOLDERS = ("XDG_CONFIG_HOME", "XDG_CACHE_HOME")
APP_DIR = "cast-control"


def lan_address() -> str:
    """This machine's LAN IPv4, found without sending a packet; loopback when there is none."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 9))                 # TEST-NET-1: routing only, nothing is sent
        return probe.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        probe.close()


def choose_bind(env: dict, detect=lan_address) -> tuple[str, int]:
    """Address and port to serve on. Only loopback or a private IPv4 is ever accepted."""
    host = (env.get("SMOOTHCAST_PORTAL_BIND") or "").strip() or detect()
    try:
        address = ipaddress.IPv4Address(host)
    except ValueError:
        raise SystemExit(f"SMOOTHCAST_PORTAL_BIND must be an IPv4 address, not {host!r}.") from None
    if address.is_unspecified or not (address.is_loopback or address.is_private):
        raise SystemExit(
            f"Refusing to serve the room on {address}: SmoothCast listens only on a home-network address. "
            "Run the container with host networking, or set SMOOTHCAST_PORTAL_BIND to this machine's LAN address.")
    return str(address), port_setting(env, "SMOOTHCAST_PORTAL_PORT", DEFAULT_PORT)


def port_setting(env: dict, name: str, default: int) -> int:
    raw = (env.get(name) or "").strip() or str(default)
    if not raw.isdigit() or not 1024 <= int(raw) <= 65535:
        raise SystemExit(f"{name} must be a port from 1024 to 65535, not {raw!r}.")
    return int(raw)


def own_network(interfaces: Path = Path("/sys/class/net")) -> bool:
    """Whether this container has a private network of its own, where no TV can reach it.

    Such a container sees only virtual interfaces. With host networking it sees the real card, or
    Docker's bridges; a container with its own address at home (macvlan) has an interface of a named kind.
    """
    try:
        cards = [card for card in interfaces.iterdir() if card.name != "lo"]
        return bool(cards) and not any(
            (card / "device").exists() or (card / "bridge").is_dir() or "DEVTYPE=" in (card / "uevent").read_text()
            for card in cards)
    except OSError:
        return False                    # cannot tell: say nothing rather than something wrong


def tv_apps_wanted(env: dict) -> bool:
    """As the room decides (``settings.tv_apps_wanted``): the variable first, then the saved switch."""
    forced = (env.get("SMOOTHCAST_TV_APPS") or "").strip()
    if forced:
        if forced not in ("0", "1"):
            raise SystemExit(f"SMOOTHCAST_TV_APPS must be 1 (on) or 0 (off), not {forced!r}.")
        return forced == "1"
    try:
        saved = json.loads(config_file(env).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(saved, dict) and saved.get("tv_apps") is True


def port_taken(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)      # as the server itself binds
        try:
            probe.bind((host, port))
        except OSError as error:
            return error.errno == errno.EADDRINUSE
    return False


def tv_apps_lines(env: dict, host: str, room_port: int, private: bool) -> list[str]:
    """What to type into a Jellyfin app on a TV in this house, or why that cannot work."""
    if not tv_apps_wanted(env):
        return ["TV apps: off. Set SMOOTHCAST_TV_APPS=1 to play these films from the Jellyfin app on your TV."]
    port = port_setting(env, "SMOOTHCAST_TV_APPS_PORT", TV_APPS_PORT)
    if port == room_port:
        raise SystemExit("SMOOTHCAST_TV_APPS_PORT and SMOOTHCAST_PORTAL_PORT must be different.")
    if port_taken(host, port):
        return [f"TV apps: NOT STARTED. Port {port} is already used on this computer, perhaps by a real Jellyfin. "
                f"Set SMOOTHCAST_TV_APPS_PORT to a free port, for example {port + 1}, and start again."]
    password = ("no password" if env.get("SMOOTHCAST_PORTAL_PIN_REQUIRED") == "0" else "the room PIN as the password")
    sign_in = f"Sign in there with any name and {password}."
    if private:
        return [f"TV apps: on, port {port}, but not with host networking: TVs cannot find this room by themselves. If "
                f"you published the port, enter http://<this computer's address>:{port} in the Jellyfin app.", sign_in]
    return [f"TV apps: in the Jellyfin app on your TV, enter http://{host}:{port} as the server.", sign_in]


def check_folders(env: dict) -> None:
    """A volume this user cannot write is the usual NAS mistake: say so before the room fails on it."""
    for name in FOLDERS:
        folder = env.get(name)
        if folder and Path(folder).is_dir() and not os.access(folder, os.W_OK | os.X_OK):
            raise SystemExit(f"{folder} is not writable by user {os.getuid()}:{os.getgid()}. Use a named volume, "
                             f"or run `chown -R {os.getuid()}:{os.getgid()}` on the folder you mounted there.")


def media_problem(media: Path) -> str | None:
    """What stops the mounted library from being read; None when it can be."""
    if not media.is_dir():
        return f"No media folder is mounted at {media}; add folders later in Settings, Folders."
    try:
        entries = list(os.scandir(media))
    except OSError:
        entries, closed = [], [str(media)]
    else:
        closed = [entry.path for entry in entries if entry.is_dir() and not os.access(entry.path, os.R_OK | os.X_OK)]
    if closed:
        return (f"User {os.getuid()}:{os.getgid()} may not read {', '.join(sorted(closed)[:3])}. "
                "Run the container as the user who owns your media (`user: \"uid:gid\"`).")
    return None if entries else f"{media} is empty: mount your films and music there."


def config_file(env: dict) -> Path:
    home = Path(env.get("HOME") or "/home/smoothcast")
    return Path(env.get("XDG_CONFIG_HOME") or home / ".config") / APP_DIR / "config.json"


def seed_media(env: dict, media: Path = MEDIA) -> bool:
    """First run only: share the mounted media folder. An existing config is never touched."""
    target = config_file(env)
    if target.exists() or not media.is_dir():
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    row = {"path": str(media), "label": "Media", "kind": "auto", "shared": True}
    temporary = target.with_name(target.name + ".seed")
    temporary.write_text(json.dumps({"library_folders": [row]}, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, target)
    return True


def plan(env: dict, detect=lan_address, media: Path = MEDIA, private=own_network) -> dict:
    """Everything decided before the room starts: the environment to run with and what to say."""
    if os.geteuid() == 0:
        raise SystemExit("Run this container as its own user, not root: SmoothCast refuses to keep its "
                         "settings as root. Remove any `--user 0` option.")
    host, port = choose_bind(env, detect)
    out = dict(env)
    out["SMOOTHCAST_PORTAL_BIND"], out["SMOOTHCAST_PORTAL_PORT"] = host, str(port)
    check_folders(env)
    lines = [f"SmoothCast room: http://{host}:{port}/"]
    if ipaddress.IPv4Address(host).is_loopback:
        lines.append("Only this computer can open that address. For the whole house, use host networking or set "
                     "SMOOTHCAST_PORTAL_BIND to this computer's own network address.")
    alone = private()
    if alone:
        lines.append("This container has a network of its own, so other devices cannot open that address and no TV or "
                     "speaker will be found. Start it with host networking (--network host, or network_mode: host).")
    pin = (env.get("SMOOTHCAST_PIN") or "").strip()
    if pin and not (pin.isascii() and pin.isdigit() and len(pin) == PIN_LENGTH):
        raise SystemExit(f"SMOOTHCAST_PIN must be exactly {PIN_LENGTH} digits, as the room's sign-in expects.")
    if not pin and env.get("SMOOTHCAST_PORTAL_PIN_REQUIRED", "1") != "0":
        out["SMOOTHCAST_PIN"] = f"{secrets.randbelow(10 ** PIN_LENGTH):0{PIN_LENGTH}d}"
        lines.append(f"Room PIN for this run: {out['SMOOTHCAST_PIN']} (set SMOOTHCAST_PIN to choose your own)")
    if seed_media(env, media):
        lines.append(f"Sharing {media} as the library folder \"Media\". Change it in Settings, Folders.")
    problem = media_problem(media)
    if problem:
        lines.append(problem)
    lines += tv_apps_lines(env, host, port, alone)
    return {"env": out, "argv": ["smoothcast", "--core"], "lines": lines}


def healthy(env: dict, detect=lan_address, timeout: float = 4.0) -> bool:
    host, port = choose_bind(env, detect)
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/", timeout=timeout) as reply:  # noqa: S310 - fixed scheme
            return reply.status == 200
    except (OSError, ValueError):
        return False


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["--healthcheck"]:
        return 0 if healthy(dict(os.environ)) else 1
    decided = plan(dict(os.environ))
    for line in decided["lines"]:
        print(line, flush=True)
    os.execvpe(decided["argv"][0], decided["argv"], decided["env"])
    return 127      # pragma: no cover - execvpe does not return


if __name__ == "__main__":
    raise SystemExit(main())
