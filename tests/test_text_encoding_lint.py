"""Ratchet: text file I/O in src/ names its encoding (#265).

Windows defaults to the ANSI code page, so ``read_text()`` on a UTF-8 config
with a non-ASCII username path decodes wrongly there. New calls must pass
``encoding=`` (or a positional ``"utf-8"``); existing exceptions are baselined.
"""
import collections
import pathlib
import re

SRC = pathlib.Path(__file__).resolve().parents[1] / "src"
CALL = re.compile(r"\.(read_text|write_text)\(([^()]*(?:\([^()]*\)[^()]*)*)\)")
BASELINE = {
    "mesh_service.py": 3, "streamer.py": 2, "link_sandbox_probe.py": 2,  # config reads: fix with their owners
    "server.py": 3, "thumb_strip.py": 1, "photo_slideshow.py": 1, "startup_cleanup.py": 1,  # ASCII markers, /proc
}


def _bare():
    found = collections.Counter()
    for path in sorted(SRC.rglob("*.py")):
        text = path.read_text(encoding="utf-8", errors="ignore")
        for m in CALL.finditer(text):
            args = m.group(2)
            if "encoding" in args or "utf-8" in args or "utf8" in args or "ascii" in args:
                continue
            found[path.name] += 1
    return found


def test_no_new_text_io_without_encoding():
    grown = {f: (n, BASELINE.get(f, 0)) for f, n in _bare().items() if n > BASELINE.get(f, 0)}
    assert not grown, f"pass encoding='utf-8' (found, allowed): {grown}"


def test_baseline_has_no_stale_entries():
    now = _bare()
    stale = {f: n for f, n in BASELINE.items() if now.get(f, 0) < n}
    assert not stale, f"lower these counts or drop the file: {stale}"
