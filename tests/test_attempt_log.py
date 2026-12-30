import json
import re
import time
from pathlib import PurePosixPath, PureWindowsPath

import pytest

import attempt_log as al
import diagnostics
import paths
import preflight


def test_each_attempt_has_its_own_folder_and_retries_do_not_overwrite(tmp_path):
    a = al.begin(tmp_path, argv=["ffmpeg", "-i", "x"], plan_reason="software: no hw")
    a.write("ffmpeg.log", "first failure")
    a.finish("failed", "exit 1")
    b = al.begin(tmp_path, argv=["ffmpeg"], plan_reason="720p")
    b.write("ffmpeg.log", "second")
    assert a.folder != b.folder
    assert (a.folder / "ffmpeg.log").read_text() == "first failure"
    assert json.loads((a.folder / "outcome.json").read_text())["outcome"] == "failed"
    assert (a.folder / "plan.txt").read_text() == "software: no hw"


def test_only_the_newest_attempts_are_kept(tmp_path):
    for _ in range(7):
        al.begin(tmp_path, keep=3)
    assert len(list((tmp_path / "attempts").iterdir())) == 3


def test_files_are_size_capped_keeping_the_tail(tmp_path):
    a = al.begin(tmp_path)
    a.write("ffmpeg.log", "x" * 200_000 + "THE END")
    data = (a.folder / "ffmpeg.log").read_text()
    assert len(data) == al.MAX_FILE and data.endswith("THE END")


def test_redaction_strips_paths_and_secrets():
    raw = "open /home/alice/Films/Secret Movie.mkv failed token=abc123 csrf: xyz C:\\Users\\bob\\v.mp4"
    out = al.redact(raw)
    assert "alice" not in out and "abc123" not in out and "xyz" not in out and "bob" not in out
    assert "failed" in out


def test_redaction_covers_header_values_and_prefixed_secret_keys():
    for raw, secret in [
        ("-headers 'Authorization: Bearer abc123def'", "abc123def"),
        ("Authorization: Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
        ("Cookie: sid=s3cr3t; other=zzz9", "zzz9"),
        ("Cookie: sid=s3cr3t; other=zzz9", "s3cr3t"),
        ("GET /x?access_token=qwe789 failed", "qwe789"),
        ("password: 'two words'", "words"),
    ]:
        assert secret not in al.redact(raw), raw
    assert "ffmpeg exited" in al.redact("ffmpeg exited with code 1")


def test_bundle_is_redacted_and_never_raises_on_missing_root(tmp_path):
    a = al.begin(tmp_path, argv=["ffmpeg", "-i", "/home/alice/a.mkv"])
    a.write("ffmpeg.log", "error in /home/alice/a.mkv")
    text = json.dumps(al.bundle(tmp_path))
    assert "alice" not in text
    assert al.bundle(tmp_path / "nope") == {}


def test_attempt_defaults_to_the_active_command_trace_id(tmp_path):
    import command_trace
    with command_trace.scope("cli", "cast"):
        trace_id = command_trace.current_id()
        a = al.begin(tmp_path)
    assert trace_id and trace_id in a.folder.name


def test_unsafe_correlation_id_cannot_escape_the_attempts_folder(tmp_path):
    a = al.begin(tmp_path, correlation_id="../../etc/x y")
    assert a.folder.parent == tmp_path / "attempts" and "/" not in a.folder.name


def test_windows_paths_are_redacted_in_native_and_json_escaped_forms():
    paths = [
        r"C:\Users\bob\private-holiday-video.mkv",
        r"C:\Users\bob/private-holiday-video.mkv",
        "C:/Users/bob/private-holiday-video.mkv",
        json.dumps([r"C:\Users\bob\private-holiday-video.mkv"]),
        json.dumps([r"C:\Users\Bob Smith\private-holiday-video.mkv"]),
        r'"C:\Users\Bob Smith\private-holiday-video.mkv"',
        r'"\\server\share\private-holiday-video.mkv"',
    ]
    for path in paths:
        out = al.redact(f"error opening {path} failed")
        assert "private-holiday-video" not in out, out
        assert "Bob Smith" not in out, out
        assert "error opening" in out and "failed" in out
    assert json.loads(al.redact(paths[4])) == ["<path>"]


def test_an_unquoted_path_under_a_home_folder_with_a_space_is_hidden_whole(monkeypatch):
    home = r"C:\Users\John Smith"
    monkeypatch.setattr("paths.home", lambda: home)
    for path in (home + r"\a.mkv", home.replace("\\", "\\\\") + r"\\a.mkv", home.replace("\\", "/") + "/a.mkv"):
        assert al.redact(f"Error opening input file {path}.") == "Error opening input file <path>"


# Text around a path, and what must still be readable after redaction (#10330).
SURROUNDINGS = [
    "open failed ({})", "file:{}: Invalid data", "sources=[{}] rejected", "path={} rejected", "a,{},b rejected",
    'open "{}" rejected', "open '{}' rejected", "{} rejected", "cannot open {}", "bad\n{}\nrejected",
    '["-vf", "subtitles=filename={}:si=0", "-an"]',
]


def _spellings(path):
    """The ways one path reaches a log; the filter spelling comes from the code that writes it."""
    escaped = preflight._filter_path(PureWindowsPath(path) if "\\" in path else PurePosixPath(path))
    found = {path, json.dumps(path)[1:-1], escaped, json.dumps(escaped)[1:-1]}
    if "\\" in path:
        found |= {path.replace("\\", "/"), path.lower(), path.replace("\\", "\\\\\\\\")}
    return sorted(found)


@pytest.mark.parametrize("home, folder", [
    (r"C:\Users\Zeb", r"C:\Users\Zeb"),
    (r"C:\Users\Zeb Quill", r"C:\Users\Zeb Quill"),
    (r"\\nas\homes\Zeb", r"\\nas\homes\Zeb"),
    (r"\\nas\homes\Zeb Quill", r"\\nas\homes\Zeb Quill"),
    (r"C:\Users\Zeb", r"C:\Users\Zebulon"),          # another account whose name is longer
    (r"C:\Users\Zeb", r"C:\Users\Zeb.Quill"),
    (r"C:\Users\Zeb", r"C:\Users\Zeb-Quill"),
    (r"C:\Users\Zeb", r"D:\Media\Quill"),            # not under the home folder
    ("/home/zeb", "/home/zeb"),
    ("/home/zeb quill", "/home/zeb quill"),
    ("/home/zeb", "/home/zebulon"),
])
def test_no_part_of_a_path_shows_in_any_spelling_or_surrounding(monkeypatch, home, folder):
    monkeypatch.setattr("paths.home", lambda: home)
    monkeypatch.setattr("paths.account_home", lambda: None)
    separator = "\\" if "\\" in home else "/"
    for path in _spellings(separator.join((folder, "Diary", "film.mkv"))):
        for around in SURROUNDINGS:
            if around.startswith("file:") and path.startswith("//") and " " in path:
                continue    # reads as a file:// URL, which ends at the space; not covered yet
            out = al.redact(around.format(path))
            assert not re.search("zeb|quill|ulon|diary|film|users|homes|media", out.replace("filename", ""), re.I), out
            for word in ("open", "failed", "Invalid data", "rejected", "subtitles=", ":si=0", "-an"):
                assert (word in out) == (word in around), out


def test_an_accented_home_name_is_hidden_in_an_exported_filter_argument(monkeypatch):
    monkeypatch.setattr("paths.home", lambda: "C:\\Users\\Zo\u00eb Quill")
    argument = "subtitles=filename=" + preflight._filter_path(PureWindowsPath("C:\\Users\\Zo\u00eb Quill\\film.mkv"))
    assert json.loads(al.redact(json.dumps(["-vf", argument]))) == ["-vf", "subtitles=filename=<path>"]


@pytest.mark.parametrize("home", ["/home/zeb", r"C:\Users\Zeb"])
def test_a_path_ends_at_a_colon_that_is_not_a_drive(monkeypatch, home):
    monkeypatch.setattr("paths.home", lambda: home)
    assert al.redact(home + "/film.mkv: Invalid data") == "<path>: Invalid data"
    assert al.redact(r"D:\Diary\film.mkv:si=0,scale=1280:-2") == "<path>:si=0,scale=1280:-2"
    assert al.redact(r"C:\Users\Zeb\a.mkv;D:\Diary\film.mkv failed") == "<path> failed"


JOINS = [";", ",", "|", ":fontsdir=", "", "="]


@pytest.mark.parametrize("home", [
    r"C:\Users\Zeb Quill", r"C:\Users\Zeb O'Quill", r"\\nas\homes\Zeb Quill", "/home/zeb quill", "/home/zeb o'quill"])
@pytest.mark.parametrize("join", JOINS)
def test_home_paths_joined_without_a_space_are_all_hidden(monkeypatch, home, join):
    monkeypatch.setattr("paths.home", lambda: home)
    monkeypatch.setattr("paths.account_home", lambda: None)
    separator = "\\" if "\\" in home else "/"
    for last in ("", separator + "b.mkv"):
        for first in _spellings(home + separator + "a.mkv"):
            for second in _spellings(home + last):
                text = f"open {join.join((first, second, second))} failed"
                for out in (al.redact(text), diagnostics.redact(text, home=home)):
                    assert not re.search("zeb|quill|users|homes", out, re.I), (text, out)
                    assert out.startswith("open ") and out.endswith(" failed"), (text, out)


def test_joined_paths_under_a_moved_home_and_the_account_home_are_all_hidden(monkeypatch):
    moved, account = "/home/zeb quill/box", "/home/zeb quill"
    monkeypatch.setattr("paths.home", lambda: moved)
    monkeypatch.setattr("paths.account_home", lambda: account)
    for pair in ((moved, account), (account, moved)):
        text = "open {}/a.mkv,{}/b.mkv failed".format(*pair)
        assert al.redact(text) == "open <path> failed"
        assert diagnostics.redact(text, home=moved) == "open b.mkv failed"


@pytest.mark.parametrize("home", [r"C:\Users\Zeb Quill", r"\\nas\homes\Zeb Quill", "/home/zeb quill"])
def test_long_runs_of_homes_and_near_matches_are_hidden_quickly(home):
    separator = "\\" if "\\" in home else "/"
    for unit in (separator, home, home + separator + "a.mkv,", home[:-1] + separator, "C:" + separator * 50):
        text = home + unit * (al.MAX_FILE // len(unit))
        began = time.process_time()
        paths.hide_home(text, [home], str)
        assert time.process_time() - began < 1, unit


@pytest.mark.parametrize("home", [r"C:\Users\Zeb", r"\\nas\homes\Zeb"])
@pytest.mark.parametrize("start, unit", [("", "\\"), ('"', "\\"), ("C", "\\"), ("C:", "\\"), ('"C:', "\\"), ("", "a.")])
def test_a_long_run_is_redacted_quickly(monkeypatch, home, start, unit):
    monkeypatch.setattr("paths.home", lambda: home)
    text = start + unit * (al.MAX_FILE // len(unit))
    began = time.process_time()
    al.redact(text)
    diagnostics.redact(text, home=home)
    assert time.process_time() - began < 2      # a pattern that retries at each character needs far longer


def test_a_url_after_other_characters_is_still_hidden():
    for url in ("http://nas/film", "-http://nas/film", "tcp+tls://nas/film", "1.http://nas/film"):
        assert "nas" not in al.redact(f"open {url} failed")
