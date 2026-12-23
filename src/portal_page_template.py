"""Hand-off slot for the portal page markup (#6927).

``portal`` registers its template here at import; consumers such as
``portal_pane_builds`` read it without importing ``portal``, so there is no cycle.
"""
from __future__ import annotations

from typing import Callable, Optional

_source: Optional[Callable[[], str]] = None


def register(source: Callable[[], str]) -> None:
    global _source
    _source = source


def page_template() -> str:
    if _source is None:
        raise RuntimeError("page template not registered: import portal first")
    return _source()
