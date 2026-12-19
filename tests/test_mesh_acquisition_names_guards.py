"""Guards for untrusted acquisition-name sanitising (src/mesh_acquisition_names.py)."""
from __future__ import annotations

import pytest

import mesh_acquisition_names as man
from mesh_acquisition_names import display_name


def test_limits_and_extension_set_are_pinned():
    assert man.MAX_NAME_CHARS == 100
    assert man.MAX_NAME_BYTES == 200
    assert man.MEDIA_EXTENSIONS == frozenset({
        ".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi", ".ts",
        ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wav"})


@pytest.mark.parametrize("value", [None, 5, b"name", ["a"], 1.5])
def test_non_strings_give_none(value):
    assert display_name(value) is None


def test_ordinary_name_is_kept_and_nfc_normalised():
    assert display_name("My Movie") == "My Movie"
    assert display_name("e\u0301") == "\u00e9"


@pytest.mark.parametrize("raw,out", [
    ("a/b", "a_b"), ("a\\b", "a_b"), ("a<b>c", "a_b_c"), ('a"b', "a_b"),
    ("a:b|c?d*e", "a_b_c_d_e"), ("a//\\\\b", "a_b"),
])
def test_path_and_windows_forbidden_characters_collapse_to_one_underscore(raw, out):
    assert display_name(raw) == out


def test_traversal_attempts_never_contain_a_separator():
    out = display_name("../../etc/passwd")
    assert out is not None and "/" not in out and "\\" not in out
    assert out == "_.._etc_passwd"


def test_control_format_and_bidi_characters_are_removed():
    assert display_name("a\x00b\x07c") == "abc"
    assert display_name("a\u202eb\u200bc") == "abc"
    assert display_name("a\x7fb") == "ab"


def test_whitespace_is_normalised_to_single_spaces_and_trimmed():
    assert display_name("  a \t\n b   c  ") == "a b c"
    assert display_name("a\u00a0b") == "a b"


def test_leading_and_trailing_dots_and_spaces_are_stripped():
    assert display_name("..name..") == "name"
    assert display_name(" . name . ") == "name"
    assert display_name("a.b") == "a.b"


@pytest.mark.parametrize("raw", ["", "   ", ".", "..", "...", "\x00\x01", "///", "\u202e"])
def test_nothing_usable_gives_none_except_all_separators_become_underscore(raw):
    out = display_name(raw)
    assert out is None or out == "_"
    if raw == "///":
        assert out == "_"
    else:
        assert out is None


@pytest.mark.parametrize("raw", ["con", "CON", "Nul", "prn", "aux", "com1", "COM9", "lpt1",
                                 "LPT9", "con.txt", "aux.tar.gz", " con ", "con .mkv"])
def test_windows_device_names_are_refused(raw):
    assert display_name(raw) is None


@pytest.mark.parametrize("raw", ["com0", "com10", "lpt0", "console", "xcon", "con_x", "a.con"])
def test_near_device_names_are_allowed(raw):
    assert display_name(raw) == raw


def test_char_limit_is_exactly_one_hundred():
    assert display_name("a" * 100) == "a" * 100
    assert display_name("a" * 101) == "a" * 100
    assert display_name("a" * 5000) == "a" * 100


def test_trailing_space_exposed_by_truncation_is_stripped():
    assert display_name("a" * 99 + " b") == "a" * 99


def test_byte_limit_applies_to_multibyte_names():
    out = display_name("\u00e9" * 100)
    assert out == "\u00e9" * 100 and len(out.encode()) == 200
    out = display_name("\u20ac" * 100)
    assert len(out) == 66 and len(out.encode()) == 198
    assert out == "\u20ac" * 66


def test_byte_trim_never_leaves_a_dangling_dot_or_space():
    out = display_name("\u20ac" * 65 + "a. " + "\u20ac" * 5)
    assert out is not None
    assert len(out.encode()) <= 200
    assert not out.endswith((" ", "."))


def test_only_the_leading_slice_is_scanned_so_late_junk_cannot_inflate_the_result():
    junk = "\x00" * 450 + "visible"
    assert display_name(junk) is None


def test_other_punctuation_is_left_alone():
    assert display_name("a=b+c;d,e!f'g(h)#&@") == "a=b+c;d,e!f'g(h)#&@"


def test_numbered_lpt_and_com_devices_stop_at_nine():
    assert display_name("lpt10") == "lpt10"
    assert display_name("lpt9") is None


def test_byte_trim_removes_one_character_at_a_time():
    out = display_name("a" + "\u20ac" * 99)
    assert out == "a" + "\u20ac" * 66
    assert len(out.encode()) == 199


def test_tab_and_newline_become_spaces_not_deleted():
    assert display_name("a\tb") == "a b"
    assert display_name("a\nb") == "a b"
