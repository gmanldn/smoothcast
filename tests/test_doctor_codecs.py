import subprocess
from types import SimpleNamespace

import doctor_codecs as codecs


def test_codec_flags_distinguish_input_from_output_and_headers():
    listing = " D..... = Decoding supported\n DEV.LS h264 AVC\n .EA.L. aac AAC\n D.S... ass ASS\n"
    assert codecs.parse_input_codecs(listing) == {"h264", "ass"}
    assert codecs.parse_input_codecs(" D..... = Decoding supported\n") is None
    assert codecs.parse_input_codecs(" .EA.L. aac AAC\n") == set()


def test_check_uses_selected_binary_and_warns_on_missing_decoder():
    def run(cmd, **kwargs):
        assert cmd == ["/selected/ffmpeg", "-hide_banner", "-codecs"]
        assert kwargs["timeout"] == 5
        return SimpleNamespace(returncode=0, stdout=" D.V.LS h264 AVC\n .EA.L. aac AAC\n")
    result = codecs.check(lambda name: "/selected/ffmpeg", run)
    assert result.status == "warn" and "aac" in result.detail
    assert "h264" not in result.detail
    # #8200: remediation names the next lossless rung from the fallback ladder.
    assert "remux (lossless)" in str(result)


def test_complete_advertisement_is_not_playback_certification():
    listing = "\n".join(f" D.V... {name} sample" for name in codecs.REQUIRED_INPUT_CODECS)
    result = codecs.check(lambda name: "/selected", lambda *a, **k: SimpleNamespace(returncode=0, stdout=listing))
    assert result.status == "pass" and "playback not verified" in result.detail


def test_unavailable_inventory_is_not_a_pass():
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("ffmpeg", 5)
    assert codecs.check(lambda name: None, timeout).status == "warn"
    assert codecs.check(lambda name: "/selected", timeout).status == "warn"
    for code, stdout in ((1, " D.V... h264 AVC"), (0, "malformed")):
        result = codecs.check(lambda name: "/selected",
                              lambda *a, code=code, stdout=stdout, **k: SimpleNamespace(
                                  returncode=code, stdout=stdout))
        assert result.status == "warn" and "unavailable" in result.detail
