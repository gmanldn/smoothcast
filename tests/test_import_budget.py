"""#463: the startup import gate and the deferrals it protects."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import import_budget as ib

LOG = """import time: self [us] | cumulative | imported package
import time:       100 |        100 |       json
import time:      9000 |      45000 |       zeroconf
import time:       500 |      46000 |     peer_discovery
import time:       300 |      50000 |   headless_portal
import time:       200 |      52000 | sc_core_daemon
"""


def rows():
    return ib.parse(LOG)


def test_parse_reads_depth_and_cumulative_time():
    parsed = rows()
    assert parsed[-1] == (200, 52000, 0, "sc_core_daemon")
    assert [r[2] for r in parsed] == [3, 3, 2, 1, 0]


def test_a_denylisted_import_is_reported_with_who_imported_it():
    report = ib.evaluate(rows())
    assert report["import_ms"] == 52.0 and report["modules"] == 5
    (problem,) = report["problems"]
    assert "zeroconf is imported at startup (zeroconf <- peer_discovery <- headless_portal <- sc_core_daemon)" \
        in problem


def test_clean_log_passes_and_budgets_are_enforced():
    clean = ib.parse(LOG.replace("zeroconf", "json_extra"))
    assert ib.evaluate(clean)["problems"] == []
    assert any("modules imported" in p for p in ib.evaluate(clean, max_modules=3)["problems"])
    assert any("took" in p for p in ib.evaluate(clean, max_ms=10)["problems"])
    assert ib.evaluate(clean, max_ms=10, slack=10)["problems"] == []          # slack scales the time budget


def test_missing_entry_module_is_a_problem_not_a_crash():
    assert any("was not imported" in p for p in ib.evaluate(ib.parse("garbage\n"))["problems"])


def test_submodules_of_a_denylisted_package_count():
    log = LOG.replace("zeroconf", "zeroconf._utils.net")
    assert any("zeroconf is imported" in p for p in ib.evaluate(ib.parse(log))["problems"])


def test_deferred_modules_are_lazy_in_source():
    """Cheap static guard that works without GTK: nobody re-adds the eager imports."""
    forbidden = {
        "peer_discovery.py": "from zeroconf import",
        "lan_interfaces.py": "\nimport psutil\n",
        "portal_host_core.py": "\nimport mesh_library\n",
        "library_replication.py": "\nimport library_index_v2\n",
        "portal.py": "\nimport link_acquisition\n",
        "headless_links.py": "\nimport link_acquisition\n",
        "headless_portal_youtube.py": "\nimport link_acquisition\n",
    }
    for name, needle in forbidden.items():
        text = (ROOT / "src" / name).read_text(encoding="utf-8")
        top = text.split("\nclass ", 1)[0].split("\ndef ", 1)[0]
        assert needle not in top, f"{name} imports {needle.strip()} at module level"


def test_occasional_features_are_not_loaded_at_daemon_import():
    """Headroom under MAX_MODULES came from loading these on first use (#9302)."""
    deferred = ("activity_feed", "catalogue_maintenance", "delivery_path", "find_lookup", "library_replication",
                "matroska_index", "mesh_files", "photo_slideshow", "playlist_formats",
                "portal_browser_ranges", "portal_route_label", "portal_share_files", "torrent_intake", "upload_probe",
                "cast_receiver_subtitles", "streamer", "transcript_tv",
                "magnet_settings_view", "stremio_addons", "stremio_addons_view",
                "indexers", "indexers_view", "torznab", "prowlarr", "prowlarr_local", "file_owner",
                "link_acquisition", "link_provision", "link_tools", "link_ubuntu_limit",
                "youtube_order", "portal_float_transport", "magnet_sources", "magnet_cache",
                "tv_apps", "xml.etree.ElementTree", "zipfile", "argparse")
    script = ("import sys\nimport sc_core_daemon\n"
              f"print([m for m in {deferred!r} if m in sys.modules])\n")
    result = subprocess.run([sys.executable, "-B", "-c", script], cwd=ROOT / "src",
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[]"


def test_peer_discovery_still_works_with_lazy_zeroconf(monkeypatch):
    import peer_discovery
    assert peer_discovery.Zeroconf is None                       # nothing resolved at import
    calls = []

    class Zc:
        def __init__(self, **kw): calls.append("zc")
        def register_service(self, info): calls.append("reg")
        def close(self): pass

    class Info:
        def __init__(self, *a, **k): pass

    class Browser:
        def __init__(self, *a, **k): calls.append("browse")

    monkeypatch.setattr(peer_discovery, "Zeroconf", Zc)
    monkeypatch.setattr(peer_discovery, "ServiceInfo", Info)
    monkeypatch.setattr(peer_discovery, "ServiceBrowser", Browser)
    peer_discovery.PeerDirectory("192.168.1.5", "study", 8080)
    assert calls == ["zc", "reg", "browse"]


@pytest.fixture(scope="module")
def startup_rows():
    try:
        return ib.parse(ib.measure())
    except (RuntimeError, subprocess.SubprocessError) as exc:
        pytest.skip(f"daemon entry module cannot be imported here: {exc}")


def test_daemon_entry_import_meets_the_budget():
    try:
        report = ib.evaluate(ib.parse(ib.measure()), slack=3.0)   # generous: this is a unit-test box
    except (RuntimeError, subprocess.SubprocessError) as exc:
        pytest.skip(f"daemon entry module cannot be imported here: {exc}")
    assert report["problems"] == [], report


@pytest.mark.parametrize("module", ["portal_screen_captions", "portal_screen_karaoke_js", "portal_screen_prepare_js",
                                    "portal_survey", "sender_companion_files", "transcript_auto"])
def test_features_opened_later_are_not_loaded_at_startup(module, startup_rows):
    """Each page or feature loads when someone first opens it, which keeps room in the budget (#10693)."""
    chains = [ib.importer_chain(startup_rows, i) for i, row in enumerate(startup_rows) if row[3] == module]
    assert chains == []


def test_startup_timeline_marks_are_first_write_wins_ordered_and_budgeted():
    import time
    import startup_timeline as st
    st.reset()
    assert st.snapshot() == {"marks_ms": {}, "budget_ms": 800.0, "within_budget": None}
    st.mark("activate")
    time.sleep(0.01)
    st.mark("window_built")
    first = st.snapshot()["marks_ms"]["activate"]
    st.mark("activate")                                   # a second activation does not move it
    assert st.snapshot()["marks_ms"]["activate"] == first
    st.mark("first_frame")
    st.mark_idle()
    snap = st.snapshot()
    assert list(snap["marks_ms"]) == ["activate", "window_built", "first_frame", "interactive"]
    assert snap["marks_ms"]["window_built"] > first and snap["within_budget"] is True
    st.reset()


def test_reaching_interactive_persists_each_reached_phase(monkeypatch):
    """Phase marks become startup.<mark> histograms; unreached marks stay missing (#2373)."""
    import latency_stats
    import startup_timeline as st
    stats = latency_stats.Stats()
    monkeypatch.setattr(latency_stats, "shared", lambda: stats)
    st.reset()
    st.mark("main")
    st.mark("activate")
    assert stats.snapshot()["metrics"] == {}              # nothing recorded before interactive
    st.mark("window_built")
    st.mark_idle()                                        # presented/first_frame never reached
    metrics = stats.snapshot()["metrics"]
    assert set(metrics) == {"app.startup", "startup.main", "startup.activate", "startup.window_built"}
    assert all(sum(row) == 1 for row in metrics.values())
    assert len(st.PHASES) + 1 + 15 <= latency_stats.MAX_METRICS   # room beside existing metrics
    st.reset()


def test_diagnostics_report_the_startup_timeline_without_private_data():
    import diagnostics
    import startup_timeline as st
    st.reset()
    st.mark("interactive")
    payload = diagnostics.collect(home="/home/sam")
    assert payload["startup"]["budget_ms"] == 800.0 and "interactive" in payload["startup"]["marks_ms"]
    assert all(isinstance(v, float) for v in payload["startup"]["marks_ms"].values())
    st.reset()


def test_cache_first_does_not_load_house_fetch_until_a_candidate(tmp_path):
    # A fresh interpreter avoids test-order effects from sys.modules.
    import textwrap

    script = textwrap.dedent("""
        import sys
        from pathlib import Path
        from types import SimpleNamespace

        import cache_first
        assert "house_fetch" not in sys.modules
        mesh = SimpleNamespace(cache_dir=Path(sys.argv[1]))
        key = "qh:" + "a" * 32
        assert cache_first.cached_copy(mesh, "bad key") is None
        assert cache_first.cached_copy(mesh, key) is None
        (mesh.cache_dir / (key[3:] + ".part")).touch()
        assert cache_first.cached_copy(mesh, key) is None
        assert "house_fetch" not in sys.modules
    """)
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path)],
                            cwd=ROOT / "src", capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


def test_daemon_entry_does_not_load_asyncio_until_the_media_key_thread(tmp_path):
    """asyncio is only needed once the MPRIS bus thread runs (#5590)."""
    script = ("import sys\n"
              "import sc_core_daemon, mpris_service\n"
              "assert 'asyncio' not in sys.modules, 'asyncio loaded at daemon import'\n"
              "assert hasattr(mpris_service.DbusFastBus, '_run')\n")
    result = subprocess.run([sys.executable, "-B", "-c", script], cwd=ROOT / "src",
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
