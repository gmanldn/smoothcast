"""Chinese in one script per transcript, and OpenCC's licence in every package (#8530)."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tomllib
from types import SimpleNamespace

import pytest

import chinese_script
import portal_transcript_view
import transcript_track
import transcript_words
from chinese_script import SIMPLIFIED, TRADITIONAL
from test_ring1_transcript_tv import settle
from test_transcript_queue import desk, end, state  # noqa: F401 - a fixture

ROOT = Path(__file__).resolve().parents[1]
LICENCE = ROOT / "src" / "smoothcast_assets" / "OpenCC-LICENSE.txt"


def written(text, wanted):
    cue = {"text": text, "word_timing": [{"text": char} for char in text]}
    chinese_script.unify(cue, wanted)
    assert "".join(word["text"] for word in cue["word_timing"]) == cue["text"]
    return cue["text"]


@pytest.mark.parametrize("text, which", [
    ("是由天皇為他自己舉辦的", TRADITIONAL), ("是由天皇为他自己举办的", SIMPLIFIED), ("皇后在台上", ""), ("你好", ""), ("OK, 2010", "")])
def test_a_line_says_its_script_only_when_it_shows_one(text, which):
    assert chinese_script.script(text) == which


def test_a_line_is_written_the_wanted_way_with_its_words():
    assert written("這是馬跳利第四年來第五次入選", SIMPLIFIED) == "这是马跳利第四年来第五次入选"
    assert written("这是马跳利第四年来第五次入选", TRADITIONAL) == "這是馬跳利第四年來第五次入選"
    assert written("这是馬跳利", SIMPLIFIED) == "这是马跳利"  # both in one line
    assert written("皇后為他", TRADITIONAL) == "皇后為他"  # not 後: right as it is
    assert written("皇后在台上", TRADITIONAL) == "皇后在台上"  # nothing says it is simplified
    assert written("这个皇后為谁", TRADITIONAL) == "這個皇后為誰"  # partly traditional already: 后 may be meant
    assert written("你好 OK", TRADITIONAL) == "你好 OK"


def zh(child, at, text):
    child.say(cue={"start": at, "end": at + 2, "text": text, "language": "zh",
                   "word_timing": [{"text": text, "start": at, "end": at + 2, "confidence": 0.9}]}, done=at + 2)


def read(desk, film, lines, **how):  # noqa: F811
    before = len(desk.children)
    assert desk.reader.start(film, **how) == ""
    settle(lambda: len(desk.children) > before)
    for at, text in lines:
        zh(desk.children[-1], at, text)
    end(desk.children[-1])
    settle(lambda: state(desk, film) == "finished")
    return [cue["text"] for cue in desk.reader.view(film)["cues"]]


def test_the_first_line_that_shows_a_script_decides_and_it_stays_so(desk):  # noqa: F811
    a, b, _c = desk.films
    assert read(desk, a, [(1, "你好"), (3, "為他"), (5, "为他"), (7, "举办"), (9, "举办")]) == ["你好", "為他", "為他", "舉辦", "舉辦"]
    assert read(desk, b, [(1, "为他"), (3, "舉辦")], sound=1) == ["为他", "举办"]


@pytest.mark.parametrize("asked, lines", [("zh-Hans", ["为他", "为他"]), ("zh-Hant", ["為他", "為他"]), ("zh", ["為他", "為他"])])
def test_a_choice_goes_before_the_first_line_and_plain_chinese_still_works(desk, asked, lines):  # noqa: F811
    film = desk.films[0]
    assert read(desk, film, [(1, "為他"), (3, "为他")], asked=asked) == lines
    command = desk.children[0].command
    assert command[9] == "zh"  # the model knows only Chinese
    assert desk.reader.view(film)["asked"] == asked
    assert transcript_words.language({"language": asked}) == asked


def test_after_a_restart_it_goes_on_in_the_script_it_had():
    def text():
        return transcript_track.Text("film", 0, SimpleNamespace(cues=[], fixes=[]), 1)
    earlier, later = text(), text()
    earlier.session.cues.append(SimpleNamespace(text="為他", start=1.0, speaker=None))
    later.go_on(earlier, 20.0)
    cue = {"text": "举办", "language": "zh"}
    later.one_script(cue)
    assert cue["text"] == "舉辦"


def test_a_right_chinese_choice_is_not_doubted_for_its_short_lines(desk):  # noqa: F811
    """A right recording had 2.9 characters for each second of speech; 1.3 came of French read as Chinese."""
    def doubt(text):
        made = transcript_track.Text("film", 0, SimpleNamespace(cues=[SimpleNamespace(text=text)], fixes=[]), 1, asked="zh")
        made.heard, made.finished = 100.0, True
        return made.doubt
    assert doubt("為" * 290) is False and doubt("a" * 290) is True and doubt("為" * 130) is True


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_the_page_offers_both_scripts_and_still_shows_a_saved_plain_choice():
    from test_transcript_people import _PEOPLE
    steps = r"""
  const offered=()=>get("transcriptLanguage").kids.map(o=>[o.value,o.kids?.join("")||o.textContent]).filter(([v])=>v.startsWith("zh"));
  await scTranscript("film-1","A film");const out={offered:offered()};
  Object.assign(about,{asked:"zh-Hant",language:"zh"});await scTranscript("film-1","A film");out.chosen=get("transcriptLanguage").value;
  about.asked="zh";await scTranscript("film-1","A film");await scTranscript("film-1","A film");out.plain=[get("transcriptLanguage").value,offered().length];
  console.log(JSON.stringify(out));
})();
"""
    first, _rest = _PEOPLE.split("  const out={", 1)
    done = subprocess.run(["node", "-e", f"const SCRIPT={json.dumps(portal_transcript_view._SCRIPT)};\n{first}{steps}"],
                          capture_output=True, text=True, timeout=30, check=False)
    assert done.returncode == 0, done.stderr[-2000:]
    out = json.loads(done.stdout)
    assert out == {"offered": [["zh-Hans", "Chinese, simplified"], ["zh-Hant", "Chinese, traditional"]], "chosen": "zh-Hant", "plain": ["zh", 3]}


def test_every_package_carries_the_licence_of_the_tables(tmp_path):
    text = LICENCE.read_text(encoding="utf-8")
    assert "BYVoid/OpenCC" in text and "Version 2.0, January 2004" in text and "9. Accepting Warranty" in text
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert LICENCE.name in project["tool"]["setuptools"]["package-data"]["smoothcast_assets"]  # container, Flatpak, pip
    spec = importlib.util.spec_from_file_location("verify_frozen_artifact", ROOT / "scripts" / "ci" / "verify_frozen_artifact.py")
    verifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verifier)
    program = tmp_path / "SmoothCast" / "SmoothCastCLI"
    with pytest.raises(RuntimeError, match=LICENCE.name):
        verifier.check_third_party_legal(program)
    legal = program.parent / "_internal" / "legal"
    legal.mkdir(parents=True)
    (legal / LICENCE.name).write_bytes(LICENCE.read_bytes().replace(b"\n", b"\r\n"))
    verifier.check_third_party_legal(program)
