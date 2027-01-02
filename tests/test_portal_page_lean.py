"""What the room's page leaves out on its way to a device must change nothing it does."""
import gzip
import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest

import portal
import portal_page_lean as lean
from test_portal import PortalRig


def test_only_whole_comment_lines_of_scripts_are_left_out():
    page = (b'<p>\n// said to people\n</p><style>\n//x{}\n</style><script>\n  // for readers\nlet a="//b"; // c\n'
            b"// more\n</script>")
    assert lean.without_comments(page) == (
        b'<p>\n// said to people\n</p><style>\n//x{}\n</style><script>\nlet a="//b"; // c\n</script>')


def test_the_served_page_has_no_comment_lines_and_its_source_keeps_them():
    source = portal._page(room_name="The // Smiths", pin_required=True)
    said = []
    handler = SimpleNamespace(server=SimpleNamespace(room=SimpleNamespace(name="The // Smiths"), pin_required=True, is_host_client=lambda _ip: False),
                              client_address=("127.0.0.1", 1), _send=lambda _status, page, **_how: said.append(page))
    portal._Handler._public_page(handler)
    served, = said
    assert not [line for _open, text, _close in lean.SCRIPT.findall(served) for line in lean.COMMENT.findall(text)]
    assert b"The // Smiths" in served
    assert lean.COMMENT.search(source)          # where a test or a reader of the source finds them


def test_every_line_left_out_is_really_a_comment():
    """A line in a text between backticks may begin with // and still be text. With a backtick put into each line
    that is left out, a comment stays one, but such a text would end there and its script no longer compile."""
    if not shutil.which("node"):
        pytest.skip("Node.js needed to compile the page's scripts")
    import portal_audio_panel
    import portal_mesh_panel
    import portal_network_panel
    import portal_pool_panel
    import portal_screen_page

    page = portal._HTML + "".join(part.panel_html() for part in (
        portal_audio_panel, portal_mesh_panel, portal_network_panel, portal_pool_panel, portal_screen_page))
    scripts = [text for start, text, _end in lean.SCRIPT.findall(page.encode()) if b"json" not in start]
    marked = [lean.COMMENT.sub(b"//`\n", text).decode() for text in scripts]
    marked = [text.replace("__SC_BUILD__", "b").replace("__SC_SCHEMA__", "1").replace("__SC_PANES__", "{}")
              .replace("__SC_SHORTCUTS__", "[]").replace("__SC_ACCENTS__", "{}").replace("__PIN_REQUIRED__", "1")
              for text in marked]
    check = "const vm=require('vm');for(const s of JSON.parse(require('fs').readFileSync(0,'utf8')))new vm.Script(s)"
    subprocess.run(["node", "-e", check], input=json.dumps(marked), text=True, encoding="utf-8", check=True,
                   capture_output=True, timeout=60)
    with pytest.raises(subprocess.CalledProcessError):
        subprocess.run(["node", "-e", check], input=json.dumps([lean.COMMENT.sub(b"//`\n", b"let a=`\n// b\n`;\n").decode()]),
                       text=True, encoding="utf-8", check=True, capture_output=True, timeout=60)


def _page_as_sent(rig, accept=None):
    return rig.request("GET", "/", extra_headers={} if accept is None else {"Accept-Encoding": accept})


def test_a_browser_gets_the_page_compressed_and_any_other_client_gets_it_plain():
    """About 1.8 MB went out uncompressed: 3 s on a phone, at each visit and after each update (#10797)."""
    rig = PortalRig()
    try:
        status, plain, headers = _page_as_sent(rig)
        assert status == 200 and plain.startswith(b"<!doctype html>") and "Content-Encoding" not in headers
        status, packed, headers = _page_as_sent(rig, "gzip, deflate, br")
        assert status == 200 and headers["Content-Encoding"] == "gzip" and headers["Vary"] == "Accept-Encoding"
        assert headers["Content-Length"] == str(len(packed)) and headers["Cache-Control"] == "no-store"
        assert gzip.decompress(packed) == plain
        assert len(packed) < len(plain) / 4, (len(packed), len(plain))
        print("plain", len(plain), "compressed", len(packed))
        for refused in ("identity", "gzip;q=0", "deflate, gzip; q=0.0"):
            status, body, headers = _page_as_sent(rig, refused)
            assert body == plain and "Content-Encoding" not in headers, refused
    finally:
        rig.close()
