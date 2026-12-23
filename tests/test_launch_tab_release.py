"""A closed launcher tab frees its lease over HTTP; stale or foreign callers cannot (#6920)."""
import json

import browser_single_open as lease
from test_portal import PortalRig


def test_beacon_release_frees_only_the_matching_lease(tmp_path, monkeypatch):
    marker = tmp_path / "browser-open.json"
    monkeypatch.setattr(lease, "marker_path", lambda: marker)
    rig = PortalRig()
    origin = f"http://{rig.host}"
    try:
        opened = []
        guard = lease.single_open(lambda url: opened.append(url) or True, marker=marker, env={})
        guard(origin + "/")
        token = opened[0].split("#sc-launch=")[1]
        lease.heartbeat(token, marker=marker)

        def post(value):
            return rig.request("POST", "/api/launch-tab/release", {"token": value}, origin=origin)

        status, _, body = post("f" * 32)[:3]
        assert status == 200 and json.loads(marker.read_text())["at"] > 0  # stranger: no effect
        status = post(token)[0]
        assert status == 200 and json.loads(marker.read_text())["at"] == 0
        assert post(token)[0] == 200  # idempotent
        assert guard(origin + "/") and len(opened) == 2  # reopen is immediate
        post(token)  # stale token from the closed tab
        assert json.loads(marker.read_text())["at"] > 0
    finally:
        rig.close()
