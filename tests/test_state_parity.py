"""Desktop ⇄ web state parity ratchet (#628).

The declared table in ``state_parity`` must equal the fields the desktop
publishes in ``cast_portal._portal_handle`` and must cover every field the room
change-detector observes. A representative desktop state then round-trips
through ``portal_status.PublishedStatus`` unchanged, with source-time position,
queue revision and target preserved. No GTK, no receiver, no sleeps.
"""
from __future__ import annotations

import ast
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import portal_status
import source_scan
import state_parity


def _state_subscripts(target: ast.AST) -> set[str]:
    """String keys stored into ``state[...]`` for a (possibly tuple) target."""
    found: set[str] = set()
    if isinstance(target, ast.Tuple):
        for element in target.elts:
            found |= _state_subscripts(element)
    elif (isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name)
          and target.value.id == "state"
          and isinstance(target.slice, ast.Constant) and isinstance(target.slice.value, str)):
        found.add(target.slice.value)
    return found


def desktop_published_keys() -> set[str]:
    """The status-document keys the desktop builds in ``cast_portal._portal_handle``."""
    handle = source_scan.function("_portal_handle", owner="PortalController").node
    keys: set[str] = set()
    for node in ast.walk(handle):
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            keys |= _state_subscripts(target)
            if (isinstance(target, ast.Name) and target.id == "state"
                    and isinstance(node.value, ast.Dict)):
                keys |= {key.value for key in node.value.keys
                         if isinstance(key, ast.Constant) and isinstance(key.value, str)}
    # The document itself is assembled by portal_status_view (build + the two
    # helper dicts it spreads in); scan those top-level dict literals too.
    view = source_scan.function("build", containing="cast_recovery").tree
    for node in ast.walk(view):
        if isinstance(node, ast.FunctionDef) and node.name in {"build", "_controls", "_tracks"}:
            for inner in ast.walk(node):
                value = None
                if isinstance(inner, ast.Return):
                    value = inner.value
                elif isinstance(inner, ast.Assign) and any(
                        isinstance(t, ast.Name) and t.id == "state" for t in inner.targets):
                    value = inner.value
                if isinstance(value, ast.Dict):
                    keys |= {key.value for key in value.keys
                             if isinstance(key, ast.Constant) and isinstance(key.value, str)}
                if isinstance(inner, ast.Assign):
                    for target in inner.targets:
                        keys |= _state_subscripts(target)
    # The room module adds receiver-reported fields to the same document.
    room = source_scan.function("publish_status", containing="stream_health").tree
    for node in ast.walk(room):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                keys |= _state_subscripts(target)
    return keys


def web_observed_keys() -> set[str]:
    """The fields the room change-detector treats as part of the snapshot."""
    event_key = source_scan.function("_event_key").node
    for node in ast.walk(event_key):
        if (isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "fields" for t in node.targets)):
            return {child.value for child in ast.walk(node.value)
                    if isinstance(child, ast.Constant) and isinstance(child.value, str)}
    raise AssertionError("no `fields = ...` assignment in portal._event_key")


DESKTOP_STATE = {
    "cast_feedback": None,
    "title": "Film.mkv",
    "receiver": "Living Room TV",
    "state": "PLAYING",
    "state_label": "Playing",
    "state_short": "Playing",
    "state_description": "Media is playing on the receiver",
    "state_icon": "media-playback-start-symbolic",
    "position": 62.5,
    "duration": 899.0,
    "media_kind": "video",
    "audio_tracks": [{"id": "t0123456789ab", "label": "Audio track 1", "codec": "aac",
                       "mode": "restart", "available": True, "reason": "", "selected": True}],
    "selected_audio_track": "t0123456789ab",
    "can_select_audio_track": True,
    "subtitle_tracks": [{"id": "tabcdef012345", "label": "Subtitle track 1", "codec": "subrip",
                          "mode": "live", "available": True, "reason": "", "selected": True}],
    "selected_subtitle_track": "tabcdef012345",
    "can_select_subtitle_track": True,
    "picture": {"picture_brightness": 0.0, "picture_contrast": 1.0,
                "picture_saturation": 1.0, "picture_hue": 0.0},
    "picture_bounds": {"picture_brightness": [-0.5, 0.5], "picture_contrast": [0.5, 1.5],
                       "picture_saturation": [0.0, 2.0], "picture_hue": [-180.0, 180.0]},
    "can_adjust_picture": True,
    "can_adjust_audio_delay": True,
    "cast_recovery": None,
    "ab_repeat": {"a": None, "b": None, "a_label": "Mark A", "b_label": "Mark B"},
    "rate": 1.0,
    "volume": 42,
    "muted": False,
    "queue": [{"id": "abc123", "title": "Next.mp3", "duration": 30.0}],
    "queue_total": 0,
    "queue_revision": 7,
    "queue_playing_id": "a1b2c3d4e5f6",
    "library_copies": [],
    "active": True,
    "busy": False,
    "preparing": False,
    "can_stop": True,
    "can_play_pause": True,
    "can_seek": True,
    "music_autogain": False,
    "accent": "default",
    "audio_revision": "0123456789abcdef",
    "network_activity": [],
    "can_delay_subtitles": False,
    "can_toggle_subtitles": False,
    "media_size": "",
    "media_details": "",
    "length_label": "Length unknown",
    "chapters": [],
    "skip_marks": [],
    "skip_auto": False,
    "stream_health": {},
    "levels": None,
    "session_id": "sess-1",
    "revision": 12,
    "recovery": {"show": False, "level": "ok", "title": "", "detail": "", "stage": "ok"},
}


def test_table_matches_the_desktop_status_document():
    published = desktop_published_keys()
    assert published, "could not read the desktop status document"
    assert state_parity.keys() == published, (
        f"undeclared desktop fields {sorted(published - state_parity.keys())}; "
        f"stale table entries {sorted(state_parity.keys() - published)}")


def test_web_change_detector_observes_only_declared_fields():
    observed = web_observed_keys()
    assert observed, "could not read the room change detector"
    # Derived by portal_preview and portal_cover for the web room only; the desktop status
    # document never publishes them, so the parity table must not declare them.
    web_only = {"preview_id", "can_preview", "cover_id", "cover_title", "cover_year"}
    # The daemon additionally publishes provisional runtime and startup state.
    # Verify the actual producer, rather than treating new SSE fields as unchecked exceptions.
    headless_only = {"duration_provisional", "starting", "cast_takeover"}
    status = source_scan.function("status", owner="HeadlessPortalHost").node
    produced = {key.value for node in ast.walk(status) if isinstance(node, ast.Dict)
                for key in node.keys if isinstance(key, ast.Constant) and isinstance(key.value, str)}
    assert headless_only <= produced, sorted(headless_only - produced)
    assert headless_only <= observed, sorted(headless_only - observed)
    # Owned-media enrichment is added after the base status is assembled.
    # Check the actual publisher, not an unchecked exception to parity.
    metadata_only = {"rich_metadata", "industry_links"}
    metadata = source_scan.function("_publish_owned_metadata", owner="HeadlessMetadataMixin").node
    published = {
        target.slice.value
        for node in ast.walk(metadata) if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name)
        and target.value.id == "doc" and isinstance(target.slice, ast.Constant)
        and isinstance(target.slice.value, str)
    }
    assert metadata_only <= published, sorted(metadata_only - published)
    assert metadata_only <= observed, sorted(metadata_only - observed)
    assert not metadata_only & state_parity.keys()
    # Why details or artwork are absent (#10755): written by one publisher, for the web room only.
    import lookup_reason
    reasons: dict = {}
    lookup_reason.publish(reasons, details=lookup_reason.AMBIGUOUS, artwork=lookup_reason.AMBIGUOUS)
    lookup_reason.publish({}, details=None, artwork=None)
    reason_only = {"details_reason", "artwork_reason"}
    assert reason_only == set(reasons) and reason_only <= observed
    assert not reason_only & state_parity.keys()
    # The room's own subtitle facts (#10625); the desktop window publishes its track list instead.
    facts = source_scan.function("_subtitle_info", owner="HeadlessSubtitlesMixin").node
    subtitle_only = {key.value for node in ast.walk(facts) if isinstance(node, ast.Dict)
                     for key in node.keys if isinstance(key, ast.Constant)}
    assert subtitle_only == {"subtitle_info"} and not subtitle_only & state_parity.keys()
    unknown = observed - web_only - headless_only - metadata_only - reason_only - subtitle_only - state_parity.keys()
    assert not unknown, sorted(unknown)


def test_every_field_names_a_source_units_clock_and_null_meaning():
    for field in state_parity.FIELDS:
        assert field.desktop and field.units and field.null, field.snapshot
        assert field.clock in {"source", "source/wall", "none"}, field.snapshot
    assert len(state_parity.FIELDS) == len(state_parity.BY_KEY)


def test_fixture_state_round_trips_through_the_published_snapshot():
    assert set(DESKTOP_STATE) == state_parity.keys()
    snapshot = portal_status.PublishedStatus()
    version = snapshot.publish(DESKTOP_STATE)
    read = snapshot.read()
    assert read is not None
    assert read["snapshot_version"] == version
    for field in state_parity.FIELDS:
        assert read[field.snapshot] == DESKTOP_STATE[field.snapshot], field.snapshot
    # Source-time position, queue revision and target survive as authoritative.
    assert read["position"] == 62.5
    assert read["queue_revision"] == 7
    assert read["receiver"] == "Living Room TV"


def test_republishing_advances_the_version_without_mutating_the_previous_read():
    snapshot = portal_status.PublishedStatus()
    first = snapshot.publish(DESKTOP_STATE)
    earlier = snapshot.read()
    second = snapshot.publish({**DESKTOP_STATE, "queue_revision": 8})
    assert second > first
    current = snapshot.read()
    assert current["queue_revision"] == 8
    # A snapshot read earlier is a detached copy and never changes in place.
    assert earlier["queue_revision"] == 7
