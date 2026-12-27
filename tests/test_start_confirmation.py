"""A cast is treated as started only when the receiver confirms it (issue #238).

start_transcode()/start_direct() used a fixed 2.0 s / 2.5 s sleep and then a
one-off catt process check, so a cast that failed a moment later looked
successful. They now poll the receiver (a fake castctl.info here) until it
reports our media, or fail with a clear message.
"""
from __future__ import annotations

import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
import streamer


class _FakeStdout:
    def __init__(self, text: str) -> None:
        self._text = text

    def read(self) -> str:
        return self._text


def _ticking(values):
    seq = iter(values)
    return lambda: next(seq)


def _fake_caster(*, code=None, stdout=None):
    caster = mock.Mock()
    caster.poll.return_value = code
    caster.returncode = code
    caster.stdout = _FakeStdout(stdout) if stdout is not None else None
    return caster


class AwaitReceiverTests(unittest.TestCase):
    def test_confirms_once_the_receiver_reports_our_media(self):
        session = streamer.Session()
        session.caster = _fake_caster(code=None)
        with mock.patch.object(streamer.castctl, "info",
                               side_effect=[{}, {"player_state": "PLAYING"}]) as info, \
             mock.patch.object(streamer.time, "sleep"):
            session._await_receiver("TV", lambda value: bool(value))
        self.assertEqual(info.call_count, 2)

    def test_a_failed_caster_is_reported_immediately(self):
        session = streamer.Session()
        session.caster = _fake_caster(code=2, stdout="boom: not a receiver")
        with mock.patch.object(streamer.castctl, "info") as info:
            with self.assertRaisesRegex(streamer.StreamError, "boom: not a receiver"):
                session._await_receiver("TV", lambda value: True)
        info.assert_not_called()

    def test_an_unconfirmed_receiver_times_out_with_a_clear_message(self):
        session = streamer.Session()
        session.caster = _fake_caster(code=None)
        clock = _ticking([0.0] + [float(n) for n in range(1, 400)])
        with mock.patch.object(streamer.castctl, "info", return_value=None), \
             mock.patch.object(streamer.time, "monotonic", side_effect=clock), \
             mock.patch.object(streamer.time, "sleep"):
            with self.assertRaisesRegex(streamer.StreamError, "did not return status"):
                session._await_receiver("TV", lambda value: False, timeout=5.0)

    def test_a_reachable_receiver_that_never_confirms_is_reported(self):
        session = streamer.Session()
        session.caster = _fake_caster(code=None)
        clock = _ticking([0.0] + [float(n) for n in range(1, 400)])
        with mock.patch.object(streamer.castctl, "info",
                               return_value={"player_state": "IDLE"}), \
             mock.patch.object(streamer.time, "monotonic", side_effect=clock), \
             mock.patch.object(streamer.time, "sleep"):
            with self.assertRaisesRegex(streamer.StreamError, "did not confirm playback"):
                session._await_receiver("TV", lambda value: False, timeout=5.0)

    def test_unavailable_info_does_not_crash_the_poll(self):
        session = streamer.Session()
        session.caster = _fake_caster(code=None)
        clock = _ticking([0.0] + [float(n) for n in range(1, 400)])
        with mock.patch.object(streamer.castctl, "info", side_effect=OSError("no catt")), \
             mock.patch.object(streamer.time, "monotonic", side_effect=clock), \
             mock.patch.object(streamer.time, "sleep"):
            with self.assertRaisesRegex(streamer.StreamError, "did not return status"):
                session._await_receiver("TV", lambda value: False, timeout=5.0)


class StartDirectConfirmationTests(unittest.TestCase):
    def _media(self, root: pathlib.Path) -> streamer.MediaInfo:
        return streamer.MediaInfo(path=root / "movie.mp4", duration=90.0)

    def test_start_direct_succeeds_when_the_receiver_confirms(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as work:
            root = pathlib.Path(work)
            session = streamer.Session()
            with mock.patch.object(streamer, "_save_session"), \
                 mock.patch.object(streamer.time, "sleep") as sleep, \
                 mock.patch.object(streamer.castctl, "info",
                                   return_value={"player_state": "PLAYING",
                                                 "title": "Film",
                                                 "content_id": "http://host:9000/movie.mp4"}) as info, \
                 mock.patch.object(streamer.subprocess, "Popen",
                                   return_value=_fake_caster(code=0)):
                session.start_direct(
                    self._media(root), device="TV", title="Film",
                    subs_file=None, subs_disabled=True)
            self.assertIsNotNone(session.state)
            self.assertEqual(session.state.direct_content_id, "http://host:9000/movie.mp4")
            self.assertEqual(session._smoothcast_direct_content_id, session.state.direct_content_id)
            self.assertEqual(info.call_args.args[0], "TV")
            # confirmation is polled, never a fixed settle sleep (#238)
            self.assertNotIn(mock.call(2.5), sleep.call_args_list)

    def test_start_direct_fails_when_the_receiver_never_confirms(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as work:
            root = pathlib.Path(work)
            session = streamer.Session()
            clock = _ticking([0.0] + [float(n) for n in range(1, 400)])
            with mock.patch.object(streamer, "_save_session"), \
                 mock.patch.object(streamer.time, "sleep"), \
                 mock.patch.object(streamer.time, "monotonic", side_effect=clock), \
                 mock.patch.object(streamer.castctl, "info", return_value=None), \
                 mock.patch.object(streamer.subprocess, "Popen",
                                   return_value=_fake_caster(code=0)):
                with self.assertRaisesRegex(streamer.StreamError, "did not return status"):
                    session.start_direct(
                        self._media(root), device="TV", title="Film",
                        subs_file=None, subs_disabled=True)
            self.assertIsNone(session.state)


if __name__ == "__main__":
    unittest.main()


class HlsReadinessTests(unittest.TestCase):
    def test_ownership_is_not_playback_confirmation(self):
        import playback_state
        url = "http://192.168.1.10:9000/current.m3u8"
        buffering = {"player_state": "BUFFERING", "content_id": url, "title": "Film"}
        assert playback_state.hls_session_matches(buffering, url, "Film")
        assert not playback_state.hls_start_confirmed(buffering, url, "Film")
        assert not playback_state.hls_start_confirmed({**buffering, "player_state": "PLAYING",
                                                     "content_id": url + "?old"}, url, "Film")
        assert playback_state.hls_start_confirmed({**buffering, "player_state": "PLAYING"}, url, "Film")
        assert playback_state.hls_start_confirmed({**buffering, "player_state": "PAUSED"}, url, "Film")

    def test_wait_skips_matching_buffering_and_wrong_media(self):
        import playback_state
        url = "http://192.168.1.10:9000/current.m3u8"
        sample = {"player_state": "BUFFERING", "content_id": url, "title": "Film"}
        playing = {**sample, "player_state": "PLAYING", "current_time": 0.5}
        session = streamer.Session()
        session.caster = _fake_caster(code=None)
        with (
            mock.patch.object(streamer.castctl, "supports_push_status", return_value=False),
            mock.patch.object(streamer.castctl, "info", side_effect=[sample,
                {**playing, "content_id": url + "?previous"}, playing]) as info,
            mock.patch.object(streamer.time, "sleep"),
        ):
            result = session._await_receiver("TV", lambda v: playback_state.hls_start_confirmed(v, url, "Film"))
        assert result == playing and info.call_count == 3


    def test_exact_receiver_confirmation_matrix(self):
        import playback_state
        url = "http://192.168.1.10:9000/current.m3u8"
        cases = [
            (None, False),
            ([], False),
            ({"player_state": "PLAYING", "title": "Film"}, False),
            ({"player_state": "PLAYING", "content_id": url,
              "media_metadata": {"title": "Previous film"}}, False),
            ({"player_state": "IDLE", "content_id": url, "title": "Film"}, False),
            ({"player_state": "BUFFERING", "content_id": url, "title": "Film"}, False),
            ({"player_state": "PAUSED", "content_id": url,
              "media_metadata": {"title": "Film"}}, True),
            ({"player_state": "PLAYING", "content_id": url}, True),
        ]
        for report, expected in cases:
            with self.subTest(report=report):
                self.assertIs(playback_state.hls_start_confirmed(report, url, "Film"), expected)
