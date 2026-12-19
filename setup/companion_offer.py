"""Install-time question: set up the SmoothCast Companion browser extension? (#4241)

Asked once per install on Linux, macOS and Windows, in the same first-launch
slot as the other install choices. Stdlib only. The normal customer offer
points to the WebUI guide at /companion, which knows the approved store
listing's availability. Unpacking is an explicit engineering-only path.
Installs without a terminal get the same question
on the WebUI's first open (``sender_companion_files.OFFER_SCRIPT``).
"""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

CHOICE = ".smoothcast-companion-choice"  # mirrors sender_companion_files.CHOICE

WHY = (
    "SmoothCast Companion (optional browser extension)",
    "  Why: when you cast a browser tab, the TV receives only a picture of it, so SmoothCast",
    "       cannot see what is playing and shows 'Title unavailable' with no artwork or length.",
    "  What it does: on a tab you choose, it tells SmoothCast the title, length and position,",
    "       so the Live page shows the real title, artwork and timeline.",
    "  Privacy: reports go to the linked SmoothCast host. Never web addresses or history.",
    "       Room members can see shared details; online title lookup may send a parsed title",
    "       to catalogue providers. Optional audio estimates are numbers, not recordings.",
    "       You can stop sharing or remove the extension at any time.",
)

# Resolve modules in the installed tree in a fresh interpreter, as install_summary does.
_UNPACK = (
    "import sender_companion_files as c\n"
    "print(c.write(c.local_folder()))\n"
)


def unpack(root: Path) -> Path:
    done = subprocess.run([sys.executable, "-E", "-s", "-B", "-c", _UNPACK], cwd=root / "src",
                          stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          encoding="utf-8", timeout=30, check=True)
    folder = Path(done.stdout.strip().splitlines()[-1])
    if not (folder / "manifest.json").is_file():
        raise RuntimeError("the Companion folder was not written")
    return folder


def _record(root: Path, answer: str) -> None:
    try:
        with (root / CHOICE).open("x", encoding="utf-8") as handle:
            handle.write(answer + "\n")
    except OSError:
        pass  # asking again later is safe


def offer(root: Path, *, ask=None, interactive=None, prepare=None, developer=False) -> None:
    """Explain and ask once per install; an unclear answer or a failure asks again later."""
    if interactive is None:
        interactive = bool(sys.stdin and sys.stdin.isatty())
    choice = root / CHOICE
    if not interactive or (root / ".git").exists() or choice.exists() or choice.is_symlink():
        return
    say = lambda text: print(text, file=sys.stderr, flush=True)  # noqa: E731
    for line in WHY:
        say(line)
    try:
        answer = (input if ask is None else ask)("Set up the SmoothCast Companion now? [Y/n] ").strip().lower()
    except EOFError:
        return
    if answer in ("n", "no"):
        _record(root, "declined")
        say("SmoothCast: Companion skipped. The Live page offers it again whenever you cast a tab.")
        return
    if answer not in ("", "y", "yes"):
        return
    if not developer:
        _record(root, "accepted")
        say("SmoothCast: open /companion to check Chrome Web Store availability and setup.")
        say("If the listing is not available yet, you can cast and identify media manually.")
        return
    try:
        folder = (unpack if prepare is None else prepare)(root)
    except (OSError, ValueError, RuntimeError, IndexError, subprocess.SubprocessError) as exc:
        say(f"SmoothCast: Companion not prepared ({exc}). Open /companion in SmoothCast to add it later.")
        return
    _record(root, "accepted")
    say("SmoothCast: developer/test installation only (Chrome, Edge or Brave):")
    say("  1. Open chrome://extensions and switch on Developer mode (top right).")
    say("  2. Press Load unpacked and choose this folder:")
    say(f"       {folder}")
    say("  3. In SmoothCast, press the Companion toolbar button, then Use this SmoothCast.")
    say("The same steps are in SmoothCast: open it and add /companion to its address.")
