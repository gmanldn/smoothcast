import hw_port as hp
from unittest import mock


def _start_transcode_with_stall_record(monkeypatch, root, recorded_node, segment_results):
    """Drive the real entry point with headless fakes and a fixed render node.

    Returns ``(session, launches)`` where ``launches`` is the argv of every
    FFmpeg/caster subprocess in start order, so a test can assert the encoder
    that was actually started and how many attempts it took. ``segment_results``
    is the ``_wait_for_segments`` outcome per encoder attempt.
    """
    import hw_encoder_state
    import streamer

    node = "/dev/dri/renderD128"
    port = hp.Vaapi(nodes=lambda: [node], platform="linux")
    port.available()
    monkeypatch.setattr(streamer.Session, "_vaapi_port", staticmethod(lambda: port))
    if recorded_node is not None:
        hw_encoder_state.record_failure(root / hw_encoder_state.STATE_NAME,
                                        hw_encoder_state.current_key(recorded_node))

    media = streamer.MediaInfo(path=root / "movie.mp4", duration=120.0)
    session = streamer.Session()
    session.used_software_fallback = False  # a VAAPI-capable (Linux) host
    proc = mock.MagicMock()
    proc.pid = 12345
    proc.poll.return_value = None  # a hardware encoder that hangs, never exits
    launches = []

    def popen(args, **kwargs):
        launches.append(list(args))
        return proc

    with mock.patch.object(streamer, "ROOT", root), \
         mock.patch.object(streamer, "FFMPEG_LOG", root / "ffmpeg.log"), \
         mock.patch.object(streamer, "PROGRESS_FILE", root / "progress.log"), \
         mock.patch.object(streamer, "host_ip", return_value="192.168.1.23"), \
         mock.patch.object(streamer, "require_compatible_ffmpeg", return_value=(7, 0)), \
         mock.patch.object(session, "_start_server"), \
         mock.patch.object(session, "_wait_for_segments", side_effect=segment_results), \
         mock.patch.object(streamer, "_terminate"), \
         mock.patch.object(streamer, "_save_session"), \
         mock.patch.object(streamer.time, "sleep"), \
         mock.patch.object(session, "_await_receiver"), \
         mock.patch.object(streamer.subprocess, "Popen", side_effect=popen):
        session.start_transcode(
            media, 45.0, device="TV", device_ip="192.168.1.42",
            quality="balanced", audio_profile="original",
            subs_file=None, burn_subs=False, title="Film", speed=1.5, rotation=90,
        )
    return session, launches


def test_known_bad_vaapi_skips_hardware_and_goes_straight_to_software(monkeypatch, tmp_path):
    # A stall already recorded for this exact render node must not be retired:
    # the very next cast starts on the software fallback, not VAAPI.
    session, launches = _start_transcode_with_stall_record(
        monkeypatch, tmp_path, "/dev/dri/renderD128", [True])

    assert "-hwaccel" not in launches[0]
    assert "libx264" in launches[0]
    assert len(launches) == 2  # software encoder + caster, no wasted VAAPI attempt
    assert session.used_software_fallback
    assert "previously stalled" in session._hardware_fallback_reason


def test_another_render_node_stays_eligible_after_an_unrelated_stall(monkeypatch, tmp_path):
    # A record for a different device/profile must not disable this node: the
    # first attempt still selects hardware (and only then falls back on stall).
    _session, launches = _start_transcode_with_stall_record(
        monkeypatch, tmp_path, "/dev/dri/renderD999", [False, True])

    assert "-hwaccel" in launches[0]
    assert "libx264" in launches[1]
    assert "-hwaccel" not in launches[1]
    assert len(launches) == 3  # VAAPI attempt, software fallback, caster


def test_vaapi_uses_probed_node_not_a_fixed_path():
    v = hp.Vaapi(nodes=lambda: ["/dev/dri/renderD129"], platform="linux")
    assert v.available()[0]
    assert "/dev/dri/renderD129" in v.input_args() and v.encoder() == "h264_vaapi"


def test_vaapi_unavailable_off_linux_and_without_nodes():
    assert "Linux-only" in hp.Vaapi(platform="win32").available()[1]
    assert "no /dev/dri" in hp.Vaapi(nodes=lambda: [], platform="linux").available()[1]


def test_select_degrades_to_next_ranked_with_visible_reasons():
    ranked = [hp.Vaapi(nodes=lambda: [], platform="linux"),
              hp.Nvenc(has_encoder=lambda n: n == "h264_nvenc")]
    sel = hp.select(ranked)
    assert sel.chosen.name == "nvenc" and sel.skipped[0][0] == "vaapi"


def test_nothing_available_gives_software_with_reasons_and_probe_errors_are_contained():
    class Boom(hp.Fake):
        def available(self):
            raise RuntimeError("driver crashed")
    sel = hp.select([Boom(name="boom"), hp.Fake(name="f", ok=False, why="nope")])
    assert sel.chosen is None
    assert "boom: probe failed" in sel.reason and "f: nope" in sel.reason


def test_contract_every_backend_has_the_port_surface():
    for b in (hp.Vaapi(), hp.Nvenc(), hp.Qsv(), hp.VideoToolbox(), hp.Fake()):
        assert isinstance(b.name, str) and isinstance(b.input_args(), list) and b.encoder()


def test_qsv_and_videotoolbox_are_platform_gated_and_probe_ffmpeg():
    def has(n):
        return n in ("h264_qsv", "h264_videotoolbox")
    assert hp.Qsv(has_encoder=has, platform="win32").available()[0]
    assert "not available on macOS" in hp.Qsv(has_encoder=has, platform="darwin").available()[1]
    assert "no h264_qsv" in hp.Qsv(platform="linux").available()[1]
    assert hp.VideoToolbox(has_encoder=has, platform="darwin").available()[0]
    assert "macOS-only" in hp.VideoToolbox(has_encoder=has, platform="linux").available()[1]
    sel = hp.select([hp.VideoToolbox(has_encoder=has, platform="linux"), hp.Qsv(has_encoder=has, platform="linux")])
    assert sel.chosen.name == "qsv" and sel.skipped[0][0] == "videotoolbox"


def test_streamer_hwaccel_args_follow_probed_node(monkeypatch):
    import streamer
    monkeypatch.setattr(__import__("render_nodes"), "render_nodes", lambda *a: ["/dev/dri/renderD129"])
    # Probing render nodes is Linux-only; keep the real probe but pin the platform.
    real_available = streamer.hw_port.Vaapi.available

    def available(self):
        self.platform = "linux"
        return real_available(self)

    monkeypatch.setattr(streamer.hw_port.Vaapi, "available", available)
    session = streamer.Session(port=8768)
    args = session._hwaccel_args(False)
    assert "/dev/dri/renderD129" in args and "/dev/dri/renderD128" not in args
    assert session._hwaccel_args(True) == []
    assert not hasattr(streamer, "VAAPI_PATH")


def test_streamer_routes_selected_backend_through_port(monkeypatch):
    import streamer

    backend = hp.Fake(name="injected", ok=True)
    selected = []
    monkeypatch.setattr(streamer.Session, "_vaapi_port", staticmethod(lambda: backend))
    monkeypatch.setattr(streamer.hw_port, "select",
                        lambda ranked: selected.extend(ranked) or hp.Selection(ranked[0]))
    session = streamer.Session(port=8769)

    result = session._select_hardware()
    assert selected == [backend]
    assert result.chosen is backend
    assert session._hwaccel_args(False, result.chosen) == ["-fake"]
    assert "fake_enc" in session._codec_args("balanced", False, result.chosen.encoder())


def test_streamer_records_port_fallback_reason(monkeypatch):
    import streamer

    unavailable = hp.Fake(name="gpu", ok=False, why="driver unavailable")
    monkeypatch.setattr(streamer.Session, "_vaapi_port", staticmethod(lambda: unavailable))
    session = streamer.Session(port=8770)
    selection = session._select_hardware()

    assert selection.chosen is None
    assert "gpu: driver unavailable" in selection.reason
    assert session._hwaccel_args(True, selection.chosen) == []
    assert "libx264" in session._codec_args("balanced", True)
    session._hardware_fallback_reason = selection.reason
    assert "gpu: driver unavailable" in session._begin_attempt([], True)


def test_nonlinux_session_consults_the_port_and_keeps_software_reason(monkeypatch):
    import streamer

    for system, platform in (("Windows", "win32"), ("Darwin", "darwin")):
        monkeypatch.setattr(streamer.platform, "system", lambda system=system: system)
        session = streamer.Session()
        assert not session.used_software_fallback  # do not bypass backend diagnostics
        backend = hp.Vaapi(platform=platform)
        monkeypatch.setattr(streamer.Session, "_vaapi_port", staticmethod(lambda backend=backend: backend))
        selection = session._select_hardware()
        assert selection.chosen is None
        assert platform in selection.reason or "Linux-only" in selection.reason
        session.used_software_fallback = True
        session._hardware_fallback_reason = selection.reason
        assert selection.reason in session._begin_attempt([], True)
