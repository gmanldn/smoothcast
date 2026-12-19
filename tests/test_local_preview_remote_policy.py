"""Fast, network-free guard for local native media policy (#5303)."""
from html.parser import HTMLParser

import pytest

import portal_local_preview


class _LocalVideoParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.videos = []

    def handle_starttag(self, tag, attrs):
        if dict(attrs).get("id") == "localPreviewVideo":
            self.videos.append((tag, dict(attrs)))


def _assert_local_policy(markup):
    parser = _LocalVideoParser()
    parser.feed(markup)
    parser.close()
    assert len(parser.videos) == 1, "exactly one local player"
    tag, attrs = parser.videos[0]
    assert tag == "video"
    assert "disableremoteplayback" in attrs, "local player must opt out of remote playback"
    assert "playsinline" in attrs, "local player must stay inline"
    assert "src" not in attrs, "no initial source before local user intent"
    assert "autoplay" not in attrs, "no autoplay before local user intent"


def test_shipped_local_video_is_remote_disabled_and_inert():
    _assert_local_policy(portal_local_preview.panel_html())


@pytest.mark.parametrize("original,replacement", [
    (" disableremoteplayback", ""),
    (" playsinline", ""),
    ('id="localPreviewVideo"', 'id="localPreviewVideo" src="/unexpected"'),
    ('id="localPreviewVideo"', 'id="localPreviewVideo" autoplay'),
])
def test_local_video_policy_detects_regressions(original, replacement):
    markup = portal_local_preview.panel_html()
    assert original in markup
    mutated = markup.replace(original, replacement, 1)
    assert mutated != markup
    with pytest.raises(AssertionError):
        _assert_local_policy(mutated)


def test_local_player_records_first_frame_latency_locally():
    markup = portal_local_preview.panel_html()
    assert "dataset.firstFrameMs" in markup
    assert '"loadeddata"' in markup
    assert "/api/action" not in markup.split("firstFrameStart=performance.now()")[1][:200]
