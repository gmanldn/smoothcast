# SmoothCast in a container

For a house computer or NAS that should run the SmoothCast room with no desktop. You open the room
in a browser, and, if you switch it on, the Jellyfin app on a TV can play the same films. The image
holds the windowless service and FFmpeg, nothing else. **No image is published**: your own machine
builds it once from this repository.

| System | What to use | How far it was checked |
| --- | --- | --- |
| Any Linux computer with Docker | [compose.yaml](../packaging/container/compose.yaml) | Run in Docker on Linux with new containers and empty volumes, three times in a row |
| [TrueNAS](#truenas) | [nas/truenas.yaml](../packaging/container/nas/truenas.yaml) | The file was run in plain Docker. The steps come from TrueNAS's documentation; not tried on a TrueNAS |
| [Unraid](#unraid) | [nas/unraid.yaml](../packaging/container/nas/unraid.yaml) | The file was run in plain Docker. The steps come from the plugin's guide; not tried on an Unraid |
| [CasaOS](#casaos) | [nas/casaos.yaml](../packaging/container/nas/casaos.yaml) | The file was run in plain Docker. The `x-casaos` part comes from its documentation; not tried on a CasaOS |
| [Synology](#synology) | [nas/synology.yaml](../packaging/container/nas/synology.yaml) | The file was run in plain Docker. Synology's own help page could not be read; not tried on a Synology |

In these runs the room listened only on the computer itself, and a script stood in for the TV: it sent what the
Jellyfin app for Android TV was recorded sending. Not checked: a real TV, speaker or Jellyfin app reached from a
container, Podman, and a real ARM machine (the ARM image answered only under emulation).

## Start it

On any Linux computer with Docker, paste this into a terminal. Change the folder and the PIN:

```sh
mkdir smoothcast && curl -fsSL https://github.com/gmanldn/smoothcast/archive/refs/heads/develop.tar.gz | tar xz --strip-components=1 -C smoothcast
export SMOOTHCAST_MEDIA=/path/to/your/films SMOOTHCAST_PIN=482915 SMOOTHCAST_TV_APPS=1
docker compose -f smoothcast/packaging/container/compose.yaml up -d
docker logs smoothcast-smoothcast-1
```

The log prints the address of the room, for example `http://192.168.1.20:8666/`. Open it on any phone or
computer in the house. Leave out `SMOOTHCAST_TV_APPS=1` if you do not want the Jellyfin app on
your TVs to connect.

Without Compose, from the `smoothcast` folder (with Podman, write `podman` for `docker`):

```sh
docker build -f packaging/container/Containerfile -t smoothcast:local .
docker run -d --name smoothcast --network host --restart unless-stopped --stop-timeout 30 \
  -v smoothcast-config:/config \
  -v smoothcast-cache:/cache \
  -v /path/to/your/films:/media:ro \
  -e SMOOTHCAST_PIN=482915 -e SMOOTHCAST_TV_APPS=1 \
  smoothcast:local
docker logs smoothcast
```

The image is about 250 MB compressed. On a four-core machine with a fast connection the first start took
about 65 seconds, nearly all of it building and with the Python base image already downloaded; after that the page
answers in about 1 second. A NAS will take longer to build.

## Play on a TV with the Jellyfin app

This is off until you set `SMOOTHCAST_TV_APPS=1` and start the container again.

1. Read the log. It says which address to type, for example `http://192.168.1.20:8096`.
2. Open the Jellyfin app on the TV and enter that address as the server. Some apps also find it by themselves.
3. Sign in with any name. The password is the room PIN. Each name keeps its own place in every film.

Apps stay signed in after a restart or an update, even when the PIN changes.

**If a real Jellyfin runs on the same computer** it already uses port 8096. The log then says
`TV apps: NOT STARTED`, and the room works without them. Set `SMOOTHCAST_TV_APPS_PORT=8097`, start again, and type
the address with 8097. Do this even if SmoothCast happened to start first: otherwise Jellyfin cannot start.

## TrueNAS

1. Open `truenas.yaml`, copy all of it, and change `/mnt/tank/media` to your films and the settings you want.
2. In TrueNAS choose Apps, Discover, the menu with three dots, then Install via YAML.
3. Enter the name `smoothcast`, paste the file under Custom Config, and press Save. It builds first.
4. Open the log of the app for the address and the PIN.

The app runs as user 568 (`apps`), who must be allowed to read your films. To update, stop the app, remove
the image `smoothcast:local`, and start the app; it builds the newest version. This last step follows from how
TrueNAS starts apps and was not tried.

## Unraid

Unraid has no Compose of its own, so install the plugin Compose Manager Plus first.

1. Choose Docker, Compose, Add Stack, and name it `smoothcast`.
2. Paste `unraid.yaml` into the editor. Change `/mnt/user/media` and the settings you want, and save.
3. Press Compose Up. It builds first. Then open the log for the address and the PIN.

To update, switch on "Build on update" for the stack and press Update Stack.

## CasaOS

CasaOS starts images but does not build them, so build the image once in a terminal:

```sh
mkdir smoothcast && curl -fsSL https://github.com/gmanldn/smoothcast/archive/refs/heads/develop.tar.gz | tar xz --strip-components=1 -C smoothcast
sudo docker build -f smoothcast/packaging/container/Containerfile -t smoothcast:local smoothcast
```

Then import `casaos.yaml` as a custom app, after changing `/DATA/Media` and the settings you want. CasaOS may report
that it cannot download the image; by its source code it carries on with the one you built. To update, run
both commands again in an empty place and restart the app.

## Synology

1. Download the [source as a ZIP file](https://github.com/gmanldn/smoothcast/archive/refs/heads/develop.zip), and in File
   Station extract it into the `docker` shared folder. Rename the new folder to `smoothcast`.
2. Copy `synology.yaml` from `packaging/container/nas` into that folder and rename it to `docker-compose.yml`. Change
   `/volume1/video` and the settings you want.
3. In Container Manager choose Project, Create, and pick that folder as the path. It builds first.
4. Open the log of the container for the address and the PIN.

The file runs as user `1026:100`, usually the first account. If the log says that this user may not read your
films, put in the numbers that the command `id` shows for your own account.

## What you must give it

| | Why |
| --- | --- |
| Host networking | TVs and speakers are found by messages to the whole home network, and they must reach this computer. A container with a network of its own cannot do that, and its room page refuses visitors. The log says so. Only the Jellyfin app works then, with port 8096 published and this computer's address typed in by hand. |
| `/config` volume | Settings, room state, who watched what. Keep it, or every start is a first run. |
| `/cache` volume | The library index and working files. Losing it is safe; the library is scanned again. |
| `/media` mount | Your films and music. Read-only is enough. On first run it is shared as the library folder "Media"; change folders later in Settings, Folders. |

The library looks for new films every 15 minutes, and at each start. If the film folder is missing or empty,
the room still starts and the log says so.

## Settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `SMOOTHCAST_PIN` | a new six-digit PIN each start, printed in the log | The room PIN, exactly six digits. Set it to keep one PIN. |
| `SMOOTHCAST_TV_APPS` | empty: off, unless switched on in the room's Settings | `1` answers the Jellyfin apps on your TVs, `0` never does. |
| `SMOOTHCAST_TV_APPS_PORT` | `8096` | Port for those apps, 1024 to 65535. |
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
- Updates: fetch the source again into an empty folder, run `docker compose ... up -d --build`, and the volumes keep your
  settings. The page's own updater says so and does nothing else.
- Stopping can wait several seconds for a search for TVs to end. Docker's usual limit is 10 seconds,
  hence `--stop-timeout 30`.
- The health check asks the room for its page every 30 seconds.

## How it is checked

`python3 scripts/ci/container_check.py` builds the image and uses it on a private Docker network with no way
out: sign-in, library, health check, update, another user, an empty film folder, a taken port, and a
client that sends what the Jellyfin app for Android TV was recorded sending: sign in, list, play, jump,
subtitle, a converted film, and going on after an update. The hosted "Container image" job runs it
whenever these files change.
