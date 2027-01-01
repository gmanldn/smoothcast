"""Local speech transcript (#8530): install on request only, cues follow playback, honest states."""
import io
import json
import pathlib
import queue
import subprocess
import threading
import wave
from types import SimpleNamespace

import pytest

import portal_transcript
import subtitle_engine
import subtitle_asr
import subtitle_transcribe
from portal_errors import PortalRequestError


class Child:
    def __init__(self, rows):
        self.stdout = [json.dumps(row) + "\n" for row in rows]
        self.stdin = io.StringIO()
        self.killed = False

    def wait(self):
        return 0

    def kill(self):
        self.killed = True


def engine(tmp_path, *, present=True, ready=True, rows=(), free=10**10, ran=None):
    folder = tmp_path / "model"
    if ready:
        folder.mkdir()
        (folder / "ready").write_text("tiny")
    child = Child(rows)
    built = subtitle_engine.SpeechEngine(
        run=lambda command, **_kw: ran.append(command), popen=lambda *a, **kw: child,
        present=lambda: present, can_install=lambda: False, folder=lambda: folder, free_bytes=lambda: free)
    return built, child


def test_missing_engine_is_said_plainly_and_nothing_is_installed(tmp_path):
    ran = []
    speech, _child = engine(tmp_path, present=False, ready=False, ran=ran)
    assert speech.view(None, None)["state"] == "unavailable"
    assert speech.install() is False and ran == []
    assert "not installed" in speech.start("/x.mkv", 0, 0, "ffmpeg")


def test_cues_show_at_the_playback_position_and_stop_with_the_film(tmp_path):
    film = tmp_path / "a.mkv"
    film.write_bytes(b"x")
    speech, child = engine(tmp_path, rows=[{"cue": {"start": 10, "end": 12, "text": " hello  there "}}])
    assert speech.start(str(film), 10, 100, "ffmpeg") == ""
    for thread in __import__("threading").enumerate():
        if thread.name == "sc-speech-cues":
            thread.join(2)
    assert speech.view(str(film), 11.0)["line"] == "hello there"
    assert speech.view(str(film), 40.0)["line"] == ""
    assert speech.view(None, None)["cues"] == 0


def test_low_memory_refuses_and_child_emits_cues_in_film_time(tmp_path, monkeypatch, capsys):
    film = tmp_path / "a.mkv"
    film.write_bytes(b"x")
    speech, _child = engine(tmp_path, free=1)
    assert "memory" in speech.start(str(film), 0, 0, "ffmpeg")
    chunks = iter([True, False, False])  # one line, the end of the film, nothing before 50 s
    monkeypatch.setattr(subtitle_transcribe, "extract", lambda *a: next(chunks))
    samples = ("samples",)  # stands in for the array, so this runs without numpy
    monkeypatch.setattr(subtitle_transcribe, "load", lambda path: samples)
    segment = SimpleNamespace(start=1.0, end=2.0, text=" hi ", avg_logprob=-0.1)
    heard = []
    model = SimpleNamespace(transcribe=lambda audio, **kw: heard.append(audio) or (
        [segment], SimpleNamespace(language="fr", language_probability=0.9)))
    subtitle_transcribe.run(model, str(film), 50.0, "ffmpeg", queue.Queue())
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert rows[0]["cue"]["start"] == 51.0 and rows[0]["cue"]["language"] == "fr"
    assert rows[-1] == {"finished": True}
    analysis = next(row["analysis"] for row in rows if "analysis" in row)
    assert analysis["start"] == 50 and analysis["end"] == pytest.approx(50 + 1 / 16000)
    assert heard[0] is samples  # what was loaded, never the WAV's path
    chunks = iter([True, False, False, False])
    seek: queue.Queue = queue.Queue()
    seek.put(600.0)
    subtitle_transcribe.run(model, str(film), 50.0, "ffmpeg", seek)
    assert json.loads(capsys.readouterr().out.splitlines()[0])["cue"]["start"] == 601.0


def test_install_is_host_only_and_needs_the_background_room(tmp_path):
    assert portal_transcript.OPS["install"] == "room:host"
    with pytest.raises(PortalRequestError):
        portal_transcript.apply(SimpleNamespace(), {"op": "status"})
    errors = []
    server = SimpleNamespace(session_participant=lambda t: "p", _session_key=lambda t: "k",
                             session_key_has_capability=lambda key, cap: cap == "room:write",
                             dispatch=lambda *a: pytest.fail("a guest must not install"))
    handler = SimpleNamespace(server=server, _cookie_token=lambda: "t",
                              _error=lambda status, message: errors.append(status))
    portal_transcript.respond(handler, {"op": "install"})
    assert errors == [403]


def test_the_engine_gets_samples_not_a_path(tmp_path, monkeypatch, capsys):
    numpy = pytest.importorskip("numpy")  # arrives with faster-whisper, not with SmoothCast
    heard = []

    def extract(_ffmpeg, _source, start, target, _seconds):
        if start:
            return False
        with wave.open(target, "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(16000)
            audio.writeframes((16384).to_bytes(2, "little", signed=True) * 1600)
        return True

    def transcribe(audio, **_kw):
        heard.append(audio)
        return [], SimpleNamespace(language="en", language_probability=1.0)

    monkeypatch.setattr(subtitle_transcribe, "extract", extract)
    model = SimpleNamespace(transcribe=transcribe)
    subtitle_transcribe.run(model, "film", 0.0, "ffmpeg", queue.Queue())
    subtitle_transcribe.check(model)
    for audio in heard:
        assert isinstance(audio, numpy.ndarray) and audio.dtype == numpy.float32 and audio.ndim == 1
    assert [len(audio) for audio in heard] == [1600, 16000] and heard[0][0] == 0.5


def test_lines_are_timed_from_the_words_not_across_pauses(monkeypatch):
    asked = []
    chunks = iter([True, False])
    monkeypatch.setattr(subtitle_transcribe, "extract", lambda *a: next(chunks))
    monkeypatch.setattr(subtitle_transcribe, "load", lambda _path: [0.0] * 1600)
    model = SimpleNamespace(transcribe=lambda _audio, **kw: asked.append(kw) or (
        [], SimpleNamespace(language="en", language_probability=1.0)))
    subtitle_transcribe.run(model, "film", 0.0, "ffmpeg", queue.Queue())
    assert asked[0]["word_timestamps"] is True


def test_a_failed_self_check_never_marks_the_engine_ready(tmp_path, monkeypatch):
    logged = []
    monkeypatch.setattr(subtitle_engine.error_log, "log", lambda message, **_kw: logged.append(message))

    def run(command, **_kw):
        if "--check" in command:
            raise subprocess.CalledProcessError(1, command, stderr=b"TypeError: metadata_errors")

    speech = subtitle_engine.SpeechEngine(run=run, present=lambda: True, folder=lambda: tmp_path / "model")
    speech._install()
    assert not speech.ready() and "metadata_errors" in logged[0]


def test_the_page_keeps_following_until_playback_passes_the_last_cue(tmp_path):
    film = tmp_path / "a.mkv"
    film.write_bytes(b"x")
    speech, _child = engine(tmp_path, rows=[{"cue": {"start": 10, "end": 12, "text": "hi"}},
                                            {"finished": True}])
    assert speech.start(str(film), 0, 100, "ffmpeg") == ""
    for thread in threading.enumerate():
        if thread.name == "sc-speech-cues":
            thread.join(2)
    early = speech.view(str(film), 2.0)
    assert early["state"] == "finished" and early["follow"] is True
    assert speech.view(str(film), None)["follow"] is True  # a LOAD window must not end polling
    assert speech.view(str(film), 14.0)["follow"] is False
    script = portal_transcript.panel_html()
    assert "!probed||running||follow||" in script and "asking=false;probed=true" in script


def segment(start, end, text):
    return SimpleNamespace(start=start, end=end, text=text, avg_logprob=-0.1)


def test_analysis_coverage_counts_unique_ranges_and_measures_stage_eta():
    progress = subtitle_asr.AnalysisProgress(100.0)
    for first, last, elapsed, now in [(50, 60, 5, 5), (60, 70, 5, 10),
                                      (0, 10, 10, 20), (5, 15, 5, 25)]:
        assert progress.record({"start": first, "end": last, "elapsed": elapsed}, now)
    result = progress.snapshot(now=25, running=True, full=True)
    assert result == {"processed_seconds": 35, "duration_seconds": 100,
                      "fraction": 0.35, "eta_seconds": [32, 65]}
    assert not progress.record({"start": 50, "end": 60, "elapsed": 1}, 26)
    assert progress.snapshot(now=25, running=True, full=False)["eta_seconds"] is None
    assert progress.snapshot(now=56, running=True, full=True)["eta_seconds"] is None
    assert progress.snapshot(now=25, running=False, full=True)["eta_seconds"] is None


@pytest.mark.parametrize("event", [None, {}, {"start": True, "end": 10, "elapsed": 2},
                                  {"start": 0, "end": float("nan"), "elapsed": 2},
                                  {"start": 0, "end": 30, "elapsed": 2},
                                  {"start": -1, "end": 10, "elapsed": 2},
                                  {"start": 0, "end": 10, "elapsed": 0}])
def test_invalid_analysis_events_do_not_inflate_coverage(event):
    progress = subtitle_asr.AnalysisProgress(100)
    assert not progress.record(event, 10)
    assert progress.snapshot(now=10, running=True, full=True)["processed_seconds"] == 0


def test_unknown_duration_and_fragmentation_do_not_fabricate_progress(monkeypatch):
    progress = subtitle_asr.AnalysisProgress()
    assert progress.record({"start": 30, "end": 40, "elapsed": 5}, 5)
    assert progress.snapshot(now=5, running=True, full=True) == {
        "processed_seconds": 10, "duration_seconds": None, "fraction": None, "eta_seconds": None}
    monkeypatch.setattr(subtitle_asr, "MAX_ANALYSIS_INTERVALS", 1)
    assert not progress.record({"start": 0, "end": 10, "elapsed": 5}, 10)
    assert progress.snapshot(now=10, running=True, full=True)["processed_seconds"] is None


def test_full_transcript_eta_waits_for_stage_measurements(tmp_path, monkeypatch):
    film = tmp_path / "a.mkv"
    film.write_bytes(b"x")
    speech, child = engine(tmp_path)
    monkeypatch.setattr(speech, "_spawn", lambda *_args: None)
    assert speech.start(str(film), 0, 100, "ffmpeg") == ""

    def feed(first, last):
        # Pause the child reader after emitting each batch without ending the job.
        for start in range(first, last, 10):
            yield json.dumps({"analysis": {"start": start, "end": start + 10, "elapsed": 2}})

    def rows():
        yield from feed(0, 40)
        speech.keep_whole()
        progress = speech.view(str(film), None)["analysis"]
        assert progress["processed_seconds"] == 40
        assert progress["eta_seconds"] is None
        yield from feed(40, 60)
        speech.keep_whole()  # Repeated full-file requests must retain stage evidence.
        yield from feed(60, 80)
        assert speech.view(str(film), None)["analysis"]["eta_seconds"] == [4, 4]

    child.stdout = rows()
    speech._follow(child, speech._cues, io.StringIO())


def test_analysis_progress_is_tied_to_the_active_child(tmp_path):
    film = tmp_path / "a.mkv"
    film.write_bytes(b"x")
    speech, _child = engine(tmp_path, rows=[{"done": 90},
                                            {"analysis": {"start": 80, "end": 81, "elapsed": 2}},
                                            {"finished": True}])
    assert speech.start(str(film), 80, 100, "ffmpeg") == ""
    for thread in threading.enumerate():
        if thread.name == "sc-speech-cues":
            thread.join(2)
    analysis = speech.view(str(film), 81)["analysis"]
    assert analysis["processed_seconds"] == 1 and analysis["fraction"] == 0.01
    assert analysis["eta_seconds"] is None
    speech.stop()
    assert speech.view(None, None)["analysis"] is None


def test_long_segments_are_split_and_keep_every_word():
    text = " ".join(f"w{n}" for n in range(40))
    rows = list(subtitle_transcribe.cues([segment(0.0, 29.0, text)], 100.0, "en"))
    assert " ".join(row["text"] for row in rows) == text
    assert all(row["end"] - row["start"] <= 7.0 for row in rows)
    assert rows[0]["start"] == 100.0 and rows[-1]["end"] == pytest.approx(129.0)


def test_word_time_excludes_gaps_and_counts_overlap_once():
    spoken = segment(0.0, 12.0, "one two three four")
    spoken.words = [SimpleNamespace(start=a, end=b) for a, b in
                    [(1.0, 2.0), (1.5, 3.0), (7.0, 8.0), (9.0, 10.0)]]
    rows = list(subtitle_transcribe.cues([spoken], 100.0, "en"))
    assert len(rows) == 2
    assert [row["speech_seconds"] for row in rows] == pytest.approx([2.0, 2.0])
    spoken.words[0].start = float("nan")
    assert all("speech_seconds" not in row for row in subtitle_transcribe.cues([spoken], 0.0, "en"))


def vocal_segment():
    spoken = segment(0.0, 10.0, "One two three four")
    spoken.no_speech_prob = 0.05
    spoken.words = [SimpleNamespace(word=w, start=a, end=b, probability=0.94)
                    for w, a, b in [(" One", 0.4, 0.9), (" two", 1.1, 1.3),
                                    (" three", 5.5, 6.6), (" four", 7.0, 7.4)]]
    return spoken


def test_high_confidence_cues_follow_actual_words_and_break_on_pauses():
    rows = list(subtitle_transcribe.cues([vocal_segment()], 100.0, "en"))
    assert [r["text"] for r in rows] == ["One two", "three four"]
    assert [(r["start"], r["end"]) for r in rows] == [(100.4, 101.3), (105.5, 107.4)]
    assert [w["start"] for r in rows for w in r["word_timing"]] == [100.4, 101.1, 105.5, 107.0]
    assert [r["speech_seconds"] for r in rows] == pytest.approx([0.7, 1.5])


@pytest.mark.parametrize("damage", ["silence", "weak_word", "weak_segment", "different_text",
                                    "overlap", "outside", "nonfinite"])
def test_uncertain_recognition_does_not_supply_cadence_evidence(damage):
    spoken = vocal_segment()
    if damage == "silence":
        spoken.no_speech_prob = 0.8
    elif damage == "weak_word":
        spoken.words[1].probability = 0.4
    elif damage == "weak_segment":
        spoken.avg_logprob = -1.0
    elif damage == "different_text":
        spoken.words[1].word = " unrelated"
    elif damage == "overlap":
        spoken.words[1].start = 0.8
    elif damage == "outside":
        spoken.words[-1].end = 11.0
    else:
        spoken.avg_logprob = float("nan")
    rows = list(subtitle_transcribe.cues([spoken], 0.0, "en"))
    assert rows and all("word_timing" not in r for r in rows)
    assert " ".join(r["text"] for r in rows) == spoken.text


def test_chunks_end_in_silence_and_the_next_starts_there(monkeypatch, capsys):
    numpy = pytest.importorskip("numpy")
    audio = numpy.ones(20 * 16000, dtype=numpy.float32)
    audio[17 * 16000:17 * 16000 + 1600] = 0.0
    starts, heard = [], []
    monkeypatch.setattr(subtitle_transcribe, "extract",
                        lambda _f, _s, start, _t, _n: starts.append(start) or len(starts) == 1)
    monkeypatch.setattr(subtitle_transcribe, "load", lambda _path: audio)
    model = SimpleNamespace(transcribe=lambda samples, **_kw: heard.append(len(samples)) or (
        [], SimpleNamespace(language="en", language_probability=1.0)))
    subtitle_transcribe.run(model, "film", 0.0, "ffmpeg", queue.Queue())
    assert starts == [0.0, 17.05] and heard == [int(17.05 * 16000)]


@pytest.mark.parametrize("reported,first", [(50.0, 50.0), (58.0, 58.0), (20.0, 50.0)])
def test_the_first_chunk_is_short_and_starts_at_the_playhead(monkeypatch, capsys, reported, first):
    asked = []
    monkeypatch.setattr(subtitle_transcribe, "extract",
                        lambda _f, _s, start, _t, seconds: bool(asked.append((start, seconds))))
    waited: queue.Queue = queue.Queue()
    waited.put(reported)
    subtitle_transcribe.run(None, "film", 50.0, "ffmpeg", waited)
    assert asked[0] == (first, 10.0)


def test_short_chunks_build_a_lead_without_a_hole(monkeypatch, capsys):
    numpy = pytest.importorskip("numpy")
    rate = 16000
    film = numpy.ones(90 * rate, dtype=numpy.float32)
    film[6 * rate:6 * rate + 1600] = 0.0  # an early pause makes the first chunk as short as it gets
    asked, positions, languages, heard, playhead = [], queue.Queue(), [], [], []
    chunk = []

    def extract(_ffmpeg, _source, start, _target, seconds):
        asked.append((start, seconds))
        chunk[:] = [film[int(start * rate):int((start + seconds) * rate)]]
        return len(asked) < 6

    def transcribe(samples, language, **_kw):
        languages.append(language)
        heard.append(len(samples) / rate)
        playhead.append(sum(heard) * 0.35)  # a slow computer: playback runs on meanwhile
        positions.put(playhead[-1])
        return [], SimpleNamespace(language="fr", language_probability=0.9)

    monkeypatch.setattr(subtitle_transcribe, "extract", extract)
    monkeypatch.setattr(subtitle_transcribe, "load", lambda _path: chunk[0])
    subtitle_transcribe.run(SimpleNamespace(transcribe=transcribe), "film", 0.0, "ffmpeg", positions)
    done = [json.loads(line)["done"] for line in capsys.readouterr().out.splitlines() if "done" in line]
    assert 6.0 <= done[0] <= 6.1  # the cut falls in the pause
    starts = [start for start, _ in asked]
    assert starts[1:] == done  # nothing is jumped over
    assert all(start >= now for start, now in zip(starts[1:], playhead[1:]))  # never overtaken
    assert [seconds for _start, seconds in asked][:2] == [10.0, 10.0] and asked[-1][1] == 20.0
    assert languages[:3] == [None, None, None] and languages[-1] == "fr"  # short chunks do not fix it


def test_a_film_without_audio_is_not_logged_as_a_backend_failure(tmp_path, monkeypatch):
    logged = []
    monkeypatch.setattr(subtitle_engine.error_log, "log", lambda message, **kw: logged.append(kw.get("code")))
    film = tmp_path / "a.mkv"
    film.write_bytes(b"x")
    for reason, expected in (("no_audio", []), ("extract", ["cast.backend_failure"])):
        folder = tmp_path / reason
        folder.mkdir()
        speech, child = engine(folder, rows=[{"failed": reason, "detail": "x"}])
        speech._child, logged[:] = child, []
        speech._read(child, None, io.BytesIO())
        assert logged == expected and speech.view(None, None)["error"] == subtitle_engine.FAILURES[reason]


@pytest.mark.parametrize("stderr,reason", [(b"Stream map '' matches no streams.", "no audio track"),
                                           (b"Invalid data found", "could not be read")])
def test_failed_extraction_is_never_a_complete_transcript(tmp_path, monkeypatch, capsys, stderr, reason):
    monkeypatch.setattr(subtitle_transcribe.subprocess, "run",
                        lambda command, **_kw: subprocess.CompletedProcess(command, 1, stderr=stderr))
    subtitle_transcribe.run(None, "film", 0.0, "ffmpeg", queue.Queue())
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    monkeypatch.setattr(subtitle_engine.error_log, "log", lambda *_a, **_kw: None)
    film = tmp_path / "a.mkv"
    film.write_bytes(b"x")
    speech, _child = engine(tmp_path, rows=rows)
    assert speech.start(str(film), 0, 100, "ffmpeg") == ""
    for thread in threading.enumerate():
        if thread.name == "sc-speech-cues":
            thread.join(2)
    view = speech.view(str(film), 1.0)
    assert view["state"] != "finished" and reason in view["error"]


def test_the_hub_cache_stays_in_the_data_directory(tmp_path, monkeypatch):
    for name in ("HF_HOME", "HF_HUB_CACHE", "HF_XET_CACHE"):
        monkeypatch.setenv(name, "/elsewhere")
    subtitle_transcribe.keep_cache_beside(str(tmp_path / "speech-model-tiny"))
    for name in ("HF_HOME", "HF_HUB_CACHE", "HF_XET_CACHE"):
        assert subtitle_transcribe.os.environ[name].startswith(str(tmp_path / "speech-hub"))


def test_the_parent_removes_the_film_audio_of_a_killed_child(tmp_path):
    film = tmp_path / "a.mkv"
    film.write_bytes(b"x")
    speech, child = engine(tmp_path)
    child.stdout = iter(queue.Queue().get, None)  # still running
    seen = {}
    speech._popen = lambda _command, **kw: seen.update(kw["env"]) or child
    assert speech.start(str(film), 0, 100, "ffmpeg") == ""
    scratch = pathlib.Path(seen["TMPDIR"])
    (scratch / "chunk.wav").write_bytes(b"audio")
    speech.stop()
    assert child.killed and not scratch.exists()


def test_closing_kills_a_running_install_and_never_marks_it_ready(tmp_path, monkeypatch):
    logged, killed, running = [], threading.Event(), threading.Event()
    monkeypatch.setattr(subtitle_engine.error_log, "log", lambda message, **_kw: logged.append(message))

    class Installer:
        returncode = -9

        def __init__(self, _command, **_kw):
            running.set()

        def communicate(self, timeout):
            assert killed.wait(5)
            return b"", b""

        def kill(self):
            killed.set()

    monkeypatch.setattr(subtitle_engine.subprocess, "Popen", Installer)
    speech = subtitle_engine.SpeechEngine(present=lambda: True, folder=lambda: tmp_path / "model")
    worker = threading.Thread(target=speech._install)
    worker.start()
    assert running.wait(5)
    speech.close()
    worker.join(5)
    assert killed.is_set() and not (tmp_path / "model" / "ready").exists() and logged == []
    assert speech.install() is False


def test_the_film_audio_of_a_child_that_dies_by_itself_is_removed(tmp_path):
    film = tmp_path / "a.mkv"
    film.write_bytes(b"x")
    speech, child = engine(tmp_path)
    seen = {}
    speech._popen = lambda _command, **kw: seen.update(kw["env"]) or child
    assert speech.start(str(film), 0, 100, "ffmpeg") == ""
    for thread in threading.enumerate():
        if thread.name == "sc-speech-cues":
            thread.join(2)
    assert not pathlib.Path(seen["TMPDIR"]).exists() and not child.killed


def test_the_part_before_the_start_is_read_after_the_rest_once(monkeypatch, capsys):
    asked, positions = [], queue.Queue()

    def extract(_ffmpeg, _source, start, _target, seconds):
        asked.append((start, seconds))
        return start < 100.0

    monkeypatch.setattr(subtitle_transcribe, "extract", extract)
    monkeypatch.setattr(subtitle_transcribe, "load", lambda _path: [0.0] * 1600)
    model = SimpleNamespace(transcribe=lambda _a, **_kw: (
        [], SimpleNamespace(language="en", language_probability=1.0)))
    subtitle_transcribe.run(model, "film", 45.0, "ffmpeg", positions)
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    starts = [start for start, _ in asked]
    end = starts.index(0.0)
    assert starts[0] == 45.0 and starts[:end] == sorted(starts[:end])  # playback to the end first
    assert asked[end:] == [(0.0, 20.0), (20.0, 20.0), (40.0, 5.0)]  # then up to where it began
    assert rows.index({"ended": True}) < rows.index({"done": 20.0})
    assert rows[-1] == {"finished": True} and rows.count({"finished": True}) == 1


def test_skipped_parts_are_read_later_and_playback_is_preferred():
    unread = [[0.0, 50.0], [50.0, float("inf")]]
    subtitle_transcribe.cut(unread, 50.0, 60.0)
    assert subtitle_transcribe.pick(unread, 50.0, 300.0) == (300.0, float("inf"), False)
    subtitle_transcribe.cut(unread, 300.0, float("inf"))  # the end of the film
    assert unread == [[0.0, 50.0], [60.0, 300.0]]
    assert subtitle_transcribe.pick(unread, 50.0, 70.0) == (70.0, 300.0, False)
    assert subtitle_transcribe.pick(unread, 50.0, 310.0) == (0.0, 50.0, True)
    assert subtitle_transcribe.pick(unread, 50.0, 20.0) == (60.0, 300.0, False)


def test_an_older_install_is_offered_the_new_models_and_never_fetches_them_itself(tmp_path):
    ran = []
    speech, _child = engine(tmp_path, ran=ran)
    assert speech.ready() and speech.view(None, None)["upgrade"] is True and ran == []
    speech._spawn = lambda *_a: None
    assert speech.install() is True
    assert speech.view(None, None)["upgrade"] is False
    folder = tmp_path / "model"
    (folder / "base").mkdir()
    (folder / "base" / "ready").write_text("x")
    (folder / "voxceleb_resnet34_LM.onnx").write_bytes(b"x")
    speech._installing = False
    assert speech.view(None, None)["upgrade"] is False and speech.install() is False


@pytest.mark.parametrize("text, seconds, expected", [
    ("何千年も前にアリスタルコスという学者が、太陽形は太陽の周りを移動していると言いました。", 6.0,
     ["何千年も前にアリスタルコスという学者が、", "太陽形は太陽の周りを移動していると言いました。"]),
    ("最後結果是一分顯示,比分為21比20,結束了全黑隊連勝15場的局面。", 7.2, ["最後結果是一分顯示,比分為21比20,", "結束了全黑隊連勝15場的局面。"]),
    ("短い文です。", 3.0, ["短い文です。"]),
])
def test_writing_without_spaces_is_split_after_a_comma_and_never_in_a_number(text, seconds, expected):
    spoken = segment(0.0, seconds, text)
    rows = list(subtitle_transcribe.cues([spoken], 10.0, "ja"))
    assert [row["text"] for row in rows] == expected and "".join(expected) == text
    assert rows[0]["start"] == 10.0 and rows[-1]["end"] == pytest.approx(10.0 + seconds)
