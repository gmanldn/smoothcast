"""PreviewScreen._draw must survive titles cairo cannot encode (NUL, lone surrogate)."""
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
cairo = pytest.importorskip("cairo")
gi = pytest.importorskip("gi")
cast_widgets = pytest.importorskip("cast_widgets")


@pytest.mark.parametrize("title", ["Film\x00Cut", "\ud800 broken", "ok title"])
@pytest.mark.parametrize("info", ["", "1h\x00", "\udfff info"])
def test_draw_accepts_unencodable_text(title, info):
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 320, 180)
    cr = cairo.Context(surface)
    fake = SimpleNamespace(_lock=threading.Lock(), _title=title, _info=info)
    cast_widgets.PreviewScreen._draw(fake, None, cr, 320, 180)
