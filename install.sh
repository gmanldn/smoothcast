#!/usr/bin/env bash
# Public Ubuntu/Debian bootstrap. Run as the desktop user, not with sudo.
set -euo pipefail

if [[ "$(uname -s)" != Linux ]] || ! command -v apt-get >/dev/null 2>&1; then
    echo "SmoothCast: this bootstrap requires Ubuntu or Debian." >&2
    exit 1
fi
if [[ "$(id -u)" == 0 ]]; then
    echo "SmoothCast: run this installer as your normal desktop user, not root." >&2
    exit 1
fi

# Only the package manager may request administrator privileges.
if ! command -v git >/dev/null 2>&1 || ! command -v python3 >/dev/null 2>&1 ||
   ! python3 -c 'import sys; raise SystemExit(sys.version_info < (3, 10))'; then
    sudo apt-get update
    sudo apt-get install -y git python3
fi
python3 -c 'import sys; raise SystemExit(sys.version_info < (3, 10))' || {
    echo "SmoothCast: Python 3.10+ is required; upgrade your Ubuntu/Debian release." >&2
    exit 1
}

work="$(mktemp -d "${TMPDIR:-/tmp}/smoothcast-install.XXXXXXXX")"
trap 'rm -rf -- "$work"' EXIT
# Ignore caller Git configuration that could rewrite the official HTTPS URL.
(
    while IFS= read -r name; do
        unset "$name"
    done < <(compgen -e GIT_ || true)
    export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_TERMINAL_PROMPT=0
    git -c http.sslVerify=true clone --depth 1 --single-branch --branch develop \
        https://github.com/gmanldn/smoothcast.git "$work/source"
)

args=(--install --yes)
# An explicit affirmative answer is required; EOF, decline and unattended
# execution never change an existing update preference.
if [[ -t 0 ]]; then
    echo "SmoothCast can automatically download official develop updates and apply them when safe."
    echo "Updates use background network/CPU resources. You can disable them in Preferences > Updates."
    if read -r -p "Enable automatic updates? [y/N] " answer &&
       [[ "${answer,,}" == y || "${answer,,}" == yes ]]; then
        args+=(--auto-updates)
    fi
else
    echo "SmoothCast: no interactive update consent; change it in Preferences > Updates if desired."
fi

# The canonical installer acquires and verifies the latest official build,
# installs dependencies and opens the WebUI; the temporary clone is not used
# as the installed application or as an update source.
python3 "$work/source/sc.py" "${args[@]}"
