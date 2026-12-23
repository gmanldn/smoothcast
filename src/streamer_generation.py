"""Freeze the HLS worker generation so a mid-session checkout change never mixes code.

The GUI, this process's already-imported modules and every subprocess that
re-executes repository code must all be the same generation. On first use we
copy the HLS worker (``server.py``) and its repository-local imports into a
private per-generation directory under the cache root and launch from that
snapshot. A later ``git pull`` therefore cannot change the code an already
running SmoothCast executes; the next launch picks up the new generation.
"""
from __future__ import annotations

import ast
import hashlib
import os
import re
import shutil
import stat
import tempfile
from pathlib import Path

from generation_prune import prune_generations

GENERATION_PREFIX = "hls-generation-"


def is_frozen_worker(path: str, *, cache_root: str | None = None) -> bool:
    """Recognise a canonical snapshot, optionally only under our exact cache."""
    parts = str(path).replace("\\", "/").split("/")
    if (len(parts) < 3 or parts[-1] != "server.py"
            or not re.fullmatch(r"hls-generation-[0-9a-f]{12}", parts[-2])):
        return False
    if cache_root is None:
        return True
    root = str(cache_root).replace("\\", "/").rstrip("/")
    return bool(root) and "/".join(parts[:-2]) == root


def _collect_local(script: Path, src_dir: Path, found: dict[str, bytes]) -> None:
    """Collect the flat local import closure, failing on incomplete evidence."""
    # Inventory before reading: an observed dependency that disappears during
    # preparation must not be mistaken for an external library.
    local = {entry.name: entry for entry in src_dir.iterdir() if entry.suffix == ".py"}
    pending = [script.name]
    while pending:
        name = pending.pop()
        if name in found or name not in local:
            continue
        module = local[name]
        if not stat.S_ISREG(module.lstat().st_mode):
            raise OSError("nonregular local worker source")
        source = module.read_bytes()
        tree = ast.parse(source, filename=str(module))
        found[name] = source
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            else:
                continue
            pending.extend(f"{dotted.split('.')[0]}.py" for dotted in names)


def _matches_snapshot(target: Path, modules: dict[str, bytes]) -> bool:
    """Check the exact flat source closure without modifying a live snapshot."""
    try:
        if target.is_symlink() or not target.is_dir():
            return False
        entries = {entry.name: entry for entry in target.iterdir()}
        bytecode = entries.pop("__pycache__", None)
        if bytecode is not None and (bytecode.is_symlink() or not bytecode.is_dir()):
            return False
        if entries.keys() != modules.keys():
            return False
        for name, expected in modules.items():
            path = entries[name]
            if path.is_symlink() or not path.is_file():
                return False
            with path.open("rb") as source:
                if source.read(len(expected) + 1) != expected:
                    return False
    except OSError:
        return False
    return True


def freeze_worker(script: Path, cache_root: Path) -> Path:
    """Return a stable ``server.py`` path for the generation loaded now.

    Copies the worker and its repository-local imports once into
    ``<cache_root>/hls-generation-<digest>`` atomically. Returns the live
    ``script`` unchanged if the snapshot cannot be written; never raises.
    """
    script = Path(script)
    src_dir = script.parent
    modules: dict[str, bytes] = {}
    try:
        _collect_local(script, src_dir, modules)
    except (OSError, SyntaxError, ValueError, RecursionError):
        return script
    if script.name not in modules:
        return script
    digest = hashlib.sha256()
    for name in sorted(modules):
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(modules[name])
    target = cache_root / f"{GENERATION_PREFIX}{digest.hexdigest()[:12]}"
    snapshot = target / script.name
    staging = None
    try:
        if target.exists() or target.is_symlink():
            if not _matches_snapshot(target, modules):
                # Another process may still own this generation. Never
                # repair, replace or prune it on uncertain evidence.
                return script
            prune_generations(cache_root, target)
            return snapshot
        cache_root.mkdir(parents=True, exist_ok=True)
        # Calls can overlap even within one process. Each owns its staging
        # directory exclusively; publication remains on the same filesystem.
        staging = Path(tempfile.mkdtemp(prefix=f".{target.name}.", suffix=".tmp",
                                        dir=cache_root))
        for name, data in modules.items():
            (staging / name).write_bytes(data)
        try:
            os.replace(staging, target)
            staging = None
        except OSError:
            # A concurrent publisher may have won; existence alone is not
            # sufficient proof that its source closure is complete.
            pass
        if not _matches_snapshot(target, modules):
            return script
        prune_generations(cache_root, target)
        return snapshot if snapshot.is_file() else script
    except OSError:
        return script
    finally:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)
