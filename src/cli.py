"""Tiny GTK-free entry point for installed SmoothCast commands."""
from __future__ import annotations

import os
import sys


def main() -> int:
    """Run the command; an unexpected error becomes one civil line, never a traceback."""
    try:
        return _main()
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # SystemExit (argparse, explicit exits) passes through  # noqa: BLE001 - last-resort handler: report through failure_boundary and exit non-zero
        import failure_boundary
        failure = failure_boundary.describe(exc)
        logged = False
        try:
            import error_log
            error_log.log(f"cli failed: {failure.detail}", code="app.cli_failed")
            logged = True
        except Exception:  # noqa: BLE001 - logging must not mask the original failure
            pass
        print(f"smoothcast: {failure.message}", file=sys.stderr)
        if logged:
            print("Details were written to the private error log.", file=sys.stderr)
        return 1


def _main() -> int:
    import frozen_runtime
    frozen_runtime.add_homebrew_to_path()  # first: every packaged process starts here
    frozen_runtime.restore_library_path()
    # Before frozen helper dispatch: demo runs in a throwaway
    # loopback-only profile and never touches the user's SmoothCast (#523).
    if any(arg == "--demo" or arg.startswith("--demo=") for arg in sys.argv[1:]):
        import demo_launch
        return demo_launch.run(sys.argv[1:])
    import win_console
    win_console.install()  # no-op off Windows or with a console (#265)
    from frozen_runtime import CAST_HELPER_FLAG, build_commit, dispatch_frozen_helper, is_frozen
    child = dispatch_frozen_helper(sys.argv[1:])
    if child is not None:
        return child
    if is_frozen() and sys.argv[1:2] == [CAST_HELPER_FLAG]:
        import headless_cast_helper  # it imports frozen_runtime, so it is started from here
        return headless_cast_helper.main(sys.argv[2:])
    if sys.argv[1:2] == ["--core"]:
        # Windowless GTK-free daemon (#1232, #2007). In a bundle sys.executable is
        # SmoothCast, not python, so it cannot be started as `python sc_core_daemon.py`.
        import sc_core_daemon
        sys.argv = [sys.argv[0], *sys.argv[2:]]
        return sc_core_daemon.main()
    if sys.argv[1:2] == ["--_smoothcast-lan-entry-check"]:
        import lan_entry_check
        sys.argv = [sys.argv[0], *sys.argv[2:]]
        return lan_entry_check.main()
    if sys.argv[1:] == ["--_smoothcast-package-check"]:
        if not is_frozen():
            print("Package integrity check is for frozen artefacts only.", file=sys.stderr)
            return 2
        import hashlib
        from smoothcast_assets import icon_path
        # The web daemon payload is the artefact: it must import without GI (#2007).
        import sc_core_daemon  # noqa: F401
        if sys.modules.get("gi") is not None:  # None = blocked, not imported
            print("Package check failed: the daemon payload imported gi.", file=sys.stderr)
            return 1
        print(hashlib.sha256(icon_path().read_bytes()).hexdigest())
        return 0
    if sys.argv[1:] == ["--_smoothcast-media-probe"]:
        # Headless: `<tool> -version` only; never media, GTK or a receiver (#530).
        import json
        import media_tools
        result = media_tools.report()
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result["ok"] else 1
    if sys.argv[1:2] == ["--_smoothcast-https-check"]:
        import tls_trust
        return tls_trust.main(sys.argv[2:])
    if sys.argv[1:] == ["--_smoothcast-media-selftest"]:
        # Headless: makes a short film in a private folder and converts it with the
        # real cast commands (#530). No window, stream server or receiver.
        import media_selftest
        return media_selftest.main()
    if sys.argv[1:] == ["--build-id"]:
        # Read the checkout revision once at command invocation. A packaged
        # build reports the commit baked into it, never a neighbouring .git.
        from pathlib import Path
        from version import build_label, read_checkout_revision
        source_root = Path(__file__).resolve().parents[1]
        # An installed build is not a checkout: a .git planted beside the
        # payload must never name the running code (#533).
        revision = build_commit() if is_frozen() else read_checkout_revision(source_root)
        print(f"SmoothCast {build_label(revision)}")
        return 0
    if sys.argv[1:] in (["--version"], ["-V"]):
        from version import build_label
        print(f"SmoothCast {build_label(build_commit())}")  # commit only in a bundle
        return 0
    if sys.argv[1:2] == ["--diagnostics"]:
        # Bounded, redacted support bundle; never needs GTK or a display.
        import diagnostics
        return diagnostics.main(sys.argv[2:])
    if sys.argv[1:2] == ["--forget-receiver"]:
        # Explicit, local-only privacy reset. No GI, display or receiver activity.
        import receiver_memory
        return receiver_memory.main(sys.argv[2:])
    if sys.argv[1:2] == ["--link-check"]:
        # Explicit read-only engine checks; no GTK, receiver or source requests.
        import link_acquisition
        return link_acquisition.diagnostics_main(sys.argv[2:])
    if sys.argv[1:2] == ["--network-check"]:
        # Explicit diagnostic command; does not import GTK or start a cast.
        import network_routes
        return network_routes.main(sys.argv[2:])
    if sys.argv[1:2] and sys.argv[1] in ("cast", "pause", "resume", "stop", "seek", "status",
                                          "diagnose", "clear-history"):
        # Headless Chromecast control (#268): never imports GTK or opens a window.
        import cli_control
        return cli_control.main(sys.argv[1:])
    if sys.argv[1:2] == ["import"]:
        # Jellyfin/Plex/Kodi watch-state import, dry run by default (#435); no GTK.
        import importers
        return importers.main(sys.argv[2:])
    if sys.argv[1:2] == ["doctor"]:
        # Read-only environment diagnosis (#211); no GTK, no receiver control.
        import doctor
        return doctor.main(sys.argv[2:])
    if sys.argv[1:2] == ["export"]:
        # Plain-file export of queue/history/rooms/preferences (#435); no GTK.
        import exporters
        return exporters.main(sys.argv[2:])
    if sys.argv[1:2] == ["house"]:
        # Room HTTP API client (#434); headless, never imports GTK.
        import house_cli
        return house_cli.main(sys.argv[2:])
    if sys.argv[1:2] == ["--control-api"]:
        # Opt-in headless HTTP control (#269); never imports GTK.
        import control_api
        return control_api.main(sys.argv[2:])
    if sys.argv[1:2] == ["--reprobe-encoder"]:
        # Explicit, headless: forget a recorded VAAPI failure (#236).
        import hw_encoder_state
        return hw_encoder_state.main(sys.argv[2:])
    if sys.argv[1:2] == ["--library-index"]:
        # Explicit, headless scan/list; never loads GTK or touches a receiver.
        import library_index
        return library_index.main(sys.argv[2:])
    if sys.argv[1:2] == ["--update-status"]:
        # Read-only, GTK-free diagnostic (#1869): the last bounded manual
        # update outcome remains visible after the GUI exits.
        import update_installed
        return update_installed.main(sys.argv[2:])
    import cli_help
    if cli_help.wanted(sys.argv[1:]):  # commands with their own help returned above
        return cli_help.show("smoothcast")
    if os.environ.get("SMOOTHCAST_TEST_CONTEXT") == "1":
        print("Refusing to start the SmoothCast service from pytest; only portable tests run there.",
              file=sys.stderr)
        return 2
    # Default: start (or find) the windowless service and open the web UI (#2007).
    import browser_open
    import daemon_launch
    return daemon_launch.main(sys.argv[1:], opener=browser_open.launch_opener())


if __name__ == "__main__":
    sys.exit(main())
