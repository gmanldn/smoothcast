"""Queue-row secondary text must clear AA in the light theme (#7577).

Qualify browser shard 2 measured 4.49:1 (need 4.5) on the queue row's kind
label. The browser lane is hosted-only, so pin the cheap source contract here.
"""
import portal_page_css as css


def _css() -> str:
    return "".join(v for k, v in vars(css).items() if isinstance(v, str) and k.isupper())


def test_queue_row_muted_text_uses_full_text_colour_in_light_scheme():
    text = _css()
    rule = "@media(prefers-color-scheme:light){#queuePanel [data-queue-id] .muted{color:var(--text)}}"
    assert rule in text


def test_queue_transfer_label_uses_full_text_colour_in_light_scheme():
    # qualify 49649124669: dt "Type" measured 4.21:1 (#7604)
    assert "@media(prefers-color-scheme:light){#queuePanel .transfer-live-grid dt{color:var(--text)}}" in _css()
