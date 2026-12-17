"""The logo group is always first in the masthead flex order (#7890)."""
from src import portal_pane_layout_css as layout


def test_brand_sorts_before_every_masthead_control():
    css = layout.CSS
    assert "#appBar .brand{order:-1}" in css
    assert "#appBar .receiver-chip{order:3" in css
