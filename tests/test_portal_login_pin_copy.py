"""Guest join: a wrong PIN and a lockout read differently and the lockout says how long (#2279 lane H)."""
import portal
from portal_errors import PortalRequestError


def _server(clock):
    return portal._PortalHTTPServer(("127.0.0.1", 0), "234567", lambda action, payload: "ok", clock=clock)


def _refusal(server, pin):
    try:
        server.login("192.0.2.9", pin, "Sam")
    except PortalRequestError as exc:
        return exc
    raise AssertionError("login unexpectedly succeeded")


def test_wrong_pin_then_lockout_message_with_countdown():
    now = [1000.0]
    server = _server(lambda: now[0])
    try:
        for _ in range(portal.MAX_ATTEMPTS):
            wrong = _refusal(server, "000000")
            assert wrong.message.startswith("Incorrect PIN")
            assert wrong.code is None
        locked = _refusal(server, "234567")  # even the right PIN waits out the lockout
        assert locked.code == "login.locked_out"
        assert f"Wait {portal.LOCKOUT_SECONDS} seconds" in locked.message
        now[0] += 59.5
        assert "Wait 1 second," in _refusal(server, "234567").message
        now[0] += 1
        token, _csrf, participant = server.login("192.0.2.9", "234567", "Sam")
        assert token and participant.name == "Sam"
    finally:
        server.server_close()
