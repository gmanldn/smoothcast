"""version_parse reads untrusted source text without executing it; ambiguity yields None."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from version_parse import parse_version_text as parse  # noqa: E402

OK = "MAJOR = 2\nMINOR = 8\nPATCH = 1\n"


def test_plain_assignments_in_any_order_give_major_minor_patch():
    assert parse(OK) == "2.8.1"
    assert parse("PATCH = 3\nMAJOR = 1\nMINOR = 0\n# note\nOTHER = 'x'\n") == "1.0.3"


@pytest.mark.parametrize("value", [0, 2_147_483_647])
def test_component_bounds_are_inclusive(value):
    assert parse(f"MAJOR = {value}\nMINOR = 0\nPATCH = 0\n") == f"{value}.0.0"


@pytest.mark.parametrize("value", ["-1", "2147483648", "True", "1.0", "'1'", "None", "1 + 1", "(1)+0"])
def test_component_values_must_be_plain_in_range_integers(value):
    assert parse(f"MAJOR = {value}\nMINOR = 0\nPATCH = 0\n") is None


@pytest.mark.parametrize("source", [
    "MAJOR = 1\nMINOR = 0\n",                                   # missing part
    OK + "MAJOR = 3\n",                                           # duplicate
    "MAJOR = MINOR = PATCH = 1\n",                                # chained target
    "MAJOR, MINOR, PATCH = 1, 2, 3\n",                            # tuple target
    "MAJOR: int = 1\nMINOR = 0\nPATCH = 0\n",                     # annotated, not a plain assign
    OK + "def f():\n    global MAJOR\n    MAJOR = 9\n",           # rebinding inside code
    OK + "for MINOR in range(3): pass\n",                         # loop rebinding
    OK + "del PATCH\n",                                           # deletion
    OK + "def MAJOR(): pass\n",                                   # shadowing definitions
    OK + "async def MINOR(): pass\n",
    OK + "class PATCH: pass\n",
    OK + "import os as MAJOR\n",
    OK + "from os import path as MINOR\n",
    OK + "import PATCH\n",
    OK + "import PATCH.sub\n",
    "if True:\n    MAJOR = 1\nMINOR = 0\nPATCH = 0\n",             # nested assignment is not a plain top-level one
    "MAJOR = 1 +\n", "", "\x00", "(" * 100000,                    # unparseable or hostile text
])
def test_ambiguous_or_hostile_source_is_refused(source):
    assert parse(source) is None


def test_unrelated_imports_and_definitions_are_allowed():
    assert parse(OK + "import os\nfrom sys import path\ndef other(): pass\nclass K: pass\n") == "2.8.1"


def test_source_is_never_executed(tmp_path):
    marker = tmp_path / "ran"
    assert parse(OK + f"open({str(marker)!r}, 'w').write('x')\n") == "2.8.1"
    assert not marker.exists()


@pytest.mark.parametrize("bad", [None, 5, b"MAJOR=1"])
def test_non_text_input_is_none_not_a_crash(bad):
    assert parse(bad) is None
