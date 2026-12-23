"""The web page template is assembled on first use, not at import (#5675)."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def _run(script):
    return subprocess.run([sys.executable, "-B", "-c", script], cwd=ROOT / "src",
                          capture_output=True, text=True, timeout=60)


def test_importing_the_portal_does_not_assemble_the_page_template():
    result = _run("import portal\n"
                  "assert '_HTML' not in portal.__dict__, '_HTML assembled at import'\n")
    assert result.returncode == 0, result.stderr


def test_template_attribute_builds_once_and_pages_are_unchanged():
    result = _run("import portal\n"
                  "html = portal._HTML\n"
                  "assert html is portal._HTML and '__SC_PAGE_JS__' not in html\n"
                  "assert html.startswith('<!doctype html>') and 'scBoot' in html\n"
                  "assert 'function projectPosition(' in html and portal._HTML_BUILT is html\n"
                  "page = portal._page()\n"
                  "assert isinstance(page, bytes) and b'__SC_PAGE_JS__' not in page\n"
                  "assert portal.page_build()\n")
    assert result.returncode == 0, result.stderr


def test_nodes_page_renders_without_assembling_room_template():
    result = _run(
        "import portal\n"
        "from types import SimpleNamespace\n"
        "sent = []\n"
        "handler = SimpleNamespace(server=SimpleNamespace(\n"
        "    nodes_provider=lambda: [{'name': '<Peer>', 'url': 'http://peer.local:8765/'}],\n"
        "    hostname_label='<Home>'), _send=lambda *a, **kw: sent.append((a, kw)))\n"
        "assert portal._HTML_BUILT is None\n"
        "portal._Handler._nodes_page(handler)\n"
        "assert len(sent) == 1 and sent[0][0][0] == 200\n"
        "body = sent[0][0][1]\n"
        "assert b'SmoothCast in this house' in body and b'&lt;Peer&gt;' in body\n"
        "assert b'&lt;Home&gt;' in body and b'http://peer.local:8765/' in body\n"
        "assert b'__ROWS__' not in body and b'__SC_NODES_BRAND__' not in body\n"
        "assert portal._HTML_BUILT is None and '_HTML' not in portal.__dict__\n"
    )
    assert result.returncode == 0, result.stderr
