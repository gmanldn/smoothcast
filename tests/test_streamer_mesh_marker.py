import pytest

import streamer
from mesh_playback_source import MeshPlaybackSource


def test_marker_identifies_only_mesh_sources():
    assert MeshPlaybackSource.is_mesh_source is True
    assert streamer._is_mesh_source(object()) is False
    assert streamer._is_mesh_source(None) is False

    class Fake:
        is_mesh_source = "yes"

    assert streamer._is_mesh_source(Fake()) is False


def test_ffprobe_mesh_refuses_a_non_mesh_object():
    class Closable:
        closed = False

        def close(self):
            self.closed = True

    with pytest.raises(TypeError):
        streamer.ffprobe_mesh(Closable(), "movie.mp4")
