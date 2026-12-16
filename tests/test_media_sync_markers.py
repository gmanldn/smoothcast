"""Independent decoded-output oracle for the combined timing filters (#5134)."""
import shutil
import subprocess

import pytest

import audio_delay
import subtitle_delay

np = pytest.importorskip("numpy")  # absent on the portable CI images

FFMPEG = shutil.which("ffmpeg")
RATE, WIDTH, HEIGHT = 16000, 320, 180
MARKERS = (1, 3, 5, 7)
# These source onsets lie on the output frame grid at both 25/50 fps and 1x/2x.
ALIGNED_MARKERS = (0.96, 2.96, 4.96, 6.96)


def ffmpeg(folder, *args):
    return subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                           "-threads", "1", "-filter_threads", "1", *args],
                          cwd=folder, check=True, capture_output=True, timeout=30).stdout


@pytest.fixture(scope="module", params=(25, 50))
def sync_media(tmp_path_factory, request):
    return build_sync_media(tmp_path_factory, request.param, MARKERS)


@pytest.fixture(scope="module", params=(25, 50))
def aligned_sync_media(tmp_path_factory, request):
    return build_sync_media(tmp_path_factory, request.param, ALIGNED_MARKERS)


def cue_timestamp(seconds):
    millis = round(seconds * 1000)
    whole, fraction = divmod(millis, 1000)
    return f"00:00:{whole:02d},{fraction:03d}"


def build_sync_media(tmp_path_factory, fps, markers):
    if not FFMPEG:
        pytest.skip("FFmpeg is required")
    filters = ffmpeg(tmp_path_factory.getbasetemp(), "-filters")
    if b" subtitles " not in filters:
        pytest.skip("FFmpeg with libass is required")
    folder = tmp_path_factory.mktemp("sync-markers")
    active = "+".join(f"gte(t,{t})*lt(t,{t + .4})" for t in markers)
    (folder / "cue.srt").write_text("\n\n".join(
        f"{i}\n{cue_timestamp(t)} --> {cue_timestamp(t + .4)}\nSYNC"
        for i, t in enumerate(markers, 1)) + "\n", encoding="utf-8")
    ffmpeg(folder, "-f", "lavfi", "-i",
           f"color=black:s={WIDTH}x{HEIGHT}:r={fps}:d=8,"
           f"drawbox=x=0:y=0:w=80:h=40:color=white:t=fill:enable='{active}'",
           "-f", "lavfi", "-i",
           f"aevalsrc='if({active},0.7*sin(2*PI*440*t),0)':s={RATE}:d=8",
           "-c:v", "ffv1", "-c:a", "pcm_s16le", "source.mkv")
    return folder, fps


def onsets(mask, rate):
    mask = np.asarray(mask, dtype=bool)
    return np.flatnonzero(mask & ~np.r_[False, mask[:-1]]) / rate


def measure(folder, fps, seek, speed, audio_ms, cue_ms):
    shift = subtitle_delay.filter_shift(seek, cue_ms)
    video = ["subtitles=filename=cue.srt"]
    if shift:
        video = [shift[0], *video, shift[1]]
    if speed != 1:
        video.append(f"setpts=PTS/{speed}")
    video.extend((f"fps={fps}", "format=gray"))
    audio = ([f"atempo={speed}"] if speed != 1 else []) + audio_delay.filters(audio_ms)
    cmd = ["-ss", str(seek), "-i", "source.mkv"]
    ffmpeg(folder, *cmd, "-vf", ",".join(video), "-af", ",".join(audio) or "anull",
           "-c:v", "ffv1", "-c:a", "pcm_s16le", "output.mkv")
    raw = ffmpeg(folder, "-i", "output.mkv", "-map", "0:v:0", "-pix_fmt", "gray",
                 "-f", "rawvideo", "-")
    frames = np.frombuffer(raw, dtype=np.uint8).reshape(-1, HEIGHT, WIDTH)
    picture = onsets(frames[:, :40, :80].mean(axis=(1, 2)) > 128, fps)
    cues = onsets((frames[:, HEIGHT // 2:, :] > 128).sum(axis=(1, 2)) > 40, fps)
    raw = ffmpeg(folder, "-i", "output.mkv", "-map", "0:a:0", "-ac", "1", "-ar", str(RATE),
                 "-f", "s16le", "-")
    samples = np.frombuffer(raw, dtype="<i2").astype(np.int32)
    block = RATE // 100
    samples = samples[:len(samples) // block * block].reshape(-1, block)
    active = np.max(np.abs(samples), axis=1) > 1500
    starts = np.flatnonzero(active & ~np.r_[False, active[:-1]])
    sound = np.asarray([(i * block + np.flatnonzero(np.abs(samples[i]) > 1500)[0]) / RATE
                        for i in starts])
    return picture, sound, cues


def assert_sync(picture, sound, cues, expected, fps):
    assert len(picture) == len(sound) == len(cues) == len(expected)
    np.testing.assert_allclose(picture, expected, atol=1 / fps, rtol=0)
    # Audio is not frame-quantised, so it is anchored to the ideal time directly.
    np.testing.assert_allclose(sound, expected, atol=.04 + 1e-8, rtol=0)
    # A picture onset can only land on a frame boundary at or after the marker, so
    # against the audio it may sit up to one whole frame later (#5637: at 25 fps and
    # 2x the marker at 0.5 s can only appear at 0.52 s, 20 ms late, while atempo
    # leaves the sound up to 28 ms early).
    np.testing.assert_allclose(sound, picture, atol=.04 + 1 / fps + 1e-8, rtol=0)
    np.testing.assert_allclose(cues, picture, atol=.1, rtol=0)


@pytest.mark.parametrize("seek,speed", [(0, 1), (2, 1), (0, 2), (2, 2)])
def test_combined_decoded_marker_timing(sync_media, seek, speed):
    expected = [(t - seek) / speed for t in MARKERS if t >= seek]
    folder, fps = sync_media
    assert_sync(*measure(folder, fps, seek, speed, 0, 0), expected, fps)


@pytest.mark.parametrize("audio_ms,cue_ms", [(200, 0), (0, 300)])
def test_timing_oracle_rejects_known_misalignment(sync_media, audio_ms, cue_ms):
    folder, fps = sync_media
    picture, sound, cues = measure(folder, fps, 0, 1, audio_ms, cue_ms)
    assert len(picture) == len(sound) == len(cues) == len(MARKERS)
    with pytest.raises(AssertionError):
        assert_sync(picture, sound, cues, MARKERS, fps)
    if audio_ms:
        np.testing.assert_allclose(sound - picture, audio_ms / 1000, atol=.04, rtol=0)
    else:
        np.testing.assert_allclose(cues - picture, cue_ms / 1000, atol=.1, rtol=0)


@pytest.fixture(scope="module")
def fast_seek_markers(sync_media):
    folder, fps = sync_media
    return measure(folder, fps, 2, 2, 0, 0)


@pytest.mark.parametrize("audio_ms,cue_ms", [(200, 0), (-200, 0), (0, 300), (0, -300)])
def test_signed_delay_domains_after_seek_and_speed_change(sync_media, fast_seek_markers,
                                                         audio_ms, cue_ms):
    """Audio delay is output time; subtitle delay is source time before speed."""
    folder, fps = sync_media
    picture, sound, cues = measure(folder, fps, 2, 2, audio_ms, cue_ms)
    base_picture, base_sound, base_cues = fast_seek_markers
    # Preserve the absolute sync tests above. This independent relative oracle
    # checks user-controlled offsets even when baseline A/V alignment is red.
    assert len(picture) == len(sound) == len(cues) == len(base_picture) == 3
    assert len(base_sound) == len(base_cues) == 3
    np.testing.assert_array_equal(picture, base_picture)
    if audio_ms:
        np.testing.assert_array_equal(cues, base_cues)
        np.testing.assert_allclose(sound - base_sound, audio_ms / 1000,
                                   atol=.002, rtol=0)
    else:
        np.testing.assert_array_equal(sound, base_sound)
        np.testing.assert_allclose(cues - base_cues, cue_ms / 2000,
                                   atol=1 / fps + 1e-8, rtol=0)


@pytest.mark.parametrize("seek,speed", [(0, 1), (2, 1), (0, 2), (2, 2)])
def test_frame_aligned_decoded_markers_meet_strict_av_budget(aligned_sync_media, seek, speed):
    """Remove fixture phase ambiguity without weakening the off-grid oracle."""
    folder, fps = aligned_sync_media
    expected = np.asarray([(t - seek) / speed for t in ALIGNED_MARKERS if t >= seek])
    # Prove the marker design is aligned before measuring the actual decoded output.
    np.testing.assert_allclose(expected * fps, np.round(expected * fps), atol=1e-8, rtol=0)
    picture, sound, cues = measure(folder, fps, seek, speed, 0, 0)
    assert len(picture) == len(sound) == len(cues) == len(expected)
    np.testing.assert_allclose(picture, expected, atol=1e-8, rtol=0)
    np.testing.assert_allclose(sound, expected, atol=.04 + 1e-8, rtol=0)
    np.testing.assert_allclose(sound, picture, atol=.04 + 1e-8, rtol=0)
    np.testing.assert_allclose(cues, picture, atol=.1, rtol=0)
