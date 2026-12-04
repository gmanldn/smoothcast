"""Native keyboard shortcuts and Info-tab rows have a web counterpart or a dated gap (#3065, #2094, #2007).

``test_native_button_inventory.py`` covers buttons. This ratchet covers the other
native controls it cannot see: every ``Gtk.ShortcutController`` binding and every
row, heading and card of the Info tab. Each must map to served web content, be a
shared shortcut the browser already binds, or sit in ``KNOWN_GAPS`` with a ticket
and the date it was recorded. Desktop drag-and-drop is out of scope (dropped by
the owner). Delete a gap in the change that closes it. Removing a native control
never fails this test: stale mappings are ignored so GTK retirement is not blocked.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path
import re
import shutil
import subprocess

import pytest

import portal
import shortcut_map

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
GAP = re.compile(r"#\d+ \(recorded 20\d\d-\d\d-\d\d\)")

# Web control standing in for a desktop key (the function exists, the key may not).
SHORTCUT_WEB = {
    "Home": 'key==="Home")seekBy(0,0)',
    "<Shift>Left": 'back.before(make("seekBackThirty"',
    "<Shift>Right": 'forward.after(make("seekForwardThirty"',
    "j": 'id="seekBackTen"', "l": 'id="seekForwardTen"',
    "g": "data-subtitle-delay", "h": "data-subtitle-delay",
    "<Shift>g": 'id="audioDelay', "<Shift>h": 'id="audioDelay',
    "s": 'data-action="stop"',
    "<Control>f": 'id="findInput"',
    "<Alt>N": "Jump to room section",
    "k": 'key==="k")click(\'[data-action="play_pause"]\')',
    "comma": 'key===",")seekBy(-1)', "period": 'key===".")seekBy(1)',
    "digit": "/^[1-9]$/.test(key))seekBy(0,undefined,Number(key)/10)",
}
SHORTCUT_GAPS: dict[str, str] = {}

INFO_WEB = {
    "State": 'id="state"', "Position": 'id="elapsed"', "File": 'id="title"',
    "HTTP throughput": 'id="healthThroughput"', "HLS response time": 'id="healthLatency"',
    "Receiver decoder": 'id="healthDecoder"', "Segments served": 'id="healthSegments"',
    "Recoveries": 'id="healthRecoveries"',
    "PLAYBACK & STREAM HEALTH": 'id="streamHealth"',
    "card: Mesh heartbeat": 'id="meshPanel"',
    "PYTHON THREADS": 'id="hostThreads"',
}
INFO_GAPS = {
    "Mode": "#3058 (recorded 2026-12-04)",
    "Encoder": "#3058 (recorded 2026-12-04)",
    "Buffer health": "#3058 (recorded 2026-12-04)",
    "Encoder segments": "#3058 (recorded 2026-12-04)",
    "Video": "#3058 (recorded 2026-12-04)",
    "Audio": "#3058 (recorded 2026-12-04)",
    "Subtitles": "#3058 (recorded 2026-12-04)",
    "Stream URL": "#3058 (recorded 2026-12-04)",
    "MEDIA & OUTPUT": "#3058 (recorded 2026-12-04)",
}


def _functions(tree: ast.AST):
    return [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]


def _accel(node: ast.expr, where: str) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):  # f"<Alt>{position}" -> "<Alt>N"
        return "".join(p.value if isinstance(p, ast.Constant) else "N" for p in node.values)
    if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "str":
        return "digit"
    raise AssertionError(f"{where}: shortcut accelerator needs a literal or recognised family")


def native_shortcuts(src: Path | None = None) -> set[str]:
    found: set[str] = set()
    for path in sorted((src or SRC).glob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "ShortcutController" not in text:
            continue
        for func in _functions(ast.parse(text)):
            if not any(getattr(c.func, "attr", "") == "ShortcutController"
                       for c in ast.walk(func) if isinstance(c, ast.Call)):
                continue
            for call in ast.walk(func):
                if (isinstance(call, ast.Call) and getattr(call.func, "id", "") == "add"
                        and call.args):
                    found.add(_accel(call.args[0], f"{path.name}:{call.lineno}"))
    return found


def native_info_items(src: Path | None = None) -> set[str]:
    text = ((src or SRC) / "cast_ui.py").read_text(encoding="utf-8")
    items: set[str] = set()
    for func in _functions(ast.parse(text)):
        if func.name == "_build_details_card":
            for node in ast.walk(func):
                if (isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "rows" for t in node.targets)
                        and isinstance(node.value, ast.List)):
                    items |= {e.elts[1].value for e in node.value.elts if isinstance(e, ast.Tuple)}
                if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "Label":
                    for kw in node.keywords:
                        if kw.arg != "label":
                            continue
                        values = [kw.value.body, kw.value.orelse] if isinstance(kw.value, ast.IfExp) else [kw.value]
                        items |= {v.value for v in values if isinstance(v, ast.Constant)
                                  and isinstance(v.value, str) and v.value.isupper()}
        if func.name == "_build_mesh_heartbeat_card":
            items.add("card: Mesh heartbeat")
    return items


def test_every_native_shortcut_is_accounted_for():
    shared = {item.desktop for item in shortcut_map.SHARED}  # bound by the browser key handler
    unaccounted = native_shortcuts() - shared - set(SHORTCUT_WEB) - set(SHORTCUT_GAPS)
    assert not unaccounted, "native shortcuts with no web control or declared gap: " + ", ".join(sorted(unaccounted))


def test_every_native_info_item_is_accounted_for():
    unaccounted = native_info_items() - set(INFO_WEB) - set(INFO_GAPS)
    assert not unaccounted, "Info tab items with no web control or declared gap: " + ", ".join(sorted(unaccounted))


def test_mapped_web_controls_are_served():
    live_keys, live_info = native_shortcuts(), native_info_items()
    missing = [f"{k} -> {m}" for k, m in SHORTCUT_WEB.items() if k in live_keys and m not in portal._HTML]
    missing += [f"{k} -> {m}" for k, m in INFO_WEB.items() if k in live_info and m not in portal._HTML]
    assert not missing, "web controls missing from the room page: " + ", ".join(missing)


def test_gaps_name_a_ticket_and_date_and_closed_gaps_are_removed():
    for gaps in (SHORTCUT_GAPS, INFO_GAPS):
        assert all(GAP.fullmatch(v) for v in gaps.values()), "every gap needs '#N (recorded YYYY-MM-DD)'"
    assert not SHORTCUT_GAPS.keys() & (SHORTCUT_WEB.keys() | {i.desktop for i in shortcut_map.SHARED}), "delete closed gaps"
    assert not INFO_GAPS.keys() & INFO_WEB.keys(), "delete closed gaps"


def test_scanners_see_shortcut_families_and_info_rows(tmp_path):
    (tmp_path / "w.py").write_text(
        "class W:\n def _install(self):\n  c = Gtk.ShortcutController()\n"
        "  add('x', f)\n  add(f'<Alt>{n}', f)\n  add(str(d), f)\n", encoding="utf-8")
    assert native_shortcuts(tmp_path) == {"x", "<Alt>N", "digit"}
    assert {"State", "Recoveries", "PYTHON THREADS", "card: Mesh heartbeat"} <= native_info_items()
    assert {"space", "<Alt>N", "digit", "<Shift>Left"} <= native_shortcuts()


def test_parity_doc_lists_info_tab_rows():
    doc = (ROOT / "docs" / "WEB_DESKTOP_PARITY.md").read_text(encoding="utf-8")
    for label in ("Info tab: stream diagnostics", "Info tab: Python threads", "Keyboard shortcuts"):
        assert label in doc, label


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_web_desktop_keys_seek_like_the_desktop(tmp_path):
    """k, comma, period and digits 1-9 drive the room page as on the desktop (#3186)."""
    html = portal._HTML
    start = html.index("function addDesktopShortcuts(){")
    end = html.index("addDesktopShortcuts();", start)
    harness = """
const sent=[],clicked=[];let handler;
const window={addEventListener:(t,f)=>{handler=f}};
class Element{}
const document={querySelector:s=>s==="dialog[open]"?null:{disabled:false,click:()=>clicked.push(s)},
  getElementById:()=>({value:"100"})};
let busy=false,stalePage=false,csrf="t",extraTransportClient="c",extraTransportSequence=0;
let shortcutState={active:true,can_seek:true,duration:1000,session_id:"s",revision:3};
const act=(a,v,e)=>sent.push(e.payload.value);
""" + html[start:end] + """
addDesktopShortcuts();
for(const key of ["5","1","9","0",",",".","k"]){
  const ev={key,defaultPrevented:false,repeat:false,isComposing:false,ctrlKey:false,metaKey:false,altKey:false,shiftKey:false,
    target:null,preventDefault(){},stopImmediatePropagation(){}};
  handler(ev);
}
shortcutState={...shortcutState,can_seek:false};
handler({key:"5",target:null,preventDefault(){},stopImmediatePropagation(){}});
console.log(JSON.stringify({sent,clicked}));
"""
    path = tmp_path / "keys.js"
    path.write_text(harness, encoding="utf-8")
    result = subprocess.run(["node", str(path)], capture_output=True, text=True, timeout=30,
                            stdin=subprocess.DEVNULL, check=True)
    assert json.loads(result.stdout) == {"sent": [500, 100, 900, 99, 101],
                                         "clicked": ['[data-action="play_pause"]']}
