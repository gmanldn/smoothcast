"""#8096: /api/flows is a host-only, metadata-only view of the flow ring."""
import api_spec
import flow_ring
import portal_flows


class _Handler:
    def __init__(self):
        self.sent = None

    def _send(self, status, body):
        self.sent = (status, body)


def test_document_is_the_ring_summary_without_media_identifiers():
    ring = flow_ring.FlowRing()
    ring.record("192.168.1.9", "media", "open", 0, now=100.0)
    ring.record("192.168.1.9", "media", "data", 4096, now=101.0)
    body = portal_flows.document(ring, 102.0)
    assert body["flows"][0]["peer"] == "192.168.1.9" and body["flows"][0]["bytes"] == 4096
    assert set(body["flows"][0]) <= {"peer", "kind", "bytes", "stalls", "longest_stall", "resets",
                                     "timeouts", "open", "stalled_now", "bytes_per_s"}


def test_only_the_flows_path_is_served_and_it_is_host_only():
    handler = _Handler()
    assert portal_flows.get(handler, "/api/other") is False and handler.sent is None
    assert portal_flows.get(handler, portal_flows.PATH) is True and handler.sent[0] == 200
    assert api_spec.ROUTE_CAPABILITIES[("/api/flows", "get")] == "room:host"
