#!/bin/bash
# What the Windows package's link worker brings (#10727): the yt-dlp our Linux packages also require,
# exactly the solver scripts it accepts, and QuickJS. Run in MSYS2 UCRT64 before build_release.py.
set -euo pipefail
python="$1"
"$python" -m pip install --no-deps --upgrade 'yt-dlp>=2026.11.23'
solver="$("$python" -c 'from importlib.metadata import requires; print(next(line.split(";")[0].strip() for line in requires("yt-dlp") if line.startswith("yt-dlp-ejs")))' | tr -d '\r')"
"$python" -m pip install --no-deps "$solver"
"$python" scripts/ci/build_quickjs.py build/quickjs
