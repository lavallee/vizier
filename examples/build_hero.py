#!/usr/bin/env python3
"""Build the README / site hero: a table in, honest figures out.

Deterministic, offline, stdlib + vizier only. Runs the real `vizier explore` and
`vizier show` on `examples/rent-trends.csv` and composes their actual output —
the table, the ranked options, the #1 figure as drawn, its honesty notes, and a
strip of the explore contact sheet — into one self-contained SVG.

Nothing in the hero is hand-drawn: re-run this after a change to `show` or
`explore` and the hero shows what the product now does.

Usage:
    python examples/build_hero.py                 # writes examples/vizier-hero.svg and docs/vizier-hero.svg
    python examples/build_hero.py --out-dir /tmp  # writes into a scratch dir
"""

from __future__ import annotations

import argparse
import csv
import re
import tempfile
from html import escape
from pathlib import Path

from vizier.show import show
from vizier.show.explore import explore

REPO = Path(__file__).resolve().parent.parent
CSV_PATH = REPO / "examples" / "rent-trends.csv"
CLAIM = "Rents rose fastest downtown"

W, H = 1200, 760
SURFACE = "#fcfcfb"
INK = "#1a1a19"
MUTED = "#5f5e5a"
FAINT = "#8a8984"
BORDER = "#d6d5d0"
PANEL = "#ffffff"
ACCENT = "#1f5fbf"
SANS = "system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif"
MONO = "ui-monospace, SFMono-Regular, Menlo, monospace"

EXPLORE_PICKS = ("dist-", "rel-", "brk-", "trend-")


def _t(x, y, s, *, size=12, weight=400, fill=INK, family=SANS, anchor="start"):
    return (
        f'<text x="{x}" y="{y}" font-family="{family}" font-size="{size}" '
        f'font-weight="{weight}" fill="{fill}" text-anchor="{anchor}">{escape(s)}</text>'
    )


def _wrap(s: str, width: int) -> list[str]:
    words, lines, cur = s.split(), [], ""
    for w in words:
        if len(cur) + len(w) + 1 > width and cur:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    return lines


def _nest(svg_text: str, prefix: str, x: float, y: float, w: float, h: float) -> str:
    """Embed a standalone SVG at (x, y, w, h), namespacing its ids so several can coexist."""
    svg_text = re.sub(r"<\?xml[^>]*>", "", svg_text).strip()
    svg_text = re.sub(r'\bid="([^"]+)"', lambda m: f'id="{prefix}-{m.group(1)}"', svg_text)
    svg_text = re.sub(r"url\(#([^)]+)\)", lambda m: f"url(#{prefix}-{m.group(1)})", svg_text)
    svg_text = re.sub(r'href="#([^"]+)"', lambda m: f'href="#{prefix}-{m.group(1)}"', svg_text)
    vb = re.search(r'viewBox="([^"]+)"', svg_text)
    open_tag = re.match(r"<svg\b[^>]*>", svg_text)
    assert open_tag and vb, "expected a standalone <svg> with a viewBox"
    new_open = (
        f'<svg x="{x}" y="{y}" width="{w}" height="{h}" viewBox="{vb.group(1)}" '
        f'preserveAspectRatio="xMidYMin meet">'
    )
    return new_open + svg_text[open_tag.end():]


def build(out_paths: list[Path]) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        res = show(CSV_PATH, claim=CLAIM, out_dir=tmp / "show", top=3)
        ex = explore(CSV_PATH, out_dir=tmp / "explore")
        show_svgs = sorted((tmp / "show").glob("*.svg"))
        explore_svgs = {p.name: p for p in (tmp / "explore").glob("*.svg")}
        lead_svg = show_svgs[0].read_text(encoding="utf-8")
        thumbs = []
        for pref in EXPLORE_PICKS:
            names = sorted(n for n in explore_svgs if n.startswith(pref))
            hit = [n for n in names if "median-rent" in n] or names
            if hit:
                thumbs.append(explore_svgs[hit[0]].read_text(encoding="utf-8"))

    options = list(res.get("options") or [])
    options.sort(key=lambda o: o.get("rank", 99))
    lead = options[0]
    notes = [n for o in options[:1] for n in (o.get("notes") or [])]
    n_views = len(ex.get("views") or [])

    with CSV_PATH.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))

    p = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
        f'role="img" aria-label="vizier takes a table and a claim, ranks the ways to show it, draws the best from the real rows with honesty notes, and explores the table before there is a claim.">',
        f'<rect width="{W}" height="{H}" fill="{SURFACE}"/>',
        _t(28, 40, "vizier — a table in, honest figures out", size=22, weight=700),
        _t(28, 62, "Real output of `vizier show` and `vizier explore` on examples/rent-trends.csv · no model, no network · regenerate with examples/build_hero.py", size=11.5, fill=MUTED),
    ]

    # 1. The table + the ask
    p.append(f'<rect x="20" y="82" width="300" height="440" rx="8" fill="{PANEL}" stroke="{BORDER}"/>')
    p.append(_t(36, 108, "1 · Your table", size=13, weight=700))
    for i, r in enumerate(rows[:13]):
        cells = [c[:10] for c in r[:3]]
        y = 132 + i * 19
        weight = 700 if i == 0 else 400
        for j, c in enumerate(cells):
            p.append(_t(36 + j * 92, y, c, size=11, family=MONO, weight=weight, fill=INK if i else MUTED))
    p.append(_t(36, 132 + 13 * 19, f"… {len(rows) - 1} rows, {len(rows[0])} columns", size=11, fill=FAINT))
    p.append(_t(36, 410, "2 · What you want to say", size=13, weight=700))
    p.append('<rect x="36" y="422" width="268" height="58" rx="6" fill="#f3f2ee"/>')
    p.append(_t(46, 442, "$ vizier show rent-trends.csv \\", size=11, family=MONO))
    p.append(_t(46, 460, f'    --for "{CLAIM}"', size=11, family=MONO, fill=ACCENT))
    p.append(_t(36, 504, "Or, before there is a claim:", size=11, fill=MUTED))
    p.append(_t(36, 516, "$ vizier explore rent-trends.csv", size=11, family=MONO))

    # 2. The #1 figure, as drawn
    p.append(f'<rect x="336" y="82" width="560" height="440" rx="8" fill="{PANEL}" stroke="{BORDER}"/>')
    p.append(_t(352, 108, f"3 · The best form, drawn from your rows: {lead.get('title', lead.get('form'))}", size=13, weight=700))
    p.append(_nest(lead_svg, "lead", 346, 118, 540, 398))

    # 3. Ranking + honesty notes
    p.append(f'<rect x="912" y="82" width="268" height="440" rx="8" fill="{PANEL}" stroke="{BORDER}"/>')
    p.append(_t(928, 108, "4 · Ranked, with reasons", size=13, weight=700))
    y = 132
    for o in options[:5]:
        p.append(_t(928, y, f"{o.get('rank')}. {o.get('title') or o.get('form')}", size=12, weight=600, fill=ACCENT if o is lead else INK))
        y += 16
        for line in _wrap(o.get("reason") or "", 40)[:3]:
            p.append(_t(940, y, line, size=10.5, fill=MUTED))
            y += 14
        y += 6
    y += 4
    p.append(_t(928, y, "5 · Honesty notes, fixes applied", size=13, weight=700))
    y += 20
    for n in notes[:3]:
        tag = "[applied] " if n.get("applied") else ""
        text = f"{tag}{n.get('detail') or n.get('misread') or ''} {n.get('misread') if n.get('detail') else ''}"
        for line in _wrap(text, 42)[:6]:
            p.append(_t(928, y, line, size=10.5, fill=INK))
            y += 14
        y += 6

    # 4. Explore strip
    p.append(f'<rect x="20" y="538" width="1160" height="206" rx="8" fill="{PANEL}" stroke="{BORDER}"/>')
    p.append(_t(36, 562, f"Look first: `vizier explore` drew {n_views} small honest views of the same table — distributions and oddities, relationships with leverage checks, breakdowns, trends — each one step from a finished figure.", size=12, weight=600))
    tw = 1128 / max(1, len(thumbs))
    for i, s in enumerate(thumbs):
        p.append(_nest(s, f"ex{i}", 36 + i * tw, 572, tw - 12, 166))

    p.append("</svg>")
    out = "\n".join(p) + "\n"
    for path in out_paths:
        path.write_text(out, encoding="utf-8")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out-dir", type=Path, default=None)
    a = ap.parse_args()
    if a.out_dir:
        a.out_dir.mkdir(parents=True, exist_ok=True)
        paths = [a.out_dir / "vizier-hero.svg"]
    else:
        paths = [REPO / "examples" / "vizier-hero.svg", REPO / "docs" / "vizier-hero.svg"]
    build(paths)
    for path in paths:
        print(f"wrote {path}")


if __name__ == "__main__":
    main()
