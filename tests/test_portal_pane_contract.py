"""Per-pane structure contract for the served web page (#3983, Refs #3254 #3963).

A stray closing tag in Live once closed #dashboard early, so the CSS that hides inactive
panes (``#dashboard[data-room-blade=X] > :not(X)``) stopped matching and every pane
rendered stacked, with Live very long. These checks need no browser.
"""
from __future__ import annotations

from html.parser import HTMLParser

import portal
import portal_page_css

PANES = ("homePanel", "projectsPanel", "queuePanel", "findPanel", "mediaPanel", "audioPanel", "videoPanel", "meshPanel",
         "peoplePanel", "advancedPanel")
TRACKED = {"div", "section", "details", "dialog", "nav", "main", "figure", "ul", "ol", "form", "dl", "select"}

# Always-visible controls checked by the opt-in real-browser pane journey. Keep
# this inventory in the no-browser contract suite so a newly added pane fails
# quickly instead of causing a KeyError in the browser-only test.
BROWSER_ESSENTIALS = {
    "homePanel": ("homeHeading", "playback", "title", "receiver"),
    "projectsPanel": ("projectsHeading", "projectSelect", "projectOpenButton", "projectStatus",
                       "projectSaveChoicesButton"),  # Apply lives in #projectDetails, hidden until a project opens
    "queuePanel": ("queueHeading", "queueAddToolbar", "queue", "clearQueue"),
    "findPanel": ("findHeading", "findInput", "findSubmit"),
    "mediaPanel": ("mediaHeading", "mediaSearch", "mediaTabVideo"),
    "audioPanel": ("audioHeading", "audioVolume", "audioMute"),
    "videoPanel": ("videoHeading", "videoLocalHeading", "videoAdjustmentsHeading", "videoReset"),
    "meshPanel": ("meshTitle", "localLiveHeading", "screensPanelHeading"),
    "peoplePanel": ("peopleHeading",),
    "advancedPanel": ("roomSettingsHeading", "displayName"),
}


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.parent, self.problems = [], {}, []
        self.ancestors, self.ids = {}, []
        self.attrs, self.tags = {}, {}

    def handle_starttag(self, tag, attrs):
        ident = dict(attrs).get("id")
        if ident:
            self.ids.append(ident)
            self.attrs[ident] = dict(attrs)
            self.tags[ident] = tag
            self.parent[ident] = self.stack[-1][1] if self.stack else None
            self.ancestors[ident] = tuple(node for _, node in self.stack if node)
        if tag in TRACKED:
            self.stack.append((tag, ident))

    def handle_endtag(self, tag):
        if tag not in TRACKED:
            return
        if not self.stack or self.stack[-1][0] != tag:
            self.problems.append(f"unbalanced </{tag}> inside {self.stack[-1] if self.stack else None}")
            return
        self.stack.pop()


def _tree() -> _Tree:
    tree = _Tree()
    tree.feed(portal._page().decode("utf-8"))
    return tree


def test_markup_is_balanced_so_browsers_nest_panes_as_written():
    tree = _tree()
    assert tree.problems == []
    assert tree.stack == []


def test_every_pane_is_a_direct_child_of_dashboard():
    tree = _tree()
    for pane in PANES:
        assert pane in tree.parent, f"{pane} is missing from the page"
        assert tree.parent[pane] == "dashboard", f"{pane} sits inside {tree.parent[pane]}, not #dashboard"


def test_every_pane_has_a_visible_semantic_heading_contract():
    tree = _tree()
    nav = room_nav_links(portal._page().decode("utf-8"))
    assert {attrs["href"][1:] for attrs, _, _ in nav} == set(PANES)
    for pane in PANES:
        heading = tree.attrs[pane]["aria-labelledby"]
        attrs = tree.attrs[heading]
        assert pane in tree.ancestors[heading], pane
        assert tree.tags[heading] == "h2", pane
        assert attrs.get("tabindex") == "-1", pane
        assert "hidden" not in attrs and "sr-only" not in attrs.get("class", "").split(), pane
    assert tree.ids.index("queueHeading") < tree.ids.index("queueAddToolbar")


# Required feature inventory: links may cross panes, actual controls must not.
REQUIRED = {
    "homePanel": ("playback", "title", "receiver", "livePoster", "nowArt", "progress",
                  "seek", "elapsed", "duration", "volume", "quickCastCard",
                  "subtitlesDialog", "pictureDialog", "liveDiagnosticsLink", "homeFooter", "glance"),
    "projectsPanel": ("projectCreateForm", "projectCreateName", "projectSelect", "projectOpenButton",
                       "projectRenameForm", "projectSaveButton", "projectSaveChoicesButton",
                       "projectApplyChoicesButton", "projectStatus", "projectDetails"),
    "queuePanel": ("queue", "queueCount", "queueSelectionCount", "clearQueue",
                   "uploadCard", "videoFile", "uploadButton", "uploadProgress",
                   "transferJourney", "transferBytes", "transferRate", "transferEta",
                   "pauseUpload", "cancelUpload", "linkAcquisition", "linkInput",
                   "linkSubmit", "queueTransferSummary", "libraryCopiesPanel"),
    "findPanel": ("findForm", "findInput", "findSubmit", "findResults",
                  "youtubeSearch", "youtubeResultsPanel", "magnetSearch", "smartFindHint",
                  "magnetResultsPanel", "libraries", "libBody"),
    "mediaPanel": ("smartUploadBox", "smartUploadFiles", "smartUploadStart", "smartUploadProgress", "smartUploadStatus",
                   "smartUploadPause", "smartUploadForget", "mediaNodes", "mediaTabVideo", "mediaTabMusic", "mediaTabPictures",
                   "mediaTabOther", "mediaSearch", "mediaList", "mediaMore"),
    "audioPanel": ("audioVolume", "audioMute", "audioTrack", "audioSyncRow", "audioLevels",
                   "audioShaping", "audioShapingGuest", "audioShapingStatus"),
    "videoPanel": ("videoLocalHeading", "videoLocalStats", "videoAdjustmentsHeading", "videoReset", "videoSettingsStatus"),
    "meshPanel": ("meshAvailability", "localLivePanel", "activity", "peers",
                  "meshStreamDiagnostics", "streamHealth", "meshPlaybackActivity", "activityLog",
                  "healthThroughput", "healthLatency", "healthDecoder", "healthSegments", "healthRecoveries",
                  "networkActivity", "netMap", "netMachines", "meshDetails",
                  "meshTargets", "meshNodes", "meshAcquisitions", "screensPanel",
                  "screensPanelHeading", "screensCount", "screensList", "screensMsg"),
    "peoplePanel": ("people", "peopleEmpty", "roomRecentBox", "roomRecent", "roomSurvey"),
    "advancedPanel": ("nameForm", "displayName", "roomNameForm", "musicAutogain",
                      "hostStorageReadout", "hostReceiversPanel", "hostReceiverForm"),
}


def test_each_pane_owns_every_required_feature_and_no_other_panes():
    tree = _tree()
    assert len(tree.ids) == len(set(tree.ids)), "duplicate DOM IDs"
    for pane, features in REQUIRED.items():
        for feature in features:
            assert feature in tree.ancestors, f"{pane} lost {feature}"
            owners = [p for p in tree.ancestors[feature] if p in PANES]
            assert owners == [pane], f"{feature}: expected {pane}, got {owners}"
        for other in PANES:
            assert pane not in tree.ancestors[other], f"{other} nested in {pane}"
    for ident, ancestors in tree.ancestors.items():
        assert sum(pane in ancestors for pane in PANES) <= 1, ident


def test_browser_essentials_cover_every_pane_and_exist_in_their_owner():
    missing = sorted(set(PANES) - set(BROWSER_ESSENTIALS))
    stale = sorted(set(BROWSER_ESSENTIALS) - set(PANES))
    assert not missing and not stale, f"browser essentials differ from panes: missing={missing}, stale={stale}"
    tree = _tree()
    for pane, identifiers in BROWSER_ESSENTIALS.items():
        for identifier in identifiers:
            assert identifier in tree.ancestors, f"{pane} lost browser essential {identifier}"
            owners = [owner for owner in tree.ancestors[identifier] if owner in PANES]
            assert owners == [pane], f"{identifier}: expected {pane}, got {owners}"


class _RoomNav(HTMLParser):
    """Read anchor attributes and text without depending on decorative markup."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.current = None
        self.nav_depth = 0
        self.nav_count = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "nav":
            if self.nav_depth:
                self.nav_depth += 1
            elif attrs.get("aria-label") == "Jump to room section":
                self.nav_depth = 1
                self.nav_count += 1
        elif self.nav_depth and tag == "a":
            assert self.current is None, "nested navigation anchors"
            self.current = (attrs, [], [])
        elif self.current is not None and tag == "svg":
            self.current[2].append(attrs)

    def handle_data(self, data):
        if self.current is not None:
            self.current[1].append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.current is not None:
            attrs, fragments, icons = self.current
            self.links.append((attrs, " ".join("".join(fragments).split()), icons))
            self.current = None
        elif tag == "nav" and self.nav_depth:
            self.nav_depth -= 1


def room_nav_links(page):
    parser = _RoomNav()
    parser.feed(page)
    parser.close()
    assert parser.nav_count == 1, "exactly one primary room navigation"
    assert parser.nav_depth == 0 and parser.current is None
    return parser.links


def test_nav_has_one_link_per_pane_in_owner_order():
    links = room_nav_links(portal._page().decode("utf-8"))
    expected = [
        ("homePanel", "Live"), ("queuePanel", "Queue"), ("findPanel", "Find"), ("mediaPanel", "Media"),
        ("audioPanel", "Audio"), ("videoPanel", "Video"), ("peoplePanel", "Room"), ("meshPanel", "Mesh"),
        ("projectsPanel", "Projects"),
        ("advancedPanel", "Settings"),
    ]
    assert {target for target, _ in expected} == set(PANES)
    assert [(attrs.get("href"), label) for attrs, label, _ in links] == [
        ("#" + target, label) for target, label in expected
    ]
    for attrs, label, icons in links:
        assert "hidden" not in attrs, label
        assert attrs.get("aria-label", label) == label
        for icon in icons:
            assert icon.get("aria-hidden") == "true", label
            assert icon.get("focusable") == "false", label


def test_nav_parser_ignores_decorative_markup_and_preserves_labels():
    markup = ('<nav aria-label="Other"><a href="#wrong">Other</a></nav>'
              '<nav aria-label="Jump to room section">'
              '<a href="#meshPanel" id="meshNavLink">'
              '<svg focusable="false" aria-hidden="true"><path d="M0 0"/></svg> Mesh </a>'
              '<a href="#advancedPanel"><span>Settings</span></a></nav>')
    links = room_nav_links(markup)
    assert [(attrs["href"], label) for attrs, label, _ in links] == [
        ("#meshPanel", "Mesh"), ("#advancedPanel", "Settings")]
    assert links[0][0]["id"] == "meshNavLink"
    assert links[0][2][0]["aria-hidden"] == "true"
    assert links[1][2] == []


def test_css_shows_exactly_one_pane_per_route_and_home_by_default():
    css = portal_page_css.CSS
    for pane in PANES:
        assert f'#dashboard[data-room-blade="{pane}"]>:not(nav):not(#errorDash):not(#{pane})' in css
    assert "#dashboard:not([data-room-blade])>:not(nav):not(#errorDash):not(#homePanel){display:none!important}" in css
    assert '#dashboard[data-room-blade="advancedPanel"]>:not(nav):not(#errorDash):not(#advancedPanel){display:none!important}' in css
    assert "#dashboard#dashboard#dashboard[data-room-blade=" not in css


def test_live_preview_height_is_bounded_and_collapses_without_artwork():
    css = portal_page_css.CSS
    assert "#playback .np-overview #livePoster,#playback .np-overview #nowArt{max-height:150px" in css
    assert "#playback .np-overview:not(:has(#livePoster:not([hidden]),#nowArt:not([hidden])))" in css


def test_live_preview_and_transport_precede_secondary_cards():
    page = portal._page().decode("utf-8")
    home = page[page.index('id="homePanel"'):page.index('id="queuePanel"')]
    order = [home.index(x) for x in ('id="quickCastCard"', 'id="livePoster"', 'class="actions np-transport"', 'id="glance"')]
    assert order == sorted(order)
    assert 'id="queue"' not in home and 'id="selectVisibleQueue"' not in home
