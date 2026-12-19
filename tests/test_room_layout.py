"""The web room front page declares every glanceable section (#709, #708)."""
from __future__ import annotations

import portal
import portal_mesh_panel
import room_layout


def test_every_section_exists_on_the_web():
    page = portal._HTML + portal_mesh_panel.panel_html()   # the mesh panel is injected at serve time
    for section in room_layout.FRONT_PAGE + room_layout.DISCLOSED:
        assert f'id="{section.web_id}"' in page, section.key


def test_keys_unique_and_front_page_is_glanceable():
    assert len(set(room_layout.keys())) == len(room_layout.keys())
    assert len(room_layout.FRONT_PAGE) <= 5
