"""SmoothCast Founders page: validated config and a static, offline renderer (#758).

No payment is ever required. The page makes no request until the visitor follows a
link; links are allowlisted HTTPS Stripe hosted links or the project's GitHub
Sponsors URL. Unconfigured controls are shown disabled, never as fake success.
"""
from __future__ import annotations

import html
import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

ONCE_PRESETS = (5, 10, 25, 50)
MONTHLY_PRESETS = (5, 10, 25)
STRIPE_HOST = "buy.stripe.com"
SPONSORS_HOST, SPONSORS_PREFIX = "github.com", "/sponsors/gmanldn"
TAGLINE = "Free by design. Open by principle. Powered by you."


def _parts(url):
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit((url or "").strip())
        port = parts.port
    except ValueError:
        return None
    if (parts.scheme != "https" or parts.username or parts.password
            or port not in (None, 443) or parts.fragment):
        return None
    return parts


def stripe_link(url):
    """Return the URL if it is a bare https buy.stripe.com link, else None."""
    parts = _parts(url)
    if parts is None or parts.hostname != STRIPE_HOST or parts.query or len(parts.path) < 2:
        return None
    return url.strip()


def sponsors_link(url):
    parts = _parts(url)
    if (parts is None or parts.hostname != SPONSORS_HOST or parts.query
            or parts.path.rstrip("/") != SPONSORS_PREFIX):
        return None
    return url.strip()


def clean_config(raw):
    """Keep only valid links: {once:{amt:url}, custom, monthly:{amt:url}, sponsors}."""
    raw = raw if isinstance(raw, dict) else {}

    def table(key, amounts):
        src = raw.get(key) if isinstance(raw.get(key), dict) else {}
        return {a: link for a in amounts if (link := stripe_link(src.get(str(a), "")))}

    return {"once": table("once", ONCE_PRESETS), "monthly": table("monthly", MONTHLY_PRESETS),
            "custom": stripe_link(raw.get("custom", "")),
            "sponsors": sponsors_link(raw.get("sponsors", ""))}


def _control(label, url):
    text = html.escape(label)
    if not url:
        return f'<span class="btn off" aria-disabled="true">{text} · not available yet</span>'
    return f'<a class="btn" rel="noopener noreferrer" href="{html.escape(url, quote=True)}">{text}</a>'


def render_page(raw=None):
    cfg = clean_config(raw)
    once = "".join(_control(f"£{a} once", cfg["once"].get(a)) for a in ONCE_PRESETS)
    once += _control("Custom amount", cfg["custom"])
    monthly = "".join(_control(f"£{a} monthly", cfg["monthly"].get(a)) for a in MONTHLY_PRESETS)
    live = bool(cfg["once"] or cfg["monthly"] or cfg["custom"] or cfg["sponsors"])
    note = "" if live else "<p role=\"status\">Support links are not set up yet. Nothing is charged.</p>"
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>SmoothCast Founders</title>
<style>
:root{{color-scheme:light dark;--bg:#fff;--fg:#1b1b1f;--accent:#1c71d8}}
@media(prefers-color-scheme:dark){{:root{{--bg:#1e1e22;--fg:#f2f2f4;--accent:#78aeed}}}}
body{{margin:0 auto;max-width:40rem;padding:1.5rem 1rem;background:var(--bg);color:var(--fg);font:1rem/1.5 system-ui,sans-serif}}
.row{{display:flex;flex-wrap:wrap;gap:.75rem}}
.btn{{display:inline-block;min-height:2.75rem;padding:.6rem 1rem;border:2px solid var(--accent);border-radius:.5rem;color:var(--fg);text-decoration:none}}
.btn.off{{opacity:.6;border-style:dashed}}
a.btn:focus-visible{{outline:3px solid var(--accent);outline-offset:3px}}
@media(prefers-reduced-motion:no-preference){{.btn{{transition:background .15s}}a.btn:hover{{background:color-mix(in srgb,var(--accent) 20%,transparent)}}}}
</style></head><body><main>
<h1>SmoothCast Founders</h1><p>{TAGLINE}</p>
<p>Every feature is free. Support is optional, one-time or monthly. It is not a charitable donation, gives no equity or financial return, and is not eligible for Gift Aid. Stripe handles payments and receipts; SmoothCast never sees card details. You can cancel monthly support through the link in your Stripe receipt.</p>
{note}<h2>One-time</h2><div class="row">{once}</div>
<h2>Monthly (never preselected)</h2><div class="row">{monthly}</div>
<h2>Alternative</h2><div class="row">{_control("GitHub Sponsors", cfg["sponsors"])}</div>
</main></body></html>
"""


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    raw = json.loads(Path(args[0]).read_text("utf-8")) if args else {}
    sys.stdout.write(render_page(raw))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
