"""Extra branch coverage for the pure streaming-route planner (#571)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import stream_route as sr
from stream_route import (Capabilities, Destination, Measurements, Policy, Source,
                          choose_stream_route)


def src(**kw):
    base = dict(online=True, public_address=False, container="mp4", video_codec="h264",
                audio_codec="aac", size_bytes=10_000_000, bitrate_bps=4_000_000,
                faststart=True, range_supported=True, if_range_supported=True)
    base.update(kw)
    return Source(**base)


def cap(**kw):
    base = dict(video_codecs=frozenset({"h264"}), audio_codecs=frozenset({"aac"}),
                containers=frozenset({"mp4"}), range_supported=True, mse_supported=True,
                mesh_relay=True, can_transcode=True)
    base.update(kw)
    return Capabilities(**base)


def dst(**kw):
    base = dict(reachable=True, browser_direct_allowed=True, can_transcode=False)
    base.update(kw)
    return Destination(**base)


def meas(**kw):
    return Measurements(**kw)


def plan(s=None, d=None, c=None, m=None, p=None):
    return choose_stream_route(s or src(), d or dst(), c or cap(), m or meas(), p or Policy())


def test_happy_path_prefers_browser_direct_with_filtered_fallback():
    d = plan()
    assert d.route == "direct_browser_range"
    assert d.reasons == ("range_no_reencode",)
    assert d.fallback == ("direct_receiver_range", "mesh_range_relay",
                          "progressive_ingest", "must_complete_upload")


def test_receiver_range_when_browser_direct_or_mse_missing():
    assert plan(d=dst(browser_direct_allowed=False)).route == "direct_receiver_range"
    assert plan(c=cap(mse_supported=False)).route == "direct_receiver_range"


def test_mesh_relay_without_range_then_progressive_without_relay():
    d = plan(s=src(range_supported=False))
    assert d.route == "mesh_range_relay"
    assert d.reasons == ("mesh_relay_no_reencode",)
    d = plan(s=src(range_supported=False), c=cap(mesh_relay=False))
    assert d.route == "progressive_ingest"
    assert d.reasons == ("no_range_progressive",)
    assert d.fallback == ("must_complete_upload",)


def test_playable_without_any_path_must_complete_upload():
    d = plan(s=src(range_supported=False, faststart=False), c=cap(mesh_relay=False))
    assert (d.route, d.reasons, d.fallback) == (
        "must_complete_upload", ("no_range_no_progressive",), ())
    d = plan(s=src(range_supported=False), c=cap(mesh_relay=False),
             p=Policy(allow_progressive=False))
    assert d.route == "must_complete_upload"


@pytest.mark.parametrize("field,value", [("video_codec", "hevc"), ("audio_codec", "dts"),
                                         ("container", "mkv")])
def test_any_unsupported_track_is_not_playable_and_transcodes(field, value):
    m = meas(transcode_throughput_bps=8_000_000)
    d = plan(s=src(**{field: value}), m=m)
    assert d.route == "transcode_at_source"
    assert d.reasons == ("reencode_local",)
    assert d.fallback == ("must_complete_upload",)
    d = plan(s=src(**{field: value}), d=dst(can_transcode=True), m=m)
    assert d.route == "transcode_at_destination"
    assert d.reasons == ("reencode_remote",)


@pytest.mark.parametrize("m,p,c,s", [
    (meas(transcode_throughput_bps=3_999_999), Policy(), cap(), src()),
    (meas(transcode_throughput_bps=9_000_000, transcode_cpu_occupancy=0.91), Policy(), cap(), src()),
    (meas(transcode_throughput_bps=9_000_000), Policy(allow_transcode=False), cap(), src()),
    (meas(transcode_throughput_bps=9_000_000), Policy(), cap(can_transcode=False), src()),
    (meas(transcode_throughput_bps=9_000_000), Policy(), cap(), src(bitrate_bps=0)),
])
def test_transcode_gates_fall_back_to_complete_upload(m, p, c, s):
    d = plan(s=Source(**{**s.__dict__, "video_codec": "hevc"}), c=c, m=m, p=p)
    assert d.route == "must_complete_upload"
    assert d.reasons[-1] == "codec_unsupported"


def test_transcode_cpu_boundary_is_inclusive():
    m = meas(transcode_throughput_bps=4_000_000, transcode_cpu_occupancy=0.9)
    assert plan(s=src(video_codec="hevc"), m=m).route == "transcode_at_source"


@pytest.mark.parametrize("kw,reason", [
    (dict(s=src(online=False)), "source_offline"),
    (dict(s=src(public_address=True)), "public_address_rejected"),
    (dict(d=dst(reachable=False)), "destination_unreachable"),
])
def test_refusals_carry_one_reason_and_no_ladder(kw, reason):
    d = plan(**kw)
    assert (d.route, d.reasons, d.required_buffer_bytes, d.fallback) == ("refuse", (reason,), 0, ())


def test_public_address_allowed_by_policy_routes():
    d = plan(s=src(public_address=True), p=Policy(allow_public_address=True))
    assert d.route == "direct_browser_range"


def test_refusal_order_offline_before_public_before_unreachable():
    d = plan(s=src(online=False, public_address=True), d=dst(reachable=False))
    assert d.reasons == ("source_offline",)
    d = plan(s=src(public_address=True), d=dst(reachable=False))
    assert d.reasons == ("public_address_rejected",)


def test_no_feasible_route_when_budget_excludes_everything():
    d = plan(s=src(range_supported=False, faststart=False), c=cap(mesh_relay=False),
             m=meas(disk_budget_bytes=1))
    assert d.route == "refuse"
    assert d.reasons[-1] == "no_feasible_route"


def test_unknown_size_never_fits_a_positive_disk_budget():
    s = src(size_bytes=0, range_supported=False, faststart=False)
    d = plan(s=s, c=cap(mesh_relay=False), m=meas(disk_budget_bytes=10**9))
    assert d.route == "refuse"


def test_size_exactly_at_budget_fits():
    s = src(size_bytes=1000, range_supported=False, faststart=False)
    d = plan(s=s, c=cap(mesh_relay=False), m=meas(disk_budget_bytes=1000))
    assert d.route == "must_complete_upload"


@pytest.mark.parametrize("budget", [1_000_000, 2_000_000, 3_000_000, 9_999_999])
def test_progressive_needs_capacity_for_entire_staged_file(budget):
    # Even a budget large enough for startup must fit the entire growing file.
    s = src(range_supported=False)
    c = cap(mesh_relay=False)
    d = plan(s=s, c=c, m=meas(disk_budget_bytes=budget))
    assert (d.route, d.reasons, d.fallback) == ("refuse", ("no_feasible_route",), ())


@pytest.mark.parametrize("budget", [0, 10_000_000, 10_000_001])
def test_progressive_admitted_for_exact_fit_or_unmeasured_capacity(budget):
    d = plan(s=src(range_supported=False), c=cap(mesh_relay=False),
             m=meas(disk_budget_bytes=budget))
    assert (d.route, d.required_buffer_bytes, d.fallback) == (
        "progressive_ingest", 2_000_000, ("must_complete_upload",))


@pytest.mark.parametrize("budget", [1_000_000, 3_000_000, 9_999_999])
def test_insufficient_staging_capacity_excludes_only_staged_fallbacks(budget):
    d = plan(m=meas(disk_budget_bytes=budget))
    assert (d.route, d.fallback) == (
        "direct_browser_range", ("direct_receiver_range", "mesh_range_relay"))


def test_missing_if_range_adds_reason_before_route_reason():
    d = plan(s=src(if_range_supported=False))
    assert d.reasons == ("resume_unsupported", "range_no_reencode")


def test_throughput_cold_warm_and_missing_leg():
    assert sr._throughput_bps(meas()) == sr.COLD_THROUGHPUT_BPS
    assert sr._throughput_bps(meas(source_throughput_bps=1, target_throughput_bps=1)) == sr.COLD_THROUGHPUT_BPS
    warm = dict(warm=True)
    assert sr._throughput_bps(meas(source_throughput_bps=2_000_000, target_throughput_bps=5_000_000, **warm)) == 2_000_000
    assert sr._throughput_bps(meas(target_throughput_bps=1_000_000, **warm)) == 1_000_000
    assert sr._throughput_bps(meas(source_throughput_bps=50_000_000, **warm)) == sr.COLD_THROUGHPUT_BPS
    assert sr._throughput_bps(meas(**warm)) == sr.COLD_THROUGHPUT_BPS


def test_required_buffer_zero_bitrate_and_inflation_cap():
    p = Policy()
    assert sr._required_buffer(src(bitrate_bps=0), meas(), p) == 0
    # fast link: no inflation; 4 Mbps * 4 s / 8 = 2_000_000 bytes
    assert sr._required_buffer(src(), meas(warm=True, source_throughput_bps=40_000_000,
                                          target_throughput_bps=40_000_000), p) == 2_000_000
    # absurdly slow link: inflation capped at 4x
    slow = meas(warm=True, source_throughput_bps=1, target_throughput_bps=1)
    assert sr._required_buffer(src(size_bytes=0), slow, p) == 8_000_000
    # unknown size is not capped
    assert sr._required_buffer(src(size_bytes=0), meas(rtt_ms=1000), p) > 0


def test_decision_is_frozen():
    d = plan()
    with pytest.raises(AttributeError):
        d.route = "refuse"  # type: ignore[misc]


@pytest.mark.parametrize("mut", [
    lambda: dict(s=src(container="")),
    lambda: dict(s=src(video_codec="x" * 129)),
    lambda: dict(s=src(audio_codec=None)),
    lambda: dict(s=src(size_bytes=-1)),
    lambda: dict(s=src(size_bytes=True)),
    lambda: dict(s=src(bitrate_bps=1.5)),
    lambda: dict(s=src(online=1)),
    lambda: dict(d=dst(reachable="yes")),
    lambda: dict(c=cap(video_codecs={"h264"})),
    lambda: dict(c=cap(video_codecs=frozenset({""}))),
    lambda: dict(c=cap(audio_codecs=frozenset({1}))),
    lambda: dict(c=cap(containers=frozenset(str(i) for i in range(sr.MAX_TRACKS + 1)))),
    lambda: dict(m=meas(rtt_ms=-1)),
    lambda: dict(m=meas(transcode_cpu_occupancy=1.01)),
    lambda: dict(m=meas(transcode_cpu_occupancy=True)),
    lambda: dict(m=meas(warm=1)),
    lambda: dict(p=Policy(min_startup_buffer_s=0)),
    lambda: dict(p=Policy(min_startup_buffer_s=sr.MAX_BUFFER_S + 1)),
    lambda: dict(p=Policy(min_startup_buffer_s=True)),
    lambda: dict(p=Policy(max_transcode_cpu=-0.1)),
    lambda: dict(p=Policy(allow_transcode=None)),
])
def test_malformed_fields_refuse_invalid_input(mut):
    d = plan(**mut())
    assert (d.route, d.reasons) == ("refuse", ("invalid_input",))


@pytest.mark.parametrize("args", [
    (None, dst(), cap(), meas(), Policy()),
    (src(), None, cap(), meas(), Policy()),
    (src(), dst(), None, meas(), Policy()),
    (src(), dst(), cap(), None, Policy()),
    (src(), dst(), cap(), meas(), None),
    (src(), dst(), cap(), meas(), {"allow_transcode": True}),
])
def test_wrong_argument_types_refuse(args):
    assert choose_stream_route(*args).reasons == ("invalid_input",)


def test_boundary_values_are_accepted():
    s = src(size_bytes=sr.MAX_WIRE_INTEGER, bitrate_bps=0)
    m = meas(rtt_ms=sr.MAX_WIRE_INTEGER, transcode_cpu_occupancy=1.0)
    p = Policy(min_startup_buffer_s=sr.MAX_BUFFER_S, max_transcode_cpu=0.0)
    assert plan(s=s, m=m, p=p).route == "direct_browser_range"
    assert plan(c=cap(video_codecs=frozenset(str(i) for i in range(sr.MAX_TRACKS)) | {"h264"})
                ).route == "refuse"  # 65 entries > MAX_TRACKS
