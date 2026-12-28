"""Exact-source direct handoff learning boundary (#5152); no receiver or encoder."""
from __future__ import annotations

import ast
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from gui_source import cast_path_helpers, unsupplied_cast_path_names

SOURCE = Path(__file__).resolve().parents[1] / "src" / "cast_path.py"


class PreparationError(RuntimeError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def direct_branch(namespace):
    """Execute the actual direct branch; inject only its external collaborators."""
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    node = next(node for node in ast.walk(tree)
                if isinstance(node, ast.If) and isinstance(node.test, ast.Call)
                and ast.unparse(node.test.func) == "receiver_memory.should_try_direct")
    wrapper = ast.parse("def execute(session):\n    return session, media")
    wrapper.body[0].body.insert(0, node)
    exec(compile(ast.fix_missing_locations(wrapper), str(SOURCE), "exec"), namespace)
    return namespace["execute"]


class DirectLearningBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.first, self.second = Mock(), Mock()
        self.first.state = SimpleNamespace(direct_content_id="http://host/ours.mp4")
        self.learned = Mock()
        self.cancel = threading.Event()
        self.attempt = object()
        self.window = SimpleNamespace(_playback_attempt=self.attempt)
        self.probe = Mock(return_value="rejected")
        self.namespace = dict(
            cast_path_helpers(),
            receiver_memory=SimpleNamespace(should_try_direct=lambda *_: True),
            direct_eligible=True, learned=self.learned, receiver_key="receiver",
            codec_key="codec", streamer=SimpleNamespace(
                StreamPreparationError=PreparationError, StreamError=RuntimeError,
                Session=Mock(return_value=self.second)),
            media=object(), device="TV", subs_path=None, subs_mode="off", title="Film",
            offset=0, cancel=self.cancel, attempt=self.attempt, self=self.window,
            direct_probe=SimpleNamespace(verify_direct_start=self.probe),
            stop_if_cancelled_after_start=lambda: None,
        )
        self.execute = direct_branch(self.namespace)

    def test_the_lifted_branch_is_given_every_cast_path_name_it_reads(self):
        self.assertEqual(unsupplied_cast_path_names(self.execute), [])

    def test_confirmed_load_idle_can_train_and_fallback(self):
        self.assertIs(self.execute(self.first)[0], self.second)
        self.learned.record.assert_called_once_with("receiver", "codec", "direct", False)
        self.first.stop.assert_called_once_with("TV", send_stop=False)

    def test_failed_command_idle_can_fallback_but_cannot_train(self):
        for code in ("cast.command_failed", "cast.playback_unconfirmed"):
            with self.subTest(code=code):
                self.first.start_direct.side_effect = PreparationError(code)
                self.assertIs(self.execute(self.first)[0], self.second)
                self.learned.record.assert_not_called()

    def test_missing_load_identity_cannot_train(self):
        self.first.state.direct_content_id = ""
        self.assertIs(self.execute(self.first)[0], self.second)
        self.learned.record.assert_not_called()

    def test_cancelled_attempt_cannot_train_or_start_encoder(self):
        self.cancel.set()
        with self.assertRaisesRegex(RuntimeError, "cancelled"):
            self.execute(self.first)
        self.learned.record.assert_not_called()
        self.namespace["streamer"].Session.assert_not_called()

    def test_superseded_attempt_cannot_train_or_start_encoder(self):
        self.window._playback_attempt = object()
        with self.assertRaisesRegex(RuntimeError, "cancelled"):
            self.execute(self.first)
        self.learned.record.assert_not_called()
        self.namespace["streamer"].Session.assert_not_called()

    def test_acceptance_without_load_identity_cannot_train(self):
        self.probe.return_value = "accepted"
        self.first.state.direct_content_id = ""
        self.assertIs(self.execute(self.first)[0], self.first)
        self.learned.record.assert_not_called()

    def test_confirmed_acceptance_trains_direct_success(self):
        self.probe.return_value = "accepted"
        self.assertIs(self.execute(self.first)[0], self.first)
        self.learned.record.assert_called_once_with("receiver", "codec", "direct", True)
        self.namespace["streamer"].Session.assert_not_called()


if __name__ == "__main__":
    unittest.main()
