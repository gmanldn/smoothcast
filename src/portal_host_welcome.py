"""First-run join screen for the person on the SmoothCast computer itself (#2007, #211). GTK-free.

With the browser as the only desktop UI, the owner who launches SmoothCast used to
land on the guest "Join the house" form and had to invent a display name. The
portal already treats a browser connecting from the server's own bound address as
the host (``PortalServer.is_host_client``, used by ``login``). This module only
changes the *copy* for that same client: "Open SmoothCast on this computer", the
account's first name prefilled (editable; blank when the account has none) and an "Open SmoothCast" button.

Security: nothing here decides or grants anything. ``login`` is unchanged: it
re-checks the PIN (when required) and the client address itself. The page variant
is chosen from the same ``is_host_client`` check, so it is only ever served to a
client whose address equals the server's bound address, which in practice is this
computer. Every other client gets the same bytes as before, apart from the JS flag
being "0". The suggested name comes from this computer's own account and is shown
only to that client; pages are sent with ``Cache-Control: no-store``.
"""
from __future__ import annotations

import getpass
import html
import os

EYEBROW = "Welcome to the shared room"
HOST_EYEBROW = "On this computer"
TITLE = '<h2 id="joinTitle">Join the house</h2>'
HOST_TITLE = "Open SmoothCast on this computer"
INTRO = ("<p>Use your phone or computer as a remote, add your own music or films, and help "
         "choose what's next. No app, account or cloud connection needed.</p>")
HOST_INTRO = ("<p>SmoothCast runs on this computer. Pick the name people in your room will see, "
              "then open the room. Phones and laptops on the same Wi-Fi can join you.</p>")
NAME_INPUT = '<input id="name" name="name" maxlength="40"'
MAX_NAME = 40


def suggested_name(*, user: str | None = None, gecos: str | None = None) -> str:
    """The account holder's first name only, or "" when the account has no real name.

    Whatever is typed here is shown to everyone in the room, so a prefilled surname or
    login name would leak more than the owner chose to share (privacy rule, #3421).
    """
    if user is None:
        try:
            user = getpass.getuser()
        except Exception:  # noqa: BLE001 - no account name available (service, container)
            user = ""
    # POSIX-only pwd, reviewed in tests/test_windows_portability_lint.py BASELINE (#3578).
    if gecos is None and user and os.name == "posix":
        try:
            import pwd

            gecos = pwd.getpwnam(user).pw_gecos
        except (ImportError, KeyError):
            gecos = ""
    words = (gecos or "").split(",", 1)[0].split()
    return words[0][:MAX_NAME] if words else ""


def apply(markup: str, *, host_client: bool, name: str | None = None) -> str:
    """Set the page's host flag; for the host client also swap the join copy."""
    markup = markup.replace("__HOST_CLIENT__", "1" if host_client else "0")
    if not host_client:
        return markup
    name = suggested_name() if name is None else name
    markup = (markup.replace(f'<p class="eyebrow">{EYEBROW}</p>', f'<p class="eyebrow">{HOST_EYEBROW}</p>', 1)
            .replace(TITLE, f'<h2 id="joinTitle">{HOST_TITLE}</h2>', 1)
            .replace(INTRO, HOST_INTRO, 1)
            )
    if not name:
        return markup  # no real name on the account: the owner types one, nothing is guessed
    return markup.replace(NAME_INPUT, f'{NAME_INPUT} value="{html.escape(name, quote=True)}"', 1)
