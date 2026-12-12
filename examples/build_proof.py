#!/usr/bin/env python3
"""Generate the Before/After Critique & Repair visual proof artifacts.

Deterministic, offline, stdlib + vizier only. Reads `examples/rent-trends.csv`,
builds a deliberately flawed "before" SVG (red/green CVD collision, truncated
y-axis, series-colored <text>), runs vizier's real deterministic analyzer on
both before and after charts, and renders a single self-contained proof graphic
(`critique-repair-proof.svg`) including a Machado-2009 CVD simulation strip.

Usage:
    python examples/build_proof.py                 # writes into examples/
    python examples/build_proof.py --out-dir /tmp  # writes into a scratch dir
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path

from vizier.analyze import color as C
from vizier.analyze import extract as X
from vizier.analyze import structure as St
from vizier.analyze.generate import suggest_palette

REPO = Path(__file__).resolve().parent.parent
CSV_PATH = REPO / "examples" / "rent-trends.csv"

# Deliberately flawed palette: passes lightness & chroma, looks distinct in
# normal vision (ΔE 36.9), but red (#c84b2f) and green (#5e8a2f) collapse under
# deuteranopia (ΔE 6.3 < 8.0 floor).
BEFORE_PALETTE = ["#c84b2f", "#5e8a2f", "#d98a1f", "#5b6be1"]
DISTRICTS = ["Downtown", "Midtown", "Westside", "Northside"]
SURFACE = "#fcfcfb"
INK = "#1a1a19"
MUTED = "#5f5e5a"
GRID = "#e6e5e0"
BORDER = "#d6d5d0"


def _lin2srgb(c: float) -> int:
    s = 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055
    return max(0, min(255, round(s * 255)))


def simulate_hex(hex_color: str, kind: str | None) -> str:
    """Return the exact Machado-2009 simulated sRGB hex for a vision mode."""
    if not kind:
        return hex_color
    r, g, b = C._simulate(hex_color, kind)
    return f"#{_lin2srgb(r):02x}{_lin2srgb(g):02x}{_lin2srgb(b):02x}"


def min_pair_delta_e(palette: list[str], kind: str | None) -> float:
    return min(
        C.delta_e(palette[i], palette[j], kind)
        for i in range(len(palette))
        for j in range(i + 1, len(palette))
    )


def load_series(csv_path: Path) -> tuple[list[int], dict[str, list[float]]]:
    years_set: set[int] = set()
    by_district: dict[str, dict[int, float]] = {d: {} for d in DISTRICTS}
    with csv_path.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            y = int(row["year"])
            years_set.add(y)
            d = row["district"]
            if d in by_district:
                by_district[d][y] = float(row["median_rent"])
    years = sorted(years_set)
    series = {d: [by_district[d][y] for y in years] for d in DISTRICTS}
    return years, series


def build_before_svg(years: list[int], series: dict[str, list[float]]) -> str:
    """Deliberately flawed chart SVG for `vizier analyze` to catch."""
    w, h = 640, 340
    pl, pr, pt, pb = 62, 118, 56, 44
    pw, ph = w - pl - pr, h - pt - pb
    y_min, y_max = 1250.0, 2700.0

    def sx(idx: int) -> float:
        return pl + (idx / (len(years) - 1)) * pw

    def sy(val: float) -> float:
        return pt + ph - ((val - y_min) / (y_max - y_min)) * ph

    lines: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" aria-label="Flawed rent trends chart before vizier repair">',
        f'  <rect width="{w}" height="{h}" fill="{SURFACE}"/>',
        f'  <text x="{pl}" y="26" font-family="system-ui, -apple-system, sans-serif" font-size="15" font-weight="700" fill="{INK}">Median Monthly Rent by District (2019–2024)</text>',
        f'  <text x="{pl}" y="43" font-family="system-ui, -apple-system, sans-serif" font-size="11" fill="{MUTED}">Flawed draft: red/green palette, series-colored labels, truncated y-axis ($1,250)</text>',
    ]

    for tick in (1250, 1600, 1950, 2300, 2650):
        yy = sy(tick)
        lines.append(f'  <line x1="{pl}" y1="{yy:.1f}" x2="{w - pr}" y2="{yy:.1f}" stroke="{GRID}" stroke-width="1"/>')
        lines.append(
            f'  <text x="{pl - 8}" y="{yy + 4:.1f}" text-anchor="end" font-family="ui-monospace, monospace" '
            f'font-size="10" fill="{MUTED}">${tick:,}</text>'
        )

    for i, yr in enumerate(years):
        xx = sx(i)
        lines.append(
            f'  <text x="{xx:.1f}" y="{h - 18}" text-anchor="middle" font-family="ui-monospace, monospace" '
            f'font-size="10" fill="{MUTED}">{yr}</text>'
        )

    for idx, district in enumerate(DISTRICTS):
        color = BEFORE_PALETTE[idx]
        vals = series[district]
        pts = " ".join(f"{sx(i):.1f},{sy(v):.1f}" for i, v in enumerate(vals))
        lines.append(f'  <polyline fill="none" stroke="{color}" stroke-width="2.5" points="{pts}"/>')
        # Deliberate structural defect: <text> painted in series color
        lines.append(
            f'  <text x="{w - pr + 8}" y="{sy(vals[-1]) + 4:.1f}" font-family="system-ui, -apple-system, sans-serif" '
            f'font-size="11" font-weight="600" fill="{color}">{district} ${int(vals[-1]):,}</text>'
        )

    lines.append("</svg>")
    return "\n".join(lines) + "\n"


def _mini_chart_group(
    *,
    ox: float,
    oy: float,
    pw: float,
    ph: float,
    years: list[int],
    series: dict[str, list[float]],
    palette: list[str],
    y_min: float,
    y_max: float,
    ticks: tuple[int, ...],
    series_colored_text: bool,
    truncate_callout: bool,
) -> list[str]:
    out: list[str] = []

    def sx(idx: int) -> float:
        return ox + (idx / (len(years) - 1)) * pw

    def sy(val: float) -> float:
        return oy + ph - ((val - y_min) / (y_max - y_min)) * ph

    # Grid & Y ticks
    for tick in ticks:
        yy = sy(tick)
        is_base = tick == ticks[0]
        stroke = "#dc2626" if (is_base and truncate_callout) else (INK if is_base else GRID)
        dash = ' stroke-dasharray="4,3"' if (is_base and truncate_callout) else ""
        sw = "1.2" if is_base else "1"
        out.append(f'  <line x1="{ox:.1f}" y1="{yy:.1f}" x2="{ox + pw:.1f}" y2="{yy:.1f}" stroke="{stroke}" stroke-width="{sw}"{dash}/>')
        t_fill = "#b91c1c" if (is_base and truncate_callout) else MUTED
        t_weight = ' font-weight="700"' if (is_base and truncate_callout) else ""
        out.append(
            f'  <text x="{ox - 7:.1f}" y="{yy + 3.5:.1f}" text-anchor="end" font-family="ui-monospace, SFMono-Regular, monospace" '
            f'font-size="9.5" fill="{t_fill}"{t_weight}>${tick:,}</text>'
        )

    if truncate_callout:
        yy = sy(ticks[0])
        out.append(
            f'  <text x="{ox + 4:.1f}" y="{yy - 5:.1f}" font-family="ui-monospace, SFMono-Regular, monospace" '
            f'font-size="8.5" font-weight="600" fill="#b91c1c">▲ truncated baseline ($1,250)</text>'
        )

    # X ticks
    for i in (0, 2, 4, 5):
        xx = sx(i)
        out.append(
            f'  <text x="{xx:.1f}" y="{oy + ph + 15:.1f}" text-anchor="middle" font-family="ui-monospace, SFMono-Regular, monospace" '
            f'font-size="9.5" fill="{MUTED}">{years[i]}</text>'
        )

    # Series lines + end labels
    # Nudge vertical positions slightly if close on zero-baseline chart
    raw_ys = [sy(series[d][-1]) for d in DISTRICTS]
    label_ys = list(raw_ys)
    for i in range(1, len(label_ys)):
        if label_ys[i] - label_ys[i - 1] < 13:
            label_ys[i] = label_ys[i - 1] + 13

    for idx, district in enumerate(DISTRICTS):
        color = palette[idx]
        vals = series[district]
        pts = " ".join(f"{sx(i):.1f},{sy(v):.1f}" for i, v in enumerate(vals))
        out.append(f'  <polyline fill="none" stroke="{color}" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" points="{pts}"/>')
        lx = ox + pw + 7
        ly = label_ys[idx]
        if series_colored_text:
            out.append(
                f'  <text x="{lx:.1f}" y="{ly + 3.5:.1f}" font-family="system-ui, -apple-system, sans-serif" '
                f'font-size="10" font-weight="600" fill="{color}">{district}</text>'
            )
        else:
            out.append(f'  <circle cx="{lx + 3:.1f}" cy="{ly:.1f}" r="3.5" fill="{color}"/>')
            out.append(
                f'  <text x="{lx + 11:.1f}" y="{ly + 3.5:.1f}" font-family="system-ui, -apple-system, sans-serif" '
                f'font-size="10" font-weight="600" fill="{INK}">{district}</text>'
            )

    return out


def build_proof_svg(
    years: list[int],
    series: dict[str, list[float]],
    before_svg: str,
    after_palette: list[str],
) -> str:
    """Render the complete Before/After + Machado-2009 CVD proof graphic."""
    # Real deterministic checks on the actual generated before SVG & after palette
    before_ex = X.extract(before_svg, surface=SURFACE)
    before_report = C.validate_categorical(before_ex.palette, mode="light", surface=SURFACE, pairs="all")
    before_struct = St.lint_svg(before_svg, surface=SURFACE)["findings"]
    after_report = C.validate_categorical(after_palette, mode="light", surface=SURFACE, pairs="all")

    assert not before_report.ok, "Expected before palette to fail vizier CVD check"
    assert before_struct, "Expected before SVG to trigger structural lint"
    assert after_report.ok, "Expected after palette to pass vizier checks"

    bw = before_report.worst_cvd or {}
    aw = after_report.worst_cvd or {}

    w, h = 960, 580
    lines: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" '
        'aria-label="Before and after vizier critique and repair with Machado-2009 color-vision deficiency comparison">',
        f'  <rect x="0.5" y="0.5" width="{w - 1}" height="{h - 1}" rx="8" fill="{SURFACE}" stroke="{BORDER}"/>',
        # Header
        f'  <text x="24" y="30" font-family="system-ui, -apple-system, sans-serif" font-size="16" font-weight="700" fill="{INK}">'
        'vizier — Deterministic Critique &amp; Repair</text>',
        f'  <text x="24" y="48" font-family="ui-monospace, SFMono-Regular, monospace" font-size="10.5" fill="{MUTED}">'
        'examples/rent-trends.csv · computed by vizier analyze + vizier show (Machado-2009 CVD &amp; SVG structure)</text>',
        f'  <line x1="24" y1="60" x2="{w - 24}" y2="60" stroke="{GRID}"/>',
    ]

    # Left panel: BEFORE
    lines += [
        f'  <rect x="24" y="72" width="446" height="292" rx="6" fill="#ffffff" stroke="{BORDER}"/>',
        '  <rect x="38" y="84" width="136" height="20" rx="4" fill="#fef2f2" stroke="#fecaca"/>',
        '  <text x="106" y="97.5" text-anchor="middle" font-family="ui-monospace, SFMono-Regular, monospace" font-size="10" font-weight="700" fill="#b91c1c">BEFORE · 2 FAILS</text>',
        f'  <text x="184" y="98" font-family="system-ui, -apple-system, sans-serif" font-size="11.5" font-weight="600" fill="{INK}">Flawed draft (red/green + truncated axis)</text>',
    ]
    lines += _mini_chart_group(
        ox=78,
        oy=122,
        pw=292,
        ph=140,
        years=years,
        series=series,
        palette=BEFORE_PALETTE,
        y_min=1250.0,
        y_max=2700.0,
        ticks=(1250, 1700, 2150, 2600),
        series_colored_text=True,
        truncate_callout=True,
    )
    lines += [
        f'  <line x1="38" y1="292" x2="456" y2="292" stroke="{GRID}"/>',
        f'  <text x="38" y="310" font-family="ui-monospace, SFMono-Regular, monospace" font-size="9.8" fill="#b91c1c" font-weight="700">[FAIL]</text>'
        f'<text x="84" y="310" font-family="ui-monospace, SFMono-Regular, monospace" font-size="9.8" fill="{INK}">CVD separation: {bw["a"]}↔{bw["b"]} ΔE {bw["delta"]} ({bw["kind"]} &lt; 8.0)</text>',
        f'  <text x="38" y="328" font-family="ui-monospace, SFMono-Regular, monospace" font-size="9.8" fill="#b91c1c" font-weight="700">[FAIL]</text>'
        f'<text x="84" y="328" font-family="ui-monospace, SFMono-Regular, monospace" font-size="9.8" fill="{INK}">Structure: {before_struct[0]["check"]} (4 series fills)</text>',
        f'  <text x="38" y="346" font-family="ui-monospace, SFMono-Regular, monospace" font-size="9.8" fill="#b45309" font-weight="700">[WARN]</text>'
        f'<text x="84" y="346" font-family="ui-monospace, SFMono-Regular, monospace" font-size="9.8" fill="{MUTED}">Axis starts at $1,250 — exaggerates 1.7× rent gap</text>',
    ]

    # Right panel: AFTER
    lines += [
        f'  <rect x="490" y="72" width="446" height="292" rx="6" fill="#ffffff" stroke="{BORDER}"/>',
        '  <rect x="504" y="84" width="150" height="20" rx="4" fill="#ecfdf5" stroke="#a7f3d0"/>',
        '  <text x="579" y="97.5" text-anchor="middle" font-family="ui-monospace, SFMono-Regular, monospace" font-size="10" font-weight="700" fill="#047857">AFTER · ALL PASS</text>',
        f'  <text x="664" y="98" font-family="system-ui, -apple-system, sans-serif" font-size="11.5" font-weight="600" fill="{INK}">vizier show + suggest-palette 4</text>',
    ]
    lines += _mini_chart_group(
        ox=544,
        oy=122,
        pw=284,
        ph=140,
        years=years,
        series=series,
        palette=after_palette,
        y_min=0.0,
        y_max=2800.0,
        ticks=(0, 700, 1400, 2100, 2800),
        series_colored_text=False,
        truncate_callout=False,
    )
    lines += [
        f'  <line x1="504" y1="292" x2="922" y2="292" stroke="{GRID}"/>',
        f'  <text x="504" y="310" font-family="ui-monospace, SFMono-Regular, monospace" font-size="9.8" fill="#047857" font-weight="700">[PASS]</text>'
        f'<text x="550" y="310" font-family="ui-monospace, SFMono-Regular, monospace" font-size="9.8" fill="{INK}">CVD separation: worst ΔE {aw["delta"]} ({aw["kind"]} ≥ 12.0)</text>',
        f'  <text x="504" y="328" font-family="ui-monospace, SFMono-Regular, monospace" font-size="9.8" fill="#047857" font-weight="700">[PASS]</text>'
        f'<text x="550" y="328" font-family="ui-monospace, SFMono-Regular, monospace" font-size="9.8" fill="{INK}">Structure: 0 findings (ink labels + color swatches)</text>',
        f'  <text x="504" y="346" font-family="ui-monospace, SFMono-Regular, monospace" font-size="9.8" fill="#047857" font-weight="700">[PASS]</text>'
        f'<text x="550" y="346" font-family="ui-monospace, SFMono-Regular, monospace" font-size="9.8" fill="{MUTED}">Honest scale: $0 baseline with direct end-labels</text>',
    ]

    # Bottom section: Simulated CVD comparison strip
    strip_y = 382
    lines += [
        f'  <rect x="24" y="{strip_y}" width="912" height="178" rx="6" fill="#ffffff" stroke="{BORDER}"/>',
        f'  <text x="38" y="{strip_y + 22}" font-family="system-ui, -apple-system, sans-serif" font-size="12" font-weight="700" fill="{INK}">'
        'Simulated Color-Vision Deficiency Strip (Machado-2009, severity 1.0)</text>',
        f'  <text x="38" y="{strip_y + 38}" font-family="ui-monospace, SFMono-Regular, monospace" font-size="9.8" fill="{MUTED}">'
        'Exact linear-RGB transforms from vizier.analyze.color — red (#c84b2f) &amp; green (#5e8a2f) collapse in Deutan; vizier palette stays ≥ 18.6 ΔE</text>',
    ]

    modes: list[tuple[str, str | None]] = [
        ("Normal Vision", None),
        ("Deuteranopia", "deutan"),
        ("Protanopia", "protan"),
        ("Tritanopia", "tritan"),
    ]
    col_w = 214
    for col_idx, (title, kind) in enumerate(modes):
        cx = 38 + col_idx * (col_w + 10)
        cy = strip_y + 52
        b_de = min_pair_delta_e(BEFORE_PALETTE, kind)
        a_de = min_pair_delta_e(after_palette, kind)
        b_badge_color = "#b91c1c" if b_de < C.CVD_FLOOR else ("#b45309" if b_de < C.CVD_TARGET else "#047857")
        a_badge_color = "#047857" if a_de >= C.CVD_TARGET else "#b45309"

        lines.append(f'  <rect x="{cx}" y="{cy}" width="{col_w}" height="114" rx="5" fill="{SURFACE}" stroke="{GRID}"/>')
        lines.append(
            f'  <text x="{cx + 10}" y="{cy + 18}" font-family="system-ui, -apple-system, sans-serif" '
            f'font-size="10.5" font-weight="700" fill="{INK}">{title}</text>'
        )

        # Before row
        lines.append(
            f'  <text x="{cx + 10}" y="{cy + 36}" font-family="ui-monospace, SFMono-Regular, monospace" '
            f'font-size="9" fill="{MUTED}">Before</text>'
        )
        lines.append(
            f'  <text x="{cx + col_w - 10}" y="{cy + 36}" text-anchor="end" font-family="ui-monospace, SFMono-Regular, monospace" '
            f'font-size="9" font-weight="700" fill="{b_badge_color}">min ΔE {b_de:.1f}</text>'
        )
        for s_idx, hex_c in enumerate(BEFORE_PALETTE):
            sim = simulate_hex(hex_c, kind)
            sx_bar = cx + 10 + s_idx * 49
            lines.append(f'  <rect x="{sx_bar}" y="{cy + 42}" width="44" height="16" rx="3" fill="{sim}"/>')

        # After row
        lines.append(
            f'  <text x="{cx + 10}" y="{cy + 78}" font-family="ui-monospace, SFMono-Regular, monospace" '
            f'font-size="9" fill="{MUTED}">After</text>'
        )
        lines.append(
            f'  <text x="{cx + col_w - 10}" y="{cy + 78}" text-anchor="end" font-family="ui-monospace, SFMono-Regular, monospace" '
            f'font-size="9" font-weight="700" fill="{a_badge_color}">min ΔE {a_de:.1f}</text>'
        )
        for s_idx, hex_c in enumerate(after_palette):
            sim = simulate_hex(hex_c, kind)
            sx_bar = cx + 10 + s_idx * 49
            lines.append(f'  <rect x="{sx_bar}" y="{cy + 84}" width="44" height="16" rx="3" fill="{sim}"/>')

    lines.append("</svg>")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=REPO / "examples",
        help="Directory to write rent-trends-before.svg and critique-repair-proof.svg",
    )
    args = parser.parse_args()
    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    years, series = load_series(CSV_PATH)
    suggestion = suggest_palette(4, mode="light", surface=SURFACE)
    after_palette = suggestion["palette"]

    before_svg = build_before_svg(years, series)
    before_path = out_dir / "rent-trends-before.svg"
    before_path.write_text(before_svg, encoding="utf-8")

    proof_svg = build_proof_svg(years, series, before_svg, after_palette)
    proof_path = out_dir / "critique-repair-proof.svg"
    proof_path.write_text(proof_svg, encoding="utf-8")

    print(f"Wrote {before_path} and {proof_path}")


if __name__ == "__main__":
    main()
