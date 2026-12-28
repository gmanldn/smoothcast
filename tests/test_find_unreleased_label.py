"""#9016: a film that is not out yet says so on its Find card; other cards never do."""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

import portal_page_js

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is required")


def _title(work: dict) -> str:
    js = portal_page_js.JS
    last = js.index("if(work.unreleased")
    block = js[js.rindex("const year=", 0, last):js.index("\n", last)]
    script = f"""
const node=()=>({{dataset:{{}},textContent:"",append(){{}}}});
const document={{createElement:node}},previousWorks=new Map(),kind="film";
const item=node(),title=node(),meta=node(),work={json.dumps(work)};
{block}
process.stdout.write(title.textContent);
"""
    done = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_an_unreleased_film_is_labelled_after_its_title_and_year():
    assert _title({"title": "Metropolis", "year": 2031, "unreleased": True}) == "Metropolis (2031) · not released yet"


@pytest.mark.parametrize("flag", [{}, {"unreleased": False}, {"unreleased": None}, {"unreleased": "false"}, {"unreleased": 1}])
def test_only_an_explicit_true_labels_a_film(flag):
    assert _title({"title": "Metropolis", "year": 1927, **flag}) == "Metropolis (1927)"
