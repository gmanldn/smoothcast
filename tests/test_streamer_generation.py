"""Freeze the HLS worker to the launch generation so a mid-session pull can't mix code."""
from __future__ import annotations

from pathlib import Path
import os
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import streamer
import generation_prune as gp
import streamer_generation as sg


def _write_source(root: Path) -> None:
    (root / "server.py").write_text(
        "import error_log\nimport stdlib_only\n", encoding="utf-8")
    (root / "error_log.py").write_text(
        "import command_trace\nimport log_jsonl\n", encoding="utf-8")
    (root / "command_trace.py").write_text("import log_jsonl\n", encoding="utf-8")
    (root / "log_jsonl.py").write_text("import json\n", encoding="utf-8")


def test_snapshot_copies_the_worker_and_its_local_closure(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    _write_source(src)
    frozen = sg.freeze_worker(src / "server.py", tmp_path / "cache")
    assert frozen != src / "server.py"
    assert frozen.is_file() and frozen.parent.name.startswith(sg.GENERATION_PREFIX)
    names = {p.name for p in frozen.parent.glob("*.py")}
    assert {"server.py", "error_log.py", "command_trace.py", "log_jsonl.py"} <= names
    assert not (frozen.parent / "stdlib_only.py").exists()


def test_snapshot_file_is_immutable_once_written(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    _write_source(src)
    cache = tmp_path / "cache"
    frozen = sg.freeze_worker(src / "server.py", cache)
    baseline = frozen.read_bytes()
    (src / "server.py").write_text("import error_log\n# pulled\n", encoding="utf-8")
    # The already-written generation is untouched; a fresh freeze is a new one.
    assert frozen.is_file() and frozen.read_bytes() == baseline
    assert sg.freeze_worker(src / "server.py", cache) != frozen


def test_snapshot_is_idempotent_and_generation_keyed(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    _write_source(src)
    cache = tmp_path / "cache"
    first = sg.freeze_worker(src / "server.py", cache)
    assert sg.freeze_worker(src / "server.py", cache) == first
    (src / "error_log.py").write_text("import command_trace\n", encoding="utf-8")
    second = sg.freeze_worker(src / "server.py", cache)
    assert second != first and second.is_file()


def test_unwritable_cache_falls_back_to_the_live_script(tmp_path, monkeypatch):
    src = tmp_path / "src"
    src.mkdir()
    _write_source(src)
    monkeypatch.setattr(sg.shutil, "rmtree", lambda *_a, **_k: None)
    monkeypatch.setattr(sg.os, "replace", lambda *_a, **_k: (_ for _ in ()).throw(OSError("ro")))
    assert sg.freeze_worker(src / "server.py", tmp_path / "cache") == src / "server.py"


def test_is_frozen_worker_only_accepts_the_snapshot_shape():
    assert sg.is_frozen_worker(f"/home/u/.cache/cast-control/{sg.GENERATION_PREFIX}0123456789ab/server.py")
    assert sg.is_frozen_worker(r"C:\u\.cache\cast-control\hls-generation-0123456789ab\server.py")
    assert not sg.is_frozen_worker(f"/home/u/.cache/cast-control/{sg.GENERATION_PREFIX}a/server.py")
    assert not sg.is_frozen_worker("/repo/src/server.py")
    assert not sg.is_frozen_worker(f"/x/{sg.GENERATION_PREFIX}a/other.py")
    assert not sg.is_frozen_worker("server.py")


def test_streamer_launches_from_the_frozen_generation(tmp_path, monkeypatch):
    monkeypatch.setattr(streamer, "ROOT", tmp_path / "cache")
    monkeypatch.setattr(streamer, "_frozen_server_script", None)
    pins = {}
    monkeypatch.setattr(gp, "_parent_pins", pins)
    try:
        script = streamer._hls_server_script()
        assert sg.is_frozen_worker(script)
        assert streamer._hls_server_script() == script      # memoised once per process
        assert len(pins) == 1
    finally:
        for fd in pins.values():
            gp.ipc_platform.release_lock(fd)



def test_failed_generation_pin_retries_exact_selection_not_new_checkout(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    selected = cache / "hls-generation-000000000001" / "server.py"
    monkeypatch.setattr(streamer, "ROOT", cache)
    monkeypatch.setattr(streamer, "_frozen_server_script", None)
    monkeypatch.setattr(streamer, "_MEDIA_WORKER", None)
    monkeypatch.setattr(streamer.frozen_runtime, "is_frozen", lambda: False)
    freezes, attempts = [], []

    def freeze(script, root):
        freezes.append((script, root))
        return selected

    def pin(snapshot, root):
        attempts.append((snapshot, root))
        return len(attempts) == 2

    monkeypatch.setattr(sg, "freeze_worker", freeze)
    monkeypatch.setattr(gp, "pin_snapshot", pin)
    with pytest.raises(streamer.StreamPreparationError, match="Cannot retain"):
        streamer._hls_server_script()
    assert streamer._hls_server_script() == str(selected)
    assert len(freezes) == 1
    assert attempts == [(selected, cache), (selected, cache)]


def test_frozen_install_still_uses_the_bundled_server(monkeypatch):
    monkeypatch.setattr(streamer, "_frozen_server_script", None)
    monkeypatch.setattr(streamer.frozen_runtime, "is_frozen", lambda: True)
    assert streamer._hls_server_script() == str(streamer.SERVER_SCRIPT)


@pytest.fixture
def gens(tmp_path, monkeypatch):
    """Six snapshots, oldest first; no live references, keep newest 2."""
    names = [f"hls-generation-{i:012x}" for i in range(1, 7)]
    for i, name in enumerate(names):
        (tmp_path / name).mkdir()
        (tmp_path / name / "server.py").write_text("x", encoding="utf-8")
        os.utime(tmp_path / name, (1_000_000 + i, 1_000_000 + i))
    monkeypatch.setattr(gp, "referenced_generations", lambda: set())
    monkeypatch.setattr(gp, "KEEP_NEWEST", 2)
    return tmp_path, names


def _left(root):
    # Retention lock metadata is not a worker generation or media artifact.
    return sorted(p.name for p in root.iterdir() if p.name != gp.RETENTION_DIR)


def test_prune_removes_old_unreferenced_generations(gens):
    root, names = gens
    assert sorted(gp.prune_generations(root)) == names[:4]
    assert _left(root) == names[4:]


def test_prune_keeps_current_and_newest(gens):
    root, names = gens
    gp.prune_generations(root, root / names[0])
    assert _left(root) == [names[0], *names[4:]]


def test_prune_keeps_generation_in_use_by_live_process(gens, monkeypatch):
    root, names = gens
    monkeypatch.setattr(gp, "referenced_generations", lambda: {names[1]})
    gp.prune_generations(root)
    assert _left(root) == [names[1], *names[4:]]
    assert (root / names[1] / "server.py").is_file()


def test_prune_skips_when_process_scan_unavailable(gens, monkeypatch):
    root, names = gens
    monkeypatch.setattr(gp, "referenced_generations", lambda: None)
    assert gp.prune_generations(root) == [] and _left(root) == names


def test_prune_ignores_foreign_names(gens):
    root, names = gens
    (root / "hls-generation-notadigest").mkdir()
    (root / "progress.log").write_text("x", encoding="utf-8")
    gp.prune_generations(root)
    assert {"hls-generation-notadigest", "progress.log"} <= set(_left(root))


def test_freeze_worker_prunes_stale_generations(gens, tmp_path_factory):
    root, names = gens
    src = tmp_path_factory.mktemp("src")
    _write_source(src)
    frozen = sg.freeze_worker(src / "server.py", root)
    assert frozen.parent.name in _left(root) and names[0] not in _left(root)
    assert len(_left(root)) == 2

def test_same_process_overlapping_freezes_have_private_staging(tmp_path, monkeypatch):
    src = tmp_path / "src"
    src.mkdir()
    _write_source(src)
    cache = tmp_path / "cache"
    script = src / "server.py"
    write = Path.write_bytes
    outer, nested = [], []

    def interleave(path, data):
        result = write(path, data)
        if path.name == "server.py" and not outer:
            outer.append(path.parent)
            nested.append(sg.freeze_worker(script, cache))
            # The inner publisher must not move or delete our private staging.
            assert path.read_bytes() == data
            assert path.parent != nested[0].parent
        return result

    monkeypatch.setattr(Path, "write_bytes", interleave)
    frozen = sg.freeze_worker(script, cache)
    assert len(nested) == 1 and frozen == nested[0] and frozen != script
    assert sorted(p.name for p in frozen.parent.glob("*.py")) == sorted(
        ["server.py", "error_log.py", "command_trace.py", "log_jsonl.py"])
    assert all(p.read_bytes() == (src / p.name).read_bytes()
               for p in frozen.parent.glob("*.py"))
    assert list(cache.iterdir()) == [frozen.parent]


def test_failed_snapshot_copy_cleans_only_its_own_staging(tmp_path, monkeypatch):
    src = tmp_path / "src"
    src.mkdir()
    _write_source(src)
    cache = tmp_path / "cache"
    cache.mkdir()
    unrelated = cache / ".hls-generation-000000000000.other.tmp"
    unrelated.mkdir()
    sentinel = unrelated / "sentinel"
    sentinel.write_bytes(b"unrelated")
    write = Path.write_bytes

    def fail(path, data):
        if path.name == "error_log.py":
            raise OSError("simulated interrupted write")
        return write(path, data)

    monkeypatch.setattr(Path, "write_bytes", fail)
    assert sg.freeze_worker(src / "server.py", cache) == src / "server.py"
    assert list(cache.iterdir()) == [unrelated]
    assert sentinel.read_bytes() == b"unrelated"


@pytest.mark.parametrize("damage", ["missing_module", "missing_entry", "changed_module",
                                    "extra_module", "unexpected_package", "file_symlink",
                                    "directory_symlink"])
def test_corrupt_cached_snapshot_is_never_reused_or_repaired(tmp_path, monkeypatch, damage):
    src = tmp_path / "src"
    src.mkdir()
    _write_source(src)
    script, cache = src / "server.py", tmp_path / "cache"
    frozen = sg.freeze_worker(script, cache)
    target = frozen.parent
    assert frozen != script
    module = target / "error_log.py"
    if damage == "missing_module":
        module.unlink()
    elif damage == "missing_entry":
        frozen.unlink()
    elif damage == "changed_module":
        module.write_bytes(b"import different_module\n")
    elif damage == "extra_module":
        (target / "stdlib_only.py").write_bytes(b"raise RuntimeError()\n")
    elif damage == "unexpected_package":
        (target / "stdlib_only").mkdir()
        (target / "stdlib_only" / "__init__.py").write_bytes(b"raise RuntimeError()\n")
    elif damage == "file_symlink":
        module.unlink()
        try:
            module.symlink_to(src / module.name)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks unavailable on this host")
    else:
        moved = tmp_path / "moved"
        target.rename(moved)
        try:
            target.symlink_to(moved, target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks unavailable on this host")

    def inventory():
        return {str(p.relative_to(target)): ("symlink" if p.is_symlink()
                                             else p.read_bytes() if p.is_file() else "directory")
                for p in target.rglob("*")}

    before = inventory()
    prunes = []
    monkeypatch.setattr(sg, "prune_generations", lambda *args: prunes.append(args))
    assert sg.freeze_worker(script, cache) == script
    assert inventory() == before
    assert not prunes


def test_valid_snapshot_with_runtime_bytecode_directory_is_reused(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    _write_source(src)
    cache = tmp_path / "cache"
    frozen = sg.freeze_worker(src / "server.py", cache)
    (frozen.parent / "__pycache__").mkdir()
    assert sg.freeze_worker(src / "server.py", cache) == frozen


def test_concurrent_publisher_with_incomplete_closure_is_not_reused(tmp_path, monkeypatch):
    src = tmp_path / "src"
    src.mkdir()
    _write_source(src)
    script, cache = src / "server.py", tmp_path / "cache"
    prunes = []

    def incomplete_winner(staging, target):
        target.mkdir()
        (target / "server.py").write_bytes(script.read_bytes())
        raise FileExistsError("competing incomplete publication")

    monkeypatch.setattr(sg.os, "replace", incomplete_winner)
    monkeypatch.setattr(sg, "prune_generations", lambda *args: prunes.append(args))
    assert sg.freeze_worker(script, cache) == script
    remaining = list(cache.iterdir())
    assert len(remaining) == 1 and remaining[0].name.startswith(sg.GENERATION_PREFIX)
    assert list(remaining[0].iterdir()) == [remaining[0] / "server.py"]
    assert not prunes


@pytest.mark.parametrize("failure", ["invalid_syntax", "invalid_encoding", "unreadable",
                                     "disappeared", "nonregular", "inventory"])
def test_incomplete_local_import_closure_is_not_published(tmp_path, monkeypatch, failure):
    src = tmp_path / "src"
    src.mkdir()
    _write_source(src)
    script, cache = src / "server.py", tmp_path / "cache"
    dependency = src / "error_log.py"
    read = Path.read_bytes
    iterate = Path.iterdir
    prunes = []

    if failure == "invalid_syntax":
        dependency.write_bytes(b"def broken(\n")
    elif failure == "invalid_encoding":
        dependency.write_bytes(b"# coding: ascii\n# \xff\n")
    elif failure == "nonregular":
        dependency.unlink()
        dependency.mkdir()

    def read_source(path):
        if path == dependency and failure == "unreadable":
            raise PermissionError("dependency unreadable")
        if path == script and failure == "disappeared":
            dependency.unlink()
        return read(path)

    def inventory(path):
        if path == src and failure == "inventory":
            raise PermissionError("source inventory unavailable")
        return iterate(path)

    monkeypatch.setattr(Path, "read_bytes", read_source)
    monkeypatch.setattr(Path, "iterdir", inventory)
    monkeypatch.setattr(sg, "prune_generations", lambda *args: prunes.append(args))
    assert sg.freeze_worker(script, cache) == script
    assert not cache.exists() and not prunes


def test_cyclic_local_imports_are_collected_once(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    script = src / "server.py"
    script.write_bytes(b"import dependency\nimport json\n")
    dependency = src / "dependency.py"
    dependency.write_bytes(b"import server\n")
    frozen = sg.freeze_worker(script, tmp_path / "cache")
    assert frozen != script
    assert sorted(p.name for p in frozen.parent.iterdir()) == ["dependency.py", "server.py"]
    assert (frozen.parent / dependency.name).read_bytes() == dependency.read_bytes()


def test_deep_local_import_chain_does_not_use_python_recursion(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    script = src / "server.py"
    script.write_bytes(b"import dependency_0\n")
    for i in range(1100):
        (src / f"dependency_{i}.py").write_text(
            f"import dependency_{i + 1}\n" if i < 1099 else "import json\n", encoding="utf-8")
    found = {}
    sg._collect_local(script, src, found)
    assert len(found) == 1101
