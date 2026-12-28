"""Per-pane content fingerprints so a build roll can stay silent (#6927).

The served page reports ``pane_builds`` next to ``build``. A page that sees a
new build compares the pane it is showing: when that pane's markup and the
shared page markup are unchanged, it rolls to the new build without a splash
or notice. Scripts and styles are excluded on purpose (they apply on the
reload that follows and are not pane content). Missing data means "changed".
"""
from __future__ import annotations

import hashlib
import re
from functools import lru_cache

CORE = "*"
_CODE = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.S | re.I)


def _digest(markup: str) -> str:
    return hashlib.sha256(_CODE.sub("", markup).encode("utf-8")).hexdigest()[:12]


@lru_cache(maxsize=1)
def pane_builds() -> dict[str, str]:
    import portal_audio_panel
    import portal_audio_scope
    import portal_mesh_panel
    import portal_network_panel
    import portal_page_template
    import portal_pool_panel
    import portal_screen_page
    import portal_survey_panel
    import portal_video_panel
    import shortcut_map
    panes = {"audioPanel": portal_audio_panel.panel_html() + portal_audio_scope.panel_html(), "videoPanel": portal_video_panel.panel_html(),
             "screensPanel": portal_screen_page.panel_html(), "meshPanel": portal_mesh_panel.panel_html(),
             "mediaPanel": portal_pool_panel.panel_html()}
    out = {key: _digest(html) for key, html in panes.items()}
    out[CORE] = _digest(portal_page_template.page_template() + portal_network_panel.panel_html()
                        + portal_survey_panel.panel_html() + shortcut_map.browser_json())
    return out


def _main() -> int:
    """Print ``{schema, panes}`` for the build in this tree; print nothing on any failure."""
    import json
    try:
        portal = __import__("portal")  # entry point only: registers the page template
        print(json.dumps({"schema": portal.CLIENT_SCHEMA, "panes": pane_builds()}, separators=(",", ":")))
    except Exception:  # noqa: BLE001 - a missing fingerprint only means "announce the update"
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
