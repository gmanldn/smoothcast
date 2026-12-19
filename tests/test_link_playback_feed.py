import stream_watchdog
import torrent_bandwidth
from link_playback_feed import PlaybackFeed


def _observe(dog, now, ahead):
    return dog.observe(session=SESSION, epoch=1, now=now,
                       receiver_state="PLAYING", owned=True, busy=False, encoder_seconds=now,
                       receiver_seconds=now, buffer_ahead_seconds=ahead, receiver_age=0.0)


SESSION = object()


def test_fresh_buffer_reported_and_stale_dropped():
    dog = stream_watchdog.StreamWatchdog()
    clock = [100.0]
    feed = PlaybackFeed(lambda: dog, lambda: clock[0])
    assert feed() is None                      # never measured
    _observe(dog, 100.0, 12.0)
    state = feed()
    assert state["buffer_s"] == 12.0 and state["was_throttled"] is False
    clock[0] = 111.0                           # older than 10 s
    assert feed() is None


def test_hysteresis_flag_carried_and_reset_on_missing():
    dog = stream_watchdog.StreamWatchdog()
    clock = [100.0]
    feed = PlaybackFeed(lambda: dog, lambda: clock[0])
    _observe(dog, 100.0, 5.0)
    assert feed()["was_throttled"] is False
    assert feed()["was_throttled"] is True
    _observe(dog, 100.0, 30.0)
    assert torrent_bandwidth.download_limit_arg(feed()) == str(torrent_bandwidth.WARM_FLOOR_BPS)
    clock[0] = 200.0
    assert feed() is None
    _observe(dog, 200.0, 30.0)
    assert feed()["was_throttled"] is False


def test_failures_keep_default():
    assert PlaybackFeed(lambda: None)() is None
    def boom():
        raise RuntimeError
    assert PlaybackFeed(boom)() is None
    dog = stream_watchdog.StreamWatchdog()
    _observe(dog, 1.0, float("nan"))
    assert PlaybackFeed(lambda: dog, lambda: 1.0)() is None
    assert torrent_bandwidth.download_limit_arg(None) == "8M"
