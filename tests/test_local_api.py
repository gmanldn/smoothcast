import local_api as api


def req(**kw):
    base = {"v": 1, "id": 7, "cmd": "status", "args": {}}
    base.update(kw)
    return base


def test_valid_commands_parse():
    assert api.parse_request(req()) == ("status", {}, 7)
    assert api.parse_request(req(cmd="seek", args={"position": 12}))[1] == {"position": 12.0}


def test_version_negotiation_and_unknown_command():
    assert api.parse_request(req(v=2))["error"]["code"] == "unsupported_version"
    assert api.parse_request(req(v=True))["error"]["code"] == "unsupported_version"
    assert api.parse_request(req(cmd="rm -rf"))["error"]["code"] == "unknown_command"


def test_argument_validation_is_strict():
    for bad in ({"position": "1"}, {"position": float("nan")}, {"position": 1, "x": 2}, {}):
        assert api.parse_request(req(cmd="seek", args=bad))["error"]["code"] == "bad_arguments"
    assert api.parse_request(req(cmd="play", args={"media": ""}))["error"]["code"] == "bad_arguments"
    assert api.parse_request(req(cmd="play", args={"media": "x" * 5000}))["ok"] is False


def test_non_object_and_envelopes():
    assert api.parse_request("hi")["error"]["code"] == "bad_request"
    assert api.ok({"state": "idle"}, 3) == {"v": 1, "id": 3, "ok": True, "result": {"state": "idle"}}
    assert api.error("bad_request", "x")["error"]["status"] == 400


def test_malformed_command_values_return_structured_errors():
    for command in ([], {}, None, True, 1, ["status"], {"cmd": "status"}):
        result = api.parse_request(req(cmd=command))
        assert result["ok"] is False
        assert result["id"] == 7
        assert result["error"]["code"] == "unknown_command"


def test_no_argument_commands_reject_explicit_non_object_args():
    for command in ("status", "pause", "resume", "stop"):
        for args in (None, [], "", 0, True):
            assert api.parse_request(req(cmd=command, args=args))["error"]["code"] == "bad_arguments"
    assert api.parse_request({"v": 1, "cmd": "status"}) == ("status", {}, None)


def test_unrepresentable_numbers_and_nul_media_are_rejected():
    for value in (10**400, -(10**400), float("inf"), float("-inf"), True):
        for command, field in (("seek", "position"), ("volume", "level")):
            result = api.parse_request(req(cmd=command, args={field: value}))
            assert result["error"]["code"] == "bad_arguments"
    for command in ("play", "queue.add"):
        result = api.parse_request(req(cmd=command, args={"media": "film\x00.mp4"}))
        assert result["error"]["code"] == "bad_arguments"
