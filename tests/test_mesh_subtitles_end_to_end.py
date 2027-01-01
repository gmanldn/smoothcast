"""The subtitles inside a film that only another computer holds (#10756).

Real daemons on loopback, as in ``test_mesh_play_end_to_end``. The copy this computer
makes beside playback is held back until the film is on the TV, then let through.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mesh_cluster
import test_mesh_play_end_to_end as play

pytestmark = play.pytestmark
SEED = int(os.environ.get("SC_MESH_SEED", "0"))
film_without = play.film


@pytest.fixture(scope="module")
def film(film_without, tmp_path_factory) -> Path:
    """The same film with a text track in it."""
    directory = tmp_path_factory.mktemp("subtitled")
    words = directory / "words.srt"
    words.write_text("".join(f"{n + 1}\n00:{n // 60:02}:{n % 60:02},000 --> 00:{n // 60:02}:{n % 60:02},900\nLine {n}\n\n"
                             for n in range(play.SECONDS - 1)), encoding="utf-8")
    path = directory / f"{play.TITLE}.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(film_without), "-i", str(words), "-map", "0:v", "-map", "0:a",
                    "-map", "1:0", "-c", "copy", "-c:s", "srt", "-metadata:s:s:0", "language=eng", str(path)],
                   check=True, timeout=60)
    return path


def encoder(cluster) -> str:
    pid, _url = reading = play.decoder(cluster)
    assert reading
    return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")


def local_encoder(cluster) -> str:
    for line in mesh_cluster.e2e.live_processes(cluster.nodes[0].sandbox.root):
        try:
            argv = Path(f"/proc/{line.split()[0]}/cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        if "-readrate" in argv:
            return argv
    return ""


def test_the_subtitles_can_be_chosen_once_the_copy_is_here(film):
    with mesh_cluster.Cluster(2, seed=SEED) as cluster:
        play.start(cluster, film)
        play.playing(cluster, play.cast(cluster))
        assert "subtitles=" not in encoder(cluster)
        assert not play.state(cluster).get("subtitle_tracks"), "offered before it could be drawn"

        cluster.proxy.release((0, 1))
        tracks = mesh_cluster.wait_for(lambda: play.state(cluster).get("subtitle_tracks"),
                                       f"the film's own subtitles were never offered: {play.why(cluster)}", 30)
        assert play.loads(cluster) == 1, "the film must go on by itself until somebody chooses"
        chosen = next(row for row in tracks if "off" not in row["label"].lower())
        cluster.nodes[0].client.action("subtitle_track", track_id=chosen["id"])
        mesh_cluster.wait_for(lambda: "subtitles=" in local_encoder(cluster),
                              f"the film was not started again with them: {play.why(cluster)}", 30)
        mesh_cluster.wait_for(lambda: play.loads(cluster) == 2 and (now := play.state(cluster))["state"] == "PLAYING"
                              and now["selected_subtitle_track"] != "" and now["position"] > 0,
                              "it did not go on playing", 30)
        assert play.state(cluster)["last_error"] == ""
