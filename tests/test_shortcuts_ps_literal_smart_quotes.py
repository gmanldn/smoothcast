"""PowerShell treats typographic single quotes as quote characters too (#5161).

A Windows profile such as ``C:\\Users\\O\u2019Brien`` must stay inside the literal
that ``ps_literal`` builds; an unescaped U+2018/U+2019/U+201A/U+201B would end
it early and let the rest of the path run as PowerShell code.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import shortcuts  # noqa: E402

QUOTES = "'\u2018\u2019\u201a\u201b"


def ps_decode(literal: str) -> str:
    """Read one PowerShell single-quoted literal: a doubled quote is one quote."""
    assert literal[0] in QUOTES and literal[-1] in QUOTES
    body, out, i = literal[1:-1], [], 0
    while i < len(body):
        if body[i] in QUOTES:
            assert i + 1 < len(body) and body[i + 1] in QUOTES, "literal ends early"
            out.append(body[i])
            i += 2
        else:
            out.append(body[i])
            i += 1
    return "".join(out)


@pytest.mark.parametrize("quote", list(QUOTES))
def test_each_single_quote_character_round_trips(quote):
    value = f"C:\\Users\\O{quote}Brien{quote}; Remove-Item x; {quote}"
    assert ps_decode(shortcuts.ps_literal(value)) == value


def test_plain_and_non_ascii_paths_are_unchanged():
    assert shortcuts.ps_literal("C:\\Users\\caf\u00e9 [1]\\a.lnk") == "'C:\\Users\\caf\u00e9 [1]\\a.lnk'"
