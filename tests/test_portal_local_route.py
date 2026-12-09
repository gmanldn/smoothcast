"""Pure route policy, using existing sanitized ffprobe technical facts."""
from copy import deepcopy

import pytest

import portal_local_route as route

AV = 'video/mp4; codecs="avc1.640029, mp4a.40.2"'
VIDEO = 'video/mp4; codecs="avc1.640029"'
AUDIO = 'audio/mp4; codecs="mp4a.40.2"'


@pytest.fixture
def facts():
    return {"format_name": "matroska,webm", "streams": [
        {"index": 2, "codec_type": "video", "codec_name": "h264",
         "profile": "High", "level": 41, "pix_fmt": "yuv420p", "width": 1920,
         "height": 1080, "disposition": {"default": 1}},
        {"index": 5, "codec_type": "audio", "codec_name": "aac", "profile": "LC",
         "channels": 2, "disposition": {"default": 1}},
    ]}


def test_verified_native_route_avoids_preparation(facts):
    assert route.choose(facts, "video", native_confirmed=True).mode == "direct"


def test_remux_explicit_browser_codec_support_and_stream_indices(facts):
    assert route.choose(facts, "video", supported={AV}) == route.Route("remux", 2, 5, AV)
    assert route.choose(facts, "video", supported={"video/mp4"}).mode == "transcode"
    assert route.choose(facts, "video", supported={AV}, transcode_available=False).mode == "remux"


@pytest.mark.parametrize("field,value", [
    ("codec_name", "hevc"), ("profile", "High 10"), ("profile", []),
    ("pix_fmt", "yuv420p10le"), ("level", 51), ("level", True),
    ("width", 3840), ("height", 2160), ("width", True),
])
def test_incompatible_video_does_not_remux(facts, field, value):
    facts["streams"][0][field] = value
    assert route.choose(facts, "video", supported={AV}).mode == "transcode"


@pytest.mark.parametrize("field,value", [
    ("codec_name", "dts"), ("profile", "HE-AAC"), ("channels", 6),
    ("channels", True), ("channels", 0),
])
def test_incompatible_audio_does_not_remux(facts, field, value):
    facts["streams"][1][field] = value
    assert route.choose(facts, "video", supported={AV}).mode == "transcode"


def test_video_only_and_audio_only(facts):
    video, audio = facts["streams"]
    assert route.choose({"streams": [video]}, "video", supported={VIDEO}) == route.Route("remux", 2, None, VIDEO)
    assert route.choose({"streams": [audio]}, "audio", supported={AUDIO}) == route.Route("remux", None, 5, AUDIO)
    assert route.choose({"streams": [audio]}, "video", supported={AV}).mode == "transcode"


def test_selected_audio_track_overrides_default(facts):
    other = deepcopy(facts["streams"][1])
    other.update(index=7, disposition={"default": 0})
    facts["streams"].append(other)
    assert route.choose(facts, "video", supported={AV}).audio_index == 5
    assert route.choose(facts, "video", supported={AV}, audio_index=7).audio_index == 7
    assert route.choose(facts, "video", supported={AV}, audio_index=99).mode == "transcode"
    facts["streams"][1]["disposition"] = {}
    assert route.choose(facts, "video", supported={AV}).mode == "transcode"


def test_cover_art_never_selected_as_video(facts):
    facts["streams"][0]["disposition"] = {"attached_pic": 1}
    assert route.choose(facts, "video", supported={AV}).mode == "transcode"


@pytest.mark.parametrize("broken", [None, {}, {"streams": []}, {"streams": [None]},
    {"streams": [{"index": True}]}, {"streams": [{"index": 2, "disposition": None}]},
    {"streams": [{"index": 2}, {"index": 2}]}, {"streams": [{}]*129}])
def test_missing_conflicting_or_malformed_evidence_fails_closed(broken):
    assert route.choose(broken, "video", supported={AV}).mode == "transcode"
    assert route.choose(broken, "video", supported={AV}, transcode_available=False).mode == "unavailable"


@pytest.mark.parametrize("kind,selection", [
    ("unknown", {}), ("audio", {"video_index": 1}), ("video", {"audio_index": True}),
    ("video", {"video_index": -1}), ("video", {"video_index": 65536}),
])
def test_invalid_selection_is_rejected(kind, selection):
    with pytest.raises(ValueError):
        route.choose({}, kind, **selection)
