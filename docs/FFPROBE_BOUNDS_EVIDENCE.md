# FFprobe bounds evidence — 2026-12-23

This is a local Linux measurement of the bounded probe runner at develop SHA
`1036b991799bea79ab34e0403339f060007ec289`. It is not a release qualification
or a claim of cross-platform support.

## Synthetic media probes

Environment: Linux x86_64, FFprobe 7.1.6-0+deb13u1. The fixtures were generated
locally with FFmpeg and contain no external media. Each timing sample includes
one fresh FFprobe process. “First process” used a freshly copied pathname; the
OS page cache was not evicted, so it is not a cold-disk measurement. “Repeat
process” probes the same pathname again. P95 uses nearest-rank selection over
40 samples per fixture and group.

| Fixture | File size | Probe JSON | Metadata shape | First process p50 / p95 | Repeat process p50 / p95 |
| --- | ---: | ---: | --- | ---: | ---: |
| MP4, 1 video + 1 audio stream | 12,950 B | 4,446 B | 2 streams, 0 chapters | 247.57 / 637.98 ms | 254.03 / 459.80 ms |
| MKV, 1 video + 12 audio streams | 71,775 B | 37,089 B | 13 streams, 60 chapters | 188.75 / 278.57 ms | 195.87 / 285.83 ms |

The generated files preserved their expected stream and chapter counts. These
small fixtures show that the current 32 MiB stdout limit is not reached by
ordinary compact metadata. They do not represent a real media corpus and do
not establish a safe maximum for unusually large valid metadata. The default
32 MiB stdout cap and 64 KiB stderr tail therefore remain provisional until an
authorised representative corpus has been measured. The limits are controlled
by `SMOOTHCAST_PROBE_MAX_STDOUT` and `SMOOTHCAST_PROBE_MAX_STDERR`; successful
JSON is rejected at the stdout limit rather than truncated and accepted.

## Flood and cleanup check

Command: `python3 -m pytest -q tests/test_media_probe_runner_real.py`

Result: 6 passed in 3.6 s. This includes eight repeated synthetic stdout and
stderr flood runs at 256 KiB stdout and 16 KiB retained stderr limits. In a
separate local measurement, the runner process peak RSS grew by 2,560 KiB;
open file descriptors stayed 4 → 4 and active threads stayed 1 → 1. This is
the runner process's peak-RSS delta after a warm-up, not a peak for every child
process. The test also checks an owned descendant is killed while a bystander
process stays alive.

## Checks added on 2026-12-28

- The probe also has a memory limit (#10331).
- Each limit was removed on a scratch copy to see whether its test notices: output cap, cap off by
  one, stderr tail, deadline, cancel while running, cancel as the child exits, killing the whole
  process group, nesting limit and memory limit. The test for a cancel as the child exits did not
  notice, so an exact one was added; the others did.
- A probe stopped at a limit is not stored in the media index, and the next one runs again.

## Remaining evidence

Windows and macOS native evidence is unavailable in this Linux run. Cold-cache
latency, a representative authorised media corpus, and a child-process peak
RSS bound remain unverified. No cross-platform or release-qualification claim
follows from this report.
