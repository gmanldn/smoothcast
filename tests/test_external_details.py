import playback_state as ps


def test_external_details_describe_stream_without_leaking_url():
    info = {"content_type": "video/webm", "stream_type": "LIVE", "duration": None,
            "content_id": "https://r3.googlevideo.com/a/b?token=secret",
            "media_metadata": {"title": "Concert", "width": 1920, "height": 1080}}
    text = ps.external_details(info)
    # "Concert" is a programme candidate, so LIVE is only a weak hint (#2071, PR #3246):
    # receivers report false LIVE for finite programmes; the length stays open until resolved.
    assert text == "WebM video · 1920×1080 · Length unknown · r3.googlevideo.com"
    assert "secret" not in text
    assert ps.external_media_labels(info)[0] == "Concert"


def test_external_details_say_live_for_a_live_stream_with_no_finite_identity():
    info = {"content_type": "video/webm", "stream_type": "LIVE", "duration": None,
            "content_id": "https://r3.googlevideo.com/a/b?token=secret",
            "media_metadata": {"title": "Live news", "width": 1920, "height": 1080}}
    text = ps.external_details(info)
    assert text == "WebM video · 1920×1080 · Live · r3.googlevideo.com"
    assert "secret" not in text


def test_external_details_length_and_lan_source_hidden():
    text = ps.external_details({"content_type": "audio/mpeg", "duration": 3725.0,
                                "content_id": "http://192.168.0.5:8000/x.mp3"})
    assert text == "MP3 audio · 1:02:05"


def test_external_details_include_bounded_receiver_metadata_and_technical_facts():
    info = {"content_type": "video/mp4", "stream_type": "BUFFERED", "duration": 3725.0,
            "size_bytes": 2_000_000_000, "video_codec": "h264",
            "content_id": "https://media.example.invalid/path?token=secret",
            "media_metadata": {"seriesTitle": "Series", "subtitle": "Chapter",
                               "artist": "Performer", "albumName": "Album",
                               "season": 2, "episode": 3, "metadataType": 1,
                               "releaseDate": "2005-03-04", "width": 1920, "height": 1080}}
    text = ps.external_details(info)
    for value in ("Series: Series", "Subtitle: Chapter", "Artist: Performer", "Album: Album",
                  "S02E03", "Released: 2005", "MP4 video", "1920×1080", "Video: h264"):
        assert value in text
    assert len(text) <= 160
    assert "secret" not in text and "/path" not in text
    private_labels = ps.external_details({"media_metadata": {
        "subtitle": "https://media.example.invalid/private?token=secret",
        "artist": "/private/account/name"}})
    assert private_labels == "Length unknown"


def test_sparse_same_session_update_keeps_receiver_metadata_but_not_control_state():
    from headless_external import _continuous_metadata

    previous = {"media_session_id": 7, "app_id": "A123", "content_id": "opaque-source",
                "display_name": "Default Media Receiver", "stream_type": "BUFFERED",
                "media_metadata": {"title": "Example episode", "subtitle": "Example subtitle",
                                   "artist": "Example performer", "albumName": "Example album",
                                   "seriesTitle": "Example series", "season": 2, "episode": 3,
                                   "metadataType": 1, "releaseDate": "2020-02-03",
                                   "width": 1280, "height": 720},
                "content_type": "video/mp4", "size_bytes": 12_345, "bitrate_bps": 456_000,
                "video_codec": "h264", "duration": 5400, "supported_media_commands": 3,
                "volume_level": 0.5}
    current = {"media_session_id": 7, "app_id": "A123", "content_id": "opaque-source",
               "display_name": "Default Media Receiver", "stream_type": "BUFFERED",
               "media_metadata": {"title": "Example episode", "artist": "Updated performer"},
               "current_time": 32.0}

    assert ps.external_title_query(previous)[0] == "episode"
    assert ps.external_title_query(current)[0] == "programme"
    merged = _continuous_metadata(previous, current)
    metadata = merged["media_metadata"]
    assert metadata["subtitle"] == "Example subtitle"
    assert metadata["artist"] == "Updated performer"
    assert metadata["albumName"] == "Example album"
    assert metadata["seriesTitle"] == "Example series"
    assert metadata["releaseDate"] == "2020-02-03"
    assert metadata["width"] == 1280 and metadata["height"] == 720
    assert merged["size_bytes"] == 12_345 and merged["bitrate_bps"] == 456_000
    assert merged["video_codec"] == "h264" and merged["content_type"] == "video/mp4"
    assert "supported_media_commands" not in merged and "volume_level" not in merged

    changed = {**current, "media_metadata": {"title": "Different Film (2021)"}}
    rotated = _continuous_metadata(previous, changed)
    assert "artist" not in rotated["media_metadata"]


def test_sparse_year_qualified_film_does_not_inherit_episode_metadata():
    from headless_external import _continuous_metadata

    current = {"media_session_id": 7, "receiver_session_id": "receiver-session",
               "app_id": "A123", "content_id": "opaque-source",
               "media_metadata": {"title": "Example Film (2020)"}}
    previous = {**current, "duration": 5400, "content_type": "video/mp4",
                "media_metadata": {**current["media_metadata"], "seriesTitle": "Example series",
                                   "season": 2, "episode": 3, "subtitle": "Episode details"}}

    assert ps.external_title_query(previous)[0] == "episode"
    assert ps.external_title_query(current)[0] == "film"
    assert _continuous_metadata(previous, current) == current
