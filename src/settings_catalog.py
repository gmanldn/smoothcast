"""Shared Preferences outline and host-authorized controls for the web room (#708, #635).

The web room renders the same Preferences outline as the desktop window. Every
desktop Preference appears in the browser Settings pane: the host session may
change the browser-safe ones through the fenced ``/api/settings`` route, which
validates every value against this catalogue before it reaches the saved config
or the GTK owner, and the rows that need a host filesystem path are listed
read-only by ``host_local_html`` and enumerated in ``HOST_LOCAL_ONLY`` so no
desktop setting is ever silently absent. ``test_settings_host_dispatch`` fails
if a desktop Preferences key is neither a web control nor a reasoned host-local
row, so parity cannot silently regress.
"""
from __future__ import annotations

import functools
import hashlib
import json
import math

import dialogue_compressor
import parametric_eq
from html import escape
from settings import DEFAULT_AUTO_NEXT
from typing import Literal, TypedDict, cast


class _HostControlBase(TypedDict):
    group: str
    title: str
    description: str
    kind: Literal["choice", "boolean", "number", "languages", "overrides", "eq_bands"]
    default: str | int | float | bool | list[str]
    apply_timing: str


class _HostControlExtras(TypedDict, total=False):
    min: float
    max: float
    step: float
    unit: str
    integer: bool
    choices: tuple[tuple[str, str | int], ...]
    web_only: bool  # no native Preferences row; the browser exceeds the desktop (#2094)


class HostControl(_HostControlBase, _HostControlExtras):
    """One host-authorized web control mirroring a desktop Preferences row."""

PREFERENCES = (
    ("Playback", (
        ("Picture and delivery", "Changes to encoding take effect on the next cast or transcode restart."),
        ("Colour adjustments", "Optional FFmpeg adjustments for transcoded output. A change applies to the selected film; with no film selected it becomes the default. Neutral settings preserve the source and keep direct play available."),
        ("Queue behaviour", "Choose what happens when media finishes: advance through Up Next, repeat, or stop."),
        ("Shared room", "Give this hosted room a recognisable name. Joining links and playback stay unchanged."),
        ("Playback alerts", "Alerts stay inside SmoothCast and never add a counter to the OS dock."),
        ("Artwork", "Shown in the preview above the scrubber."),
    )),
    ("Sound & subtitles", (
        ("Audio", "Profiles and gain are applied at the next cast or encoder restart."),
        ("Captions", "Text tracks can be sent to a Cast receiver or burned into the picture."),
    )),
    ("Appearance", (
        ("Theme", "Choose the appearance that makes the player most comfortable to read."),
        ("Updates", "Choose update checks, channel and optional automatic staging. Installed updates activate only when the runtime safety checks allow it."),
    )),
    ("Library", (
        ("Library folders", "Folders SmoothCast indexes on this computer. Shared folders can be searched and played from every device in the house."),
    )),
)


SETTING_WHY: dict[str, str] = {
    "quality": "the picture stutters on a weak network, or you want the sharpest picture on a strong one.",
    "picture_enhancement": "an old or noisy film looks soft, grainy or banded on the TV.",
    "rotation": "a phone video was filmed sideways.",
    "aspect_override": "the picture looks squashed or stretched on the TV.",
    "picture_brightness": "a film looks too dark or washed out in your room.",
    "picture_contrast": "shadows and highlights look flat.",
    "picture_saturation": "colours look dull or too strong.",
    "picture_hue": "skin tones or colours look tinted.",
    "audio": "speech is hard to hear, or loud scenes wake the house.",
    "compressor_preset": "you want a ready-made way to even out loud and quiet moments.",
    "compressor_threshold_db": "you are shaping the compressor by hand: lower catches more of the sound.",
    "compressor_ratio": "you are shaping the compressor by hand: higher squashes loud parts harder.",
    "compressor_attack_ms": "you are shaping the compressor by hand: how quickly it reacts to loud sounds.",
    "compressor_release_ms": "you are shaping the compressor by hand: how quickly it lets go afterwards.",
    "compressor_knee_db": "you are shaping the compressor by hand: a softer knee sounds more natural.",
    "compressor_mix": "you want to blend compressed sound with the original.",
    "compressor_makeup_db": "compressed sound ends up quieter than the original.",
    "compressor_output_gain_db": "the final level is too quiet or too loud.",
    "audio_gain": "dialogue stays too quiet even with the dialogue profile.",
    "audio_loudness": "different films play at very different volumes.",
    "ducking_db": "music or background audio should drop when someone speaks.",
    "subtitle_boost_db": "dialogue is hard to follow while you read subtitles.",
    "audio_sync_ms": "your TV or speakers play sound late or early.",
    "strip_mode": "you want one overall tone applied to every cast.",
    "strip_bass": "the whole mix sounds thin or boomy.",
    "strip_mid": "voices sound hollow or harsh.",
    "strip_top": "the mix sounds dull or sharp.",
    "strip_trim": "the whole mix needs to be quieter or louder.",
    "eq_preset": "you want a ready-made tone for speech, warm vocals or flat sound.",
    "eq_bands": "a preset is close and you want to fine tune individual frequencies.",
    "preferred_audio_languages": "you want films to start in your language when it exists.",
    "preferred_subtitle_languages": "you want subtitles in your language chosen for you.",
    "language_overrides": "one series should always use a different language from the rest.",
    "subs": "you want captions without choosing them for every film.",
    "subtitle_style": "captions are hard to read on your screen.",
    "color_scheme": "you prefer a light or dark screen in the browser.",
    "accent": "you want buttons and sliders in a colour you like.",
    "density": "the screen feels cramped or too spread out.",
    "sleep_fade_seconds": "a sleep timer cutting off suddenly wakes you.",
    "portal_port": "the default port clashes with another program or a firewall rule.",
    "update_channel": "you want frequent builds (Develop) or steadier releases (Main).",
    "cache_cap_mb": "conversions fill the disk.",
    "mesh_cache_gb": "mesh copies take too much of the disk, or you want more kept for sharing.",
    "hls_port": "the default stream port clashes with another program or a firewall rule.",
    "quality_auto": "you want a sensible quality tier without testing your computer by hand.",
    "direct": "the film already plays on the TV and you want the fastest, sharpest start.",
    "keep_streaming": "the cast should carry on after you close this window.",
    "auto_crop": "films with black bars waste screen space on your TV.",
    "auto_deinterlace": "old broadcast recordings show combing lines or jagged motion.",
    "music_autogain": "tracks play at very different volumes back to back.",
    "eq_bypass": "you want to hear the original sound for a moment without losing your EQ curve.",
    "external_duration_lookup": "a YouTube cast shows no length or scrubber.",
    "transcribe_unasked": "the text is ready when a film starts.",
    "speech_model": "how many words a transcript gets wrong, and how long it takes.",
    "keep_transcripts": "a long film need not be transcribed again after a restart or when it comes back.",
    "external_title_duration_lookup": "casts from other apps show no poster, year or length.",
    "burn_subs": "your TV cannot show separate captions.",
    "auto_theme": "you want a light screen by day and a dark one at night without switching.",
    "autonext": "you want films, episodes or music to continue in queue order without another click.",
    "skip_intro_auto": "you watch a series back to back and never want to press Skip intro.",
    "auto_transcript": "you want every film's words on Live without pressing Start transcript.",
    "loop": "you want one film or song to repeat, such as background video.",
    "loop_all": "you want the whole queue to start again when it ends.",
    "auto_shutdown": "SmoothCast should close itself once the last film ends.",
    "notifications": "you want a record of finished, failed or offline events to look back on.",
    "show_cover_art": "you want album art on the Live pane and the TV.",
    "portal_screens": "phones and TVs in the house should act as screens or speakers.",
    "portal_https": "phones should sing into karaoke, or you want the room's traffic encrypted.",
    "tv_apps": "a TV has a Jellyfin app you would like to browse and play this library with.",
    "house_pin_enabled": "people you do not trust share your Wi-Fi.",
    "portal_link_youtube": "you want to add authorised YouTube links from the browser.",
    "portal_link_magnet": "you want to add authorised public torrents from the browser.",
    "mesh_remote_acquisition": "another computer in your mesh is better placed to fetch the file.",
    "mesh_accept_acquisition": "you want trusted peers to use this computer for downloads.",
    "mesh_backups": "you want a second copy of your own files on another computer at home.",
    "idle_join_slate": "guests need an easy way to join the room from the TV.",
    "check_release_updates": "you want to hear about new versions without checking.",
    "release_check_verify": "you only want signed updates to be offered.",
    "auto_update_installed": "this computer should stay current without you running updates.",
    "lower_ffmpeg_priority": "converting video makes the computer sluggish.",
    "jank_watchdog": "you are chasing a stall and want it recorded for a diagnostics bundle.",
    "prefetch_next_item": "you want the next queued item to start sooner; it spends bandwidth and disk, and only while the playback buffer is healthy.",
}


def group_description(page: str, group: str) -> str:
    """Return the single shared description used by GTK and web Preferences."""
    for page_name, groups in PREFERENCES:
        if page_name == page:
            for group_name, description in groups:
                if group_name == group:
                    return description
            break
    raise KeyError(f"Unknown Preferences group: {page}/{group}")

HOST_CONTROLS: dict[str, HostControl] = {
    "quality": {
        "group": "Picture and delivery",
        "title": "Video quality",
        "description": "High uses more processing; Data saver reduces bandwidth and resolution.",
        "kind": "choice", "default": "balanced",
        "apply_timing": "Applies to the next cast or transcode restart.",
    },
    "picture_enhancement": {
        "group": "Picture and delivery",
        "title": "Cast enhancement",
        "description": "Optional CPU sharpening, denoise and deband filters. A selected filter requires video conversion; it does not change local preview or claim hardware acceleration.",
        "kind": "choice", "default": "off", "web_only": True,
        "choices": (("Off (preserve source)", "off"), ("Sharpen", "sharpen"),
                    ("Denoise", "denoise"), ("Deband", "deband"),
                    ("Restore (denoise, deband, sharpen)", "restore")),
        "apply_timing": "Applies to the next Cast or transcode restart; the current direct Cast is not changed.",
    },
    "quality_auto": {
        "group": "Picture and delivery",
        "title": "Automatically choose video quality",
        "description": "Benchmark this CPU after the window opens, then choose a safe software-encoding tier. "
                       "Turn off to use the quality selected above.",
        "kind": "boolean", "default": True,
        "apply_timing": "Applies to the next cast or transcode restart.",
    },
    "rotation": {
        "group": "Picture and delivery",
        "title": "Video rotation",
        "description": "Clockwise rotation requires video transcoding.",
        "kind": "choice", "default": 0,
        "apply_timing": "Applies to the next cast or transcode restart.",
    },
    "aspect_override": {
        "group": "Picture and delivery",
        "title": "Aspect ratio",
        "description": "Stretch can distort the picture. Changes appear in the scrub preview and apply to the next cast.",
        "kind": "choice", "default": "original",
        "apply_timing": "Applies to the next cast.",
    },
    "direct": {
        "group": "Picture and delivery",
        "title": "Direct play when supported",
        "description": "Send a compatible file unchanged; sound filters and rotation may require conversion.",
        "kind": "boolean", "default": True,
        "apply_timing": "Applies to the next cast.",
    },
    "keep_streaming": {
        "group": "Picture and delivery",
        "title": "Keep casting after closing",
        "description": "Chromecast may continue playing; DLNA's local server always stops on exit.",
        "kind": "boolean", "default": True,
        "apply_timing": "Applies when SmoothCast closes.",
    },
    "auto_crop": {
        "group": "Picture and delivery",
        "title": "Crop black bars automatically",
        "description": "Detects letterboxing before a transcode and crops it; adds a few seconds to a cast start.",
        "kind": "boolean", "default": False,
        "apply_timing": "Applies to the next transcode.",
    },
    "auto_deinterlace": {
        "group": "Picture and delivery",
        "title": "Deinterlace automatically",
        "description": "Only when the film is clearly interlaced; progressive video is never touched.",
        "kind": "boolean", "default": False,
        "apply_timing": "Applies to the next transcode.",
    },
    "picture_brightness": {
        "group": "Colour adjustments",
        "title": "Brightness",
        "description": "Applies live to the running cast, and to the preview and the next cast.",
        "kind": "number", "default": 0.0,
        "min": -0.5, "max": 0.5, "step": 0.05,
        "apply_timing": "Applies live while a cast is running.",
    },
    "picture_contrast": {
        "group": "Colour adjustments",
        "title": "Contrast",
        "description": "Applies live to the running cast, and to the preview and the next cast.",
        "kind": "number", "default": 1.0,
        "min": 0.5, "max": 1.5, "step": 0.05,
        "apply_timing": "Applies live while a cast is running.",
    },
    "picture_saturation": {
        "group": "Colour adjustments",
        "title": "Saturation",
        "description": "Applies live to the running cast, and to the preview and the next cast.",
        "kind": "number", "default": 1.0,
        "min": 0.0, "max": 2.0, "step": 0.05,
        "apply_timing": "Applies live while a cast is running.",
    },
    "picture_hue": {
        "group": "Colour adjustments",
        "title": "Hue (degrees)",
        "description": "Applies live to the running cast, and to the preview and the next cast.",
        "kind": "number", "default": 0.0,
        "min": -180.0, "max": 180.0, "step": 5.0,
        "apply_timing": "Applies live while a cast is running.",
    },
    "audio": {
        "group": "Audio",
        "title": "Sound profile",
        "description": "Original preserves the mix; Dialogue boosts speech; Night tames loud passages.",
        "kind": "choice", "default": "dialogue",
        "apply_timing": "Applies to the next cast or encoder restart.",
    },
    "compressor_preset": {
        "group": "Audio", "title": "Compressor preset",
        "description": "Dialogue and spikes keeps adverts and action near the level of speech. Choose another preset for films, speech, late-night listening or gentle music processing. Applies only to Dialogue on the Cast encoder.",
        "kind": "choice", "default": dialogue_compressor.DEFAULT_PRESET, "web_only": True,
        "choices": (("Original multiband", "legacy"), *(
            (label, name) for name, (label, _values) in dialogue_compressor.PRESETS.items()),
            ("Custom", dialogue_compressor.CUSTOM)),
        "apply_timing": "Applies to the next cast or encoder restart.",
    },
    **{dialogue_compressor.config_key(name): {
        "group": "Audio", "title": "Compressor " + name.replace("_db", "").replace("_ms", "").replace("_", " "),
        "description": "Custom compressor value"
                       + (f" in {unit}" if unit else " (0 dry to 1 fully compressed)")
                       + f", {low:g} to {high:g}; used when the compressor preset is Custom.",
        "kind": "number", "web_only": True,
        "default": dialogue_compressor.settings_for(dialogue_compressor.DEFAULT_PRESET)[name],
        "min": low, "max": high, "step": 0.1, **({"unit": unit} if unit else {}),
        "apply_timing": "Applies to the next cast or encoder restart.",
    } for name, (low, high, _neutral) in dialogue_compressor.RANGES.items()
        for unit in (dialogue_compressor.UNITS[name],)},
    "audio_gain": {
        "group": "Audio",
        "title": "Dialogue loudness boost",
        "description": "Additional level in dB (0–24); effective when dialogue processing is enabled.",
        "kind": "number", "default": 6.0,
        "min": 0.0, "max": 24.0, "step": 1.0, "unit": "dB",
        "apply_timing": "Applies to the next cast or encoder restart.",
    },
    "audio_loudness": {
        "group": "Audio",
        "title": "Loudness normalisation",
        "description": "EBU R128 loudness with true-peak limiting — applies on the next (re)start",
        "kind": "choice", "default": "off",
        "apply_timing": "Applies to the next cast or encoder restart.",
    },
    "ducking_db": {
        "group": "Audio",
        "title": "Ducking level",
        "description": "Planned level in dB (-24 to 0) that music or "
                       "background audio drops by while dialogue is speaking; 0 means no ducking.",
        "kind": "number", "default": -12.0,
        "min": -24.0, "max": 0.0, "step": 1.0, "unit": "dB",
        "apply_timing": "Applies to a later cast once encoder support lands; saved only: not yet applied.",
    },
    "subtitle_boost_db": {
        "group": "Audio",
        "title": "Subtitle dialogue boost",
        "description": "Planned extra dialogue level in dB (0 to 12) while subtitles "
                       "are on; 0 means no boost.",
        "kind": "number", "default": 0.0,
        "min": 0.0, "max": 12.0, "step": 1.0, "unit": "dB",
        "apply_timing": "Applies to a later cast once encoder support lands; saved only: not yet applied.",
    },
    "audio_sync_ms": {
        "group": "Audio",
        "title": "Default lip-sync delay",
        "description": "Default sound delay in ms (-5000 to 5000) for new casts. "
                       "A saved per-film delay takes precedence; positive delays sound, "
                       "negative brings it earlier, and 0 adds no default delay.",
        "kind": "number", "default": 0.0,
        "min": -5000.0, "max": 5000.0, "step": 50.0, "unit": "ms",
        "apply_timing": "Applies to the next cast or encoder restart unless that film has a saved delay.",
    },
    "music_autogain": {
        "group": "Audio",
        "title": "Music autogain",
        "description": "Match tracks to -16 LUFS.",
        "kind": "boolean", "default": False,
        "apply_timing": "Applies to the next cast or restart.",
    },
    "strip_mode": {
        "group": "Audio",
        "title": "Master strip mode",
        "description": "Manual applies the saved Bass/Mid/Top/Trim values to Cast encodes. "
                       "Autogain leaves these manual filters off until you set one away from 0; "
                       "loudness normalisation is separate.",
        "kind": "choice", "default": "autogain",
        "choices": (("Autogain", "autogain"), ("Manual", "manual")),
        "apply_timing": "Applies to the next cast or encoder restart.",
    },
    "strip_bass": {
        "group": "Audio",
        "title": "Master bass",
        "description": "Low-shelf master strip level, -12 to +12 dB; 0 is neutral.",
        "kind": "number", "default": 0.0,
        "min": -12.0, "max": 12.0, "step": 0.5, "unit": "dB",
        "apply_timing": "Applies to the room's filtered audio chain at the next (re)start.",
    },
    "strip_mid": {
        "group": "Audio",
        "title": "Master mid",
        "description": "Peaking master strip level around 1 kHz, -12 to +12 dB; 0 is neutral.",
        "kind": "number", "default": 0.0,
        "min": -12.0, "max": 12.0, "step": 0.5, "unit": "dB",
        "apply_timing": "Applies to the room's filtered audio chain at the next (re)start.",
    },
    "strip_top": {
        "group": "Audio",
        "title": "Master top",
        "description": "High-shelf master strip level, -12 to +12 dB; 0 is neutral.",
        "kind": "number", "default": 0.0,
        "min": -12.0, "max": 12.0, "step": 0.5, "unit": "dB",
        "apply_timing": "Applies to the room's filtered audio chain at the next (re)start.",
    },
    "strip_trim": {
        "group": "Audio",
        "title": "Master trim",
        "description": "Master output gain, -12 to +12 dB; 0 is neutral.",
        "kind": "number", "default": 0.0,
        "min": -12.0, "max": 12.0, "step": 0.5, "unit": "dB",
        "apply_timing": "Applies to the room's filtered audio chain at the next (re)start.",
    },
    "eq_preset": {
        "group": "Audio",
        "title": "Channel EQ preset",
        "description": "Saved parametric EQ curve (flat, speech, warm vocal and others). The plot shows the filter response; a safety limiter stops boosts clipping. Applied to Cast encodes.",
        "kind": "choice", "default": parametric_eq.DEFAULT, "web_only": True,
        "choices": (*((label, name) for name, (label, _bands) in parametric_eq.PRESETS.items()),
                    ("Custom", parametric_eq.CUSTOM)),
        "apply_timing": "Applies to the next cast or encoder restart.",
    },
    "eq_bands": {
        "group": "Audio",
        "title": "Channel EQ bands",
        "description": "Per-band type, frequency (20 Hz to 20 kHz), gain (-15 to +15 dB) and Q (0.1 to 10) of the custom curve. Saving bands selects the Custom preset. Applied to Cast encodes.",
        "kind": "eq_bands", "default": "", "web_only": True,
        "apply_timing": "Applies to the next cast or encoder restart.",
    },
    "eq_bypass": {
        "group": "Audio",
        "title": "Bypass channel EQ",
        "description": "Switch the channel EQ off without losing its preset. Applied to Cast encodes.",
        "kind": "boolean", "default": False, "web_only": True,
        "apply_timing": "Applies to the next cast or encoder restart.",
    },
    "preferred_audio_languages": {
        "group": "Audio",
        "title": "Preferred audio languages",
        "description": "Comma-separated, most wanted first (for example ja, en). Empty keeps the file's default track.",
        "kind": "languages", "default": [], "web_only": True,
        "apply_timing": "Applies to the next cast or encoder restart.",
    },
    "preferred_subtitle_languages": {
        "group": "Captions",
        "title": "Preferred subtitle languages",
        "description": "Comma-separated, most wanted first (for example en). Empty keeps the previous behaviour.",
        "kind": "languages", "default": [], "web_only": True,
        "apply_timing": "Applies to the next cast or encoder restart.",
    },
    "language_overrides": {
        "group": "Audio",
        "title": "Per-series language overrides",
        "description": "One series per line or separated by |, like: some show: audio=fr, en; subs=en. Empty clears them.",
        "kind": "overrides", "default": "", "web_only": True,
        "apply_timing": "Applies to the next cast or encoder restart.",
    },
    "subs": {
        "group": "Captions",
        "title": "Subtitle source",
        "description": "Off, automatic sidecar/MKV, external file, or embedded MKV text.",
        "kind": "choice", "default": "auto",
        # The shared desktop choices (#54), never a divergent subset: a saved
        # ``pick`` (external file chosen in Folders) used to validate against this
        # list, fail, and fall back to the default, so Settings showed "Automatic"
        # for a setting that was really on "Choose a file…".
        "apply_timing": "Applies to the next cast or encoder restart.",
    },
    "external_duration_lookup": {
        "group": "Shared room",
        "title": "Look up external video duration",
        "description": "Sends the exact public YouTube video ID to the isolated metadata worker, and lets "
                       "the host fetch YouTube's caption text for a live transcript. On by default; disable to avoid sending public video IDs. Never sends private URLs or file paths.",
        "kind": "boolean", "default": True,
        "apply_timing": "Applies to the next external video.",
    },
    "transcribe_unasked": {
        "group": "Captions",
        "title": "Transcribe films in Up Next by itself",
        "description": "Reads the speech of every film on this computer that joins Up Next, one after another, without anybody pressing Transcribe. It waits while a film is prepared for the TV. It keeps about two processor cores busy, so a laptop gets warm and its battery empties faster. Needs the speech engine, which is never installed by itself.",
        "kind": "boolean", "default": False,
        "apply_timing": "Applies immediately.",
    },
    "speech_model": {
        "group": "Captions",
        "title": "Speech model for transcripts",
        "description": "A more accurate model makes fewer mistakes, most of all outside English; for several people talking in English the difference is small. The more accurate one takes about two to four times as long and needs 1.7 GB of free memory, the most accurate about five times and 2.7 GB; it can write a line where nobody speaks. Each is a separate download, made only when you press its button. Texts that are finished stay as they are.",
        "kind": "choice", "default": "standard",
        "choices": (("Standard", "standard"), ("More accurate, slower", "small"), ("Most accurate, slowest", "turbo")),
        "apply_timing": "Applies to the next film that is transcribed.",
    },
    "keep_transcripts": {
        "group": "Captions",
        "title": "Keep transcripts on this computer",
        "description": "Keeps the text of transcribed films in a private folder on this computer, so it is there again after a restart and when a film comes back. Everyone in the room can read it while its film is there. Sound is not kept and nothing is sent anywhere. Switching this off deletes every kept transcript.",
        "kind": "boolean", "default": False,
        "apply_timing": "Applies immediately.",
    },
    "external_title_duration_lookup": {
        "group": "Shared room",
        "title": "Look up media details and artwork",
        "description": "Sends a receiver-reported title and, for songs, artist and album, plus any year or episode to fixed Apple, TVmaze and Wikidata catalogues for exact-match release year, runtime, genres, synopsis and verified information links. "
                       "For local and mesh video, sends a parsed media title (including titles without a year), release year or series/episode identity for artwork; ambiguous matches are not accepted. No private paths, file bytes or stream URLs are sent. Turn off to disable catalogue artwork lookup; local artwork remains available. IMDb ratings are not scraped.",
        "kind": "boolean", "default": True,
        "apply_timing": "Applies to media artwork and the next external stream.",
    },
    "burn_subs": {
        "group": "Captions",
        "title": "Burn subtitles into the video",
        "description": "For receivers that cannot display separate captions; needs encoding.",
        "kind": "boolean", "default": False,
        "apply_timing": "Applies to the next cast or transcode restart.",
    },
    "subtitle_style": {
        "group": "Captions",
        "title": "Subtitle appearance",
        "description": "For plain-text subtitles only; applies on the next cast or encoder restart. ASS/SSA keep their authored styling.",
        "kind": "choice", "default": "default",
        "apply_timing": "Applies to the next cast or encoder restart.",
    },
    "color_scheme": {
        "group": "Theme",
        "title": "Colour scheme", "description": "A manual choice turns off automatic day/night switching.",
        "kind": "choice", "default": "prefer-dark", "apply_timing": "Applies immediately.",
    },
    "auto_theme": {
        "group": "Theme",
        "title": "Switch theme by time of day", "description": "Use a light theme during the day and a dark theme at night.",
        "kind": "boolean", "default": False, "apply_timing": "Applies immediately.",
    },
    "accent": {
        "group": "Theme",
        "title": "Accent colour", "description": "Highlights buttons, sliders and switches. Every option keeps text readable; Default restores the original blue.",
        "kind": "choice", "default": "default", "apply_timing": "Applies immediately.",
    },
    "density": {
        "group": "Theme",
        "title": "Interface density", "description": "Scales spacing and control sizes. Long text wraps in narrow windows and under large fonts instead of being clipped.",
        "kind": "choice", "default": "comfortable", "apply_timing": "Applies immediately.",
    },
    "autonext": {
        "group": "Queue behaviour",
        "title": "Autoplay next queue item",
        "description": "Play the next item in Up Next when the current one finishes; stop at the end unless repeat is enabled.",
        "kind": "boolean", "default": DEFAULT_AUTO_NEXT,
        "apply_timing": "Applies when the current item finishes.",
    },
    "skip_intro_auto": {
        "group": "Queue behaviour",
        "title": "Skip intros automatically",
        "description": "When a file's chapters name an intro or recap, jump past it after a moment "
                       "instead of only showing the Skip button. Needs the room open on one device.",
        "kind": "boolean", "web_only": True, "default": False,
        "apply_timing": "Applies from the next intro.",
    },
    "auto_transcript": {
        "group": "Queue behaviour",
        "title": "Transcribe films automatically",
        "description": "Off by default. Starts the live transcript by itself when a film file on this computer "
                       "plays. It uses the processor while it runs, and needs the speech engine from Smart "
                       "Subtitles. YouTube videos still need Start transcript.",
        "kind": "boolean", "web_only": True, "default": False,
        "apply_timing": "Applies to the film playing now. Switching it off stops a transcript it started.",
    },
    "loop": {
        "group": "Queue behaviour",
        "title": "Repeat current film",
        "description": "Repeat this film instead of advancing the queue.",
        "kind": "boolean", "default": False,
        "apply_timing": "Applies when the current item finishes.",
    },
    "loop_all": {
        "group": "Queue behaviour",
        "title": "Repeat the whole queue",
        "description": "After the final item, return to the first.",
        "kind": "boolean", "default": False,
        "apply_timing": "Applies when the last queue item finishes.",
    },
    "auto_shutdown": {
        "group": "Queue behaviour",
        "title": "Close app after the final film",
        "description": "Close SmoothCast when playback finishes; receiver behaviour follows the keep-casting setting.",
        "kind": "boolean", "default": False,
        "apply_timing": "Applies when the last queue item finishes.",
    },
    "sleep_fade_seconds": {
        "group": "Queue behaviour",
        "title": "Sleep timer fade-out",
        "description": "Lowers the receiver volume over this many seconds before the sleep timer "
                       "stops playback, then restores it. 0 turns the fade off.",
        "kind": "number", "web_only": True, "default": 30,
        "min": 0.0, "max": 600.0, "step": 1.0, "unit": "s", "integer": True,
        "apply_timing": "Applies the next time the sleep timer is set.",
    },
    "notifications": {
        "group": "Playback alerts",
        "title": "Show in-app playback alerts",
        "description": "Keep finished, error and receiver-offline notices in the activity console "
                       "and show a short in-app toast while the window is unfocused.",
        "kind": "boolean", "default": True,
        "apply_timing": "Applies immediately.",
    },
    "show_cover_art": {
        "group": "Artwork",
        "title": "Show cover art",
        "description": "Use a track's embedded artwork; turn off to keep the plain slate.",
        "kind": "boolean", "default": True,
        "apply_timing": "Applies immediately.",
    },
    "portal_screens": {
        "group": "Shared room",
        "title": "Let room browsers play the queue",
        "description": "Paired phones and TVs can act as screens or speakers.",
        "kind": "boolean", "default": True,
        "apply_timing": "Applies after a room restart.",
    },
    "tv_apps": {
        "group": "Shared room",
        "title": "Answer Jellyfin apps on TVs",
        "description": "Jellyfin apps on this network can sign in, browse your shared library folders and play from them. "
                       "Once it is on, the Mesh tab shows what to do on the TV, under Screens.",
        "kind": "boolean", "default": False,
        "apply_timing": "Applies within a few seconds.",
    },
    "portal_https": {
        "group": "Shared room",
        "title": "Also serve the room over HTTPS",
        "description": "Lets phones use their microphone for karaoke. Needs a certificate your devices already trust; "
                       "the plain address keeps working.",
        "kind": "boolean", "default": False,
        "apply_timing": "Applies after a room restart.",
    },
    "house_pin_enabled": {
        "group": "Shared room",
        "title": "Require a house PIN to join",
        "description": "Only needed if people you don't trust use your Wi-Fi. Applies the next time the room restarts.",
        "kind": "boolean", "default": False,
        "apply_timing": "Applies after a room restart.",
    },
    "portal_link_youtube": {
        "group": "Shared room",
        "title": "Let guests acquire YouTube links",
        "description": "Authorised single videos only. Downloads need an isolated worker. "
                       "Takes effect after a room restart.",
        "kind": "boolean", "default": True,
        "apply_timing": "Applies after a room restart.",
    },
    "portal_link_magnet": {
        "group": "Shared room",
        "title": "Let guests acquire BitTorrent magnets",
        "description": "Authorised public torrents only; Linux only for now, and on Ubuntu only from the .deb package. Requires aria2c, FFprobe and an isolated host worker "
                       "with restricted network access. Takes effect after a room restart.",
        "kind": "boolean", "default": True,
        "apply_timing": "Applies after a room restart.",
    },
    "mesh_remote_acquisition": {
        "group": "Shared room",
        "title": "Use other rooms' workers to fetch links",
        "description": "Lets this room hand authorised link downloads to trusted mesh peers.",
        "kind": "boolean", "web_only": True, "default": True,
        "apply_timing": "Applies to the next acquisition.",
    },
    "mesh_accept_acquisition": {
        "group": "Shared room",
        "title": "Fetch links for other rooms",
        "description": "Lets trusted mesh peers use this computer's isolated worker to fetch authorised links.",
        "kind": "boolean", "web_only": True, "default": True,
        "apply_timing": "Applies to the next acquisition.",
    },
    "idle_join_slate": {
        "group": "Shared room",
        "title": "Show join code on the TV when idle",
        "description": "Cast a QR code and address to the selected Google Cast TV when nothing "
                       "is playing and no other app is running.",
        "kind": "boolean", "default": False,
        "apply_timing": "Applies when playback stops.",
    },
    "portal_port": {
        "group": "Shared room",
        "title": "Room remote port",
        "description": "Automatic uses TCP 8080 on the selected LAN interface. Set a fixed high port only when needed.",
        "kind": "number", "default": 0,
        "min": 0.0, "max": 65535.0, "step": 1.0, "integer": True,
        "apply_timing": "Applies on the next launch.",
    },
    "update_channel": {
        "group": "Updates",
        "title": "Update channel",
        "description": "Develop (default) receives frequent tested builds; Main follows releases. "
                       "Only read-only checks work so far; installing safely in the background is pending.",
        "kind": "choice", "default": "develop",
        "apply_timing": "Applies to the next update check.",
    },
    "check_release_updates": {
        "group": "Updates",
        "title": "Check for releases on startup",
        "description": "Off by default. Uses the Internet only when enabled, after "
                       "the window appears; a check never changes the running code.",
        "kind": "boolean", "default": False,
        "apply_timing": "Applies on the next launch.",
    },
    "release_check_verify": {
        "group": "Updates",
        "title": "Require a trusted signature",
        "description": "On by default. Updates without a signature trusted by "
                       "your Git keyring are not offered as safe to install.",
        "kind": "boolean", "default": True,
        "apply_timing": "Applies to the next update check.",
    },
    "auto_update_installed": {
        "group": "Updates",
        "title": "Automatically stage installed updates",
        "description": "Off by default. When enabled, installed Linux builds stage develop updates "
                       "and switch only when playback is safe.",
        "kind": "boolean", "default": False,
        "apply_timing": "Applies to the next scheduled update.",
    },
    "lower_ffmpeg_priority": {
        "group": "Picture and delivery",
        "title": "Run FFmpeg at lower priority",
        "description": "On by default. Keeps the computer responsive while converting video.",
        "kind": "boolean", "web_only": True, "default": True,
        "apply_timing": "Applies to the next encoder start.",
    },
    "cache_cap_mb": {
        "group": "Picture and delivery",
        "title": "Conversion scratch limit (MB)",
        "description": "Largest scratch space one DLNA conversion may use. 0 means unlimited.",
        "kind": "number", "web_only": True, "default": 8192,
        "min": 0.0, "max": 1000000.0, "step": 256.0, "integer": True,
        "apply_timing": "Applies to the next conversion.",
    },
    "mesh_backups": {
        "group": "Shared room",
        "title": "Back up my files to another computer",
        "description": "Copies files you upload or torrent from this computer to another computer in "
                       "your mesh, checked byte for byte. Guests' uploads are never copied. "
                       "Each computer keeps at most 20 GB of backups.",
        "kind": "boolean", "web_only": True, "default": False,
        "apply_timing": "Applies within a minute.",
    },
    "mesh_cache_gb": {
        "group": "Shared room",
        "title": "Mesh cache size (GB)",
        "description": "Most disk space this computer's mesh cache may use. Media sent with "
                       "Upload and cast is cached in the background only while it fits; "
                       "nothing already cached is removed to make room for it. 0 keeps nothing.",
        "kind": "number", "web_only": True, "default": 20,
        "min": 0.0, "max": 100000.0, "step": 1.0, "integer": True,
        "apply_timing": "Applies to the next upload or mesh copy.",
    },
    "hls_port": {
        "group": "Picture and delivery",
        "title": "Streaming port",
        "description": "Preferred port for the local video stream. A free port is used if it is taken.",
        "kind": "number", "web_only": True, "default": 8767,
        "min": 1024.0, "max": 65535.0, "step": 1.0, "integer": True,
        "apply_timing": "Applies on the next launch.",
    },
    "jank_watchdog": {
        "group": "Playback alerts",
        "title": "Log interface stalls",
        "description": "Off by default. Records when the main loop stalls, for diagnostics bundles.",
        "kind": "boolean", "web_only": True, "default": False,
        "apply_timing": "Applies on the next launch.",
    },
    "prefetch_next_item": {
        "group": "Queue behaviour",
        "title": "Prepare the next queued item early",
        "description": "Off by default. Speeds up the start of the next item, but uses bandwidth and disk, "
                       "and only while the playback buffer is healthy.",
        "kind": "boolean", "web_only": True, "default": False,
        "apply_timing": "Applies to the next queued item.",
    },
}

# Controls that would do nothing yet. The page and the API neither list nor accept them; a value
# saved earlier stays in the config and is ignored. Remove a key here to offer it again (#10280).
# prefetch_next_item: no queue path records a link, and the daemon never starts the loop (#8193).
WITHHELD_CONTROLS: dict[str, HostControl] = {
    key: HOST_CONTROLS.pop(key) for key in ("prefetch_next_item",)}

# First step of splitting the mixed /api/settings route (#7615): keys that stay
# host-only because they change machine reach, trust, updates or the room's own
# admission. Every other catalogue key is a shared media/appearance control that
# a later guest-readable route may expose; tests keep this list exhaustive.
HOST_ADMIN_KEYS: frozenset[str] = frozenset({
    "portal_port", "hls_port", "house_pin_enabled", "portal_screens", "tv_apps", "portal_https",
    "portal_link_youtube", "portal_link_magnet",
    "mesh_remote_acquisition", "mesh_accept_acquisition", "mesh_cache_gb", "mesh_backups",
    "cache_cap_mb", "auto_shutdown", "lower_ffmpeg_priority",
    "update_channel", "check_release_updates", "release_check_verify",
    "auto_update_installed", "external_duration_lookup", "auto_transcript",
    "external_title_duration_lookup", "prefetch_next_item", "keep_transcripts", "transcribe_unasked", "speech_model",
}) - WITHHELD_CONTROLS.keys()
SHARED_MEDIA_KEYS: frozenset[str] = frozenset(HOST_CONTROLS) - HOST_ADMIN_KEYS
# The sound controls guests may also change (owner 2026-12-25). Nothing else is writable by a guest.
AUDIO_KEYS: frozenset[str] = frozenset(
    key for key in SHARED_MEDIA_KEYS if HOST_CONTROLS[key]["group"] == "Audio")
_AUDIO_ORDER = tuple(sorted(AUDIO_KEYS))


# Desktop Preferences that cannot cross the browser boundary because they name a
# host filesystem path or are runtime state. Each stays reachable on the
# computer; the browser still lists every one of them read-only via
# ``host_local_html`` with the reason it stays local, and the parity ratchet
# treats this map as the only sanctioned exemption (#635).
HOST_LOCAL_ONLY: dict[str, dict[str, str]] = {
    "room_name": {
        "title": "Room name",
        "reason": "Renamed with the dedicated room control, which only the host session may use.",
    },
    "library_folders": {
        "title": "Library folders",
        "reason": "Edited by the host in the Folders section; guests never see paths.",
    },
    "storage_folder": {
        "title": "Buffering & upload storage",
        "reason": "Edited by the host in the Folders section; guests never see paths.",
    },
    "subtitle_search_folders": {
        "title": "Subtitle search folders",
        "reason": "Edited by the host in the Folders section; guests never see paths.",
    },
    "sleep_timer_deadline": {
        "title": "Sleep timer deadline",
        "reason": "Sleep-timer runtime state, changed from the player.",
    },
}


class HostSettingError(ValueError):
    """A rejected host setting. ``message`` is authored copy that is safe to show."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def _choices_for(key: str, descriptor: HostControl) -> tuple[tuple[str, str | int], ...]:
    custom = descriptor.get("choices")
    if custom:
        return cast(tuple[tuple[str, str | int], ...], custom)
    import preference_choices  # deferred: it pulls loudness (subprocess) into core importers
    return preference_choices.OPTIONS[key]


def _parse_overrides(value: object) -> dict[str, dict[str, list[str]]]:
    """Parse ``series: audio=fr, en; subs=en`` entries (newline or ``|`` separated)."""
    import language_prefs  # deferred: keep catalogue imports light
    if isinstance(value, dict):
        return language_prefs.clean_overrides(value)
    if not isinstance(value, str) or len(value) > 8000:
        raise HostSettingError("Enter overrides like: some show: audio=fr; subs=en")
    result: dict[str, dict[str, list[str]]] = {}
    for line in value.replace("|", "\n").splitlines():
        if not line.strip():
            continue
        series, sep, rest = line.rpartition(":")
        if not sep or not series.strip():
            raise HostSettingError("Each override needs a series name, a colon, then audio= and/or subs=")
        entry: dict[str, list[str]] = {}
        for part in rest.split(";"):
            if not part.strip():
                continue
            name, eq, langs = part.partition("=")
            field = {"audio": "audio", "subs": "subtitles", "subtitles": "subtitles"}.get(name.strip().lower())
            if not eq or field is None:
                raise HostSettingError("Use audio=... and subs=... after the series name")
            entry[field] = language_prefs.clean_languages([x.strip() for x in langs.split(",")])
        if not any(entry.values()):
            raise HostSettingError("Give at least one language for " + series.strip())
        result[series.strip()] = entry
    return language_prefs.clean_overrides(result)


def _format_overrides(value: object) -> str:
    import language_prefs
    lines = []
    for series, entry in language_prefs.clean_overrides(value).items():
        parts = [f"{label}={', '.join(entry[field])}"
                 for field, label in (("audio", "audio"), ("subtitles", "subs")) if entry.get(field)]
        lines.append(f"{series}: " + "; ".join(parts))
    return " | ".join(lines)


def _compressor_snapshot_parameters(value: object) -> dict[str, object]:
    """Require exactly the eight scalar compressor parameters, without partial updates."""
    if not isinstance(value, dict) or set(value) != set(dialogue_compressor.RANGES):
        raise HostSettingError("A compressor snapshot needs all eight parameters")
    return {name: validate_host_setting(dialogue_compressor.config_key(name), value[name])[1]
            for name in dialogue_compressor.RANGES}


def _compressor_snapshot(value: dict) -> dict:
    """Validated compare-and-set envelope for restoring a saved Custom compressor.

    POST the existing compressor_preset key with an object containing parameters
    and expected (preset and parameters observed before the restore). Ordinary
    string preset selections keep their existing semantics. The HTTP and owner
    boundaries both validate this envelope; normalization is idempotent.
    """
    if set(value) != {"parameters", "expected"}:
        raise HostSettingError("A compressor snapshot needs parameters and expected settings")
    expected = value["expected"]
    if not isinstance(expected, dict) or set(expected) != {"preset", "parameters"}:
        raise HostSettingError("A compressor snapshot needs the previous preset and parameters")
    if not isinstance(expected["preset"], str):
        raise HostSettingError("Choose one of the listed presets")
    _, preset = validate_host_setting("compressor_preset", expected["preset"])
    return {"parameters": _compressor_snapshot_parameters(value["parameters"]),
            "expected": {"preset": preset,
                         "parameters": _compressor_snapshot_parameters(expected["parameters"])}}


def _eq_snapshot_state(value: object) -> dict:
    """Validate the complete EQ state; nested write envelopes are not states."""
    if not isinstance(value, dict) or set(value) != {"preset", "bands", "bypass"}:
        raise HostSettingError("An EQ snapshot needs a preset, bands and bypass state")
    if not isinstance(value["preset"], str):
        raise HostSettingError("Choose one of the listed EQ presets")
    _, preset = validate_host_setting("eq_preset", value["preset"])
    _, bands = validate_host_setting("eq_bands", value["bands"])
    _, bypass = validate_host_setting("eq_bypass", value["bypass"])
    return {"preset": preset, "bands": bands, "bypass": bypass}


def _eq_snapshot(value: dict) -> dict:
    """Validate both sides of an atomic EQ compare-and-set operation."""
    if set(value) != {"state", "expected"}:
        raise HostSettingError("An EQ snapshot needs state and expected settings")
    return {"state": _eq_snapshot_state(value["state"]),
            "expected": _eq_snapshot_state(value["expected"])}


def validate_host_setting(key: object, value: object) -> tuple[str, object]:
    """Validate the host-authorized allowlist and exact value types."""
    if not isinstance(key, str) or key not in HOST_CONTROLS:
        raise HostSettingError("That host setting cannot be changed from the web room")
    descriptor = HOST_CONTROLS[key]
    if key == "compressor_preset" and isinstance(value, dict):
        return key, _compressor_snapshot(value)
    if key == "eq_preset" and isinstance(value, dict):
        return key, _eq_snapshot(value)
    if descriptor["kind"] == "languages":
        if isinstance(value, str):
            value = [part for part in value.replace(";", ",").split(",")]
        if not isinstance(value, (list, tuple)) or len(value) > 32 or any(
                not isinstance(item, str) for item in value):
            raise HostSettingError("Enter language names or codes separated by commas")
        import language_prefs  # deferred: keep catalogue imports light
        return key, language_prefs.clean_languages([item.strip() for item in value])
    if descriptor["kind"] == "overrides":
        return key, _parse_overrides(value)
    if descriptor["kind"] == "eq_bands":
        if value == "" or (isinstance(value, list) and not value):
            return key, []  # no custom bands: the chosen preset applies
        try:
            return key, parametric_eq.parse_bands(value)
        except ValueError as exc:
            raise HostSettingError(str(exc)) from exc
    if descriptor["kind"] == "boolean":
        if type(value) is not bool:
            raise HostSettingError("That setting must be on or off")
        return key, value
    if descriptor["kind"] == "number":
        low = float(cast(float, descriptor.get("min", 0.0)))
        high = float(cast(float, descriptor.get("max", 24.0)))
        message = f"That setting must be a number from {low:g} to {high:g}"
        if type(value) not in (int, float, str):
            raise HostSettingError(message)
        try:
            number = float(cast("int | float | str", value))
        except (TypeError, ValueError, OverflowError) as exc:
            raise HostSettingError(message) from exc
        if not math.isfinite(number) or not low <= number <= high:
            raise HostSettingError(message)
        if descriptor.get("integer"):
            number = int(round(number))
            if key == "portal_port" and number != 0 and not 49152 <= number <= 65535:
                raise HostSettingError("Choose 0 for automatic port 8080 or a value from 49152 to 65535")
        return key, number
    for _label, choice in _choices_for(key, descriptor):
        if type(choice) is type(value) and choice == value:
            return key, value
        # HTML select values are strings; restore typed integer choices before
        # they reach the saved config or GTK owner.
        if type(choice) is int and isinstance(value, str) and str(choice) == value:
            return key, choice
    raise HostSettingError("Choose one of the listed options")


def host_setting_values(config: object) -> dict[str, object]:
    """Return only the allowlisted, validated values safe for the host UI."""
    values = config if isinstance(config, dict) else {}
    result: dict[str, object] = {}
    for key, descriptor in HOST_CONTROLS.items():
        value = values.get(key, descriptor["default"])
        if key == "portal_port" and values.get("portal_port_custom") is not True:
            value = 0
        if descriptor["kind"] == "overrides":
            result[key] = _format_overrides(value)
            continue
        if descriptor["kind"] == "eq_bands":
            result[key] = parametric_eq.format_bands(value)
            continue
        try:
            # A snapshot is a write envelope, never a persisted preset or a read value.
            if key in ("compressor_preset", "eq_preset") and not isinstance(value, str):
                raise HostSettingError("Choose one of the listed presets")
            _key, safe = validate_host_setting(key, value)
        except ValueError:
            safe = descriptor["default"]
        result[key] = safe
    return result


def audio_values_revision(values: dict[str, object]) -> str:
    """Name a set of read-back sound settings: a digest of what any guest may already read."""
    shown = json.dumps([values.get(key) for key in _AUDIO_ORDER], default=str)
    return hashlib.sha256(shown.encode("utf-8", "replace")).hexdigest()[:16]


@functools.lru_cache(maxsize=8)
def _audio_revision(raw: str) -> str:
    return audio_values_revision(host_setting_values(json.loads(raw)))


def audio_revision(config: object) -> str:
    """A short token that changes when the shared sound settings change (#10336).

    It goes to guests in the room status, so it is made only from the values they may read, as
    they read them: neither a host-only setting nor an unreadable stored value can move it.
    """
    values = config if isinstance(config, dict) else {}
    return _audio_revision(json.dumps({key: values[key] for key in _AUDIO_ORDER if key in values},
                                      sort_keys=True, default=str))


def page_for_group(group: str) -> str:
    """Return the desktop Preferences page that owns *group*, in page order."""
    for page, groups in PREFERENCES:
        if any(name == group for name, _summary in groups):
            return page
    raise KeyError(f"Unknown Preferences group: {group}")


# Settings that are best left at their defaults unless the user has a specific need.
ADVANCED_SETTING_REASONS = {
    "rotation": "Change only for sideways or upside-down video; rotation needs conversion.",
    "aspect_override": "Change if a source has incorrect aspect metadata or you deliberately want to fill the screen.",
    "direct": "Disable to force conversion when a receiver cannot play an otherwise compatible file.",
    "auto_crop": "Enable for films with unwanted baked-in black bars; detection adds startup work.",
    "auto_deinterlace": "Enable for older television or camcorder footage with visible combing.",
    "picture_brightness": "Raise for a dark picture or lower if shadows look washed out.",
    "picture_contrast": "Raise for a flat picture or lower if highlights and shadows lose detail.",
    "picture_saturation": "Raise for muted colours or lower if colours look unnatural.",
    "picture_hue": "Change only to correct a noticeable colour cast; zero preserves the original hues.",
    "audio_gain": "Raise if dialogue remains too quiet; reduce if speech sounds overprocessed.",
    "audio_loudness": "Enable to reduce volume differences between programmes.",
    "music_autogain": "Enable if consecutive songs have noticeably different loudness.",
    "language_overrides": "Use when one series needs different languages from your general preferences.",
    "burn_subs": "Enable if a television cannot display the separate text track.",
    "external_title_duration_lookup": "Disable to stop online title, artwork and metadata lookups; cached and receiver-reported details still work.",
    "portal_port": "Keep 0 to prefer 8080 and retry it at startup; set a fixed high port only for a planned network configuration.",
    "hls_port": "Change only to avoid a port conflict or satisfy a local firewall configuration.",
    "mesh_cache_gb": "Raise to keep more media ready on this computer for the mesh; lower to reserve disk space for other uses.",
    "cache_cap_mb": "Raise for large conversions when disk space permits; lower to reserve space for other applications.",
    "lower_ffmpeg_priority": "Disable only on a dedicated encoder if conversion is too slow; other applications may become less responsive.",
    "release_check_verify": "Keep enabled unless you deliberately administer an alternative trust policy.",
    "jank_watchdog": "Enable when investigating interface stalls; normally leave diagnostic logging off.",
    "mesh_remote_acquisition": "Disable if link downloads must stay on this computer.",
    "mesh_accept_acquisition": "Disable if this computer must not spend resources downloading for other rooms.",
    "mesh_backups": "Enable to protect your files against one computer failing; it spends bandwidth and disk on the other computer.",
}


def page_anchor(page: str) -> str:
    """Stable in-page anchor id for a Preferences page, e.g. ``settings-sound-subtitles``."""
    return "settings-" + "-".join("".join(c if c.isalnum() else " " for c in page.lower()).split())


# Jump targets for the Settings pane (#3148): (label, ((anchor id, ...))). The first anchor present
# and visible wins at runtime; every id must exist in the rendered pane (tests enforce it).
SETTINGS_JUMP_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("You and this browser", ("settingsYou",)),
    ("Playback and picture", ("settings-playback",)),
    ("Sound and subtitles", ("settings-sound-subtitles",)),
    ("Appearance and updates", ("settings-appearance",)),
    ("Library and folders", ("hostFolders",)),
    ("Room and receivers", ("roomAccessPanel", "roomLockPanel", "hostReceiversPanel")),
    ("Torrent sources and trackers", ("magnetSettingsPanel",)),
    ("Online film discovery", ("tmdbPanel",)),
    ("Media servers in this home", ("mediaServersPanel",)),
    ("Maintenance and diagnostics", ("hostMaintenance", "hostTransfer")),
    ("Kept on the computer", ("hostLocalSettings",)),
)


def settings_jump_html() -> str:
    """Anchor navigation plus a filter box for the long Settings pane.

    Links to sections the viewer cannot see (a guest, or a host panel still
    loading) are hidden by the page script; the sections stay in the document.
    """
    links = "".join(
        f'<a href="#{escape(targets[0])}" data-settings-jump="{escape(" ".join(targets))}">{escape(label)}</a>'
        for label, targets in SETTINGS_JUMP_GROUPS
    )
    options = "".join(
        f'<option value="{escape(targets[0])}">{escape(label)}</option>'
        for label, targets in SETTINGS_JUMP_GROUPS
    )
    return ('<div id="settingsJump" class="settings-jump" role="navigation" aria-label="Settings sections">'
            '<label for="settingsFilter">Find a setting</label>'
            '<input id="settingsFilter" type="search" autocomplete="off" maxlength="60" '
            'placeholder="Search settings" aria-describedby="settingsFilterStatus">'
            '<span id="settingsFilterStatus" class="field-hint" role="status" aria-live="polite"></span>'
            '<label for="settingsGroupSelect" class="settings-jump-select">Section</label>'
            f'<select id="settingsGroupSelect" class="settings-jump-select">{options}</select>'
            f'<span class="settings-jump-links">{links}</span></div>')


def host_controls_html() -> str:
    """Host-only controls; values arrive only after host authorization.

    Controls follow the same page/group order as the desktop Preferences window,
    so the browser mirrors the computer instead of one flat list.
    """
    pages: dict[str, dict[str, list[str]]] = {}
    for key, descriptor in HOST_CONTROLS.items():
        ident = "hostSetting-" + key
        help_id = ident + "-help"
        if descriptor["kind"] == "boolean":
            control = f'<input id="{ident}" type="checkbox" aria-describedby="{help_id}">'
        elif descriptor["kind"] == "overrides":
            control = (f'<input id="{ident}" type="text" maxlength="2000" autocomplete="off" '
                       f'spellcheck="false" aria-describedby="{help_id}">')
        elif descriptor["kind"] == "eq_bands":
            control = (f'<input id="{ident}" type="text" maxlength="2000" autocomplete="off" '
                       f'spellcheck="false" aria-describedby="{help_id}">')
        elif descriptor["kind"] == "languages":
            control = (f'<input id="{ident}" type="text" maxlength="200" autocomplete="off" '
                       f'spellcheck="false" aria-describedby="{help_id}">')
        elif descriptor["kind"] == "number":
            low = float(cast(float, descriptor.get("min", 0.0)))
            high = float(cast(float, descriptor.get("max", 24.0)))
            step = float(cast(float, descriptor.get("step", 1.0)))
            control = (f'<input id="{ident}" type="number" min="{low:g}" max="{high:g}" '
                       f'step="{step:g}" aria-describedby="{help_id}">')
        else:
            options = "".join(
                f'<option value="{escape(str(value), quote=True)}">{escape(label)}</option>'
                for label, value in _choices_for(key, descriptor)
            )
            control = f'<select id="{ident}" aria-describedby="{help_id}">{options}</select>'
        if descriptor["kind"] == "boolean":
            default_text = "On by default" if descriptor["default"] else "Off by default"
        elif descriptor["kind"] == "eq_bands":
            default_text = "Default: none (uses the chosen preset)"
        elif descriptor["kind"] in ("languages", "overrides"):
            default_text = "Default: none (file default)"
        elif descriptor["kind"] == "number":
            unit = cast(str, descriptor.get("unit", ""))
            default_text = f'Default: {descriptor["default"]:g}{" " + unit if unit else ""}'
        else:
            default_label = next(
                label for label, value in _choices_for(key, descriptor)
                if type(value) is type(descriptor["default"])
                and value == descriptor["default"]
            )
            default_text = "Default: " + default_label
        reason = ADVANCED_SETTING_REASONS.get(key)
        advanced = ' <small class="setting-advanced">Advanced</small>' if reason else ""
        explanation = f'{descriptor["description"]} {default_text}. {descriptor["apply_timing"]}'
        if key in SETTING_WHY:
            explanation += " Why use it: " + SETTING_WHY[key]
        if reason:
            explanation += " When to change: " + reason
        field_html = (
            f'<label class="host-setting" for="{ident}"><strong>{escape(descriptor["title"])}'
            f'{advanced} <span class="setting-default">{escape(default_text)}</span></strong>{control}'
            f'<span id="{help_id}" class="field-hint setting-tooltip" role="tooltip">'
            f'{escape(explanation)}</span></label>'
        )
        page_groups = pages.setdefault(page_for_group(descriptor["group"]), {})
        page_groups.setdefault(descriptor["group"], []).append(field_html)
    sections = []
    for page, groups in pages.items():
        group_sections = "".join(
            f'<section class="settings-group" aria-label="{escape(group)} settings"><h5>{escape(group)}</h5>'
            f'<p class="settings-group-description">{escape(group_description(page, group))}</p>'
            f'<div class="host-setting-grid">{"".join(items)}</div></section>'
            for group, items in groups.items()
        )
        sections.append(
            f'<section id="{page_anchor(page)}" aria-label="{escape(page)} settings"><h4>{escape(page)}</h4>'
            f'{group_sections}</section>'
        )
    return ('<section id="hostSettingsControls" class="preference-map" hidden '
            'aria-labelledby="hostSettingsHeading"><h4 id="hostSettingsHeading">Host playback and appearance</h4>'
            '<p>Changes save to the SmoothCast computer. Hover over a setting or focus its control for an explanation, default and when it takes effect.</p>'
            + "".join(sections)
            + '<p id="hostSettingsStatus" class="field-hint" role="status" aria-live="polite"></p></section>')


def host_local_html() -> str:
    """Read-only list of desktop Preferences that stay on the host computer.

    Nothing here is editable from the browser. Listing each row with the reason it
    stays local keeps the Settings pane complete, so no desktop setting is
    silently absent and a guest can tell a computer-only row from a missing one
    (#635).
    """
    items = "".join(
        f'<li><strong>{escape(entry["title"])}</strong>'
        f'<span>{escape(entry["reason"])}</span></li>'
        for entry in HOST_LOCAL_ONLY.values()
    )
    return ('<section id="hostLocalSettings" class="preference-map" '
            'aria-labelledby="hostLocalHeading">'
            '<h4 id="hostLocalHeading">Kept on the SmoothCast computer</h4>'
            '<p>These desktop Preferences need the host computer and are never sent to the browser.</p>'
            f"<ul>{items}</ul></section>")


def web_overview_html() -> str:
    """Render an escaped, read-only map of desktop Preferences for room guests."""
    sections = []
    for page, groups in PREFERENCES:
        details = "".join(
            f"<li><strong>{escape(group)}</strong><span>{escape(summary)}</span></li>"
            for group, summary in groups
        )
        sections.append(
            f'<section class="preference-map" aria-label="{escape(page)} preferences">'
            f"<h4>{escape(page)}</h4><ul>{details}</ul></section>"
        )
    import portal_host_folders_panel  # deferred: keeps this module import-light
    import portal_host_maintenance
    import portal_host_transfer_panel
    import portal_speech_model
    import portal_transcript_kept
    return ("".join(sections) + host_controls_html() + portal_host_folders_panel.panel_html()
            + portal_transcript_kept.panel_html() + portal_speech_model.panel_html() + portal_host_maintenance.panel_html() + portal_host_transfer_panel.panel_html()
            + host_local_html())
