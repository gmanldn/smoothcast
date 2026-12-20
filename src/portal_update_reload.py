"""Page script: reload only once the restarted portal answers again (#2285).

An update restarts the portal, so the page cannot know when it is back. Guessing a delay
reloads into a dead page (too soon) or leaves a stale tab (too late). Instead watch
``/api/session``: reload on verified changed build identity; a recovered same-build portal
needs no reload. Legacy callers without a build matcher still reload after an outage. ``scReloadWhenBack`` is shared by every
page control that starts an update; GTK-free and dependency-free.
"""

from __future__ import annotations

from portal_update_reload_js import SCRIPT as SCRIPT
