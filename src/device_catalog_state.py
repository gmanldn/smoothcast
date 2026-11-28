"""GTK-free discovered receiver catalog state."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class DeviceCatalogState:
    """The latest Cast/DLNA rows and the DLNA identity lookup built from them."""

    devices: list = field(default_factory=list)
    dlna_devices: list = field(default_factory=list)
    dlna_by_key: dict = field(default_factory=dict)
