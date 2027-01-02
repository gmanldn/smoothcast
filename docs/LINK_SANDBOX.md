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
wrapper.) The sandbox starts empty. Both launchers add the same system folders and the same few
entries of `/etc`, read-only (`SYSTEM_FOLDERS` and `ETC` in `scripts/link_sandbox_bwrap.py`). This one
then adds the tool, a file the tool is given by name, and the staging folder. Nothing else of this computer
exists inside. A Python outside the system folders works if it is outside your home folder: its own
`bin` and `lib` folders are added. One inside your home folder is refused, with that reason; use the
system's Python, or a virtual environment made with it. The tool runs with an empty home and `/tmp`, write access only to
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

## Peer acquisition (Linux)

The alternative bundled launcher uses a rootless user/network namespace,
slirp4netns and a deny-by-default nftables policy installed **inside that
namespace**, before starting a capability-free bubblewrap worker. Public
IPv4 TCP/UDP peer traffic is permitted for aria2c; private, loopback,
link-local, reserved and directly connected host networks are denied. IPv6
is denied. The virtual DNS resolver is the only private-address exception,
limited to DNS ports. No host firewall change, inbound port mapping or root
worker is required.

SmoothCast sets this up by itself (`src/link_auto.py`), on Debian and other systems that allow it; on Ubuntu
only the `.deb` can, see below. It runs beside the room, so it never delays the start, a cast or an update:

- A source install uses the system's `aria2c` and `bwrap`. Where one is missing it fetches SmoothCast's own
  copy once ([LINK_TOOLS.md](LINK_TOOLS.md)). `nft`, `ip` and `unshare` must come from the system: without
  one, downloads stay off and Settings names it.
- SmoothCast's own `slirp4netns` comes first. Where it cannot be fetched the system's is used, and SmoothCast
  asks again later. A worker that was set up with the system's moves to ours by itself, while nothing downloads.
- Then it runs the attack test below. Downloads turn on only when the test passes.
- It looks again every ten minutes and repairs what changed or went missing. After a failure it waits
  1 minute, 5 minutes, 30 minutes, 2 hours and then 6 hours, unless a program changes first.
- It does nothing while the host has magnet links switched off, with a launcher of your own in
  `SMOOTHCAST_LINK_SANDBOX`, or as root.

**Check again** in Settings → Maintenance, or `smoothcast --link-check --setup-peer` as the SmoothCast
owner, repeats the setup at once. `smoothcast --link-check --setup-http` goes back to the web-only
launcher. SmoothCast remembers that choice until one of the other two.

Our own copies lie in `link-tools` in the SmoothCast data folder, outside the update generations, and only the
current version and the one before it are kept. The launcher checks each SHA-256 at every start. The
worker gets `aria2c` as a read-only copy of the bytes that were checked: it sees neither the file nor its
folder, so it cannot change or replace it. `slirp4netns` and `bwrap` run outside the worker, as the
system's do.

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
starts it inside the same sandbox. Ubuntu 24.04's QuickJS is too old for that, so that package carries
`/usr/lib/smoothcast/qjs`, built from the source named in `packaging/quickjs.lock.json` (MIT).
Without one, YouTube offers fewer formats. YouTube search and links need no setup: the app installs and
tests its launcher when the room starts. `scripts/ci/packaged_youtube.py` checks that with a
freshly installed package and a local stand-in for YouTube.

The tools are `Recommends`: `sudo apt install ./<file>.deb` installs them, and
casting still installs with `--no-install-recommends`. For magnet downloads
the host still presses **Set up BitTorrent worker (Linux)** in Settings →
Maintenance.

## Ubuntu: magnets need the `.deb` package

Ubuntu sets `kernel.apparmor_restrict_unprivileged_userns=1`, which blocks the isolation the
launchers need. The Ubuntu packages carry a small helper that works with that setting on.

| | Magnet search | Magnet downloads | YouTube |
| --- | --- | --- | --- |
| 26.04, `.deb` | yes | yes | yes |
| 24.04, `.deb` | yes | yes | yes |
| 26.04, source install | yes | no | yes |
| 24.04, source install | no | no | no |

Hosted runs use Ubuntu's 7.0 kernel. The 6.8 kernel that
24.04 was released with is not tested.

Without the helper, the app tries one harmless `bwrap` and one harmless
`unshare` namespace. Where the system denies them, setup stops before it writes
anything, names Ubuntu's limit, and keeps a working search launcher. Passing
that test only allows setup to go on: the isolation test still decides.
Do not turn the setting off to get round it.

The installer check (`scripts/ci/deb_link_worker.py`) requires full qualification on
Debian 13 and on both Ubuntu versions. On Ubuntu the setting must still be on. The check
also needs a controlled swarm download into Up Next and a working cast, and it takes the helper's
rights away for a moment: the app must then give exactly this refusal. A refusal
alone never passes, here or in the release gate (`scripts/ci/ubuntu_link_evidence.py`).

Windows and macOS have a launcher for YouTube only, in the installed package. Magnet
search and downloads are not available there yet.

### macOS app (#10800)

`link-sandbox` (`scripts/link_sandbox_macos.py`) needs no administrator rights, no Python and no
setup. It uses macOS's own `sandbox-exec`, with everything refused that is not named:
- Each program runs alone and can start no other. It reads the system's libraries and this app,
  and writes only inside the staging folder, which it cannot remove or replace. It makes no hard links and changes no file's mode, flags or owner.
- yt-dlp reaches only a private UNIX socket to the same egress policy as on Linux. The supervisor
  answers there only to that one process. QuickJS, FFmpeg and FFprobe have no network at all.
- yt-dlp asks the supervisor for a helper. Only the calls in `HELPER_CALLS` are accepted, and a test
  runs the pinned yt-dlp's own steps against that list. After an update of yt-dlp, look there first.
- The supervisor ends everything when the job, the launcher or the app ends, and stops a program
  that uses more than 2 GB of memory.
- The attack test also runs FFprobe under a helper's rules against the same listeners. The saved result
  is for one macOS build (`kern.osversion`): after a system update the test runs again.

If `sandbox-exec` is missing or the attack test fails, YouTube stays off and the app says why.
`scripts/ci/packaged_youtube_macos.py` uses and attacks the packaged app on hosted Macs.

### Windows package (#10727)

`link-sandbox.exe` (`scripts/link_sandbox_windows.py`) needs no administrator rights, no Python and
no setup. Each run gets:
- an AppContainer of its own, without any network capability;
- a job that ends with the launcher, and that a child process cannot leave;
- a token in which the user's own identity counts for refusals only, so the user's files and
  settings are refused, and other programs as well;
- read access to this app's folder, and write access to the staging folder only. The folder that
  Windows makes for a container is closed;
- a named pipe as its only way out. The launcher answers it with the policy of
  `src/link_egress.py`, and only for processes of this job.

The setup gives the worker, and the user's present sign-in, permission to read one folder: the one
SmoothCast is installed in (`%LOCALAPPDATA%\Programs\smoothcast`). It holds only the installed program.
Settings, keys, logs, downloads and uploads are elsewhere. After a new sign-in the launcher renews the
permission and removes the earlier one. Other accounts of the computer get no access. When the last
run in a staging folder ends, the folder is the user's alone again, and the file that the app keeps has
only the permissions of that folder.

It runs only the package's own `yt-dlp.exe` and `ffprobe.exe`. FFmpeg and QuickJS run as children of
`yt-dlp`, so inside the same container. The app stops a job that fills the disk: on
every system it looks at the disk 20 times a second and stops at 1.5 GiB free. Each
program sees the system's own read-only folders and settings, like any program on Windows.

Hosted proof: `.github/workflows/packaged-youtube-windows.yml` runs `scripts/ci/windows_link_check.py`.
Magnets, and Windows installs from source, have no launcher.

## The Flatpak's own launcher

`/app/share/smoothcast/scripts/link-sandbox` (`scripts/link_sandbox_flatpak.py`) needs no extra
permission and no setup. Each run gets a second sandbox from Flatpak itself:
- no network, no session bus, and none of the files that the app sees;
- only the staging folder is writable. Landlock refuses everything else, also the sandbox's own
  home and `/tmp` in memory, so a tool cannot fill the memory there. On a system without Landlock
  the tool does not start;
- its only way out is the proxy of `src/link_egress.py`, over a descriptor it gets at the start;
- a watcher outside ends the sandbox's first process, and with it all others, as soon as the
  launcher ends in any way. The launcher checks first that it can see that process
  (`flatpak-spawn --expose-pids`), and refuses to start the tool when it cannot.

It runs only the Flatpak's own `yt-dlp` and `ffprobe`. Magnet search and downloads are not
available in the Flatpak. The app's temporary folder is `/var/tmp`, because Flatpak cannot share
the app's `/tmp` with a second sandbox.
Hosted proof: `.github/workflows/packaged-youtube-flatpak.yml` runs
`scripts/ci/packaged_youtube_flatpak.py`.

## Ubuntu launcher design and threat review (#10498)

Status: reviewed independently. On 1 January 2027 the owner accepted a setuid-root helper in the
Ubuntu packages, on condition that the review's blocking points were fixed: only the app's own
calls are accepted, and restart, cancel and failure of a real download are checked on the installed
package. Hosted proof: `.github/workflows/ubuntu-link-helper.yml` runs
`scripts/ci/link_namespace_check.py`, and `scripts/ci/deb_lifecycle.py` for the package steps.

### What blocks the launchers

With `kernel.apparmor_restrict_unprivileged_userns=1`, a user namespace made by an
ordinary unconfined program is moved into the `unprivileged_userns` profile, which
denies every capability. Two callers are exempt: one whose AppArmor profile has a
`userns` rule, and one that already holds `CAP_SYS_ADMIN` in its current namespace
(`aa_profile_ns_perm` in Ubuntu's 6.8.0-163 and 7.0.0-56 sources).

| | 24.04 | 26.04 |
| --- | --- | --- |
| Profile for `bwrap` | none loaded | `bwrap`, children stacked with `unpriv_bwrap` |
| `apparmor_restrict_unprivileged_unconfined` in the package | not set | 1 |
| HTTPS launcher | refused | works |
| Peer launcher | refused | refused |

**Entering through the system `bwrap` on 26.04 needs no new grant, but is not
enough.** `unpriv_bwrap` has `audit deny capability`, so `nft` cannot load the
filter as a `bwrap` child. The hosted check tries exactly this and records the answer.

### The helper

`/usr/lib/smoothcast/link-namespace`: a small C program (`packaging/ubuntu/link_namespace.c`),
`root:root`, mode 4755, in the Ubuntu packages only. It is setuid root and adds no AppArmor
policy. It is not static: the account lookup needs the system's name service, which it
loads only after giving up root.

1. Clears the environment before anything else, closes every descriptor above 2, and resets
   signals and the umask. Later it sets a few fixed values (`HOME` from the account database,
   read after step 4).
2. Accepts `http|peer TOOL ARGS...`, where `TOOL` is `/usr/bin/aria2c`, `/usr/bin/curl`,
   `/usr/bin/ffprobe` or `/usr/lib/smoothcast/yt-dlp`, or `http|peer isolation-test JSON`. The second form runs one packaged file,
   `link_isolation_test.py`, which treats the JSON as plain data.
3. Refuses a root caller, a caller outside the initial user namespace, an effective user other
   than root, and a start while 32 launchers run for that user. Refuses if one of these is not
   root-owned, is writable by others, or has such a parent folder: the launchers, their modules,
   the isolation test, `python3`, the tool, `bwrap`, `unshare`, `nft`, `ip` and `slirp4netns`.
   Python's standard library and shared libraries are not checked. They belong to the system.
   Nor are QuickJS and the library files `yt-dlp` loads from `/usr/lib/smoothcast/_internal`. Both
   start only inside the sandbox, with no capabilities, and neither runs before it. They read
   YouTube's pages and scripts, so the sandbox must hold whatever they do, whoever owns their
   files. The check protects what runs before the sandbox exists. The packages install both as
   root, and `_internal` is also checked as a parent of the launchers.
4. Creates one user namespace while still root, so **root owns it**. It maps only the
   caller's own user and group, then gives up root for good. All IDs become the caller's.
5. Moves to `/` and runs the packaged launcher for that mode, `/usr/bin/python3 -EsBS <fixed path>`,
   with the caller's folder passed by name. Only the confined tool runs in that folder. With `-S`
   Python runs no start-up file (`.pth`, `sitecustomize`, `usercustomize`), wherever it lies.
   That launcher and its isolation policy are the ones Debian uses.
6. The launcher reads how it was started. If it runs as user 0 and cannot tell, it refuses, with
   that reason. It then accepts only the calls the app makes (next section), and refuses anything else
   before a sandbox or a network starts.

Holding `CAP_SYS_ADMIN` only inside that namespace, the launcher is exempt and can
nest its own. The tool still runs in the inner `bwrap`, with no capabilities.

Launcher changes: accept user 0 only in a one-user map, and in the HTTPS
launcher add `--unshare-user --disable-userns --cap-drop ALL`, so the nested tool holds
no capability in the outer namespace. Both launchers refuse to start in the home folder, a folder
that contains it, a shared temporary folder or a system folder.

### Only the app's own calls

`APP_CALLS` in `scripts/link_sandbox_bwrap.py` lists every option the app sends to `aria2c`, `curl`
and `ffprobe`, with the form its value may have. Both launchers use it, only when the helper
started them. Everyone else may still run any tool.

- Names must match exactly, in the form the app writes: no shortened, joined or repeated option.
- Values are checked too. `aria2c` reads a line break in a value as the start of another option.
- Options the app always sends are required. `--no-conf=true` (`aria2c`) and `--disable`
  (`curl`) come first, so neither reads a settings file. That matters: the confined tool's home is
  `/tmp`, and a caller could start in `/tmp/.aria2`.
- One thing to read, of the app's kind: a v1 magnet or `.torrent` file, an `https` address, or a file.
- The version checks and the isolation test are whole fixed calls.
- `yt-dlp` can run other programs (`--exec`, `--downloader`, `--netrc-cmd`, `--js-runtimes`) and load
  settings, plugins and code. So `YTDLP_CALLS` holds its calls word for word, in order: a search, one
  video (also used for captions and length) and a download. Only the search text, the video's ID,
  the size limit and the speed limit vary, each with a fixed form. Every call starts with
  `--ignore-config --no-plugin-dirs --no-remote-components --no-js-runtimes`. Then only
  `/usr/bin/qjs` or the package's own `/usr/lib/smoothcast/qjs` may be named. The packaged program itself also reads no settings file and loads no
  plugin, whoever calls it.

`tests/test_link_app_calls.py` runs the app's real code and puts each call it makes through this
list, so a new option fails there until it is listed.

### What a hostile local user gains

Any local user can call the helper, but only with calls of the app's form. **The inner sandbox is
still the boundary.** The lists and the file check make the helper smaller to reason about, but the
tools read files and answers that others made, so the sandbox must hold for any code: no
capabilities, and no new namespace.

- Calling it runs a listed tool as themselves, in a stricter sandbox than they already have.
- Each call counts against root's limit on user namespaces, not the caller's. The limit of 32 per user
  eases that. It counts running launchers, not every process that may be left over. Each launcher
  holds a lock in `/run/smoothcast-link`, which only root can open. Without a lock, it refuses.
- The launcher keeps the caller's own extra groups; the kernel blocks changing them inside.
- Tracing it, or `no_new_privs`, makes the kernel ignore setuid, so it refuses to run.
- `LD_PRELOAD` and similar settings are ignored for a setuid program, and step 1 removes them.
- They cannot join or trace the namespace: that needs capabilities over it, and root owns it.
- **Cost: a memory or logic fault before step 4 finishes could give root.** This is a
  worse failure than a fault in an AppArmor-granted helper, and is what the owner must accept.
- The launcher's Python and `nft` run with namespace capabilities. The caller chooses the folder
  and, within the list above, the arguments. A fault there exposes kernel interfaces that Ubuntu
  meant to close, not root.

### Bubblewrap's own setuid mode

`bwrap` once offered the same design: installed setuid root, it made a root-owned namespace for an
ordinary caller. Upstream removed that mode in 0.12.0 (August 2026) and wrote that the risks "are
not worth keeping it". Three flaws applied only to that mode: CVE-2016-8659, CVE-2020-5291 and
CVE-2026-41163.

- CVE-2026-41163 was about tracing the unprivileged half of the set-up. Here root owns the
  namespace, which blocks that. The hosted check tries to join or trace every process, also during start-up.
- GHSA-pxhw-h44j-8pfx (before 0.12.0, `bwrap` follows links while it creates files) does not appear
  reachable: neither launcher creates anything below the caller's folder. This is from reading the code.
- Unlike that mode, this helper takes no mount or namespace options from the caller. It is still a
  setuid-root program, with the cost named above.

### Alternatives rejected

- **AppArmor profile granting `userns` to a helper** (the first proposal). The helper
  cannot hold the caller to a fixed launch. The kernel lets an unconfined parent trace
  a program as it enters a profile and change its registers, on both versions. On 24.04
  any unconfined program may also switch itself into a loaded profile. The grant would
  reach arbitrary local code, which the owner's limits forbid.
- **Profiles for `python3`, `unshare` or `bwrap`, or Ubuntu's optional
  `bwrap-userns-restrict` on 24.04:** they change policy for every program.
- **File capabilities:** the needed set (`sys_admin`, `setuid`, `setgid`) equals root,
  and the package would need an install script.
- **A root service:** larger, always reachable, and needs its own caller checks.
- **No packet filter:** the worker could reach the home network.
- **Turning the setting off:** not acceptable.

### Life cycle

- Install, upgrade, purge: one ordinary package file. No install script, no policy to load or remove.
- AppArmor absent or the setting at 0: the app keeps using the plain launchers.
- The helper's digest joins the launcher policy, so a new helper needs a new qualification.
- `dpkg-statoverride` can remove the setuid bit, and upgrades keep that choice. The app then
  reports Ubuntu's limit. `scripts/ci/deb_lifecycle.py` checks this, and `root:root 4755` after an
  upgrade, a failed upgrade and a repair.
- `/run/smoothcast-link` holds empty files and goes at the next restart.
- `yt-dlp` on the tool list (#10703) came after that review. It needs a review and the owner's
  approval of its own.
- A failed user change is refused. The group was the caller's all along, so that call cannot leave root's.
- A service with `NoNewPrivileges=true` cannot use the helper; the app then reports Ubuntu's limit.
- Source installs: unsupported on Ubuntu. They must not install a setuid file. The
  source daemon unit also sets `NoNewPrivileges=true`, which disables one.

### Proof required on every change

On hosted 24.04 and 26.04 with the setting at 1: both launchers qualified, the
local-file step, and a controlled swarm download through the queue. The same download is also
cancelled, cut off by a normal stop and by a killed app, and left by its only seeder: no process
or helper slot may stay, and Retry or a new request must finish it. Refusals to show:
unlisted mode and tool, every call that is not the app's (a hook, a settings file, a shortened
option, an option hidden in a value), Python start-up files, hostile environment, extra descriptors, replaced, linked or writable
files, unsuitable start folders, a traced start, `no_new_privs`, a root caller, a caller in another
namespace, too many runs, and a second process failing to join or trace the namespace, also
during start-up. Very low resource limits and a killed part must never leave a tool running unfiltered.

On every target, `scripts/ci/hostile_link_tools.py` exchanges the installed `yt-dlp` for a hostile
stand-in, which also gives the installed QuickJS a hostile script. Under both launchers neither
may read a file of the user's, in the home folder, a temporary folder or on another drive, write outside the staging folder, reach a private or loopback
address, directly or through the proxy, or go on after a cancel.

Checks that need code of their own in the sandbox use a test build of the helper with another
isolation test. It is made on the hosted machine and never packaged.

The controlled swarm (`scripts/ci/controlled_swarm.py`) makes its own film and torrent. Its seeder and
tracker run in a network namespace on the same machine, at an address the shipped filter already
allows. The tracker also names a peer at a private address, which must see no connection.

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
