# Audio and Video consoles — 2.8 engineering contract

The two tabs use the shared room layout. Put tools that provide immediate
feedback first, then compact cards by task. Every setting states what it
does, when it applies, its default and when to change it. Native details
controls provide help on touch and keyboard as well as hover.

## Feature inventory and next engineering slices

| Area | 2.8 console baseline | Remaining qualification / implementation |
| --- | --- | --- |
| Local picture | Brightness, contrast, saturation, hue, five reversible looks, fit, aspect | Rotation, precise frame-step and zoom under #5066; source-native geometry |
| Cast picture | Four bounded colour controls, auto crop and deinterlace | Optional sharpening, denoise, deband, HDR-to-SDR conversion |
| Delivery | Quality/auto, direct play, rotation, aspect, keep-streaming, encoder priority, scratch and streaming port | Hardware-decoder/encoder and filter capability readout; fallback/latency tests |
| Local diagnostics | Decoded dimensions, playback speed and actual browser-reported dropped/total frames | Codec, colour space/HDR metadata, rendering and buffering telemetry |
| Audio | Master meter, track/sync, three-band tone, trim, dialogue compressor presets, loudness, language routing | Full graphic/parametric EQ, custom dynamics, measured per-stage GR and output true peak, explicit local audio processing |

Local picture looks are deliberately manual and bounded; they are not
automatic scene enhancement. Local controls must never issue room or receiver
commands. Cast controls must pass through host authorization and typed validation.
No filters should be silently enabled on direct play or force a receiver change.

## OSS decision

- [FFmpeg filters](https://ffmpeg.org/ffmpeg-filters.html): use the already
  provisioned FFmpeg first. Its native `unsharp`, `hqdn3d`, `deband`, `yadif`,
  `loudnorm`, `equalizer` and `acompressor` cover the core processing requirements.
  Probe the actual packaged binary, not version numbers. A filter being listed
  is not evidence that a particular graph, hardware backend or receiver works.
- [libplacebo](https://github.com/haasn/libplacebo): evaluate the FFmpeg
  libplacebo filter for GPU scaling, debanding and HDR tone mapping; optional,
  with neutral CPU fallback when GPU initialization or probing fails. No new
  mandatory runtime dependency or implicit download.
- [mpv](https://mpv.io/manual/master/): reference for professional controls,
  including output-aware tone mapping, debanding, interpolation, audio delay and
  ReplayGain. Do not add a second playback engine merely to reproduce its UI.
- FFmpeg's optional Rubber Band filter is worth evaluating if pitch-preserving
  speed changes need higher quality. Confirm availability, packaging and
  licence obligations before distributing a new binary.

## Required tests

1. All navigable panes are exclusive at desktop and mobile widths; the
   navigation matrix and visual gallery include both media panes.
2. Controls have unique IDs, bounded values and accessible help, and cover
   the canonical catalogue without silently omitted controls.
3. Guest, unavailable host, failed write, interrupted reset, invalid input,
   slider drag and source change are exercised against isolated fakes.
4. Local presets operate only on existing local controls; verify neutral
   identity, no request to the receiver, no automatic playback start, and
   truthful diagnostics with unavailable sources.
5. Future encoder filters require synthetic FFmpeg fixtures: neutral bypass,
   known signal response, bounds, capability absence, FFmpeg failure and
   rollback, direct-play preservation, A/V sync and measured CPU/GPU cost.
   For HDR use correctly tagged fixtures and verify output colour metadata.
6. Qualify exact develop SHA on all supported platforms with no real
   receivers or desktop focus. Keep unsupported controls unavailable with
   a reason rather than simulate success.
