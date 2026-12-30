"""The product tagline is an owner-controlled branding contract."""
from html.parser import HTMLParser
from pathlib import Path

import pytest

import portal
import smoothcast_assets
import ui_tokens

ROOT = Path(__file__).resolve().parents[1]
TAGLINE = "Media, Automatically"
MASTHEAD = TAGLINE  # masthead reads "SmoothCast - Media, Automatically"


def test_canonical_tagline_in_splash_and_web_room():
    assert smoothcast_assets.TAGLINE == TAGLINE
    assert f"<strong>SmoothCast</strong><span>{TAGLINE}</span>" in portal._HTML
    assert f'<span class="site-tagline">{MASTHEAD}</span>' in portal._HTML
    page = portal._page().decode("utf-8")
    header = page.split('id="appBar"', 1)[1].split("</header>", 1)[0]
    main = page.split("<main>", 1)[1].split("</main>", 1)[0]
    assert header.count(f'<span class="site-tagline">{MASTHEAD}</span>') == 1
    assert header.index('<h1>SmoothCast</h1>') < header.index('class="site-tagline"')
    assert 'id="scVersion"' not in page and 'data-build=' in header
    assert 'class="site-tagline"' not in main
    assert MASTHEAD not in main
    assert page.count('class="site-tagline"') == 1
    assert "Media Engineered Beautifully - Automatically" not in page
    assert "__SC_TAGLINE__" not in portal._HTML
    assert "Cast beautifully" not in portal._HTML


def test_canonical_tagline_in_product_documentation():
    for path in ("README.md", "docs/PRODUCT.md", "docs/VISION.md",
                 "docs/SmoothCast_Manual.md"):
        assert TAGLINE in (ROOT / path).read_text(encoding="utf-8"), path


class _Document(HTMLParser):
    """Small offline DOM index: element order, attributes, ancestry and text."""
    VOID = set("area base br col embed hr img input link meta param source track wbr".split())

    def __init__(self, html):
        super().__init__()
        self.nodes = []
        self.stack = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        parent = self.stack[-1] if self.stack else None
        index = len(self.nodes)
        node = {"tag": tag, "attrs": dict(attrs), "parent": parent, "children": [], "text": ""}
        self.nodes.append(node)
        if parent is not None:
            self.nodes[parent]["children"].append(index)
        if tag not in self.VOID:
            self.stack.append(index)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for pos in range(len(self.stack) - 1, -1, -1):
            if self.nodes[self.stack[pos]]["tag"] == tag:
                del self.stack[pos:]
                break

    def handle_data(self, data):
        if self.stack:
            self.nodes[self.stack[-1]]["text"] += data

    def one(self, **attrs):
        found = [i for i, n in enumerate(self.nodes)
                 if all(n["attrs"].get(k) == v for k, v in attrs.items())]
        assert len(found) == 1, attrs
        return found[0]

    def ancestors(self, index):
        while self.nodes[index]["parent"] is not None:
            index = self.nodes[index]["parent"]
            yield index


def _assert_masthead_and_pane_contract(html):
    doc = _Document(html)
    masthead = doc.one(id="appBar")
    logo = doc.one(id="homeLogo")
    taglines = [i for i, node in enumerate(doc.nodes)
                if "site-tagline" in (node["attrs"].get("class") or "").split()]
    assert len(taglines) == 1, "one persistent tagline"
    tagline = taglines[0]
    node = doc.nodes[tagline]
    assert node["text"].strip() == MASTHEAD, "exact tagline"
    assert masthead in doc.ancestors(tagline), "tagline belongs in masthead"
    brand = node["parent"]
    assert brand == doc.nodes[logo]["parent"], "tagline shares logo group"
    siblings = doc.nodes[brand]["children"]
    assert siblings.index(logo) < siblings.index(tagline), "tagline follows logo"
    wordmark = siblings[siblings.index(tagline) - 1]
    assert any(doc.nodes[i]["tag"] == "h1" and doc.nodes[i]["text"].strip() == "SmoothCast"
               for i in doc.nodes[wordmark]["children"]), "unchanged wordmark"
    assert "hidden" not in node["attrs"], "visible tagline"

    verified = set()
    for item in ui_tokens.ROOM_SECTIONS:
        if not item.get("web") or item.get("web_nav", True) is False:
            continue
        pane = doc.one(id=item["web"])
        panel = doc.nodes[pane]
        heading_id = panel["attrs"].get("aria-labelledby")
        assert heading_id, f'{item["web"]}: accessible pane title'
        heading = doc.one(id=heading_id)
        title = doc.nodes[heading]
        assert title["tag"] == "h2" and title["text"].strip(), heading_id
        assert "pane-title" in (title["attrs"].get("class") or "").split(), heading_id
        assert pane in doc.ancestors(heading), heading_id
        # Every ancestor from pane to title must be the first child. The Live
        # room identity prefix is the sole intentional pre-title sibling.
        current = heading
        while current != pane:
            element = doc.nodes[current]
            assert "hidden" not in element["attrs"], heading_id
            assert "sr-only" not in (element["attrs"].get("class") or "").split(), heading_id
            parent = element["parent"]
            children = doc.nodes[parent]["children"]
            before = children[:children.index(current)]
            assert all(item["web"] == "homePanel" and
                       doc.nodes[i]["attrs"].get("id") == "roomIdentityPrefix"
                       for i in before), f'{item["web"]}: pane title must lead'
            current = parent
        verified.add(item["web"])
    return verified


@pytest.fixture(scope="module")
def assembled_page():
    return portal._page().decode("utf-8")


def test_every_catalogued_pane_is_title_first_and_tagline_lives_in_masthead(assembled_page):
    verified = _assert_masthead_and_pane_contract(assembled_page)
    assert verified == {item["web"] for item in ui_tokens.ROOM_SECTIONS
                        if item.get("web") and item.get("web_nav", True) is not False}
    assert {"homePanel", "queuePanel", "mediaPanel", "audioPanel", "videoPanel",
            "peoplePanel", "findPanel", "meshPanel", "advancedPanel"} <= verified


@pytest.mark.parametrize(("old", "replacement", "reason"), [
    ('<span class="site-tagline">Media, Automatically</span>',
     '<span class="site-tagline">Media, Automatically</span>'
     '<span class="extra site-tagline">Media, Automatically</span>', "one persistent tagline"),
    ('<span class="site-tagline">Media, Automatically</span>',
     '<span class="site-tagline" hidden>Media, Automatically</span>', "visible tagline"),
    ('<span class="site-tagline">Media, Automatically</span>',
     '<span class="site-tagline">Media Automatically</span>', "exact tagline"),
    ('<section id="queuePanel" aria-labelledby="queueHeading">',
     '<section id="queuePanel" aria-labelledby="queueHeading"><button>Before title</button>',
     "pane title must lead"),
    ('<h2 id="queueHeading" class="pane-title"',
     '<h2 id="queueHeading" class="pane-title sr-only"', "queueHeading"),
    ('<section id="queuePanel" aria-labelledby="queueHeading">',
     '<section id="queuePanel" aria-labelledby="homeHeading">', "homeHeading"),
])
def test_layout_guard_rejects_known_regressions(assembled_page, old, replacement, reason):
    assert old in assembled_page
    broken = assembled_page.replace(old, replacement, 1)
    with pytest.raises(AssertionError, match=reason):
        _assert_masthead_and_pane_contract(broken)


def test_layout_guard_rejects_tagline_moved_back_into_main(assembled_page):
    tag = '<span class="site-tagline">Media, Automatically</span>'
    assert assembled_page.count(tag) == 1
    broken = assembled_page.replace(tag, "", 1).replace("<main>", "<main>" + tag, 1)
    with pytest.raises(AssertionError, match="tagline belongs in masthead"):
        _assert_masthead_and_pane_contract(broken)


def test_layout_guard_rejects_new_catalogued_pane_without_title(assembled_page, monkeypatch):
    monkeypatch.setattr(ui_tokens, "ROOM_SECTIONS", (*ui_tokens.ROOM_SECTIONS,
                        {"key": "future", "web": "futurePanel"}))
    broken = assembled_page.replace('<section id="queuePanel"',
                                    '<section id="futurePanel"></section><section id="queuePanel"', 1)
    with pytest.raises(AssertionError, match="futurePanel: accessible pane title"):
        _assert_masthead_and_pane_contract(broken)


def test_every_navigation_pane_is_title_first_and_masthead_is_unique(assembled_page):
    verified = _assert_masthead_and_pane_contract(assembled_page)
    assert "homePanel" in verified


@pytest.mark.parametrize("mutation", ["duplicate", "misplaced", "pre-title"])
def test_room_structure_oracle_rejects_regressions(mutation, assembled_page):
    page = assembled_page
    tagline = f'<span class="site-tagline">{MASTHEAD}</span>'
    if mutation == "duplicate":
        changed = page.replace(tagline, tagline + tagline, 1)
    elif mutation == "misplaced":
        changed = page.replace(tagline, "", 1).replace("<main>", "<main>" + tagline, 1)
    else:
        marker = '<section id="queuePanel" aria-labelledby="queueHeading">'
        changed = page.replace(marker, marker + "<button>Unexpected control</button>", 1)
    assert changed != page
    with pytest.raises(AssertionError):
        _assert_masthead_and_pane_contract(changed)


def test_extracted_layout_occurs_once_after_identity_typography():
    from portal_page_finish_css import CSS as finish
    from portal_pane_identity_css import CSS as identity
    from portal_pane_layout_css import CSS as layout

    assert identity.endswith(layout) and identity.count(layout) == 1
    assert finish.count(identity) == 1
    assert identity.index("font-weight:850") < identity.index(".brand-text{flex-shrink:0}")
    assert layout.index("@media(max-width:760px)") < layout.index("@media(prefers-contrast:more)")


def test_wordmark_group_may_shrink_on_phones_so_the_tagline_cannot_widen_the_page():
    import portal_pane_layout_css as layout
    css = layout.CSS.replace(" ", "")
    assert "@media(max-width:560px){#appBar.brand-text{flex-shrink:1;min-width:0}}" in css



def test_room_receiver_dialog_and_desktop_wordmark_layout_contract(assembled_page):
    from portal_page_finish_css import CSS as finish
    from portal_receiver_chip import CSS as chooser, SCRIPT as script

    assert '#receiverDialog{position:fixed;inset:0;margin:auto;' in chooser
    assert '#receiverDialog::backdrop{background:var(--scrim)}' in chooser
    assert 'overflow-wrap:anywhere' in chooser
    assert 'dialog.showModal()' in script and 'bar.after(dialog,banner)' in script
    assert 'aria-haspopup","dialog"' in script and 'aria-labelledby","receiverDialogHeading"' in script
    assert chooser in finish and script in assembled_page
    assert '#receiverMenu{position:absolute' not in finish
    slim = finish.split('@media(min-width:761px){')
    assert any('font-size:clamp(1.8rem,3.2vw,2.9rem)' in block.split('/*', 1)[0]
               for block in slim[1:])


def test_masthead_tagline_uses_shared_separator_spacing_and_desktop_optical_offset(assembled_page):
    from portal_page_finish_css import CSS as finish
    from portal_pane_layout_css import CSS as layout

    assert '#appBar .brand{--masthead-brand-gap:var(--sc-space-md);gap:var(--masthead-brand-gap)}' in finish
    assert '#appBar .brand{--masthead-brand-gap:var(--sc-space-sm)}' in finish
    assert '#appBar .brand{--masthead-brand-gap:6px}' in finish
    assert 'display:flex;align-items:baseline;gap:var(--masthead-brand-gap);margin-inline-start:0' in layout
    assert '#appBar .site-tagline::before{content:"-";flex:none}' in layout
    assert '@media(min-width:761px){#appBar .site-tagline{position:relative;top:.2em}}' in layout
    assert '#appBar .site-tagline::before{content:"- "' not in finish
    import ui_scale
    assert ui_scale.snap_css(layout) in assembled_page  # served on the one page scale (#9854)


def test_owner_navigation_order_has_find_third_in_assembled_room(assembled_page):
    doc = _Document(assembled_page)
    nav = doc.one(**{"aria-label": "Jump to room section"})
    links = [doc.nodes[i]["attrs"] for i in doc.nodes[nav]["children"]
             if doc.nodes[i]["tag"] == "a"]
    assert [(link["href"], link["aria-label"]) for link in links] == [
        ("#homePanel", "Live"), ("#queuePanel", "Queue"), ("#findPanel", "Find"),
        ("#mediaPanel", "Media"), ("#audioPanel", "Audio"), ("#videoPanel", "Video"),
        ("#peoplePanel", "Room"), ("#meshPanel", "Mesh"), ("#projectsPanel", "Projects"),
        ("#advancedPanel", "Settings"),
    ]
    assert all(link["title"] == link["aria-label"] for link in links)
    for link in links:
        doc.one(id=link["href"][1:])


# Category coverage: semantic roles are independent of palette values.
# The owner-controlled words remain a separate acceptance oracle.
@pytest.mark.parametrize("category,surfaces", [
    ("wordmark", (("scBoot", "strong", "SmoothCast"), ("appBar", "h1", "SmoothCast"))),
    ("tagline", (("scBoot", "span", TAGLINE), ("appBar", "span", MASTHEAD))),
])
def test_brand_text_category_in_every_room_surface(assembled_page, category, surfaces):
    doc = _Document(assembled_page)
    for scope, tag, expected in surfaces:
        parent = doc.one(id=scope)
        found = [i for i, node in enumerate(doc.nodes)
                 if node["tag"] == tag and node["text"].strip() == expected
                 and parent in doc.ancestors(i)]
        assert len(found) == 1, (category, scope, expected)
        assert "hidden" not in doc.nodes[found[0]]["attrs"], (category, scope)


@pytest.mark.parametrize("scope,instances", [
    ("room", ("scBrand", "scBoot", "scIdle")),
    ("screen", ("scScreenJoin", "scScreenStart")),
])
def test_brand_mark_category_uses_canonical_artwork(assembled_page, scope, instances):
    from portal_screen_page import screen_page
    page = assembled_page if scope == "room" else screen_page().decode()
    for name in instances:
        assert page.count(smoothcast_assets.brand_svg(name)) == 1, (scope, name)


@pytest.mark.parametrize("role,token", [
    ("wordmark fill", "scene_wordmark"), ("wordmark halo", "scene_wordmark_halo"),
])
def test_splash_brand_tokens_are_fixed_registered_roles(assembled_page, role, token):
    import design_tokens as dt
    meta = dt.token_registry()[token]
    assert meta["group"] == "scene" and meta["scope"] == "fixed", role
    assert meta["values"]["dark"] == meta["values"]["light"], role
    assert meta["forced_colors"] is not None, role
    css_name = token.replace("_", "-")
    assert f"var(--{css_name})" in assembled_page
    assert f"--{css_name}:" in assembled_page
    for palette in dt.SCHEMES.values():
        assert dt.contrast_ratio(palette[token], palette["scene_bg"]) >= 4.5, role


def _assert_splash_palette_contract(css):
    import re
    # Test the semantic binding, not a colour literal or a screenshot alone.
    rules = re.findall(r"#scBoot>strong\s*\{([^{}]*)\}", css)
    base = [rule for rule in rules if "sc-splash-breathe" in rule]
    assert len(base) == 1, "one base wordmark rule"
    assert "color:var(--scene-wordmark)" in base[0], "wordmark fill role"
    assert "text-shadow:0 0 1px var(--scene-wordmark-halo)" in base[0], "wordmark halo role"
    assert "#scBoot>span{color:var(--scene-wordmark)}" in css, "tagline role"
    sweep = [rule for rule in rules if "sc-splash-sweep" in rule]
    assert len(sweep) == 1 and "var(--scene-wordmark-halo)" in sweep[0], "animated halo role"


@pytest.mark.parametrize("mutation", [None, "fill", "halo", "tagline", "sweep"])
def test_splash_brand_category_rejects_wrong_token_bindings(mutation):
    from portal_page_live_css import LIVE_CSS
    if mutation is None:
        _assert_splash_palette_contract(LIVE_CSS)
        return
    substitutions = {
        "fill": ("#scBoot>strong{color:var(--scene-wordmark)", "#scBoot>strong{color:var(--text)"),
        "halo": ("text-shadow:0 0 1px var(--scene-wordmark-halo)", "text-shadow:0 0 1px var(--room-glow)"),
        "tagline": ("#scBoot>span{color:var(--scene-wordmark)}", "#scBoot>span{color:var(--text)}"),
        "sweep": ("filter:drop-shadow(0 0 2px var(--scene-wordmark-halo)) drop-shadow(0 0 10px var(--scene-wordmark-halo))",
                  "filter:drop-shadow(0 0 10px var(--room-glow))"),
    }
    old, wrong = substitutions[mutation]
    assert old in LIVE_CSS
    with pytest.raises(AssertionError):
        _assert_splash_palette_contract(LIVE_CSS.replace(old, wrong, 1))

def test_media_primary_actions_reuse_the_app_wide_entry_component():
    from portal_pool_panel import panel_html
    from portal_pool_style import STYLE
    from portal_page_finish_css import CSS

    html = panel_html()
    import re
    from html.parser import HTMLParser

    class Controls(HTMLParser):
        def __init__(self):
            super().__init__()
            self.rows = {}

        def handle_starttag(self, tag, attrs):
            row = dict(attrs)
            if row.get("id"):
                self.rows[row["id"]] = row
            if row.get("class") == "media-upload-trigger":
                self.rows["uploadTrigger"] = row

    controls = Controls()
    controls.feed(html.split("<script>", 1)[0])
    primary = {"uploadTrigger", "smartUploadStart", "smartShareOpen", "smartShareImport",
               "mediaBrowseFolders", "mediaTabVideo"}
    secondary = {"smartUploadPause", "smartUploadForget", "smartShareImportPause",
                 "mediaMore", "mediaTabMusic", "mediaTabPictures", "mediaTabOther"}
    assert all(controls.rows[key].get("data-entry-action") == "true" for key in primary)
    assert all("data-entry-action" not in controls.rows[key] for key in secondary)
    shared = re.search(r"#dashboard :is\(\[data-entry-action\][^\n]+\{([^}]+)\}", CSS)
    assert shared and "var(--entry-fill)" in shared.group(1)
    assert "border:2px solid var(--entry-outline)" in shared.group(1)
    assert "var(--entry-text)" in shared.group(1)
    assert "--entry-fill" not in STYLE and "--entry-outline" not in STYLE
    assert 'button[aria-selected="true"]{background:' not in STYLE


def test_live_unified_surface_retains_all_identity_and_preview_features(assembled_page):
    doc = _Document(assembled_page)
    surface = doc.one(**{"class": "np-overview"})
    description = doc.one(**{"class": "np-description"})
    assert doc.nodes[description]["parent"] == surface
    for identity in ("title", "nowSummary", "nowTech", "nowFilename", "nowApp",
                     "receiver", "nowDetails", "nowLinks", "idleHint"):
        assert description in doc.ancestors(doc.one(id=identity)), identity
    for identity in ("livePoster", "nowArt"):
        assert doc.nodes[doc.one(id=identity)]["parent"] == surface, identity
    # The queued-playback disclosure lives in the strip below the controls (#9392).
    assert doc.nodes[doc.one(id="localPreview")]["parent"] == doc.one(id="livePlaybackExtras")
    assert surface not in doc.ancestors(doc.one(id="localPreview"))
    assert doc.one(**{"class": "np-control-deck"}) < doc.one(id="localPreview") < doc.one(id="npFine")
    assert doc.one(id="localPreview") in doc.ancestors(doc.one(id="localPreviewVideo"))
    timeline = doc.one(**{"class": "np-timeline"})
    assert surface not in doc.ancestors(timeline)
    assert surface < timeline
    for identity in ("timelineStart", "elapsed", "duration", "seek"):
        assert timeline in doc.ancestors(doc.one(id=identity)), identity


# Independent owner-approved inventory: never discover membership by asking
# for the very styling hook whose accidental removal we need to detect.
_LIVE_ACTION_GROUPS = (
    # Owner order: Add to Up Next precedes the TV destination (#9406).
    ("quickCastCard", "id", ("uploadCastNow", "openLocalNow", "homeAddToggle",
                             "homeChooseScreen", "identifyExternal", "liveLinkGo")),
    ("actions np-transport", "data-action", ("previous", "play_pause", "stop", "next")),
    ("actions np-skip", "id", ("seekBackTen", "seekForwardTen")),
    ("actions np-secondary", "id", ("pictureOpen",)),
    ("np-audio", "id", ("toggleMute",)),  # in view beside the volume slider (#9539)
)
_LIVE_BUTTON_PALETTE = {
    "entry_fill": "#24E3ED", "entry_fill_end": "#50ADFF",
    "entry_text": "#071B2D", "button_disabled": "#285D8C",
    "button_disabled_text": "#F4F7FB",
}


def _assert_live_action_membership(html):
    doc = _Document(html)
    for group, key, expected in _LIVE_ACTION_GROUPS:
        scope = doc.one(**{"class": group}) if group.startswith(("actions ", "np-")) else doc.one(id=group)
        controls = [node["attrs"] for i, node in enumerate(doc.nodes)
                    if node["tag"] in ("button", "a") and scope in doc.ancestors(i)]
        assert tuple(row.get(key) for row in controls) == expected, f"{group}: inventory"
        for row in controls:
            assert row.get("data-entry-action") == "true", f'{row[key]}: missing canonical action hook'
            if group == "actions np-transport":
                assert "secondary" not in (row.get("class") or "").split(), f'{row[key]}: secondary role'
                assert row.get("data-entry-paint") == "persistent", f'{row[key]}: persistent primary paint'
            else:
                assert "data-entry-paint" not in row, f'{row[key]}: unexpected persistent paint'
    subtitles = doc.nodes[doc.one(id="subtitlesOpen")]["attrs"]
    assert subtitles.get("data-entry-action") == "true", "subtitlesOpen: missing canonical action hook"
    assert "disabled" in doc.nodes[doc.one(id="identifyExternal")]["attrs"], "ID unavailable initially"
    persistent = [node["attrs"].get("data-action") for node in doc.nodes
                  if "data-entry-paint" in node["attrs"]]
    assert persistent == ["previous", "play_pause", "stop", "next"], "persistent primary inventory"


def _assert_live_button_palette(palette):
    for role, expected in _LIVE_BUTTON_PALETTE.items():
        assert palette[role] == expected, f"{role}: owner-approved colour"


def test_live_action_category_inventory_including_unavailable_and_disclosed_controls(assembled_page):
    _assert_live_action_membership(assembled_page)


@pytest.mark.parametrize(("old", "replacement", "reason"), [
    ('id="identifyExternal" data-entry-action="true"', 'id="identifyExternal"', "identifyExternal"),
    ('data-entry-action="true" data-action="previous"', 'data-action="previous"', "previous"),
    ('data-entry-action="true" id="seekBackTen"', 'id="seekBackTen"', "seekBackTen"),
    ('id="subtitlesOpen" data-entry-action="true"', 'id="subtitlesOpen"', "subtitlesOpen"),
])
def test_live_category_guard_rejects_missing_style_hooks(assembled_page, old, replacement, reason):
    assert old in assembled_page
    with pytest.raises(AssertionError, match=reason):
        _assert_live_action_membership(assembled_page.replace(old, replacement, 1))


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_live_button_category_pins_approved_enabled_and_disabled_colours(scheme):
    import design_tokens as dt

    _assert_live_button_palette(dt.SCHEMES[scheme])


@pytest.mark.parametrize(("role", "wrong"), [
    ("entry_fill", "#38B86B"),
    ("entry_fill_end", "#38B86B"),
    ("button_disabled", "#555555"),
    ("button_disabled_text", "#40566B"),
])
def test_live_palette_guard_rejects_common_mode_and_disabled_drift(role, wrong):
    import design_tokens as dt

    palette = dict(dt.SCHEMES["dark"], **{role: wrong})
    with pytest.raises(AssertionError, match=role):
        _assert_live_button_palette(palette)


@pytest.mark.parametrize(("role", "original", "changed"), [
    ("entry-fill", "#24E3ED", "#25E3ED"),
    ("entry-fill-end", "#50ADFF", "#51ADFF"),
    ("button-disabled", "#285D8C", "#315D90"),
    ("button-disabled-text", "#F4F7FB", "#F5F7FB"),
])
def test_button_palette_changes_executable_build_but_not_pane_content(monkeypatch, role, original, changed):
    """A branding-only update must reload assets, without a structural pane splash."""
    import portal_pane_builds

    template = portal._page_template()
    old_build = portal.page_build.__wrapped__()
    old_panes = portal_pane_builds.pane_builds.__wrapped__()
    declaration = f"--{role}:{original};"
    assert declaration in template, role
    replacement = template.replace(declaration, f"--{role}:{changed};")
    # Simulate a new immutable assembled document, bypassing the per-process
    # caches as a newly started generation would. No production files change.
    monkeypatch.setattr(portal, "_HTML_BUILT", replacement)
    new_build = portal.page_build.__wrapped__()
    assert new_build.rsplit("-", 1)[0] == old_build.rsplit("-", 1)[0]
    assert new_build.rsplit("-", 1)[1] != old_build.rsplit("-", 1)[1], role
    assert not portal._same_page_build(old_build, new_build), role
    assert portal_pane_builds.pane_builds.__wrapped__() == old_panes, role

@pytest.mark.parametrize("action", ["previous", "play_pause", "next", "stop"])
def test_transport_category_rejects_conflicting_secondary_role(assembled_page, action):
    original = f'<button data-entry-action="true" data-action="{action}"'
    assert original in assembled_page
    wrong = original.replace('data-action=', 'class="secondary" data-action=')
    with pytest.raises(AssertionError, match=f"{action}: secondary role"):
        _assert_live_action_membership(assembled_page.replace(original, wrong, 1))

def _assert_transport_layout_does_not_own_primary_paint(css):
    import re

    # Inspect the generated stylesheet, not source files. Only geometry and
    # icon pseudo-elements belong to a transport-specific selector.
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    paint_properties = {"background", "background-color", "background-image", "color",
                        "border", "border-color", "border-width", "border-radius",
                        "box-shadow", "font-weight", "font-size", "font-family", "font", "filter", "opacity"}
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        transport = ".np-transport" in selector or ('[data-action="play_pause"]' in selector
                                                   and "#playback" in selector)
        if not transport or "::before" in selector:
            continue
        properties = set(re.findall(r"(?:^|;)\s*([\w-]+)\s*:", body))
        conflict = properties & paint_properties
        assert not conflict, f"transport paint override: {selector.strip()}: {sorted(conflict)}"


def test_transport_scoped_css_is_geometry_only():
    from portal_page_css import CSS

    _assert_transport_layout_does_not_own_primary_paint(CSS)


@pytest.mark.parametrize("declaration", ["box-shadow:none", "border-radius:4px", "background:green",
                                         "font-size:.8rem", "font-weight:650", "font-family:serif"])
def test_transport_paint_guard_rejects_legacy_override(declaration):
    from portal_page_css import CSS

    with pytest.raises(AssertionError, match="transport paint override"):
        _assert_transport_layout_does_not_own_primary_paint(
            CSS + "#dashboard #playback .np-transport button{" + declaration + "}")

@pytest.mark.parametrize("action", ["previous", "play_pause", "next", "stop"])
def test_transport_primary_paint_cannot_be_removed(assembled_page, action):
    original = f'data-action="{action}" data-entry-paint="persistent"'
    assert original in assembled_page
    with pytest.raises(AssertionError, match=f"{action}: persistent primary paint"):
        _assert_live_action_membership(assembled_page.replace(original, f'data-action="{action}"', 1))


def test_identify_cannot_acquire_persistent_primary_paint(assembled_page):
    wrong = assembled_page.replace('id="identifyExternal"', 'id="identifyExternal" data-entry-paint="persistent"', 1)
    with pytest.raises(AssertionError, match="identifyExternal: unexpected persistent paint"):
        _assert_live_action_membership(wrong)


def test_shared_disabled_paint_excludes_persistent_primary_role():
    from portal_page_finish_css import CSS

    import re

    # Both ordinary and enhanced-contrast disabled paint must exclude the
    # persistent role; the shared component still owns its actual colours.
    dim_rules = [selector for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", CSS)
                 if "[data-entry-action]" in selector and "background:var(--button-disabled)" in body]
    assert len(dim_rules) == 2
    for selector in dim_rules:
        assert selector.count(':not([data-entry-paint="persistent"])') == 2, selector


def test_shared_blue_button_typography_pins_owner_approved_scale():
    from portal_page_finish_css import CSS

    import re

    rules = [(selector, body) for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", CSS)
             if "[data-entry-action]" in selector]
    primary = [body for _, body in rules if "background:linear-gradient(135deg,var(--entry-fill)" in body]
    assert len(primary) == 1
    assert "font-weight:800;" in primary[0] and "font-size:1.0625rem;" in primary[0]
    assert "font-family:" not in primary[0], "retain inherited app typeface"
    sizes = [body for _, body in rules if "font-size:" in body]
    assert len(sizes) == 3
    assert sum("font-size:1rem;" in body for body in sizes) == 2


def _assert_masthead_height_authority(css):
    import re
    from portal_pane_layout_css import MASTHEAD_HEIGHT_CSS

    # Check the assembled sheet, including modules appended after the
    # finish layer. A new declaration anywhere else is a category failure.
    clean = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    assert clean.count(MASTHEAD_HEIGHT_CSS) == 1, "canonical height block"
    assert not re.search(r"--bar-h\s*:", clean.replace(MASTHEAD_HEIGHT_CSS, "")), "competing height declaration"
    assert re.findall(r"--bar-h\s*:\s*(\d+px)", MASTHEAD_HEIGHT_CSS) == [
        "92px", "92px", "76px", "112px", "112px", "100px"], "owner height inventory"
    assert "@media(max-width:960px)" in MASTHEAD_HEIGHT_CSS
    assert "@media(max-width:760px)" in MASTHEAD_HEIGHT_CSS
    assert "@media(max-width:560px)" in MASTHEAD_HEIGHT_CSS
    # Prevent directly overriding the actual element instead of the token.
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", clean):
        selectors = [part.strip() for part in selector.split(",")]
        if any(part in {"#appBar", "header.app-bar", ".app-bar", "header", "header#appBar"}
               for part in selectors):
            heights = re.findall(r"(?:^|;)\s*((?:min-|max-)?height|(?:min-|max-)?block-size)\s*:\s*([^;]+)", body)
            assert all(name == "height" and value.strip() == "var(--bar-h)"
                       for name, value in heights), "direct masthead height override"


def test_assembled_masthead_height_has_one_authority(assembled_page):
    css = assembled_page.split("<style>", 1)[1].split("</style>", 1)[0]
    _assert_masthead_height_authority(css)


@pytest.mark.parametrize("override,reason", [
    (":root{--bar-h:92px}", "competing height declaration"),
    (":root:has(#appBar){--bar-h:92px}", "competing height declaration"),
    ("@media(min-width:1100px){:root:has(#appBar){--bar-h:72px}}", "competing height declaration"),
    ("#appBar{height:92px}", "direct masthead height override"),
    ("header.app-bar{min-height:92px}", "direct masthead height override"),
    ("#appBar{block-size:92px}", "direct masthead height override"),
])
def test_masthead_height_regression_mutations_are_rejected(assembled_page, override, reason):
    css = assembled_page.split("<style>", 1)[1].split("</style>", 1)[0]
    with pytest.raises(AssertionError, match=reason):
        _assert_masthead_height_authority(css + "\n" + override)
