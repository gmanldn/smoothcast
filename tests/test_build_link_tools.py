"""The pinned Linux download tools: what may be built, packed and published (#9905). Offline."""
from __future__ import annotations

import hashlib
import json
import lzma
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "packaging"))
import build_link_tools as link_tools


def test_every_source_is_pinned_and_says_how_to_find_a_newer_one():
    wanted = link_tools.recipe()
    assert "@sha256:" in wanted["image"]
    names = [source["name"] for source in wanted["sources"]]
    assert len(set(names)) == len(names) and set(link_tools.PROGRAMS.values()) <= set(names)
    for source in wanted["sources"]:
        assert source["url"].startswith("https://") and len(source["sha256"]) == 64 and source["size"] > 0
        assert source["license"] and source["notices"] and source["newest"]["url"].startswith("https://")


def test_the_app_list_was_made_from_this_recipe():
    link_tools.check()


def test_a_changed_recipe_needs_a_new_build(monkeypatch):
    monkeypatch.setattr(link_tools, "recipe_digest", lambda: "0" * 64)
    with pytest.raises(link_tools.ToolError, match="build again"):
        link_tools.check()


@pytest.mark.parametrize("data", [b"other", b"wanted and more", b""])
def test_any_other_archive_is_refused(tmp_path, data):
    source = {"name": "x", "version": "1", "url": "https://example.test/x.tar.gz", "size": 6,
              "sha256": hashlib.sha256(b"wanted").hexdigest()}
    with pytest.raises(link_tools.ToolError, match="not the pinned archive"):
        link_tools.fetch(source, tmp_path, read=lambda _url, _limit: data)
    assert not list(tmp_path.iterdir())
    assert link_tools.fetch(source, tmp_path, read=lambda _url, _limit: b"wanted").name == "x-1.tar.gz"


@pytest.mark.parametrize("theirs", [b"packed anew", OSError("gone")])
def test_an_archive_its_authors_no_longer_serve_comes_from_our_own_copy(tmp_path, theirs):
    source = {"name": "x", "version": "1", "url": "https://example.test/x.tar.gz", "size": 6,
              "sha256": hashlib.sha256(b"wanted").hexdigest()}
    asked, ours = [], b"wanted"

    def read(url, _limit):
        asked.append(url)
        if url != source["url"]:
            return ours
        if isinstance(theirs, OSError):
            raise theirs
        return theirs
    assert link_tools.fetch(source, tmp_path, read=read).read_bytes() == b"wanted"
    commit = json.loads(link_tools.MANIFEST.read_text(encoding="utf-8"))["commit"]
    assert asked == [source["url"], f"https://raw.githubusercontent.com/gmanldn/smoothcast/{commit}/sources/x-1.tar.gz"]
    ours = b"forged"  # our own copy has to match as well
    with pytest.raises(link_tools.ToolError, match="not the pinned archive"):
        link_tools.fetch(source, tmp_path, read=read)


@pytest.fixture
def builds(tmp_path, monkeypatch):
    sources = [{"name": name, "version": "1", "license": "GPL", "url": f"https://example.test/{name}.tar.gz",
                "size": 3, "sha256": hashlib.sha256(b"src").hexdigest()} for name in link_tools.PROGRAMS.values()]
    monkeypatch.setattr(link_tools, "recipe", lambda: {"image": "alpine:1@sha256:0", "sources": sources})
    folders = []
    for machine in link_tools.MACHINES:
        folder = tmp_path / machine
        (folder / "sources").mkdir(parents=True)
        (folder / "licences").mkdir()
        (folder / "licences" / "aria2-COPYING").write_text("GPL", encoding="utf-8")
        (folder / "machine").write_text(machine + "\n", encoding="utf-8")
        (folder / "toolchain.txt").write_text("gcc", encoding="utf-8")
        for source in sources:
            (folder / "sources" / link_tools.archive_name(source)).write_bytes(b"src")
        for name in link_tools.PROGRAMS:
            (folder / name).write_bytes(f"{name} {machine}".encode())
        folders.append(folder)
    return folders


def test_the_branch_holds_programs_sources_recipe_and_licences(tmp_path, builds):
    tree = tmp_path / "tree"
    listed = link_tools.pack(tree, builds)
    assert set(listed["programs"]) == set(link_tools.MACHINES)
    for machine, programs in listed["programs"].items():
        for name, row in programs.items():
            packed = (tree / machine / f"{name}.xz").read_bytes()
            assert (len(packed), hashlib.sha256(packed).hexdigest()) == (row["packed_size"], row["packed_sha256"])
            data = lzma.decompress(packed)
            assert (len(data), hashlib.sha256(data).hexdigest()) == (row["size"], row["sha256"])
    assert len(list((tree / "sources").iterdir())) == len(link_tools.PROGRAMS)
    assert (tree / "licences" / "aria2-COPYING").is_file() and (tree / "recipe" / "build.sh").is_file()
    assert {"musl-COPYRIGHT", "gcc-COPYING.RUNTIME", "gcc-COPYING3"} <= {path.name for path in (tree / "licences").iterdir()}
    assert "| aria2 | 1 | GPL |" in (tree / "README.md").read_text(encoding="utf-8")


def test_a_missing_processor_or_a_changed_source_is_not_published(tmp_path, builds):
    with pytest.raises(link_tools.ToolError, match="every processor"):
        link_tools.pack(tmp_path / "one", builds[:1])
    (builds[0] / "sources" / "aria2-1.tar.gz").write_bytes(b"changed")
    with pytest.raises(link_tools.ToolError, match="not the pinned archive"):
        link_tools.pack(tmp_path / "two", builds)


def test_newer_versions_are_named_and_an_unreadable_page_is_an_error():
    wanted = link_tools.recipe()
    have = {source["newest"]["url"]: source["version"] for source in wanted["sources"]}
    alpine = wanted["image"].split("@")[0].split(":")[1]

    msys2 = link_tools.setup_msys2()

    def page(url, _limit, newer="", setup=msys2):
        if "alpinelinux" in url:
            return f"  version: {alpine}\n".encode()
        if "msys2" in url:
            return f'"tag_name":"nightly-x86_64" "tag_name":"{setup}" "tag_name":"2020-01-01"'.encode()
        version = newer if newer and "aria2" in url else have[url]
        return "\n".join((f'"tag_name":"release-{version}"', f'"tag_name":"openssl-{version}"',
                          f'"tag_name":"pcre2-{version}"', f'"tag_name":"v{version}"', f'"name":"v{version}"',
                          f"glib-{version}.tar.xz", f"libcap-{version}.tar.xz")).encode()
    assert link_tools.outdated(page) == []
    assert link_tools.outdated(lambda url, limit: page(url, limit, "1.100.0")) == ["aria2 1.37.0 -> 1.100.0"]
    assert link_tools.outdated(lambda url, limit: page(url, limit, setup="2099-01-02")) == [f"MSYS2 {msys2} -> 2099-01-02"]
    with pytest.raises(link_tools.ToolError, match="cannot tell"):
        link_tools.outdated(lambda _url, _limit: b"maintenance")


def test_the_list_fits_what_the_app_accepts():
    listed = json.loads(link_tools.MANIFEST.read_text(encoding="utf-8"))
    for machine in link_tools.MACHINES:
        assert set(listed["programs"][machine]) == set(link_tools.PROGRAMS)
        assert all(0 < row["size"] <= link_tools.MAX_PROGRAM for row in listed["programs"][machine].values())
