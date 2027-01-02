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

## Memory limits on Windows and macOS, 2027-01-02

Measured on GitHub's hosted runners for #10331 (run 53306273660). Before this change only Linux
limited the whole process. On Windows and macOS a program that took memory in small pieces was
never stopped.

What limits a program that grows without end:

| System | Mechanism | Result |
| --- | --- | --- |
| Windows Server 2022, 2025 | Job object with a process limit | Memory is refused: at 247 to 253 MB of 256, and at 990 to 1,017 MB of 1,024. Memory taken before the limit counts. Works for a program that is in a job already. |
| macOS 15, 26 | `setrlimit` and `ulimit` for address space, data and resident memory | The system refuses to set them. |
| macOS 15, 26 | Limit set from outside (`memorystatus_control`) | Not permitted. |
| macOS 26 | `taskpolicy -m` | The system ends the program: at 504 to 508 MB of 512. |
| macOS 15 | `taskpolicy -m` | Not known to this version. |
| macOS 26 | SmoothCast looks at the memory and stops the program | Largest of 20 runs, SmoothCast idle: 344 MB of 256, and 1,216 MB of 1,024. With 4 threads that never rest: 1,824 and 1,840 MB. With 16: 2,352 MB and the test's own end at 3,000 MB. |

So macOS 15 has no hard limit. The program is stopped there, but later when SmoothCast is busy. The
looks have since been made cheaper, and macOS 26 uses `taskpolicy` as well. The macOS 15 figures of
that run are not usable: the compiler had removed the test program's allocations.

What `ffprobe` needs for generated films, with no limit:

| Film | Linux, FFmpeg 6.1 (resident) | macOS 15, FFmpeg 9.1 | Windows 2025, FFmpeg 9.1 |
| --- | ---: | ---: | ---: |
| MP4, 12 h, 60 fps, 8 sound tracks | 575 MB | 314 MB | 997 MB |
| The same in fragments | 2,179 MB | 1,565 MB | 2,463 MB |
| MKV, 12 h, every frame indexed | 56 MB | 10 MB | not measured |
| MP4, TrueHD sound only, 2 h | 478 MB | 504 MB | not measured |
| MP4, TrueHD sound only, 5 h | 916 MB | 1,043 MB | not measured |
| 4K and 8K HEVC, 10 bit | 61 MB | 4 MB | not measured |
| MKV, 4K HEVC, 49 tracks | 68 MB | 16 MB | not measured |

- A 1 GB limit refused the five-hour TrueHD film on macOS and left 3 % for the first film on Windows.
  The most a probe may use is therefore 1.5 GB on those two systems. It stays 1 GB on Linux.
- At most three probes run at once, two in the background and one for playback. Three files made to
  use all they can would take 4.5 GB instead of 3 GB. One fits a computer with 4 GB; three would
  make it slow until the 30 seconds of each probe are over. The ordinary films above take under 70 MB.
- The 12-hour fragmented film is refused on every system. Linux refuses it for its memory. On the
  other two the probe reached its 30 seconds first.

## Remaining evidence

Except for memory, Windows and macOS native evidence is unavailable in this Linux run. Cold-cache
latency, a representative authorised media corpus, and FFmpeg's own memory
remain unverified. No cross-platform or release-qualification claim
follows from this report.
