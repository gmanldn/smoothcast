#!/usr/bin/env bash
# Run a command next to a real gmediarender, in a private network namespace (#9204).
#
#   scripts/ci/run_gmediarender.sh python3 -m pytest -q tests/test_dlna_real_renderer.py
#
# libupnp refuses the lo interface but accepts a loopback address on a dummy one,
# so both live there inside a new namespace. Nothing can reach the LAN, a real
# receiver or the internet, and the test-suite receiver fence stays on. Run unprivileged
# where user namespaces are allowed, otherwise with sudo (the renderer and the
# command drop back to the calling user). GMEDIARENDER overrides the binary.
set -euo pipefail

address=127.77.0.1
url="http://$address:49494/description.xml"
renderer="${GMEDIARENDER:-gmediarender}"

[ $# -gt 0 ] || { echo "usage: $0 COMMAND [ARG...]" >&2; exit 2; }
command -v "$renderer" >/dev/null || { echo "$0: $renderer is not installed" >&2; exit 1; }

if [ "${SC_GMR_NETNS:-}" != 1 ]; then
  if [ "$(id -u)" = 0 ]; then
    exec env SC_GMR_NETNS=1 unshare --net -- "$0" "$@"
  fi
  exec env SC_GMR_NETNS=1 SUDO_UID= unshare --user --map-current-user --keep-caps --net -- "$0" "$@"
fi

# A new namespace has no global address. Never set up or advertise on the host.
[ -z "$(ip -o addr show scope global)$(ip route show default)" ] || { echo "$0: not in a private namespace" >&2; exit 1; }
ip link set lo up
ip link add scdlna type dummy
ip addr add "$address/32" dev scdlna
ip link set scdlna up multicast on
ip route add 239.0.0.0/8 dev scdlna

drop=()
if [ -n "${SUDO_UID:-}" ]; then
  drop=(setpriv --reuid "$SUDO_UID" --regid "$SUDO_GID" --clear-groups)
fi
work="$(mktemp -d)"
chmod 755 "$work"
[ ${#drop[@]} -eq 0 ] || chown "$SUDO_UID:$SUDO_GID" "$work"
export XDG_CACHE_HOME="$work/cache"
# Under sudo, HOME is root's and unwritable after the drop. Otherwise keep it:
# the command may need the user's site-packages.
[ ${#drop[@]} -eq 0 ] || export HOME="$work"
unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY all_proxy ALL_PROXY

pid=
cleanup() {
  [ -z "$pid" ] || kill "$pid" 2>/dev/null || true
  [ -z "$pid" ] || wait "$pid" 2>/dev/null || true
  rm -rf "$work"
}
trap cleanup EXIT

# sync=true makes the null sinks consume at playback speed, so positions are real.
"${drop[@]}" "$renderer" -I scdlna -p 49494 -f SmoothCastCI \
  -u 5c0ffee0-9204-4000-8000-000000000001 \
  --gstout-audiopipe 'fakesink sync=true' --gstout-videopipe 'fakesink sync=true' \
  >"$work/renderer.log" 2>&1 &
pid=$!

ready=
for _ in $(seq 60); do
  if curl --noproxy '*' -fsS -m 1 -o /dev/null "$url" 2>/dev/null; then ready=1; break; fi
  kill -0 "$pid" 2>/dev/null || break
  sleep 0.5
done
if [ -z "$ready" ]; then
  echo "$0: gmediarender did not answer at $url" >&2
  cat "$work/renderer.log" >&2
  exit 1
fi

status=0
SMOOTHCAST_GMEDIARENDER_URL="$url" "${drop[@]}" "$@" || status=$?
[ "$status" -eq 0 ] || cat "$work/renderer.log" >&2
exit "$status"
