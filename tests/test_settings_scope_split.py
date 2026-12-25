"""Scope split of the mixed /api/settings route (#7615): admin keys stay host-only."""
from __future__ import annotations

import inspect
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import settings_catalog as catalog


def test_admin_keys_are_real_catalogue_keys():
    assert catalog.HOST_ADMIN_KEYS <= set(catalog.HOST_CONTROLS)


def test_scopes_partition_the_catalogue():
    assert not catalog.HOST_ADMIN_KEYS & catalog.SHARED_MEDIA_KEYS
    assert catalog.HOST_ADMIN_KEYS | catalog.SHARED_MEDIA_KEYS == set(catalog.HOST_CONTROLS)


def test_machine_security_keys_never_become_shared():
    for key in ("portal_port", "house_pin_enabled", "portal_link_magnet",
                "portal_link_youtube", "mesh_accept_acquisition", "auto_update_installed"):
        assert key in catalog.HOST_ADMIN_KEYS
        assert key not in catalog.SHARED_MEDIA_KEYS


def test_shared_read_returns_only_shared_media_keys():
    import portal_host_ops
    values = portal_host_ops.settings_shared_read({})
    assert values and set(values) <= catalog.SHARED_MEDIA_KEYS
    assert not set(values) & catalog.HOST_ADMIN_KEYS


def test_shared_route_is_guest_readable_and_admin_route_stays_host_only():
    import api_spec
    import portal
    assert api_spec.ROUTE_CAPABILITIES[("/api/settings/shared", "get")] == "room:read"
    assert api_spec.ROUTE_CAPABILITIES[("/api/settings", "get")] == "room:host"
    # #9361: guests may write audio keys only; the handler refuses them every other key.
    assert api_spec.ROUTE_CAPABILITIES[("/api/settings", "post")] == "room:write"
    assert re.search(r"name in settings_catalog\.AUDIO_KEYS\s+or self\.server\.session_is_host",
                     inspect.getsource(portal._Handler))
