"""A vertical pixel limit in a browser test says why it is that number (#6415).

A bare ``bottom <= 850`` or ``card["h"] <= 110`` passes on the machine it was written on and
fails on another whose fonts wrap one line more. A vertical upper limit in a browser test must
either be relative to the viewport/another measured box, or carry ``# layout-limit: <why and
how much slack>`` on its line or the line above, so the next reader can tell a product contract
from a measurement of one font.
"""
import pathlib
import re

TESTS = pathlib.Path(__file__).parent
VERTICAL = re.compile(r"""(\[['"](?:h|height|bottom|top|y)['"]\]|\bbottom\b|\bheight\b|\bbox_h\b)""")
LIMIT = re.compile(r"(?:<=|<)\s*(\d{3,4})(?:\.\d+)?\s*(?:,|\)|$|#)")
MARK = "layout-limit:"


def undocumented(source: str) -> list[tuple[int, str]]:
    lines = source.splitlines()
    found = []
    for number, line in enumerate(lines, 1):
        code = line.split("#", 1)[0]
        hit = LIMIT.search(code + " ") if "assert" in code else None
        if hit is None or not VERTICAL.search(re.split(r"\band\b|\bor\b", code[:hit.start()])[-1][-40:]):
            continue
        previous = lines[number - 2] if number > 1 else ""
        if MARK in line or MARK in previous or "VIEWPORT" in code.upper():
            continue
        found.append((number, line.strip()))
    return found


def test_the_checker_flags_bare_vertical_limits_and_accepts_documented_ones():
    assert undocumented('    assert bottom <= 850, box\n') == [(1, "assert bottom <= 850, box")]
    assert undocumented('    assert card["h"] <= 110, card\n')
    assert undocumented('    assert t["y"] + t["height"] <= 850, t\n')
    assert not undocumented('    assert card["h"] <= 110, card  # layout-limit: design cap, 4px slack\n')
    assert not undocumented('    # layout-limit: first screen\n    assert bottom <= 850, box\n')
    assert not undocumented('    assert bottom <= VIEWPORT_HEIGHT, box\n')
    assert not undocumented('    assert 100 <= width <= 180 and width == height\n')
    assert not undocumented('    assert box["width"] <= 288, box\n')          # width caps are design contracts
    assert not undocumented('    assert box["height"] <= box2["height"] + 1\n')


def test_every_vertical_pixel_limit_in_the_suite_is_relative_or_documented():
    offenders = []
    for path in sorted(TESTS.glob("test_*.py")):
        if path.name == pathlib.Path(__file__).name:
            continue
        for number, text in undocumented(path.read_text(encoding="utf-8")):
            offenders.append(f"{path.name}:{number}: {text}")
    assert not offenders, ("state why this vertical limit is that number: add "
                           "'# layout-limit: <reason and slack>' or make it viewport-relative; "
                           + "; ".join(offenders))
