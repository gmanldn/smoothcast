# Evidence-led virtual hardware variations (#9599)

Reviewed 25 December 2026. Separate manufacturer specifications, protocol
requirements, third-party reports and synthetic combinations. None is an
observed SmoothCast physical-device pass. Keep real results in DEVICE_COMPATIBILITY.md.

| Evidence | Test hypothesis | Coverage in this slice |
| --- | --- | --- |
| [Google Cast supported media](https://developers.google.com/cast/docs/media) | Nest Hub H.264 720p60 vs Hub Max 720p30; VP9 level 4.0 and matching frame limits. VP9 profile 0 is a conservative fake assumption, not a published profile list. | Two decoder profiles, explicit boundary cases, existing native TLS matrix extended |
| [DLNA duration guideline](https://www.normsplash.com/Samples/IEC/195169535/IEC-62481-1-1-2017-en-2.pdf#page=11) | Duration may be unknown, represented by zero or NOT_IMPLEMENTED depending on implementation. | 16 seeded position/duration combinations; current client represents absent time as zero |
| [async-upnp-client change history](https://github.com/StevenLooman/async_upnp_client/blob/development/CHANGES.rst) | Malformed DIDL-Lite metadata and slow SOAP responses occur in interoperability work. | Malformed/missing metadata, dropped status and recovery; delay bounds remain separate |
| [Sonos AVTransport observations](https://sonos.svrooij.io/services/av-transport) | Group member may not support the same actions as coordinator; seek may return 701. | Existing SOAP fault capability; group topology follow-up |
| [Home Assistant #181324](https://github.com/home-assistant/core/issues/181324) | Reported transition failures involving Pioneer, KEF, Denon and Sony. | Follow-up: no preliminary STOP when NO_MEDIA_PRESENT; preserve playback ownership |
| [Home Assistant #172284](https://github.com/home-assistant/core/issues/172284) | Some Android TV Cast app versions report empty MEDIA_STATUS while media is playing. | Six native TLS scenarios: empty media status, active app remains, no destructive inference; qualification pending |
| [Home Assistant #159790](https://github.com/home-assistant/core/issues/159790) | Stereo-paired Cast speakers can report idle in a group. | Follow-up: group/individual ownership and conflicting status |
| [Home Assistant #19890](https://github.com/home-assistant/core/issues/19890) | Reported inaccurate HDMI active-input/CEC state. | Follow-up: absent/false input flag must not prove playback completion |
| [Home Assistant #160455](https://github.com/home-assistant/core/issues/160455) | High-frequency fractional position updates reported. | Follow-up: coalescing, bounded status delivery |
| [Sony UK model-specific media format guide](https://www.sony.co.uk/electronics/support/articles/00159410) | Older Bravia generations differ; some have no DLNA. | Follow-up: model-specific codec/container and renderer service support |
| [Sony Bravia #171394](https://github.com/home-assistant/core/issues/171394) | Reported missing wake/discovery event. | Follow-up: delayed/missing SSDP alive and recovery by polling |
| [Amazon Fire TV device specifications](https://developer.amazon.com/docs/device-specs/device-specifications-fire-tv-streaming-media-player) | Stick generations differ in codec, resolution and bit depth. | Follow-up: review existing Fire TV lab against exact generation; no assumption of native Cast/DLNA support |

## Reproducibility

Run the existing native Cast matrix, codec boundaries and seeded SOAP matrix:
`python3 -m pytest -q tests/test_fakecast_profiles.py tests/test_virtual_cast_matrix.py tests/test_virtual_receiver_variations.py`.
The SOAP matrix covers every 4x4 duration/position pair; seed selects metadata,
rendering service presence and playback state. Test IDs identify the seed.
Every observation is read-only, including recovery after a deliberately lost
SOAP reply. No multicast or real devices; loopback only. Synthetic combinations
are not claimed to occur on a specific model. Expand this register with
source, model/firmware where known, reproducible trace, expected safety invariant
and corresponding test, retaining failed seeds as permanent regressions.


## Status-sequence matrix (second slice)

`tests/test_virtual_receiver_status_sequences.py` exercises the production
ReceiverWatch at its normalized status boundary, without sockets or sleeps.
The 96 seeds cover every combination of three starting playback states,
four power/input histories and eight terminal outcomes. Each seed shuffles
five groups of incomplete telemetry, stale terminal messages, short outages,
and retired-feed callbacks, with verified observations between groups.
Expected outcomes are independently specified: no premature finish,
exactly one terminal event, generation fencing, no automatic reclaim of a
foreign session or switched input, and exact recovery evidence only when
confirmed. The matrix complements, not replaces, native TLS/SOAP tests.
It does not reproduce the raw Android TV empty MEDIA_STATUS wire message or
certify any particular firmware; those protocol-level tests remain follow-ups.


## Raw CASTV2 empty status (third slice)

`tests/test_virtual_cast_empty_status.py` covers three synthetic receiver
profiles in playing and paused states. The fake sends a real unsolicited
MEDIA_STATUS frame with an empty status array twice while leaving the active
app and playback unchanged. The production PyChromecast adapter must publish
unknown media, retain the receiver app identity, and not resurrect cached
media on a receiver-only refresh. A subsequent fresh media snapshot restores
the position. The production ReceiverWatch must not emit a terminal event,
and the wire command journal permits only read-only status/connection traffic.
These are six protocol regression scenarios, not six verified hardware runs.
Run with `python3 -m pytest -q tests/test_virtual_cast_empty_status.py`.
