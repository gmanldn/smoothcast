"""Technical probe metadata must survive cache reuse without another probe."""
import json

import media_probe_facts as facts
from media_index import MediaIndexStore, MediaSummary, parse_probe


def sample():
    return {
        "format": {
            "filename": "https://private.example/stream?token=secret",
            "format_name": "matroska,webm", "size": "987654321",
            "bit_rate": "4500000", "duration": "120.5",
            "tags": {"TITLE": "Example", "show": "Series", "season_number": "2",
                     "episode_sort": "3", "comment": "secret", "artist": "/private/path"},
        },
        "streams": [
            {"index": 0, "codec_type": "video", "codec_name": "hevc",
             "width": 3840, "height": 2160, "avg_frame_rate": "24000/1001",
             "pix_fmt": "yuv420p10le", "color_transfer": "smpte2084",
             "extradata": "secret"},
            {"index": 1, "codec_type": "audio", "codec_name": "eac3",
             "sample_rate": "48000", "channels": 6, "channel_layout": "5.1(side)",
             "tags": {"language": "eng"}},
            {"index": 2, "codec_type": "subtitle", "codec_name": "subrip",
             "tags": {"language": "fra"}, "disposition": {"forced": 1}},
        ],
    }


def test_probe_facts_are_persisted_and_reused(tmp_path):
    summary = parse_probe(sample())
    assert summary.duration == 120.5
    evidence = summary.facts
    assert evidence["size"] == 987654321
    assert evidence["bit_rate"] == 4500000
    assert evidence["format_name"] == "matroska,webm"
    assert evidence["tags"] == {"title": "Example", "show": "Series",
                                "season_number": "2", "episode_sort": "3"}
    video, audio, subtitle = evidence["streams"]
    assert (video["width"], video["height"], video["codec_name"]) == (3840, 2160, "hevc")
    assert video["avg_frame_rate"] == 24000 / 1001
    assert video["color_transfer"] == "smpte2084"
    assert audio["channels"] == 6 and audio["sample_rate"] == 48000
    assert subtitle["tags"]["language"] == "fra" and subtitle["disposition"]["forced"] == 1
    assert "secret" not in json.dumps(evidence) and "private" not in json.dumps(evidence)
    first = MediaIndexStore(tmp_path)
    assert first.put("qh:abc", summary)
    assert MediaIndexStore(tmp_path).get("qh:abc") == summary


def test_old_summary_still_reads_without_inventing_facts():
    row = {"schema": 1, "duration": 10, "start": 0, "end": 10, "video_stream": 0}
    summary = MediaSummary.from_json(row)
    assert summary.facts == {} and "facts" not in summary.to_json()


def test_untrusted_facts_bounded_and_revalidated_from_disk():
    data = sample()
    data["format"]["size"] = "-99"
    data["format"]["bit_rate"] = "9" * 100
    data["format"]["tags"]["TITLE"] = "https://private.example"
    data["streams"][0]["avg_frame_rate"] = "1/0"
    data["streams"][0]["width"] = True
    data["streams"] *= 200
    evidence = facts.extract(data)
    assert "size" not in evidence and "bit_rate" not in evidence
    assert "title" not in evidence["tags"]
    assert "avg_frame_rate" not in evidence["streams"][0]
    assert "width" not in evidence["streams"][0]
    assert len(evidence["streams"]) == facts.MAX_TRACKS
    row = MediaSummary(10, 0, 10).to_json()
    row["facts"] = {"filename": "secret", "size": -1, "streams": [{"codec_type": "audio",
                                                                   "codec_name": "aac"}]}
    summary = MediaSummary.from_json(row)
    assert summary.facts == {"streams": [{"codec_type": "audio", "codec_name": "aac"}]}


def test_invalid_case_alias_cannot_replace_safe_title():
    data = sample()
    data["format"]["tags"]["title"] = "https://private.example"
    evidence = facts.extract(data)
    assert evidence["tags"]["title"] == "Example"
    assert "private.example" not in json.dumps(evidence)


def test_content_evidence_accumulates_across_partial_and_finite_probes(tmp_path):
    key = "qh:example"
    index = MediaIndexStore(tmp_path)
    first = {"size": 42, "tags": {"title": "Example", "genre": "Drama"},
             "streams": [{"index": 0, "codec_type": "video", "codec_name": "hevc",
                          "width": 1920, "color_transfer": "smpte2084"}]}
    second = {"bit_rate": 4000, "tags": {"artist": "Example Artist"},
              "streams": [{"index": 0, "codec_type": "video", "codec_name": "hevc",
                           "height": 1080}]}
    assert index.put_facts(key, first)
    assert index.put_facts(key, second)
    combined = MediaIndexStore(tmp_path).get_facts(key)
    assert combined.get("size") == 42 and combined.get("bit_rate") == 4000, combined
    assert combined["tags"] == {"title": "Example", "genre": "Drama", "artist": "Example Artist"}
    assert combined["streams"][0]["width"] == 1920
    assert combined["streams"][0]["height"] == 1080
    assert combined["streams"][0]["color_transfer"] == "smpte2084"
    measured = MediaSummary(120, 0, 120, facts={"size": 43, "tags": {"title": "Measured"}})
    assert index.put(key, measured)
    assert index.put_facts(key, {"tags": {"album": "Soundtrack", "title": "Weak"},
                                 "size": 999})
    reopened = MediaIndexStore(tmp_path)
    result = reopened.get(key)
    assert (result.duration, result.start, result.end) == (120, 0, 120)
    assert result == measured  # finite-summary API remains independent of the sidecar
    enriched = reopened.get_facts(key)
    assert enriched["size"] == 43
    assert enriched["tags"] == {"title": "Measured", "genre": "Drama",
                               "artist": "Example Artist", "album": "Soundtrack"}
    assert enriched["streams"] == combined["streams"]
    assert reopened.put(key, MediaSummary(121, 0, 121, facts={"format_name": "matroska,webm"}))
    latest = reopened.get(key)
    assert latest.duration == 121 and latest.facts["size"] == 43
    latest_facts = reopened.get_facts(key)
    assert latest_facts["tags"] == enriched["tags"]
    assert latest_facts["streams"] == enriched["streams"]
    assert latest_facts["format_name"] == "matroska,webm"
    assert reopened.get_facts("qh:other") == {}
    reopened.delete(key)
    assert reopened.get(key) is None and reopened.get_facts(key) == {}


def test_track_merge_requires_unambiguous_compatible_absolute_index():
    base = {"streams": [{"index": 0, "codec_type": "video", "codec_name": "hevc", "width": 1920}]}
    for invalid in (
        [{"index": 0, "codec_type": "audio", "channels": 6}],
        [{"index": 0, "codec_type": "video", "codec_name": "h264", "height": 720}],
        [{"codec_type": "video", "codec_name": "hevc", "height": 720}],
        [{"index": 0, "codec_type": "video", "height": 720},
         {"index": 0, "codec_type": "video", "height": 1080}],
    ):
        assert facts.merge(base, {"streams": invalid}) == base
    extra = {"streams": [{"index": 0, "codec_type": "video", "codec_name": "hevc", "height": 1080},
                         {"index": 1, "codec_type": "audio", "codec_name": "aac", "channels": 2}]}
    merged = facts.merge(base, extra)
    assert merged["streams"] == [{**base["streams"][0], "height": 1080}, extra["streams"][1]]
    assert "height" not in base["streams"][0]


def test_accumulation_revalidates_private_and_bounded_facts():
    primary = {"tags": {"title": "Example"}}
    extra = {"tags": {"title": "https://private.example", "genre": "Drama"},
             "filename": "secret", "size": True}
    assert facts.merge(primary, extra) == {"tags": {"title": "Example", "genre": "Drama"}}
    rows = [{"index": i, "codec_type": "audio"} for i in range(300)]
    assert len(facts.merge({}, {"streams": rows})["streams"]) == facts.MAX_TRACKS
    assert facts.merge({}, {}) == {}
