"""The web page template is assembled when a room server is made, not at import (#5675, #10243)."""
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


SERVER = ("import portal\n"
          "def make(port=0):\n"
          "    return portal._PortalHTTPServer(('127.0.0.1', port), '234567', lambda *_: 'ok')\n")


def test_the_page_is_built_before_the_first_request_is_answered():
    """#10243: by state, not by the clock: the first request finds the build already cached."""
    result = _run(SERVER + "import http.client, threading\n"
                  "assert portal.page_build.cache_info().currsize == 0\n"
                  "server = make()\n"
                  "assert portal._HTML_BUILT is not None and portal.page_build.cache_info().currsize == 1\n"
                  "threading.Thread(target=server.serve_forever, daemon=True).start()\n"
                  "conn = http.client.HTTPConnection(*server.server_address, timeout=30)\n"
                  "conn.request('GET', '/api/status')\n"
                  "assert conn.getresponse().status == 401\n"
                  "info = portal.page_build.cache_info()\n"
                  "assert info.misses == 1 and info.hits >= 1, info\n")
    assert result.returncode == 0, result.stderr


def test_a_taken_port_fails_without_building_the_page():
    """Port retries run against a deadline, so a failed bind must stay cheap."""
    result = _run(SERVER + "import socket\n"
                  "taken = socket.socket()\n"
                  "taken.bind(('127.0.0.1', 0))\n"
                  "taken.listen()\n"
                  "try:\n"
                  "    make(taken.getsockname()[1])\n"
                  "except OSError:\n"
                  "    pass\n"
                  "else:\n"
                  "    raise AssertionError('bound a taken port')\n"
                  "assert portal._HTML_BUILT is None\n")
    assert result.returncode == 0, result.stderr


def test_a_page_that_cannot_be_built_does_not_stop_the_room():
    result = _run(SERVER + "logged = []\n"
                  "portal.error_log.log = lambda message, **kw: logged.append(message)\n"
                  "real = portal._page_template\n"
                  "def broken():\n"
                  "    raise RuntimeError('no template')\n"
                  "portal._page_template = broken\n"
                  "server = make()\n"
                  "assert server.server_address[1] and len(logged) == 1\n"
                  "portal._page_template = real\n"
                  "assert portal.page_build()  # the failure is not remembered\n")
    assert result.returncode == 0, result.stderr
