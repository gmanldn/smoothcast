"""Production DLNA client exercised against the seeded loopback SOAP boundary."""
import pytest

import dlna
from fake_receivers import FakeDlnaRenderer, allow_loopback

MEDIA = "http://192.168.1.2:9000/media/token"


@pytest.mark.parametrize("seed", [42, 7719])
def test_seeded_soap_lifecycle_and_recovery(seed):
    with FakeDlnaRenderer(buffer_on_play=True) as tv, allow_loopback():
        tv.jitter_commands(seed=seed)
        renderer = tv.renderer()
        dlna.set_uri(renderer, MEDIA, "Film")
        dlna.play(renderer)
        assert dlna.info(renderer)["player_state"] == "BUFFERING"
        tv.settle()
        assert dlna.info(renderer)["player_state"] == "PLAYING"
        tv.drop("GetTransportInfo")
        assert dlna.info(renderer) is None
        assert dlna.info(renderer)["player_state"] == "PLAYING"
        dlna.pause(renderer)
        dlna.seek(renderer, 42)
        assert tv.position == 42
        dlna.stop(renderer)
        assert tv.state == "STOPPED"
        mutations = {"SetAVTransportURI", "Play", "Pause", "Seek", "Stop"}
        assert [action for action, _ in tv.calls if action in mutations] == [
            "SetAVTransportURI", "Play", "Pause", "Seek", "Stop",
        ]


def test_explicit_zero_delay_overrides_jitter_without_consuming_ordinal():
    with FakeDlnaRenderer() as tv, allow_loopback():
        tv.jitter_commands(seed=42, max_ms=50)
        tv.delay("Play", 0)
        renderer = tv.renderer()
        dlna.set_uri(renderer, MEDIA, "Film")
        with pytest.MonkeyPatch.context() as patch:
            def unexpected(_action):
                raise AssertionError("scripted zero must not sample jitter")
            patch.setattr(tv._jitter, "next_delay", unexpected)
            dlna.play(renderer)
        assert tv.state == "PLAYING"
