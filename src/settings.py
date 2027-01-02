"""Typed, validated views over the persisted config dict (ARCH-05, #693).

The dict in ``cast_widgets.DEFAULTS`` stays the on-disk format. These frozen
groups read it once, coerce every value to a safe type and apply the documented
default, so call sites stop repeating ``cfg.get("key", default)`` with subtly
different defaults and ``is True`` / ``is not False`` conventions.

Pure and GTK-free. Groups so far: update, link/portal, audio, playback. Add groups as call sites
migrate; never read these keys by literal outside this module.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import math

UPDATE_CHANNELS = ("develop", "main")
COLOR_SCHEMES = ("default", "force-light", "prefer-dark")
DEFAULT_AUTO_NEXT = True


def _flag(cfg: dict, key: str, default: bool) -> bool:
    value = cfg.get(key, default)
    return value if isinstance(value, bool) else default


def _port(cfg: dict, key: str, default: int = 0) -> int:
    value = cfg.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value if 0 <= value <= 65535 else default


@dataclass(frozen=True)
class AppearanceSettings:
    # accent.py and density.py own the preset ids but belong to the ui layer, so this
    # core module imports them lazily rather than at import time (ARCH-02, #690). The
    # defaults below mirror accent.DEFAULT_ID and density.DEFAULT_ID; the equality
    # checks in tests/test_settings_audio_playback.py keep the two in step.
    accent: str = "default"
    density: str = "comfortable"
    auto_theme: bool = False
    color_scheme: str = "prefer-dark"

    @classmethod
    def from_config(cls, cfg: dict) -> "AppearanceSettings":
        import accent as accent_presets
        import density as density_presets
        return cls(accent=accent_presets.normalize(cfg.get("accent")),
                   density=density_presets.normalize(cfg.get("density")),
                   auto_theme=_flag(cfg, "auto_theme", False),
                   color_scheme=(cfg.get("color_scheme")
                                 if cfg.get("color_scheme") in COLOR_SCHEMES
                                 else "prefer-dark"))


def explicit_link_kinds(cfg: dict, kinds: tuple[str, ...]) -> tuple[str, ...]:
    """Link kinds whose ``portal_link_<kind>`` switch is explicitly ``True`` (headless room, #3439).

    Unlike ``PortalSettings`` (missing key = default on), a missing or non-boolean switch is off.
    """
    return tuple(kind for kind in kinds if cfg.get("portal_link_" + kind) is True)


@dataclass(frozen=True)
class UpdateSettings:
    channel: str = "develop"
    check_releases: bool = False   # opt-in; legacy auto_update is ignored (#138)
    verify_release: bool = True    # a non-boolean value never weakens verification
    verify_updates: bool = False   # opt-in git-channel verification of the update runner

    @classmethod
    def from_config(cls, cfg: dict) -> "UpdateSettings":
        channel = cfg.get("update_channel")
        return cls(channel=channel if channel in UPDATE_CHANNELS else "develop",
                   check_releases=cfg.get("check_release_updates") is True,
                   verify_release=cfg.get("release_check_verify") is not False,
                   verify_updates=cfg.get("verify_updates") is True)


@dataclass(frozen=True)
class PortalSettings:
    port: int = 0                  # 0 = automatic node-port allocation starting at 666
    hls_port: int = 8767
    screens: bool = True
    link_youtube: bool = True
    link_magnet: bool = True
    house_pin: bool = False        # require the printed PIN to join
    library_indexer: bool = True   # index the house libraries in the background
    port_custom: bool = False      # the user chose `port` (otherwise it is an automatic leftover)
    survey_scan: bool = True       # Room site survey may run its light LAN sweep (#710)
    tv_apps: bool = False          # answer the Jellyfin apps on this house's TVs and phones (#435)
    https: bool = False            # also serve the room over HTTPS with the owner's certificate (#340)

    @classmethod
    def from_config(cls, cfg: dict) -> "PortalSettings":
        return cls(port=_port(cfg, "portal_port", 0),
                   hls_port=_port(cfg, "hls_port", 8767) or 8767,
                   screens=_flag(cfg, "portal_screens", True),
                   link_youtube=_flag(cfg, "portal_link_youtube", True),
                   link_magnet=_flag(cfg, "portal_link_magnet", True),
                   house_pin=_flag(cfg, "house_pin_enabled", False),
                   library_indexer=_flag(cfg, "library_indexer", True),
                   port_custom=_flag(cfg, "portal_port_custom", False),
                   survey_scan=_flag(cfg, "survey_scan", True),
                   tv_apps=_flag(cfg, "tv_apps", False),
                   https=_flag(cfg, "portal_https", False))


def tv_apps_wanted(cfg: dict, env: Mapping[str, str]) -> bool:
    """Whether to answer Jellyfin apps: ``SMOOTHCAST_TV_APPS`` of 0 or 1 wins over the saved setting."""
    forced = env.get("SMOOTHCAST_TV_APPS", "").strip()
    return forced == "1" if forced in ("0", "1") else PortalSettings.from_config(cfg).tv_apps


def https_wanted(cfg: dict, env: Mapping[str, str]) -> bool:
    """Whether to serve HTTPS as well: ``SMOOTHCAST_HTTPS`` of 0 or 1 wins over the saved setting."""
    forced = env.get("SMOOTHCAST_HTTPS", "").strip()
    return forced == "1" if forced in ("0", "1") else PortalSettings.from_config(cfg).https


def _number(cfg: dict, key: str, default: float, lo: float, hi: float) -> float:
    value = cfg.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return default
    return min(hi, max(lo, float(value)))


def _deadline(cfg: dict, key: str) -> float:
    """An armed wall-clock deadline (>0), or 0.0 when disabled/invalid.

    Mirrors idle_timers.active_deadline and playback_state.timer_expired: a
    disabled or corrupt value is simply "not armed".
    """
    raw = cfg.get(key)
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        return 0.0
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return value if math.isfinite(value) and value > 0 else 0.0


STRIP_MODES = ("autogain", "manual")   # Live master strip mode (#5044)
STRIP_DB = 12.0                        # dB bound; mirrors tone_knobs.MAX_DB (tested)
LOUDNESS_MODES = ("off", "programme", "album", "streaming")


@dataclass(frozen=True)
class TranscriptSettings:
    """The host's choices: keep transcripts on this computer's disk, read films without a press, and with which model."""

    keep: bool
    unasked: bool
    model: str  # a larger speech model by its name, or "standard"

    @classmethod
    def from_config(cls, cfg: dict) -> "TranscriptSettings":
        from config_defaults import DEFAULTS
        return cls(keep=cfg.get("keep_transcripts", DEFAULTS["keep_transcripts"]) is True,
                   unasked=cfg.get("transcribe_unasked", DEFAULTS["transcribe_unasked"]) is True,
                   model=str(cfg.get("speech_model", DEFAULTS["speech_model"])))


@dataclass(frozen=True)
class ExternalLookupSettings:
    """Separate owner consent for public-video and catalogue metadata lookup."""

    video: bool
    title: bool

    @classmethod
    def from_config(cls, cfg: dict) -> "ExternalLookupSettings":
        from config_defaults import DEFAULTS

        return cls(
            video=cfg.get("external_duration_lookup", DEFAULTS["external_duration_lookup"]) is True,
            title=cfg.get("external_title_duration_lookup", DEFAULTS["external_title_duration_lookup"]) is True,
        )


def _eq_bands(raw) -> tuple:
    import parametric_eq
    return tuple(tuple(b.items()) for b in parametric_eq.clamp(raw))


@dataclass(frozen=True)
class AudioSettings:
    gain: float = 6.0              # dB of make-up gain
    loudness: str = "off"          # EBU R128 mode (#139)
    music_autogain: bool = False
    subtitle_boost_db: float = 0.0  # dB, 0..12; saved only until the encoder applies it (#6227)
    audio_sync_ms: float = 0.0     # ms, -5000..5000 default; per-film saved delay takes precedence (#6227)
    ducking_db: float = -12.0      # dB, -24..0; saved only until the encoder applies it (#6227)
    strip_mode: str = "autogain"   # Live master strip: autogain | manual (#5044)
    strip_bass: float = 0.0        # dB, -12..+12, 0 is neutral
    strip_mid: float = 0.0
    strip_top: float = 0.0
    strip_trim: float = 0.0
    compressor_preset: str = "dialogue_spikes"  # == dialogue_compressor.DEFAULT_PRESET (tested)
    compressor_custom: tuple = ()  # (name, value) pairs; read only when preset is "custom" (#6225)
    eq_preset: str = "flat"        # parametric_eq preset name or "custom" (#6224)
    eq_bypass: bool = False
    eq_bands: tuple = field(default_factory=lambda: _eq_bands(None))  # custom curve; read only when eq_preset is "custom"

    def compressor_values(self) -> dict | None:
        """Dialogue compressor values for the chosen preset; None keeps the legacy chain."""
        import dialogue_compressor
        if self.compressor_preset == dialogue_compressor.CUSTOM:
            return dialogue_compressor.clamp(dict(self.compressor_custom))
        if self.compressor_preset in dialogue_compressor.PRESETS:
            return dialogue_compressor.settings_for(self.compressor_preset)
        return None

    def eq_curve(self) -> list[dict]:
        return [dict(band) for band in self.eq_bands]

    @classmethod
    def from_config(cls, cfg: dict) -> "AudioSettings":
        import dialogue_compressor
        import parametric_eq

        mode = cfg.get("audio_loudness", "off")
        strip_mode = cfg.get("strip_mode", "autogain")
        preset = cfg.get("eq_preset", "flat")
        if not (isinstance(preset, str) and (preset in parametric_eq.PRESETS or preset == parametric_eq.CUSTOM)):
            preset = parametric_eq.DEFAULT
        return cls(eq_preset=preset, eq_bypass=_flag(cfg, "eq_bypass", False),
                   eq_bands=_eq_bands(cfg.get("eq_bands")),
                   gain=_number(cfg, "audio_gain", 6.0, 0.0, 24.0),
                   loudness=mode if mode in LOUDNESS_MODES else "off",
                   music_autogain=_flag(cfg, "music_autogain", False),
                   subtitle_boost_db=_number(cfg, "subtitle_boost_db", 0.0, 0.0, 12.0),
                   audio_sync_ms=_number(cfg, "audio_sync_ms", 0.0, -5000.0, 5000.0),
                   ducking_db=_number(cfg, "ducking_db", -12.0, -24.0, 0.0),
                   strip_mode=strip_mode if strip_mode in STRIP_MODES else "autogain",
                   strip_bass=_number(cfg, "strip_bass", 0.0, -STRIP_DB, STRIP_DB),
                   strip_mid=_number(cfg, "strip_mid", 0.0, -STRIP_DB, STRIP_DB),
                   strip_top=_number(cfg, "strip_top", 0.0, -STRIP_DB, STRIP_DB),
                   strip_trim=_number(cfg, "strip_trim", 0.0, -STRIP_DB, STRIP_DB),
                   compressor_preset=(cfg.get("compressor_preset")
                                      if cfg.get("compressor_preset") in (
                                          "legacy", dialogue_compressor.CUSTOM, *dialogue_compressor.PRESETS)
                                      else dialogue_compressor.DEFAULT_PRESET),
                   compressor_custom=tuple(dialogue_compressor.custom_from_config(cfg).items()))


@dataclass(frozen=True)
class PlaybackSettings:
    speed: float = 1.0
    sleep_fade_seconds: int = 30   # 0 = off (#270)
    sleep_deadline: float = 0.0    # 0 = unarmed; wall-clock expiry (#268)
    loop: bool = False
    loop_all: bool = False
    shuffle_seed: int = 1          # 1..9999; advances on every queue shuffle
    auto_next: bool = DEFAULT_AUTO_NEXT  # play the next queued item when one finishes
    auto_shutdown: bool = False    # close the app once playback is cleaned up
    skip_intro_auto: bool = False  # jump past chapter-named intros without a press (#9330)
    auto_transcript: bool = False  # transcribe film files without a press (#10178)
    auto_crop: bool = False        # detect and crop black bars before casting (#54)
    auto_deinterlace: bool = False  # deinterlace clearly interlaced films (#54)

    @classmethod
    def from_config(cls, cfg: dict) -> "PlaybackSettings":
        return cls(auto_next=_flag(cfg, "autonext", DEFAULT_AUTO_NEXT),
                   speed=_number(cfg, "playback_speed", 1.0, 0.25, 4.0),
                   sleep_fade_seconds=int(_number(cfg, "sleep_fade_seconds", 30, 0, 600)),
                   sleep_deadline=_deadline(cfg, "sleep_timer_deadline"),
                   loop=_flag(cfg, "loop", False), loop_all=_flag(cfg, "loop_all", False),
                   shuffle_seed=int(_number(cfg, "shuffle_seed", 1, 1, 9999)),
                   auto_shutdown=_flag(cfg, "auto_shutdown", False),
                   skip_intro_auto=_flag(cfg, "skip_intro_auto", False),
                   auto_transcript=_flag(cfg, "auto_transcript", False),
                   auto_crop=_flag(cfg, "auto_crop", False),
                   auto_deinterlace=_flag(cfg, "auto_deinterlace", False))


def _track_map(value: object) -> dict[str, int]:
    """Keep only path→index entries with a bounded integer index."""
    if not isinstance(value, dict):
        return {}
    result = {}
    for name, index in value.items():
        if (isinstance(name, str) and name
                and type(index) is int and -1 <= index <= 4096):
            result[name] = index
    return result


@dataclass(frozen=True)
class TrackSettings:
    """Per-file audio and embedded-subtitle track choices (#635)."""

    audio_by_file: dict[str, int] = field(default_factory=dict)
    subtitle_by_file: dict[str, int] = field(default_factory=dict)

    @classmethod
    def from_config(cls, cfg: dict) -> "TrackSettings":
        return cls(audio_by_file=_track_map(cfg.get("audio_track_by_file")),
                   subtitle_by_file=_track_map(cfg.get("subtitle_track_by_file")))


@dataclass(frozen=True)
class SubtitleSettings:
    """How a local film's subtitle file is chosen."""

    mode: str = "auto"                       # off | auto | pick | embedded
    path: str = ""                           # the picked file when mode is "pick"
    search_folders: tuple[str, ...] = ()     # subtitle_search bounds and validates these
    preferred_languages: tuple[str, ...] = ()

    @classmethod
    def from_config(cls, cfg: dict) -> "SubtitleSettings":
        mode, path = cfg.get("subs", "auto"), cfg.get("subs_path")
        return cls(mode=mode if isinstance(mode, str) else "auto",
                   path=path if isinstance(path, str) else "",
                   search_folders=_strings(cfg, "subtitle_search_folders", limit=64),
                   preferred_languages=_strings(cfg, "preferred_subtitle_languages", limit=64))


@dataclass(frozen=True)
class NotificationsSettings:
    enabled: bool = True  # in-app toasts only; never OS desktop notifications

    @classmethod
    def from_config(cls, cfg: dict) -> "NotificationsSettings":
        return cls(enabled=_flag(cfg, "notifications", True))


def _strings(cfg: dict, key: str, *, limit: int) -> tuple[str, ...]:
    value = cfg.get(key)
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(item for item in value if isinstance(item, str) and item)[:limit]


@dataclass(frozen=True)
class RoomSettings:
    """Validated labels and user pins used by the desktop room surface."""

    name: str = "Your room"
    media_favourites: tuple[str, ...] = ()
    idle_join_slate: bool = False   # opt-in join QR on an idle TV (#420)

    @classmethod
    def from_config(cls, cfg: dict) -> "RoomSettings":
        name = cfg.get("room_name", "Your room")
        return cls(name=name if isinstance(name, str) else "Your room",
                   media_favourites=_strings(cfg, "favourites", limit=16),
                   idle_join_slate=_flag(cfg, "idle_join_slate", False))


@dataclass(frozen=True)
class TargetSettings:
    """Validated selected receiver and bounded picker preferences."""

    device: str = ""
    last_used: tuple[tuple[str, float], ...] = ()
    favourites: tuple[str, ...] = ()
    cast_targets: tuple[str, ...] = ()
    device_uuid: str = ""

    @classmethod
    def from_config(cls, cfg: dict) -> "TargetSettings":
        device = cfg.get("device", "")
        recent = cfg.get("device_last_used", {})
        if not isinstance(recent, dict):
            recent = {}
        valid_recent = []
        for name, value in recent.items():
            if not isinstance(name, str) or isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            try:
                timestamp = float(value)
            except OverflowError:
                continue
            if math.isfinite(timestamp):
                valid_recent.append((name, timestamp))
        return cls(device=device if isinstance(device, str) else "",
                   last_used=tuple(sorted(valid_recent, key=lambda pair: pair[1], reverse=True)[:32]),
                   favourites=_strings(cfg, "device_favourites", limit=16),
                   cast_targets=_strings(cfg, "cast_targets", limit=32),
                   device_uuid=cfg.get("device_uuid") if isinstance(cfg.get("device_uuid"), str) else "")


def _dimension(cfg: dict, key: str, default: int) -> int:
    """A positive pixel figure, or the default; mirrors responsive_layout."""
    raw = cfg.get(key)
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        return default
    try:
        number = float(raw)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(number) or number <= 0:
        return default
    return int(number)


@dataclass(frozen=True)
class WindowSettings:
    """Preferred startup size; responsive_layout clamps it to the monitor."""

    width: int = 1180
    height: int = 760

    @classmethod
    def from_config(cls, cfg: dict) -> "WindowSettings":
        return cls(width=_dimension(cfg, "window_width", 1180),
                   height=_dimension(cfg, "window_height", 760))


def _positions(value: object) -> dict[str, float]:
    """Keep only path -> finite seconds entries; anything else is dropped."""
    if not isinstance(value, dict):
        return {}
    return {name: float(seconds) for name, seconds in value.items()
            if isinstance(name, str) and not isinstance(seconds, bool)
            and isinstance(seconds, (int, float)) and math.isfinite(seconds)}


@dataclass(frozen=True)
class HistorySettings:
    """Raw bookmark and watch-history lists; bookmarks/watch_history validate entries."""

    bookmarks: list = field(default_factory=list)
    watch_history: list = field(default_factory=list)
    positions: dict[str, float] = field(default_factory=dict)  # path -> resume seconds
    recents: tuple[str, ...] = ()  # recently opened local files, newest first

    @classmethod
    def from_config(cls, cfg: dict) -> "HistorySettings":
        marks, history = cfg.get("bookmarks"), cfg.get("watch_history")
        saved = cfg.get("positions")
        return cls(bookmarks=marks if isinstance(marks, list) else [],
                   watch_history=history if isinstance(history, list) else [],
                   positions=_positions(saved),
                   recents=_strings(cfg, "recents", limit=32))


@dataclass(frozen=True)
class CaptureSettings:
    screenshot_dir: str = ""       # last frame-capture folder; "" means Pictures

    @classmethod
    def from_config(cls, cfg: dict) -> "CaptureSettings":
        raw = cfg.get("screenshot_dir")
        return cls(screenshot_dir=raw.strip() if isinstance(raw, str) else "")


@dataclass(frozen=True)
class Settings:
    update: UpdateSettings
    portal: PortalSettings
    audio: AudioSettings = AudioSettings()
    playback: PlaybackSettings = PlaybackSettings()
    appearance: AppearanceSettings = AppearanceSettings()
    room: RoomSettings = RoomSettings()
    targets: TargetSettings = TargetSettings()
    notifications: NotificationsSettings = NotificationsSettings()
    tracks: TrackSettings = TrackSettings()
    window: WindowSettings = WindowSettings()
    history: HistorySettings = HistorySettings()
    capture: CaptureSettings = CaptureSettings()
    subtitles: SubtitleSettings = SubtitleSettings()

    @classmethod
    def from_config(cls, cfg: object) -> "Settings":
        data = cfg if isinstance(cfg, dict) else {}
        return cls(update=UpdateSettings.from_config(data), portal=PortalSettings.from_config(data),
                   audio=AudioSettings.from_config(data), playback=PlaybackSettings.from_config(data),
                   appearance=AppearanceSettings.from_config(data),
                   room=RoomSettings.from_config(data), targets=TargetSettings.from_config(data),
                   notifications=NotificationsSettings.from_config(data),
                   tracks=TrackSettings.from_config(data),
                   window=WindowSettings.from_config(data),
                   history=HistorySettings.from_config(data),
                   capture=CaptureSettings.from_config(data),
                   subtitles=SubtitleSettings.from_config(data))
