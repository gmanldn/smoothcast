import settings as st


def test_defaults_match_the_documented_defaults():
    s = st.Settings.from_config({})
    assert (s.audio.gain, s.audio.loudness, s.audio.music_autogain) == (6.0, "off", False)
    assert (s.playback.speed, s.playback.sleep_fade_seconds, s.playback.loop) == (1.0, 30, False)


def test_corrupt_values_fall_back_instead_of_crashing():
    s = st.Settings.from_config({"audio_gain": "loud", "audio_loudness": "extreme", "music_autogain": "yes",
                                 "playback_speed": float("nan"), "sleep_fade_seconds": None, "loop": 1})
    import dialogue_compressor
    neutral = tuple(dialogue_compressor.custom_from_config({}).items())  # #6225: Custom values fall back to neutral
    assert s.audio == st.AudioSettings(compressor_custom=neutral) and s.playback == st.PlaybackSettings()


def test_sleep_deadline_is_armed_only_for_a_finite_positive_value():
    assert st.Settings.from_config({}).playback.sleep_deadline == 0.0
    for bad in (None, "x", float("nan"), float("inf"), -5, 0, True):
        assert st.PlaybackSettings.from_config({"sleep_timer_deadline": bad}).sleep_deadline == 0.0
    assert st.PlaybackSettings.from_config({"sleep_timer_deadline": "1700000000"}).sleep_deadline == 1700000000.0
    assert st.PlaybackSettings.from_config({"sleep_timer_deadline": 42}).sleep_deadline == 42.0


def test_out_of_range_values_are_clamped():
    s = st.Settings.from_config({"playback_speed": 99, "audio_gain": -5, "sleep_fade_seconds": 9999})
    assert (s.playback.speed, s.audio.gain, s.playback.sleep_fade_seconds) == (4.0, 0.0, 600)


def test_valid_values_pass_through():
    s = st.Settings.from_config({"audio_loudness": "album", "playback_speed": 1.5, "loop_all": True})
    assert (s.audio.loudness, s.playback.speed, s.playback.loop_all) == ("album", 1.5, True)


def test_track_settings_validate_and_copy_maps():
    assert st.TrackSettings.from_config({}) == st.TrackSettings()
    source = {"/films/a.mkv": 2, "/films/bad.mkv": "two", "": 1, 3: 0}
    cfg = {"audio_track_by_file": source, "subtitle_track_by_file": "nonsense"}
    tracks = st.Settings.from_config(cfg).tracks
    assert tracks.audio_by_file == {"/films/a.mkv": 2}
    assert tracks.subtitle_by_file == {}
    # A returned map is a fresh copy, so read-modify-write never aliases cfg.
    tracks.audio_by_file["/films/c.mkv"] = 0
    assert source == {"/films/a.mkv": 2, "/films/bad.mkv": "two", "": 1, 3: 0}


def test_appearance_settings_normalize_choices_and_validate_switch():
    defaults = st.AppearanceSettings.from_config({})
    assert defaults == st.AppearanceSettings()
    configured = st.Settings.from_config({
        "accent": "teal", "density": "spacious", "auto_theme": True,
        "color_scheme": "force-light",
    })
    assert configured.appearance == st.AppearanceSettings("teal", "spacious", True, "force-light")
    invalid = st.AppearanceSettings.from_config({
        "accent": "ultraviolet", "density": "tiny", "auto_theme": "yes",
        "color_scheme": "force-dark",
    })
    assert invalid == st.AppearanceSettings()


def test_room_and_target_settings_validate_and_bound_picker_state():
    settings = st.Settings.from_config({
        "room_name": 42,
        "favourites": ["/media/a", 4, "", "/media/b"],
        "device": 12,
        "device_last_used": {"TV": 5, "bad": float("inf"), "bool": True,
                             "huge": 10 ** 10000},
        "device_favourites": ["TV", None, "Speaker"],
    })
    assert settings.room.name == "Your room"
    assert settings.room.media_favourites == ("/media/a", "/media/b")
    assert settings.targets.device == ""
    assert settings.targets.last_used == (("TV", 5.0),)
    assert settings.targets.favourites == ("TV", "Speaker")


def test_notifications_default_on_and_non_boolean_falls_back():
    assert st.Settings.from_config({}).notifications.enabled is True
    assert st.Settings.from_config({"notifications": False}).notifications.enabled is False
    assert st.Settings.from_config({"notifications": "no"}).notifications.enabled is True


def test_window_settings_validate_and_default():
    assert st.WindowSettings.from_config({}) == st.WindowSettings()
    configured = st.Settings.from_config({"window_width": "1280", "window_height": 900})
    assert (configured.window.width, configured.window.height) == (1280, 900)
    invalid = st.WindowSettings.from_config({
        "window_width": "huge", "window_height": -10,
    })
    assert invalid == st.WindowSettings()
    assert st.WindowSettings.from_config({"window_width": True}) == st.WindowSettings()


def test_shuffle_seed_falls_back_when_corrupt_and_is_bounded():
    assert st.PlaybackSettings.from_config({}).shuffle_seed == 1
    for bad in ("x", None, True, float("nan")):
        assert st.PlaybackSettings.from_config({"shuffle_seed": bad}).shuffle_seed == 1
    assert st.PlaybackSettings.from_config({"shuffle_seed": 77}).shuffle_seed == 77
    assert st.PlaybackSettings.from_config({"shuffle_seed": 10**9}).shuffle_seed == 9999


def test_history_group_accepts_only_lists():
    assert st.Settings.from_config({"bookmarks": "x", "watch_history": 3}).history == st.HistorySettings()
    got = st.HistorySettings.from_config({"bookmarks": [{"a": 1}], "watch_history": []})
    assert got.bookmarks == [{"a": 1}] and got.watch_history == []


def test_gain_writeback_compares_against_the_validated_gain():
    # A corrupt stored gain must not suppress or crash the write-back (#693).
    assert st.AudioSettings.from_config({"audio_gain": "loud"}).gain == 6.0


def test_capture_settings_validate_screenshot_dir():
    assert st.Settings.from_config({}).capture.screenshot_dir == ""
    for bad in (None, 5, ["/x"], True):
        assert st.CaptureSettings.from_config({"screenshot_dir": bad}).screenshot_dir == ""
    assert st.CaptureSettings.from_config({"screenshot_dir": " /shots "}).screenshot_dir == "/shots"


def test_auto_shutdown_is_a_strict_boolean():
    assert st.Settings.from_config({}).playback.auto_shutdown is False
    for bad in ("false", 1, None, [True]):
        assert st.PlaybackSettings.from_config({"auto_shutdown": bad}).auto_shutdown is False
    assert st.PlaybackSettings.from_config({"auto_shutdown": True}).auto_shutdown is True


def test_favourites_menu_and_open_action_share_the_filtered_list():
    # Corrupt entries must not shift menu indexes against _open_favourite (#693).
    cfg = {"favourites": ["/a.mkv", 7, None, "/b.mkv"]}
    assert st.RoomSettings.from_config(cfg).media_favourites == ("/a.mkv", "/b.mkv")


def test_verify_updates_is_a_strict_opt_in_boolean():
    assert st.UpdateSettings.from_config({}).verify_updates is False
    for bad in ("true", 1, None, [True]):
        assert st.UpdateSettings.from_config({"verify_updates": bad}).verify_updates is False
    assert st.UpdateSettings.from_config({"verify_updates": True}).verify_updates is True


def test_positions_keep_only_finite_numeric_entries():
    assert st.HistorySettings.from_config({}).positions == {}
    for bad in (None, [], "x", 5):
        assert st.HistorySettings.from_config({"positions": bad}).positions == {}
    raw = {"/a": 12, "/b": 1.5, "/c": True, "/d": "9", "/e": float("nan"), "/f": float("inf"), 7: 3}
    assert st.HistorySettings.from_config({"positions": raw}).positions == {"/a": 12.0, "/b": 1.5}


def test_ducking_level_defaults_clamps_and_is_honestly_saved_only():
    import settings_catalog
    assert st.AudioSettings.from_config({}).ducking_db == -12.0
    for raw, want in ((-6, -6.0), (-99, -24.0), (5, 0.0), ("loud", -12.0), (float("nan"), -12.0)):
        assert st.AudioSettings.from_config({"ducking_db": raw}).ducking_db == want
    item = settings_catalog.HOST_CONTROLS["ducking_db"]
    assert item["group"] == "Audio" and "not yet applied" in item["apply_timing"]
    import portal_audio_panel
    assert "audioSetting-ducking_db" in portal_audio_panel.panel_html()


def test_subtitle_boost_defaults_clamps_and_is_honestly_saved_only():
    import settings_catalog
    import portal_audio_panel
    import config_control
    from config_defaults import DEFAULTS
    assert st.AudioSettings.from_config({}).subtitle_boost_db == 0.0
    for raw, want in ((3, 3.0), (-5, 0.0), (99, 12.0), ("loud", 0.0), (float("nan"), 0.0)):
        assert st.AudioSettings.from_config({"subtitle_boost_db": raw}).subtitle_boost_db == want
    item = settings_catalog.HOST_CONTROLS["subtitle_boost_db"]
    assert item["group"] == "Audio" and "not yet applied" in item["apply_timing"]
    assert "audioSetting-subtitle_boost_db" in portal_audio_panel.panel_html()
    assert config_control.sanitise_config({"subtitle_boost_db": 99}, DEFAULTS)["subtitle_boost_db"] == 0.0


def test_audio_sync_defaults_clamps_and_is_honestly_saved_only():
    """Historical test ID; delay is now applied by the Cast path."""
    import settings_catalog
    import portal_audio_panel
    import config_control
    from config_defaults import DEFAULTS
    assert st.AudioSettings.from_config({}).audio_sync_ms == 0.0
    for raw, want in ((120, 120.0), (-9999, -5000.0), (9999, 5000.0), ("late", 0.0), (float("nan"), 0.0)):
        assert st.AudioSettings.from_config({"audio_sync_ms": raw}).audio_sync_ms == want
    item = settings_catalog.HOST_CONTROLS["audio_sync_ms"]
    assert item["group"] == "Audio" and "next cast" in item["apply_timing"]
    assert "per-film delay takes precedence" in item["description"]
    assert "audioSetting-audio_sync_ms" in portal_audio_panel.panel_html()
    assert config_control.sanitise_config({"audio_sync_ms": 99999}, DEFAULTS)["audio_sync_ms"] == 0.0


def test_queue_autoplay_defaults_are_consistent_and_opt_out_survives():
    from config_defaults import DEFAULTS
    import settings_catalog

    assert DEFAULTS["autonext"] is True
    assert settings_catalog.HOST_CONTROLS["autonext"]["default"] is True
    assert st.PlaybackSettings().auto_next is True
    assert st.PlaybackSettings.from_config({}).auto_next is True
    assert st.PlaybackSettings.from_config({"autonext": False}).auto_next is False
    assert st.PlaybackSettings.from_config({"autonext": True}).auto_next is True
