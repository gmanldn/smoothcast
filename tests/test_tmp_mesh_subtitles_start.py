"""Temporary proof for #10756, never to be merged: the same film and setting, from this computer and from another."""
from test_mesh_subtitles_end_to_end import film, film_without, local_encoder, mesh_cluster, play  # noqa: F401


def ask_for_embedded(cluster):
    import json
    config = cluster.nodes[0].sandbox.root / "config" / mesh_cluster.e2e.paths.APP_DIR / "config.json"
    data = json.loads(config.read_text())
    data["subs"] = "embedded"
    config.write_text(json.dumps(data))


def test_from_this_computer(film):
    with mesh_cluster.Cluster(2, deferred=(0,)) as cluster:
        ask_for_embedded(cluster)
        cluster.start(0)
        own = cluster.nodes[0].sandbox.media / "Own Film.mkv"
        mesh_cluster.shutil.copy(film, own)
        cluster.nodes[0].client.device_target(wait=30)
        cluster.nodes[0].receiver.follow_live = True
        assert cluster.cast(0, own)["accepted"]
        assert mesh_cluster.wait_for(lambda: local_encoder(cluster), "no encoder", 30).count("subtitles=") == 1


def test_from_another_computer(film):
    with mesh_cluster.Cluster(2, deferred=(0,)) as cluster:
        ask_for_embedded(cluster)
        cluster.start(0)
        play.start(cluster, film)
        play.playing(cluster, play.cast(cluster))
        assert "subtitles=" in local_encoder(cluster), "the film from another computer started without its subtitles"
