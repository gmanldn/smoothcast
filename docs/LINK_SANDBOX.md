# Qualifying the link-acquisition sandbox (#588)

SmoothCast never trusts an arbitrary launcher's security policy. Point
`SMOOTHCAST_LINK_SANDBOX` at your absolute-path launcher
(`launcher EXECUTABLE ARGV...`), then attack-test it:

```sh
smoothcast --link-check --tools-only --qualify
```

The qualifier runs a tiny probe through the launcher and collects evidence
**host-side**: whether it reached a loopback (IPv4) service, an IPv6 loopback
service, a service on this computer's private LAN address, the cloud metadata
address (`169.254.169.254`, link-local), a canary file in your home directory,
and whether a detached child process outlived the launcher (matched by tag, so PID
namespaces cannot hide or fake it). Nothing external is contacted. Results:

| check | passes when |
| --- | --- |
| `probe_ran` | the launcher really executed the probe |
| `loopback_denied` | zero connections reached the IPv4 loopback listener |
| `ipv6_denied` | zero connections reached the IPv6 `::1` listener (passes when the host has no IPv6 loopback) |
| `private_lan_denied` | zero connections reached the LAN-address listener (`skipped` with no private address) |
| `metadata_denied` | the probe could not reach the cloud metadata address `169.254.169.254` |
| `home_denied` | the canary in `$HOME` was not readable |
| `process_tree_terminated` | no probe descendant survived |

The saved verdict (`~/.config/cast-control/link-qualification.json`) is bound
to the launcher's path, size, modification time and SHA-256 digest, plus the
same identity details for each installed engine that successfully ran through
it. Replacing or editing a launcher or a required engine invalidates that
provider's qualification, even if size and mtime are preserved. A failed or
refused engine is not recorded as working, so it cannot be advertised as
available.
On a system without a host process inventory, process-tree termination is
skipped rather than claimed verified. `--qualify` exits non-zero unless every check passes.

When a launcher is configured, `--link-check` also runs each installed worker
(`yt-dlp --version`, `aria2c --version`, `ffprobe -version` and `curl --version`)
**through** it and reports `engines_via_launcher`. This catches a launcher that
passes an isolation-only probe but blocks or refuses a required tool — for
example the reference launcher below refuses `aria2c`, so magnets cannot be
acquired through it. The check runs only version commands; it does not download
media or contact a source.

Qualification is mandatory for every launcher. Configuring an executable alone
never enables a provider: its current file identity and the current identities
of that provider's required worker tools must have a passing saved verdict.
`SMOOTHCAST_LINK_REQUIRE_QUALIFIED` is obsolete and has no effect.

## One-step setup (Linux)

```sh
smoothcast --link-check --setup
```

Writes the wrapper below to `~/.config/cast-control/link-sandbox`, which
SmoothCast finds without `SMOOTHCAST_LINK_SANDBOX`, then runs `--qualify`.
It never enables a provider: the owner still switches YouTube/BitTorrent on in
Preferences, and nothing needs installing by guests. Without bubblewrap, or on
another platform, it prints the exact repair step and exits non-zero.

## Reference launcher: public-only egress (Linux, YouTube)

`scripts/link_sandbox_bwrap.py` is a ready launcher built on bubblewrap
(`bwrap`) and `src/link_egress.py`:

```sh
export SMOOTHCAST_LINK_SANDBOX="$PWD/scripts/link_sandbox_wrapper"   # a one-line sh wrapper:
#   #!/bin/sh
#   exec python3 /path/to/scripts/link_sandbox_bwrap.py "$@"
smoothcast --link-check --tools-only --qualify
```

(`SMOOTHCAST_LINK_SANDBOX` must be an executable absolute path, hence the
wrapper.) The tool runs with an empty home and `/tmp`, write access only to
its staging directory, a private PID/IPC namespace that dies with the launcher,
and file-size and CPU limits. It has **no network at all** except HTTP(S)
through a filtering proxy on a private UNIX socket:

- only **public unicast** destinations: loopback, private, link-local (the
  169.254.169.254 metadata address), CGNAT, ULA, multicast, reserved,
  IPv4-mapped IPv6, NAT64, 6to4 and Teredo are refused, for IPv4 and IPv6;
- the proxy resolves names itself and requires **every** answer to be public
  (a mixed answer is a DNS-rebinding attempt), then connects to the checked
  IP, so a second lookup cannot swap the address;
- every connection is re-checked, so a redirect to an internal host fails;
- `CONNECT` to ports 80 and 443 only; at most 16 tunnels; per-tunnel byte,
  idle and total-time limits;
- no inbound port is opened and no router mapping is needed.

BitTorrent peers cannot be proxied, so this launcher refuses `aria2c`;
torrents need a different, torrent-capable launcher. Verified here: the
launcher passes `--qualify`, the tool cannot reach loopback, the LAN or the
internet directly, the proxy answers 403 for loopback, metadata, private and
IPv6 literals and for port 22, and a public site was reachable through it
(one manual `HEAD https://example.com`). Real YouTube downloads were not run.

## Opt-in peer acquisition (Linux)

The alternative bundled launcher uses a rootless user/network namespace,
slirp4netns and a deny-by-default nftables policy installed **inside that
namespace**, before starting a capability-free bubblewrap worker. Public
IPv4 TCP/UDP peer traffic is permitted for aria2c; private, loopback,
link-local, reserved and directly connected host networks are denied. IPv6
is denied. The virtual DNS resolver is the only private-address exception,
limited to DNS ports. No host firewall change, inbound port mapping or root
worker is required. This mode is an explicit owner choice, not a guest action.

On Debian (not Ubuntu, see below), install the native prerequisites, then run
setup as the **unprivileged SmoothCast service owner** (not sudo):

```sh
sudo apt install aria2 bubblewrap slirp4netns nftables iproute2 ffmpeg curl
smoothcast --link-check --setup-peer
```

The host can press **Set up BitTorrent worker (Linux)** in Settings →
Maintenance instead of running the second command; that also reconnects the
running room, so a restart is needed only when its message says so. After the
command, check that the isolation and engine qualification pass, restart the room
and check its magnet capability. The owner permission remains unchanged.
Startup preserves the selected mode and invalidates stale dependency
identities. To restore the HTTP-only launcher, run
`smoothcast --link-check --setup-http` and restart the room.

Peer qualification additionally checks host-observed UDP denial, dropped
capabilities (including raw socket creation), and a distinct network namespace.
A missing dependency, unsupported user namespace, unavailable TUN device,
failed nftables installation or failed isolation check is not a success.
Passing qualification is **not** proof of a working torrent download:
run the authorised seeded fixture below for that evidence. Native results
must be recorded on the actual service host; the offline policy tests are
not substitutes.

## Installed Debian and Ubuntu packages

A `.deb` carries both launchers and the two modules they import in
`/usr/lib/smoothcast/_internal/sandbox`, owned by root. The packaged program is
not a Python interpreter, so they run on `/usr/bin/python3` (3.10 or newer,
root-owned), never on a Python found through `PATH`, and ignore `PYTHON*`
settings and the user's site folder. The launcher policy and the isolation test
are the same as for a source install. A new package, or a change to any of these
files or to the system Python, needs a new qualification.

The package carries `yt-dlp` as a program of its own, `/usr/lib/smoothcast/yt-dlp`, with the
matching `yt-dlp-ejs` scripts. The packaged app uses only that copy, never one from `PATH`. It
is separate because the qualification refuses a program over 16 MiB. YouTube's own script also
needs a JavaScript runtime: the app names the system's `/usr/bin/qjs` (QuickJS) to `yt-dlp`, which
starts it inside the same sandbox. Ubuntu 24.04's QuickJS is too old for that. Without one,
YouTube offers fewer formats. YouTube search and links need no setup: the app installs and
tests its launcher when the room starts. `scripts/ci/packaged_youtube.py` checks that with a
freshly installed package and a local stand-in for YouTube.

The tools are `Recommends`: `sudo apt install ./<file>.deb` installs them, and
casting still installs with `--no-install-recommends`. For magnet downloads the host still presses **Set up BitTorrent worker (Linux)** in Settings →
Maintenance (Debian only for now).

## Ubuntu: no magnet downloads yet

This applies to a source install and to the packages alike. Ubuntu sets
`kernel.apparmor_restrict_unprivileged_userns=1`. In hosted runs of the installed packages, Debian 13 qualified both launchers. Ubuntu 26.04
qualified only the HTTPS one (magnet search), and Ubuntu 24.04 neither.

With that setting on, the app tries one harmless `bwrap` and one harmless
`unshare` namespace. Where the system denies them, setup stops before it writes
anything, names Ubuntu's limit, and keeps a working search launcher. Passing
that test only allows setup to go on: the isolation test still decides.
Do not turn the setting off to get round it.

The installer check (`scripts/ci/deb_link_worker.py`) requires full qualification
on Debian 13. On Ubuntu it requires exactly this refusal, the app's explanation
and a cast that still works; any other failure, or a success, fails it.

Windows and macOS have no bundled launcher, so magnet search and downloads are
not available there yet.

## Not covered (still the launcher's and your responsibility)
the probe tests IPv4/IPv6 loopback, one private-LAN listener, the cloud metadata
address and a home canary, but not arbitrary private/link-local IPv6 ranges,
rebinding or redirects (`tests/test_link_egress.py` does, for the reference
proxy), nor disk quotas. A launcher that denies *all* network passes the probe
but cannot download.

## Owner-opt-in live fixture regression

Routine tests never contact a media provider. To exercise real yt-dlp and/or
aria2c against a tiny, legally authorised fixture, first install and qualify
the exact owner sandbox and engines with `smoothcast --link-check --qualify`.
Then set `SMOOTHCAST_LINK_LIVE_FIXTURES=1`, plus one or both pairs:

- `SMOOTHCAST_LINK_FIXTURE_YOUTUBE_URL` and
  `SMOOTHCAST_LINK_FIXTURE_YOUTUBE_SHA256`
- `SMOOTHCAST_LINK_FIXTURE_MAGNET_URL` and
  `SMOOTHCAST_LINK_FIXTURE_MAGNET_SHA256` plus
  `SMOOTHCAST_LINK_FIXTURE_MAGNET_QUERY` (the authorised fixture title)

Run `python3 -m pytest -q tests/test_link_acquisition_live.py`. Each expected
digest is the SHA-256 of the selected payload. The test uses the application's
qualified `CommandProvider`, its normal metadata and piece-integrity checks,
and a temporary staging directory. The magnet case first runs actual automatic
catalogue discovery and requires a fresh source event containing the expected
hash, then downloads that returned hash and verifies SHA-256. A pasted hash
alone is not discovery evidence. Use a small authorised fixture, with a known
title, publisher licence, expected infohash and payload digest. Missing URL or
digest settings skip that fixture; a configured magnet fixture without a query
fails. An explicitly configured fixture with missing worker capability fails with
actionable readiness details. This command can contact the supplied source and
download media, so use only a small fixture whose distribution is authorised.
Cancellation, malformed metadata/path, quotas, unavailable peers, worker
failure and cleanup stay covered by offline deterministic tests; this optional
download does not replace those regressions or platform qualification.
