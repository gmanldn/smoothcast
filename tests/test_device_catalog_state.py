"""Cast and DLNA discovery collections are GTK-free and isolated per window."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from device_catalog_state import DeviceCatalogState


def test_catalog_defaults_empty_and_keeps_collections_independent():
    first = DeviceCatalogState()
    second = DeviceCatalogState()

    assert first.devices == [] and first.dlna_devices == [] and first.dlna_by_key == {}
    first.devices.append("cast")
    first.dlna_devices.append("renderer")
    first.dlna_by_key["renderer-key"] = "renderer"
    assert (first.devices, first.dlna_devices, first.dlna_by_key) == (
        ["cast"], ["renderer"], {"renderer-key": "renderer"})
    assert (second.devices, second.dlna_devices, second.dlna_by_key) == ([], [], {})
