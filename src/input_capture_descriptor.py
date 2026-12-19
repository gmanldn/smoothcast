"""Pure capture-input descriptor (Refs #8199, parent #8178).

Parses v4l2/dshow/screen locators into an immutable descriptor and enforces
explicit user consent and platform applicability. No device is opened or
enumerated here; absence of hardware is never assumed present.
"""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

_PLATFORMS = {"v4l2": ("linux",), "dshow": ("win32",), "screen": ("linux", "win32", "darwin")}
_KIND = {"v4l2": "video-device", "dshow": "video-device", "screen": "screen"}
_MAX_NAME = 256


@dataclass(frozen=True)
class CaptureDescriptor:
    scheme: str
    kind: str      # "video-device" or "screen"
    device: str    # device path/name, or "" for the default screen
    live: bool = True
    seekable: bool = False


@dataclass(frozen=True)
class CaptureResult:
    descriptor: "CaptureDescriptor | None"
    reason: str

    @property
    def ok(self) -> bool:
        return self.descriptor is not None


def _fail(reason: str) -> CaptureResult:
    return CaptureResult(None, reason)


def describe_capture_input(locator: str, *, platform: str, consent: bool = False) -> CaptureResult:
    """Return a descriptor for a capture locator, or a denial reason.

    Capture always needs explicit *consent*; the scheme must apply on
    *platform* (``sys.platform`` value). Never raises.
    """
    text = (locator or "").strip()
    try:
        parts = urlsplit(text)
    except ValueError:
        return _fail("malformed locator")
    scheme = parts.scheme.lower()
    if scheme not in _PLATFORMS:
        return _fail(f"scheme {scheme!r} is not a capture input")
    if platform not in _PLATFORMS[scheme]:
        return _fail(f"{scheme} capture unavailable on {platform}")
    if not consent:
        return _fail("capture requires explicit user consent")
    if parts.username or parts.password or parts.query or parts.fragment:
        return _fail("unexpected credentials or parameters")
    device = unquote(parts.netloc + parts.path)
    if len(device) > _MAX_NAME or any(ord(c) < 32 for c in device) or ".." in device.split("/"):
        return _fail("invalid device name")
    if scheme == "v4l2" and not device.startswith("/dev/video"):
        return _fail("v4l2 device must be /dev/video*")
    if scheme == "dshow" and not device:
        return _fail("dshow device name required")
    if scheme == "screen" and device:
        return _fail("screen capture takes no device")
    return CaptureResult(CaptureDescriptor(scheme, _KIND[scheme], device), "ok")
