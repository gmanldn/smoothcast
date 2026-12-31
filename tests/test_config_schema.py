"""Schema versioning and safe migration of config.json (issue #273)."""
from __future__ import annotations

import json
import multiprocessing
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import config_control as cc
import config_persistence
import config_read

DEFAULTS = {"schema_version": 1, "quality": "balanced", "audio_gain": 6.0}
# Both writers finish within 60 s on hosted Windows. Past this they are stuck: fail with their
# progress before pytest-timeout ends the whole worker at 180 s (#9784).
_WRITERS_DEADLINE_S = 120.0


def _write_config_key(path: str, key: str, gate) -> None:
    defaults = {"schema_version": cc.SCHEMA_VERSION, "left": 0, "right": 0}
    config_path = Path(path)
    cfg = cc.load_file(config_path, defaults)
    gate.wait(timeout=20)
    for value in range(1, 201):
        cfg[key] = value
        if not cc.save_file(config_path, cfg):
            raise RuntimeError(
                f"config save failed for {key}={value}: {cc.last_save_error()}")


class ConfigSchemaTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "config.json"

    def write(self, data):
        self.path.write_text(data if isinstance(data, str) else json.dumps(data))

    def test_real_defaults_carry_the_current_schema_version(self):
        source = (ROOT / "src/config_defaults.py").read_text("utf-8")
        self.assertIn(f'"schema_version": {cc.SCHEMA_VERSION},', source)

    def test_unversioned_file_migrates_keeps_settings_and_is_backed_up(self):
        original = {"quality": "high", "audio_gain": 3.0}
        self.write(original)
        cfg = cc.load_file(self.path, DEFAULTS)
        self.assertEqual((cfg["quality"], cfg["audio_gain"]), ("high", 3.0))
        self.assertEqual(cfg["schema_version"], cc.SCHEMA_VERSION)
        backup = self.path.with_name("config.json.schema0.bak")
        self.assertEqual(json.loads(backup.read_text()), original)
        self.assertEqual(json.loads(self.path.read_text()), original)  # not rewritten on load

    def test_backup_is_never_replaced(self):
        self.write({"quality": "high"})
        backup = self.path.with_name("config.json.schema0.bak")
        backup.write_text("older original")
        cc.load_file(self.path, DEFAULTS)
        self.assertEqual(backup.read_text(), "older original")

    def test_current_version_needs_no_backup(self):
        self.write({"schema_version": cc.SCHEMA_VERSION, "quality": "saver"})
        self.assertEqual(cc.load_file(self.path, DEFAULTS)["quality"], "saver")
        self.assertEqual(list(self.path.parent.glob("*.bak")), [])

    def test_missing_file_gives_defaults_and_saves_normally(self):
        cfg = cc.load_file(self.path, DEFAULTS)
        self.assertEqual(cfg, DEFAULTS)
        self.assertTrue(cc.save_file(self.path, cfg))
        self.assertEqual(json.loads(self.path.read_text())["schema_version"], 1)

    def test_future_schema_is_read_best_effort_but_never_overwritten(self):
        future = {"schema_version": cc.SCHEMA_VERSION + 1, "quality": "saver", "new": 1}
        self.write(future)
        cfg = cc.load_file(self.path, DEFAULTS)
        self.assertEqual(cfg["quality"], "saver")
        self.assertFalse(cc.save_file(self.path, cfg))
        self.assertEqual(json.loads(self.path.read_text()), future)

    def test_invalid_versions_are_protected(self):
        for bad in ("2", -1, True, None, 1.5):
            with self.subTest(version=bad):
                self.write({"schema_version": bad, "quality": "high"})
                cc.load_file(self.path, DEFAULTS)
                self.assertFalse(cc.save_file(self.path, DEFAULTS))

    def test_failed_migration_keeps_original_and_loads_valid_keys(self):
        self.write({"quality": "high"})
        with mock.patch.object(cc, "MIGRATIONS", {0: lambda raw: 1 / 0}):
            cfg = cc.load_file(self.path, DEFAULTS)
        self.assertEqual(cfg["quality"], "high")
        self.assertFalse(cc.save_file(self.path, cfg))
        self.assertEqual(json.loads(self.path.read_text()), {"quality": "high"})

    def test_multi_step_migrations_run_in_order_without_mutating_input(self):
        steps = {
            0: lambda raw: {**raw, "quality": "high"},
            1: lambda raw: {**raw, "audio_gain": 9.0},
        }
        raw = {"quality": "saver"}
        with mock.patch.object(cc, "SCHEMA_VERSION", 2), mock.patch.object(cc, "MIGRATIONS", steps):
            migrated, original = cc.migrate(raw)
        self.assertEqual((original, migrated["schema_version"]), (0, 2))
        self.assertEqual((migrated["quality"], migrated["audio_gain"]), ("high", 9.0))
        self.assertEqual(raw, {"quality": "saver"})

    def test_missing_migration_step_is_an_error(self):
        with mock.patch.object(cc, "SCHEMA_VERSION", 3), mock.patch.object(cc, "MIGRATIONS", {0: lambda r: r}):
            with self.assertRaises(cc.ConfigSchemaError):
                cc.migrate({"schema_version": 1})

    def test_corrupt_json_is_backed_up_before_defaults_can_overwrite_it(self):
        self.write("{not json")
        cfg = cc.load_file(self.path, DEFAULTS)
        self.assertEqual(cfg, DEFAULTS)
        self.assertEqual(self.path.with_name("config.json.corrupt.bak").read_text(), "{not json")
        self.assertTrue(cc.save_file(self.path, cfg))

    def test_new_corruption_is_not_overwritten_without_a_fresh_backup(self):
        self.write(DEFAULTS)
        cfg = cc.load_file(self.path, DEFAULTS)
        self.path.write_text("{new corruption", encoding="utf-8")
        self.assertFalse(cc.save_file(self.path, cfg))
        self.assertEqual(self.path.read_text(encoding="utf-8"), "{new corruption")

    def test_protection_is_cleared_by_a_later_good_load(self):
        self.write({"schema_version": 99})
        cc.load_file(self.path, DEFAULTS)
        self.write({"schema_version": 1, "quality": "high"})
        cfg = cc.load_file(self.path, DEFAULTS)
        self.assertTrue(cc.save_file(self.path, cfg))

    def test_save_is_atomic_and_leaves_no_temp_file(self):
        self.assertTrue(cc.save_file(self.path, {"quality": "high"}))
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])
        self.assertEqual(json.loads(self.path.read_text())["quality"], "high")
        self.assertTrue(self.path.with_name("config.json.lock").is_file())

    def test_external_refresh_keeps_local_edits_and_updates_untouched_keys(self):
        self.write(DEFAULTS)
        local = cc.load_file(self.path, DEFAULTS)
        local["quality"] = "high"
        external = dict(DEFAULTS)
        external["audio_gain"] = 9.0
        self.path.write_text(json.dumps(external), encoding="utf-8")

        self.assertTrue(cc.refresh_file(self.path, local, DEFAULTS))
        self.assertEqual(local["quality"], "high")
        self.assertEqual(local["audio_gain"], 9.0)

    def test_two_processes_keep_changed_keys_and_json_readers_never_see_partial_file(self):
        defaults = {"schema_version": cc.SCHEMA_VERSION, "left": 0, "right": 0}
        self.assertTrue(cc.save_file(self.path, defaults))
        context = multiprocessing.get_context("spawn")
        gate = context.Barrier(3)
        workers = [
            context.Process(target=_write_config_key, args=(str(self.path), key, gate))
            for key in ("left", "right")
        ]
        for worker in workers:
            worker.start()
            self.addCleanup(worker.join, 5)
            self.addCleanup(worker.kill)  # a failure here must not leave a writer behind
        gate.wait(timeout=20)
        deadline = time.monotonic() + _WRITERS_DEADLINE_S
        text = "nothing read yet"
        while any(worker.is_alive() for worker in workers):
            if time.monotonic() >= deadline:
                self.fail(f"writers still running after {_WRITERS_DEADLINE_S:g} s: "
                          f"exit codes left={workers[0].exitcode} right={workers[1].exitcode} "
                          f"(None: still running); last settings read: {text}")
            try:
                text = cc.read_settled_text(self.path)
            except PermissionError:
                # Windows can briefly refuse to open a file a peer is replacing; that is
                # not a partial read. Invalid JSON below still fails the test.
                time.sleep(0.005)
                continue
            self.assertIsInstance(json.loads(text), dict)
        for worker in workers:
            worker.join(timeout=5)
            self.assertEqual(worker.exitcode, 0)
        final = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual((final["left"], final["right"]), (200, 200))

    def _mid_replace(self):
        """Hold the writer lock with config.json gone, as a Windows reader can see it (#9342)."""
        saved = {"schema_version": cc.SCHEMA_VERSION, "quality": "high", "audio_gain": 3.0}
        self.assertTrue(cc.save_file(self.path, saved))
        payload = self.path.read_bytes()
        gone, finish = threading.Event(), threading.Event()

        def writer():
            with cc._advisory_lock(self.path):
                self.path.unlink()
                gone.set()
                finish.wait(20)
                self.path.write_bytes(payload)

        thread = threading.Thread(target=writer)
        thread.start()
        self.addCleanup(thread.join, 20)
        self.addCleanup(finish.set)
        self.assertTrue(gone.wait(20))
        return finish

    def test_load_waits_for_a_replace_instead_of_returning_defaults(self):
        finish = self._mid_replace()
        real_lock = cc._advisory_lock

        def lock_then_release(path, timeout=None):
            finish.set()  # the reader reached the lock: let the writer put the file back
            return real_lock(path, timeout)

        with mock.patch.object(cc, "_advisory_lock", lock_then_release):
            cfg = cc.load_file(self.path, DEFAULTS)
        self.assertEqual((cfg["quality"], cfg["audio_gain"]), ("high", 3.0))
        cfg["audio_gain"] = 9.0
        self.assertTrue(cc.save_file(self.path, cfg))
        disk = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual((disk["quality"], disk["audio_gain"]), ("high", 9.0))

    def test_replace_outlasting_the_bound_is_unreadable_not_absent(self):
        finish = self._mid_replace()
        with mock.patch.object(config_read, "SETTLE_TIMEOUT_S", 0.05):
            cc.load_file(self.path, DEFAULTS)
        finish.set()
        self.assertFalse(cc.save_file(self.path, dict(DEFAULTS, audio_gain=1.0)))
        self.assertIn("protected", cc.last_save_error())

    def test_small_policy_read_waits_for_a_replace(self):
        finish = self._mid_replace()
        real_lock = config_read.advisory_lock

        def lock_then_release(path, timeout=None):
            finish.set()
            return real_lock(path, timeout)

        with mock.patch.object(config_read, "advisory_lock", lock_then_release):
            self.assertEqual(config_read.read_config(self.path)["quality"], "high")

    def test_genuinely_missing_file_is_still_absent(self):
        self.assertEqual(cc.load_file(self.path, DEFAULTS)["quality"], "balanced")
        self.assertEqual(list(self.path.parent.iterdir()), [])  # no sidecar, no side effects
        self.assertTrue(cc.save_file(self.path, dict(DEFAULTS)))
        self.path.unlink()  # deleted by the user, sidecar left behind
        self.assertEqual(cc.load_file(self.path, DEFAULTS)["quality"], "balanced")
        self.assertTrue(cc.save_file(self.path, dict(DEFAULTS, quality="high")))

    def test_debounced_writer_coalesces_updates_off_the_calling_thread(self):
        writes = []
        caller = threading.get_ident()
        writer = cc.DebouncedWriter(
            lambda cfg: writes.append((cfg, threading.get_ident())) or True,
            delay=60.0,
        )
        writer.submit({"value": 1})
        writer.submit({"value": 2})
        writer.submit({"value": 3})
        self.assertTrue(writer.flush())
        self.assertEqual([item[0] for item in writes], [{"value": 3}])
        self.assertNotEqual(writes[0][1], caller)

    def test_debounced_writer_reports_failed_persistence_on_flush(self):
        writer = cc.DebouncedWriter(lambda _cfg: False, delay=60.0)
        writer.submit({"value": 1})
        self.assertFalse(writer.flush())

    def test_debounced_writer_restarts_after_its_runtime_scope_is_cancelled(self):
        writes = []
        writer = cc.DebouncedWriter(lambda cfg: writes.append(cfg) or True, delay=60.0)
        writer.submit({"value": 1})
        old_thread, old_scope = writer._thread, writer._scope
        self.assertIsNotNone(old_thread)
        self.assertIsNotNone(old_scope)
        old_scope.cancel()
        old_thread.join(1)
        self.assertFalse(old_thread.is_alive())
        writer.submit({"value": 2})
        self.assertTrue(writer.flush())
        self.assertEqual(writes, [{"value": 2}])

    def test_gui_persistence_bridge_flushes_the_latest_config_snapshot(self):
        self.write(DEFAULTS)
        config_persistence.configure(self.path, DEFAULTS, lambda _message: None)
        cfg = cc.load_file(self.path, DEFAULTS)
        cfg["quality"] = "high"
        config_persistence.save_config(cfg)
        self.assertTrue(config_persistence.flush_config())
        self.assertEqual(json.loads(self.path.read_text())["quality"], "high")


if __name__ == "__main__":
    unittest.main()
