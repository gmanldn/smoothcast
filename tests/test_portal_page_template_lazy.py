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
                  "page = portal._page()\n"
                  "assert isinstance(page, bytes) and b'__SC_PAGE_JS__' not in page\n"
                  "assert portal.page_build()\n")
    assert result.returncode == 0, result.stderr
