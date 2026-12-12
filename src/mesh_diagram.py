"""Connection diagram of the mesh as a self-contained SVG string (#710). GTK-free.

Nodes sit on a ring, their targets and clients orbit them, and measured links are
drawn between nodes. State is always carried by text and dash style, never colour
alone. All text is XML-escaped; the output has no scripts or external references.
"""
from __future__ import annotations

import math
from typing import Any
from xml.sax.saxutils import escape

W, H = 640, 420
BACKGROUND = "#f5f7fb"  # Explicit canvas: dark text is readable in either app theme.
COLOURS = {"ok": "#2e9d5b", "bad": "#d33f49", "node": "#3b6fd4", "self": "#7a4fd1",
           "target": "#c98a1b", "client": "#6b7685", "text": "#1d232b"}


def _t(x: float, y: float, text: str, size: int = 11, anchor: str = "middle", weight: str = "400",
       limit: int = 0) -> str:
    """Text element; with *limit* long text is clipped and the full text kept in an SVG <title>."""
    full = ""
    if limit:
        text, full = _fit(text, limit)
    title = f"<title>{escape(full)}</title>" if full else ""
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" text-anchor="{anchor}" '
            f'font-weight="{weight}" fill="{COLOURS["text"]}">{escape(text)}{title}</text>')


def _fit(text: str, limit: int) -> tuple[str, str]:
    """Clip *text* to *limit* characters for the fixed-width canvas; the full text goes in an SVG <title>."""
    if len(text) <= limit:
        return text, ""
    return text[:limit - 1] + "\u2026", text


def _legend(x: float, y: float, text: str) -> str:
    short, full = _fit(text, 100)
    line = _t(x, y, short, 10, anchor="start")
    if full:
        line = line.replace("</text>", f"<title>{escape(full)}</title></text>")
    return line


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def summary(items, observations) -> str:
    """Counts of what the profiles report, nothing inferred: devices, receivers, clients, failing links."""
    failing = sum(1 for reports in observations.values() if not all(link.healthy for _, link in reports))
    parts = [_plural(len(items), "device"), _plural(sum(len(p.targets) for p in items), "receiver"),
             _plural(sum(len(p.clients) for p in items), "client"), _plural(failing, "failing link")]
    return " \u00b7 ".join(parts)


def render(profiles, *, max_orbit: int = 6) -> str:
    """*profiles* is an iterable of ``node_profile.NodeProfile``."""
    items = list(profiles)
    if not items:
        background = f'<rect width="{W}" height="{H}" rx="12" fill="{BACKGROUND}"/>'
        return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" role="img" '
                f'aria-label="No devices found yet">{background}{_t(W / 2, H / 2, "No devices found yet", 14)}</svg>')
    attachments = [
        (p.name, "receiver", target)
        for p in items for target in p.targets
    ] + [
        (p.name, "client", client)
        for p in items for client in p.clients
    ]
    height = H + (24 + 16 * len(attachments) if attachments else 0)
    background = f'<rect width="{W}" height="{height}" rx="12" fill="{BACKGROUND}"/>'
    cx, cy = W / 2, H / 2
    radius = 0 if len(items) == 1 else min(W, H) * 0.30
    pos = {}
    for i, p in enumerate(items):
        a = -math.pi / 2 + 2 * math.pi * i / len(items)
        pos[p.node_id] = (cx + radius * math.cos(a), cy + radius * math.sin(a), a)
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {height}" role="img" '
           f'aria-label="Mesh diagram: {len(items)} device{"" if len(items) == 1 else "s"}; '
           f'{len(attachments)} receiver and client attachments listed below">', background]
    # Reachability is measured independently in each direction. A successful
    # observation must not hide a failed reverse path when records are reordered.
    names = {p.node_id: p.name for p in items}
    observations: dict[tuple[str, ...], list[tuple[str, Any]]] = {}
    for p in items:
        for link in p.links:
            if link.peer_kind != "node" or link.peer not in pos or link.peer == p.node_id:
                continue
            key = tuple(sorted((p.node_id, link.peer)))
            observations.setdefault(key, []).append((p.node_id, link))
    for (left, right), reports in sorted(observations.items()):
        (x1, y1, _), (x2, y2, _) = pos[left], pos[right]
        healthy = all(link.healthy for _, link in reports)
        colour = COLOURS["ok"] if healthy else COLOURS["bad"]
        dash = "" if healthy else ' stroke-dasharray="6 4"'
        out.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
                   f'stroke="{colour}" stroke-width="2"{dash}/>')
        for i, (source, link) in enumerate(sorted(reports, key=lambda item: item[0])):
            label = f"{names[source]} → {names[link.peer]}: {link.text}"
            out.append(_t((x1 + x2) / 2, (y1 + y2) / 2 - 4 + i * 12, label, 10, limit=60))
    out.append(_t(12, 18, summary(items, observations), 12, anchor="start", weight="700"))
    for p in items:
        x, y, a = pos[p.node_id]
        mine = p.role == "This device"
        nature = "; ".join(part for part in (
            p.name, p.role, p.platform, f"version {p.version}" if p.version else "",
            f"up {p.uptime}" if p.uptime else "", ", ".join(p.addresses), p.ports) if part)
        out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="26" fill="{COLOURS["self" if mine else "node"]}">'
                   f'<title>{escape(nature)}</title></circle>')
        out.append(_t(x, y + 4, p.role if p.role != "Node" else "Node", 10, weight="700").replace(
            f'fill="{COLOURS["text"]}"', 'fill="#fff"'))
        out.append(_t(x, y + 42, p.name, 12, weight="700", limit=24))
        sat = [("target", t) for t in p.targets] + [("client", c) for c in p.clients]
        for j, (kind, label) in enumerate(sat[:max_orbit]):
            b = a + (j - (min(len(sat), max_orbit) - 1) / 2) * 0.5
            sx, sy = x + 62 * math.cos(b), y + 62 * math.sin(b)
            out.append(f'<line x1="{x:.1f}" y1="{y:.1f}" x2="{sx:.1f}" y2="{sy:.1f}" stroke="{COLOURS[kind]}" '
                       f'stroke-width="1"/><circle cx="{sx:.1f}" cy="{sy:.1f}" r="6" fill="{COLOURS[kind]}"/>')
            out.append(_t(sx, sy + 17, label.split(" (")[0], 9, limit=18))
        if len(sat) > max_orbit:
            out.append(_t(x, y + 56, f"+{len(sat) - max_orbit} more", 9))
    if attachments:
        out.append(_t(12, H + 18, "Receiver and client connections", 12, anchor="start", weight="700"))
        for index, (host, kind, name) in enumerate(attachments):
            out.append(_legend(12, H + 38 + index * 16, f"{host} → {kind}: {name}"))
    out.append("</svg>")
    return "".join(out)
