import hw_port as hp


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
