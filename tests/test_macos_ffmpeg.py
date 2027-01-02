"""The macOS app brings its own FFmpeg, built from pinned sources (#10800)."""
from __future__ import annotations

import hashlib
import importlib.util
import io
from pathlib import Path
import re
import subprocess
import sys

import pytest
import yaml

import frozen_runtime
import media_tools

ROOT = Path(__file__).resolve().parents[1]
RECIPE = ROOT / "scripts" / "packaging" / "build_macos_ffmpeg.py"


@pytest.fixture
def recipe():
    spec = importlib.util.spec_from_file_location("build_macos_ffmpeg", RECIPE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def mac_app(monkeypatch, tmp_path):
    """An installed app on a Mac whose PATH has another FFmpeg."""
    folder = tmp_path / "Applications ünï" / "SmoothCast.app" / "Contents" / "MacOS"
    folder.mkdir(parents=True)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(folder / "SmoothCast"))
    monkeypatch.setattr(media_tools.shutil, "which", lambda name: f"/opt/homebrew/bin/{name}")
    return folder


def _ship(folder, *names):
    for name in names:
        (folder / name).write_bytes(b"\xcf\xfa\xed\xfe")
        (folder / name).chmod(0o755)


def test_the_app_runs_only_its_own_ffmpeg(mac_app):
    _ship(mac_app, "ffmpeg", "ffprobe")
    for name in ("ffmpeg", "ffprobe"):
        own = str((mac_app / name).resolve())
        assert media_tools.resolve_media_tool(name) == media_tools.find_media_tool(name) == own


def test_a_missing_copy_is_named_and_homebrews_is_not_used_instead(mac_app):
    with pytest.raises(media_tools.MediaToolMissing, match="Reinstall SmoothCast"):
        media_tools.resolve_media_tool("ffmpeg")
    assert media_tools.find_media_tool("ffprobe") is None


def test_ffplay_is_an_extra_that_may_come_from_homebrew(mac_app):
    """The app has no ffplay: it would need a window library of its own."""
    _ship(mac_app, "ffmpeg", "ffprobe")
    assert media_tools.find_media_tool("ffplay") == "/opt/homebrew/bin/ffplay"

    def run(argv, **_kw):
        return subprocess.CompletedProcess(argv, 0, stdout=f"{Path(argv[0]).name} version 9.1", stderr="")
    report = media_tools.report(run=run)
    assert report["ok"] is True and set(report["tools"]) == {"ffmpeg", "ffprobe"}
    assert media_tools.probe()["ok"] is True


def test_source_checkouts_on_a_mac_keep_using_path(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(media_tools.shutil, "which", lambda name: f"/opt/homebrew/bin/{name}")
    assert media_tools.resolve_media_tool("ffmpeg") == "ffmpeg"
    assert media_tools.find_media_tool("ffmpeg") == "/opt/homebrew/bin/ffmpeg"


def test_every_source_is_pinned_and_free_to_share(recipe):
    lock = recipe.load_lock()
    flags = lock["configure"].split()
    assert "--enable-gpl" in flags and "--enable-nonfree" not in flags and "--disable-autodetect" in flags
    assert {"--enable-libx264", "--enable-libass", "--enable-libzimg", "--enable-libdav1d",
            "--enable-libmp3lame", "--enable-libopus"} <= set(flags)
    for name, source in lock["sources"].items():
        assert source["license"] and source["texts"], name
        assert source["version"] in (source.get("url") or source["version"]), name
        assert "latest" not in str(source.get("url")), name
    note = recipe.source_note(lock)
    for source in lock["sources"].values():
        assert (source.get("sha256") or source["version"]) in note and (source.get("git") or source["url"]) in note
    assert recipe.SOURCE_ARCHIVE in note


def test_an_archive_that_is_not_the_pinned_one_is_refused(recipe, tmp_path):
    good = b"the archive"

    class Reply(io.BytesIO):
        pass
    source = {"url": "https://example.org/a-1.tar.gz", "version": "1", "size": len(good), "sha256": hashlib.sha256(good).hexdigest()}
    path = recipe.fetch("a", source, tmp_path, opener=lambda *_a, **_k: Reply(good), sleep=lambda _s: None)
    assert path.read_bytes() == good
    path.unlink()
    for other in (b"the archivE", good + b"x", b""):
        with pytest.raises(recipe.BuildError, match="not the pinned archive"):
            recipe.fetch("a", source, tmp_path, opener=lambda *_a, data=other, **_k: Reply(data), sleep=lambda _s: None)
    assert list(tmp_path.iterdir()) == []


def test_a_program_that_needs_homebrews_libraries_is_found(recipe, monkeypatch):
    listed = ("x:\n\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0)\n"
              "\t/System/Library/Frameworks/Metal.framework/Metal (compatibility version 1.0.0)\n"
              "\t/opt/homebrew/opt/lame/lib/libmp3lame.0.dylib (compatibility version 1.0.0)\n")
    monkeypatch.setattr(recipe.subprocess, "run", lambda argv, **_k: subprocess.CompletedProcess(argv, 0, stdout=listed, stderr=""))
    assert recipe.outside_libraries(Path("x")) == ["/opt/homebrew/opt/lame/lib/libmp3lame.0.dylib"]


def test_the_package_job_builds_it_and_tests_a_mac_without_homebrews_ffmpeg():
    job = yaml.safe_load((ROOT / ".github/workflows/package.yml").read_text(encoding="utf-8"))["jobs"]["macos"]
    runs = "\n".join(step.get("run", "") for step in job["steps"])
    assert runs.index("scripts/packaging/build_macos_ffmpeg.py") < runs.index("scripts/build_release.py") < runs.index("packaged_cast.py")
    assert not re.search(r"brew install[^\n]*\bffmpeg", runs)
    assert "--_smoothcast-media-selftest" in runs and "SMOOTHCAST_REAL_FFMPEG=1" in runs
    for name in ("test_hdr_tonemap.py", "test_video_policy_ffmpeg.py", "test_dlna_subtitles.py"):
        assert name in runs
    upload = next(step for step in job["steps"] if "upload-artifact" in step.get("uses", ""))
    assert "smoothcast-macos-ffmpeg-source.tar.gz" in upload["with"]["path"]


def test_the_sources_go_out_with_every_release(recipe):
    sys.path.insert(0, str(ROOT))
    from scripts.ci import attach_release_installers as attach
    names = attach.expected_files("2.9.0")
    assert recipe.SOURCE_ARCHIVE in names and recipe.SOURCE_ARCHIVE + ".sha256" in names
    assert recipe.SOURCE_ARCHIVE in (ROOT / ".github/workflows/package-release.yml").read_text(encoding="utf-8")


def test_the_spec_ships_the_programs_their_licences_and_a_version():
    text = (ROOT / "packaging" / "SmoothCast.spec").read_text(encoding="utf-8")
    assert '"macos-ffmpeg"' in text and '"legal/ffmpeg"' in text
    bundle = text.split("app = BUNDLE(", 1)[1]
    assert "version=" in bundle and "LSMinimumSystemVersion" in bundle
    assert frozen_runtime.HOMEBREW_FOLDERS  # other tools may still come from there
