"""Fire TV / Fire Stick capability profiles and a hardware-free fake (#5120).

Profiles are capability sets, not assumptions: a stock Fire TV is neither a Cast
nor a DLNA receiver. Only a user-installed DLNA renderer app, while awake and in
the foreground, exposes a MediaRenderer, and that is served by the real
``FakeDlnaRenderer`` so production discovery sees it through SSDP. Everything
here is SIMULATED; physical Fire TV compatibility stays unverified (#208).
"""
from __future__ import annotations

from dataclasses import dataclass

from fake_receivers import FakeDlnaRenderer


@dataclass(frozen=True)
class FireTvProfile:
    name: str
    native_cast: bool = False         # Fire OS has no Google Cast receiver
    native_dlna: bool = False         # no built-in MediaRenderer
    renderer_app_capable: bool = True  # a third-party DLNA app may be installed
    evidence: str = "simulated"


PROFILES: dict[str, FireTvProfile] = {
    "fire-tv-stick": FireTvProfile("fire-tv-stick"),
    "fire-tv-stick-4k": FireTvProfile("fire-tv-stick-4k"),
    "fire-tv-cube": FireTvProfile("fire-tv-cube"),
    "fire-tv-stock": FireTvProfile("fire-tv-stock", renderer_app_capable=False),
}


class FakeFireTv:
    """Power and app-foreground state driving a loopback DLNA renderer."""

    def __init__(self, profile: str = "fire-tv-stick", *, renderer_app: bool = True,
                 name: str = "Fire TV") -> None:
        self.profile = PROFILES[profile]
        self.name = name
        self.renderer_app = renderer_app and self.profile.renderer_app_capable
        self.awake = True
        self.foreground = False
        self._renderer: FakeDlnaRenderer | None = None

    @property
    def renderer(self) -> FakeDlnaRenderer | None:
        return self._renderer

    @property
    def ssdp_port(self) -> int | None:
        return self._renderer.ssdp_port if self._renderer else None

    def _sync(self) -> None:
        want = self.renderer_app and self.awake and self.foreground
        if want and self._renderer is None:
            self._renderer = FakeDlnaRenderer(name=self.name, model="FireTvApp").start()
        elif not want and self._renderer is not None:
            self._renderer.stop()
            self._renderer = None

    def open_app(self) -> None:
        self.foreground = True
        self._sync()

    def background_app(self) -> None:
        self.foreground = False
        self._sync()

    def sleep(self) -> None:
        self.awake, self.foreground = False, False   # sleep drops the app
        self._sync()

    def wake(self) -> None:
        self.awake = True      # Fire OS wakes to the launcher, not the app
        self._sync()

    def close(self) -> None:
        self.foreground, self.awake = False, False
        self._sync()
