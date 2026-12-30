"""The checked-in FFmpeg lock, its notices, its document and the build that uses it agree (#529)."""
import hashlib
import json
from pathlib import Path
import re
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
for folder in ("scripts/packaging", "scripts/ci"):
    sys.path.insert(0, str(ROOT / folder))
import check_source_offer
import stage_windows_ffmpeg as stage
import windows_payload

DOC = (ROOT / "docs" / "windows-ffmpeg-provenance.md").read_text(encoding="utf-8")
MSI_BUILD = "scripts/build_windows_msi.py"


def test_provenance_lists_every_required_field():
    for field in ("Distributor", "Immutable FFmpeg version", "SHA-256", "Full configure flags",
                  "Declared DLLs", "Source distribution", "Security-update"):
        assert field in DOC, field


def test_undecided_doc_does_not_invent_a_hash_or_build():
    hashes = set(re.findall(r"\b[0-9a-f]{64}\b", DOC))
    if not stage.LOCK_FILE.exists():
        assert "BLOCKED" in DOC
        assert not hashes
    else:
        assert hashes and hashes <= set(re.findall(r"\b[0-9a-f]{64}\b", stage.LOCK_FILE.read_text(encoding="utf-8")))


def test_document_states_the_values_in_the_lock():
    lock = stage.load_lock()
    for value in (lock["version"], lock["url"], lock["sha256"], f"{lock['size']:,}", lock["configure"],
                  lock["license"], lock["source"]["url"], lock["source"]["sha256"], lock["source"]["commit"]):
        assert value in DOC, value
    assert "PENDING" not in DOC and "BLOCKED" not in DOC


def test_lock_names_a_fixed_gpl_release_with_a_software_encoder_and_no_nonfree_code():
    lock = stage.load_lock()
    assert f"/{lock['version']}/" in lock["url"] and lock["url"].endswith(lock["filename"])
    assert not any(word in lock["url"] for word in ("latest", "nightly", "-git-"))
    flags = lock["configure"].split()
    assert {"--enable-gpl", "--enable-version3", "--enable-libx264", "--enable-libass", "--enable-sdl2"} <= set(flags)
    assert "--enable-nonfree" not in flags


def test_lock_meets_the_release_source_offer_gate():
    lock = stage.load_lock()
    offer = {"ffmpeg": {"licence": lock["license"], "source_url": lock["source"]["url"],
                        "source_sha256": lock["source"]["sha256"], "build_flags": lock["configure"]}}
    problems = check_source_offer.check("", "", offer, version="0.0.0", tag_sha="")
    assert not [problem for problem in problems if "FFmpeg" in problem]


def test_repository_notices_match_the_digests_that_get_installed():
    lock = stage.load_lock()
    notices = stage.repo_notices(lock)
    assert {name: hashlib.sha256(data).hexdigest() for name, data in notices.items()} == {
        name: lock["files"][name] for name in ("THIRD_PARTY_NOTICES.txt", "PROVENANCE.txt")}
    provenance = notices["PROVENANCE.txt"].decode()
    assert lock["source"]["url"] in provenance and lock["url"] in provenance and lock["configure"] in provenance
    for name, text in notices.items():  # the payload check refuses text that names a build machine
        assert not [m for m in windows_payload.BUILD_ROOT_MARKERS if m in text.decode().casefold()], name


def test_notices_name_every_library_the_build_enables():
    text = stage.NOTICES_FILE.read_text(encoding="utf-8").casefold().replace("-", "")
    names = {"libmp3lame": "lame", "libopenjpeg": "openjpeg2", "libx264": "x264", "libx265": "x265", "libwebp": "libwebp",
             "libaom": "aom", "libvpx": "vpx", "libvidstab": "vidstab", "libzimg": "zimg", "libgme": "gamemusicemu",
             "libopenmpt": "openmpt", "libopus": "opus", "libspeex": "speex", "libvorbis": "vorbis", "libtheora": "theora",
             "librubberband": "rubberband", "libsrt": "srt", "libzmq": "zeromq", "libgsm": "gsm", "libxvid": "xvidcore",
             "libvmaf": "vmaf", "sdl2": "sdl", "libfreetype": "freetype", "libfribidi": "fribidi", "libharfbuzz": "harfbuzz",
             "bzlib": "bzip2", "libcurl": "curl", "iconv": "libiconv", "lzma": "xz (liblzma)", "amf": "amfheaders", "avisynth": "avisynth+",
             "libopencoreamrwb": "opencoreamr", "libopencoreamrnb": "opencoreamr", "vaapi": "vaapi (libva)", "openal": "openalsoft"}
    not_libraries = {"gpl", "version3", "static", "mediafoundation", "cudallvm", "cuvid", "dxva2", "d3d11va", "d3d12va",
                     "nvdec", "nvenc"}  # build switches, and Windows or driver interfaces loaded at run time
    enabled = {flag.removeprefix("--enable-").replace("-", "") for flag in stage.load_lock()["configure"].split()
               if flag.startswith("--enable-")} - not_libraries
    missing = [name for name in sorted(enabled) if f"\n{names.get(name, name)}\n    version:" not in text]
    assert missing == []


@pytest.mark.parametrize("change", [{"files": {}}, {"source": None}, {"source": {"url": "http://x", "sha256": "a" * 64}},
                                    {"files": {"ffmpeg.exe": "short"}}, {"rename": {"LICENSE": "../x"}}])
def test_incomplete_lock_is_refused(tmp_path, change):
    path = tmp_path / "lock.json"
    path.write_text(json.dumps({**json.loads(stage.LOCK_FILE.read_text(encoding="utf-8")), **change}), encoding="utf-8")
    with pytest.raises(stage.StageError):
        stage.load_lock(path)


def test_workflow_verifies_ffmpeg_once_and_gives_it_to_every_msi():
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "package.yml").read_text(encoding="utf-8"))
    steps = workflow["jobs"]["windows"]["steps"]
    runs = [step.get("run", "") for step in steps]
    fetch = [i for i, run in enumerate(runs) if "scripts/packaging/stage_windows_ffmpeg.py --out build/windows-ffmpeg" in run]
    builds = [(i, line) for i, run in enumerate(runs) for line in run.splitlines() if MSI_BUILD in line]
    archive = next(i for i, run in enumerate(runs) if "archive_frozen_artifact.py" in run)
    assert len(fetch) == 1 and "if" not in steps[fetch[0]] and "continue-on-error" not in steps[fetch[0]]
    assert len(builds) == 3 and all("--media-dir build/windows-ffmpeg" in line for _i, line in builds)
    # The zip is made from the same folder after the MSI build has put FFmpeg in it.
    assert fetch[0] < min(i for i, _line in builds) <= max(i for i, _line in builds) < archive
    install = str(workflow["jobs"]["windows-msi-install"]["steps"])
    assert "smoke_windows_msi.py --disposable-ci --candidate-dir candidate" in install


def test_ffmpeg_needs_nothing_beyond_windows_itself():
    assert windows_payload._is_system("AVICAP32.dll")
