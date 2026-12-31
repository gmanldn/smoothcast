"""TV app routes: sessions."""
from __future__ import annotations

import tv_apps_http


def register(router: tv_apps_http.Router) -> None:
    """Filled in by its own module."""


class Sessions:
    def __init__(self, service) -> None:
        self.service = service

    def close_all(self) -> None:
        """Close every app's live connection."""
