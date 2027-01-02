"""Build, pack and watch SmoothCast's own copies of the Linux download tools (#9905).

``packaging/link-tools/sources.json`` names every source archive with its size and SHA-256; any other
archive is refused. The programs are published on the branch ``link-tools`` of this repository, next to
their sources and licences, and ``scripts/link_tools.json`` names the exact commit and hashes the app uses.

    build_link_tools.py build OUT        fetch the sources and build for this processor (needs Docker)
    build_link_tools.py pack TREE OUT... make the branch's files from the builds, and print the app's list
    build_link_tools.py check            does the app's list still name these sources?
    build_link_tools.py outdated         exit 1 and name each source, or setup's MSYS2, that has a newer stable release
"""
from __future__ import annotations

import argparse
import hashlib
import json
import lzma
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
RECIPE = ROOT / "packaging" / "link-tools"
MANIFEST = ROOT / "scripts" / "link_tools.json"
SETUP = ROOT / "setup" / "bootstrap.py"
PROGRAMS = {"aria2c": "aria2", "slirp4netns": "slirp4netns", "bwrap": "bubblewrap"}
MACHINES = ("x86_64", "aarch64")
KEPT = "https://raw.githubusercontent.com/gmanldn/smoothcast/{commit}/sources/{archive}"
MAX_PROGRAM = 16 * 1024 * 1024  # the app's identity check reads no larger file
MAX_PAGE = 8 * 1024 * 1024


class ToolError(ValueError):
    """Nothing may be built or published from this."""


def recipe() -> dict:
    return json.loads((RECIPE / "sources.json").read_text(encoding="utf-8"))


def recipe_digest() -> str:
    """One value for everything that decides what is built."""
    digest = hashlib.sha256()
    for name in ("Dockerfile", "build.sh", "sources.json"):
        digest.update(hashlib.sha256((RECIPE / name).read_bytes()).digest())
    return digest.hexdigest()


def archive_name(source: dict) -> str:
    return f"{source['name']}-{source['version']}.tar.{source['url'].rsplit('.', 1)[1]}"


def _read(url: str, limit: int) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "packaging-build"})
    token = os.environ.get("GITHUB_TOKEN")
    if token and url.startswith("https://api.github.com/"):
        request.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(request, timeout=120) as reply:
        return reply.read(limit + 1)


def _kept(source: dict) -> str:
    """Where the archive that the published programs were built from is kept."""
    return KEPT.format(commit=json.loads(MANIFEST.read_text(encoding="utf-8"))["commit"], archive=archive_name(source))


def fetch(source: dict, folder: Path, read=_read) -> Path:
    """The pinned archive, from its authors or else from our own copy. Both must match the same SHA-256.

    An address can die, and GitLab writes its archives anew: the same files got another top folder in 2027.
    """
    for address in (lambda: source["url"], lambda: _kept(source)):
        try:
            url = address()
            data = read(url, source["size"])
        except (OSError, ValueError, KeyError) as exc:
            print(f"{archive_name(source)}: {type(exc).__name__}", file=sys.stderr)
            continue
        if len(data) == source["size"] and hashlib.sha256(data).hexdigest() == source["sha256"]:
            path = folder / archive_name(source)
            path.write_bytes(data)
            return path
        print(f"{url} is not the pinned archive ({len(data)} bytes)", file=sys.stderr)
    raise ToolError(f"{archive_name(source)}: not the pinned archive, neither from its authors nor from our own copy")


def build(out: Path) -> None:
    """Two separate builds without network; the programs must come out the same."""
    wanted = recipe()
    out.mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix="sc-link-tools-") as temp:
        sources = Path(temp) / "sources"
        sources.mkdir()
        for source in wanted["sources"]:
            fetch(source, sources)
        subprocess.run(["docker", "build", "--build-arg", "IMAGE=" + wanted["image"], "-t", "sc-link-tools",
                        str(RECIPE)], check=True)
        folders = [out, Path(temp) / "again"]
        folders[1].mkdir()
        for folder in folders:
            subprocess.run(["docker", "run", "--rm", "--network", "none", "-v", f"{sources}:/sources:ro",
                            "-v", f"{RECIPE}:/recipe:ro", "-v", f"{folder.resolve()}:/out",
                            "sc-link-tools", "sh", "/recipe/build.sh"], check=True)
        for name in PROGRAMS:
            first, second = (folder / name for folder in folders)
            if first.read_bytes() != second.read_bytes():
                raise ToolError(f"{name} came out different the second time")
            if first.stat().st_size > MAX_PROGRAM:
                raise ToolError(f"{name} is larger than the app accepts")
            subprocess.run([str(first), "--version"], check=True, timeout=30)
        shutil.copytree(sources, out / "sources")
    (out / "machine").write_text(platform.machine() + "\n", encoding="utf-8")


def _readme(wanted: dict) -> str:
    rows = "\n".join(f"| {s['name']} | {s['version']} | {s['license']} | `{s['sha256']}` | {s['url']} |"
                     for s in wanted["sources"])
    return f"""# Linux download tools for SmoothCast

Static `aria2c`, `slirp4netns` and `bwrap` for computers that do not have them. SmoothCast fetches the
one it needs from an exact commit of this branch and checks its SHA-256. This branch is never merged.

- `x86_64/`, `aarch64/`: the programs, packed with xz, and the compiler packages used (`toolchain.txt`).
- `sources/`: the exact source archives, unchanged. `recipe/`: the scripts that control the build.
- `licences/`: the licence texts.

To build them again, run `python3 scripts/packaging/build_link_tools.py build OUT` in SmoothCast's repository.
It uses Docker, builds without network, and builds twice to show that the result is the same.

`aria2c` contains OpenSSL, c-ares and zlib. `slirp4netns` contains libslirp, glib, pcre2, libseccomp and
libcap. `bwrap` contains libcap. All contain musl, and `aria2c` also the GCC runtime (GPL with the GCC
Runtime Library Exception). libffi is only needed to build glib. No source is changed.

| Source | Version | Licence | SHA-256 | From |
| --- | --- | --- | --- | --- |
{rows}
"""


def pack(tree: Path, builds: list[Path]) -> dict:
    """The branch's files, and the app's list without the commit, which exists only afterwards."""
    wanted = recipe()
    versions = {source["name"]: source["version"] for source in wanted["sources"]}
    programs: dict = {}
    tree.mkdir(parents=True)
    for folder in builds:
        machine = (folder / "machine").read_text(encoding="utf-8").strip()
        if machine not in MACHINES or machine in programs:
            raise ToolError(f"unexpected build for {machine!r}")
        (tree / machine).mkdir()
        shutil.copyfile(folder / "toolchain.txt", tree / machine / "toolchain.txt")
        programs[machine] = {}
        for name, source in PROGRAMS.items():
            data = (folder / name).read_bytes()
            packed = lzma.compress(data, preset=9 | lzma.PRESET_EXTREME)
            (tree / machine / f"{name}.xz").write_bytes(packed)
            programs[machine][name] = {
                "version": versions[source], "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                "packed_size": len(packed), "packed_sha256": hashlib.sha256(packed).hexdigest()}
    if set(programs) != set(MACHINES):
        raise ToolError("a build for every processor is required")
    shutil.copytree(builds[0] / "licences", tree / "licences")
    shutil.copytree(RECIPE / "licences", tree / "licences", dirs_exist_ok=True)  # the compiler's own libraries
    (tree / "sources").mkdir()
    for source in wanted["sources"]:
        data = (builds[0] / "sources" / archive_name(source)).read_bytes()
        if hashlib.sha256(data).hexdigest() != source["sha256"]:
            raise ToolError(f"{archive_name(source)} is not the pinned archive")
        (tree / "sources" / archive_name(source)).write_bytes(data)
    shutil.copytree(RECIPE, tree / "recipe", ignore=shutil.ignore_patterns("licences"))
    (tree / "README.md").write_text(_readme(wanted), encoding="utf-8")
    return {"commit": "", "recipe": recipe_digest(), "programs": programs}


def check() -> None:
    listed = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if listed["recipe"] != recipe_digest():
        raise ToolError("the recipe changed: build again, publish, and update scripts/link_tools.json")
    if not re.fullmatch("[0-9a-f]{40}", listed["commit"]):
        raise ToolError("scripts/link_tools.json names no exact commit")


def _order(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.split("[.-]", version) if part)


def setup_msys2() -> str:
    """The MSYS2 release that the Windows setup uses when GitHub does not name the newest (#10812)."""
    found = re.search(r'^PINNED_MSYS2 = \("([0-9-]+)"', SETUP.read_text(encoding="utf-8"), re.M)
    if not found:
        raise ToolError("cannot tell which MSYS2 the setup uses")
    return found[1]


def outdated(read=_read) -> list[str]:
    """Sources with a newer stable release. A page that cannot be read, or names none, is an error."""
    wanted = recipe()
    image, version = wanted["image"].split("@")[0].split(":")
    checks = [(s["name"], s["version"], s["newest"]) for s in wanted["sources"]]
    checks.append((image, version, {
        "url": "https://dl-cdn.alpinelinux.org/alpine/latest-stable/releases/x86_64/latest-releases.yaml",
        "pattern": r"version: ([0-9.]+)\n"}))
    checks.append(("MSYS2", setup_msys2(), {  # its other releases are nightly builds, without a date for a name
        "url": "https://api.github.com/repos/msys2/msys2-installer/releases?per_page=30",
        "pattern": r'"tag_name": ?"([0-9]{4}-[0-9]{2}-[0-9]{2})"'}))
    behind = []
    for name, have, newest in checks:
        found = re.findall(newest["pattern"], read(newest["url"], MAX_PAGE).decode("utf-8", "replace"))
        if not found:
            raise ToolError(f"cannot tell the newest version of {name}")
        best = max(found, key=_order)
        if _order(best) > _order(have):
            behind.append(f"{name} {have} -> {best}")
    return behind


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    todo = parser.add_subparsers(dest="todo", required=True)
    todo.add_parser("build").add_argument("out", type=Path)
    packing = todo.add_parser("pack")
    packing.add_argument("tree", type=Path)
    packing.add_argument("builds", type=Path, nargs="+")
    todo.add_parser("check")
    todo.add_parser("outdated")
    args = parser.parse_args(argv)
    if args.todo == "build":
        build(args.out)
    elif args.todo == "pack":
        print(json.dumps(pack(args.tree, args.builds), indent=2))
    elif args.todo == "check":
        check()
    else:
        behind = outdated()
        print("\n".join(behind) or "every pinned source is the newest stable release")
        return 1 if behind else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
