"""A superseded session's stop() must not end an HLS server a newer cast adopted (#7480)."""
from types import SimpleNamespace
from unittest import mock

import pytest

import streamer

OLD_TOKEN = "a" * 32
NEW_TOKEN = "b" * 32


def _session(monkeypatch, tmp_path, token, policy_token):
    monkeypatch.setattr(streamer, "ROOT", tmp_path)
    monkeypatch.setattr(streamer.hls_server, "load_policy",
                        lambda _root: SimpleNamespace(token=policy_token))
    monkeypatch.setattr(streamer, "clear_session", lambda: None)
    killed = []
    monkeypatch.setattr(streamer, "_terminate_all",
                        lambda *procs: killed.extend(p for p in procs if p is not None))
    session = streamer.Session()
    session._playlist_name = f"movie-{token}.m3u8"
    session.server = mock.Mock(pid=1234)
    return session, killed


def test_superseded_stop_leaves_the_adopted_server_running(monkeypatch, tmp_path):
    session, killed = _session(monkeypatch, tmp_path, OLD_TOKEN, NEW_TOKEN)
    server = session.server
    session.stop("TV", send_stop=False)
    assert server not in killed


def test_current_stop_still_ends_its_own_server(monkeypatch, tmp_path):
    session, killed = _session(monkeypatch, tmp_path, OLD_TOKEN, OLD_TOKEN)
    server = session.server
    session.stop("TV", send_stop=False)
    assert server in killed


def cleanup_fixture(monkeypatch, tmp_path, *, legacy=False, transition=False):
    """Real stop, fake process termination; no real receiver or subprocess."""
    policy = SimpleNamespace(token=OLD_TOKEN if transition else NEW_TOKEN)
    session, killed = _session(monkeypatch, tmp_path, OLD_TOKEN, policy.token)
    monkeypatch.setattr(streamer.hls_server, "load_policy", lambda root: policy)
    saved = tmp_path / "session.json"
    monkeypatch.setattr(streamer, "SESSION_FILE", saved)
    monkeypatch.setattr(streamer, "clear_session", lambda: saved.unlink(missing_ok=True))
    session._playlist_name = streamer.HLS_NAME if legacy else f"movie-{OLD_TOKEN}-fmp4.m3u8"
    session._segment_pattern = streamer.SEGMENT_GLOB if legacy else f"segment-{OLD_TOKEN}-*.m4s"
    session._init_name = "" if legacy else f"init-{OLD_TOKEN}.mp4"
    shared = [saved, tmp_path / "receiver_subs.srt",
              *(tmp_path / f"burned_subs{ext}" for ext in streamer.SUBTITLE_EXTS)]
    replacement = [tmp_path / f"movie-{NEW_TOKEN}.m3u8",
                   tmp_path / f"segment-{NEW_TOKEN}-00001.ts",
                   tmp_path / f"init-{NEW_TOKEN}.mp4",
                   tmp_path / streamer.hls_server.POLICY_NAME]
    retired = [tmp_path / session._playlist_name]
    if not legacy:
        retired += [tmp_path / f"segment-{OLD_TOKEN}-00001.m4s",
                    tmp_path / session._init_name]
    for path in shared + replacement + retired:
        path.write_bytes(b"fixture")
    if transition:
        def terminate(*procs):
            killed.extend(p for p in procs if p is not None)
            policy.token = NEW_TOKEN
        monkeypatch.setattr(streamer, "_terminate_all", terminate)
    return session, killed, shared, replacement, retired


@pytest.mark.parametrize("legacy,transition", [(False, False), (True, False), (False, True)])
def test_old_stop_preserves_replacement_state_and_subtitles(monkeypatch, tmp_path, legacy, transition):
    session, killed, shared, replacement, retired = cleanup_fixture(
        monkeypatch, tmp_path, legacy=legacy, transition=transition)
    server = session.server
    session.stop("TV", send_stop=False)
    assert all(path.read_bytes() == b"fixture" for path in shared + replacement)
    assert all(not path.exists() for path in retired)
    if not transition:
        assert server not in killed
    assert session.server is None


def test_current_stop_still_clears_shared_session_and_subtitles(monkeypatch, tmp_path):
    session, _, shared, _, retired = cleanup_fixture(monkeypatch, tmp_path)
    monkeypatch.setattr(streamer.hls_server, "load_policy",
                        lambda root: SimpleNamespace(token=OLD_TOKEN))
    session.stop("TV", send_stop=False)
    assert all(not path.exists() for path in shared + retired)
    assert not (tmp_path / streamer.hls_server.POLICY_NAME).exists()
