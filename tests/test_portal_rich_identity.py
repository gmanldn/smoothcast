"""Rich identity and orientation-aware artwork without new playback authority."""
from __future__ import annotations

import js_slice
import io
import os
import shutil
import subprocess

import pytest
import portal_page_js


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_rich_identity_preserves_evidence_and_reconciles_without_replacing_badges():
    source = portal_page_js.JS
    title = js_slice.functions(source, "nowPlayingTitle")
    helper = js_slice.functions(source, "renderNowIdentity")
    harness = r"""
const assert=require("node:assert/strict");
const els={};const $=id=>els[id]||=( {textContent:"",hidden:true,title:"",dataset:{},replaceChildren(...nodes){this.children=nodes;this.textContent=nodes.map(n=>n.textContent).join("")}} );
const document={createElement:()=>({textContent:""})};
const monitorText=(id,text)=>{$(id).textContent=text};
"""
    scenario = r"""
const raw="Almost.Famous.2000.1080p.BluRay.x264.mkv";
const sample={active:true,cover_year:2000,duration:7320,length_label:"2:02:00 (estimated)",external_provenance:"provider"};
renderNowIdentity(sample,raw);
assert.equal($("title").textContent,"Almost Famous");
assert.equal($("title").title,raw);
assert.equal($("glanceTitle").textContent,"Almost Famous (2000)");
assert.equal($("nowSummary").textContent,"2000 · 2h 2m (estimated)");
assert.equal($("nowSummary").hidden,false);
assert.deepEqual($("nowTech").children.map(x=>x.textContent),["1080P","BLURAY","H.264"]);
assert.equal($("nowFilename").textContent,raw);
const chips=$("nowTech").children;
renderNowIdentity({...sample,duration:7340},raw);
assert.equal($("nowTech").children,chips);
renderNowIdentity({...sample,external_provenance:"receiver",length_label:"2:02:00"},raw);
assert.equal($("nowSummary").textContent,"2000 · 2h 2m");
renderNowIdentity({active:true,duration:0,length_label:"2:02:00 film runtime (estimated)"},"Mirror");
assert.equal($("nowSummary").textContent,"2:02:00 film runtime (estimated)");
assert.equal($("nowTech").hidden,true);
assert.equal($("nowFilename").hidden,true);
renderNowIdentity({active:true,duration:0,length_label:"Length unknown"},"New film");
assert.equal($("nowSummary").textContent,"");
assert.equal($("nowSummary").hidden,true);
renderNowIdentity({active:false,cover_year:2000,duration:7320},"Nothing playing");
assert.equal($("nowSummary").hidden,true);
assert.equal($("title").textContent,"Nothing playing");
"""
    subprocess.run(["node", "-"], input=harness + title + helper + scenario,
                   text=True, check=True, timeout=30)


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="browser journey: set SMOOTHCAST_BROWSER_SMOKE=1")
def test_decoded_portrait_art_adapts_layout_and_resets_for_landscape(tmp_path):
    from PIL import Image
    from playwright.sync_api import sync_playwright
    import portal_live_poster
    import portal_page_finish_css

    def jpeg(size):
        out = io.BytesIO()
        Image.new("RGB", size, (40, 90, 160)).save(out, "JPEG")
        return out.getvalue()

    markup = """
<div id="dashboard"><section id="homePanel"><section id="playback">
<div class="np-overview" style="display:grid;min-width:0">
<div class="np-description"><p id="title" class="big">Almost Famous</p>
<p id="nowSummary">2000 · 2h 2m (estimated)</p><p id="nowTech"><span>1080p</span></p></div>
<figure id="livePoster" hidden></figure></div><div class="np-timeline"></div>
</section></section></div>
"""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page(viewport={"width": 320, "height": 800})
            page.route("https://fixture.invalid/", lambda route: route.fulfill(
                content_type="text/html", body=markup))
            art = {"bytes": jpeg((120, 180))}
            page.route("https://fixture.invalid/api/cover", lambda route: route.fulfill(
                content_type="image/jpeg", body=art["bytes"]))
            page.goto("https://fixture.invalid/")
            page.add_style_tag(content=portal_live_poster.CSS + portal_page_finish_css.CSS)
            page.add_script_tag(content=portal_live_poster.SCRIPT)
            page.evaluate("""() => scLivePoster.update({active:true,session_id:'a',
                title:'Almost Famous',cover_id:'c'.repeat(32)},'session',{})""")
            page.wait_for_function("""() => document.querySelector('#livePoster').dataset.kind==='art'""")
            for width in (320, 768, 1280):
                page.set_viewport_size({"width": width, "height": 800})
                result = page.evaluate("""() => {
                    const p=document.querySelector('#livePoster'),d=document.querySelector('.np-description');
                    const a=p.getBoundingClientRect(),b=d.getBoundingClientRect();
                    return [p.dataset.portrait,a.width,a.height,a.right,b.left,
                        document.documentElement.scrollWidth<=innerWidth];
                }""")
                assert result[0] == "true"
                assert abs(result[2] / result[1] - 1.5) < .04
                assert result[3] <= result[4] + 1
                assert result[5]
            # A qualified episode whose preferred rendition fails must still
            # paint decoded artwork, not the branded fallback card (#7781).
            import portal_catalogue_art
            from test_ring1_episode_art import MEDIUM, ORIGINAL, QUERY, metadata
            from types import SimpleNamespace
            art["bytes"] = jpeg((180, 100))
            attempts = []
            def episode_image(url):
                attempts.append(url)
                return art["bytes"] if url == MEDIUM else None
            with pytest.MonkeyPatch.context() as patch:
                patch.delenv("SMOOTHCAST_LINK_SANDBOX", raising=False)
                cache = SimpleNamespace(root=tmp_path, _save=lambda *_: None)
                resolved = portal_catalogue_art.resolve(
                    QUERY, None, lambda: False, cache=cache, fetch=metadata,
                    fetch_image=episode_image)
            assert resolved is not None and attempts == [ORIGINAL, MEDIUM]
            art["bytes"] = resolved.data
            page.evaluate("""() => scLivePoster.update({active:true,session_id:'b',
                title:'Curb Your Enthusiasm S06E09',cover_id:'d'.repeat(32)},'session',{})""")
            page.wait_for_function("""() => {
                const p=document.querySelector('#livePoster');
                return p.dataset.kind==='art' && p.dataset.portrait==='false';
            }""")
            page.evaluate("() => scLivePoster.update({active:false},'session',{})")
            assert page.locator("#livePoster").get_attribute("data-portrait") is None
        finally:
            browser.close()


@pytest.mark.skipif(os.environ.get("SMOOTHCAST_BROWSER_SMOKE") != "1",
                    reason="browser journey: set SMOOTHCAST_BROWSER_SMOKE=1")
def test_live_title_responsive_typography_and_wrapping():
    from playwright.sync_api import sync_playwright
    import portal_page_css

    markup = '''<main id="dashboard"><section id="homePanel"><section id="playback">
<div class="np-overview"><div class="np-description" style="width:min(100%,360px);min-width:0">
<p id="title" class="big">A deliberately long film title</p></div></div>
</section></section></main>'''
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=["--disable-background-networking"])
        try:
            page = browser.new_page(viewport={"width": 320, "height": 800})
            page.route("**/*", lambda route: route.abort())
            page.set_content(markup)
            page.add_style_tag(content=portal_page_css.CSS)
            for root_size in (16, 32):
                page.locator("html").evaluate("(el,size)=>{el.style.fontSize=size+'px'}", root_size)
                for width in (320, 375, 768, 1280, 1760):
                    page.set_viewport_size({"width": width, "height": 800})
                    result = page.locator("#title").evaluate('''el=>{
                        const style=getComputedStyle(el);
                        return {size:parseFloat(style.fontSize),weight:parseInt(style.fontWeight),
                                wrap:style.overflowWrap};
                    }''')
                    assert 1.1 * root_size - .01 <= result["size"] <= 1.5 * root_size, (width, root_size, result)
                    assert result["weight"] >= 700
                    assert result["wrap"] == "anywhere"
            page.set_viewport_size({"width": 320, "height": 800})
            page.locator("#title").evaluate("el=>{el.textContent='UnbrokenFilmName'.repeat(8)}")
            assert page.locator("#title").evaluate('''el=>el.clientWidth>0 &&
                el.scrollWidth<=el.clientWidth+1 && el.clientHeight>parseFloat(getComputedStyle(el).lineHeight)''')
        finally:
            browser.close()


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_live_lookup_links_are_compact_click_only_and_generation_scoped():
    source = portal_page_js.JS
    harness = r"""
const assert=require("node:assert/strict");
const els={};const $=id=>els[id]||={textContent:"",hidden:true,title:"",dataset:{},replaceChildren(...nodes){this.children=nodes}};
const document={createElement:()=>({textContent:""})};
const monitorText=(id,text)=>{$(id).textContent=text};
"""
    scenario = r"""
const film={active:true,media_kind:"video",cover_year:1965,cover_title:"The Great Race",rich_metadata:{kind:"film",description:"A verified synopsis."}};
renderNowIdentity(film,"The.Great.Race.1965.1080p.BluRay.mkv");
const links=$("nowLinks"),synopsis=$("nowSynopsis");
assert.equal(links.hidden,false);
assert.equal(links.children[0].textContent,"IMDb search ↗");
assert.equal(links.children[0].href,"https://www.imdb.com/find/?q=The%20Great%20Race%201965&s=tt");
assert.equal(links.children[0].rel,"noopener noreferrer");
assert.equal(links.children[0].referrerPolicy,"no-referrer");
assert.equal(synopsis.textContent,"A verified synopsis.");
assert.equal(synopsis.hidden,false);
renderNowIdentity({...film,industry_links:[{label:"IMDb",href:"https://www.imdb.com/title/tt0059243/"},{label:"Apple",href:"javascript:alert(1)"}]},"The Great Race");
assert.deepEqual(links.children.map(a=>a.textContent),["IMDb ↗"]);
assert.equal(links.children[0].href,"https://www.imdb.com/title/tt0059243/");
renderNowIdentity({active:true,media_kind:"audio",rich_metadata:{kind:"music",artist:"Example Artist",album:"Example Album"}},"Example Track.mp3");
assert.equal(links.children[0].textContent,"Discogs search ↗");
assert.equal(links.children[0].href,"https://www.discogs.com/search/?q=Example%20Artist%20Example%20Album&type=all");
assert.equal(synopsis.hidden,true);
renderNowIdentity({active:true,media_kind:"video"},"The.Great.Race.1965.1080p.BluRay.mkv");
assert.equal(links.children[0].href,"https://www.imdb.com/find/?q=The%20Great%20Race%201965&s=tt");
renderNowIdentity({active:true,media_kind:"video",cover_year:1996},"Mission: Impossible");
assert.equal(links.children[0].href,"https://www.imdb.com/find/?q=Mission%3A%20Impossible%201996&s=tt");
for(const title of ["/private/file.mp4","https://secret.invalid/a","External Stream","user@example.org","\uD800"]){
    renderNowIdentity({active:true,media_kind:"video"},title);
    assert.equal(links.hidden,true,title);
}
renderNowIdentity({...film,active:false,industry_links:[{label:"IMDb",href:"https://www.imdb.com/title/tt0059243/"}]},"Nothing playing");
assert.equal(links.hidden,true);
assert.equal(synopsis.hidden,true);
renderNowIdentity({...film,v:1},"The Great Race");
assert.equal(links.hidden,true);
assert.equal(links.dataset.waiting,"1");   // only the row's height is kept until the room answers
renderNowIdentity(film,"The Great Race");
assert.equal(links.hidden,false);assert.equal("waiting" in links.dataset,false);
renderNowIdentity({...film,v:1},"External Stream");
assert.equal(links.hidden,true);assert.equal("waiting" in links.dataset,false);
"""
    result = subprocess.run(["node", "-"], input=harness + js_slice.functions(
        source, "nowPlayingTitle", "renderNowIdentity") + scenario, text=True,
        capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr

