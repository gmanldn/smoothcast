"""The map at the top of Magnet settings: what each section is for.

One place for every section's purpose and use cases. ``map_html`` draws the
map; ``decorate`` gives the existing section headings the matching anchor and
tooltip without changing their wording or their controls.
"""
from __future__ import annotations

from dataclasses import dataclass
from html import escape


@dataclass(frozen=True)
class Section:
    anchor: str
    name: str
    purpose: str
    use: str
    avoid: str
    heading: str = ""

    @property
    def tooltip(self) -> str:
        return f"What it is for: {self.purpose} Use it when: {self.use} Not for: {self.avoid}"


SECTIONS = (
    Section("magnetGuideTorznab", "Your own indexer (Torznab)",
            "connect Prowlarr or Jackett running on this computer, so Find also asks it on every search.",
            "you already run an indexer app and want SmoothCast to check your titles against it.",
            "adding websites to search by hand; that is Torrent search links."),
    Section("magnetGuideLinks", "Torrent search links",
            "sites that open in your own browser from Find. SmoothCast never contacts them.",
            "you want a one-click search on a site SmoothCast does not search itself, and will bring the magnet link back yourself.",
            "connecting an indexer app; that is Your own indexer.",
            "<h5>Torrent search links</h5>"),
    Section("magnetGuideTicked", "Trackers",
            "public trackers from the bundled and published lists; ticked ones are tried first when a download starts.",
            "you know which public trackers work well on your connection.",
            "searching by title. A tracker only finds people sharing a torrent you already chose.",
            "<h5>Trackers</h5>"),
    Section("magnetGuideLists", "Lists and automatic search",
            "imports of film and song lists, whole seasons and new releases, searched for you in the ticked catalogues.",
            "you have a watch list or playlist and do not want to search each title by hand.",
            "choosing which catalogues are searched; that is Catalogues and peer discovery.",
            "<h5>Lists and automatic search</h5>"),
    Section("magnetGuideCatalogues", "Catalogues and peer discovery",
            "the catalogues SmoothCast searches itself, how many results to show, and whether DHT helps find peers.",
            "Find shows too few or too many results, or a catalogue you do not want.",
            "your own indexer app or your own trackers; each has its own section.",
            "<h5>Catalogues and peer discovery</h5>"),
    Section("magnetGuideMine", "My trackers",
            "one box for every announce tracker you want used. All of them go to every download, best measured first.",
            "you have a tracker list of your own, or want to measure which of yours answer fastest with most peers.",
            "search. Trackers cannot look anything up by title.",
            "<h6>My trackers</h6>"),
    Section("magnetGuideOrder", "Order of use, as measured",
            "the order your trackers are tried in, from the last measurement of speed and peers returned.",
            "you want to see which of your trackers are worth keeping.",
            "editing. Change the list in My trackers.",
            "<h6>Order of use, as measured</h6>"),
)


def map_html() -> str:
    items = "".join(
        f'<li><button type="button" class="secondary" data-magnet-guide="{s.anchor}" '
        f'title="{escape(s.tooltip, quote=True)}">{escape(s.name)}</button>'
        f'<span>{escape(s.purpose[0].upper() + s.purpose[1:])}</span></li>' for s in SECTIONS)
    # A div, not <nav>: the room page pins every <nav> to the top of the dashboard.
    return ('<div id="magnetGuide" class="magnet-guide" role="navigation" '
            f'aria-label="What each part of Magnet settings is for"><ol>{items}</ol></div>')


def decorate(panel: str) -> str:
    """Anchor and tooltip on each existing heading. A missing heading is a build error."""
    for section in SECTIONS:
        if not section.heading:
            continue
        if panel.count(section.heading) != 1:
            raise ValueError(f"Magnet settings heading not found exactly once: {section.name}")
        tag = section.heading[1:3]
        panel = panel.replace(
            section.heading,
            f'<{tag} id="{section.anchor}" tabindex="-1" title="{escape(section.tooltip, quote=True)}">'
            f'{escape(section.name)}</{tag}>')
    return panel


SCRIPT = r"""
document.getElementById("magnetGuide")?.addEventListener("click",event=>{
  const button=event.target.closest("[data-magnet-guide]");if(!button)return;
  const target=document.getElementById(button.dataset.magnetGuide);if(!target)return;
  target.scrollIntoView({block:"start",behavior:matchMedia("(prefers-reduced-motion: reduce)").matches?"auto":"smooth"});
  target.focus({preventScroll:true});
});
"""
