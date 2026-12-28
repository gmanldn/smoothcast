"""The local soundtrack picker never shows two indistinguishable entries (#5030)."""
import portal_local_tracks as tracks


def _audio(index, **tags):
    row = {"index": index, "codec_type": "audio", "codec_name": "aac", "channels": 2,
           "disposition": {"default": 0}}
    if tags:
        row["tags"] = tags
    return row


def _facts(*audio):
    return {"streams": [{"index": 0, "codec_type": "video", "codec_name": "h264",
                         "disposition": {"default": 1}}, *audio]}


def _labels(*audio):
    return [row["label"] for row in tracks.audio_menu(_facts(*audio), "video")]


def test_untitled_tracks_with_the_same_codec_get_distinct_labels():
    labels = _labels(_audio(1), _audio(2), _audio(3))
    assert len(set(labels)) == 3
    assert all(label.startswith("AAC 2ch") for label in labels)


def test_labels_stay_bounded_when_disambiguated():
    long_title = "y" * 40
    rows = [_audio(1, title=long_title), _audio(2, title=long_title)]
    for row in rows:
        row["codec_name"] = "c" * 60  # base label already fills MAX_LABEL
    labels = _labels(*rows)
    assert all(len(label) == tracks.MAX_LABEL for label in labels)
    assert len(set(labels)) == 2
    assert all(len(label) <= tracks.MAX_LABEL for label in labels)


def test_already_distinct_labels_are_left_alone():
    assert _labels(_audio(1, language="eng"), _audio(2, language="deu")) == [
        "eng · AAC 2ch", "deu · AAC 2ch"]


def test_a_single_track_is_not_numbered():
    assert _labels(_audio(1)) == ["AAC 2ch"]


def test_disambiguation_does_not_change_the_underlying_rows():
    facts = _facts(_audio(1), _audio(2))
    assert [row["label"] for row in tracks.audio_rows(facts)] == ["AAC 2ch", "AAC 2ch"]
