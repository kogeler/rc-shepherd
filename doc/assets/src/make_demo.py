# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT
"""Animated terminal demo for the README: an SVG animated with CSS only.

Usage: python3 doc/assets/src/make_demo.py doc/assets/demo.svg
"""

import html
import sys
from pathlib import Path

FONT_SIZE = 15
CHAR_WIDTH = FONT_SIZE * 0.6
LINE_HEIGHT = 23
PAD = 22
TOP = 48
COLUMNS = 72
GREEN, DIM, FG, BG, BAR = "#4ade80", "#7d8590", "#d1d7e0", "#0f1115", "#161a21"
TYPE_DELAY, OUTPUT_DELAY, HOLD = 0.045, 0.18, 4.0

# ("cmd", text): a typed command; ("out", text, [(start, end, color)]): an output line;
# ("pause", seconds).
SCRIPT = [
    ("cmd", "curl -fsSL https://…/rouseabout/main/install.py | python3 -"),
    ("out", "installed rouseabout 0.13.0: ~/.local/bin/rouseabout", []),
    ("out", "the hub is logged in to Claude (its own configuration)", []),
    ("out", "service started", [(0, 15, GREEN)]),
    ("pause", 0.6),
    ("cmd", "rouseabout trust ~/code/web"),
    ("out", "/home/me/code/web is trusted", []),
    ("pause", 0.4),
    ("cmd", "rouseabout list"),
    ("out", "avail  ~/code/api   (available: rouseabout open api)", [(0, 5, GREEN)]),
    ("out", "avail  ~/code/web   (available: rouseabout open web)", [(0, 5, GREEN)]),
    ("out", "skip   ~/code/demo  (untrusted: rouseabout trust ~/code/demo)", [(0, 4, DIM), (20, 61, DIM)]),
    ("pause", 0.6),
    ("cmd", "rouseabout open api"),
    ("out", 'opened api as "api": pick it in the Claude app', []),
    ("pause", 0.6),
    ("cmd", "rouseabout status"),
    ("out", "supervisor pid 2731 · config ~/.config/rouseabout/config.toml", [(0, 61, DIM)]),
    ("out", "hub        · running · pid 2733 · up 40s · 182 MiB · hub", [(13, 20, GREEN), (20, 56, DIM)]),
    ("out", "api        · running · pid 2741 · up 6s · 296 MiB · started", [(13, 20, GREEN), (20, 59, DIM)]),
]


def timeline():
    """(kind, row, text, spans, start, duration) for each line, and the loop length."""
    events, t = [], 0.6
    for item in SCRIPT:
        if item[0] == "pause":
            t += item[1]
            continue
        if item[0] == "cmd":
            duration = len(item[1]) * TYPE_DELAY
            events.append(("cmd", len(events), item[1], [], t, duration))
            t += duration + 0.35
        else:
            events.append(("out", len(events), item[1], item[2], t, 0.0))
            t += OUTPUT_DELAY
    return events, t + HOLD


def colored(text, spans):
    parts, pos = [], 0
    for start, end, color in sorted(spans):
        if start > pos:
            parts.append((text[pos:start], FG))
        parts.append((text[start:end], color))
        pos = end
    if pos < len(text):
        parts.append((text[pos:], FG))
    return "".join(f'<tspan fill="{color}">{html.escape(part)}</tspan>' for part, color in parts if part)


def render():
    events, total = timeline()

    def pct(seconds):
        return f"{100 * seconds / total:.3f}%"

    loop = f"{total:.2f}s infinite"
    end = pct(total - 0.3)
    css, body = [], []
    for i, (kind, row, text, spans, start, duration) in enumerate(events):
        y = TOP + row * LINE_HEIGHT + FONT_SIZE
        css.append(f"@keyframes v{i}{{0%,{pct(max(start - 0.01, 0))}{{opacity:0}}"
                   f"{pct(start)},{end}{{opacity:1}}100%{{opacity:0}}}}")
        if kind == "cmd":
            width = (len(text) + 2) * CHAR_WIDTH
            prompt = 2 * CHAR_WIDTH
            css.append(f"@keyframes t{i}{{0%,{pct(start)}{{width:{prompt}px}}"
                       f"{pct(start + duration)},{end}{{width:{width}px}}100%{{width:{prompt}px}}}}")
            css.append(f"#c{i} rect{{animation:t{i} {loop};animation-timing-function:steps({len(text)},end)}}")
            body.append(f'<clipPath id="c{i}"><rect x="{PAD}" y="{y - FONT_SIZE}" height="{LINE_HEIGHT}" '
                        f'width="0"/></clipPath>')
            body.append(f'<g style="animation:v{i} {loop}" clip-path="url(#c{i})">'
                        f'<text x="{PAD}" y="{y}" textLength="{width:.1f}"><tspan fill="{GREEN}">$ </tspan>'
                        f'<tspan fill="{FG}">{html.escape(text)}</tspan></text></g>')
        else:
            body.append(f'<text x="{PAD}" y="{y}" textLength="{len(text) * CHAR_WIDTH:.1f}" '
                        f'style="animation:v{i} {loop};opacity:0">{colored(text, spans)}</text>')

    width = int(PAD * 2 + CHAR_WIDTH * COLUMNS)
    height = int(TOP + len(events) * LINE_HEIGHT + PAD)
    font = 'ui-monospace,SFMono-Regular,Menlo,Consolas,"DejaVu Sans Mono","Liberation Mono",monospace'
    label = "rouseabout demo: install from a clone, log the hub in, install the service, list projects, start one, " \
            "show status"
    still = "@media (prefers-reduced-motion: reduce){*{animation:none!important;opacity:1!important}" \
            "clipPath rect{width:100%!important}}"
    lights = "".join(f'<circle cx="{x}" cy="16" r="6" fill="#3a404b"/>' for x in (20, 40, 60))
    return "\n".join([
        "<!-- Copyright (c) 2026 kogeler · SPDX-License-Identifier: MIT -->",
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-label="{label}">',
        f"<style>text{{font:{FONT_SIZE}px {font};white-space:pre}}",
        *css,
        f"{still}</style>",
        f'<rect width="{width}" height="{height}" rx="10" fill="{BG}"/>',
        f'<rect width="{width}" height="32" rx="10" fill="{BAR}"/>'
        f'<rect y="22" width="{width}" height="10" fill="{BAR}"/>',
        lights,
        *body,
        "</svg>",
    ])


if __name__ == "__main__":
    svg = render()
    Path(sys.argv[1]).write_text(svg, encoding="utf-8")
    print(f"{len(svg.encode())} bytes")
