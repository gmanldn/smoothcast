"""Web-first launch contract for packaging entry points (#2156, #2007).

Desktop entries, the Windows batch launcher and similar shells must start the
web service and open the browser URL instead of a GTK window. The launcher
flag they depend on is ``WEB_FLAG`` (``sc.py --web``), owned by the launcher
(setup/launch.py). Until the launcher accepts it, entries are emitted without
it, so a packaging file can never pass an unknown flag to an older tree.
GTK-free; never starts anything.
"""
from __future__ import annotations

from pathlib import Path

WEB_FLAG = "--web"


def launcher_supports_web(root: Path) -> bool:
    """True when the tree at ``root`` has a launcher that handles ``--web``."""
    try:
        text = (Path(root) / "setup" / "launch.py").read_text(encoding="utf-8")
    except OSError:
        return False
    return f'"{WEB_FLAG}"' in text


def web_arguments(root: Path) -> list[str]:
    return [WEB_FLAG] if launcher_supports_web(root) else []
