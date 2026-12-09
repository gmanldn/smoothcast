"""Canonical SmoothCast brand artwork, local, scalable and deterministic."""
from __future__ import annotations

import random


def _live_svg(p: str) -> str:
    """A quiet, cinematic night-time rail concourse in the same brand palette."""
    return f'''<svg class="sc-cityscape" data-sc-scene="live" viewBox="0 0 960 540" preserveAspectRatio="xMidYMid slice" aria-hidden="true" focusable="false">
<defs>
 <linearGradient id="{p}-night" x2="0%" y2="100%"><stop stop-color="#101A27"/><stop offset=".55" stop-color="#2B4053"/><stop offset="1" stop-color="#101C27"/></linearGradient>
 <radialGradient id="{p}-glow" cx="78%" cy="43%" r="60%"><stop stop-color="#77A9B4" stop-opacity=".75"/><stop offset="1" stop-color="#2B4053" stop-opacity="0"/></radialGradient>
 <linearGradient id="{p}-floor" x1="0%" y1="0%" x2="0%" y2="100%"><stop stop-color="#344453"/><stop offset="1" stop-color="#101A27"/></linearGradient>
</defs>
<rect width="960" height="540" fill="url(#{p}-night)"/>
<rect width="960" height="540" fill="url(#{p}-glow)"/>
<!-- Original architectural perspective: a glass roof and illuminated platforms. -->
<path d="M0 0H960V90L720 220 0 120Z" fill="#182936"/>
<g fill="none" stroke="#8FA5AE" stroke-width="3" opacity=".67">
 <path d="M90 0L720 220 280 0M480 0L720 220 690 0M920 0L720 220 960 80"/>
 <path d="M0 50L960 108M0 96L960 153M0 150L960 195" stroke-width="1.5"/>
</g>
<path d="M0 318L720 220 960 294V540H0Z" fill="url(#{p}-floor)"/>
<g fill="#20303C" stroke="#5F8796" stroke-width="2">
 <path d="M370 105L398 111V354L370 365Z"/>
 <path d="M545 154L563 158V295L545 302Z"/>
 <path d="M640 187L651 190V260L640 265Z"/>
 <path d="M872 115L904 99V382L872 360Z"/>
 <path d="M790 173L805 165V290L790 280Z"/>
</g>
<g fill="none" stroke-linecap="round">
 <path d="M0 522L720 220 960 480M190 540L720 220 900 540" stroke="#77A9B4" stroke-width="3" opacity=".65"/>
 <path d="M0 414L720 220 960 366M0 460L720 220 960 415" stroke="#D5B18B" stroke-width="2" opacity=".55"/>
 <path d="M0 353L720 220 960 321M0 380L720 220 960 343" stroke="#8FA5AE" stroke-width="1.5" opacity=".45"/>
 <path d="M420 400H950M525 350H921M607 305H851M660 270H799" stroke="#5F8796" opacity=".42"/>
 <path d="M420 137L540 169M581 179L645 197M801 188L866 153M905 131L960 100" stroke="#C3A591" stroke-width="4" opacity=".8"/>
</g>
<path d="M0 0H960V540H0Z" fill="#101A27" opacity=".12"/>
</svg>'''


def city_svg(scope: str) -> str:
    """An atmospheric riverfront; unique paint IDs for every inline instance."""
    if scope not in {"boot", "idle", "header", "live", "manual-cover", "manual-back"}:
        raise ValueError("unknown brand scene")
    p = "sc-city-" + scope
    if scope == "live":
        return _live_svg(p)
    rng = random.Random(2026)
    layers = []
    for depth, base, count, palette in (
        (0, 309, 42, ("#344453", "#2A3947", "#3C4654")),
        (1, 334, 31, ("#182936", "#20303C", "#273641")),
    ):
        x = -20
        for i in range(count):
            w = rng.randint(16, 39) if depth else rng.randint(12, 29)
            h = rng.randint(28, 112) if depth else rng.randint(18, 70)
            if 320 < x < 650:
                h = min(h, 48)
            y = base - h
            colour = palette[i % len(palette)]
            layers.append(f'<path fill="{colour}" d="M{x} {base}V{y+7}h{w//3}v-7h{w-w//3}V{base}Z"/>')
            for yy in range(y+14, base-6, 12):
                for xx in range(x+5, x+w-3, 8):
                    if rng.random() < .25:
                        light = "#D5B18B" if rng.random() < .72 else "#77A9B4"
                        layers.append(f'<rect x="{xx}" y="{yy}" width="2" height="2.5" fill="{light}" opacity=".55"/>')
            x += w + rng.randint(2, 7)
            if x > 980:
                break
    buildings = "".join(layers)
    reflections = []
    for _ in range(90):
        x = rng.randint(0, 960)
        y = rng.randint(340, 525)
        w = rng.randint(5, 65)
        colour = rng.choice(("#A78A78", "#5F8796", "#B47C77", "#314C5C"))
        reflections.append(f'<path d="M{x} {y}h{w}" stroke="{colour}" stroke-width="1" opacity="{rng.uniform(.025,.15):.3f}"/>')
    return f'''<svg class="sc-cityscape" data-sc-scene="{scope}" viewBox="0 0 960 540" preserveAspectRatio="xMidYMid slice" aria-hidden="true" focusable="false">
<defs>
 <linearGradient id="{p}-sky" x1="0%" y1="0%" x2="0%" y2="100%"><stop stop-color="#101A27"/><stop offset=".34" stop-color="#2B4053"/><stop offset=".58" stop-color="#846B78"/><stop offset=".66" stop-color="#B38B80"/><stop offset="1" stop-color="#1C2E3C"/></linearGradient>
 <radialGradient id="{p}-haze" cx="74%" cy="63%" r="56%"><stop stop-color="#D0A08C" stop-opacity=".42"/><stop offset="1" stop-color="#D0A08C" stop-opacity="0"/></radialGradient>
 <linearGradient id="{p}-water" x1="0%" y1="0%" x2="0%" y2="100%"><stop stop-color="#45505C"/><stop offset=".28" stop-color="#293D4B"/><stop offset="1" stop-color="#101C27"/></linearGradient>
 <linearGradient id="{p}-shade" x1="0%" y1="0%" x2="0%" y2="100%"><stop stop-color="#0B141D" stop-opacity=".20"/><stop offset=".53" stop-color="#0B141D" stop-opacity=".06"/><stop offset="1" stop-color="#0B141D" stop-opacity=".44"/></linearGradient>
 <radialGradient id="{p}-centre" cx="50%" cy="42%" r="61%"><stop stop-color="#101B26" stop-opacity=".64"/><stop offset=".72" stop-color="#101B26" stop-opacity=".05"/><stop offset="1" stop-color="#101B26" stop-opacity="0"/></radialGradient>
</defs>
<rect width="960" height="540" fill="url(#{p}-sky)"/>
<rect width="960" height="334" fill="url(#{p}-haze)"/>
<path d="M-40 92Q135 51 290 100T645 84T1000 106M-30 154Q170 113 365 159T730 146T1000 151" fill="none" stroke="#C2B4BA" stroke-width="13" opacity=".055"/>
{buildings}
<!-- London silhouettes, original vector geometry. -->
<path fill="#182733" d="M700 334L738 124 762 334Z"/><path d="M738 124L739 334M728 180L752 334" stroke="#8FA5AE" stroke-width="1" opacity=".62"/>
<path fill="#263744" d="M128 334v-134l14-15h24l14 15v134zM205 334v-109l8-10h27l7 10v109z"/>
<g fill="none" stroke="#C3A591" stroke-width="1.2" opacity=".72"><circle cx="590" cy="285" r="39"/><path d="M590 246v78m-39-39h78m-67-28 56 56m0-56-56 56M590 285l-20 49m20-49 20 49"/></g>
<path fill="#172731" d="M810 334v-79l9-12 9 12v79zm86 0v-79l9-12 9 12v79zM824 273h78v7h-78z"/>
<path d="M783 311Q813 310 819 264Q857 301 905 264Q913 310 951 311M783 319h168" fill="none" stroke="#A5A5A0" stroke-width="1.4" opacity=".75"/>
<rect y="334" width="960" height="206" fill="url(#{p}-water)"/>
<path d="M0 334H960" stroke="#C6AA94" stroke-opacity=".42" stroke-width="1.2"/>
{''.join(reflections)}
<g opacity=".18" fill="none" stroke-linecap="round"><path stroke="#D3A583" stroke-width="2" d="M138 339l2 55m-2 9 4 28m449-91-6 53m9 12-1 26m310-92 5 67"/><path stroke="#7EAAB7" stroke-width="2" d="M226 340l-4 70m515-69 4 85m-2 8 3 22"/></g>
<rect width="960" height="540" fill="url(#{p}-shade)"/>
<rect width="960" height="540" fill="url(#{p}-centre)"/>
</svg>'''
