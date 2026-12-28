"""Category gate: every web control belongs to a tested group (UI consistency audit, 2026-12-27).

Members are discovered from the served page, never from a hand list (same rule as
``test_category_consistency.py``). A control's group is the pane it lives in. Each control
must be addressable (an id or a ``data-*`` hook) and must be claimed by at least one other
test, by id or by its family key (``hostSetting-<key>``, ``data-video-look="<key>"``).

Being claimed is the floor, not proof of behaviour: outcome tests still follow
docs/TESTING.md "UI action category regression contracts". The allowlists below record
today's gaps; they may only shrink, and a stale entry fails so the list stays honest.
"""
from __future__ import annotations

import re
from collections import defaultdict
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path

import pytest

import portal

ROOT = Path(__file__).resolve().parent
PAGE = portal._page().decode("utf-8")
HTML = re.sub(r"<script\b.*?</script>", "", PAGE, flags=re.S)
CSS = "".join(re.findall(r"<style[^>]*>(.*?)</style>", PAGE, re.S))
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_INPUT_CONTROLS = {"button", "submit", "checkbox", "range", "radio", "file"}

# Controls no other test names yet. Ratchet: remove an id when its outcome test lands.
UNTESTED = {
    "(chrome)": {"audioScopeListen", "audioScopeHold", "audioScopeReset", "audioScopeRange",
                 "audioScopeSpeed", "shortcutsClose"},
    "advancedPanel": {"hostPlaylistLoad", "hostPlaylistSave", "hostStorageReset", "hostFolderUp",
                      "hostFolderCancel", "hostUpdateCheck", "hostUpdateApply",
                      "hostFavouriteToggle", "hostFavouriteClear", "hostReportPrepare",
                      "hostBenchmarkRun", "hostReceiverPin", "hostHistoryClear", "hostPeerSetup",
                      "hostDiagnosticsSave", "hostImportSource", "hostImportPreview"},
    "findPanel": {"findListFile", "findListStop"},
    "homePanel": {"takeoverPlayNow", "identifySource", "localPreviewSubFile",
                  "localPreviewSubTrack", "localPreviewSubPosition", "localPreviewSubSize",
                  "localPreviewSubBackground"},
    "magnetSettingsPanel": {"magnetSettingDht", "findFeature-film_lists",
                            "findFeature-youtube_top", "findFeature-song_lists"},
    "projectsPanel": {"projectRetryButton"},
    "tmdbPanel": {"tmdbSave", "tmdbClear"},
    "videoPanel": {"videoMonitorPlay", "videoSplit", "videoSplitAt", "videoZebra",
                   "videoSaveSeen", "videoScopesToggle", "videoAutoTune", "videoMarkAdd",
                   "videoMarkCopy", "videoMarkClear"},
}
# Controls with neither an id nor a data-* hook (form submit buttons today). May only go down.
UNADDRESSABLE_BASELINE = 7
# Raw px in spacing and radius declarations instead of --sc-space-* / --sc-radius-*. May only go down.
RAW_GAP_BASELINE = 145
RAW_RADIUS_BASELINE = 14


class _Controls(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.found = [], []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in {"button", "select"} or (tag == "input" and a.get("type") in _INPUT_CONTROLS):
            pane = next((s for s in reversed(self.stack) if s.endswith("Panel")), "(chrome)")
            self.found.append((pane, a))
        if tag not in _VOID:
            self.stack.append(a.get("id") or tag)

    def handle_endtag(self, tag):
        if self.stack:
            self.stack.pop()


@lru_cache(maxsize=1)
def _controls():
    parser = _Controls()
    parser.feed(HTML)
    return parser.found


@lru_cache(maxsize=1)
def _other_tests():
    return "\n".join(p.read_text(encoding="utf-8", errors="ignore")
                     for p in sorted(ROOT.glob("test_*.py")) if p.name != Path(__file__).name)


@lru_cache(maxsize=1)
def _tokens():
    return frozenset(re.findall(r"[\w-]+", _other_tests()))


def _named(token):
    return token in _tokens()


def _claimed(attrs):
    cid = attrs["id"]
    if _named(cid):
        return True
    keys = [v for k, v in attrs.items() if k.startswith("data-") and v and len(v) > 3]
    if "-" in cid:
        prefix, key = cid.split("-", 1)
        if prefix + "-" in _other_tests():
            return True
        keys.append(key)
    return any(_named(k) for k in keys)


@lru_cache(maxsize=1)
def _unclaimed_by_group():
    groups = defaultdict(set)
    for pane, attrs in _controls():
        if attrs.get("id") and not _claimed(attrs):
            groups[pane].add(attrs["id"])
    return groups


def _groups():
    return sorted({pane for pane, _ in _controls()})


def test_controls_are_discovered_in_every_main_pane():
    groups = set(_groups())
    assert len(_controls()) >= 400, len(_controls())
    assert {"homePanel", "queuePanel", "findPanel", "mediaPanel", "audioPanel", "videoPanel"} <= groups, groups


@pytest.mark.parametrize("group", _groups())
def test_every_control_in_the_group_is_claimed_by_a_test(group):
    new = _unclaimed_by_group().get(group, set()) - UNTESTED.get(group, set())
    assert not new, f"{group}: add an outcome test naming {sorted(new)} (do not extend UNTESTED)"


@pytest.mark.parametrize("group", sorted(UNTESTED))
def test_untested_allowlist_has_no_stale_entries(group):
    stale = UNTESTED[group] - _unclaimed_by_group().get(group, set())
    assert not stale, f"{group}: now tested or removed, drop from UNTESTED: {sorted(stale)}"


def test_every_control_is_addressable():
    bare = [(pane, a.get("class", ""), a.get("type", "")) for pane, a in _controls()
            if not a.get("id") and not any(k.startswith("data-") for k in a)]
    assert len(bare) <= UNADDRESSABLE_BASELINE, f"give new controls an id: {bare}"


def _raw_px(prop):
    values = re.findall(r"(?<![\w-])" + prop + r":\s*([^;}]+)", CSS)
    return [v for v in values if "var(" not in v and re.search(r"\d+px", v)]


def test_raw_px_spacing_never_grows():
    raw = _raw_px("gap")
    assert len(raw) <= RAW_GAP_BASELINE, f"{len(raw)} raw gaps; use --sc-space-*: {raw[-5:]}"


def test_raw_px_radius_never_grows():
    raw = _raw_px("border-radius")
    assert len(raw) <= RAW_RADIUS_BASELINE, f"{len(raw)} raw radii; use --sc-radius-*: {raw[-5:]}"
