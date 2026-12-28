# SmoothCast planner outcome matrix (#9202)

What the product decides today for each file of the real-media corpus
(`scripts/ci/make_media_corpus.py`): `direct`, `copy-video` (HLS with
`-c:v copy`), `transcode` (HLS, software H.264) or `refuse` with the
product's reason. Each cell reads `outcome: video height depth / audio`.
`≤1080p` is the encoder's scale ceiling; otherwise the height is the
source's coded height, made even when encoding. A rotation tag is not
counted: FFmpeg turns such a picture upright, which swaps its sides.

These are decisions, not proof of playback: output conformance and real
receivers are checked elsewhere. Conditions: fresh settings, quality
`balanced` (the automatic tier may pick 720p on a slow host), no hardware
encoder, no sidecar subtitles, no learned receiver history, DLNA not
included. Video copy is off unless `SMOOTHCAST_HLS_COPY=1`.

| File | Receivers | Default settings | Sound: original | Original + video copy opt-in |
| --- | --- | --- | --- | --- |
| h264_high40_1080p30_aac.mp4 | all | transcode: h264 1080p 8-bit / aac 2ch | direct: h264 1080p 8-bit / aac 2ch | direct: h264 1080p 8-bit / aac 2ch |
| h264_high42_1080p60_aac.mkv | all | transcode: h264 1080p 8-bit / aac 2ch | transcode: h264 1080p 8-bit / aac 2ch | transcode: h264 1080p 8-bit / aac 2ch |
| hevc_main10_2160p24_hdr10_eac3.mkv | all | transcode: h264 ≤1080p 8-bit / aac 2ch | transcode: h264 ≤1080p 8-bit / aac 2ch | transcode: h264 ≤1080p 8-bit / aac 2ch |
| hevc_main_1080p30_ac3.mp4 | all | transcode: h264 1080p 8-bit / aac 2ch | transcode: h264 1080p 8-bit / aac 2ch | transcode: h264 1080p 8-bit / aac 2ch |
| vp9_1080p30_opus.webm | all | transcode: h264 1080p 8-bit / aac 2ch | transcode: h264 1080p 8-bit / aac 2ch | transcode: h264 1080p 8-bit / aac 2ch |
| av1_1080p30_opus.mkv | all | transcode: h264 1080p 8-bit / aac 2ch | transcode: h264 1080p 8-bit / aac 2ch | transcode: h264 1080p 8-bit / aac 2ch |
| mpeg2_576i25_mp2.ts | all | transcode: h264 576p 8-bit / aac 2ch | transcode: h264 576p 8-bit / aac 2ch | transcode: h264 576p 8-bit / aac 2ch |
| h264_vfr.mkv | all | transcode: h264 720p 8-bit / aac 2ch | transcode: h264 720p 8-bit / aac 2ch | copy-video: h264 720p 8-bit / aac 2ch |
| h264_rotated_720x405.mov | all | transcode: h264 404p 8-bit / aac 2ch | transcode: h264 404p 8-bit / aac 2ch | transcode: h264 404p 8-bit / aac 2ch |
| h264_multitrack_text_subs.mkv | all | transcode: h264 720p 8-bit / aac 2ch | transcode: h264 720p 8-bit / aac 2ch | transcode: h264 720p 8-bit / aac 2ch |
| h264_dvd_bitmap_subs.mkv | all | transcode: h264 720p 8-bit / aac 2ch | transcode: h264 720p 8-bit / aac 2ch | transcode: h264 720p 8-bit / aac 2ch |
| flac_stereo.flac | all | transcode: no video / aac 2ch | transcode: no video / aac 2ch | transcode: no video / aac 2ch |
| mp3_stereo.mp3 | all | transcode: no video / aac 2ch | transcode: no video / aac 2ch | transcode: no video / aac 2ch |

Receiver columns are the `fakecast/profiles.py` profiles, asked about as:

| Profile | Model string |
| --- | --- |
| generic | (none) |
| chromecast-gen1 | Chromecast |
| chromecast-gen2 | Chromecast |
| chromecast-gen3 | Chromecast |
| chromecast-ultra | Chromecast Ultra |
| chromecast-with-google-tv | Chromecast with Google TV |
| nest-hub | Google Nest Hub |
| nest-hub-max | Google Nest Hub Max |
| google-tv-streamer | Google TV Streamer |

Regenerate: `python3 scripts/ci/render_playback_matrix.py --write`.
Verify: `python3 scripts/ci/render_playback_matrix.py --check`.
