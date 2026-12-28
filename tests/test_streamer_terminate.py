"""_terminate reaps a force-killed child and signals its whole process group (#5583)."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import streamer  # noqa: E402


# Windows has no SIGKILL or killpg: production falls back to SIGTERM, and the tests
# create the attribute so the process-group branch is still exercised there.
KILL = getattr(signal, "SIGKILL", signal.SIGTERM)


def fake(**kw):
    p = mock.Mock(spec=subprocess.Popen)
    p.pid = 4242
    p.poll.return_value = None
    for k, v in kw.items():
        setattr(p, k, v)
    return p


class TerminateTests(unittest.TestCase):
    def test_kill_path_reaps_child(self):
        p = fake()
        p.wait.side_effect = [subprocess.TimeoutExpired("x", 4), 0]
        with mock.patch.object(os, "killpg", create=True) as killpg:
            streamer._terminate(p)
        self.assertEqual([c.args for c in killpg.call_args_list],
                         [(4242, signal.SIGTERM), (4242, KILL)])
        self.assertEqual(p.wait.call_count, 2)

    def test_clean_exit_sends_one_signal_and_no_kill(self):
        p = fake()
        p.wait.return_value = 0
        with mock.patch.object(os, "killpg", create=True) as killpg:
            streamer._terminate(p)
        killpg.assert_called_once_with(4242, signal.SIGTERM)
        p.kill.assert_not_called()

    def test_already_exited_is_untouched(self):
        p = fake(poll=mock.Mock(return_value=0))
        with mock.patch.object(os, "killpg", create=True) as killpg:
            streamer._terminate(p)
        killpg.assert_not_called()

    def _windows(self, run):
        """Run _terminate as on Windows: no killpg, taskkill faked."""
        had = getattr(os, "killpg", None)
        if had is not None:
            del os.killpg
            self.addCleanup(setattr, os, "killpg", had)
        for patch in (mock.patch.object(streamer.sys, "platform", "win32"),
                      mock.patch.object(streamer.subprocess, "run", run)):
            patch.start()
            self.addCleanup(patch.stop)

    def test_windows_stop_ends_the_whole_process_tree(self):
        run = mock.Mock(return_value=mock.Mock(returncode=0))
        self._windows(run)
        p = fake()
        p.wait.return_value = 0
        streamer._terminate(p)
        self.assertEqual(run.call_args.args[0][1:], ["/PID", "4242", "/T", "/F"])
        self.assertTrue(run.call_args.args[0][0].endswith("taskkill.exe"))
        p.terminate.assert_not_called()

    def test_windows_taskkill_failure_still_terminates_the_leader(self):
        for outcome in (mock.Mock(return_value=mock.Mock(returncode=1)),
                        mock.Mock(side_effect=subprocess.TimeoutExpired("taskkill", 4)),
                        mock.Mock(side_effect=OSError("missing"))):
            with self.subTest(outcome=outcome):
                self._windows(outcome)
                p = fake()
                p.wait.return_value = 0
                streamer._terminate(p)
                p.terminate.assert_called_once_with()

    def test_windows_non_popen_handle_never_runs_taskkill(self):
        run = mock.Mock()
        self._windows(run)
        handle = mock.Mock()
        handle.poll.return_value = None
        streamer._terminate(handle)
        run.assert_not_called()
        handle.terminate.assert_called_once_with()

    def test_non_popen_handle_keeps_leader_only_signalling(self):
        handle = mock.Mock()
        handle.poll.return_value = None
        with mock.patch.object(os, "killpg", create=True) as killpg:
            streamer._terminate(handle)
        killpg.assert_not_called()
        handle.terminate.assert_called_once_with()
