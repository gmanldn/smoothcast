"""#10650: a TV that stalls without saying so is asked where it is, over real loopback CASTV2."""
from types import SimpleNamespace
import uuid

import pychromecast

import castctl
from fakecast import FakeCastReceiver
from pychromecast_backend import PyChromecastBackend
import receiver_watch as rw
from test_fakecast_protocol import wait_for
from test_virtual_cast_matrix import await_connected

CONTENT = "http://127.0.0.1/movie-0123456789abcdef0123456789abcdef.m3u8"
WAIT = 30.0


def test_a_playing_tv_is_asked_where_it_is_and_a_paused_one_is_left_alone(monkeypatch):
    with FakeCastReceiver(advertise=False) as receiver:
        with receiver._lock:
            receiver._app_id, receiver._media_state = "CC1AD845", "PLAYING"
            receiver._content_id, receiver._current_time = CONTENT, 10.0
        cast = pychromecast.get_chromecast_from_host(
            (receiver.host, receiver.port, uuid.uuid4(), "", "Fake TV"), tries=1, retry_wait=.1, timeout=1)

        def discover(*, callback, **_kwargs):
            callback(cast)
            return SimpleNamespace(stop_discovery=lambda: None)

        backend = PyChromecastBackend(discover=discover)
        monkeypatch.setattr(castctl, "_backend", backend)
        samples = []
        status = rw.ReceiverStatus(lambda _event: None)
        status.observe_samples(lambda info, active: samples.append((info.get("current_time"), active)))
        status.arm("film", generation=1, require_content_identity=True)
        assert status.bind_content(CONTENT, generation=1)
        try:
            assert backend.scan(timeout=0)
            await_connected(cast)
            status.start("Fake TV")
            status._feed._ask_interval = 0.05
            backend._refresh_status(str(cast.uuid))
            assert wait_for(lambda: (10.0, True) in samples, WAIT)
            # Nothing is pushed for this: the picture moved, the state did not change.
            with receiver._lock:
                receiver._current_time = 11.5
            assert wait_for(lambda: (11.5, True) in samples, WAIT), "the TV was never asked"
            with receiver._lock:
                receiver._media_state = "PAUSED"
            assert wait_for(lambda: status.watch._last[0] == "PAUSED", WAIT)
            assert not status.watch.playing_ours
        finally:
            status.close()
            backend.close()
