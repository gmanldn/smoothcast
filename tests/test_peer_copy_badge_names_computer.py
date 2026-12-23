"""The peer-copy badge names the computer a file is coming from (#7905)."""
import portal_page_js


def test_copy_row_status_names_the_source_computer():
    js = portal_page_js.JS if hasattr(portal_page_js, "JS") else "".join(
        v for v in vars(portal_page_js).values() if isinstance(v, str))
    assert 'status:copy.stage==="copying"&&copy.origin' in js
    assert '"Copying from "+copy.origin' in js
