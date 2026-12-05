"""Small, deterministic, locally rendered brand scene; no network or bitmap dependency."""
from __future__ import annotations

import random


def city_svg(scope: str) -> str:
    """Decorative skyline with per-instance paint IDs; scope is an internal constant."""
    if scope not in {"boot", "idle"}:
        raise ValueError("unknown brand scene")
    p = "sc-city-" + scope
    rng = random.Random(2076)
    layers = []
    for depth, base, count, palette in ((0, 290, 33, ("#162d4d", "#12243e", "#203555")),
                                        (1, 324, 24, ("#0b192f", "#10243a", "#132943"))):
        x = -24
        for i in range(count):
            w = rng.randint(18, 49) if depth else rng.randint(14, 36)
            h = rng.randint(40, 154) if depth else rng.randint(25, 98)
            if depth and i in (4, 8, 17, 20):
                h += 55
            y = base - h
            color = palette[i % len(palette)]
            layers.append(f'<path fill="{color}" d="M{x} {base}V{y+12}h{w//3}v-12h{w-w//3}v{h}Z"/>')
            if depth and i in (4, 8, 17, 20):
                layers.append(f'<path stroke="#49b6e5" opacity=".65" d="M{x+w-8} {y}v-24"/>')
            for yy in range(y + 21, base - 8, 13):
                for xx in range(x + 6, x + w - 3, 8):
                    if rng.random() < .35:
                        glow = "#4fcbf4" if rng.random() < .7 else "#a357a3"
                        layers.append(f'<rect x="{xx}" y="{yy}" width="2" height="3" fill="{glow}" opacity=".5"/>')
            x += w + rng.randint(3, 10)
            if x > 970:
                break
    buildings = "".join(layers)
    return f'''<svg class="sc-cityscape" data-sc-scene="{scope}" viewBox="0 0 960 540" preserveAspectRatio="xMidYMid slice" aria-hidden="true" focusable="false" xmlns="http://www.w3.org/2000/svg">
<defs>
 <linearGradient id="{p}-sky" x2="0" y2="1"><stop stop-color="#050b19"/><stop offset=".53" stop-color="#173956"/><stop offset="1" stop-color="#080f24"/></linearGradient>
 <radialGradient id="{p}-haze"><stop stop-color="#226da0" stop-opacity=".46"/><stop offset="1" stop-color="#112c49" stop-opacity="0"/></radialGradient>
 <linearGradient id="{p}-water" x2="0" y2="1"><stop stop-color="#132944"/><stop offset="1" stop-color="#050c18"/></linearGradient>
 <linearGradient id="{p}-shade" x2="0" y2="1"><stop stop-color="#030a16" stop-opacity=".35"/><stop offset=".5" stop-color="#030a16" stop-opacity=".08"/><stop offset="1" stop-color="#030a16" stop-opacity=".72"/></linearGradient>
</defs>
<rect width="960" height="540" fill="url(#{p}-sky)"/>
<ellipse cx="310" cy="225" rx="420" ry="190" fill="url(#{p}-haze)"/>
<ellipse cx="760" cy="270" rx="245" ry="100" fill="#7c356e" opacity=".09"/>
<path d="M0 105Q300 60 580 120T960 103M-50 156Q310 110 560 165T1030 150" fill="none" stroke="#577a9a" stroke-width="16" opacity=".05"/>
{buildings}
<rect y="324" width="960" height="216" fill="url(#{p}-water)"/>
<path d="M0 324H960" stroke="#5dcfff" stroke-opacity=".26" stroke-width="2"/>
<path d="M0 356L960 327M0 405L960 365M0 471L960 420" stroke="#316687" stroke-opacity=".13" stroke-width="2"/>
<g opacity=".18" fill="none" stroke-linecap="round"><path stroke="#56c7ee" stroke-width="3" d="M95 333l-8 60m12 9-9 32m216-105 7 54m-5 9 6 34m414-89 8 70m-4 12 8 33"/><path stroke="#bf60b6" stroke-width="4" d="M177 331l-12 39m8 11-13 45m649-95 11 57m-2 10 7 25"/></g>
<path d="M640 319Q790 290 960 289L960 300Q790 301 640 330Z" fill="#091426"/>
<path d="M640 319Q790 290 960 289" stroke="#4fa9cf" stroke-opacity=".53" fill="none" stroke-width="1.5"/>
<path d="M722 315v47m118-60v57m95-65v59" stroke="#0b182b" stroke-width="8"/>
<rect width="960" height="540" fill="url(#{p}-shade)"/>
</svg>'''
