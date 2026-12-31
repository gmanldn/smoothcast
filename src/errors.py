"""Catalogue of user-visible failures with stable codes (issue #207, slice A).

GTK-free. Each entry has a plain message (what happened and the first thing to
try), ordered remediation steps and a docs anchor. Codes are stable
identifiers (``category.snake_case``) and are never translated; messages and
steps are the translatable copy. ``docs/ERRORS.md`` is generated from this
file (``python3 scripts/ci/gen_errors_doc.py``), so the two cannot drift.

Call sites are migrated in later slices; this module changes no behaviour.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import threading
import time

CATEGORIES = ("app", "cast", "command", "discovery", "dlna", "entry", "ffmpeg", "knowledge", "media", "network", "portal",
              "room", "runtime", "subtitle", "ui", "upload", "internal")
SEVERITIES = ("info", "warning", "error")


@dataclass(frozen=True)
class ErrorSpec:
    code: str
    category: str
    severity: str
    retryable: bool
    message: str
    steps: tuple[str, ...]

    @property
    def docs_anchor(self) -> str:
        return "errors-" + self.code.replace(".", "-").replace("_", "-")


def _spec(code: str, severity: str, retryable: bool, message: str, *steps: str) -> ErrorSpec:
    return ErrorSpec(code, code.split(".", 1)[0], severity, retryable, message, tuple(steps))


CATALOGUE: dict[str, ErrorSpec] = {s.code: s for s in (
    _spec("cast.receiver_offline", "error", True,
          "Receiver offline. Check its power and network connection.",
          "Check that the receiver is switched on.",
          "Check that it is on the same network as this computer.",
          "Choose the receiver again from the list."),
    _spec("app.update_helper_failed", "warning", True,
          "The update helper did not acknowledge readiness.",
          "Check for updates again.", "Use Copy diagnostics if it keeps happening."),
    _spec("app.update_transaction_busy", "warning", True,
          "Another update is finishing.",
          "Check for updates again.", "Use Copy diagnostics if it keeps happening."),
    _spec("app.update_qualification_refused", "warning", True,
          "The downloaded update did not pass safety qualification.",
          "Check for updates again.", "Use Copy diagnostics if it keeps happening."),
    _spec("app.update_stage_missing", "warning", True,
          "The downloaded build was missing.",
          "Check for updates again.", "Use Copy diagnostics if it keeps happening."),
    _spec("app.update_health_refused", "warning", True,
          "The downloaded build failed its health check.",
          "Check for updates again.", "Use Copy diagnostics if it keeps happening."),
    _spec("app.update_revision_refused", "warning", True,
          "The update revision or forward ancestry could not be verified.",
          "Check for updates again.", "Use Copy diagnostics if it keeps happening."),
    _spec("app.update_scope_failed", "warning", True,
          "SmoothCast could not confirm which services the update needs to restart. It will use the conservative restart policy.",
          "Check for updates again.", "Use Copy diagnostics if it keeps happening."),
    _spec("app.update_prepare_failed", "warning", True,
          "The update could not prepare a recovery copy or new generation.",
          "Check for updates again.", "Use Copy diagnostics if it keeps happening."),
    _spec("app.update_readiness_failed", "warning", True,
          "The update helper could not coordinate the restart.",
          "Check for updates again.", "Use Copy diagnostics if it keeps happening."),
    _spec("app.update_init_failed", "warning", True,
          "The installed updater could not start; SmoothCast will retry it.",
          "Check for updates again.", "Use Copy diagnostics if it keeps happening."),
    _spec("app.save_failed", "error", True,
          "SmoothCast could not save a settings file. Free disk space or check folder permissions.",
          "Free some disk space.", "Check that your user can write to the SmoothCast config folder.",
          "Retry the change."),
    _spec("app.store_future_schema", "warning", False,
          "A SmoothCast data file was saved by a newer version, so it was set aside and defaults are in use.",
          "Update SmoothCast to the newer version to read it again.",
          "The original file was kept next to it with a .future suffix."),
    _spec("app.store_corrupt_set_aside", "warning", False,
          "A SmoothCast data file was damaged, so it was set aside and defaults are in use.",
          "Check the settings that look reset and set them again.",
          "The original file was kept next to it with a .corrupt suffix."),
    _spec("command.not_confirmed", "warning", False,
          "SmoothCast could not confirm the last command. Check playback before trying again.",
          "Refresh the room and check whether the requested change took effect.",
          "If the change is still needed, send a new command."),
    _spec("cast.command_in_progress", "info", True,
          "SmoothCast is finishing another command. Wait a moment, then retry.",
          "Wait a few seconds.", "Retry the action."),
    _spec("cast.still_starting", "info", True,
          "The TV or speaker is still starting this. Try again in a moment.",
          "Wait a few seconds for playback to begin.", "Retry the action."),
    _spec("cast.playback_changed", "info", True,
          "Playback changed. Refresh the room before retrying.",
          "Refresh the room.", "Retry the action if it still applies."),
    _spec("ffmpeg.too_old", "error", False,
          "FFmpeg is too old or missing. SmoothCast needs FFmpeg 5.0 or newer.",
          "Install FFmpeg 5.0 or newer.", "Restart SmoothCast."),
    _spec("media.unavailable", "warning", False,
          "That media is no longer available. Choose it again.",
          "Check that the file still exists and its drive is connected.",
          "Add it to Up Next again."),
    _spec("room.session_expired", "info", True,
          "Your room session ended. Join the room again.",
          "Reload the page.", "Enter your name to rejoin."),
    _spec("room.queue_item_gone", "info", True,
          "That Up Next item is no longer there. Refresh the room.",
          "Refresh the room to see the current Up Next."),
    _spec("room.rate_limited", "info", True,
          "Too many commands in a short time. Try again shortly.",
          "Wait a few seconds.", "Retry the action."),
    _spec("upload.not_found", "warning", True,
          "Upload not found. Choose the file again.",
          "Choose the file again to restart the upload."),
    _spec("upload.disk_full", "error", False,
          "Not enough free space to receive this file. Free some space, then retry.",
          "Free disk space on the computer running SmoothCast.", "Retry the upload."),
    _spec("upload.warm_failed", "info", True,
          "SmoothCast could not prepare the upload fingerprint cache. A later lookup may take longer.",
          "No action is needed.", "Use Copy diagnostics if it keeps happening."),
    _spec("upload.retention_sweep_failed", "info", True,
          "SmoothCast could not clean up old uploads this time. Uploads and playback are not affected.",
          "No action is needed.", "Use Copy diagnostics and include it in a bug report if it keeps happening."),
    _spec("app.shutting_down", "info", False,
          "SmoothCast is shutting down. Reconnect when it has restarted.",
          "Wait for SmoothCast to start again.", "Reload the page."),
    _spec("ffmpeg.missing", "error", False,
          "FFmpeg is missing or cannot start. SmoothCast needs FFmpeg 5.0 or newer.",
          "Install FFmpeg 5.0 or newer.", "Restart SmoothCast."),
    _spec("ffmpeg.bundled_missing", "error", False,
          "SmoothCast's built-in media tools are missing. Reinstall SmoothCast.",
          "Reinstall SmoothCast with its installer.", "Restart SmoothCast."),
    _spec("ffmpeg.enhancement_unavailable", "warning", False,
          "This picture enhancement is unavailable with the current FFmpeg filters.",
          "Choose a different picture enhancement or turn it off.",
          "Update FFmpeg if you need this enhancement."),
    _spec("ffmpeg.decoder_failed", "error", False,
          "SmoothCast could not decode this file. Choose a different track or file.",
          "Choose another audio track or subtitle option.", "Try a different file."),
    _spec("ffmpeg.decoder_timeout", "warning", True,
          "Checking this file took too long. Try again or choose a different file.",
          "Retry the action.", "Try a different file if it keeps happening."),
    _spec("ffmpeg.encoder_stalled", "error", True,
          "SmoothCast could not start this stream. Try a lower quality or simpler subtitle option.",
          "Choose a lower stream quality.",
          "Turn off subtitle burn-in or choose receiver subtitles.",
          "Retry the cast and include Copy diagnostics if it keeps happening."),
    _spec("ffmpeg.version_cache_unsaved", "info", True,
          "SmoothCast could not save the FFmpeg version check. It will check again next time.",
          "No action is needed.", "Check that the SmoothCast data folder is writable."),
    _spec("ui.join_slate_failed", "info", True,
          "SmoothCast could not check the idle join slate. Playback is not affected.",
          "No action is needed.", "Turn the idle join slate off if it keeps happening."),
    _spec("ui.telemetry_sample_failed", "info", True,
          "SmoothCast could not record an optional diagnostics sample. Playback is not affected.",
          "No action is needed.", "Use Copy diagnostics and include it in a bug report if it keeps happening."),
    _spec("ui.activity_batch_failed", "info", True,
          "SmoothCast could not save recent activity records. Playback is not affected.",
          "No action is needed.", "Use Copy diagnostics and include it in a bug report if it keeps happening."),
    _spec("ui.timer_tick_failed", "info", True,
          "A background refresh in the SmoothCast window failed. Playback is not affected.",
          "No action is needed.", "Use Copy diagnostics and include it in a bug report if it keeps happening."),
    _spec("cast.backend_cleanup_failed", "info", True,
          "SmoothCast could not finish tidying up a Cast connection. Playback is not affected.",
          "No action is needed.", "Use Copy diagnostics and include it in a bug report if it keeps happening."),
    _spec("cast.passive_status_failed", "info", True,
          "SmoothCast could not refresh the receiver's status. The next status observation may recover.",
          "No action is needed.", "Use Copy diagnostics and include it in a bug report if it keeps happening."),
    _spec("cast.receiver_disconnect_failed", "info", True,
          "SmoothCast could not finish disconnecting a receiver connection.",
          "No action is needed.", "Use Copy diagnostics and include it in a bug report if it keeps happening."),
    _spec("cast.discovery_teardown_failed", "info", True,
          "SmoothCast could not finish closing Cast discovery.",
          "No action is needed.", "Use Copy diagnostics and include it in a bug report if it keeps happening."),
    _spec("cast.backend_failure", "info", True,
          "A Cast backend step failed. SmoothCast retries or reports it separately.",
          "No action is needed.", "Use Copy diagnostics and include it in a bug report if it keeps happening."),
    _spec("portal.dispatch_cleanup_failed", "info", True,
          "SmoothCast could not finish a browser-control step. The command result is not affected.",
          "No action is needed.", "Use Copy diagnostics and include it in a bug report if it keeps happening."),
    _spec("network.mesh_cleanup_failed", "info", True,
          "SmoothCast could not finish a step in the mesh service. Other devices are not affected.",
          "No action is needed.", "Use Copy diagnostics and include it in a bug report if it keeps happening."),
    _spec("discovery.cleanup_failed", "info", True,
          "SmoothCast could not tidy up a network name or discovery service. Playback is not affected.",
          "No action is needed.", "Restart SmoothCast if other devices still see a stale name."),
    _spec("runtime.shutdown_budget_missed", "warning", False,
          "Some background work did not stop in time while SmoothCast was closing.",
          "No action is needed.", "Use Copy diagnostics if this keeps happening."),
    _spec("app.build_identity_unpublished", "info", True,
          "SmoothCast could not record which build is running. Playback is not affected.",
          "No action is needed.", "Check that the SmoothCast cache folder is writable."),
    _spec("app.cli_failed", "error", False,
          "A SmoothCast command stopped with an unexpected error.",
          "Run the command again; if it keeps failing, copy the private error log details.",
          "Use Copy diagnostics and include it in a bug report."),
    _spec("runtime.background_job_failed", "info", True,
          "A background job in SmoothCast failed. Playback is not affected.",
          "No action is needed.", "Use Copy diagnostics and include it in a bug report if it keeps happening."),
    _spec("runtime.service_restart_failed", "info", True,
          "SmoothCast could not restart its background services. Playback continues.",
          "No action is needed.", "Restart SmoothCast if the services still look stale."),
    _spec("runtime.supervisor", "info", True,
          "SmoothCast could not register a background service for supervision. The service itself keeps running.",
          "No action is needed.", "Use Copy diagnostics and include it in a bug report if it keeps happening."),
    _spec("runtime.mpris_command_failed", "info", True,
          "A media key or desktop player command could not be carried out. Playback is not affected.",
          "Use the SmoothCast controls instead.", "Use Copy diagnostics if this keeps happening."),
    _spec("runtime.mpris_emit_failed", "info", True,
          "The desktop media controls could not be updated. Playback is not affected.",
          "No action is needed.", "Use Copy diagnostics if this keeps happening."),
    _spec("runtime.mpris_refresh_failed", "info", True,
          "The desktop media controls could not read the current playback state. Playback is not affected.",
          "No action is needed.", "Use Copy diagnostics if this keeps happening."),
    _spec("runtime.mpris_close_failed", "info", True,
          "The desktop media controls did not close cleanly while SmoothCast stopped them. Playback is not affected.",
          "No action is needed.", "Use Copy diagnostics if this keeps happening."),
    _spec("runtime.shutdown_slow", "info", False,
          "A step while SmoothCast was closing was slow or failed. Nothing was lost.",
          "No action is needed.", "Use Copy diagnostics if this keeps happening."),
    _spec("ffmpeg.probe_missing", "error", False,
          "ffprobe is missing. Install FFmpeg, which includes it.",
          "Install FFmpeg 5.0 or newer.", "Restart SmoothCast."),
    _spec("ffmpeg.filters_missing", "error", False,
          "This HDR film needs conversion filters that are not available.",
          "Install an FFmpeg build with the zscale and tonemap filters.",
          "Restart SmoothCast and choose the film again.",
          "Choose a non-HDR version of the film."),
    _spec("knowledge.harvest_failed", "info", True,
          "SmoothCast could not save optional media probe knowledge. The file remains available for playback.",
          "No action is needed.", "Use Copy diagnostics if it keeps happening."),
    _spec("media.probe_limit", "warning", False,
          "This file reports more media information than SmoothCast can safely read. Choose a different file.",
          "Choose a different file."),
    _spec("media.probe_busy", "info", True,
          "SmoothCast is busy checking other files. Try again in a moment.",
          "Try again in a moment."),
    _spec("media.probe_failed", "warning", True,
          "SmoothCast could not read this file. Check that it is a playable media file.",
          "Check that the file opens in another player.", "Choose a different file."),
    _spec("media.audio_track_missing", "warning", False,
          "The selected audio track is not in this file. Choose Auto or another track.",
          "Set the audio track to Auto.", "Choose another track."),
    _spec("media.no_audio_stream", "warning", False,
          "This file has no audio. Choose a different file.",
          "Choose a different file."),
    _spec("media.no_playable_stream", "warning", False,
          "SmoothCast could not find playable audio or video in this file.",
          "Choose a file with an audio or video track.",
          "Try another file if it keeps happening."),
    _spec("media.changed", "info", True,
          "The queued item changed. Try casting it again.",
          "Cast it again."),
    _spec("subtitle.unavailable", "warning", False,
          "The selected subtitles are unavailable. Choose other subtitles or turn them off.",
          "Choose another subtitle track.", "Turn subtitles off."),
    _spec("subtitle.unreadable", "warning", False,
          "SmoothCast could not read these subtitles. Choose a valid subtitle file.",
          "Choose a different subtitle file.", "Turn subtitles off."),
    _spec("subtitle.audio_only", "info", False,
          "Audio-only media does not support subtitles. Choose Auto or Off.",
          "Set subtitles to Off."),
    _spec("subtitle.format_unsupported", "warning", False,
          "That subtitle format is not supported.",
          "Use an SRT or other supported subtitle file.",
          "Turn subtitles off."),
    _spec("entry.node_port_needs_setup", "warning", False,
          "SmoothCast could not use its usual node port, so it is using a different one.",
          "No action is needed to keep using SmoothCast on this computer.",
          "Run the LAN listener setup so other devices can reach the usual node port."),
    _spec("entry.superquiz_conflict", "warning", False,
          "Another device already uses the SuperQuiz address, so SmoothCast left it alone.",
          "Open SuperQuiz from Settings instead.",
          "Turn off the other device to free the name."),
    _spec("entry.superquiz_failed", "warning", False,
          "SmoothCast could not publish the SuperQuiz address on this network.",
          "Open SuperQuiz from Settings instead."),
    _spec("entry.superquiz_port", "info", False,
          "SuperQuiz is published, but not on its usual port.",
          "Open the SuperQuiz address without a port, or set up the LAN listener."),
    _spec("portal.server_unavailable", "warning", True,
          "A media server in this home did not do what the room asked.",
          "Check that the server is on and on the home network.",
          "If its password changed, the host signs in again under Settings, Media servers in this home."),
    _spec("portal.server_request", "info", True,
          "The room could not send that to the media server.",
          "Open the server's app on the TV.", "Choose the film and the app again."),
    _spec("portal.external_none", "info", True,
          "Nothing from another app is playing now.",
          "Start the cast, then try again."),
    _spec("portal.external_lookup_off", "info", False,
          "Title lookup is switched off in Settings, so SmoothCast cannot search for this.",
          "Turn on title lookup in Settings.", "Search again."),
    _spec("portal.external_changed", "info", True,
          "What is playing changed. Search again.",
          "Type the title again."),
    _spec("portal.external_no_match", "info", True,
          "No film or show found with that name. Check the spelling, or add the year.",
          "Check the spelling.", "Add the year, for example Field of Dreams 1989."),
    _spec("portal.external_lookup_unavailable", "warning", True,
          "Film or TV catalogue lookup is temporarily unavailable. Try again.",
          "Search again when the catalogue is reachable."),
    _spec("portal.sender_session_required", "warning", True,
          "Open SmoothCast in this browser and join the room first.",
          "Open SmoothCast in the same browser as the tab you are casting.",
          "Join the room, then share the tab again."),
    _spec("portal.sender_no_mirror", "info", True,
          "No tab is being mirrored to a TV right now. Start casting the tab, then share it.",
          "Cast the tab from the browser menu.", "Share the tab again."),
    _spec("portal.sender_session_changed", "info", True,
          "The cast changed. Share the tab again to keep showing its title.",
          "Press the SmoothCast Companion button on the tab you are casting.",
          "Press Share with SmoothCast."),
    _spec("portal.sender_lease_ended", "info", True,
          "Sharing ended. Share the tab again to show its title.",
          "Press the SmoothCast Companion button on the tab you are casting.",
          "Press Share with SmoothCast."),
    _spec("portal.missing_capability", "warning", False,
          "This action needs a permission you do not have. Choose another action.",
          "Try a different action.", "Ask the room owner for access."),
    _spec("cast.no_supported_format", "error", False,
          "This receiver advertises no format SmoothCast can send. Choose another receiver.",
          "Choose another receiver.", "Try a Google Cast target."),
    _spec("cast.settings_unsupported", "warning", False,
          "This receiver needs normal speed and unrotated video. Reset those settings and retry.",
          "Reset speed to normal.", "Turn rotation off.", "Retry the action."),
    _spec("cast.audio_only_unverified", "warning", False,
          "This DLNA receiver is not verified for audio-only playback. Choose a Google Cast target.",
          "Choose a Google Cast target."),
    _spec("cast.load_unreachable", "error", True,
          "SmoothCast could not reach the TV to start playback. The TV did not reject the media.",
          "Check that the receiver is switched on and on the same network.",
          "Try again."),
    _spec("cast.command_failed", "error", True,
          "The receiver command failed. Check the receiver connection and try again.",
          "Check that the receiver is on and on the same network.",
          "Retry the action."),
    _spec("cast.status_unavailable", "error", True,
          "The TV answered but did not report what it is playing. Wake the TV, then try again.",
          "Wait a few seconds and try again; SmoothCast reconnects to the TV on retry.",
          "Wake the TV and check that it is on its Cast input.",
          "Switch the TV off and on again if it still reports nothing.",
          "Use Copy diagnostics and include it in a bug report if this keeps happening."),
    _spec("cast.playback_unconfirmed", "error", True,
          "The TV is reachable but did not confirm that it is playing this media.",
          "Look at the TV: another app or cast may have taken over the screen.",
          "Stop casting to this TV from other devices, then try again.",
          "Try again once the TV shows its home screen."),
    _spec("cast.stream_server_failed", "error", True,
          "The SmoothCast streaming server could not start.",
          "Retry the action.", "Restart SmoothCast.",
          "Check that a firewall is not blocking local ports."),
    _spec("cast.command_invalid", "warning", False,
          "The receiver command has invalid settings. Check the values and try again.",
          "Reset the setting you just changed.", "Retry the action."),
    _spec("cast.not_connected", "error", True,
          "Receiver is not connected. Scan the network and choose it again.",
          "Scan the network.", "Choose the receiver again from the list."),
    _spec("cast.no_subtitle_track", "info", False,
          "The receiver has no selectable subtitle track.",
          "Choose a different subtitle source.", "Turn subtitles off."),
    _spec("media.url_invalid", "error", False,
          "A valid HTTP media URL is required.",
          "Enter an address that starts with http:// or https://."),
    _spec("media.type_unsupported", "error", False,
          "The media URL has no supported content type.",
          "Choose media with a known file type.", "Cast a local file instead."),
    _spec("discovery.failed", "warning", True,
          "SmoothCast could not search for receivers. Check your network and scan again.",
          "Check that this computer is on the same network as your receivers.",
          "Scan the network again.", "Turn off any VPN that blocks local devices."),
    _spec("dlna.command_failed", "error", True,
          "The DLNA receiver rejected the command. Try again or choose another receiver.",
          "Retry the action.", "Restart the receiver if it keeps failing.",
          "Choose a Google Cast target instead."),
    _spec("dlna.stop_failed", "info", True,
          "SmoothCast could not finish stopping the DLNA receiver session. The command result is not affected.",
          "No action is needed.", "Restart the receiver if it keeps playing."),
    _spec("dlna.poll_failed", "info", True,
          "SmoothCast could not read the DLNA receiver's playback status this time. It keeps checking.",
          "No action is needed.", "Restart the receiver if its position stops updating."),
    _spec("dlna.renderer_malformed", "warning", True,
          "That DLNA receiver address is not valid.",
          "Choose the receiver again from the list.",
          "If you typed an address, check it for typos."),
    _spec("dlna.renderer_untrusted", "warning", False,
          "SmoothCast will not use a receiver address outside your local network.",
          "Choose a receiver on the same local network.",
          "Turn off any VPN that changes your network."),
    _spec("dlna.description_invalid", "warning", True,
          "The DLNA receiver sent a description SmoothCast could not read.",
          "Retry the action.", "Restart the receiver if it keeps failing.",
          "Choose another receiver."),
    _spec("dlna.not_renderer", "warning", False,
          "That device is not a DLNA media renderer.",
          "Choose a media renderer from the receiver list."),
    _spec("dlna.no_transport", "warning", False,
          "The receiver does not support DLNA playback control (AVTransport).",
          "Choose another receiver."),
    _spec("dlna.port_invalid", "warning", True,
          "That DLNA receiver advertised an invalid service port.",
          "Retry the action.", "Choose another receiver.",
          "Restart the receiver if it keeps failing."),
    _spec("dlna.format_unsupported", "warning", False,
          "The receiver does not support any format SmoothCast can send.",
          "Choose another receiver.",
          "Try a Google Cast target instead."),
    _spec("dlna.media_unsupported", "error", False,
          "That media cannot be prepared for this DLNA receiver.",
          "Choose supported media (MP4 or MPEG-TS).",
          "Try a Google Cast target instead."),
    _spec("dlna.output_unsupported", "warning", False,
          "SmoothCast cannot produce a file this receiver can play.",
          "Choose another receiver.",
          "Try a Google Cast target instead."),
    _spec("media.disk_full", "error", True,
          "Not enough free disk space to prepare this film.",
          "Free some disk space on the drive holding SmoothCast.",
          "Retry the action."),
    _spec("network.port_in_use", "error", True,
          "SmoothCast could not open its streaming port because another program is using it.",
          "Retry the action; SmoothCast picks a free port when it can.",
          "Close other media servers on this computer.", "Restart SmoothCast."),
    _spec("network.interface_unavailable", "error", True,
          "SmoothCast could not find a local network address for streaming.",
          "Connect this computer to Wi-Fi or Ethernet.",
          "Check that the network adapter is enabled.",
          "Reconnect the receiver to the same local network."),
    _spec("network.vpn_default_route", "warning", True,
          "A VPN is carrying your network traffic, so the TV may not be reachable.",
          "Pause the VPN, or allow local network access in its settings.",
          "Choose the receiver again from the list."),
    _spec("network.interface_ambiguous", "warning", True,
          "This computer is on more than one network, and SmoothCast could not tell which one the TV is on.",
          "Choose the network that your TV uses in Network settings.",
          "Disconnect networks you are not using, then scan again."),
    _spec("network.subnet_mismatch", "error", False,
          "The TV is on a different network segment than this computer.",
          "Connect this computer to the same Wi-Fi or VLAN as the TV.",
          "Ask your router admin to allow local discovery between the two networks."),
    _spec("network.client_isolation", "error", False,
          "The network blocks devices from talking to each other (client isolation).",
          "Turn off AP or client isolation on your router, or use a different network.",
          "Join this computer and the TV to the same non-guest network."),
    _spec("network.discovery_blocked", "warning", True,
          "This network does not pass the discovery messages SmoothCast uses to find TVs.",
          "Add the TV by its address instead.",
          "Allow multicast (mDNS) on your router or firewall, then scan again."),
    _spec("internal.unexpected", "error", True,
          "SmoothCast hit an unexpected problem. Retry the action.",
          "Retry the action.",
          "If it keeps happening, use Report a problem in the Help menu."),
)}

FALLBACK = CATALOGUE["internal.unexpected"]

_RECENT: "deque[tuple[float, str, dict[str, str]]]" = deque(maxlen=20)
_RECENT_LOCK = threading.Lock()
_MAX_CONTEXT_KEYS = 6
_MAX_CONTEXT_VALUE = 120


def _bounded_context(context: object) -> dict[str, str]:
    """Clip structured context to a few short string facts (callers pre-redact)."""
    if not isinstance(context, dict):
        return {}
    clean: dict[str, str] = {}
    for key, value in context.items():
        if len(clean) >= _MAX_CONTEXT_KEYS:
            break
        if isinstance(key, str) and isinstance(value, (str, int, float, bool)):
            clean[key[:40]] = str(value)[:_MAX_CONTEXT_VALUE]
    return clean


def record(code: str, context: object = None) -> None:
    """Remember that ``code`` reached a user (bounded ring; context is clipped)."""
    # The failure-reporting path must tolerate invalid third-party metadata.
    canonical = code if type(code) is str and code in CATALOGUE else FALLBACK.code
    try:
        facts = _bounded_context(context)
    except Exception:  # noqa: BLE001 - unbounded context is dropped, never raised
        facts = {}
    entry = (time.time(), canonical, facts)
    with _RECENT_LOCK:
        _RECENT.append(entry)


def recent() -> list[dict]:
    """Last error codes shown, oldest first, for the diagnostics bundle.

    A snapshot taken under the lock; context dicts are copied so a caller can
    neither race a concurrent ``record`` nor edit the stored history.
    """
    with _RECENT_LOCK:
        snapshot = list(_RECENT)
    return [{"at": int(at), "code": code, **({"context": dict(ctx)} if ctx else {})}
            for at, code, ctx in snapshot]


def reset_recent() -> None:
    with _RECENT_LOCK:
        _RECENT.clear()


class SmoothCastError(Exception):
    """An error with a catalogued code; ``context`` holds already-redacted facts."""

    def __init__(self, code: str, *, context: dict[str, str] | None = None,
                 detail: str = "") -> None:
        self.spec = CATALOGUE.get(code, FALLBACK) if type(code) is str else FALLBACK
        self.context = dict(context or {})
        super().__init__(f"{self.spec.code}: {detail}" if detail else self.spec.code)

    @property
    def user_message(self) -> str:  # honoured by failure_boundary.describe
        return self.spec.message

    @property
    def steps(self) -> tuple[str, ...]:
        return self.spec.steps


def coded(exc: BaseException, code: str) -> BaseException:
    """Tag a legacy exception with its catalogue code (message text unchanged)."""
    if code in CATALOGUE:
        exc.code = code  # type: ignore[attr-defined]
    return exc


def describe(exc: object) -> ErrorSpec:
    """Catalogue entry for ``exc``; anything uncatalogued is ``internal.unexpected``."""
    try:
        spec = getattr(exc, "spec", None)
        if isinstance(spec, ErrorSpec) and type(spec.code) is str:
            # Do not trust arbitrary messages or remediation supplied by an
            # exception; the catalogue is the sole authority for public copy.
            return CATALOGUE.get(spec.code, FALLBACK)
    except Exception:  # noqa: BLE001 - an untrusted exception falls back to the catalogue default
        pass
    return FALLBACK
