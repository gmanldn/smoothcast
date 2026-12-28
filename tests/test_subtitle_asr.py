import pytest

import subtitle_asr as a

LANGS = ["en", "fr", "ja"]


def req(**k):
    return a.AsrRequest(**{"enabled": True, **k})


def test_off_by_default_and_existing_track():
    with pytest.raises(a.AsrRefused):
        a.validate(a.AsrRequest(), LANGS)
    with pytest.raises(a.AsrRefused):
        a.validate(req(has_usable_track=True), LANGS)


def test_source_must_be_media_audio():
    for s in ("microphone", "ambient", ""):
        with pytest.raises(a.AsrRefused):
            a.validate(req(source=s), LANGS)


def test_remote_needs_consent():
    with pytest.raises(a.AsrRefused):
        a.validate(req(remote=True), LANGS)
    assert a.validate(req(remote=True, remote_consent=True), LANGS).remote


def test_language_from_model_capability():
    assert a.available_languages(["FR", "en", " ", "fr"]) == ("auto", "en", "fr")
    assert a.validate(req(language="JA"), LANGS).language == "ja"
    with pytest.raises(a.AsrRefused):
        a.validate(req(language="de"), LANGS)
    with pytest.raises(a.AsrRefused):
        a.validate(req(task="dub"), LANGS)


def test_fence_drops_stale_results():
    s = a.CueSession("m1", duration=60)
    assert s.try_enqueue()
    g = s.generation
    s.fence()
    assert not s.accept("m1", g, a.Cue(0, 2, "old"))
    assert s.try_enqueue()
    assert not s.accept("other", s.generation, a.Cue(0, 2, "x"))


def test_silence_low_confidence_and_bounds():
    s = a.CueSession("m", duration=10)
    g = s.generation
    assert not s.accept("m", g, a.Cue(0, 2, "   "))
    assert not s.accept("m", g, a.Cue(0, 2, "hi", confidence=0.1))
    assert not a.CueSession("m").accept("m", 0, a.Cue(0, 99, "long"))
    assert s.accept("m", g, a.Cue(8, 14, "clipped"))
    assert s.cues[-1].end == 10


def test_overlap_trimmed_and_queue_bounded():
    s = a.CueSession("m")
    g = s.generation
    assert s.accept("m", g, a.Cue(0, 3, "a"))
    assert s.accept("m", g, a.Cue(2, 5, "b"))
    assert s.cues[-1].start == 3
    assert not s.accept("m", g, a.Cue(1, 2, "c"))
    assert sum(s.try_enqueue() for _ in range(20)) == a.MAX_QUEUED_SEGMENTS


def test_an_earlier_part_is_inserted_in_film_order_and_never_overlaps():
    session = a.CueSession("film")
    for start, end, text in ((50, 52, "later"), (10, 12, "early"), (11, 60, "too long"),
                             (11, 20, "clipped"), (48, 55, "up to later"), (50, 51, "again")):
        session.accept("film", 0, a.Cue(start, end, text))
    assert [(c.start, c.end, c.text) for c in session.cues] == [
        (10, 12, "early"), (12, 20, "clipped"), (48, 50, "up to later"), (50, 52, "later")]
    assert [c.text for c in session.log] == ["later", "early", "clipped", "up to later"]
