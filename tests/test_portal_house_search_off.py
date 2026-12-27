"""Mesh-off search says house search is off, not that the connection broke."""
from http.client import HTTPConnection

from portal_page_js import JS
from test_room_conformance import RoomHarness


def test_stream_without_house_search_says_off():
    harness = RoomHarness(count=1)
    try:
        harness.server.library_search_stream = None
        guest = harness.login("Alice")
        conn = HTTPConnection("127.0.0.1", harness.server.server_address[1], timeout=5)
        conn.request("GET", "/api/search/stream?q=alpha",
                     headers={"Host": harness.host, "Cookie": guest.cookie})
        reply = conn.getresponse()
        assert reply.status == 200 and "event: off\n" in reply.read().decode()
    finally:
        harness.close()
    assert 'addEventListener("off"' in JS and "House search is off" in JS
