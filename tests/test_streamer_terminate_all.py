"""_terminate_all (the stop path for encoder plus server) reaps and group-signals (#5583)."""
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

KILL = getattr(signal, "SIGKILL", signal.SIGTERM)


def fake(pid, **kw):
    p = mock.Mock(spec=subprocess.Popen)
    p.pid = pid
    p.poll.return_value = None
    for k, v in kw.items():
        setattr(p, k, v)
    return p


class TerminateAllTests(unittest.TestCase):
    def test_stubborn_child_is_group_killed_and_reaped(self):
        stubborn, polite = fake(4242), fake(4343)
        stubborn.wait.side_effect = [subprocess.TimeoutExpired("x", 4), 0]
        polite.wait.return_value = 0
        with mock.patch.object(os, "killpg", create=True) as killpg:
            streamer._terminate_all(stubborn, polite)
        calls = [c.args for c in killpg.call_args_list]
        self.assertEqual(calls.count((4242, signal.SIGTERM)), 1)
        self.assertEqual(calls.count((4343, signal.SIGTERM)), 1)
        self.assertEqual(calls.count((4242, KILL)), 1)
        self.assertNotIn((4343, KILL), calls)
        self.assertEqual(stubborn.wait.call_count, 2)  # second wait reaps the killed child
        self.assertEqual(polite.wait.call_count, 1)

    def test_clean_exit_sends_no_kill_and_exited_children_are_untouched(self):
        live, gone = fake(4242), fake(4343, poll=mock.Mock(return_value=0))
        live.wait.return_value = 0
        with mock.patch.object(os, "killpg", create=True) as killpg:
            streamer._terminate_all(None, live, gone)
        killpg.assert_called_once_with(4242, signal.SIGTERM)
        gone.wait.assert_not_called()

    def test_non_popen_handle_keeps_leader_only_signalling(self):
        handle = mock.Mock()
        handle.poll.return_value = None
        with mock.patch.object(os, "killpg", create=True) as killpg:
            streamer._terminate_all(handle)
        killpg.assert_not_called()
        handle.terminate.assert_called_once_with()
