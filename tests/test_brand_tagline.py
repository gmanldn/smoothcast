"""The product tagline is an owner-controlled branding contract."""
from pathlib import Path

import portal
import smoothcast_assets

ROOT = Path(__file__).resolve().parents[1]
TAGLINE = "Media, Automatically"


def test_canonical_tagline_in_splash_and_web_room():
    assert smoothcast_assets.TAGLINE == TAGLINE
    assert f"<strong>SmoothCast</strong><span>{TAGLINE}</span>" in portal._HTML
    assert f'<span class="site-tagline">{TAGLINE}</span>' in portal._HTML
    page = portal._page().decode("utf-8")
    header = page.split('id="appBar"', 1)[1].split("</header>", 1)[0]
    main = page.split("<main>", 1)[1].split("</main>", 1)[0]
    assert header.count(f'<span class="site-tagline">{TAGLINE}</span>') == 1
    assert header.index('<h1>SmoothCast</h1>') < header.index('class="site-tagline"')
    assert header.index('id="scVersion"') < header.index('class="site-tagline"')
    assert 'class="site-tagline"' not in main
    assert TAGLINE not in main
    assert page.count('class="site-tagline"') == 1
    assert "Media Engineered Beautifully - Automatically" not in page
    assert "__SC_TAGLINE__" not in portal._HTML
    assert "Cast beautifully" not in portal._HTML


def test_canonical_tagline_in_product_documentation():
    for path in ("README.md", "docs/PRODUCT.md", "docs/VISION.md",
                 "docs/SmoothCast_Manual.md"):
        assert TAGLINE in (ROOT / path).read_text(encoding="utf-8"), path
