# SmoothCast in a container

For a house computer or NAS that should run the SmoothCast room with no desktop. The image
holds the windowless service, FFmpeg and nothing else. It is built locally from this
repository; no image is published.

**Status.** The definition and its entry point are tested, and the entry point has been run
against the real service outside a container. Building and running the image itself has not
been verified on any machine yet. Treat it as unverified until you have run it.

## Start it

From the repository root, with Podman or Docker:

```sh
podman build -f packaging/container/Containerfile -t smoothcast .
podman run -d --name smoothcast --network host \
  -v smoothcast-config:/config \
  -v /path/to/your/media:/media:ro \
  -e SMOOTHCAST_PIN=482915 \
  smoothcast
podman logs smoothcast        # prints the room address, and the PIN if you did not choose one
```

Or `podman compose -f packaging/container/compose.yaml up -d`, with `SMOOTHCAST_MEDIA` and
`SMOOTHCAST_PIN` set in your shell.

Open the printed address, for example `http://192.168.1.20:8666/`, from any phone or
computer on the same network.

## What you must give it

| | Why |
| --- | --- |
| `--network host` | Chromecast and DLNA devices are found by multicast on your home network. A bridged container cannot see them, and the TV could not reach the stream. |
| `/config` volume | Settings, the library index and room state. Keep it, or every start is a first run. |
| `/media` mount | Your films and music. Read-only is enough. On first run it is shared as the library folder "Media"; change folders later in Settings, Folders. |

## Settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `SMOOTHCAST_PIN` | a new six-digit PIN each start, printed in the log | The room PIN, exactly six digits. Set it to keep one PIN. |
| `SMOOTHCAST_PORTAL_PORT` | `8666` | Port for the room, 1024 to 65535. |
| `SMOOTHCAST_PORTAL_BIND` | this machine's LAN address | Address to listen on. Only a home-network (private) or loopback IPv4 address is accepted. |
| `SMOOTHCAST_PORTAL_PIN_REQUIRED` | `1` | `0` runs the room with no PIN. Anyone on the network can then join. |

The service refuses to listen on a public address and refuses to run as root. The image runs
as user `smoothcast` (uid 1000); a bind-mounted `/config` must be writable by that uid.

## Limits

- Linux hosts only: host networking is not available to containers on macOS or Windows.
- Hardware video encoding is not set up. Pass your render device through yourself
  (`--device /dev/dri`) if you need it; this is untested.
- Pasted video links need the link sandbox (bubblewrap), which is not in the image, so link
  downloads are unavailable.
- Updates: rebuild the image from a newer checkout. The in-app updater has not been tried in a container.
- The health check asks the room for its page every 30 seconds.
