"""#9773 auto-caption-only videos without ``language``, and unset link isolation."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import youtube_captions as captions
import youtube_transcript as yt

VIDEO = "aqz-KE-bpKQ"


def track(**query):
    extra = "".join(f"&{key}={value}" for key, value in query.items())
    return [{"ext": "json3", "url": f"https://www.youtube.com/api/timedtext?v={VIDEO}&fmt=json3{extra}"}]


def test_original_auto_track_is_found_without_language_or_orig_tag():
    info = {"subtitles": {}, "automatic_captions": {
        "de": track(kind="asr", lang="ja", tlang="de"),
        "en": track(kind="asr", lang="ja", tlang="en"),
        "ja": track(kind="asr", lang="ja")}}
    url, kind = yt.pick(info, VIDEO, ["en"])
    assert kind == "auto" and url == info["automatic_captions"]["ja"][0]["url"]
    assert captions.choose_captions(VIDEO, ["de"]) == "ja"  # never the translation


def test_translations_alone_are_never_chosen():
    info = {"subtitles": {}, "automatic_captions": {"de": track(kind="asr", lang="ja", tlang="de")}}
    assert yt.pick(info, VIDEO, ["de"]) is None


@pytest.mark.parametrize("provider", [None, SimpleNamespace(launcher="")])
def test_unset_link_isolation_says_set_up_is_needed(monkeypatch, provider):
    monkeypatch.delenv("SMOOTHCAST_TEST_CONTEXT", raising=False)
    monkeypatch.setattr(yt, "_enabled", lambda w: True)
    w = SimpleNamespace(owner=SimpleNamespace(external=SimpleNamespace(provider=lambda: provider)))
    assert yt.start(w, None, f"https://www.youtube.com/watch?v={VIDEO}") == yt.SETUP
