#!/usr/bin/env python3
"""Render manual/SmoothCast_Manual.md as the branded manual/SmoothCast_Manual.pdf.

Everything the manual needs lives in ``manual/``: the Markdown source, the
screenshots in ``manual/images/``, this builder, the screenshot tool and the
committed PDF.

The Markdown file is the only source of the words. This script adds the cover,
contents, part dividers and layout, using the splash palette from
``src/design_tokens.py`` and the shared mark from ``src/smoothcast_assets``.
It is a documentation tool, not an application dependency: it needs headless
Chromium through the optional test-only Playwright package, plus the Inter font
(Noto Sans or another installed sans-serif is used when it is missing).

    python3 manual/build_manual.py            # writes manual/SmoothCast_Manual.pdf
    python3 manual/build_manual.py --html X   # also keep the intermediate HTML

Supported Markdown: ``##`` parts, ``###`` chapters, ``####`` topics, a leading
``*italic*`` strapline, paragraphs, ``-`` lists, pipe tables, ``>`` call-outs,
images, a closing ``Sources:`` line, and inline code, bold, italic and links.
Part I topic headings may end in `` [unique]`` to mark an editorially reviewed
feature combination; the marker is never applied automatically.
Screenshots come from ``manual/manual_screenshots.py``.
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
MANUAL = ROOT / "manual"
SOURCE = MANUAL / "SmoothCast_Manual.md"
TARGET = MANUAL / "SmoothCast_Manual.pdf"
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
    out = [f'<section class="chapter {style}" id="c{number}">',
           f'<header><div class="num">{number:02d}</div><p class="kicker">{html.escape(part)}</p>',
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
    elif sources and blocks and blocks[-1][0] == "note":
        # Keep the closing call-out with its sources so neither is stranded on a page.
        out[-1] = f'<div class="tail">{out[-1]}{sources}</div>'
        sources = ""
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
                                      if k.startswith("boot_")}}


CSS = """
@page{size:A4;margin:17mm 18mm 18mm;
 @bottom-left{content:"SmoothCast Manual";font:600 7pt/1 var(--font);color:#64748B;letter-spacing:.06em}
 @bottom-right{content:"__VERSION__  ·  " counter(page);font:600 7pt/1 var(--font);color:#64748B;letter-spacing:.04em}}
@page full{margin:0;@bottom-left{content:none}@bottom-right{content:none}}
@page guide-page{@bottom-left{content:"SmoothCast Manual  /  Part I  ·  The experience"}}
@page reference-page{@bottom-left{content:"SmoothCast Manual  /  Part II  ·  Technical reference"}}
:root{--font:"Inter","Noto Sans",system-ui,sans-serif;--display:"Inter Display","Inter","Noto Sans",system-ui,sans-serif;
 --ink:__TEXT__;--muted:__MUTED__;--accent:__ACCENT__;--navy:__BOOT_BG__;--glow-a:__BOOT_GLOW_FROM__;
 --glow-b:__BOOT_GLOW_TO__;--sky:__BOOT_TEXT__;--cyan:#24e3ed;--blue:#2764f5;
 --brand:linear-gradient(120deg,var(--cyan),var(--blue));--line:#DDE5EE;--tint:#F3F7FB;--tint2:#E9F1F9}
*{box-sizing:border-box}
html{font:9.4pt/1.52 var(--font);color:var(--ink);-webkit-print-color-adjust:exact;print-color-adjust:exact;
 text-rendering:optimizeLegibility;font-feature-settings:"ss01","cv11","calt"}
body{margin:0}
p{margin:0 0 .62em;orphans:3;widows:3}
a{color:inherit;text-decoration:none}
strong{font-weight:650}
code{font:500 .88em "DejaVu Sans Mono","Liberation Mono",monospace;background:var(--tint2);border-radius:1mm;
 padding:.08em .34em;overflow-wrap:anywhere}
ul{margin:.3em 0 .9em;padding:0;list-style:none}
li{position:relative;padding-left:1.3em;margin-bottom:.5em;break-inside:avoid}
li::before{content:"";position:absolute;left:.1em;top:.56em;width:.5em;height:.5em;border-radius:50%;background:var(--brand)}

/* full-bleed brand pages */
.full{page:full;width:210mm;height:297mm;position:relative;overflow:hidden;break-after:page;color:#fff;
 background:radial-gradient(ellipse 80% 55% at 0% 0%,var(--glow-a),transparent 62%),
 radial-gradient(ellipse 70% 50% at 100% 100%,var(--glow-b),transparent 60%),var(--navy)}
.wordmark{font-family:var(--display);font-weight:800;letter-spacing:-.03em;line-height:1}
.cover{padding:24mm 22mm 0}
.cover .brandrow{display:flex;align-items:center;gap:4mm}
.cover .brandrow svg{width:13mm;height:13mm}
.cover .brandrow .wordmark{font-size:17pt}
.cover .eyebrow{margin-top:86mm;font-size:8.4pt;font-weight:700;letter-spacing:.24em;text-transform:uppercase;color:var(--cyan)}
.cover .title{font-family:var(--display);font-size:60pt;font-weight:800;letter-spacing:-.035em;line-height:1;margin:5mm 0 0}
.cover .title span{color:var(--cyan)}
.cover .tag{font-size:15pt;color:var(--sky);margin-top:8mm;letter-spacing:-.01em}
.cover .sub{font-size:10.5pt;color:#ffffffb8;margin-top:3mm;max-width:120mm;line-height:1.5}
.cover .ghost{position:absolute;right:-34mm;top:30mm;width:150mm;height:150mm;opacity:.11}
.meta{position:absolute;left:22mm;right:22mm;bottom:20mm;display:grid;grid-template-columns:1fr 1.5fr 1.2fr;gap:8mm;
 border-top:.25mm solid #ffffff30;padding-top:5mm;font-size:7.8pt;color:var(--sky);line-height:1.55}
.meta span{display:block;font-size:6.4pt;font-weight:700;letter-spacing:.18em;text-transform:uppercase;color:#ffffff8c;margin-bottom:1mm}
.meta b{display:block;color:#fff;font-size:9pt;font-weight:650}

/* contents */
.contents{page:auto;break-after:page}
.contents .kicker{color:var(--accent)}
.contents h1{font-family:var(--display);font-size:30pt;font-weight:800;letter-spacing:-.03em;line-height:1;margin:0 0 3mm}
.contents .intro{color:var(--muted);font-size:10.6pt;max-width:128mm;margin-bottom:7mm;line-height:1.5}
.toc{display:grid;grid-template-columns:1fr 1fr;gap:0 11mm;align-items:start}
.toc h3{font-size:6.8pt;letter-spacing:.2em;text-transform:uppercase;color:var(--accent);margin:0 0 1mm;font-weight:700}
.toc h4{font-family:var(--display);font-size:15pt;font-weight:750;letter-spacing:-.02em;margin:0 0 2mm;padding-bottom:3mm;
 border-bottom:.6mm solid;border-image:var(--brand) 1}
.toc ol{list-style:none;margin:0;padding:0}
.toc li{display:flex;gap:2.6mm;align-items:baseline;padding:1.35mm 0;margin:0;border-bottom:.2mm solid var(--line);font-size:8.9pt}
.toc li::before{content:none}
.toc li i{font-style:normal;font-weight:700;font-size:7.2pt;color:var(--accent);width:5mm;flex:none;font-variant-numeric:tabular-nums}
.toc li span{flex:1}
.toc li em{font-style:normal;font-weight:600;color:var(--muted);font-size:8pt;font-variant-numeric:tabular-nums}
.terms{margin-top:7mm;display:grid;grid-template-columns:repeat(3,1fr);gap:3.5mm}
.terms div{background:var(--tint);border-radius:2.4mm;padding:3.6mm 4.2mm;font-size:7.9pt;line-height:1.45;color:var(--muted)}
.terms b{display:block;color:var(--ink);font-size:8.6pt;margin-bottom:.8mm}
.unique-badge{display:inline-block;vertical-align:middle;margin-left:1.8mm;padding:.5mm 1.5mm;border-radius:3mm;
 background:var(--brand);color:#fff;font:700 5.8pt/1.2 var(--font);letter-spacing:.1em;text-transform:uppercase;white-space:nowrap}
.unique-legend{margin:4mm 0 0;color:var(--muted);font-size:7.6pt;line-height:1.45;break-inside:avoid}
.unique-legend .unique-badge{margin:0 1.6mm 0 0}

/* part dividers */
.divider{padding:0 22mm;display:flex;flex-direction:column;justify-content:center}
.divider .label{font-size:8.6pt;font-weight:700;letter-spacing:.26em;text-transform:uppercase;color:var(--cyan)}
.divider .wordmark{font-size:48pt;margin:6mm 0 7mm}
.divider p{font-size:12.5pt;color:var(--sky);max-width:118mm;line-height:1.5;margin:0}
.divider svg{position:absolute;right:-26mm;bottom:-26mm;width:130mm;height:130mm;opacity:.13}
.divider.reference-divider{background:radial-gradient(ellipse 80% 55% at 100% 0%,#1B2B4D,transparent 62%),#0A1226}
.divider.reference-divider .label{color:#9FB6D6}

/* chapters */
.chapter{break-before:page}
.guide{page:guide-page}
.reference{page:reference-page;counter-reset:ref-topic}
.chapter header{position:relative;break-inside:avoid;break-after:avoid;margin-bottom:5mm;padding-bottom:4.4mm;
 border-bottom:.25mm solid var(--line)}
.chapter header::after{content:"";position:absolute;left:0;bottom:-.3mm;width:22mm;height:.7mm;border-radius:1mm;background:var(--brand)}
.num{float:right;font-family:var(--display);font-size:34pt;font-weight:800;letter-spacing:-.03em;line-height:.9;margin:0 0 0 8mm;
 color:var(--blue)}
.kicker{font-size:6.8pt;font-weight:700;letter-spacing:.2em;text-transform:uppercase;color:var(--muted);margin:0 0 2.4mm}
h2{font-family:var(--display);font-size:25pt;line-height:1.06;font-weight:800;letter-spacing:-.028em;margin:0 0 2.6mm;max-width:140mm}
.lead{font-size:11.4pt;line-height:1.45;color:var(--muted);margin:0;max-width:140mm;letter-spacing:-.005em}
h3{font-size:10.4pt;line-height:1.25;font-weight:700;letter-spacing:-.012em;margin:0 0 1.4mm;break-after:avoid}
.guide{font-size:9.3pt;line-height:1.5}
.guide .body>p{max-width:150mm}
.guide .body::after{content:"";display:block;clear:both}
.guide .topics{display:grid;grid-template-columns:1fr 1fr;gap:3.2mm;margin:2mm 0 4mm;clear:both}
.guide .topic{background:var(--tint);border-radius:2.8mm;padding:3.8mm 4.4mm 2.8mm;break-inside:avoid;position:relative}
.guide .topic p:last-child,.guide .topic ul:last-child{margin-bottom:.2em}
.guide .topic:last-child:nth-child(odd),.guide .topic.wide{grid-column:1/-1}
.guide .topic.unique-feature{background:linear-gradient(135deg,#E4F7FB,#EDF3FF);box-shadow:inset 0 0 0 .3mm #7CC4E6}
.reference{font-size:8.6pt;line-height:1.47}
.reference .num{font-size:26pt;color:#94A3B8}
.reference header::after{background:#334155}
.reference h2{font-size:20pt}
.reference .lead{font-size:10.4pt}
.reference .topics{margin-bottom:2mm}
.reference table{font-size:8.2pt;margin:1mm 0 3mm}
.reference .note{margin:2mm 0 2mm;padding-top:2.8mm;padding-bottom:2.4mm}
.reference .sources{margin-top:2.5mm}
.reference .topic{counter-increment:ref-topic;display:grid;grid-template-columns:36mm 1fr;gap:0 6mm;padding:2.6mm 0 1mm;
 border-top:.2mm solid var(--line)}
.reference .topic:first-child{border-top:0;padding-top:0}
.reference .topic h3{font-size:8.8pt;color:var(--ink);padding-top:.2mm}
.reference .topic h3::before{content:counter(ref-topic,decimal-leading-zero);display:block;color:var(--accent);
 font-size:6.6pt;letter-spacing:.14em;font-weight:700;margin-bottom:.8mm}

/* tables */
table{width:100%;border-collapse:collapse;margin:1.5mm 0 4.5mm;font-size:8.5pt;line-height:1.42}
th{text-align:left;font-size:6.5pt;letter-spacing:.14em;text-transform:uppercase;color:var(--muted);
 padding:0 2.6mm 1.8mm;font-weight:700;border-bottom:.45mm solid var(--ink)}
td{padding:2mm 2.6mm;border-bottom:.2mm solid var(--line);vertical-align:top}
th:first-child,td:first-child{padding-left:0}
tr{break-inside:avoid}
td:first-child{font-weight:600;white-space:nowrap}
.reference td:first-child,.guide table td:first-child{white-space:normal}
.guide table td:first-child{width:32%}
.reference td{padding:1.25mm 2.6mm}.reference td:first-child{padding-left:0}
.portrait~table td:first-child{width:22%}

/* figures, stats, notes */
.stats{display:grid;grid-template-columns:repeat(4,1fr);margin:4mm 0 3mm;border-radius:3.2mm;overflow:hidden;color:#fff;
 background:radial-gradient(ellipse at top left,var(--glow-a),transparent 62%),var(--navy);break-inside:avoid}
.stats div{padding:4.2mm 4.4mm 4mm;border-left:.2mm solid #ffffff22}
.stats div:first-child{border-left:0}
.stats b{display:block;font-family:var(--display);font-size:26pt;line-height:1;font-weight:800;letter-spacing:-.03em;
 margin-bottom:2.2mm;color:var(--cyan)}
.stats span{font-size:7.8pt;line-height:1.4;color:var(--sky);display:block}
.note{position:relative;background:var(--tint);border-radius:2.4mm;padding:3.6mm 4.8mm 3.2mm 6.4mm;margin:3mm 0 4mm;
 break-inside:avoid;font-size:8.6pt;line-height:1.5;overflow:hidden}
.note::before{content:"";position:absolute;left:0;top:0;bottom:0;width:1.2mm;background:linear-gradient(var(--cyan),var(--blue))}
.note b{display:block;font-size:6.5pt;letter-spacing:.18em;text-transform:uppercase;color:var(--accent);margin-bottom:1mm}
.note p{margin:0}
.reference .note::before{background:#475569}.reference .note b{color:#334155}
.sources{font-size:6.9pt;line-height:1.45;color:#64748B;border-top:.2mm solid var(--line);padding-top:2.2mm;margin-top:4mm;
 break-inside:avoid;break-before:avoid}
.sources b{letter-spacing:.16em;text-transform:uppercase;font-size:6.1pt;margin-right:1.6mm;color:var(--muted)}
figure{margin:0 0 4mm;break-inside:avoid}
figure img{display:block;width:100%;border-radius:3mm;box-shadow:0 0 0 .2mm #0B122022,0 2mm 6mm #0B122018;max-height:50mm;
 object-fit:cover;object-position:top}
figure img[src*=hero]{max-height:74mm}
figcaption{font-size:7.1pt;color:#64748B;margin-top:1.8mm}
.portrait{float:right;width:42mm;margin:0 0 4mm 8mm}
.portrait img{max-height:none;border-radius:5mm;border:1.3mm solid var(--navy)}

.tail{display:inline-block;width:100%;vertical-align:top;break-inside:avoid}

/* back cover */
.back{display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center;break-after:auto}
.back svg{width:24mm;height:24mm}
.back .wordmark{font-size:32pt;margin-top:6mm}
.back .tag{font-size:12pt;color:var(--sky);margin:3mm 0 14mm}
.back p{font-size:8.5pt;color:var(--sky);max-width:112mm;line-height:1.6;margin:0 0 2.5mm}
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
    tagline = html.escape(smoothcast_assets.TAGLINE)
    css = CSS.replace("__VERSION__", manual["version"])
    for key in ("text", "muted", "accent", "boot_bg", "boot_glow_from", "boot_glow_to", "boot_text"):
        css = css.replace(f"__{key.upper()}__", tokens[key])
    version, date = html.escape(manual["version"]), html.escape(manual["date"])
    ghost = _mark("mGhost").replace("<svg", '<svg class="ghost"', 1)
    body = [f'<section class="full cover">{ghost}'
            f'<div class="brandrow">{_mark("mCover")}<div class="wordmark">SmoothCast</div></div>'
            '<div class="eyebrow">Product guide and technical reference</div>'
            '<div class="title">The SmoothCast<br><span>Manual</span></div>'
            f'<div class="tag">{tagline}</div>'
            '<div class="sub">Your media on every screen, and the whole room in control.</div>'
            f'<div class="meta"><div><span>Edition</span><b>{version}</b>{date}</div>'
            f'<div><span>Build identity</span><b>{html.escape(manual["identity"])}</b></div>'
            f'<div><span>Source</span><b>{manual["commit"][:12]}</b>develop branch</div></div></section>']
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
    body.append(f'<section class="full back">{_mark("mBack")}<div class="wordmark">SmoothCast</div>'
                f'<div class="tag">{tagline}</div>'
                "<p><b>github.com/gmanldn/smoothcast</b></p>"
                "<p>Free software under the GNU General Public License, version 3 or later, "
                "distributed without warranty. Copyright © 2026 gmanldn.</p>"
                f"<p>Edition {version}  ·  {date}</p></section>")
    return ('<!doctype html><html lang="en-GB"><head><meta charset="utf-8">'
            "<title>SmoothCast: product guide and technical reference</title>"
            '<meta name="author" content="SmoothCast"><meta name="description" content='
            f'"SmoothCast user guide and technical reference, edition {version}">'
            f'<base href="{MANUAL.as_uri()}/"><style>{css}</style></head>'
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
            marker = re.compile(rf"(?:^\s*{number:02d}\s+\S|\s{number:02d}\s*$)", re.M)
            title = " ".join(chapter["title"].split())
            for sheet_index, sheet in enumerate(sheets):
                if sheet_index > 1 and marker.search(sheet) and title in " ".join(
                        word for word in sheet.split() if word != f"{number:02d}"):
                    footer = re.findall(r"·\s+(\d+)\s*$", sheet.strip())
                    found[number] = int(footer[-1]) if footer else sheet_index + 1
                    break
    return found


STAMP = MANUAL / "edition.json"


def edition_of(version: str) -> str:
    """``v2.5.56`` -> ``2.5``: only MAJOR.MINOR decides whether the PDF is stale."""
    found = re.search(r"(\d+)\.(\d+)", version)
    if not found:
        raise ValueError(f"no MAJOR.MINOR in {version!r}")
    return f"{found.group(1)}.{found.group(2)}"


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
