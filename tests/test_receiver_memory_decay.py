"""Time-bounded negative receiver learning (#5152), with actual private storage."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import receiver_memory as memory

DAY = 24 * 3600


class ReceiverMemoryDecayTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.now = 1_000_000.0
        self.path = Path(directory.name) / memory.STATE_NAME
        self.store = memory.ReceiverMemory(self.path, clock=lambda: self.now)
        self.key = memory.receiver_key(uuid="test-receiver")
        self.sig = memory.codec_signature(container="mp4", video="h264", audio="aac")

    def record(self, ok):
        self.assertTrue(self.store.record(self.key, self.sig, "direct", ok))

    def eligible(self):
        # Reopen from disk: the expiry cannot depend on process lifetime.
        reopened = memory.ReceiverMemory(self.path, clock=lambda: self.now)
        return memory.should_try_direct(True, reopened, self.key, self.sig)

    def test_two_failures_decay_at_one_day_without_erasing_history(self):
        self.record(False)
        self.now += 60
        self.record(False)
        self.now += DAY - 61
        self.assertFalse(self.eligible())
        self.now += 1
        self.assertTrue(self.eligible())
        self.assertEqual(self.store.summary()["direct_failures"], 2)
        self.assertFalse(memory.should_try_direct(False, self.store, self.key, self.sig))

    def test_one_new_failure_does_not_refresh_an_old_failure(self):
        self.record(False)
        self.now += DAY
        self.record(False)
        self.assertTrue(self.eligible())
        self.record(False)
        self.assertFalse(self.eligible())

    def test_older_successes_do_not_resurface_after_new_failures_decay(self):
        for _ in range(3):
            self.record(True)
        self.now += DAY
        self.assertEqual(self.store.advice(self.key, self.sig), "direct")
        self.record(False)
        self.record(False)
        self.assertFalse(self.eligible())
        self.now += DAY
        self.assertIsNone(self.store.advice(self.key, self.sig))
        self.assertTrue(self.eligible())

    def test_success_still_clears_failure_streak(self):
        self.record(False)
        self.record(True)
        self.record(False)
        self.assertTrue(self.eligible())


if __name__ == "__main__":
    unittest.main()
