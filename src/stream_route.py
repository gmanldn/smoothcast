"""Pure, deterministic streaming-route selection for browser-to-mesh media (#571).

The planner decides the *transfer path* for a browser-sourced media item: play
the original bytes straight through (browser Range, receiver Range, or a mesh
relay), re-encode (at the source or the destination), stream progressively while
the upload is still in flight, or require the whole file to arrive first.

This module is pure: no network, GTK, threads or filesystem. It is a pure
function of its inputs, so the same source/destination always yields the same
decision and the fallback ladder is auditable (and testable) without a device.

Why this differs from the codec-only capability matrix (#513): #513 answers "can
this receiver decode this codec?", one boolean per track. This module answers
"what is the lowest-latency *safe* path to get the bytes there?", which also
depends on Range support, throughput, buffering risk, public-address exposure
and whether the browser itself can play the file. A codec the receiver can
decode is useless if the bytes cannot reach it without a re-encode.

Route / fallback table (chosen when the row's condition holds; the ladder is
filtered to currently eligible steps and tried in order on failure)::

    condition                                   route                    fallback
    ------------------------------------------  -----------------------  -------------------------------------------
    codec ok, range ok, browser-direct allowed  direct_browser_range     receiver_range, mesh_relay, progressive, complete
    codec ok, range ok                          direct_receiver_range    mesh_relay, progressive, complete
    codec ok, no range, mesh relay              mesh_range_relay         progressive, complete
    codec ok, progressive-safe container        progressive_ingest       complete
    codec ok, otherwise                         must_complete_upload     -
    codec not ok, transcode at destination      transcode_at_destination complete
    codec not ok, transcode at source           transcode_at_source      transcode_at_destination, complete
    otherwise                                   must_complete_upload     -

Startup buffer bytes use the slower of the source and target transfer legs;
unmeasured legs use the 8 Mbps cold-start estimate. One measured request RTT is
added to the startup window, and a known file size caps the result. For
original-byte routes with both measured legs and a known finite size, also
reserve the constant-rate cumulative shortfall; this is not proof of VBR
continuity or verified playable bytes.

Never returned: any ``direct_*``/``progressive_*`` route for an unplayable codec,
any route at all for an offline/refused source, and any route for a
public-address source unless the policy explicitly allows it.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from stream_runway import finite_deficit_bytes

Route = Literal[
    "direct_browser_range",
    "direct_receiver_range",
    "mesh_range_relay",
    "transcode_at_source",
    "transcode_at_destination",
    "progressive_ingest",
    "must_complete_upload",
    "refuse",
]

MAX_TRACKS = 64
MAX_WIRE_INTEGER = 2**63 - 1
MAX_BUFFER_S = 3600.0
# Conservative cold-start defaults: assume a modest LAN link until a measurement
# (marked warm) says better.
COLD_THROUGHPUT_BPS = 8_000_000
MAX_BUFFER_INFLATION = 4.0

# Fixed, acyclic ladders. Every step is strictly further down the same order, so
# a fallback cannot loop back to a route already tried.
_FALLBACK: dict[str, tuple[str, ...]] = {
    "direct_browser_range": ("direct_receiver_range", "mesh_range_relay",
                             "progressive_ingest", "must_complete_upload"),
    "direct_receiver_range": ("mesh_range_relay", "progressive_ingest",
                              "must_complete_upload"),
    "mesh_range_relay": ("progressive_ingest", "must_complete_upload"),
    "transcode_at_destination": ("must_complete_upload",),
    "transcode_at_source": ("transcode_at_destination", "must_complete_upload"),
    "progressive_ingest": ("must_complete_upload",),
    "must_complete_upload": (),
    "refuse": (),
}


@dataclass(frozen=True)
class Source:
    """What the browser is offering: the file, its shape and its reachability."""

    online: bool
    public_address: bool
    container: str
    video_codec: str
    audio_codec: str
    size_bytes: int
    bitrate_bps: int
    faststart: bool
    range_supported: bool
    if_range_supported: bool


@dataclass(frozen=True)
class Capabilities:
    """Receiver/browser decode profile (#513) plus transfer capabilities here."""

    video_codecs: frozenset[str]
    audio_codecs: frozenset[str]
    containers: frozenset[str]
    range_supported: bool
    mse_supported: bool
    mesh_relay: bool
    can_transcode: bool


@dataclass(frozen=True)
class Destination:
    """The selected playback target as an observation, not a command."""

    reachable: bool
    browser_direct_allowed: bool
    can_transcode: bool


@dataclass(frozen=True)
class Measurements:
    """Bounded observations; ``warm`` gates whether throughput is trusted."""

    source_throughput_bps: int = 0
    target_throughput_bps: int = 0
    rtt_ms: int = 0
    transcode_throughput_bps: int = 0
    transcode_cpu_occupancy: float = 0.0
    disk_budget_bytes: int = 0
    warm: bool = False


@dataclass(frozen=True)
class Policy:
    """Owner policy and safety limits."""

    allow_transcode: bool = True
    allow_progressive: bool = True
    allow_public_address: bool = False
    min_startup_buffer_s: float = 4.0
    max_transcode_cpu: float = 0.9


@dataclass(frozen=True)
class Decision:
    route: Route
    reasons: tuple[str, ...]
    required_buffer_bytes: int
    fallback: tuple[Route, ...]


def _decision(route: Route, *reasons: str, buffer_bytes: int = 0) -> Decision:
    return Decision(route, tuple(reasons), buffer_bytes, _FALLBACK[route])


def _valid_tracks(codecs: object) -> bool:
    if not isinstance(codecs, frozenset) or len(codecs) > MAX_TRACKS:
        return False
    return all(isinstance(c, str) and 0 < len(c) <= 128 for c in codecs)


def _valid(source: object, destination: object, capabilities: object,
           measurements: object, policy: object) -> bool:
    if not isinstance(source, Source) or not isinstance(capabilities, Capabilities):
        return False
    if not isinstance(destination, Destination) or not isinstance(measurements, Measurements):
        return False
    if not isinstance(policy, Policy):
        return False
    for flag in (source.online, source.public_address, source.faststart,
                 source.range_supported, source.if_range_supported,
                 capabilities.range_supported, capabilities.mse_supported,
                 capabilities.mesh_relay, capabilities.can_transcode,
                 destination.reachable, destination.browser_direct_allowed,
                 destination.can_transcode, measurements.warm,
                 policy.allow_transcode, policy.allow_progressive,
                 policy.allow_public_address):
        if type(flag) is not bool:
            return False
    for text in (source.container, source.video_codec, source.audio_codec):
        if not isinstance(text, str) or not text or len(text) > 128:
            return False
    for count in (source.size_bytes, source.bitrate_bps, measurements.source_throughput_bps,
                  measurements.target_throughput_bps, measurements.rtt_ms,
                  measurements.transcode_throughput_bps, measurements.disk_budget_bytes):
        if type(count) is not int or not 0 <= count <= MAX_WIRE_INTEGER:
            return False
    for cpu in (measurements.transcode_cpu_occupancy, policy.max_transcode_cpu):
        if isinstance(cpu, bool) or not isinstance(cpu, (int, float)) or not 0.0 <= cpu <= 1.0:
            return False
    buffer_s = policy.min_startup_buffer_s
    if (isinstance(buffer_s, bool) or not isinstance(buffer_s, (int, float))
            or not 0.0 < buffer_s <= MAX_BUFFER_S):
        return False
    return (_valid_tracks(capabilities.video_codecs)
            and _valid_tracks(capabilities.audio_codecs)
            and _valid_tracks(capabilities.containers))


def _playable(source: Source, capabilities: Capabilities) -> bool:
    """True only when the receiver can decode the source with no re-encode."""
    return (source.video_codec in capabilities.video_codecs
            and source.audio_codec in capabilities.audio_codecs
            and source.container in capabilities.containers)


def _progressive_safe(source: Source, policy: Policy) -> bool:
    """A faststart container can be played from the growing host file mid-upload.

    Progressive ingest reads the staged copy on the host, so it depends on the
    container being progressively decodable (moov before mdat), not on the
    browser offering HTTP Range.
    """
    return policy.allow_progressive and source.faststart


def _throughput_bps(measurements: Measurements) -> int:
    """Estimate end-to-end media throughput from both independently measured legs."""
    if not measurements.warm:
        return COLD_THROUGHPUT_BPS
    # A missing leg keeps its conservative cold-start estimate. The slowest
    # leg limits the bytes that can reach the playback buffer.
    source = measurements.source_throughput_bps or COLD_THROUGHPUT_BPS
    target = measurements.target_throughput_bps or COLD_THROUGHPUT_BPS
    return min(source, target)


def _required_buffer(source: Source, measurements: Measurements, policy: Policy) -> int:
    """Startup bytes, including one request RTT and the slower transfer leg."""
    if source.bitrate_bps <= 0:
        return 0
    throughput = _throughput_bps(measurements)
    inflation = 1.0
    if throughput < source.bitrate_bps:
        inflation = min(MAX_BUFFER_INFLATION, source.bitrate_bps / max(1, throughput))
    request_s = measurements.rtt_ms / 1000.0
    required = int(source.bitrate_bps * (policy.min_startup_buffer_s + request_s)
                   * inflation / 8.0)
    # A known finite source cannot require more startup bytes than it contains.
    return min(required, source.size_bytes) if source.size_bytes else required


def _can_transcode(destination: Destination, capabilities: Capabilities,
                   source: Source, measurements: Measurements, policy: Policy) -> bool:
    return (policy.allow_transcode
            and capabilities.can_transcode
            and source.bitrate_bps > 0
            and measurements.transcode_cpu_occupancy <= policy.max_transcode_cpu
            and measurements.transcode_throughput_bps >= source.bitrate_bps)


def choose_stream_route(source: Source, destination: Destination,
                        capabilities: Capabilities, measurements: Measurements,
                        policy: Policy) -> Decision:
    """Return a reproducible route decision with reasons and a fallback ladder.

    The result is an observation, never a command: the owning playback
    controller still checks the lease, the receiver and the session before it
    starts anything. An unplayable codec is never claimed playable, and a
    public-address source is refused unless the policy allows it.
    """
    if not _valid(source, destination, capabilities, measurements, policy):
        return _decision("refuse", "invalid_input")
    if not source.online:
        return _decision("refuse", "source_offline")
    if source.public_address and not policy.allow_public_address:
        return _decision("refuse", "public_address_rejected")
    if not destination.reachable:
        return _decision("refuse", "destination_unreachable")

    reasons: list[str] = []
    if not source.if_range_supported:
        reasons.append("resume_unsupported")
    buffer_bytes = _required_buffer(source, measurements, policy)

    playable = _playable(source, capabilities)
    # For original-byte routes, account for the entire finite session rather
    # than only inflating the first few seconds. Transcoding changes bitrate,
    # so the original-media forecast is not valid for a transcoded route.
    if playable:
        deficit = finite_deficit_bytes(
            source.size_bytes, source.bitrate_bps,
            source_bps=measurements.source_throughput_bps,
            target_bps=measurements.target_throughput_bps, warm=measurements.warm)
        if deficit:
            buffer_bytes = max(buffer_bytes, deficit)
            reasons.append("sustained_rate_deficit")
        elif (measurements.warm and not source.size_bytes and
              0 < min(measurements.source_throughput_bps,
                      measurements.target_throughput_bps) < source.bitrate_bps):
            reasons.append("finite_runway_unproven")
    # A zero disk budget means unmeasured, not known exhausted. A positive
    # budget is an explicit bound on paths that need a local staged copy.
    budget = measurements.disk_budget_bytes
    complete_fits = not budget or (source.size_bytes > 0 and source.size_bytes <= budget)
    # Progressive ingest retains the growing staged file, not just its startup
    # buffer. A known budget must cover the complete object as well.
    progressive_fits = complete_fits and (not budget or buffer_bytes <= budget)
    range_ok = source.range_supported and capabilities.range_supported
    eligible: list[Route] = []
    if playable:
        if range_ok and destination.browser_direct_allowed and capabilities.mse_supported:
            eligible.append("direct_browser_range")
        if range_ok:
            eligible.append("direct_receiver_range")
        if capabilities.mesh_relay:
            eligible.append("mesh_range_relay")
        if _progressive_safe(source, policy) and progressive_fits:
            eligible.append("progressive_ingest")
    elif _can_transcode(destination, capabilities, source, measurements, policy):
        if destination.can_transcode:
            eligible.append("transcode_at_destination")
        else:
            eligible.append("transcode_at_source")
    if complete_fits:
        eligible.append("must_complete_upload")
    if not eligible:
        return _decision("refuse", *reasons, "no_feasible_route")
    route = eligible[0]
    reason = {
        "direct_browser_range": "range_no_reencode",
        "direct_receiver_range": "range_no_reencode",
        "mesh_range_relay": "mesh_relay_no_reencode",
        "progressive_ingest": "no_range_progressive",
        "transcode_at_destination": "reencode_remote",
        "transcode_at_source": "reencode_local",
        "must_complete_upload": "no_range_no_progressive" if playable else "codec_unsupported",
    }[route]
    # The static ladder describes ordering, not authorization. Never advertise
    # an ineligible fallback; the owner must replan if observations change.
    fallback = tuple(step for step in _FALLBACK[route] if step in eligible)
    return Decision(route, (*reasons, reason), buffer_bytes, fallback)
