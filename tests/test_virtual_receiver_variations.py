"""Seeded synthetic SOAP status variation inspired by published receiver behaviour.

DLNA guidance permits zero duration for unknown media and some devices omit
position support. These combinations are fault models, not named-device claims.
Every server binds to loopback; no real receiver is contacted. Refs #9599.
"""
import random

import pytest

import dlna
from fake_receivers import FakeDlnaRenderer, allow_loopback


READ_ONLY = {"GetTransportInfo", "GetPositionInfo", "GetVolume", "GetMute"}


class VariableStatusRenderer(FakeDlnaRenderer):
    def __init__(self, *, duration_text, position_text, metadata, **kwargs):
        super().__init__(**kwargs)
        self.status_fields = {"TrackDuration": duration_text, "RelTime": position_text,
                              "TrackMetaData": metadata}

    def _perform(self, action, params):
        result = super()._perform(action, params)
        if action == "GetPositionInfo" and isinstance(result, dict):
            for field, value in self.status_fields.items():
                if value is None:
                    result.pop(field, None)
                else:
                    result[field] = value
        return result


DURATIONS = (("00:01:00", 60), ("0:00:00", 0), ("NOT_IMPLEMENTED", 0), (None, 0))
POSITIONS = (("00:00:12", 12), ("00:00:12.500", 12.5), ("NOT_IMPLEMENTED", 0), (None, 0))
METADATA = (("<DIDL-Lite><title>Fixture &amp; song</title></DIDL-Lite>", "Fixture & song"),
            ("<partial", "Fake TV"), (None, "Fake TV"))


@pytest.mark.parametrize("seed", range(16))
def test_seeded_status_variations_are_read_only_and_recover(seed):
    # Stratify the two clock dimensions to guarantee every pair, then vary
    # the independent metadata, service availability and transport state.
    rng = random.Random(seed)
    duration, expected_duration = DURATIONS[seed // 4]
    position, expected_position = POSITIONS[seed % 4]
    metadata, expected_title = rng.choice(METADATA)
    rendering = rng.choice((True, False))
    state = rng.choice(("PLAYING", "PAUSED_PLAYBACK", "TRANSITIONING"))
    expected_state = {"PLAYING": "PLAYING", "PAUSED_PLAYBACK": "PAUSED",
                      "TRANSITIONING": "BUFFERING"}[state]
    with allow_loopback(), VariableStatusRenderer(
            duration_text=duration, position_text=position, metadata=metadata,
            rendering_control=rendering, duration=60) as tv:
        renderer = tv.renderer()
        with tv._lock:
            tv.uri = f"http://127.0.0.1:{tv.port}/synthetic.mp4"
            tv.position, tv.state = 12, state
        status = dlna.info(renderer)
        assert status["player_state"] == expected_state
        assert status["current_time"] == expected_position
        assert status["duration"] == expected_duration
        assert status["title"] == expected_title
        assert ("volume_level" in status) == rendering
        tv.drop("GetTransportInfo")
        assert dlna.info(renderer) is None
        assert dlna.info(renderer) == status
        assert tv.position == 12 and tv.state == state
        assert {name for name, _ in tv.calls} <= READ_ONLY
