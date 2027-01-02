"""Play a file held only on another computer, and lose that computer (#9319).

Real daemons on loopback behind the fault proxy. Node A (0) has the receiver, B (1)
holds the film. The house copy A makes beside playback is stalled in the proxy, so
A never owns the file and every byte played came over the link. ``SC_MESH_SEED``
picks the proxy's pattern.
"""
from __future__ import annotations

import http.client
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mesh_cluster
from media_corpus import corpus_maker

pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux loopback aliases")]

SEED = int(os.environ.get("SC_MESH_SEED", "0"))
FIXTURE = "h264_high40_1080p30_aac.mp4"
TITLE = "Bravo Film"
SECONDS = 120
LOSS_WITHIN_S = 10.0            # data/mesh_basics.yml: loss, after a crash
SEGMENT_S = 2.0                 # streamer.HLS_SEGMENT_SECONDS
NS_MEDIA = "urn:x-cast:com.google.cast.media"
SILENT_LOSS_WITHIN_S = 22.0     # an only holder that may yet answer: three full reads and a reconnect
STALL_AT = 1024 * 1024          # above a playback block (256 KiB), so only the whole copy is held


@pytest.fixture(scope="module")
def film(tmp_path_factory) -> Path:
    """The corpus fixture, repeated without re-encoding to outlast every case."""
    if not (mesh_cluster.shutil.which("ffmpeg") and mesh_cluster.shutil.which("ffprobe")):
        pytest.skip("needs ffmpeg to make media")
    directory = tmp_path_factory.mktemp("film")
    entry, = corpus_maker.generate(directory, only={FIXTURE})["files"]
    if not entry["generated"]:
        pytest.skip(f"media fixture unavailable: FFmpeg could not make the film: {entry['reason']}")
    path = directory / f"{TITLE}.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-stream_loop", "-1", "-i", str(directory / FIXTURE),
                    "-c", "copy", "-t", str(SECONDS), str(path)], check=True, timeout=60)
    assert path.stat().st_size > 2 * STALL_AT
    return path


def start(cluster, film: Path, holders=(1,)) -> None:
    receiver = cluster.nodes[0].receiver
    receiver.follow_live, receiver.fetch_timeout = True, 10.0
    cluster.wait_listed(len(cluster.nodes))
    for holder in holders:
        cluster.proxy.stall((0, holder), STALL_AT)
        cluster.add_file(holder, film)
    mesh_cluster.wait_for(
        lambda: len({origin for origin, title, _key in cluster.shared_items(0) if title == TITLE}) == len(holders),
        "A never listed the film on every holder", 40)


def state(cluster) -> dict:
    time.sleep(0.25)            # the room paces reads at four a second
    return cluster.nodes[0].client.state()


def cast(cluster) -> float:
    """Play the film from A on A's receiver; returns when it was asked."""
    room = cluster.nodes[0].client
    key, = {key for _origin, title, key in cluster.shared_items(0) if title == TITLE}
    target = room.device_target(wait=30)
    asked = time.monotonic()
    reply = room.queue_edit("play_key", key=key, cast_target=target)
    assert "Mesh playback" in str(reply), reply
    return asked


def segments(cluster) -> list[tuple[float, float]]:
    return list(cluster.nodes[0].receiver.segments_played)


def loads(cluster) -> int:
    return sum(ns == NS_MEDIA and data.get("type") == "LOAD" for ns, data in cluster.nodes[0].receiver.calls)


def why(cluster) -> str:
    node = cluster.nodes[0]
    return mesh_cluster.e2e.describe_failure(node.sandbox, node.proc, node.receiver)


def playing(cluster, asked: float, timeout: float = 60) -> None:
    mesh_cluster.wait_for(lambda: len(segments(cluster)) >= 2 and state(cluster)["state"] == "PLAYING",
                          "never reached Playing", timeout)
    print(f"first segment after {segments(cluster)[0][0] - asked:.2f} s, Playing by {time.monotonic() - asked:.2f} s")


def served(cluster, holder: int) -> int:
    return cluster.proxy.sent[0, holder]


def decoder(cluster) -> tuple[int, str]:
    """The pid of A's film encoder and the private relay URL it reads."""
    for line in mesh_cluster.e2e.live_processes(cluster.nodes[0].sandbox.root):
        pid = int(line.split()[0])
        try:
            argv = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace").split("\0")
        except OSError:
            continue
        if "-readrate" in argv:
            return pid, next(arg for arg in argv if re.fullmatch(r"http://127\.0\.0\.1:\d+/[\w-]{20,}", arg))
    raise AssertionError(f"no encoder reads the film: {why(cluster)}")


def relay_status(url: str) -> int:
    parts = urlsplit(url)
    conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=5)
    try:
        conn.request("HEAD", parts.path)
        return conn.getresponse().status
    finally:
        conn.close()


def released(cluster, reading: tuple[int, str]) -> None:
    """The encoder has gone, nothing of FFmpeg is left, and the relay refuses its URL."""
    pid, url = reading

    def ffmpeg() -> list[str]:
        return [line for line in mesh_cluster.e2e.live_processes(cluster.nodes[0].sandbox.root)
                if Path(line.split()[1]).name.startswith("ffmpeg")]
    mesh_cluster.wait_for(lambda: not ffmpeg() and not Path(f"/proc/{pid}").exists(),
                          f"FFmpeg outlived playback: {ffmpeg()}", 15)
    assert relay_status(url) == 404, "the relay still serves the film"


def stop(cluster, reading: tuple[int, str]) -> None:
    cluster.nodes[0].client.action("stop")
    mesh_cluster.wait_for(lambda: state(cluster)["state"] == "IDLE", "Stop left the room playing", 15)
    released(cluster, reading)


def lost(cluster, since: float, within: float = LOSS_WITHIN_S) -> dict:
    """Within the budget: idle, in words that name B, with the TV idle too."""
    said = "smoothcast-computer-b stopped answering, so playback ended. " \
           "Check that it is on and connected, then try again."
    room = mesh_cluster.wait_for(lambda: (now := state(cluster))["last_error"] and now,
                                 "the loss was never reported", within)
    took = time.monotonic() - since
    assert room["last_error"] == said and took <= within, (room["last_error"], took)
    assert room["state"] == "IDLE" and room["active"] is False
    mesh_cluster.wait_for(lambda: cluster.nodes[0].receiver._media_state == "IDLE", "the TV kept playing", 10)
    for _ in range(8):          # and it stays so while the house copy keeps retrying
        now = state(cluster)
        assert (now["state"], now["last_error"]) == ("IDLE", said)
    print(f"loss reported after {took:.2f} s")
    return now


def test_a_film_only_on_another_computer_plays_here(film):
    with mesh_cluster.Cluster(2, seed=SEED) as cluster:
        start(cluster, film)
        playing(cluster, cast(cluster))
        reading, before, count = decoder(cluster), served(cluster, 1), len(segments(cluster))
        assert relay_status(reading[1]) in (200, 206)
        mesh_cluster.wait_for(lambda: len(segments(cluster)) >= count + 3, "segments stopped", 20)
        assert loads(cluster) == 1
        assert served(cluster, 1) > before, "playback did not come from B"
        assert not list(cluster.nodes[0].sandbox.root.glob("cache/*/house/*.mp4")), "A held its own copy"
        stop(cluster, reading)


def test_losing_the_only_holder_stops_with_a_plain_message(film):
    with mesh_cluster.Cluster(2, seed=SEED) as cluster:
        start(cluster, film)
        playing(cluster, cast(cluster))
        reading = decoder(cluster)
        cluster.kill(1)
        lost(cluster, time.monotonic())
        released(cluster, reading)
        assert loads(cluster) == 1


def mesh_reader(cluster) -> tuple[int, str, list[str]] | None:
    """What of FFmpeg reads the other computer's film now: its pid, the private URL and its arguments."""
    for line in mesh_cluster.e2e.live_processes(cluster.nodes[0].sandbox.root):
        pid = int(line.split()[0])
        try:
            argv = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace").split("\0")
        except OSError:
            continue
        url = next((arg for arg in argv if re.fullmatch(r"http://127\.0\.0\.1:\d+/[\w-]{20,}", arg)), None)
        if url and Path(argv[0]).name.startswith("ff"):
            return pid, url, argv
    return None


@pytest.mark.parametrize("stage", ["probe", "encoder"])
def test_stop_while_the_film_is_prepared_starts_nothing(film, stage):
    """Stop in the room before the TV was given the film (#8005)."""
    with mesh_cluster.Cluster(2, seed=SEED) as cluster:
        start(cluster, film)
        room, receiver = cluster.nodes[0].client, cluster.nodes[0].receiver
        room.device_target(wait=30)
        if stage == "probe":                # the first block never arrives: the film cannot even be looked at
            cluster.proxy.stall((0, 1), 32 * 1024)
        cast(cluster)
        tool = "ffprobe" if stage == "probe" else "ffmpeg"
        reading = mesh_cluster.wait_for(
            lambda: (now := mesh_reader(cluster)) and Path(now[2][0]).name == tool
            and (stage == "probe" or "-readrate" in now[2]) and now[:2], f"no {stage} read the film", 30)
        if stage == "encoder":              # it starves before there is anything to give the TV
            cluster.proxy.stall((0, 1), 32 * 1024)
        assert loads(cluster) == 0, "the TV already had the film: this is not the moment under test"

        asked = time.monotonic()
        room.action("stop")
        mesh_cluster.wait_for(lambda: state(cluster)["state"] == "IDLE", "Stop left the room busy", 5)
        released(cluster, reading)
        print(f"{stage}: everything released {time.monotonic() - asked:.2f} s after Stop")

        # The other computer answers again and the copy made beside playback arrives.
        cluster.proxy.release((0, 1))
        mesh_cluster.wait_for(lambda: list(cluster.nodes[0].sandbox.root.glob("cache/*/house/*.mp4")),
                              "the copy never finished", 60)
        for _ in range(12):
            now = state(cluster)
            assert (now["state"], now["last_error"]) == ("IDLE", "")
        assert loads(cluster) == 0 and not segments(cluster) and receiver._media_state == "IDLE"
        assert mesh_reader(cluster) is None

        # Up Next still has the film, and it plays when somebody asks.
        row, = room.queue_ids()
        room.play_queue_item(row)
        playing(cluster, time.monotonic())
        assert loads(cluster) == 1


def test_another_film_plays_at_once_after_a_stop_during_preparation(film):
    """A computer that stopped answering must not hold up the film of this one (#8005)."""
    with mesh_cluster.Cluster(2, seed=SEED) as cluster:
        start(cluster, film)
        room = cluster.nodes[0].client
        own = cluster.nodes[0].sandbox.media / "Own Film.mp4"
        mesh_cluster.shutil.copy(film, own)
        room.device_target(wait=30)
        cluster.proxy.stall((0, 1), 32 * 1024)
        cast(cluster)
        reading = mesh_cluster.wait_for(lambda: mesh_reader(cluster), f"nothing read the film: {why(cluster)}", 30)
        room.action("stop")
        asked = time.monotonic()
        assert cluster.cast(0, own)["ok"]
        playing(cluster, asked, 15)         # the stall is never lifted
        assert loads(cluster) == 1
        assert relay_status(reading[1]) == 404, "the relay still serves the film"
        assert mesh_reader(cluster) is None


def silence(cluster, holder: int, how: str) -> float:
    """Connections to *holder* still open, but no film byte ever comes back."""
    if how == "frozen":
        cluster.freeze(holder)                    # beacons stop too: a computer that hung or slept
    else:
        cluster.proxy.stall((0, holder), 0)       # still listed as present, so only reads can notice
    return time.monotonic()


@pytest.mark.parametrize("how", ["frozen", "listed"])
def test_a_silent_only_holder_stops_with_a_plain_message(film, how):
    with mesh_cluster.Cluster(2, seed=SEED) as cluster:
        start(cluster, film)
        playing(cluster, cast(cluster))
        reading = decoder(cluster)
        lost(cluster, silence(cluster, 1, how), SILENT_LOSS_WITHIN_S)
        released(cluster, reading)
        assert loads(cluster) == 1


@pytest.mark.parametrize("how", ["frozen", "listed"])
def test_an_only_holder_that_answers_after_ten_seconds_keeps_the_film(film, how):
    with mesh_cluster.Cluster(2, seed=SEED) as cluster:
        start(cluster, film)
        playing(cluster, cast(cluster))
        reading = decoder(cluster)
        gone, count, back = silence(cluster, 1, how), len(segments(cluster)), None
        while time.monotonic() < gone + 30:
            if back is None and time.monotonic() >= gone + 10:
                if how == "frozen":
                    cluster.thaw(1)
                else:
                    cluster.proxy.stall((0, 1), STALL_AT)
                back, carried = time.monotonic(), served(cluster, 1)
            now = state(cluster)
            assert now["last_error"] == "" and now["active"], (time.monotonic() - gone, now, why(cluster))
        after = [when for when, _played in segments(cluster)[count:] if when > back]
        assert len(after) >= 5, after
        print(f"{how}: silent for {back - gone:.2f} s, film moving again {after[0] - back:.2f} s later")
        assert served(cluster, 1) > carried
        assert loads(cluster) == 1 and decoder(cluster) == reading, "playback was started again"
        stop(cluster, reading)


@pytest.mark.parametrize("how", ["killed", "frozen", "listed"])
def test_another_copy_takes_over_from_a_lost_or_silent_holder(film, how):
    with mesh_cluster.Cluster(3, seed=SEED) as cluster:
        start(cluster, film, holders=(1, 2))
        playing(cluster, cast(cluster))
        reading = decoder(cluster)
        before = {holder: served(cluster, holder) for holder in (1, 2)}
        mesh_cluster.wait_for(lambda: any(served(cluster, h) > before[h] + STALL_AT for h in (1, 2)),
                              "neither holder serves the film", 30)
        serving = max((1, 2), key=lambda h: served(cluster, h) - before[h])
        spare = 3 - serving
        if how == "killed":
            cluster.kill(serving)
            gone = time.monotonic()
        else:
            gone = silence(cluster, serving, how)
        carried, count = served(cluster, spare), len(segments(cluster))
        positions, shown = [], []
        while time.monotonic() < gone + LOSS_WITHIN_S + 5:
            now = state(cluster)
            assert now["last_error"] == "" and now["active"], now
            positions.append(now["position"])
            shown.append((round(time.monotonic() - gone, 1), round(now["position"], 1), now["state"]))
        times = [when for when, _played in segments(cluster)[count - 1:]] + [time.monotonic()]
        gap = max(b - a for a, b in zip(times, times[1:]))
        print(f"{how}: longest wait for a segment {gap:.2f} s")
        assert gap <= LOSS_WITHIN_S and len(times) >= 5, times
        print(f"{how}: positions shown {shown}")
        print(f"{how}: positions played {[(round(w - gone, 1), p) for w, p in segments(cluster)[count - 1:]]}")
        assert positions[-1] > positions[0]
        # Silence outlasts the TV's buffer. This fake TV then keeps saying Playing at one place, where a
        # real one says Buffering, so the room's clock runs on and is put back; the film itself is not.
        if how == "killed":
            assert all(b >= a - SEGMENT_S for a, b in zip(positions, positions[1:])), positions
        assert served(cluster, spare) > carried + STALL_AT, "the other copy never served the film"
        assert loads(cluster) == 1 and decoder(cluster) == reading, "playback was started again"
        stop(cluster, reading)


def test_a_jump_and_another_film_start_at_full_speed_and_leave_nothing_behind(film):
    """A jump starts the encoder again at the new place; the next film replaces it (#10756)."""
    with mesh_cluster.Cluster(2, seed=SEED) as cluster:
        start(cluster, film)
        room = cluster.nodes[0].client
        playing(cluster, cast(cluster))
        first = decoder(cluster)

        jumped = time.monotonic()
        room.action("seek", value=60)
        mesh_cluster.wait_for(lambda: loads(cluster) == 2, "the jump never reached the TV", 30)
        print(f"the TV had the film again {time.monotonic() - jumped:.2f} s after a jump")
        before = len(segments(cluster))
        mesh_cluster.wait_for(lambda: len(segments(cluster)) > before + 2, "the jump never played", 30)
        second = decoder(cluster)
        argv = Path(f"/proc/{second[0]}/cmdline").read_bytes().decode("utf-8", "replace").split("\0")
        assert float(argv[argv.index("-ss") + 1]) == pytest.approx(60, abs=1)
        assert "-readrate_initial_burst" in argv
        assert second[0] != first[0] and not Path(f"/proc/{first[0]}").exists()
        mesh_cluster.wait_for(lambda: state(cluster)["state"] == "PLAYING" and state(cluster)["position"] >= 60,
                              "the place was lost", 20)

        own = cluster.nodes[0].sandbox.media / "Own Film.mp4"
        mesh_cluster.shutil.copy(film, own)
        assert cluster.cast(0, own)["ok"]
        mesh_cluster.wait_for(lambda: loads(cluster) == 3, "the next film never reached the TV", 30)
        mesh_cluster.wait_for(lambda: not Path(f"/proc/{second[0]}").exists(), "the old encoder stayed", 15)
        for _pid, url in (first, second):
            assert relay_status(url) == 404, "the relay still serves the film"
        cluster.nodes[0].client.action("stop")
        mesh_cluster.wait_for(lambda: state(cluster)["state"] == "IDLE", "Stop left the room playing", 15)


def test_a_link_slower_than_the_film_still_starts_it(film):
    """The encoder asks for the first seconds at full speed; a slow link must not turn that into a failure (#10756)."""
    needs = film.stat().st_size / SECONDS                       # bytes a second
    with mesh_cluster.Cluster(2, seed=SEED) as cluster:
        start(cluster, film)
        cluster.proxy.delay(65536 / (0.7 * needs) * 1000, 0, 1)  # the proxy carries at most 64 KiB, then waits
        before, asked = served(cluster, 1), cast(cluster)
        playing(cluster, asked)
        reading = decoder(cluster)
        count = len(segments(cluster))
        mesh_cluster.wait_for(lambda: len(segments(cluster)) >= count + 3, "the film stopped", 40)
        got = (served(cluster, 1) - before) / (time.monotonic() - asked)
        print(f"the link gave {got / needs:.2f} of the film's own rate")
        assert got < needs, "the link was not slow"
        assert state(cluster)["last_error"] == "" and loads(cluster) == 1 and decoder(cluster) == reading
        cluster.proxy.delay(0, 0, 1)
        stop(cluster, reading)


def test_cast_now_plays_a_film_that_is_being_copied_into_up_next(film):
    """Pressing it used to answer "Already fetching" and play nothing (#10809)."""
    with mesh_cluster.Cluster(2, seed=SEED) as cluster:
        start(cluster, film)
        room = cluster.nodes[0].client
        room.device_target(wait=30)
        key, = {key for _origin, title, key in cluster.shared_items(0) if title == TITLE}
        assert "Copying" in str(room.queue_edit("queue_add_key", key=key))
        playing(cluster, cast(cluster))
        assert loads(cluster) == 1 and len(room.queue_ids()) == 1

        cluster.proxy.release((0, 1))
        mesh_cluster.wait_for(lambda: list(cluster.nodes[0].sandbox.root.glob("cache/*/house/*.mp4")),
                              "the copy never finished", 60)
        for _ in range(8):
            assert state(cluster)["state"] == "PLAYING"
        assert loads(cluster) == 1 and len(room.queue_ids()) == 1
