"""Browser/desktop parity ratchet (#635).

Fails when a row of docs/WEB_DESKTOP_PARITY.md names a desktop marker or a
browser control that no longer exists, or when a gap/partial row loses its
tracking reference, so the parity table cannot silently drift.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
import shutil
import subprocess
import sys
import textwrap
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import source_scan

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "WEB_DESKTOP_PARITY.md"
PORTAL = ROOT / "src" / "portal.py"
REQUIRED_AREAS = {
    "Transport controls",
    "Tracks and subtitles",
    "Timing and seek",
    "Chapters",
    "Picture and video adjustments",
    "Audio tracks, delay and volume",
    "Audio processing and autogain",
    "Queue / Up Next",
    "Target selection",
    "Local preview",
    "Host settings and display name",
}
STATES = ("present", "partial", "gap")


def _rows() -> list[list[str]]:
    rows = []
    for line in DOC.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) != 4 or cells[0] in ("Area", ""):
            continue
        if set(cells[0]) <= {"-", ":", " "}:
            continue
        rows.append(cells)
    return rows


def test_the_matrix_covers_every_area_and_state():
    rows = _rows()
    assert rows, "the parity matrix is empty"
    areas = {row[0] for row in rows}
    assert REQUIRED_AREAS <= areas, sorted(REQUIRED_AREAS - areas)
    for area, _desktop, _browser, state in rows:
        assert state.split()[0] in STATES, (area, state)


def test_desktop_markers_still_exist():
    """A row's desktop source must still hold its marker, unless that native module was retired.

    The GTK window and its modules were deleted at the cutover (#2007); such rows keep their
    desktop cell as history (the browser column is what the ratchet below enforces), while a
    desktop cell naming a surviving module is still checked in full.
    """
    import gui_source
    retired = gui_source.absent_modules()
    for area, desktop, _browser, _state in _rows():
        path, _, marker = desktop.partition("::")
        marker = marker.strip("`")
        if Path(path.strip("`")).name in retired:
            continue
        source = ROOT / path.strip("`")
        assert source.is_file(), (area, path)
        if marker:
            assert marker in source.read_text(encoding="utf-8"), (area, marker)


CONTROL_ID = re.compile(r"`#([a-zA-Z][\w-]*)`")
CONTROL_ACTION = re.compile(r'`data-action="([a-z_]+)"`')


def _browser_controls(cell: str) -> list[str]:
    """Markers that must exist in the portal: element ids and registry actions."""
    return ([f'id="{name}"' for name in CONTROL_ID.findall(cell)]
            + [f'data-action="{name}"' for name in CONTROL_ACTION.findall(cell)])


def test_browser_controls_still_exist_and_gaps_are_referenced():
    # Check the page the room actually serves, not a hand-kept list of source files:
    # panels injected by helper modules (#3060, #3063, #3187, #3403) are part of it.
    import portal
    page = portal._HTML
    checked = {c for _a, _d, browser, _s in _rows() for c in _browser_controls(browser)}
    # Injected helper panels must be rows checked here, not skipped (#3187, #3403).
    assert {'id="hostThreads"', 'id="hostStoreNotice"'} <= checked
    for area, _desktop, browser, state in _rows():
        controls = _browser_controls(browser)
        if state.startswith(("present", "partial")):
            assert controls, (area, "a present/partial row needs a browser control")
            for control in controls:
                # Script-built elements are served too: #3358 builds the music-folder
                # controls with el(..., {id:"x"}) and the A-B row assigns .id="x".
                name = control[len('id="'):-1] if control.startswith('id="') else None
                forms = [control] + ([f'id:"{name}"', f'.id="{name}"'] if name else [])
                assert any(form in page for form in forms), (area, control)
        if state.startswith(("gap", "partial")):
            assert re.search(r"#\d+", state), (area, state)


def test_the_matrix_is_the_only_parity_document():
    """One matrix only: a second one drifted and collided on macOS/Windows (#635).

    ``docs/web-desktop-parity.md`` still claimed the browser exposed no
    soundtrack or picture control after both shipped, and a case-insensitive
    checkout would silently overwrite this ratchet with it.
    """
    names = sorted(path.name for path in (ROOT / "docs").iterdir()
                   if path.is_file()
                   and path.name.lower().replace("-", "_") == "web_desktop_parity.md")
    assert names == [DOC.name], names


def test_chapter_metadata_is_bounded_and_absent_for_external_playback(tmp_path):
    # The publish logic moved to the GTK-free portal_room_core (#3070); same checks.
    code = textwrap.dedent(source_scan.function("publish_status", containing="stream_health").segment())
    import settings
    scope = {
        "RoomSettings": settings.RoomSettings,
        "PlaybackSettings": settings.PlaybackSettings,
        "paths": SimpleNamespace(cache_dir=lambda: tmp_path),
        "portal_room": SimpleNamespace(clean_room_name=lambda value: str(value or "Room")),
        "Async": SimpleNamespace(run=lambda *_args, **_kw: None),
    }
    exec(compile(code, "<chapter-status-test>", "exec"), scope)
    publish = scope["publish_status"]
    published = []
    chapters = tuple(SimpleNamespace(start=float(index), title="t" * 100)
                     for index in range(140))
    window = SimpleNamespace(
        w=None, _closing=False, _portal=None, portal_room_name_label=None,
        cfg={"room_name": "Room"}, media=SimpleNamespace(chapters=chapters),
        external=False, device_info=None,
        _portal_handle=lambda *_args: {"active": True, "can_seek": True},
        _portal_status=SimpleNamespace(publish=lambda state: published.append(state)),
    )
    health = SimpleNamespace(
        SnapshotReader=lambda: SimpleNamespace(get=lambda *_args: None))
    with patch.dict(sys.modules, {"stream_health": health}):
        publish(window)
        assert len(published[-1]["chapters"]) == 128
        assert published[-1]["chapters"][-1] == {"start": 127.0, "title": "t" * 80}

        window.external = True
        publish(window)
        assert "chapters" not in published[-1]


def test_every_native_track_picture_and_audio_control_is_writable_on_the_web():
    """The rows once marked partial (#635): each native control has a writing browser control."""
    import portal
    import settings_catalog
    page, pane = portal._HTML, settings_catalog.web_overview_html()
    controls = settings_catalog.HOST_CONTROLS
    for ident in ("subtitlesOpen", "subtitleTrackJump", "audioTrackJump", "volume", "toggleMute",
                  "pictureOpen", "pictureBrightness", "pictureContrast", "pictureSaturation",
                  "pictureHue", "musicAutogain"):
        assert f'id="{ident}"' in page, ident
    assert page.count("data-subtitle-delay=") >= 3  # earlier, later, reset
    for ident in ("audioDelayEarlier", "audioDelayLater", "audioDelayReset", "pictureReset",
                  "hostSubtitleFileChoose", "hostSubtitleFileClear"):
        assert ident in pane, ident
    for key in ("burn_subs", "subs", "picture_brightness", "picture_contrast", "picture_saturation",
                "picture_hue", "rotation", "audio", "audio_loudness", "audio_gain", "music_autogain"):
        assert key in controls, key


# Feature coverage matrix for the room status document (#635): every field the
# desktop publishes (``state_parity.FIELDS``) must be referenced by the browser
# page script, be a reasoned exemption, or sit in the shrink-only gap list.
# Exact set equality makes the lists ratchet both ways: a new unread field fails,
# and a closed gap must delete its entry. "Referenced" means the page script
# reads the key; it does not prove the value is rendered.
STATUS_EXEMPT = {
    "state_short": "presentation variant; the web renders its own badge from state and state_label",
    "state_description": "presentation variant of state_label for GTK accessibility",
    "state_icon": "GTK icon name; the web draws its own status styling",
}
STATUS_KNOWN_GAPS = {}


def _unread_status_fields() -> set[str]:
    import portal
    import state_parity
    page = portal._page().decode("utf-8")
    unread = set()
    for name in state_parity.keys():
        access = re.compile(rf'(?:\?\.|\.){name}\b|\["{name}"\]|\b{name}\s*:')
        if not access.search(page):
            unread.add(name)
    return unread


def test_every_published_status_field_is_read_by_the_web_or_listed():
    import state_parity
    listed = set(STATUS_EXEMPT) | set(STATUS_KNOWN_GAPS)
    assert not set(STATUS_EXEMPT) & set(STATUS_KNOWN_GAPS)
    assert listed <= state_parity.keys(), sorted(listed - state_parity.keys())
    assert _unread_status_fields() == listed
    for reason in STATUS_KNOWN_GAPS.values():
        assert re.search(r"#\d+", reason), reason


def test_status_gaps_are_rows_in_the_parity_matrix():
    gap_rows = {row[0] for row in _rows() if row[3].startswith("gap")}
    for field in STATUS_KNOWN_GAPS:
        assert field.replace("_", " ").capitalize() in gap_rows, field


def test_stream_health_is_wired_to_the_primary_player():
    import portal_page_js

    page = PORTAL.read_text(encoding="utf-8")
    assert page.index('id="playback"') < page.index('id="quickCastCard"') < page.index('id="streamHealth"')
    player = page[page.index('id="playback"'):page.index("</section>", page.index('id="playback"'))]
    assert 'id="streamHealth"' not in player and 'id="quickCastCard"' in player
    mesh = page[page.index('<section id="meshPanel"'):]
    assert mesh.count('id="streamHealth"') == 1
    assert 'href="#meshStreamDiagnostics"' in player
    script = portal_page_js.JS
    assert "renderStreamHealth(s.stream_health);" in script
    for ident in ("healthThroughput", "healthLatency", "healthDecoder", "healthSegments",
                  "healthRecoveries"):
        assert f'id="{ident}">Not measured' in page
        assert f'monitorText("{ident}",' in script


def test_unified_live_console_controls_are_named_and_contained():
    """#4351: every static control in the single Live console has a name or hint."""
    import re

    page = PORTAL.read_text(encoding="utf-8")
    start = page.index('<section id="playback"')
    player = page[start:page.index("</section>", start)]
    # recoverCast is filled by the status renderer; every other control is static.
    dynamic = {"recoverCast"}
    unnamed = []
    for m in re.finditer(r"<(button|input|select)\b([^>]*)>", player):
        attrs = m.group(2)
        ident = re.search(r'id="(\w+)"', attrs)
        if 'type="hidden"' in attrs or (ident and ident.group(1) in dynamic):
            continue
        if not re.search(r"\b(title|aria-label|aria-labelledby)=", attrs):
            unnamed.append(ident.group(1) if ident else attrs[:40])
    assert not unnamed, unnamed
    for ident in ("uploadCastNow", "homeAddToggle", "identifyExternal", "seek", "volume",
                  "toggleMute", "subtitlesOpen", "pictureOpen"):
        assert f'id="{ident}"' in player, ident


def test_stream_health_browser_renderer_clears_missing_measurements():
    import shutil
    import subprocess
    import pytest
    import portal_page_js

    if not shutil.which("node"):
        pytest.skip("Node.js not installed")
    source = portal_page_js.JS
    start = source.index("function renderStreamHealth(")
    end = source.index("function applyStatus(", start)
    harness = """
const assert=require("node:assert/strict"), fields={};
const monitorText=(id,value)=>fields[id]=value;
""" + source[start:end] + """
renderStreamHealth({
  throughput_kbps:{last:2500,median:2000,p95:3000,samples:5},
  latency_ms:{last:11,median:10,p95:20,samples:8},
  decoder:"playing",segments_ok:8,segments_failed:2,recoveries:0
});
assert.match(fields.healthThroughput,/2.5 Mbit/);
assert.match(fields.healthLatency,/11 ms/);
assert.equal(fields.healthDecoder,"playing");
assert.equal(fields.healthSegments,"8 served / 2 failed");
assert.equal(fields.healthRecoveries,"0");
renderStreamHealth(null);
assert.ok(Object.values(fields).every(x=>x==="Not measured"));
renderStreamHealth({throughput_kbps:{last:-1,median:0,p95:0,samples:0}, decoder:"private"});
assert.equal(fields.healthThroughput,"Not measured");
assert.equal(fields.healthDecoder,"Not measured");
"""
    subprocess.run(["node", "-e", harness], check=True, timeout=10)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is required")
def test_web_desktop_keys_seek_like_the_desktop(tmp_path):
    """k, comma, full stop and 1 to 9 drive the room page as on the desktop (#3186)."""
    import portal
    page = portal._HTML
    start = page.index("function addDesktopShortcuts(){")
    end = page.index("addDesktopShortcuts();", start)
    script = tmp_path / "keys.js"
    script.write_text("""
const sent=[],clicked=[],passed=[];let handler;
class Element{constructor(within){this.within=within}closest(list){return list.split(",").includes(this.within)?this:null}}
const window={addEventListener:(_type,fn)=>{handler=fn}};
const document={querySelector:s=>s==="dialog[open]"?null:{disabled:false,click:()=>clicked.push(s)},
  getElementById:()=>({value:"100"})};
let busy=false,stalePage=false,csrf="t",extraTransportClient="c",extraTransportSequence=0;
let shortcutState={active:true,can_seek:true,duration:1000,session_id:"s",revision:3};
const act=(action,_value,extra)=>sent.push([action,extra.payload.value]);
const press=(key,more={})=>{let taken=false;handler({key,target:null,preventDefault(){taken=true},
  stopImmediatePropagation(){},...more});if(!taken)passed.push(key)};
""" + page[start:end] + """
addDesktopShortcuts();
for(const key of ["1","2","3","4","5","6","7","8","9",",",".","k"])press(key);
press("0");                                   // not bound
press("4",{target:new Element("input")});     // typing a digit is typing
press("6",{ctrlKey:true});                    // the browser's own tab switch
shortcutState={...shortcutState,can_seek:false};
press("5");                                   // cannot seek: nothing is sent
console.log(JSON.stringify({sent,clicked,passed}));
""", encoding="utf-8")
    result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=30,
                            stdin=subprocess.DEVNULL, check=True)
    assert json.loads(result.stdout) == {
        "sent": [["seek", tenth * 100] for tenth in range(1, 10)] + [["seek", 99], ["seek", 101]],
        "clicked": ['[data-action="play_pause"]'],
        "passed": ["0", "4", "6"]}
