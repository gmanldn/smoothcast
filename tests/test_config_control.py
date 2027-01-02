"""Validate real configuration loading without importing or starting GTK."""
from __future__ import annotations

import ast
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import config_control
import config_defaults
import config_persistence


ROOT = Path(__file__).resolve().parents[1]
# The profile owner since the GTK cutover (#2007) is the daemon's portal host.
OWNER_SOURCE = (ROOT / "src" / "headless_portal.py").read_text(encoding="utf-8")


def real_defaults():
    return deepcopy(config_defaults.DEFAULTS)


def _shutdown_port_builders() -> dict[str, dict[str, str]]:
    """``{module: {keyword: callee name}}`` for every ``ShutdownPorts(...)`` built in src/."""
    found: dict[str, dict[str, str]] = {}
    for path in sorted((ROOT / "src").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "ShutdownPorts(" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            func = getattr(node, "func", None) if isinstance(node, ast.Call) else None
            name = getattr(func, "attr", None) or getattr(func, "id", None)
            if name != "ShutdownPorts":
                continue
            found[path.relative_to(ROOT).as_posix()] = {
                kw.arg: (getattr(kw.value, "attr", None) or getattr(kw.value, "id", ""))
                for kw in node.keywords if kw.arg}
    return found



class ConfigRecoveryTests(unittest.TestCase):
    def test_update_channel_setting_is_validated_and_defaults_to_develop(self):
        defaults = real_defaults()
        self.assertEqual(defaults["update_channel"], "develop")
        self.assertEqual(config_control.sanitise_config(
            {"update_channel": "main"}, defaults)["update_channel"], "main")
        for invalid in ("MAIN", "feature", "", "../main", 1, True, None):
            with self.subTest(invalid=invalid):
                cfg = config_control.sanitise_config(
                    {"update_channel": invalid, "quality": "high"}, defaults)
                self.assertEqual(cfg["update_channel"], "develop")
                self.assertEqual(cfg["quality"], "high")

    def test_invalid_fields_fall_back_without_losing_valid_neighbours(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            path.write_text(json.dumps({
                "recents": None,
                "audio_gain": "loud",
                "audio": "unknown",
                "quality": "high",
                "device": "Living TV",
                "color_scheme": "force-light",
                "positions": {"film.mkv": 32.5, "bad.mkv": "later"},
                "cast_targets": ["192.168.1.10", None, 42],
                "window_width": "huge",
                "playback_speed": float("nan"),
                "unexpected": "not persisted",
            }), encoding="utf-8")
            defaults = real_defaults()
            config = config_persistence.load_config(path, defaults)
            self.assertEqual(config["recents"], [])
            self.assertEqual(config["audio_gain"], defaults["audio_gain"])
            self.assertEqual(config["audio"], defaults["audio"])
            self.assertEqual(config["quality"], "high")
            self.assertEqual(config["device"], "Living TV")
            self.assertEqual(config["color_scheme"], "force-light")
            self.assertEqual(config["positions"], {"film.mkv": 32.5})
            self.assertEqual(config["cast_targets"], ["192.168.1.10"])
            self.assertEqual(config["window_width"], defaults["window_width"])
            self.assertEqual(config["playback_speed"], 1.0)
            self.assertNotIn("unexpected", config)

    def test_independent_mutable_defaults_across_loads(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "missing.json"
            defaults = real_defaults()
            first = config_persistence.load_config(path, defaults)
            first["recents"].append("film.mkv")
            first["positions"]["film.mkv"] = 44.5
            first["subtitle_track_by_file"]["film.mkv"] = 1
            second = config_persistence.load_config(path, defaults)
            self.assertEqual(second["recents"], [])
            self.assertEqual(second["positions"], {})
            self.assertEqual(second["subtitle_track_by_file"], {})
            self.assertEqual(defaults["recents"], [])
            self.assertEqual(defaults["positions"], {})

    def test_corrupt_json_recovers_defaults_without_gui(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "broken.json"
            path.write_text('{"audio":null,"recents":', encoding="utf-8")
            self.assertEqual(config_persistence.load_config(path, real_defaults()),
                             real_defaults())

    def test_settings_saved_with_a_utf8_bom_are_read_not_treated_as_corrupt(self):
        # Windows editors prepend a BOM; the user's settings must survive, not reset to defaults.
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bom.json"
            path.write_bytes(b"\xef\xbb\xbf" + json.dumps({"loop": True}).encode("utf-8"))
            cfg = config_persistence.load_config(path, real_defaults())
            self.assertIs(cfg["loop"], True)
            self.assertFalse(path.with_name("bom.json.corrupt.bak").exists())

    def test_oversized_settings_file_is_corrupt_not_buffered(self):
        # A tiny injected cap stands in for a multi-GB file: nothing large is allocated.
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "big.json"
            # Trailing blanks keep the first bytes valid JSON, so only the size check can reject it.
            body = json.dumps({"direct": True}) + " " * 200
            path.write_text(body, encoding="utf-8")
            with mock.patch.object(config_control.config_read, "MAX_CONFIG_BYTES", 64):
                loaded = config_control.load_file(path, real_defaults())
            self.assertEqual(loaded, real_defaults())
            self.assertEqual(path.read_text(encoding="utf-8"), body)
            backup = path.with_name("big.json.corrupt.bak")
            self.assertEqual(backup.read_text(encoding="utf-8"), body)

    def test_settings_file_at_the_cap_still_loads(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "edge.json"
            body = json.dumps({"direct": True})
            path.write_text(body, encoding="utf-8")
            with mock.patch.object(config_control.config_read, "MAX_CONFIG_BYTES", len(body)):
                loaded = config_control.load_file(path, real_defaults())
            self.assertTrue(loaded["direct"])
            self.assertFalse(path.with_name("edge.json.corrupt.bak").exists())

    def test_invalid_track_selections_and_boolean_numbers_rejected(self):
        defaults = real_defaults()
        result = config_control.sanitise_config({
            "audio_track_by_file": {"a.mkv": 1, "b.mkv": "foo", "c.mkv": 99999},
            "subtitle_track_by_file": {"a.mkv": 2, "b.mkv": True},
            "direct": 1,
            "burn_subs": False,
            "rotation": 45,
            "sleep_timer_minutes": -1,
            "audio_gain": float("inf"),
        }, defaults)
        self.assertEqual(result["audio_track_by_file"], {"a.mkv": 1})
        self.assertEqual(result["subtitle_track_by_file"], {"a.mkv": 2})
        self.assertEqual(result["direct"], defaults["direct"])
        self.assertFalse(result["burn_subs"])
        self.assertEqual(result["rotation"], 0)
        self.assertEqual(result["sleep_timer_minutes"], 0)
        self.assertEqual(result["audio_gain"], defaults["audio_gain"])

    def test_new_config_validator_is_installed_as_a_python_module(self):
        package = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('"config_control"', package)
        self.assertIn('"config_defaults"', package)
        self.assertIn('"config_persistence"', package)
        self.assertIn("from config_persistence import configure, flush_config, load_config, save_config",
                      OWNER_SOURCE)
        self.assertIn('configure(paths.config_dir() / "config.json", config_defaults.DEFAULTS',
                      OWNER_SOURCE)

    def test_gui_config_writes_are_debounced_and_flushed_on_close(self):
        # The window's focus refresh went with the window (#2007 cutover).
        for module, handler in (("cast_session.py", "_on_direct"),
                                ("cast_session.py", "_on_keep"),
                                ("cast_subtitles.py", "_on_burn")):
            source = (ROOT / "src" / module).read_text(encoding="utf-8")
            method = source.split(f"def {handler}(", 1)[1].split("\n\n", 1)[0]
            self.assertRegex(method, r"if (self|w)\._syncing")
        persistence = (ROOT / "src" / "config_persistence.py").read_text(encoding="utf-8")
        self.assertIn("_config_writer().submit(cfg)", persistence)
        # The close path must flush the debounced writer. Shutdown sequencing moved into
        # lifecycle_core (#3070), which calls ``ports.flush_config()`` after saving; every
        # host that builds ShutdownPorts with a real save must also wire the real flush.
        builders = _shutdown_port_builders()
        self.assertIn("src/cast_lifecycle.py", builders)
        for module, keywords in builders.items():
            if "save_config" in keywords:
                self.assertEqual(keywords.get("flush_config"), "flush_config",
                                 f"{module} saves config on close but never flushes it")


    def test_favourites_are_bounded_strings(self):
        defaults = real_defaults()
        raw = {"favourites": ["/a.mp4", 5, "", "/b.mp4"] + [f"/f{i}.mp4" for i in range(20)]}
        cfg = config_control.sanitise_config(raw, defaults)
        self.assertTrue(all(isinstance(p, str) and p for p in cfg["favourites"]))
        self.assertLessEqual(len(cfg["favourites"]), 16)
        self.assertNotIn(5, cfg["favourites"])


    def test_device_favourites_and_last_used_are_bounded(self):
        defaults = real_defaults()
        raw = {
            "device_favourites": ["TV"] + [f"D{i}" for i in range(20)],
            "device_last_used": {"TV": 5.0, "bad": "x"},
        }
        cfg = config_control.sanitise_config(raw, defaults)
        self.assertLessEqual(len(cfg["device_favourites"]), 16)
        self.assertEqual(cfg["device_last_used"], {"TV": 5.0})


    def test_watch_history_entries_are_validated_and_bounded(self):
        defaults = real_defaults()
        raw = {"watch_history": [
            {"path": "/a.mkv", "event": "start", "source": "cast",
             "position": 1.0, "at": 2.0, "duration": 10.0,
             "fingerprint": "9:9", "tracks": {"audio": 1, "subtitle": "English"}},
            {"path": "/b.mkv", "event": "bogus", "source": "cast",
             "position": 1.0, "at": 2.0},
            {"path": "/c.mkv", "event": "stop", "source": "weird",
             "position": 1.0, "at": 2.0},
            "not-a-dict",
        ]}
        cfg = config_control.sanitise_config(raw, defaults)
        self.assertEqual([e["path"] for e in cfg["watch_history"]], ["/a.mkv"])
        entry = cfg["watch_history"][0]
        self.assertEqual(entry["duration"], 10.0)
        self.assertEqual(entry["fingerprint"], "9:9")
        self.assertEqual(entry["tracks"], {"audio": 1, "subtitle": "English"})
        self.assertAlmostEqual(entry["watched"], 0.1)


if __name__ == "__main__":
    unittest.main()


def test_acquisition_defaults_migrate_legacy_flags_and_keep_new_admin_overrides():
    defaults = real_defaults()
    keys = ("portal_link_youtube", "portal_link_magnet",
            "mesh_remote_acquisition", "mesh_accept_acquisition")
    assert all(defaults[k] is True for k in keys)
    old = dict.fromkeys(keys, False)
    migrated = config_control.sanitise_config(old, defaults)
    assert migrated["acquisition_defaults_applied"] is True
    assert all(migrated[k] is True for k in keys)
    explicit = config_control.sanitise_config(
        {**old, "acquisition_defaults_applied": True}, defaults)
    assert all(explicit[k] is False for k in keys)


def test_retired_compressor_defaults_move_once_and_user_choices_survive(tmp_path):
    """#10598: every old save wrote "legacy" and neutral values, so they were not a choice."""
    import dialogue_compressor as dc
    defaults = real_defaults()
    neutral = {dc.config_key(name): bounds[2] for name, bounds in dc.RANGES.items()}
    tuned = {dc.config_key(name): value for name, value in dc.settings_for(dc.DEFAULT_PRESET).items()}
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"schema_version": 1, "compressor_preset": "legacy", **neutral}), encoding="utf-8")
    cfg = config_control.load_file(path, defaults)
    assert cfg["compressor_preset"] == dc.DEFAULT_PRESET and tuned.items() <= cfg.items()
    # Choosing the multiband again, or a neutral Custom, now sticks across save and reload.
    cfg["compressor_preset"] = "legacy"
    cfg.update(neutral)
    assert config_control.save_file(path, cfg)
    again = config_control.load_file(path, defaults)
    assert again["compressor_preset"] == "legacy" and neutral.items() <= again.items()
    # Named presets and edited Custom values are never moved.
    edited = {**neutral, "compressor_ratio": 3.0, "compressor_threshold_db": -18.0}
    for preset, values in (("warm", neutral), ("custom", edited)):
        kept = config_control.sanitise_config({"compressor_preset": preset, **values}, defaults)
        assert kept["compressor_preset"] == preset
    assert edited.items() <= kept.items()


def test_atomic_write_is_owner_only_durable_and_leaves_no_temp(tmp_path, monkeypatch):
    target = tmp_path / "config.json"
    target.write_text("{}", encoding="utf-8")
    synced = []
    monkeypatch.setattr(config_control, "_fsync_directory", lambda p: synced.append(p))
    config_control._atomic_write(target, {"name": "café", "n": 1})
    raw = target.read_bytes()
    assert raw.endswith(b"\n") and b"\r" not in raw
    assert json.loads(raw.decode("utf-8")) == {"name": "café", "n": 1}
    assert "café".encode("utf-8") in raw  # ensure_ascii stays off
    if config_control.os.name != "nt":
        assert target.stat().st_mode & 0o777 == 0o600
    assert synced == [tmp_path]
    assert [p.name for p in tmp_path.iterdir()] == ["config.json"]


def test_atomic_write_failure_keeps_old_config_and_leaves_no_temp(tmp_path):
    import pytest
    target = tmp_path / "config.json"
    target.write_text('{"keep": true}', encoding="utf-8")
    with pytest.raises(ValueError):
        config_control._atomic_write(target, {"bad": float("nan")})
    assert json.loads(target.read_text(encoding="utf-8")) == {"keep": True}
    assert [p.name for p in tmp_path.iterdir()] == ["config.json"]


def test_atomic_write_skips_fsyncs_when_file_already_holds_the_bytes(tmp_path, monkeypatch):
    target = tmp_path / "config.json"
    config_control._atomic_write(target, {"name": "café", "n": 1})
    before = target.stat()
    calls = []
    monkeypatch.setattr(config_control, "_fsync_directory", lambda p: calls.append("dir"))
    monkeypatch.setattr(config_control.store, "replace_bytes", lambda *a, **k: calls.append("file"))
    config_control._atomic_write(target, {"name": "café", "n": 1})
    assert calls == []                       # identical content: no rewrite, no fsync
    assert target.stat().st_ino == before.st_ino
    config_control._atomic_write(target, {"name": "café", "n": 2})
    assert calls == ["file", "dir"]          # any change still takes the durable path


def test_atomic_write_rewrites_identical_content_with_loose_mode(tmp_path):
    if config_control.os.name == "nt":
        return
    target = tmp_path / "config.json"
    config_control._atomic_write(target, {"n": 1})
    target.chmod(0o644)
    config_control._atomic_write(target, {"n": 1})
    assert target.stat().st_mode & 0o777 == 0o600


def test_atomic_write_never_skips_through_a_symlink(tmp_path):
    if config_control.os.name == "nt":
        return
    real = tmp_path / "real.json"
    config_control._atomic_write(real, {"n": 1})
    link = tmp_path / "config.json"
    link.symlink_to(real)
    config_control._atomic_write(link, {"n": 1})
    assert not link.is_symlink()             # same replacement as before the skip existed


def test_skipped_save_keeps_a_newer_value_written_by_another_process_view(tmp_path):
    path = tmp_path / "config.json"
    defaults = {"a": 1, "b": 1}
    mine = config_control.load_file(path, defaults)
    config_control.save_file(path, mine)
    external = json.loads(path.read_text(encoding="utf-8"))
    external["b"] = 2                                  # another process saved a newer value
    path.write_text(json.dumps(external), encoding="utf-8")
    assert config_control.save_file(path, mine)      # unchanged here: nothing of ours to write
    assert json.loads(path.read_text(encoding="utf-8"))["b"] == 2
    assert mine["b"] == 2



def test_idle_writer_retires_and_restarts_without_losing_config(monkeypatch):
    monkeypatch.setattr(config_control, "WRITER_IDLE_EXIT_S", 0.05)
    writes = []
    writer = config_control.DebouncedWriter(lambda cfg: writes.append(cfg) or True, delay=0)
    writer.submit({"v": 1})
    assert writer.flush()
    thread = writer._thread
    if thread is not None:
        thread.join(2)
        assert not thread.is_alive()
    assert writer._thread is None and writer._scope is None
    writer.submit({"v": 2})
    assert writer.flush()
    assert writes == [{"v": 1}, {"v": 2}]


def test_idle_writer_does_not_wake_periodically(monkeypatch):
    import threading
    import time
    monkeypatch.setattr(config_control, "WRITER_IDLE_EXIT_S", 0.05)
    waits = []

    class Counting(threading.Condition):
        def wait(self, timeout=None):
            waits.append(timeout)
            return super().wait(timeout)

    writer = config_control.DebouncedWriter(lambda cfg: True, delay=0)
    writer._condition = Counting()
    writer.submit({"v": 1})
    assert writer.flush()
    thread = writer._thread
    if thread is not None:
        thread.join(2)
        assert not thread.is_alive()
    settled = len(waits)
    time.sleep(0.3)
    assert len(waits) == settled
    assert writer._thread is None


def test_writer_submissions_survive_idle_retirement_race(monkeypatch):
    import time
    monkeypatch.setattr(config_control, "WRITER_IDLE_EXIT_S", 0.001)
    writes = []
    writer = config_control.DebouncedWriter(lambda cfg: writes.append(cfg["v"]) or True, delay=0)
    for value in range(60):
        writer.submit({"v": value})
        assert writer.flush()
        time.sleep(0.001)
    assert writes == list(range(60))


def test_room_name_confirmation_checks_durable_exact_value(tmp_path, monkeypatch):
    import config_persistence as persistence
    import json
    path = tmp_path / "config.json"
    monkeypatch.setattr(persistence, "_path", path)
    monkeypatch.setattr(persistence, "flush_config", lambda: True)
    assert not persistence.confirm_room_name("Widget")
    path.write_text(json.dumps({"room_name": "Other"}))
    assert not persistence.confirm_room_name("Widget")
    path.write_text(json.dumps({"room_name": "Widget", "schema_version": 1}))
    assert persistence.confirm_room_name("Widget")
    monkeypatch.setattr(persistence, "flush_config", lambda: False)
    assert not persistence.confirm_room_name("Widget")


def test_per_file_maps_keep_the_newest_entries_past_the_limit():
    """Past 512 films the oldest entries go, not the newest ones (#5979)."""
    limit = config_control._MAX_ITEMS
    films = [f"/media/film{i}.mkv" for i in range(limit + 40)]
    raw = {
        "positions": {path: float(i + 1) for i, path in enumerate(films)},
        "audio_track_by_file": {path: i % 3 for i, path in enumerate(films)},
        "subtitle_track_by_file": {path: 0 for path in films},
    }
    cfg = config_control.sanitise_config(raw, config_defaults.DEFAULTS)
    for key in ("positions", "audio_track_by_file", "subtitle_track_by_file"):
        kept = cfg[key]
        assert len(kept) == limit, key
        assert films[-1] in kept and films[40] in kept, key
        assert films[0] not in kept and films[39] not in kept, key
    assert cfg["positions"][films[-1]] == float(len(films))


def test_per_file_maps_below_the_limit_are_untouched():
    films = [f"/media/f{i}.mkv" for i in range(5)]
    raw = {"positions": {path: float(i) for i, path in enumerate(films)}}
    cfg = config_control.sanitise_config(raw, config_defaults.DEFAULTS)
    assert list(cfg["positions"]) == films


def test_a_non_utf8_filename_in_the_settings_does_not_stop_every_save(tmp_path):
    # A Linux filename that is not UTF-8 reaches the config as a lone surrogate
    # (os.fsdecode). Encoding it raw failed the save, so no setting persisted again.
    path = tmp_path / "config.json"
    cfg = {"quality": "high", "last_dir": "/music/caf\udce9", "recent": ["/a/\udcff.mp3", "ok"]}
    assert config_control.save_file(path, cfg), config_control.last_save_error()
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["last_dir"] == "/music/caf\udce9" and on_disk["recent"][0] == "/a/\udcff.mp3"
    cfg["quality"] = "balanced"                    # later, unrelated changes still persist
    assert config_control.save_file(path, cfg)
    assert json.loads(path.read_text(encoding="utf-8"))["quality"] == "balanced"
    assert config_control.load_file(path, {"quality": "high", "last_dir": "", "recent": []})["quality"] == "balanced"


def test_ordinary_unicode_settings_are_still_written_as_readable_utf8(tmp_path):
    path = tmp_path / "config.json"
    assert config_control.save_file(path, {"quality": "high", "last_dir": "/musik/Zoë 客厅"})
    assert "Zoë 客厅" in path.read_text(encoding="utf-8")
