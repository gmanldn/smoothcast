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
