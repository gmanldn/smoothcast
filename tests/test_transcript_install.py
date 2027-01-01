"""Installing the speech engine: how far it is, ending it, and why it cannot start (#8530)."""
from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path

import pytest

import speech_install
import speech_models
import subtitle_engine
import subtitle_transcribe
from test_ring1_transcript_tv import settle

MB = 10**6


@pytest.fixture
def engine(tmp_path):
    """An engine whose install steps are small real processes, ended by the ``gate`` file."""
    folder, gate = tmp_path / "model", tmp_path / "gate"
    built = subtitle_engine.SpeechEngine(present=lambda: built.has_package, can_install=lambda: True, folder=lambda: folder,
                                         free_bytes=lambda: 10**10)
    built.has_package, built.model, built.gate, built.steps = False, folder, gate, []
    tracked = built._run

    def run(command, **kwargs):
        built.steps.append("pip" if "pip" in command else command[2])
        wait = ("import pathlib,sys,time\n"
                "while not pathlib.Path(sys.argv[1]).exists(): time.sleep(0.01)\n")
        tracked([sys.executable, "-c", wait, str(gate)], **kwargs)
        built.has_package = True

    built._run = run
    yield built
    gate.touch()
    built.close()


def test_a_running_install_says_what_it_is_at_and_how_much_is_here(engine):
    assert engine.install() is True
    settle(lambda: engine.steps == ["pip"])
    assert engine.view(None, None)["install"]["step"] == "program"
    engine.gate.touch()
    settle(lambda: "--download" in engine.steps)
    assert speech_install._bytes_in(engine.model.parent / "nowhere") == 0
    settle(engine.ready)
    settle(lambda: engine.view(None, None)["install"] is None)
    assert engine.steps == ["pip", "--download", "--check"]


def test_the_models_are_counted_while_they_arrive(engine, tmp_path):
    engine.has_package = True
    part = engine.model / "base" / ".cache" / "part"
    part.parent.mkdir(parents=True)
    with part.open("wb") as file:
        file.truncate(40 * MB)
    engine.install()
    for _ in range(300):  # the count is taken once a second
        if engine.view(None, None)["install"]["done"]:
            break
        threading.Event().wait(0.01)
    assert engine.view(None, None)["install"] == {
        "step": "models", "done": 40, "total": round(speech_models.models_bytes() / MB)}


def test_ending_an_install_is_no_failure_and_it_can_be_started_again(engine):
    engine.install()
    settle(lambda: engine._installer is not None)
    engine.cancel_install()
    settle(lambda: engine.available() == "missing")
    assert engine.view(None, None)["error"] == "" and not engine.ready()
    engine.gate.touch()
    assert engine.install() is True
    settle(engine.ready)


def test_ending_an_install_does_not_wait_for_what_the_step_itself_started(engine):
    leaves_a_child = ("import subprocess,sys,time\n"
                      "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(8)'])\n"
                      "print('up', flush=True)\ntime.sleep(60)\n")
    tracked = subtitle_engine.SpeechEngine._run_tracked
    engine._run = lambda _command, **kwargs: tracked(engine, [sys.executable, "-c", leaves_a_child], **kwargs)
    engine.install()
    settle(lambda: engine._installer is not None)
    threading.Event().wait(0.5)  # the step has its own child by now
    engine.cancel_install()
    for _ in range(400):
        if engine.available() == "missing":
            break
        threading.Event().wait(0.01)
    assert engine.available() == "missing"


def test_two_features_never_install_the_package_at_the_same_time(engine):
    with subtitle_engine.PACKAGES:  # songs are being set up
        engine.install()
        settle(lambda: engine.view(None, None)["install"] is not None)
        assert engine.steps == []
        engine.has_package = True  # which brought the same package
    engine.gate.touch()
    settle(engine.ready)
    assert "pip" not in engine.steps


def test_an_install_that_waits_for_the_other_one_can_be_ended(engine):
    with subtitle_engine.PACKAGES:
        engine.install()
        engine.cancel_install()
        for _ in range(300):
            if engine.available() == "missing":
                break
            threading.Event().wait(0.01)
        assert engine.available() == "missing"
    assert engine.steps == []


def test_a_program_that_cannot_be_loaded_is_installed_again_on_the_next_press(engine):
    engine.gate.touch()
    engine.has_package = True
    engine.model.mkdir()
    (engine.model / "ready").write_text("tiny")  # an older install that worked
    whole, commands, broken = engine._run, [], [True]

    def run(command, **kwargs):
        commands.append(command)
        if "pip" in command:
            broken[0] = False
        elif broken[0]:
            raise subprocess.CalledProcessError(1, command, b"", b"ImportError: libctranslate2 is missing")
        whole(command, **kwargs)

    engine._run = run
    assert engine.install() is True
    settle(lambda: engine.view(None, None)["error"])
    assert not engine.ready() and engine.available() == "missing"
    assert not any("pip" in command for command in commands)
    assert engine.install() is True
    settle(engine.ready)
    assert [("--force-reinstall" in command) for command in commands if "pip" in command] == [True]


def test_models_that_do_not_arrive_do_not_condemn_the_program(engine):
    engine.gate.touch()
    engine.has_package = True
    whole = engine._run

    def run(command, **kwargs):
        if "--download" in command:
            raise subprocess.CalledProcessError(1, command, b"", b"offline")
        whole(command, **kwargs)

    engine._run = run
    engine.install()
    settle(lambda: engine.view(None, None)["error"])
    assert not (engine.model / "repair").exists() and engine._program()


@pytest.mark.parametrize(("files", "present"), [
    ((), False), (("faster_whisper/__init__.py",), False),
    (("faster_whisper/__init__.py", "faster_whisper-1.2.0.dist-info/METADATA"), False),
    (("faster_whisper/__init__.py", "faster_whisper-1.2.0.dist-info/METADATA", "faster_whisper-1.2.0.dist-info/RECORD"), True)])
def test_a_half_written_package_does_not_count_as_installed(tmp_path, files, present, record="faster_whisper/__init__.py,,\n"):
    for name in files:
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("Metadata-Version: 2.1\nName: faster-whisper\nVersion: 1.2.0\n" if "METADATA" in name else record if "RECORD" in name else "")
    source = f"import sys; sys.path[:0] = [{str(tmp_path)!r}, {str(Path(speech_install.__file__).parent)!r}]\n"
    done = subprocess.run([sys.executable, "-c", source + "import speech_install; print(speech_install._package_present())"],
                          capture_output=True, text=True, timeout=60, check=True)
    assert done.stdout.strip() == str(present)


def test_a_package_whose_record_was_begun_and_not_written_does_not_count_either(tmp_path):
    whole = ("faster_whisper/__init__.py", "faster_whisper-1.2.0.dist-info/METADATA", "faster_whisper-1.2.0.dist-info/RECORD")
    test_a_half_written_package_does_not_count_as_installed(tmp_path, whole, False, record="")
    assert (tmp_path / whole[2]).is_file()


def test_a_full_disk_is_said_before_anything_is_fetched(engine, monkeypatch):
    monkeypatch.setattr(engine, "_free_disk", lambda: 600 * MB)
    assert engine.install() is False and engine.steps == []
    assert "not enough free disk space" in engine.view(None, None)["error"]
    engine.has_package = True  # only the models are missing
    monkeypatch.setattr(engine, "_free_disk", lambda: 900 * MB)
    assert engine.install() is True


def test_a_step_that_never_ends_is_stopped(engine):
    with pytest.raises(subprocess.TimeoutExpired):
        subtitle_engine.SpeechEngine._run_tracked(engine, [sys.executable, "-c", "import time; time.sleep(60)"],
                                                  check=True, capture_output=True, timeout=0)
    assert engine._installer is None


def test_a_new_install_clears_the_half_files_of_an_ended_one(engine):
    engine.has_package = True
    whole, half = engine.model / "model.bin", engine.model / "base" / ".cache" / "x.incomplete"
    half.parent.mkdir(parents=True)
    whole.write_bytes(b"whole")
    half.write_bytes(b"half")
    engine.gate.touch()
    engine.install()
    settle(engine.ready)
    assert whole.exists() and not half.exists()


def test_the_downloader_writes_as_it_goes(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_HUB_DISABLE_XET", "0")
    for name in ("HF_HOME", "HF_HUB_CACHE", "HF_XET_CACHE"):
        monkeypatch.setenv(name, "")
    subtitle_transcribe.keep_cache_beside(str(tmp_path / "model"))
    assert subtitle_transcribe.os.environ["HF_HUB_DISABLE_XET"] == "1"
