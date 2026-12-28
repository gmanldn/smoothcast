"""The structural page-script slice used by Node journeys (#10004)."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import js_slice
import portal


def test_slice_ends_at_the_functions_own_brace_whatever_follows_it():
    js = 'function a(x){if(x){return 1}return 2}\nconst late=$("added later");\nfunction b(){}\n'
    assert js_slice.function(js, "a") == "function a(x){if(x){return 1}return 2}"
    assert js_slice.functions(js, "b", "a") == "function b(){}\nfunction a(x){if(x){return 1}return 2}\n"


def test_braces_inside_strings_templates_comments_and_regexes_are_not_counted():
    body = (r'''{const s="}",q='{';const t=`}${x?`{${y}`:"}"}{`;'''
            r'''// } a comment brace
            /* { another */ const r=/[}/]{2}\//.test(s),half=a/2}''')
    js = "async function odd(x={a:1},y=\")\")" + body + "\nfunction after(){}"
    assert js_slice.function(js, "odd") == "async function odd(x={a:1},y=\")\")" + body


def test_same_name_in_two_scopes_is_picked_by_its_parameter_list():
    js = "function item(it,type){return 1}\nfunction item(row){return 2}\n"
    assert js_slice.function(js, "item", "row") == "function item(row){return 2}"
    with pytest.raises(js_slice.SliceError, match="found 2"):
        js_slice.function(js, "item")


@pytest.mark.parametrize("js, name", [
    ("function a(){}", "missing"),
    ("function a(){ if(x){ }", "a"),
    ('function a(){ return "open }', "a"),
    ("obj.a=function a2(){}; x.function_a()", "function_a"),
])
def test_a_missing_or_unclosed_declaration_is_refused_not_guessed(js, name):
    with pytest.raises(js_slice.SliceError):
        js_slice.function(js, name)


def test_every_named_page_function_is_cut_as_exactly_one_function():
    """The live page script, not a toy: no slice may run short or run on."""
    html = portal._HTML
    found = js_slice.declarations(html)
    assert len(found) > 300, len(found)
    parts = [[name, js_slice.cut(html, start, paren)] for name, start, paren in found]
    for name, source in parts:
        assert source.endswith("}") and js_slice.declarations(source)[0][:2] == (name, 0)
    if shutil.which("node") is None:
        return  # the structural asserts above still ran; Node adds the parse proof
    check = ("const parts=JSON.parse(require('fs').readFileSync(0,'utf8'));const bad=[];"
             "for(const [name,source] of parts){try{new Function('return ('+source+')')}"
             "catch(error){bad.push(name+': '+error.message)}}"
             "if(bad.length){console.error(bad.join('\\n'));process.exit(1)}")
    done = subprocess.run(["node", "-e", check], input=json.dumps(parts), text=True,
                          capture_output=True, timeout=60, check=False)
    assert done.returncode == 0, done.stderr[-2000:]


def test_find_row_slice_is_untouched_by_code_written_after_it():
    """#4459 regression: the row builder's slice carries no later page-load statement."""
    row = js_slice.function(portal._HTML, "item", "it,type")
    assert row.startswith("function item(it,type){") and "queue_add_key" in row
    assert "findPlaylistOpen" not in row and "function render(" not in row
    grown = portal._HTML.replace("  function render(d,settled=false){",
                                 '  const added=$("later");\n  function render(d,settled=false){', 1)
    assert grown != portal._HTML and js_slice.function(grown, "item", "it,type") == row
