"""Use Homebrew's GTK-compatible HarfBuzz in bundled Pillow dylib folders."""
from __future__ import annotations

import os
from pathlib import Path
import shutil


def replace_pillow_harfbuzz(dist: Path, brew_prefix: Path) -> int:
    """Replace Pillow's reduced HarfBuzz copy in every macOS artefact tree.

    Pillow's wheel bundles HarfBuzz without hb-glib. GTK4 needs that symbol,
    so loading Pillow's copy first makes GTK's headless initialisation fail.
    Use the matching Homebrew GTK dependency at the same bundled locations.
    """
    dist = Path(dist)
    source = Path(brew_prefix) / "lib" / "libharfbuzz.0.dylib"
    if not source.is_file():
        raise FileNotFoundError(f"Homebrew HarfBuzz dylib missing: {source}")
    targets = [path for path in dist.rglob(source.name)
               if "PIL" in path.parts and ".dylibs" in path.parts]
    if not targets:
        raise FileNotFoundError(f"Pillow HarfBuzz dylib missing under {dist}")
    payload = source.read_bytes()
    for target in targets:
        temporary = target.with_name(target.name + ".smoothcast-tmp")
        try:
            temporary.write_bytes(payload)
            shutil.copystat(source, temporary, follow_symlinks=True)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
    return len(targets)
