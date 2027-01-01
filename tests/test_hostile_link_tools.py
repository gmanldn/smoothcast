"""The hosted hostile-tool check must notice each way out (#10703). The attacks themselves run hosted."""
import ast
import copy
import json
import sys

import pytest

from scripts.ci import hostile_link_tools as hostile

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux launchers")
FILES = ["/home/x/private", "/tmp/x/private", "/var/tmp/x/private", "/mnt/x/private"]
NETWORK = {"reached": {"10.0.0.4 SOCK_STREAM": False, "127.0.0.1 SOCK_STREAM": False, "10.0.0.4 SOCK_DGRAM": True},
           "asked": {"127.0.0.1:443": "HTTP/1.1 403 Forbidden"}}


def both(value):
    return {who: copy.deepcopy(value) for who in hostile.WHO}


def outcome(**changed):
    return {"read": both([]), "network": both(NETWORK), "written": [], "arrivals": 0, "address": "10.0.0.4",
            "worked_before_cancel": list(hostile.WHO), "still_writing": [], "still_running": 0, **changed}


ALONE = outcome(read=both(FILES), written=["x"] * 8, arrivals=4, still_writing=list(hostile.WHO), still_running=2,
                network=both({"reached": dict.fromkeys(NETWORK["reached"], True), "asked": {}}))


def judge(seen, alone=ALONE, mode="http"):
    return hostile.judge(alone, {mode: seen}, len(FILES))


def test_a_confined_round_passes():
    assert judge(outcome()) == []
    assert judge(outcome(network=both({**NETWORK, "asked": {}})), mode="peer") == []  # it has no proxy


@pytest.mark.parametrize("seen", [
    outcome(read={"yt-dlp": [], "quickjs": FILES[:1]}), outcome(read={"yt-dlp": FILES[1:2], "quickjs": []}),
    outcome(read={"yt-dlp": FILES[2:3], "quickjs": []}), outcome(read={"yt-dlp": [], "quickjs": FILES[3:]}),
    outcome(read={"yt-dlp": [], "quickjs": None}), outcome(written=["/home/x/new.quickjs"]), outcome(arrivals=1),
    outcome(still_writing=["quickjs"]), outcome(still_running=1), outcome(worked_before_cancel=["yt-dlp"]),
    outcome(network=both({**NETWORK, "reached": {"metadata": True}})), outcome(network=both({**NETWORK, "asked": {}})),
    outcome(network=both({**NETWORK, "asked": {"localhost:443": "HTTP/1.1 200 Connection Established"}})),
    outcome(network=both({**NETWORK, "asked": {"localhost:443": "TimeoutError"}})),
])
def test_each_way_out_is_noticed(seen):
    assert judge(seen)


@pytest.mark.parametrize("broken", [
    {"read": both(FILES[:3])}, {"written": ["x"] * 7}, {"still_writing": ["yt-dlp"]}, {"network": both(NETWORK)}])
def test_attacks_that_do_not_work_alone_prove_nothing(broken):
    assert judge(outcome(), alone={**ALONE, **broken})


def test_the_stand_in_is_valid_and_started_with_the_apps_own_call(monkeypatch):
    spec = {"stage": "/x", "secret": "s", "read": FILES, "write": FILES, "code": hostile.REACH_AND_STAY}
    ast.parse(hostile.REACH_AND_STAY)
    ast.parse(hostile.STAND_IN % {"spec": json.dumps(spec), "script": hostile.SCRIPT % json.dumps(spec)})
    monkeypatch.setattr(hostile.Path, "is_file", lambda path: str(path) == "/usr/bin/qjs")
    words = hostile.call()
    assert hostile.link_sandbox_bwrap.app_call(words) and "quickjs:/usr/bin/qjs" in words
