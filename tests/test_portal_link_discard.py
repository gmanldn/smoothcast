"""Phone remote discards controls while the link is down (#317); never replays them."""
import portal


def test_act_discards_when_status_failing():
    body = portal._HTML.split("async function act(action,value,extra={}){", 1)[1].split("async function", 1)[0]
    guard = body.index("statusFailures>0")
    assert guard < body.index("pendingControls.set")
    assert guard < body.index('post("/api/action"')
    assert "was not sent" in body[guard:guard + 250]
    assert "return}" in body[guard:guard + 250]
