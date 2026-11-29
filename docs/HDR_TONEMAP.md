# HDR10-to-SDR conversion (#26 / SC-019)

On an HLS or DLNA transcode, SmoothCast uses FFprobe's **selected motion-video stream**
to recognise HDR10 only when its transfer (`smpte2084`), primaries (`bt2020`),
and matrix (`bt2020nc` or `bt2020c`) are all explicitly signalled.
Recognised HDR10 is decoded to linear light, tone-mapped with FFmpeg's Hable
operator, then converted to BT.709/8-bit 4:2:0 before SDR H.264 encoding.
Tone mapping runs before subtitle overlays, so captions are not colour-shifted.

The selected FFmpeg must provide `zscale` and `tonemap`. If either is missing,
the attempt fails clearly **before replacing an owned receiver session**.
SDR sources are unchanged and never incur the probe. Unknown or contradictory
colour metadata are *not guessed* to be HDR10; HLG and Dolby Vision need
separate treatment. Hardware encoding is bypassed for the HDR10 filter chain.

Headless tests: `pytest -q tests/test_hdr_tonemap.py`; real synthetic
FFmpeg integration: `SMOOTHCAST_REAL_FFMPEG=1 pytest -q tests/test_hdr_tonemap.py`.
The synthetic clip checks codec/colour signalling, **not** reference-video
perceptual fidelity or TV compatibility. Real SDR receiver comparison,
CPU/GPU throughput and real HDR10 reference clips remain to be qualified and
recorded in #208 and this issue before claiming full hardware support.

## Local CPU throughput sample (28 Nov 2026)

On a Debian 13 x86_64 host with an Intel Core m3-7Y32 (2 cores / 4 threads),
FFmpeg 7.1.5 processed 120 synthetic 1920×1080 frames through the exact
`SDR_FILTER` chain and `libx264 -preset veryfast`. `ffmpeg -benchmark` reported
36.411 s wall time, 21.613 s user CPU, 1.498 s system CPU, 435,936 KiB peak
RSS, and 3.3 fps (0.135× real time). The run used CPU filtering and CPU
encoding, matching SmoothCast's current HDR route, which deliberately bypasses
hardware encoding. This result is too slow for real-time playback on this host.

The source was FFmpeg `testsrc2`, converted to 10-bit and tagged as PQ/BT.2020;
it is a throughput fixture, **not** HDR reference footage. It cannot establish
tone-mapping appearance, real decode cost, GPU performance, or receiver
compatibility. Intel VA-API is present on this host, but current SmoothCast HDR
playback does not use it. Reference-footage comparison, an approved GPU path,
and a real SDR receiver remain open qualification work; do not infer them from
this CPU sample.
