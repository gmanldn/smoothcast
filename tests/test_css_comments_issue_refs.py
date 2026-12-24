"""An issue number written as ``#1234`` in a CSS comment reads as a hex colour (#9163).

The token ratchets scan whole style strings, comments included, so such a note
fails them far from where it was typed. Write ``issue 1234`` instead.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
# Comments that already did this when the guard was added. Shrink only.
BASELINE = {
    "portal_page_css.py": 1,
    "portal_page_finish_css.py": 1,
    "portal_page_live_css.py": 1,
    "portal_page_responsive_css.py": 1,
    "portal_pane_layout_css.py": 8,
    "portal_screen_page.py": 1,
}


def test_css_comments_carry_no_hash_issue_numbers():
    found = {}
    for path in sorted(SRC.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            text = node.value if isinstance(node, ast.Constant) else None
            if not isinstance(text, str) or "/*" not in text or "{" not in text:
                continue
            for comment in re.findall(r"/\*.*?\*/", text, re.S):
                found.setdefault(path.name, []).extend(re.findall(r"#\d{4,6}\b", comment))
    grown = {name: refs for name, refs in found.items() if len(refs) > BASELINE.get(name, 0)}
    assert not grown, f"write 'issue N', not '#N', inside CSS comments: {grown}"
