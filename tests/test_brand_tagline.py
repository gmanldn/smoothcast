"""The product tagline is an owner-controlled branding contract."""
from pathlib import Path

import portal
import smoothcast_assets

ROOT = Path(__file__).resolve().parents[1]
TAGLINE = "Media Engineered Beautifully - Automatically"


def test_canonical_tagline_in_splash_and_web_room():
    assert smoothcast_assets.TAGLINE == TAGLINE
    assert f"<strong>SmoothCast</strong><span>{TAGLINE}</span>" in portal._HTML
    assert f'<p class="site-tagline">{TAGLINE}</p>' in portal._HTML
    assert "__SC_TAGLINE__" not in portal._HTML
    assert "Cast beautifully" not in portal._HTML


def test_canonical_tagline_in_product_documentation():
    for path in ("README.md", "docs/PRODUCT.md", "docs/VISION.md",
                 "manual/SmoothCast_Manual.md"):
        assert TAGLINE in (ROOT / path).read_text(encoding="utf-8"), path
