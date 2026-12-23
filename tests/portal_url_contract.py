"""Shared current-page literal HTTP URL contract (no network, no browser)."""

import re

SVG_NAMESPACE = 'xmlns="http://www.w3.org/2000/svg"'


def assert_no_literal_http_destination(page):
    """The same-origin recovery path needs no hard-coded HTTP URL.

    The exact SVG namespace names a namespace, not an external resource.
    Never allowlist an entire script, hostname, or arbitrary URL prefix.
    """
    assert not re.search(r"http://", page.replace(SVG_NAMESPACE, ""), re.IGNORECASE), (
        "literal HTTP destination in room page"
    )
