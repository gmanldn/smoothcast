from urllib.request import Request, urlopen
from unittest import mock

import growing_file
import growing_http
import paths
import streamer


def test_early_upload_uses_readable_growing_range_input_for_hls(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    upload_root = tmp_path / paths.APP_DIR / "portal-uploads"
    upload_root.mkdir(parents=True)
    media_path = upload_root / "movie.mp4"
    source = growing_file.Growing(str(media_path), 12, "upload")
    source.append(b"prefix", 0, "upload")
    growing_http.register(media_path, source)

    try:
        input_url = growing_http.input_for(media_path)
        request = Request(input_url, headers={"Range": "bytes=0-5"})
        with urlopen(request, timeout=2) as response:
            assert response.status == 206
            assert response.read() == b"prefix"
        assert not source.complete

        output_root = tmp_path / "stream"
        output_root.mkdir()
        monkeypatch.setattr(streamer, "ROOT", output_root)
        monkeypatch.setattr(streamer, "FFMPEG_LOG", output_root / "ffmpeg.log")
        monkeypatch.setattr(streamer, "PROGRESS_FILE", output_root / "progress.log")
        monkeypatch.setattr(streamer, "host_ip", lambda *_args: "192.168.1.9")
        monkeypatch.setattr(streamer, "require_compatible_ffmpeg", lambda: (7, 0))
        monkeypatch.setattr(streamer.cache_privacy, "ensure_private_directory", lambda *_args: None)
        monkeypatch.setattr(streamer.media_tools, "resolve_media_tool", lambda _tool: "ffmpeg")
        monkeypatch.setattr(streamer.video_policy, "make_plan",
                            lambda *_args, **_kwargs: streamer.video_policy.EMPTY_PLAN)
        monkeypatch.setattr(streamer.process_priority, "launch_kwargs", lambda _low: {})
        monkeypatch.setattr(streamer.process_priority, "lower", lambda *_args: None)
        monkeypatch.setattr(streamer.font_attachments, "cleanup_fonts", lambda *_args: None)
        monkeypatch.setattr(streamer.castctl, "catt_command", lambda args: ["fake-catt", *args])

        spawned = []

        def fake_popen(command, **_kwargs):
            spawned.append(command)
            return mock.Mock(pid=0, poll=lambda: None)

        monkeypatch.setattr(streamer.subprocess, "Popen", fake_popen)
        session = streamer.Session()
        session.used_software_fallback = True
        monkeypatch.setattr(session, "_filter_args", lambda *_args, **_kwargs: [])
        monkeypatch.setattr(session, "_start_server", lambda *_args, **_kwargs: None)
        monkeypatch.setattr(session, "_start_sampler", lambda: None)
        monkeypatch.setattr(session, "_begin_attempt", lambda *_args: "test")
        monkeypatch.setattr(session, "_end_attempt", lambda *_args: None)
        monkeypatch.setattr(session, "_wait_for_segments", lambda _timeout: True)

        acknowledgements = []

        def acknowledge(device, matches, own_url="", cancel=None):
            assert device == "TV"
            expected_url = f"http://192.168.1.9:{session.port}/{session._playlist_name}"
            assert own_url == expected_url
            assert matches({"player_state": "PLAYING", "content_id": expected_url,
                            "title": "Film"})
            acknowledgements.append(expected_url)

        monkeypatch.setattr(session, "_await_receiver", acknowledge)
        monkeypatch.setattr(streamer, "_save_session", lambda _state: None)

        media = streamer.MediaInfo(
            path=media_path, duration=120, vcodec="h264", acodec="aac",
            pix_fmt="yuv420p", width=1280, height=720, fps=24,
        )
        session.start_transcode(
            media, 0, device="TV", quality="balanced", audio_profile="original",
            subs_file=None, burn_subs=False, title="Film",
        )

        ffmpeg_args = spawned[0]
        assert ffmpeg_args[ffmpeg_args.index("-i") + 1] == input_url
        assert ffmpeg_args[ffmpeg_args.index("-readrate") + 1] == "1"
        assert "-readrate_initial_burst" not in ffmpeg_args
        assert not source.complete
        assert acknowledgements == [session.state.stream_url]

        monkeypatch.setattr(streamer, "clear_session", lambda: None)
        monkeypatch.setattr(streamer, "_terminate", lambda _process: None)
        monkeypatch.setattr(streamer, "_terminate_pid", lambda *_args: None)
        monkeypatch.setattr(session, "_stop_sampler", lambda: None)
        session.stop("TV", send_stop=False)
        assert str(media_path) not in growing_http._INPUT_URLS
    finally:
        growing_http.unregister(media_path)
