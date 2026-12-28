"""Offline installer transaction-lock regression tests."""
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
import install_location


class InstallInterlockTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.destination = self.root / "installed"

    def test_boot_registration_fences_update_and_source_copy_between_restarts(self):
        self.destination.mkdir()
        marker = self.destination / install_location.BOOT_SERVICE_MARKER
        marker.write_text("registered")
        source = self.root / "checkout"
        with self.assertRaisesRegex(install_location.InstallBusy, "boot service"):
            with install_location.update_lock(self.destination):
                self.fail("update entered registered installation")
        with self.assertRaisesRegex(install_location.InstallBusy, "boot service"):
            with install_location.installed_sources(source, self.destination):
                self.fail("source-copy entered registered installation")
        with install_location.boot_service_lock(self.destination):
            with self.assertRaises(install_location.InstallBusy):
                install_location.check_install_idle(self.destination, allow_update=True)
        marker.unlink()
        with install_location.update_lock(self.destination):
            pass

    def test_second_writer_and_launch_preflight_refused(self):
        with install_location._transaction_lock(self.destination):
            with self.assertRaises(install_location.InstallBusy):
                with install_location._transaction_lock(self.destination):
                    self.fail("second writer entered")
            with self.assertRaises(install_location.InstallBusy):
                install_location.check_install_idle(self.destination)
        install_location.check_install_idle(self.destination)

    def test_launch_preflight_obeys_update_lock_but_allows_marked_updater_child(self):
        with install_location.update_lock(self.destination):
            with self.assertRaises(install_location.InstallBusy):
                install_location.check_install_idle(self.destination)
            install_location.check_install_idle(self.destination, allow_update=True)

    def test_different_destinations_are_independent(self):
        with install_location._transaction_lock(self.destination):
            with install_location._transaction_lock(self.root / "other"):
                pass

    def test_crashed_process_releases_lock_without_unlink(self):
        script = (
            "import sys, os; from pathlib import Path; "
            "sys.path.insert(0, sys.argv[1]); import install_location as i; "
            "lock=i._transaction_lock(Path(sys.argv[2])); "
            "lock.__enter__(); os._exit(17)"
        )
        result = subprocess.run(
            [sys.executable, "-c", script, str(ROOT / "setup"), str(self.destination)],
            timeout=10, check=False,
        )
        self.assertEqual(result.returncode, 17)
        self.assertTrue(install_location._lock_path(self.destination).is_file())
        with install_location._transaction_lock(self.destination):
            pass

    def test_missing_lock_preflight_is_read_only(self):
        install_location.check_install_idle(self.destination)
        self.assertEqual(list(self.root.iterdir()), [])  # no source, update or provisioning inode

    def test_launcher_waits_for_setup_then_proceeds(self):
        now = [0.0]
        attempts = [0]
        notices = []

        def check(_destination, *, allow_update=False):
            attempts[0] += 1
            if attempts[0] < 3:
                raise install_location.InstallBusy("busy")

        def sleep(seconds):
            now[0] += seconds

        with mock.patch.object(install_location, "check_install_idle", side_effect=check):
            install_location.wait_install_idle(
                self.destination, timeout=1.0, poll_interval=0.25,
                sleep=sleep, clock=lambda: now[0], on_wait=lambda: notices.append("wait"),
            )
        self.assertEqual(attempts[0], 3)
        self.assertEqual(notices, ["wait"])

    def test_launcher_wait_is_bounded_and_keeps_lock_exclusive(self):
        now = [0.0]
        notices = []

        def sleep(seconds):
            now[0] += seconds

        with mock.patch.object(install_location, "check_install_idle",
                               side_effect=install_location.InstallBusy("busy")) as check:
            with self.assertRaises(install_location.InstallBusy):
                install_location.wait_install_idle(
                    self.destination, timeout=0.5, poll_interval=0.25,
                    sleep=sleep, clock=lambda: now[0],
                    on_wait=lambda: notices.append("wait"),
                )
        self.assertEqual(notices, ["wait"])
        self.assertEqual(check.call_count, 3)

    def test_runtime_lock_excludes_source_copy_but_not_other_installations(self):
        source = self.root / "checkout"
        with install_location.playback_runtime_lock(self.destination):
            with self.assertRaises(install_location.InstallBusy):
                with install_location.installed_sources(source, self.destination):
                    self.fail("source replacement during worker admission")
            with install_location.playback_runtime_lock(self.root / "other"):
                pass
        self.assertFalse(self.destination.exists())

    def test_pinned_or_malformed_runtime_refuses_source_copy(self):
        import managed_retire

        pins = self.destination / managed_retire.PIN_DIRECTORY
        pins.mkdir(parents=True)
        source = self.root / "checkout"
        for name, reason in (("a" * 40, "pinned"), ("malformed", "unreadable")):
            with self.subTest(name=name):
                marker = pins / name
                marker.touch()
                with self.assertRaisesRegex(install_location.InstallBusy, reason):
                    with install_location.installed_sources(source, self.destination):
                        self.fail("source transaction entered protected runtime")
                marker.unlink()

    def test_lock_covers_source_transaction_and_rollback(self):
        source = self.root / "checkout"
        (source / "src").mkdir(parents=True)
        (source / "src" / "example.py").write_text("pass\n")
        with self.assertRaisesRegex(RuntimeError, "rollback"):
            with install_location.installed_sources(source, self.destination):
                with self.assertRaises(install_location.InstallBusy):
                    install_location.check_install_idle(self.destination)
                with self.assertRaises(install_location.InstallBusy):
                    with install_location.playback_runtime_lock(self.destination):
                        self.fail("worker admitted during source replacement")
                raise RuntimeError("rollback")
        self.assertFalse(self.destination.exists())
        install_location.check_install_idle(self.destination)


    def test_bootstrap_writer_excludes_admission_and_other_bootstrap(self):
        with install_location.bootstrap_runtime_lock(self.destination):
            with self.assertRaises(install_location.InstallBusy):
                with install_location.playback_admission_lock(self.destination):
                    self.fail("worker admitted during bootstrap")
            with self.assertRaises(install_location.InstallBusy):
                with install_location.bootstrap_runtime_lock(self.destination):
                    self.fail("second bootstrap admitted")
            # Admission must not leak the runtime lock when provisioning is busy.
            with install_location.playback_runtime_lock(self.destination):
                pass
            with install_location.playback_admission_lock(self.root / "other"):
                pass
        with install_location.playback_admission_lock(self.destination):
            with self.assertRaises(install_location.InstallBusy):
                with install_location.bootstrap_runtime_lock(self.destination):
                    self.fail("bootstrap admitted during worker admission")

    def test_bootstrap_child_protects_runtime_after_parent_lock_released(self):
        ready, release = self.root / "ready", self.root / "release"
        script = (
            "import sys,time\n"
            "from pathlib import Path\n"
            "sys.path.insert(0,sys.argv[1])\n"
            "import install_location as il\n"
            "with il.bootstrap_runtime_lock(Path(sys.argv[2])):\n"
            "    Path(sys.argv[3]).touch()\n"
            "    deadline=time.monotonic()+15\n"
            "    while not Path(sys.argv[4]).exists():\n"
            "        if time.monotonic()>deadline: raise SystemExit(2)\n"
            "        time.sleep(.01)\n"
        )
        child = None
        try:
            with install_location.playback_runtime_lock(self.destination):
                child = subprocess.Popen(
                    [sys.executable, "-c", script, str(ROOT / "setup"),
                     str(self.destination), str(ready), str(release)])
                deadline = time.monotonic() + 10
                while not ready.exists():
                    self.assertIsNone(child.poll())
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.01)
            # Parent no longer owns runtime; the actual child still owns provisioning.
            for allow_update in (False, True):
                with self.subTest(allow_update=allow_update):
                    with self.assertRaises(install_location.InstallBusy):
                        install_location.check_install_idle(self.destination, allow_update=allow_update)
            with self.assertRaises(install_location.InstallBusy):
                with install_location.playback_admission_lock(self.destination):
                    self.fail("worker admitted after parent released runtime lock")
            with install_location.playback_runtime_lock(self.destination):
                pass
            release.touch()
            self.assertEqual(child.wait(timeout=10), 0)
            install_location.check_install_idle(self.destination, allow_update=True)
            with install_location.playback_admission_lock(self.destination):
                pass
        finally:
            if child is not None and child.poll() is None:
                child.kill()
                child.wait(timeout=10)

    def test_crashed_bootstrap_releases_provisioning_lock(self):
        script = (
            "import sys, os; from pathlib import Path; "
            "sys.path.insert(0, sys.argv[1]); import install_location as i; "
            "lock=i.bootstrap_runtime_lock(Path(sys.argv[2])); "
            "lock.__enter__(); os._exit(17)"
        )
        result = subprocess.run(
            [sys.executable, "-c", script, str(ROOT / "setup"), str(self.destination)],
            timeout=10, check=False)
        self.assertEqual(result.returncode, 17)
        with install_location.playback_admission_lock(self.destination):
            pass


    def test_launcher_never_bypasses_provisioning_even_when_update_is_allowed(self):
        with install_location.bootstrap_runtime_lock(self.destination):
            for allow_update in (False, True):
                with self.subTest(allow_update=allow_update):
                    with self.assertRaises(install_location.InstallBusy):
                        install_location.check_install_idle(self.destination, allow_update=allow_update)
            install_location.check_install_idle(self.root / "other", allow_update=True)
        for allow_update in (False, True):
            install_location.check_install_idle(self.destination, allow_update=allow_update)

    def test_inherited_environment_never_bypasses_provisioning(self):
        """Delegated ownership is never inferred from the launcher's markers (#8848)."""
        inherited = {name: "1" for name in (
            "SMOOTHCAST_UPDATE_APPLIED", "SMOOTHCAST_HANDOFF", "SMOOTHCAST_OPERATOR_INSTALL",
            "SMOOTHCAST_CLEAN_MAINTENANCE", "SMOOTHCAST_INSTALL_NONINTERACTIVE",
            "SMOOTHCAST_BOOT_FOREGROUND", "SMOOTHCAST_PNODE_STAGE_OWNER")}
        with install_location.bootstrap_runtime_lock(self.destination):
            with mock.patch.dict("os.environ", inherited):
                for lock in (install_location.bootstrap_runtime_lock,
                             install_location.playback_admission_lock,
                             install_location.unpinned_playback_runtimes):
                    with self.subTest(lock=lock.__name__):
                        with self.assertRaises(install_location.InstallBusy):
                            with lock(self.destination):
                                self.fail("environment bypassed the provisioning lock")
                for allow_update in (False, True):
                    with self.subTest(allow_update=allow_update):
                        with self.assertRaises(install_location.InstallBusy):
                            install_location.check_install_idle(
                                self.destination, allow_update=allow_update)

    def test_launcher_waits_for_provisioning_with_bounded_timeout(self):
        now = [0.0]
        notices = []

        def sleep(seconds):
            now[0] += seconds

        with install_location.bootstrap_runtime_lock(self.destination):
            with self.assertRaises(install_location.InstallBusy):
                install_location.wait_install_idle(
                    self.destination, allow_update=True, timeout=0.5,
                    poll_interval=0.25, sleep=sleep, clock=lambda: now[0],
                    on_wait=lambda: notices.append("wait"))
        self.assertEqual(now, [0.5])
        self.assertEqual(notices, ["wait"])
        install_location.wait_install_idle(self.destination, allow_update=True)


if __name__ == "__main__":
    unittest.main()
