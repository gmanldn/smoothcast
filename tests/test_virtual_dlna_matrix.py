"""Virtual device lab: real DLNA client against every existing renderer profile.

These are synthetic capability profiles, not physical model certifications.
All sockets are loopback; no discovery of the host LAN or real receivers.
"""
from itertools import product

import pytest

import dlna
from fake_receivers import FakeDlnaRenderer, allow_loopback


# Explicit independent oracle: adding a fake profile requires an expectation,
# not a silently omitted scenario.
POSITION_DELTA = {
    "default": 0,
    "strict-mime": 0,
    "refuses-head": 0,
    "no-range": 0,
    "no-seek": 0,
    "requires-dlna-headers": 0,
    "closes-after-first-range": 0,
    "nonstandard-position": .5,
}
READ_ONLY = {"GetTransportInfo", "GetPositionInfo", "GetVolume", "GetMute"}


def test_virtual_dlna_matrix_covers_every_profile():
    assert set(POSITION_DELTA) == set(FakeDlnaRenderer.PROFILES)


@pytest.mark.parametrize(
    "profile,rendering,buffering",
    list(product(sorted(POSITION_DELTA), (False, True), (False, True))),
)
def test_virtual_dlna_transport_fault_matrix(profile, rendering, buffering):
    """Real SOAP lifecycle and faults; exact receiver-side command journal."""
    delta = POSITION_DELTA[profile]
    expected = []
    with allow_loopback(), FakeDlnaRenderer(
        profile=profile, rendering_control=rendering, buffer_on_play=buffering,
        duration=60,
    ) as tv:
        renderer = tv.renderer()
        assert renderer.host == "127.0.0.1"
        assert dlna.info(renderer)["player_state"] == "IDLE"
        assert tv.calls and all(name in READ_ONLY for name, _ in tv.calls)
        uri = f"http://127.0.0.1:{tv.port}/synthetic.mp4"
        dlna.set_uri(renderer, uri, "Synthetic & test")
        expected.append("SetAVTransportURI")
        assert tv.uri == uri
        dlna.play(renderer)
        expected.append("Play")
        assert dlna.info(renderer)["player_state"] == (
            "BUFFERING" if buffering else "PLAYING")
        tv.settle()
        tv.advance(12)
        status = dlna.info(renderer)
        assert status["player_state"] == "PLAYING"
        assert status["current_time"] == 12 + delta
        assert status["duration"] == 60
        assert ("volume_level" in status) == rendering

        # A lost status response is not permission for STOP, LOAD or replay.
        before = len(tv.calls)
        tv.drop("GetTransportInfo")
        assert dlna.info(renderer) is None
        assert [name for name, _ in tv.calls[before:]] == ["GetTransportInfo"]
        assert dlna.info(renderer)["player_state"] == "PLAYING"

        tv.fail("Pause", upnp_code=701)
        with pytest.raises(dlna.DlnaError, match="701"):
            dlna.pause(renderer)
        expected.append("Pause")
        assert dlna.info(renderer)["player_state"] == "PLAYING"
        dlna.pause(renderer)
        expected.append("Pause")
        tv.advance(20)
        status = dlna.info(renderer)
        assert (status["player_state"], status["current_time"]) == ("PAUSED", 12 + delta)

        if profile == "no-seek":
            with pytest.raises(dlna.DlnaError, match="710"):
                dlna.seek(renderer, 35)
            expected.append("Seek")
            refused = dlna.info(renderer)
            assert (refused["player_state"], refused["current_time"]) == (
                "PAUSED", 12 + delta,
            )
        else:
            for code, description in (
                (710, "Seek mode not supported"),
                (711, "Illegal seek target"),
            ):
                tv.fail("Seek", upnp_code=code, description=description)
                with pytest.raises(dlna.DlnaError, match=str(code)):
                    dlna.seek(renderer, 35)
                expected.append("Seek")
                refused = dlna.info(renderer)
                assert (refused["player_state"], refused["current_time"]) == (
                    "PAUSED", 12 + delta,
                )
            dlna.seek(renderer, 35)
            expected.append("Seek")
            assert dlna.info(renderer)["current_time"] == 35 + delta

        if rendering:
            dlna.volume(renderer, 55)
            dlna.set_muted(renderer, True)
            expected.extend(("SetVolume", "SetMute"))
            assert dlna.info(renderer)["volume_level"] == .55
            assert tv.muted is True
        else:
            with pytest.raises(dlna.DlnaError):
                dlna.volume(renderer, 55)
            assert "volume_level" not in dlna.info(renderer)
            assert (tv.volume, tv.muted) == (30, False)

        dlna.play(renderer)
        expected.append("Play")
        tv.settle()
        tv.advance(tv.duration - tv.position)
        assert dlna.info(renderer)["player_state"] == "IDLE"
        assert tv.position == 60
        dlna.stop(renderer)
        expected.append("Stop")
        assert tv.state == "STOPPED"
        # Reject *any* extra non-read command, not just a known unsafe subset.
        assert [name for name, _ in tv.calls if name not in READ_ONLY] == expected
        seek_count = 1 if profile == "no-seek" else 3
        assert [args["Target"] for args in tv.calls_of("Seek")] == ["00:00:35"] * seek_count
        assert tv.uri == uri
