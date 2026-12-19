"""Developer telemetry for the windowless daemon, as the GTK app records it (#3330). GTK-free.

The daemon writes the same per-install activity store the window did:
``application_start`` once it owns the core, ``application_stop`` on exit, and
the bounded recorder worker whose drains also sample command timings for an
enrolled install (#1652, #1248). Diagnostics never affect startup or playback.
"""
from __future__ import annotations

import sys

_started = False  # this process counted a start, so its stop is owed


def _sample_commands() -> None:
    """Per-drain command-trace sampler; ``persist`` is gated on the enrolment marker."""
    import developer_command_telemetry
    import install_store

    developer_command_telemetry.persist(install_store.database_path())


def start() -> bool:
    """Record one start and run the recorder; False (after saying why) when unavailable."""
    global _started
    try:
        import error_log

        error_log.install_excepthook()  # uncaught crashes reach the error counts, as in the window
    except Exception as exc:  # noqa: BLE001 - the error log is optional diagnostics
        print(f"Crash logging unavailable: {exc}", file=sys.stderr)
    try:
        import install_store

        install_store.initialize()  # the one application_start of this process
        _started = True
        install_store.start_activity_recorder(after_drain=_sample_commands)
        return True
    except Exception as exc:  # noqa: BLE001 - the optional store must never stop the core
        print(f"Install state database unavailable: {exc}", file=sys.stderr)
        return False


def started() -> bool:
    """True once this process's start is counted and its recorder runs."""
    return _started


def stop() -> None:
    """Flush queued events and record the stop owed by a counted start; never raises."""
    if not _started:
        return
    import install_store  # already imported by the counted start

    install_store.note_shutdown()  # never raises: it guards its own flush and write
