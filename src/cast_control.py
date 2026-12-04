"""Migration bridge for launchers and updaters from before the GTK cutover (#2007). GTK-free.

The native window is gone. Installed launchers and updaters older than the cutover
still health-check and run ``src/cast_control.py`` of a newly staged generation (and
``managed_probe.APP_ENTRY`` still names it), so this file keeps that path working: it
starts (or attaches to) the windowless daemon ``sc_core_daemon.py`` and opens the web UI,
exactly like the default launch. It holds no window, no GTK and no fallback. The daemon
runs under its own name, which current updaters stop by signal (#3302) and launchers
recognise (#3374). Delete this file once no supported installation predates the cutover.
"""
from __future__ import annotations

import sys

import daemon_launch


def main() -> int:
    args = sys.argv[1:]
    if "--self-test" in args:
        # The GTK self-test harness has nothing left to test; never start a service for it.
        print("SmoothCast has no native window to self-test any more (#2007).", file=sys.stderr)
        return 2
    import browser_open
    return daemon_launch.main(args, opener=browser_open.make_opener())


if __name__ == "__main__":
    raise SystemExit(main())
