"""A superseded session's stop() must not end an HLS server a newer cast adopted (#7480)."""
from types import SimpleNamespace
from unittest import mock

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
