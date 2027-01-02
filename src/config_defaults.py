"""Canonical SmoothCast settings defaults, independent of GTK and GUI runtime."""
from __future__ import annotations

import castctl

DEFAULTS: dict = {
    "schema_version": 1,  # == config_control.SCHEMA_VERSION (tested).
    "device": castctl.DEFAULT_DEVICE,
    "device_uuid": "",  # Stable Cast identity; manual/DLNA: name-based.
    "cast_targets": [],
    "device_favourites": [],
    "device_last_used": {},
    "quality": "balanced",
    "quality_auto": True,  # benchmark-derived software tier; explicit quality wins (#515)
    "audio": "dialogue",
    "audio_gain": 6.0,
    "compressor_preset": "dialogue_spikes",  # == dialogue_compressor.DEFAULT_PRESET (tested); legacy | named | custom
    "compressor_defaults_applied": True,  # Saved profiles without it move to these defaults once (#10598).
    # Custom compressor values, read only when compressor_preset is "custom"; they start as the default preset.
    "compressor_threshold_db": -28.0, "compressor_ratio": 5.0, "compressor_attack_ms": 5.0,
    "compressor_release_ms": 300.0, "compressor_knee_db": 6.0, "compressor_mix": 1.0,
    "compressor_makeup_db": 7.0, "compressor_output_gain_db": 0.0,
    "audio_loudness": "off",  # EBU R128 programme/album (#139)
    "music_autogain": False,
    "subtitle_boost_db": 0.0,  # saved only; encoder wiring pending (#6227)
    "audio_sync_ms": 0.0,  # default lip-sync offset; per-film saved delay takes precedence (#6227)
    "ducking_db": -12.0,  # saved only; encoder wiring pending (#6227)
    # Live master strip (#5044): Top/Mid/Bass tone plus Trim, dB, 0 is neutral.
    # Autogain is the default; the first manual change switches the strip to manual.
    "strip_mode": "autogain",
    "strip_bass": 0.0,
    "strip_mid": 0.0,
    "strip_top": 0.0,
    "strip_trim": 0.0,
    # Channel EQ (#6224): preset name or "custom"; flat emits no filter.
    "eq_preset": "flat",
    "eq_bypass": False,
    "eq_bands": [],
    "subs": "auto",
    "subs_path": "",
    "subtitle_track_by_file": {},
    "subtitle_delay_by_file": {},
    "subtitle_search_folders": [],  # bounded local sidecar search (#51)
    "audio_delay_by_file": {},  # per-film lip-sync delay in ms, +/-5000 (#113)
    "subtitle_style": "default",  # burned-in caption preset, see subtitle_style.py (#34)
    "audio_track_by_file": {},
    "burn_subs": False,
    "jank_watchdog": False,  # opt-in main-loop stall diagnostics (#442)
    "direct": True,
    "autonext": True,  # == settings.DEFAULT_AUTO_NEXT (tested); importing it here is a cycle.
    "skip_intro_auto": False,  # Skip chapter-marked intros and recaps without a press (#9330).
    "auto_transcript": False,  # Transcribe film files without a press, once per cast (#10178).
    "idle_join_slate": False,  # opt-in join QR on the TV after playback ends (#420)
    "auto_shutdown": False,
    "notifications": True,  # In-app toasts and console; no OS dock counters (#543)
    "portal_screens": True,
    "tv_apps": False,
    "portal_https": False,
    "show_cover_art": True,  # embedded artwork for audio tracks in the preview (#130)
    "house_pin_enabled": False,
    "room_name": "Your room",  # Host display label; does not change joining or receiver identity.
    # Normal media capabilities; qualified workers and per-request consent still apply.
    "acquisition_defaults_applied": True,
    "portal_link_youtube": True,
    "keep_transcripts": False,  # finished transcripts on this computer's disk; the host's choice (#8530)
    "transcribe_unasked": False,  # read films of Up Next without a press; the host's choice (#10178)
    "speech_model": "standard",  # or a larger one, by its name in speech_models.LARGER (#8530)
    "external_duration_lookup": True,  # public video metadata lookup; owner can disable
    "external_title_duration_lookup": True,  # recognised titles only; separate owner switch
    "portal_link_magnet": True,
    "mesh_remote_acquisition": True,
    "mesh_accept_acquisition": True,
    "mesh_backups": False,  # Copy the owner's uploads and torrents to another mesh computer (#9124).
    "library_indexer": True,
    "survey_scan": True,  # Room site survey light LAN sweep (#710); passive reads always run
    "library_folders": [],
    "keep_streaming": True,
    "prefetch_next_item": False,  # host-only; speculative next-item prefetch (#8193)
    "color_scheme": "prefer-dark",
    "accent": "default",  # Accent preset; "default" = no override (#135).
    "density": "comfortable",  # compact | comfortable | spacious (#136).
    "auto_theme": False,
    "recents": [],
    "favourites": [],
    "watch_history": [],
    "bookmarks": [],
    "positions": {},
    "loop": False,
    "loop_all": False,
    "shuffle_seed": 1,
    "playback_speed": 1.0,
    "rotation": 0,
    "aspect_override": "original",
    "picture_brightness": 0.0,
    "picture_contrast": 1.0,
    "picture_saturation": 1.0,
    "picture_hue": 0.0,
    "picture_enhancement": "off",  # Optional, CPU-bounded Cast filters; local preview is unchanged (#6380).
    "picture_by_file": {},  # per-film colour preset; global controls are the fallback (#112)
    "sleep_timer_minutes": 0,
    "sleep_timer_deadline": 0.0,
    "sleep_fade_seconds": 30,  # Fade volume out this long before the sleep timer stops; 0 = off (#270).
    "window_width": 1180,
    "window_height": 760,
    "window_x": -1,
    "window_y": -1,
    "update_channel": "develop",  # Source update channel; available choices: develop / main (#579).
    "check_release_updates": False,  # New opt-in; legacy auto_update is ignored (#138).
    "auto_update_installed": False,  # Desktop toggle: developer-channel auto staging installed.
    "release_check_verify": True,  # Fresh consent; legacy verify_updates is ignored (#138).
    "hls_port": 8767,  # Preferred HLS port; a free one is used if taken (#231).
    "portal_port": 0,  # Automatic: prefer 666 on the chosen LAN interface.
    "portal_port_custom": False,  # Distinguish explicit choices from legacy persisted auto ports.
    "lower_ffmpeg_priority": True,  # Run FFmpeg at below-normal priority (#247).
    "preferred_audio_languages": [],  # e.g. ["ja", "en"]; empty = file default (#38)
    "preferred_subtitle_languages": [],  # e.g. ["en"]; empty = previous behaviour (#38)
    "language_overrides": {},  # {"series name": {"audio": [...], "subtitles": [...]}} (#38)
    "auto_crop": False,  # Detect and crop black bars before casting (#54).
    "auto_deinterlace": False,  # Deinterlace only when the film is clearly interlaced (#54).
    "cache_cap_mb": 8192,  # Scratch cap per DLNA conversion; 0 = unlimited (#277).
    "mesh_cache_gb": 20,  # Most disk the mesh cache folder may hold; 0 = keep nothing (#5547).
    "screenshot_dir": "",  # Last frame-capture folder; empty falls back to Pictures.
}
