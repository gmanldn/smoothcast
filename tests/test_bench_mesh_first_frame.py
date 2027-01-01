"""The first-frame timing adds up, and still hooks the daemons it times (#9319)."""
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts" / "ci"), str(ROOT / "tests")]
import bench_mesh_first_frame as bench
import mesh_cluster


def test_the_stages_follow_each_other_and_add_up_to_the_total():
    names = ["asked"] + [end for _start, end in bench.STAGES.values()]
    marks = {name: index ** 2 / 10 for index, name in enumerate(names)}
    found = bench.split(marks)
    total = found.pop("total")
    assert total == pytest.approx(8.1) and sum(found.values()) == pytest.approx(total)
    assert list(found) == list(bench.STAGES)


def test_p95_is_a_measured_value_and_the_first_play_is_kept_apart():
    assert bench.percentile([float(n) for n in range(20, 0, -1)], 0.95) == 19.0
    plays = [{"arm": "mesh", "first_bytes": value / 10, "stages": {"total": value}} for value in (9.0, 1.0, 2.0, 3.0)]
    summary = bench.summarise(plays)["mesh"]
    assert summary["first_play_s"] == 9.0
    assert summary["stages_s"]["total"] == {"n": 3, "min": 1.0, "median": 2.0, "p95": 3.0, "max": 3.0}
    assert summary["first_bytes_s"]["median"] == 0.2


def test_the_hooks_fit_the_cluster_driver_and_the_product_still_has_every_step():
    assert mesh_cluster.DRIVER.count("import sc_core_daemon\n") == 1
    compile(mesh_cluster.DRIVER.replace("import sc_core_daemon\n", bench.HOOKS), "driver", "exec")
    import cast_receiver_port
    import mesh_playback_source
    import streamer
    for owner, names in ((cast_receiver_port.CastReceiverPort, ("_load_entry", "_load")),
                         (streamer, ("ffprobe", "ffprobe_mesh")),
                         (streamer.Session, ("_phase", "_first_segments_ready")),
                         (mesh_playback_source.MeshPlaybackSource, ("_get",))):
        assert all(callable(getattr(owner, name, None)) for name in names)
