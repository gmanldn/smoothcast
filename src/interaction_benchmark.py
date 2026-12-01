"""Isolated-Xvfb driver for the native interaction budget (#627).

Refuses to run anywhere but the isolated GUI job (``interaction_probe.
require_isolated``) and only when ``SMOOTHCAST_INTERACTION_SAMPLES`` names an
output file. It seeds a 1,000-item queue, measures each interaction until the
frame that acknowledges it, keeps a 32-phone poll burst inside every round,
writes the samples JSON the budget script consumes, and then quits the window.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import sys
import time

import interaction_probe

SAMPLES_ENV = "SMOOTHCAST_INTERACTION_SAMPLES"
QUEUE_CONTROLS_ENV = "SMOOTHCAST_QUEUE_CONTROLS_ONLY"
ROUNDS = 10
SPIN_LIMIT_S = 5.0
QUEUE_ITEMS = interaction_probe.QUEUE_ITEMS
PHONE_POLLERS = interaction_probe.PHONE_POLLERS


def samples_path(env: dict[str, str] | None = None) -> Path | None:
    """Where to write samples, or None when this run is not a benchmark."""
    raw = (os.environ if env is None else env).get(SAMPLES_ENV, "")
    value = str(raw).strip()
    return Path(value) if value else None


def queue_controls_only(env: dict[str, str] | None = None) -> bool:
    """Whether this isolated GUI run should smoke controls without load tests."""
    values = os.environ if env is None else env
    return values.get(QUEUE_CONTROLS_ENV) == "1"


class InteractionBenchmarkMixin:
    """Drive the interaction benchmark once the window is interactive."""

    def _run_interaction_benchmark(self) -> None:
        target = samples_path()
        controls_only = queue_controls_only()
        if target is None and not controls_only:
            return
        self.selftest = False   # the benchmark replaces the scripted journey
        try:
            interaction_probe.require_isolated()
            self._verify_queue_remove_controls()
            if controls_only:
                print("QUEUE CONTROLS SMOKE OK")
                return
            samples = self._collect_interaction_samples()
            interaction_probe.write_samples(target, samples)
            print(f"INTERACTION: samples written to {target}")
        except Exception as exc:  # noqa: BLE001 - a broken benchmark must not wedge the isolated run; reported to stderr
            # A broken benchmark must not wedge the isolated run.
            print(f"INTERACTION FAILED: {exc}", file=sys.stderr)
            self.selftest_failed = True
        finally:
            self.quit()

    def _collect_interaction_samples(self) -> dict[str, list[float]]:
        window = self._window()
        self._seed_interaction_queue(window)
        def poll() -> None:
            window._portal_queue_status()

        def spin() -> None:
            interaction_probe.poll_pressure(poll, pollers=PHONE_POLLERS)
            self._spin_frame(window)

        samples: dict[str, list[float]] = {}
        for name, action in self._interaction_actions(window).items():
            samples.update(interaction_probe.measure({name: action}, spin=spin,
                                                    rounds=ROUNDS))
        return samples

    def _verify_queue_remove_controls(self) -> None:
        """Exercise real GTK click signals for row and multi-select removal."""
        window = self._window()
        active = "/library/bench/current.mp3"
        reorder = "/library/bench/reorder.mp3"
        row_remove = "/library/bench/row-remove.mp3"
        bulk_remove = "/library/bench/bulk-remove.mp3"
        bulk_remove_two = "/library/bench/bulk-remove-two.mp3"
        # Queue restoration, shuffle, and lifecycle reset replace this list in
        # normal GTK flows; the room store must follow that replacement.
        window.queue = [active, reorder, row_remove, bulk_remove, bulk_remove_two]
        window.now_playing = active
        window.external = True
        window._rebuild_queue()
        self._spin_frame(window)
        self._assert_shared_queue(window, window.queue)

        move_button, path = self._find_queue_button(
            window.queue_list, "Move down", expected_path=reorder)
        row = move_button.get_parent()
        while row is not None and getattr(row, "queue_item", None) is None:
            row = row.get_parent()
        if row is None:
            raise AssertionError(f"reorder control lost its row: {path!r}")
        window._show_queue_moves(row, True)
        move_button.emit("clicked")
        self._spin_frame(window)
        expected = [active, row_remove, reorder, bulk_remove, bulk_remove_two]
        if window.queue != expected:
            raise AssertionError(f"GTK Move down click failed: queue={window.queue!r}")
        self._assert_shared_queue(window, expected)

        button, path = self._find_queue_button(
            window.queue_list, "Remove", expected_path=row_remove)
        button_state = (button.get_visible(), button.get_sensitive())
        remove_call = []
        remove_queue = window._remove_queue

        def track_remove(*args, **kwargs):
            result = remove_queue(*args, **kwargs)
            remove_call.append((args, kwargs, result))
            return result

        window._remove_queue = track_remove
        button.emit("clicked")
        self._spin_frame(window)
        after_row_remove = [active, reorder, bulk_remove, bulk_remove_two]
        if window.queue != after_row_remove:
            raise AssertionError(
                f"row Remove click failed: target={path!r}, button={button_state}, "
                f"calls={remove_call!r}, queue={window.queue!r}")
        self._assert_shared_queue(window, after_row_remove)
        window._remove_queue = remove_queue

        check = window._queue_check_buttons_by_path.get(bulk_remove)
        check_two = window._queue_check_buttons_by_path.get(bulk_remove_two)
        if check is None or check_two is None:
            raise AssertionError("bulk-removal checkboxes were not bound")
        check.set_active(True)
        check_two.set_active(True)
        remove_selected = window.queue_remove_selected_button
        if not remove_selected.get_sensitive():
            raise AssertionError("Remove (2) stayed disabled after selecting two episodes")
        remove_selected.emit("clicked")
        self._spin_frame(window)
        if window.queue != [active, reorder]:
            raise AssertionError("Remove selected click did not remove both episodes")
        if active not in window.queue:
            raise AssertionError("queue removal deleted the current playback item")
        self._assert_shared_queue(window, [active, reorder])
        print("QUEUE REMOVE CONTROLS OK")

    @staticmethod
    def _assert_shared_queue(window: object, expected_paths: list[str]) -> None:
        """Check the RoomService readback immediately after each GTK edit."""
        queue = window._room_service.snapshot()["queue"]
        expected = [hashlib.sha256(path.encode("utf-8")).hexdigest()[:12]
                    for path in expected_paths]
        actual = [item["item"] for item in queue["items"]]
        if actual != expected:
            raise AssertionError(
                f"shared queue readback diverged at revision {queue['revision']}: "
                f"expected {expected!r}, got {actual!r}")

    @staticmethod
    def _find_queue_button(root, tooltip: str, *, expected_path: str | None = None):
        pending = [root]
        while pending:
            widget = pending.pop()
            get_tooltip = getattr(widget, "get_tooltip_text", None)
            if callable(get_tooltip) and get_tooltip() == tooltip:
                row = widget.get_parent()
                while row is not None and getattr(row, "queue_item", None) is None:
                    row = row.get_parent()
                item = getattr(row, "queue_item", None) if row is not None else None
                if item is not None and (expected_path is None or item.path == expected_path):
                    return widget, item.path
            child = widget.get_first_child()
            while child is not None:
                pending.append(child)
                child = child.get_next_sibling()
        raise AssertionError(f"visible queue button {tooltip!r} was not found")

    def _seed_interaction_queue(self, window: object) -> None:
        window.queue[:] = [f"/library/bench/track-{index:04d}.mp3"
                           for index in range(QUEUE_ITEMS)]
        if getattr(window, "queue_durations", None) is None:
            window.queue_durations = {}

    def _interaction_actions(self, window: object) -> dict[str, object]:
        actions = {"play_pause": window.toggle_play,
                   "seek": lambda: window.seek_to(30.0),
                   "queue_rebuild_1000": window._rebuild_queue,
                   "queue_remove_1000": lambda: self._remove_one(window)}
        volume = (getattr(window, "volume_step", None)
                  or getattr(window, "_volume_step", None)
                  or getattr(window, "_nudge_volume", None))
        if callable(volume):
            actions["volume"] = lambda: volume(1)
        return actions

    def _remove_one(self, window: object) -> None:
        """One removal from a full queue; today it rebuilds every row (#462)."""
        self._seed_interaction_queue(window)
        window._remove_queue(0)

    def _spin_frame(self, window: object) -> None:
        """Acknowledge the interaction: drain the loop, repaint included.

        Waiting on the frame clock's after-paint measured this function's own cap
        whenever an action needed no repaint, so instead the pass asks for a
        draw and drains the main context until three consecutive passes find no
        pending work; SPIN_LIMIT_S stays only as a pathological guard (#627).
        """
        from gi.repository import GLib
        context = GLib.MainContext.default()
        window.queue_draw()
        deadline = time.monotonic() + SPIN_LIMIT_S
        quiet = 0
        while quiet < 3 and time.monotonic() < deadline:
            worked = False
            while context.pending():
                context.iteration(False)
                worked = True
            quiet = 0 if worked else quiet + 1
            if not worked:
                time.sleep(0.001)
