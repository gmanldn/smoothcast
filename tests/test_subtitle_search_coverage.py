"""Edge-path coverage for subtitle_search: budgets, OS errors, ranking ties (SC-042 / #51)."""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import subtitle_search as ss


def touch(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / name
    p.write_bytes(b"x")
    return p


@pytest.mark.parametrize("path,stem,lang", [
    ("Film.srt", "film", ""),                       # exact stem, no language
    ("Other.en.srt", "film", ""),                   # different film
    ("Film.en.srt", "film", "en"),
    ("FILM.PT-BR.srt", "Film", "pt-br"),            # both sides are casefolded
    ("Film.pt-br.srt", "film", "pt-br"),
    ("Film.forced.fra.srt", "film", "fra"),         # first non-language token skipped
    ("Film.2017.srt", "film", ""),
    ("It.2017.en.srt", "it", "en"),
    ("It.en.srt", "", "it"),                        # without media stem the title token is read
    ("a.b.srt", "", ""),
    (Path("/x/Film.de.vtt"), "film", "de"),
])
def test_language_of(path, stem, lang):
    assert ss.language_of(path, stem) == lang


@pytest.mark.parametrize("value", [None, "/abs", 5, {"a": 1}])
def test_clean_folders_non_sequence_is_empty(value):
    assert ss.clean_folders(value) == []


def test_clean_folders_filters_dedupes_and_accepts_pathlike(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    rows = [str(tmp_path / "a"), str(tmp_path / "a") + "/", str(tmp_path / "x" / ".." / "a"), tmp_path / "b",
            "  ", "", "relative/dir", 7, None, "/" + "p" * ss.MAX_PATH, "~/c"]
    assert [Path(folder) for folder in ss.clean_folders(rows)] == [
        tmp_path / "a", tmp_path / "b", tmp_path / "c",
    ]
    assert ss.clean_folders(tuple([str(tmp_path)])) == [str(tmp_path)]


def test_scan_missing_folder_and_file_as_folder_yield_nothing(tmp_path):
    f = touch(tmp_path, "Film.srt")
    assert list(ss._scan(str(tmp_path / "gone"), "film")) == []
    assert list(ss._scan(str(f), "film")) == []         # scandir on a file raises NotADirectoryError


def test_scan_entry_budget_stops_early(tmp_path, monkeypatch):
    monkeypatch.setattr(ss, "MAX_ENTRIES", 3)
    for lang in ("en", "fr", "de", "es", "it", "pt"):
        touch(tmp_path, f"Film.{lang}.srt")             # every entry matches, so yields == entries inspected
    assert len(list(ss._scan(str(tmp_path), "film"))) == 3


def test_scan_skips_hidden_dirs_unsupported_ext_and_non_files(tmp_path, monkeypatch):
    touch(tmp_path / ".hidden", "Film.srt")
    touch(tmp_path, "Film.txt")
    touch(tmp_path, "Film.mkv")
    ok = touch(tmp_path / "sub", "FILM.EN.SRT")
    if hasattr(os, "mkfifo"):
        os.mkfifo(tmp_path / "Film.vtt")  # actual nonregular file on POSIX
    else:
        # Windows has no mkfifo; retain the nonregular-entry exclusion check
        # at the scandir seam without requiring privileged symlink creation.
        real_scan = os.scandir

        class Nonregular:
            name = "Film.vtt"
            path = str(tmp_path / name)

            def is_symlink(self):
                return False

            def is_dir(self, *, follow_symlinks):
                assert not follow_symlinks
                return False

            def is_file(self, *, follow_symlinks):
                assert not follow_symlinks
                return False

        class Scan:
            """Like os.scandir: the context manager is itself the iterator."""

            def __init__(self, entries):
                self.entries = entries
                self.items = iter([Nonregular(), *entries])

            def __iter__(self):
                return self

            def __next__(self):
                return next(self.items)

            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                self.close()

            def close(self):
                self.entries.close()

        def scan(directory):
            entries = real_scan(directory)
            return Scan(entries) if Path(directory) == tmp_path else entries

        monkeypatch.setattr(ss.os, "scandir", scan)
    assert list(ss._scan(str(tmp_path), "film")) == [ok]


@pytest.mark.parametrize("failed_method", ["is_symlink", "is_dir", "is_file"])
def test_scan_survives_entry_oserror(tmp_path, monkeypatch, failed_method):
    ok = touch(tmp_path, "Film.en.srt")

    class Bad:
        name, path = "Film.srt", str(tmp_path / "Film.srt")

        def _check(self, method):
            if method == failed_method:
                raise OSError("vanished")
            return False

        def is_symlink(self):
            return self._check("is_symlink")

        def is_dir(self, *, follow_symlinks):
            assert follow_symlinks is False
            return self._check("is_dir")

        def is_file(self, *, follow_symlinks):
            assert follow_symlinks is False
            return self._check("is_file")

    class Scan:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def __iter__(self):
            return iter([Bad(), *good_entries])

    # Capture a genuine directory entry for the next file. A disappearing
    # entry must not suppress other legitimate subtitles in the same folder.
    with os.scandir(tmp_path) as entries:
        good_entries = list(entries)
    with monkeypatch.context() as patch:
        patch.setattr(ss.os, "scandir", lambda d: Scan())
        result = list(ss._scan(str(tmp_path), "film"))
    assert result == [ok]


def test_rank_orders_language_exact_stem_cast_format_srt_then_name(tmp_path):
    names = ["Film.ass", "Film.en.ass", "Film.vtt", "Film.srt", "Film.fr.srt", "Film.en.vtt", "Film.en.srt", "Film.ttml"]
    paths = [touch(tmp_path, n) for n in names]
    got = [p.name for p in sorted(paths, key=lambda p: ss._rank(p, "film", {"en"}))]
    assert got == ["Film.en.srt", "Film.en.vtt", "Film.en.ass", "Film.srt", "Film.ttml", "Film.vtt", "Film.ass", "Film.fr.srt"]


def test_candidates_dedupes_symlink_aliases_caps_and_ignores_bad_preferences(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    for i in range(ss.MAX_CANDIDATES + 4):
        touch(a, f"Film.l{i:02d}.srt")
    touch(b, "Film.en.srt")
    found = ss.candidates(tmp_path / "Film.mkv", [str(a), str(b), str(a)], preferred=["EN", "", None, 3])
    assert len(found) == ss.MAX_CANDIDATES
    assert found[0].name == "Film.en.srt"               # EN preference is casefolded; junk entries ignored
    assert len({str(p) for p in found}) == len(found)


def test_candidates_stops_scanning_folders_once_enough_found(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    for i in range(ss.MAX_CANDIDATES * 2):
        touch(first, f"Film.xx{i:02d}.srt")
    touch(second, "Film.zz.srt")
    names = {p.name for p in ss.candidates("Film.mkv", [str(first), str(second)])}
    assert "Film.zz.srt" not in names


def test_candidates_resolve_error_falls_back_to_plain_path(tmp_path, monkeypatch):
    p = touch(tmp_path, "Film.srt")
    real = Path.resolve

    def boom(self, *a, **k):
        if self == p:
            raise OSError("loop")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "resolve", boom)
    assert ss.candidates("Film.mkv", [str(tmp_path)]) == [p]


def test_find_subtitle_none_when_nothing_matches_or_bad_folders(tmp_path):
    touch(tmp_path, "Filmography.srt")
    assert ss.find_subtitle("Film.mkv", [str(tmp_path)]) is None
    assert ss.find_subtitle("Film.mkv", "not-a-list") is None
    assert ss.find_subtitle("Film.mkv", [str(tmp_path / "missing")]) is None
    touch(tmp_path, "Film.en.vtt")
    assert ss.find_subtitle("Film.mkv", [str(tmp_path)]).name == "Film.en.vtt"
