"""/nodes under the daemon lists the SmoothCast computers the room discovered (#3537).

The desktop's activity loop feeds ``server.nodes_provider`` from the room's
``PeerDirectory.snapshot()``; the daemon room now does the same through
``RoomPresence``. No real zeroconf: discovery is faked, nothing reaches the LAN.
"""
import http.client

import headless_mesh
import headless_owner
import headless_portal as hp
import portal
import portal_uploads
import room_presence

ROWS = [{"id": "a1", "name": "Kitchen laptop", "version": "3.0", "compatible": True,
         "capabilities": [], "url": "http://192.168.1.31:8000/"},
        {"id": "b2", "name": "Not a web node", "version": "3.0", "compatible": True,
         "capabilities": [], "url": "javascript:alert(1)"}]


class Peers:
    def __init__(self, rows):
        self.rows = rows

    def snapshot(self):
        return list(self.rows)

    def close(self):
        self.rows = []


def nodes_page(room):
    conn = http.client.HTTPConnection("127.0.0.1", room.port, timeout=10)
    conn.request("GET", "/nodes", headers={"Host": f"127.0.0.1:{room.port}"})
    reply = conn.getresponse()
    return reply.status, reply.read().decode("utf-8")


ORIGINAL_UPLOADS = portal_uploads.UploadManager


def serve(tmp_path, monkeypatch, *, lan=True, peers=None):
    original = ORIGINAL_UPLOADS
    monkeypatch.setattr(hp.portal_uploads, "UploadManager", lambda *, active_playback_path: original(
        tmp_path, disk_usage=lambda p: None, active_playback_path=active_playback_path))
    monkeypatch.setattr(room_presence, "is_lan_address", lambda ip: lan)  # loopback stands in for the LAN
    monkeypatch.setattr(room_presence, "advertise", lambda *a: (None, None))
    monkeypatch.setattr(room_presence, "unadvertise", lambda zc, info: None)
    monkeypatch.setattr(room_presence, "_peer_directory", peers or (lambda *a, zeroconf: Peers(ROWS)))
    monkeypatch.setattr(room_presence, "_entry_name", lambda ip, port: None)
    monkeypatch.setattr(portal, "friendly_name", lambda: "smoothcast-den")
    monkeypatch.setattr(headless_mesh.DaemonMesh, "start", lambda self: False)
    return hp.HostedPortal(hp.HeadlessPortalHost(headless_owner.HeadlessOwner(), cfg={},
                                                 save=lambda cfg: None),
                           ("127.0.0.1", 0), "246810")


def test_nodes_page_lists_discovered_computers_and_forgets_them_on_close(tmp_path, monkeypatch):
    served = serve(tmp_path, monkeypatch)
    try:
        status, page = nodes_page(served)
        assert status == 200
        assert "Kitchen laptop" in page and 'href="http://192.168.1.31:8000/"' in page
        assert "javascript:" not in page  # the page's own rule: only http:// nodes are linked
        assert served.server.nodes_provider() == ROWS
    finally:
        served.close()
    assert served.server.nodes_provider is None


def test_no_lan_or_no_discovery_lists_no_other_computers(tmp_path, monkeypatch):
    served = serve(tmp_path, monkeypatch, lan=False)
    try:
        assert served.server.nodes_provider is None
        assert "Kitchen laptop" not in nodes_page(served)[1]
    finally:
        served.close()

    def broken(*_a, **_k):
        raise OSError("no multicast")

    served = serve(tmp_path, monkeypatch, peers=broken)
    try:
        assert served.server.nodes_provider is None
        assert nodes_page(served)[0] == 200
    finally:
        served.close()
