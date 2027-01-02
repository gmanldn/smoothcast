"""The subtitles inside a film that only another computer holds (#10756).

Real daemons on loopback, as in ``test_mesh_play_end_to_end``. The copy this computer
makes beside playback is held back until the film is on the TV, then let through.
"""
from __future__ import annotations

import json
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


def selectable(now: dict) -> list[dict]:
    """The subtitles somebody could pick in the room now."""
    return [row for row in now.get("subtitle_tracks") or [] if row["available"] and "off" not in row["label"].lower()]


def test_the_subtitles_can_be_chosen_once_the_copy_is_here(film):
    with mesh_cluster.Cluster(2, seed=SEED) as cluster:
        play.start(cluster, film)
        play.playing(cluster, play.cast(cluster))
        assert "subtitles=" not in encoder(cluster)
        now = play.state(cluster)
        assert not selectable(now), "offered before it could be drawn"
        assert "once the whole film has been copied" in now.get("subtitle_note", ""), "the page does not say when they come"

        cluster.proxy.release((0, 1))
        tracks = mesh_cluster.wait_for(lambda: selectable(now := play.state(cluster)) and now["subtitle_tracks"],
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


def test_a_subtitle_file_beside_the_film_there_can_be_chosen_here(film_without, tmp_path):
    """One that is not UTF-8. It keeps its delay after a skip, and the film does not need the other computer any more."""
    words = tmp_path / f"{play.TITLE}.fr.srt"
    words.write_bytes("".join(f"{n + 1}\n00:{n // 60:02}:{n % 60:02},000 --> 00:{n // 60:02}:{n % 60:02},900\nLa forêt {n}\n\n"
                              for n in range(play.SECONDS - 1)).encode("cp1252"))
    with mesh_cluster.Cluster(2, seed=SEED) as cluster:
        cluster.add_file(1, words)
        play.start(cluster, film_without)
        play.playing(cluster, play.cast(cluster))
        now = mesh_cluster.wait_for(lambda: (now := play.state(cluster)).get("subtitle_tracks") and now,
                                    f"the page never named it: {play.why(cluster)}", 20)
        assert not selectable(now) and [row["label"] for row in now["subtitle_tracks"]][1:] == ["File: French"]
        assert "once the whole film has been copied" in now["subtitle_note"]

        cluster.proxy.release((0, 1))
        chosen, = mesh_cluster.wait_for(lambda: selectable(play.state(cluster)),
                                        f"it could never be chosen: {play.why(cluster)}", 30)
        assert play.loads(cluster) == 1, "the film must go on by itself until somebody chooses"
        room = cluster.nodes[0].client

        def again(loads: int) -> None:
            mesh_cluster.wait_for(lambda: play.loads(cluster) == loads and "subtitles=" in local_encoder(cluster)
                                  and (now := play.state(cluster))["state"] == "PLAYING" and now["position"] > 0,
                                  f"it did not go on with them: {play.why(cluster)}", 30)
        room.action("subtitle_track", track_id=chosen["id"])
        again(2)
        cluster.kill(1)
        room.action("subtitle_delay", value=1)
        again(3)
        room.action("seek", value=60)
        again(4)
        now = play.state(cluster)
        assert now["subtitle_info"]["showing"] == "File: French" and now["last_error"] == ""
        assert words.name not in cluster.nodes[0].log()


@pytest.fixture(scope="module")
def picture_film(tmp_path_factory) -> Path:
    """A film with DVD picture subtitles."""
    directory = tmp_path_factory.mktemp("pictures")
    name = "h264_dvd_bitmap_subs.mkv"
    entry, = play.corpus_maker.generate(directory, only={name})["files"]
    if not entry["generated"]:
        pytest.skip(f"media fixture unavailable: FFmpeg could not make the film: {entry['reason']}")
    path = directory / f"{play.TITLE}.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-stream_loop", "-1", "-i", str(directory / name), "-map", "0",
                    "-c", "copy", "-t", str(play.SECONDS), str(path)], check=True, timeout=60)
    assert path.stat().st_size > 2 * play.STALL_AT
    return path


def ask_for_the_films_own(cluster) -> None:
    """Start the first computer with the saved setting "embedded"."""
    config = cluster.nodes[0].sandbox.root / "config" / mesh_cluster.e2e.paths.APP_DIR / "config.json"
    config.write_text(json.dumps({**json.loads(config.read_text("utf-8")), "subs": "embedded"}), encoding="utf-8")
    cluster.start(0)


def test_picture_subtitles_are_there_from_the_start_when_the_setting_asks(picture_film):
    with mesh_cluster.Cluster(2, seed=SEED, deferred=(0,)) as cluster:
        ask_for_the_films_own(cluster)
        play.start(cluster, picture_film)
        play.playing(cluster, play.cast(cluster))
        drawn = encoder(cluster)
        assert "[0:s:0]" in drawn and "overlay=" in drawn
        now = play.state(cluster)
        assert now["subtitle_info"]["state"] == "on" and play.loads(cluster) == 1
        assert not list(cluster.nodes[0].sandbox.root.glob("cache/*/house/*.mkv")), "this computer had its own copy"

        reading = play.decoder(cluster)
        cluster.nodes[0].client.action("subtitle_track", track_id="off")
        mesh_cluster.wait_for(lambda: play.loads(cluster) == 2 and "overlay=" not in local_encoder(cluster)
                              and play.state(cluster)["state"] == "PLAYING", "they were not turned off", 30)
        assert play.relay_status(reading[1]) == 404
        play.stop(cluster, play.decoder(cluster))


@pytest.mark.parametrize("how", ["killed", "silent"])
def test_a_holder_that_goes_away_while_they_are_prepared_ends_the_start(picture_film, how):
    with mesh_cluster.Cluster(2, seed=SEED, deferred=(0,)) as cluster:
        ask_for_the_films_own(cluster)
        play.start(cluster, picture_film)
        cluster.nodes[0].client.device_target(wait=30)
        play.cast(cluster)
        mesh_cluster.wait_for(lambda: "overlay=" in local_encoder(cluster), f"no encoder: {play.why(cluster)}", 30)
        reading = play.decoder(cluster)
        if how == "killed":
            cluster.kill(1)
        else:
            cluster.proxy.stall((0, 1), 0)
        gone = mesh_cluster.time.monotonic()
        assert play.loads(cluster) == 0, "the TV already had the film: this is not the moment under test"
        now = mesh_cluster.wait_for(lambda: (room := play.state(cluster))["last_error"] and room,
                                    f"the start never ended: {play.why(cluster)}", 60)
        print(f"{how}: ended after {mesh_cluster.time.monotonic() - gone:.1f} s: {now['last_error']}")
        assert now["state"] == "IDLE" and play.loads(cluster) == 0
        play.released(cluster, reading)
        if how == "silent":
            cluster.proxy.release((0, 1))               # back again: nothing may start by itself
        for _ in range(8):
            assert play.state(cluster)["state"] == "IDLE"
        assert play.loads(cluster) == 0 and local_encoder(cluster) == ""
