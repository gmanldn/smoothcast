#!/usr/bin/env python3
"""Render docs/SmoothCast_Manual.md as the branded docs/SmoothCast_Manual.pdf.

The Markdown file is the only source of the words. This script adds the cover,
contents, part dividers and layout, using the splash palette from
``src/design_tokens.py`` and the shared mark from ``src/smoothcast_assets``.
It is a documentation tool, not an application dependency: it needs headless
Chromium through the optional test-only Playwright package, plus the Noto Sans font
the room itself renders in on Linux (another installed sans-serif is used when it
is missing).

    python3 scripts/build_manual.py            # writes docs/SmoothCast_Manual.pdf
    python3 scripts/build_manual.py --html X   # also keep the intermediate HTML

Supported Markdown: ``##`` parts, ``###`` chapters, ``####`` topics, a leading
``*italic*`` strapline, paragraphs, ``-`` lists, pipe tables, ``>`` call-outs,
images, a closing ``Sources:`` line, and inline code, bold, italic and links.
Part I topic headings may end in `` [unique]`` to mark an editorially reviewed
feature combination; the marker is never applied automatically.
Screenshots come from ``scripts/manual_screenshots.py``.
"""
from __future__ import annotations

import argparse
import html
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "docs" / "SmoothCast_Manual.md"
TARGET = ROOT / "docs" / "SmoothCast_Manual.pdf"
_INLINE = re.compile(r"`([^`]+)`|\*\*([^*]+)\*\*|\*([^*]+)\*|\[([^\]]+)\]\(([^)]+)\)")
_IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)\Z")
_NUMERIC = re.compile(r"[0-9][0-9,.]*\Z")
_UNIQUE_MARKER = " [unique]"
_UNIQUE_BADGE = '<span class="unique-badge" title="Distinctive feature combination; see the contents legend">unique</span>'


def inline(text: str) -> str:
    """Escape *text* and apply the small inline Markdown subset."""
    out, last = [], 0
    for match in _INLINE.finditer(text):
        out.append(html.escape(text[last:match.start()], quote=False))
        code, bold, italic, label, href = match.groups()
        if code is not None:
            out.append(f"<code>{html.escape(code, quote=False)}</code>")
        elif bold is not None:
            out.append(f"<strong>{inline(bold)}</strong>")
        elif italic is not None:
            out.append(f"<em>{inline(italic)}</em>")
        else:
            out.append(f'<a href="{html.escape(href)}">{inline(label)}</a>')
        last = match.end()
    out.append(html.escape(text[last:], quote=False))
    return "".join(out)


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _table(rows: list[str]) -> str:
    head, body = _cells(rows[0]), [_cells(row) for row in rows[2:]]
    if all(_NUMERIC.match(cell) for cell in head) and len(body) == 1:
        tiles = "".join(f"<div><b>{html.escape(n)}</b><span>{inline(t)}</span></div>"
                        for n, t in zip(head, body[0]))
        return f'<div class="stats">{tiles}</div>'
    out = ['<table><thead><tr>', *(f"<th>{inline(c)}</th>" for c in head), "</tr></thead><tbody>"]
    for row in body:
        out.append("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in row) + "</tr>")
    out.append("</tbody></table>")
    return "".join(out)


def _blocks(lines: list[str]) -> list[tuple[str, str]]:
    """Group a chapter's lines into (kind, html) blocks."""
    blocks: list[tuple[str, str]] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            index += 1
            continue
        if line.startswith("#### "):
            title = line[5:].strip()
            distinctive = title.endswith(_UNIQUE_MARKER)
            if distinctive:
                title = title[:-len(_UNIQUE_MARKER)]
            blocks.append(("unique-topic" if distinctive else "topic", inline(title)))
            index += 1
        elif line.startswith("|"):
            end = index
            while end < len(lines) and lines[end].startswith("|"):
                end += 1
            blocks.append(("table", _table(lines[index:end])))
            index = end
        elif line.startswith("- "):
            items = []
            while index < len(lines) and lines[index].startswith("- "):
                items.append(f"<li>{inline(lines[index][2:].strip())}</li>")
                index += 1
            blocks.append(("list", "<ul>" + "".join(items) + "</ul>"))
        elif line.startswith("> "):
            text = line[2:].strip()
            label = re.match(r"\*\*([^*]+?)\.?\*\*\s*", text)
            title = label.group(1) if label else "Note"
            body = text[label.end():] if label else text
            blocks.append(("note", f'<aside class="note"><b>{html.escape(title)}</b>'
                                   f"<p>{inline(body)}</p></aside>"))
            index += 1
        elif line.startswith("Sources:"):
            blocks.append(("sources", f'<p class="sources"><b>Sources</b> '
                                      f"{inline(line[8:].strip())}</p>"))
            index += 1
        elif _IMAGE.match(line.strip()):
            alt, src = _IMAGE.match(line.strip()).groups()
            kind = "portrait" if "phone" in Path(src).stem else "figure"
            blocks.append((kind, f'<figure class="{kind}"><img src="{html.escape(src)}" '
                                 f'alt="{html.escape(alt)}"><figcaption>{inline(alt)}'
                                 "</figcaption></figure>"))
            index += 1
        elif re.fullmatch(r"\*[^*].*\*", line.strip()):
            blocks.append(("lead", f'<p class="lead">{inline(line.strip()[1:-1])}</p>'))
            index += 1
        else:
            blocks.append(("para", f"<p>{inline(line.strip())}</p>"))
            index += 1
    return blocks


def _chapter(number: int, part: str, title: str, lines: list[str], cards: bool) -> str:
    blocks = _blocks(lines)
    style = "guide" if cards else "reference"
    if cards and not any(kind in {"figure", "portrait"} for kind, _ in blocks):
        style += " airy"
    out = [f'<section class="chapter {style}" id="c{number}">',
           f'<header><p class="kicker"><span>{number:02d}</span>{html.escape(part)}</p>',
           f"<h2>{inline(title)}</h2>"]
    if blocks and blocks[0][0] == "lead":
        out.append(blocks.pop(0)[1])
    out.append("</header>")
    sources = blocks.pop()[1] if blocks and blocks[-1][0] == "sources" else ""
    out.append('<div class="body">')
    index, opened = 0, False
    while index < len(blocks):
        kind, markup = blocks[index]
        if kind in {"topic", "unique-topic"}:
            end = index + 1
            while end < len(blocks) and blocks[end][0] in {"para", "list", "table"}:
                end += 1
            inner = "".join(block[1] for block in blocks[index + 1:end])
            if not opened:
                out.append('<div class="topics">')
                opened = True
            wide = " wide" if "<table" in inner else ""
            distinctive = cards and kind == "unique-topic"
            unique_class = " unique-feature" if distinctive else ""
            badge = _UNIQUE_BADGE if distinctive else ""
            out.append(f'<div class="topic{wide}{unique_class}"><h3>{markup}{badge}</h3><div>{inner}</div></div>')
            index = end
            continue
        if opened:
            out.append("</div>")
            opened = False
        out.append(markup)
        index += 1
    if opened:
        out.append("</div>")
    out.append(f"</div>{sources}</section>")
    return "".join(out)


def parse(text: str) -> dict:
    """Split the manual into its edition line, identity, parts and chapters."""
    lines = text.splitlines()
    edition = next(line for line in lines if line.startswith("**") and "|" in line)
    _subtitle, version, date = (part.strip() for part in edition.strip("*").split("|"))
    identity = re.search(r"build identity `([^`]+)`", text)
    commit = re.search(r"commit/([0-9a-f]{40})", text)
    parts: list[dict] = []
    chapter = None
    for line in lines:
        if line.startswith("## "):
            name = line[3:].strip()
            label, _, title = name.partition("—")
            parts.append({"label": label.strip().title(), "title": title.strip(), "chapters": []})
            chapter = None
        elif line.startswith("### ") and parts:
            chapter = {"title": line[4:].strip(), "lines": []}
            parts[-1]["chapters"].append(chapter)
        elif chapter is not None:
            chapter["lines"].append(line)
    return {"version": version.replace("develop", "").strip(), "date": date,
            "identity": identity.group(1) if identity else "",
            "commit": commit.group(1) if commit else "", "parts": parts}


def _mark(name: str) -> str:
    sys.path.insert(0, str(ROOT / "src"))
    import smoothcast_assets
    return smoothcast_assets.brand_svg("scNative").replace("scNativeBlue", name)


def _tokens() -> dict[str, str]:
    sys.path.insert(0, str(ROOT / "src"))
    import design_tokens
    return {**design_tokens.LIGHT, **{k: v for k, v in design_tokens.DARK.items()
                                      if k.startswith(("boot_", "scene_"))}}


CSS = """
@page{size:A4;margin:19mm 17mm 20mm;
 @bottom-left{content:"SmoothCast  ·  Product guide and technical reference";font:600 7pt/1 var(--font);color:#52637B;letter-spacing:.04em}
 @bottom-right{content:"__VERSION__  ·  " counter(page);font:700 7pt/1 var(--font);color:#52637B;letter-spacing:.04em}}
@page full{margin:0;@bottom-left{content:none}@bottom-right{content:none}}
@page guide-page{background:#F4F8FC;@bottom-left{content:"SmoothCast  ·  Part I  /  The experience";color:#47637E}}
@page reference-page{background:#FFFFFF;@bottom-left{content:"SmoothCast  ·  Part II  /  Technical reference";color:#475569}}
:root{--font:"Noto Sans","Inter","Inter Variable",system-ui,sans-serif;--ink:__TEXT__;--muted:__MUTED__;
 --accent:__ACCENT__;--navy:__BOOT_BG__;--glow-a:__BOOT_GLOW_FROM__;--glow-b:__BOOT_GLOW_TO__;--sky:__BOOT_TEXT__;
 --cyan:__SCENE_ACCENT__;--blue:#367A8A;--brand:linear-gradient(120deg,var(--cyan),var(--blue));--line:#D9E2EC;--tint:#F1F6FB}
*{box-sizing:border-box}
html{font:9.2pt/1.48 var(--font);color:var(--ink);-webkit-print-color-adjust:exact;print-color-adjust:exact;
 text-rendering:optimizeLegibility}
body{margin:0}
p{margin:0 0 .62em;orphans:3;widows:3}
a{color:inherit;text-decoration:none}
strong{font-weight:680}
code{font:500 .9em "DejaVu Sans Mono","Liberation Mono",monospace;background:#EAF0F6;border-radius:3px;padding:.06em .3em;
 overflow-wrap:anywhere}
ul{margin:.2em 0 .8em;padding:0;list-style:none}
li{position:relative;padding-left:1.25em;margin-bottom:.42em;break-inside:avoid}
li::before{content:"";position:absolute;left:0;top:.5em;width:.6em;height:.6em;border-radius:2px;background:var(--brand)}
.full{page:full;width:210mm;height:297mm;position:relative;overflow:hidden;break-after:page;color:#fff;
 background:radial-gradient(ellipse at top left,var(--glow-a),transparent 45%),
 radial-gradient(ellipse at bottom right,var(--glow-b),transparent 40%),var(--navy);isolation:isolate}
.full>.sc-cityscape{position:absolute;inset:0;width:100%;height:100%;z-index:-1;opacity:.72}
.cover::before,.back::before{content:"";position:absolute;inset:0;z-index:-1;background:linear-gradient(180deg,#111B25C9,#111B2570 62%,#111B25D9)}
.wordmark{font-weight:800;letter-spacing:-.045em;line-height:1}
.cover{display:flex;flex-direction:column;align-items:center;text-align:center;padding:74mm 24mm 0}
.cover svg:not(.sc-cityscape){width:36mm;height:36mm}
.cover .wordmark{font-size:50pt;margin-top:7mm}
.cover .tag{font-size:15.5pt;color:var(--sky);margin-top:3.5mm}
.cover .rule{width:26mm;height:1.1mm;border-radius:1mm;background:var(--brand);margin:16mm 0 7mm}
.cover .title{font-size:13pt;font-weight:650;letter-spacing:-.01em}
.cover .sub{font-size:9.5pt;color:var(--sky);margin-top:2mm}
.meta{position:absolute;left:20mm;right:20mm;bottom:17mm;display:flex;justify-content:space-between;align-items:flex-end;
 border-top:.25mm solid #ffffff2e;padding-top:5mm;font-size:7.6pt;color:var(--sky);text-align:left;line-height:1.55}
.meta b{display:block;color:#fff;font-size:8.6pt;font-weight:700;letter-spacing:.01em}
.meta div:last-child{text-align:right}
.contents{page:auto;break-after:page}
.contents h1{font-size:25pt;font-weight:800;letter-spacing:-.04em;line-height:1.05;margin:0 0 2mm}
.contents .intro{color:var(--muted);font-size:10.5pt;max-width:135mm;margin-bottom:8mm}
.toc{display:grid;grid-template-columns:1fr 1fr;gap:0 12mm;align-items:start}
.toc h3{font-size:7.4pt;letter-spacing:.14em;text-transform:uppercase;color:var(--accent);margin:0 0 .5mm}
.toc h4{font-size:13.5pt;font-weight:780;letter-spacing:-.03em;margin:0 0 3mm;padding-bottom:3mm;border-bottom:.5mm solid;
 border-image:var(--brand) 1}
.toc ol{list-style:none;margin:0;padding:0}
.toc li{display:flex;gap:2.4mm;align-items:baseline;padding:1.55mm 0;margin:0;border-bottom:.2mm solid var(--line);font-size:9.1pt}
.toc li::before{content:none}
.toc li i{font-style:normal;font-weight:750;font-size:7.4pt;color:var(--accent);width:5mm;flex:none}
.toc li span{flex:1}
.toc li em{font-style:normal;font-weight:650;color:var(--muted);font-size:8.2pt}
.terms{margin-top:9mm;display:grid;grid-template-columns:repeat(3,1fr);gap:4mm}
.terms div{background:var(--tint);border-radius:2.4mm;padding:3.4mm 4mm;font-size:8pt;line-height:1.42;color:var(--muted)}
.terms b{display:block;color:var(--ink);font-size:8.6pt;margin-bottom:.6mm}
.divider{padding:96mm 22mm 0}
.divider .label{font-size:9pt;font-weight:750;letter-spacing:.2em;text-transform:uppercase;color:var(--cyan)}
.divider .wordmark{font-size:44pt;margin:5mm 0 6mm}
.divider p{font-size:12.5pt;color:var(--sky);max-width:120mm;line-height:1.45}
.divider svg{position:absolute;right:-22mm;bottom:-22mm;width:120mm;height:120mm;opacity:.16}
.chapter{break-before:page}
.guide{page:guide-page;background:#F5F7F8;border-radius:3mm;
 padding:4mm;box-decoration-break:clone;-webkit-box-decoration-break:clone}
.guide header{background:#EDF1F3;border-left:1.1mm solid var(--accent);
 border-radius:2mm;padding:4mm 5mm 1.5mm;margin-bottom:4mm}
.guide .topic{border:.2mm solid #D6E4EE}
.guide .topic.unique-feature{background:#F4FAFA;border:.35mm solid #4C929A;
 box-shadow:none}
.guide .topic.unique-feature::before{width:17mm;background:var(--accent)}
.unique-badge{display:inline-block;vertical-align:middle;margin-left:1.7mm;padding:.4mm 1.25mm;
 border:.22mm solid #219BAA;border-radius:1.2mm;background:#E4FAFC;color:#075966;
 font:750 6.2pt/1.1 var(--font);letter-spacing:.055em;white-space:nowrap}
.unique-legend{margin:4mm 0 0;padding:2.5mm 3mm;background:#ECF8FA;border-left:.6mm solid #29A9BA;
 color:#334155;font-size:7.6pt;line-height:1.4;break-inside:avoid}
.unique-legend .unique-badge{margin:0 1.5mm 0 0}
.reference{page:reference-page;counter-reset:ref-topic;color:#17202E}
.reference header{border-bottom:.35mm solid #334155;padding-bottom:2.4mm;margin-bottom:3mm}
.reference h2,.reference h3{font-family:var(--font);letter-spacing:0}
.reference .kicker{color:#475569;letter-spacing:.09em}
.reference .kicker span{background:none;color:#334155;border: .25mm solid #94A3B8;border-radius:0}
.reference .topic{counter-increment:ref-topic}
.reference .topic h3::before{content:counter(ref-topic,decimal-leading-zero) ". ";color:#64748B;font-size:.85em}
.reference th{background:#334155;border-radius:0}
.reference .note{background:#F8FAFC;border-left:.6mm solid #64748B;border-image:none}
.reference .note b,.reference .topic h3{color:#334155}
.reference .sources{color:#475569}
.divider.reference-divider{background:#F7F8FA;color:#182235;border-top:2mm solid #334155}
.divider.reference-divider .label{color:#475569}
.divider.reference-divider .wordmark{font-family:var(--font);font-size:35pt;letter-spacing:-.025em}
.divider.reference-divider p{color:#475569}
.divider.reference-divider svg{opacity:.085}
.chapter header{break-inside:avoid;break-after:avoid}
.reference td{padding:1.35mm 2.6mm}
.reference table{margin-bottom:2.5mm}
.guide{font-size:10pt;line-height:1.5}
.airy{font-size:11.6pt;line-height:1.56}
.airy .lead{font-size:13pt;margin-bottom:8mm}
.airy .topics{gap:4.5mm;margin-bottom:5mm}
.airy .topic{padding:5.5mm 6mm 4.2mm}
.airy h3{font-size:12.4pt;margin-bottom:1.8mm}
.guide.airy table{font-size:10.6pt;line-height:1.45}
.guide.airy td{padding:2.5mm 3.2mm}
.guide.airy td:first-child{white-space:normal;width:40%}
.guide.airy th{padding:2.6mm 3.2mm;font-size:7.6pt}
.airy .note{font-size:9.8pt;padding:4mm 5mm 3.4mm;margin-top:3mm}
.guide .sources{margin-top:6mm}
.guide .body::after{content:"";display:block;clear:both}
.guide .topics{clear:both}
.portrait~table{width:auto;margin-top:3mm}
.guide table{font-size:9pt}
.kicker{font-size:7.2pt;font-weight:750;letter-spacing:.15em;text-transform:uppercase;color:var(--accent);margin:0 0 2.2mm;
 display:flex;align-items:center;gap:2.6mm}
.kicker span{background:var(--brand);color:#fff;border-radius:1.2mm;padding:.5mm 1.9mm;letter-spacing:.06em;font-size:7.6pt}
h2{font-size:23pt;line-height:1.08;font-weight:800;letter-spacing:-.035em;margin:0 0 2.2mm}
.lead{font-size:11.4pt;line-height:1.42;color:var(--muted);margin:0 0 5mm;max-width:150mm}
.reference h2{font-size:19pt}
.reference .lead{font-size:10.2pt;margin-bottom:5mm}
h3{font-size:10.6pt;line-height:1.25;font-weight:740;letter-spacing:-.012em;margin:0 0 1.2mm;break-after:avoid}
.guide .topics{display:grid;grid-template-columns:1fr 1fr;gap:3mm;margin:1mm 0 3.5mm}
.guide .topic{background:#FFFFFF;border-radius:2.6mm;padding:3.6mm 4.2mm 2.6mm;break-inside:avoid;position:relative}
.guide .topic::before{content:"";position:absolute;left:4.6mm;top:0;width:9mm;height:.8mm;border-radius:0 0 .8mm .8mm;
 background:var(--brand)}
.guide .topic p:last-child{margin-bottom:.3em}
.guide .topic:last-child:nth-child(odd),.guide .topic.wide{grid-column:1/-1}
.reference .topic{display:grid;grid-template-columns:35mm 1fr;gap:0 5mm;padding:3mm 0 1.2mm;border-top:.2mm solid var(--line)}
.reference .topic h3{font-size:9.2pt;color:#334155;padding-top:.25mm}
.reference{font-size:8.9pt;line-height:1.47}
.reference .topics{margin-bottom:3mm}
table{width:100%;border-collapse:collapse;margin:1mm 0 4mm;font-size:8.5pt;line-height:1.38}
th{text-align:left;font-size:6.9pt;letter-spacing:.11em;text-transform:uppercase;color:#fff;background:var(--navy);
 padding:1.9mm 2.6mm;font-weight:700}
th:first-child{border-radius:1.6mm 0 0 0}th:last-child{border-radius:0 1.6mm 0 0}
td{padding:1.75mm 2.6mm;border-bottom:.2mm solid var(--line);vertical-align:top}
tr{break-inside:avoid}
tbody tr:nth-child(even) td{background:#F7FAFD}
td:first-child{font-weight:620;white-space:nowrap}
.reference td:first-child,.wrapfirst td:first-child{white-space:normal}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:0;margin:5mm 0 4mm;border-radius:3mm;overflow:hidden;color:#fff;
 background:radial-gradient(ellipse at top left,var(--glow-a),transparent 60%),var(--navy);break-inside:avoid}
.stats div{padding:5mm 4.4mm 4.6mm;border-left:.2mm solid #ffffff24}
.stats div:first-child{border-left:0}
.stats b{display:block;font-size:25pt;line-height:1;font-weight:800;letter-spacing:-.04em;color:var(--cyan);margin-bottom:2mm}
.stats span{font-size:7.9pt;line-height:1.36;color:var(--sky);display:block}
.note{border-left:.9mm solid;border-image:linear-gradient(var(--cyan),var(--blue)) 1;background:#EEF5FC;
 padding:3mm 4.4mm 2.6mm;margin:2mm 0 4mm;break-inside:avoid;font-size:8.7pt;line-height:1.45}
.note b{display:block;font-size:6.9pt;letter-spacing:.14em;text-transform:uppercase;color:var(--accent);margin-bottom:.8mm}
.note p{margin:0}
.sources{font-size:7pt;line-height:1.4;color:#64748B;border-top:.2mm solid var(--line);padding-top:2mm;margin-top:3mm;
 break-inside:avoid}
.sources b{letter-spacing:.12em;text-transform:uppercase;font-size:6.3pt;margin-right:1.5mm;color:var(--muted)}
figure{margin:0 0 4mm;break-inside:avoid}
figure img{display:block;width:100%;border-radius:3mm;box-shadow:0 0 0 .2mm #0B122026;max-height:60mm;object-fit:cover;object-position:top}
figure:first-of-type img[src*=hero]{max-height:76mm}
.portrait img{max-height:none}
figcaption{font-size:7.2pt;color:#64748B;margin-top:1.6mm}
.portrait{float:right;width:47mm;margin:0 0 4mm 7mm}
.portrait img{border-radius:5mm;border:1.3mm solid var(--navy)}
.back{display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center;break-after:auto}
.back svg:not(.sc-cityscape){width:26mm;height:26mm}
.back .wordmark{font-size:32pt;margin-top:5mm}
.back .tag{font-size:12.5pt;color:var(--sky);margin:2.5mm 0 14mm}
.back p{font-size:8.6pt;color:var(--sky);max-width:118mm;line-height:1.6;margin:0 0 2.5mm}
.back p b{color:#fff}
"""

STRAPS = {
    0: "What SmoothCast does for the people in the room: how to start, how to join, "
       "what every screen can do, and an honest account of where things stand today.",
    1: "How it works underneath: ownership, protocols, limits and the evidence behind "
       "each claim, with every figure checked against the source at this commit.",
}


def document(manual: dict, pages: dict[int, int] | None = None) -> str:
    tokens = _tokens()
    import smoothcast_assets
    from portal_brand_scene import city_svg
    tagline = html.escape(smoothcast_assets.TAGLINE)
    css = CSS.replace("__VERSION__", manual["version"])
    for key in ("text", "muted", "accent", "boot_bg", "boot_glow_from", "boot_glow_to", "boot_text", "scene_accent"):
        css = css.replace(f"__{key.upper()}__", tokens[key])
    version, date = html.escape(manual["version"]), html.escape(manual["date"])
    body = [f'<section class="full cover">{city_svg("manual-cover")}{_mark("mCover")}<div class="wordmark">SmoothCast</div>'
            f'<div class="tag">{tagline}</div><div class="rule"></div>'
            '<div class="title">Product guide and technical reference</div>'
            '<div class="sub">Your media on every screen, and the whole room in control</div>'
            f'<div class="meta"><div><b>Edition {version}</b>{date}</div>'
            f'<div><b>{html.escape(manual["identity"])}</b>Source {manual["commit"][:12]} on develop'
            "</div></div></section>"]
    toc, number = [], 0
    for part in manual["parts"]:
        rows = []
        for chapter in part["chapters"]:
            number += 1
            page = f"<em>{pages[number]}</em>" if pages and number in pages else ""
            rows.append(f'<li><i>{number:02d}</i><span><a href="#c{number}">'
                        f'{inline(chapter["title"])}</a></span>{page}</li>')
        toc.append(f'<div><h3>{html.escape(part["label"])}</h3><h4>{html.escape(part["title"])}</h4>'
                   f'<ol>{"".join(rows)}</ol></div>')
    body.append('<section class="contents"><p class="kicker">Contents</p><h1>What is inside</h1>'
                '<p class="intro">Part I is for everyone who uses SmoothCast. Part II is for people who '
                "want to know exactly how it behaves, and how far each claim has been tested.</p>"
                f'<div class="toc">{"".join(toc)}</div><div class="terms">'
                "<div><b>Implemented</b>The code is present in this build.</div>"
                "<div><b>Verified</b>A recorded automated check passes, using fake receivers, "
                "synthetic media or loopback networking.</div>"
                "<div><b>Qualified</b>The native or physical scenario was run on real hardware "
                "and recorded.</div></div>"
                f'<p class="unique-legend">{_UNIQUE_BADGE} Highlights a distinctive SmoothCast feature combination.'
                " It is an editorial differentiator, not proof that no other player or extension offers comparable behaviour."
                "</p></section>")
    number = 0
    for index, part in enumerate(manual["parts"]):
        divider_class = " reference-divider" if index == 1 else ""
        body.append(f'<section class="full divider{divider_class}"><div class="label">{html.escape(part["label"])}</div>'
                    f'<div class="wordmark">{html.escape(part["title"])}</div>'
                    f'<p>{html.escape(STRAPS.get(index, ""))}</p>{_mark(f"mPart{index}")}</section>')
        for chapter in part["chapters"]:
            number += 1
            body.append(_chapter(number, f'{part["label"]}  ·  {part["title"]}', chapter["title"],
                                 chapter["lines"], cards=index == 0))
    body.append(f'<section class="full back">{city_svg("manual-back")}{_mark("mBack")}<div class="wordmark">SmoothCast</div>'
                f'<div class="tag">{tagline}</div>'
                "<p><b>github.com/gmanldn/smoothcast</b></p>"
                "<p>Free software under the GNU General Public License, version 3 or later, "
                "distributed without warranty. Copyright © 2026 gmanldn.</p>"
                f"<p>Edition {version}  ·  {date}</p></section>")
    return ('<!doctype html><html lang="en-GB"><head><meta charset="utf-8">'
            "<title>SmoothCast: product guide and technical reference</title>"
            '<meta name="author" content="SmoothCast"><meta name="description" content='
            f'"SmoothCast user guide and technical reference, edition {version}">'
            f'<base href="{(ROOT / "docs").as_uri()}/"><style>{css}</style></head>'
            f'<body>{"".join(body)}</body></html>')


def render(markup: str, target: Path) -> None:
    """Print *markup* to *target* with headless Chromium (no window is opened)."""
    from playwright.sync_api import sync_playwright
    with tempfile.TemporaryDirectory() as scratch:
        page_file = Path(scratch) / "manual.html"
        page_file.write_text(markup, encoding="utf-8")
        with sync_playwright() as play:
            browser = play.chromium.launch()
            page = browser.new_page()
            page.goto(page_file.as_uri())
            page.evaluate("document.fonts.ready")
            page.pdf(path=str(target), prefer_css_page_size=True, print_background=True,
                     outline=True, tagged=True)
            browser.close()


def chapter_pages(pdf: Path, manual: dict) -> dict[int, int]:
    """Printed page number of each chapter, read back from the first pass."""
    if not shutil.which("pdftotext"):
        return {}
    text = subprocess.run(["pdftotext", "-layout", str(pdf), "-"], capture_output=True,
                          text=True, check=True, timeout=120).stdout
    sheets = text.split("\f")
    found: dict[int, int] = {}
    number = 0
    for part in manual["parts"]:
        for chapter in part["chapters"]:
            number += 1
            marker = re.compile(rf"^\s*{number:02d}\s+\S", re.M)
            title = " ".join(chapter["title"].split())
            for sheet_index, sheet in enumerate(sheets):
                if sheet_index > 1 and marker.search(sheet) and title in " ".join(sheet.split()):
                    footer = re.findall(r"·\s+(\d+)\s*$", sheet.strip())
                    found[number] = int(footer[-1]) if footer else sheet_index + 1
                    break
    return found


STAMP = ROOT / "docs" / "manual" / "edition.json"


def edition_of(version: str) -> str:
    """``v2.5.56`` -> ``2.5``: only MAJOR.MINOR decides whether the PDF is stale."""
    found = re.search(r"(\d+)\.(\d+)", version)
    if not found:
        raise ValueError(f"no MAJOR.MINOR in {version!r}")
    return f"{found.group(1)}.{found.group(2)}"


def validate_manual_edition(app_version: str, written_version: str, stamp: str) -> str:
    """Check source and render metadata together; allow a prepared next edition."""
    current = edition_of(app_version)
    written = edition_of(written_version)
    if stamp != written:
        raise ValueError(f"manual source edition {written} disagrees with render stamp {stamp!r}")
    if tuple(map(int, written.split("."))) < tuple(map(int, current.split("."))):
        raise ValueError(f"manual edition {written} is older than app edition {current}")
    return written


def write_edition_stamp(version: str) -> None:
    """Record which MAJOR.MINOR edition the committed PDF was rendered for."""
    STAMP.write_text(json.dumps({"edition": edition_of(version)}) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--output", type=Path, default=TARGET)
    parser.add_argument("--html", type=Path, help="also write the intermediate HTML here")
    args = parser.parse_args(argv)
    manual = parse(args.source.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as scratch:
        draft = Path(scratch) / "draft.pdf"
        render(document(manual), draft)
        pages = chapter_pages(draft, manual)
    markup = document(manual, pages)
    if args.html:
        args.html.write_text(markup, encoding="utf-8")
    render(markup, args.output)
    if args.output.resolve() == TARGET.resolve():
        write_edition_stamp(manual["version"])
    chapters = sum(len(part["chapters"]) for part in manual["parts"])
    print(f"wrote {args.output} ({chapters} chapters, {len(pages)} contents page numbers)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
