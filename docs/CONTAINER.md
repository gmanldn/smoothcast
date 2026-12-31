# SmoothCast in a container

For a house computer or NAS that should run the SmoothCast room with no desktop. The image
holds the windowless service, FFmpeg and nothing else. It is built locally from this
repository; no image is published.

**Status.** `scripts/ci/container_check.py` builds the image and checks it on Docker: the room
answers, a guest signs in, the library is indexed, the health check passes, settings and library
survive an update, it runs without root and cannot change your films. The hosted "Container image"
job also builds it whenever these files change. Not verified: a real TV or speaker reached from a
container, Podman, a real NAS, and a real ARM machine: the ARM image was built and answered only under
emulation.

## Start it

From the repository root (with Podman, write `podman` for `docker`):

```sh
docker build -f packaging/container/Containerfile -t smoothcast .
docker run -d --name smoothcast --network host --restart unless-stopped --stop-timeout 30 \
  -v smoothcast-config:/config \
  -v smoothcast-cache:/cache \
  -v /path/to/your/media:/media:ro \
  -e SMOOTHCAST_PIN=482915 \
  smoothcast
docker logs smoothcast        # prints the room address, and the PIN if you did not choose one
```

Or `docker compose -f packaging/container/compose.yaml up -d`, with `SMOOTHCAST_MEDIA` and
`SMOOTHCAST_PIN` set in your shell.

Open the printed address, for example `http://192.168.1.20:8666/`, from any phone or
computer on the same network. The image is about 250 MB compressed; building it took 72 seconds from nothing on
a four-core machine with a fast connection; the page answered 1 second after the start.

## What you must give it

| | Why |
| --- | --- |
| `--network host` | Chromecast and DLNA devices are found by multicast on your home network. A bridged container cannot see them, and the TV could not reach the stream. |
| `/config` volume | Settings and room state. Keep it, or every start is a first run. |
| `/cache` volume | The library index and working files. Losing it is safe; the library is scanned again. |
| `/media` mount | Your films and music. Read-only is enough. On first run it is shared as the library folder "Media"; change folders later in Settings, Folders. |

## Settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `SMOOTHCAST_PIN` | a new six-digit PIN each start, printed in the log | The room PIN, exactly six digits. Set it to keep one PIN. |
| `SMOOTHCAST_PORTAL_PORT` | `8666` | Port for the room, 1024 to 65535. |
| `SMOOTHCAST_PORTAL_BIND` | this machine's LAN address | Address to listen on. Only a home-network (private) or loopback IPv4 address is accepted. |
| `SMOOTHCAST_PORTAL_PIN_REQUIRED` | `1` | `0` runs the room with no PIN. Anyone on the network can then join. |

The service refuses to listen on a public address and refuses to run as root. The image runs
as uid 1000. If your films belong to another user, as on most NAS systems, run it as that user
with `--user uid:gid` (`user: "uid:gid"` in Compose). Named volumes, as above, work for any user;
a folder of your own mounted at `/config` or `/cache` must be writable by that user. The log says
in one line when a folder cannot be read or written.

## Limits

- Linux hosts only: host networking is not available to containers on macOS or Windows.
- Hardware video encoding is not set up. Pass your render device through yourself
  (`--device /dev/dri`) if you need it; this is untested.
- Pasted video links need the link sandbox (bubblewrap), which is not in the image, so link
  downloads are unavailable.
- Updates: build the image again from a newer checkout and recreate the container; the volumes keep
  your settings. The page's own updater says so and does nothing else.
- Stopping can wait several seconds for a search for TVs to end. Docker's usual limit is 10 seconds,
  hence `--stop-timeout 30`.
- The health check asks the room for its page every 30 seconds.
