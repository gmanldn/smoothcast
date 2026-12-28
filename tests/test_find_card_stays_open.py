"""#9109: an opened Find card stays open when results redraw, with or without an id."""
import json
import re
import shutil
import subprocess

import pytest

import portal_page_js

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is required")


@pytest.mark.parametrize("work", [{"title": "Elf", "year": 2003},
                                  {"title": "Elf", "identity_id": "apple:movie:1"}])
def test_the_card_key_survives_a_redraw(work):
    block = re.search(r"const key=typeof work\.identity_id.*?previousWorks\.get\(key\)===true;",
                      portal_page_js.JS, re.S)
    assert block
    script = f"""
const draw=(previousWorks)=>{{const work={json.dumps(work)},kind="film",year=" (2003)",details={{dataset:{{}}}},item={{dataset:{{}}}};
{block.group(0)}
return details}};
const first=draw(new Map());
const again=draw(new Map([[first.dataset.workId,true]]));
console.log(JSON.stringify([first.open,again.open]));
"""
    done = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == [False, True]
