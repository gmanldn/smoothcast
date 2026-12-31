"""TV app routes: playback."""
from __future__ import annotations

import tv_apps_http


def register(router: tv_apps_http.Router) -> None:
    """Filled in by its own module."""


class Playback:
    def __init__(self, service) -> None:
        self.service = service

    def close(self) -> None:
        """Stop every conversion this service started."""
