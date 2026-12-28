"""Optional donation link (Stripe-hosted Payment Link).

The app never handles payment data: it only opens a Stripe-hosted page in the
browser. The link is hidden unless it is a valid https Stripe URL.
"""
from __future__ import annotations

import os
from urllib.parse import urlsplit

import design_tokens
import smoothcast_assets
import ui_tokens

# Set to the Payment Link once created (https://buy.stripe.com/...).
DONATE_URL = ""
ENV_VAR = "SMOOTHCAST_DONATE_URL"
_ALLOWED_HOSTS = {"buy.stripe.com", "donate.stripe.com"}


def donation_url(value: str | None = None) -> str | None:
    """Return the configured donation URL, or None when unset or unsafe."""
    raw = (value if value is not None else os.environ.get(ENV_VAR) or DONATE_URL).strip()
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        return None
    if (parts.scheme != "https" or parts.hostname not in _ALLOWED_HOSTS
            or parts.username or parts.password or port not in (None, 443)):
        return None
    return raw


# The holding page runs no script and loads nothing from outside the app.
PAGE_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'"

_PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="dark light"><title>Donate · SmoothCast</title>
<style>/*TOKENS*/
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center;overflow:hidden;color:var(--text);font:16px system-ui,sans-serif;
  background:radial-gradient(ellipse at 20% 10%,color-mix(in srgb,var(--accent) 30%,transparent),transparent 60%),
  radial-gradient(ellipse at 85% 90%,color-mix(in srgb,var(--button-glow) 28%,transparent),transparent 60%),var(--bg)}
.mark svg{width:min(44vmin,320px);height:auto;filter:drop-shadow(0 0 28px color-mix(in srgb,var(--button-glow) 45%,transparent))}
.home-btn{position:fixed;top:var(--sc-space-lg);left:var(--sc-space-lg);display:inline-flex;align-items:center;min-height:44px;padding:0 var(--sc-space-lg);
  border:1px solid var(--entry-outline);border-radius:var(--sc-radius-button);text-decoration:none;font-weight:700;
  background:linear-gradient(135deg,var(--button-glass-from),var(--button-glass-to));color:var(--button-glass-text);
  box-shadow:0 0 10px color-mix(in srgb,var(--button-glow) 28%,transparent)}
.home-btn:focus-visible{outline:3px solid var(--button-focus);outline-offset:3px}
h1{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
@media(forced-colors:active){.home-btn{border:2px solid ButtonText}}
</style></head><body>
<a class="home-btn" href="/">Home</a><h1>Donate</h1><div class="mark">__BRAND__</div></body></html>"""


def holding_page() -> bytes:
    """The blank /donate page (issue 9314): no text, form, link out or script."""
    return (_PAGE.replace("/*TOKENS*/", design_tokens.css() + ui_tokens.web_css())
            .replace("__BRAND__", smoothcast_assets.brand_svg("scDonate"))).encode("utf-8")
