"""Write the deliberately flawed (and clean control) chart SVGs used to test
`vizier.analyze.honesty`.

Each fixture carries exactly one family of flaw on an otherwise well-made chart
(title, source line, labeled value axis), so any other finding on it is a false
positive. `expected.json` maps each file to the check ids that should fire
(severity above `info`). Controls expect none.

Regenerate with:  uv run python tests/fixtures/critique/make_fixtures.py
"""

from __future__ import annotations

import json
import math
from pathlib import Path

HERE = Path(__file__).parent
W, H = 640, 400
X0, X1, Y0, Y1 = 70, 600, 70, 330
SURF = "#ffffff"
INK, INK2, GRID = "#1a1a19", "#5f5e5a", "#e6e5e0"
PAL = ["#2a78d6", "#1baf7a", "#eda100", "#008300", "#4a3aa7", "#e34948", "#e87ba4", "#eb6834"]
GRAYS = ["#8a8f98", "#9aa0a6", "#7d8590", "#a0a4ab", "#6f7680", "#b0b4ba"]

FIXTURES: dict[str, str] = {}
EXPECTED: dict[str, list[str]] = {}


def add(name: str, svg: str, expected: list[str]):
    FIXTURES[name] = svg
    EXPECTED[name] = sorted(expected)


def frame(body: str, *, title: str | None = "Fixture chart title", source: bool = True, w: int = W,
          h: int = H, defs: str = "", bg: str = SURF) -> str:
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
             'font-family="Helvetica, Arial, sans-serif">']
    if defs:
        parts.append(f"<defs>{defs}</defs>")
    parts.append(f'<rect width="{w}" height="{h}" fill="{bg}"/>')
    if title:
        parts.append(f'<text x="20" y="34" font-size="20" font-weight="700" fill="{INK}">{title}</text>')
    parts.append(body)
    if source:
        parts.append(f'<text x="20" y="{h - 14}" font-size="11" fill="{INK2}">Source: Fixture Bureau, 2026</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def lin(d0, d1, r0, r1):
    return lambda v: r0 + (v - d0) / (d1 - d0) * (r1 - r0)


def yaxis(ticks, ys, *, label="Value ($)", x=X0, grid=True, x_end=X1, fmt=None, gridcolor=GRID, gw=1):
    out = []
    for t in ticks:
        y = ys(t)
        if grid:
            out.append(f'<line x1="{x}" y1="{y:.1f}" x2="{x_end}" y2="{y:.1f}" stroke="{gridcolor}" stroke-width="{gw}"/>')
        s = fmt(t) if fmt else f"{t:,g}"
        out.append(f'<text x="{x - 8}" y="{y + 4:.1f}" font-size="11" fill="{INK2}" text-anchor="end">{s}</text>')
    if label:
        top = min(ys(t) for t in ticks)
        out.append(f'<text x="{x}" y="{top - 12:.1f}" font-size="12" fill="{INK2}">{label}</text>')
    return "\n".join(out)


def yaxis_right(ticks, ys, *, label="Count", x=X1):
    out = []
    for t in ticks:
        y = ys(t)
        out.append(f'<text x="{x + 8}" y="{y + 4:.1f}" font-size="11" fill="{INK2}" text-anchor="start">{t:,g}</text>')
    out.append(f'<text x="{x}" y="{ys(ticks[-1]) - 12:.1f}" font-size="12" fill="{INK2}" text-anchor="end">{label}</text>')
    return "\n".join(out)


def xaxis_labels(labels, xs, y=Y1 + 18):
    return "\n".join(f'<text x="{xs(i):.1f}" y="{y}" font-size="11" fill="{INK2}" text-anchor="middle">{lab}</text>'
                     for i, lab in enumerate(labels))


def xaxis_numeric(ticks, xs, *, y=Y1 + 18, label=None):
    out = [f'<text x="{xs(t):.1f}" y="{y}" font-size="11" fill="{INK2}" text-anchor="middle">{t:g}</text>' for t in ticks]
    if label:
        out.append(f'<text x="{X1}" y="{y + 18}" font-size="12" fill="{INK2}" text-anchor="end">{label}</text>')
    return "\n".join(out)


def columns(values, cats, *, d0=0, d1=None, ticks=None, color=PAL[0], label="Value ($)", tips=True,
            fmt=None, axis=True, value_labels=False):
    d1 = d1 if d1 is not None else max(values) * 1.1
    ys = lin(d0, d1, Y1, Y0)
    n = len(values)
    band = (X1 - X0) / n
    out = [yaxis(ticks, ys, label=label, fmt=fmt)] if axis else []
    base = ys(d0)
    for i, (v, c) in enumerate(zip(values, cats)):
        x = X0 + i * band + band * 0.15
        y = ys(v)
        tip = f"<title>{c}: {v:g}</title>" if tips else ""
        out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{band * 0.7:.1f}" height="{base - y:.1f}" fill="{color}">{tip}</rect>')
        out.append(f'<text x="{x + band * 0.35:.1f}" y="{base + 16:.1f}" font-size="11" fill="{INK2}" text-anchor="middle">{c}</text>')
        if value_labels:
            out.append(f'<text x="{x + band * 0.35:.1f}" y="{y - 5:.1f}" font-size="11" fill="{INK}" text-anchor="middle">{v:g}</text>')
    return "\n".join(out)


def hbars(values, cats, *, length, color=PAL[0], left=170, unit=""):
    """Horizontal bars with value labels and no axis. `length(v)` gives px."""
    out = []
    bh = 26
    for i, (v, c) in enumerate(zip(values, cats)):
        y = Y0 + 10 + i * 36
        L = length(v)
        out.append(f'<text x="{left - 8}" y="{y + 17}" font-size="12" fill="{INK}" text-anchor="end">{c}</text>')
        out.append(f'<rect x="{left}" y="{y}" width="{L:.1f}" height="{bh}" fill="{color}"/>')
        out.append(f'<text x="{left + L + 6:.1f}" y="{y + 17}" font-size="11" fill="{INK2}">{v:g}{unit}</text>')
    return "\n".join(out)


def line_path(pts, color, width=2.5):
    d = "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    return f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{width}"/>'


def year_lines(series: dict[str, list[float]], years, *, d0, d1, ticks, label="Rent ($ per month)",
               direct=True, legend=False, colors=PAL, xs_range=(X0, X1), ys_range=(Y1, Y0)):
    xs = lin(years[0], years[-1], *xs_range)
    ys = lin(d0, d1, *ys_range)
    out = [yaxis(ticks, ys, label=label, x=xs_range[0], x_end=xs_range[1])]
    out += [f'<text x="{xs(y):.1f}" y="{ys_range[0] + 18}" font-size="11" fill="{INK2}" text-anchor="middle">{y}</text>'
            for y in years]
    for k, (name, vals) in enumerate(series.items()):
        c = colors[k % len(colors)]
        pts = [(xs(y), ys(v)) for y, v in zip(years, vals)]
        out.append(line_path(pts, c))
        if direct:
            out.append(f'<text x="{pts[-1][0] + 6:.1f}" y="{pts[-1][1] + 4:.1f}" font-size="11" fill="{INK}">{name}</text>')
    if legend:
        lx, ly = X0 + 140, 52
        for k, name in enumerate(series):
            c = colors[k % len(colors)]
            out.append(f'<rect x="{lx}" y="{ly - 9}" width="12" height="10" fill="{c}"/>')
            out.append(f'<text x="{lx + 16}" y="{ly}" font-size="11" fill="{INK2}">{name}</text>')
            lx += 75
    return "\n".join(out)


def wedge(cx, cy, r, a0, a1, color, ry=None):
    ry = ry or r
    x0, y0 = cx + r * math.cos(math.radians(a0)), cy + ry * math.sin(math.radians(a0))
    x1, y1 = cx + r * math.cos(math.radians(a1)), cy + ry * math.sin(math.radians(a1))
    large = 1 if (a1 - a0) > 180 else 0
    return (f'<path d="M{cx},{cy} L{x0:.2f},{y0:.2f} A{r},{ry} 0 {large} 1 {x1:.2f},{y1:.2f} Z" '
            f'fill="{color}" stroke="#ffffff" stroke-width="1"/>')


def pie(shares, names, *, cx=320, cy=210, r=120, ry=None, labels=True, pct_labels=None):
    out = []
    a = -90.0
    tot = 100.0
    for i, (s, n) in enumerate(zip(shares, names)):
        sweep = s / tot * 360
        out.append(wedge(cx, cy, r, a, a + sweep, PAL[i % len(PAL)], ry))
        mid = math.radians(a + sweep / 2)
        if labels:
            lab = pct_labels[i] if pct_labels else s
            lx, ly = cx + (r + 26) * math.cos(mid), cy + ((ry or r) + 26) * math.sin(mid)
            out.append(f'<text x="{lx:.1f}" y="{ly:.1f}" font-size="11" fill="{INK}" text-anchor="middle">{n}</text>')
            out.append(f'<text x="{lx:.1f}" y="{ly + 13:.1f}" font-size="11" fill="{INK2}" text-anchor="middle">{lab:g}%</text>')
        a += sweep
    return "\n".join(out)


def rng(seed):
    """Tiny deterministic LCG so fixtures don't depend on `random`'s implementation."""
    state = [seed]

    def r():
        state[0] = (1103515245 * state[0] + 12345) % (2 ** 31)
        return state[0] / 2 ** 31
    return r


# ---------------------------------------------------------------- honesty flaws

CATS = ["Alder", "Birch", "Cedar", "Dogwood", "Elm"]

add("truncated-bar.svg", frame(columns([82, 88, 91, 95, 97], ["North", "South", "East", "West", "Central"],
                                       d0=80, d1=100, ticks=[80, 85, 90, 95, 100], label="Approval (%)")),
    ["truncated-baseline"])

add("truncated-hbar-labels.svg", frame(hbars([61, 64, 70, 72, 75], ["Ohio", "Iowa", "Utah", "Maine", "Idaho"],
                                             length=lambda v: (v - 58) * 22, unit="%")),
    ["truncated-baseline"])

_ys = lin(40, 80, Y1, Y0)
_xs = lin(2010, 2020, X0, X1)
_vals = [52, 55, 54, 58, 61, 60, 63, 66, 65, 69, 72]
_pts = [(_xs(2010 + i), _ys(v)) for i, v in enumerate(_vals)]
_area = "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in _pts) + f" L{X1},{Y1} L{X0},{Y1} Z"
add("truncated-area.svg", frame(yaxis([40, 50, 60, 70, 80], _ys, label="Share employed (%)")
                                + "\n" + xaxis_numeric(list(range(2010, 2021, 2)), _xs)
                                + f'\n<path d="{_area}" fill="{PAL[0]}" fill-opacity="0.85"/>'),
    ["truncated-baseline"])

add("bars-log-scale.svg", frame(
    yaxis([1, 10, 100, 1000], lambda v: Y1 - (math.log10(v)) / 3 * (Y1 - Y0), label="Cases")
    + "\n" + "\n".join(
        f'<rect x="{X0 + 20 + i * 100}" y="{Y1 - math.log10(v) / 3 * (Y1 - Y0):.1f}" width="60" '
        f'height="{math.log10(v) / 3 * (Y1 - Y0):.1f}" fill="{PAL[0]}"/>'
        f'<text x="{X0 + 50 + i * 100}" y="{Y1 + 16}" font-size="11" fill="{INK2}" text-anchor="middle">{c}</text>'
        for i, (v, c) in enumerate(zip([900, 450, 120, 40, 8], ["Lyon", "Nice", "Metz", "Brest", "Albi"])))),
    ["bars-on-log-scale"])

_ys = lin(0, 100, Y1, Y0)
_ys2 = lin(0, 5000, Y1, Y0)
_xs = lin(0, 5, X0 + 40, X1 - 40)
_bars = "\n".join(f'<rect x="{_xs(i) - 25:.1f}" y="{_ys(v):.1f}" width="50" height="{Y1 - _ys(v):.1f}" fill="{PAL[0]}"/>'
                  for i, v in enumerate([40, 55, 48, 70, 66, 80]))
_line = line_path([(_xs(i), _ys2(v)) for i, v in enumerate([1200, 1500, 2600, 2900, 4100, 4600])], PAL[2])
add("dual-axes.svg", frame(yaxis([0, 25, 50, 75, 100], _ys, label="Price ($)") + "\n"
                           + yaxis_right([0, 1000, 2000, 3000, 4000, 5000], _ys2, label="Units sold")
                           + "\n" + _bars + "\n" + _line + "\n"
                           + xaxis_labels(["2019", "2020", "2021", "2022", "2023", "2024"], _xs)
                           + f'\n<rect x="250" y="50" width="12" height="10" fill="{PAL[0]}"/>'
                             f'<text x="266" y="59" font-size="11" fill="{INK2}">Price</text>'
                             f'<rect x="330" y="50" width="12" height="10" fill="{PAL[2]}"/>'
                             f'<text x="346" y="59" font-size="11" fill="{INK2}">Units</text>'),
    ["dual-axes"])

# evenly spaced ticks that are not evenly stepped
_tick_vals = [0, 10, 20, 50, 100]
_pos = {v: Y1 - i * (Y1 - Y0) / 4 for i, v in enumerate(_tick_vals)}


def _uneven(v):
    for a, b in zip(_tick_vals, _tick_vals[1:]):
        if a <= v <= b:
            return _pos[a] + (v - a) / (b - a) * (_pos[b] - _pos[a])
    return _pos[100]


_xs = lin(2015, 2024, X0, X1)
add("uneven-ticks.svg", frame(yaxis(_tick_vals, _uneven, label="Deaths per 100k")
                              + "\n" + xaxis_numeric([2015, 2018, 2021, 2024], _xs)
                              + "\n" + line_path([(_xs(2015 + i), _uneven(v)) for i, v in
                                                  enumerate([5, 8, 12, 18, 25, 40, 55, 62, 80, 90])], PAL[0])),
    ["inconsistent-tick-intervals"])

_ys = lin(7.5, 22.5, Y1, Y0)
add("rounded-ticks.svg", frame(yaxis([7.5, 10, 12.5, 15, 17.5, 20, 22.5], _ys, label="Absence rate (%)",
                                     fmt=lambda t: f"{t:.0f}%")
                               + "\n" + xaxis_numeric([2019, 2020, 2021, 2022, 2023], lin(2019, 2023, X0, X1))
                               + "\n" + line_path([(lin(2019, 2023, X0, X1)(2019 + i), _ys(v)) for i, v in
                                                   enumerate([9, 11.5, 19, 16, 14])], PAL[0])),
    ["rounded-tick-labels"])

_ys = lin(0, 1000, Y0, Y1)   # inverted: 0 at the top
_xs = lin(1995, 2015, X0, X1)
add("inverted-y.svg", frame(yaxis([0, 200, 400, 600, 800, 1000], _ys, label="Gun deaths")
                            + "\n" + xaxis_numeric([1995, 2000, 2005, 2010, 2015], _xs)
                            + "\n" + line_path([(_xs(1995 + i), _ys(v)) for i, v in
                                                enumerate([480, 500, 470, 520, 510, 490, 530, 560, 600, 650, 700,
                                                           720, 760, 780, 800, 790, 820, 850, 830, 860, 870])], PAL[5])),
    ["inverted-axis"])

_ys = lin(0, 50, Y1, Y0)
_xs = lin(2024, 2014, X0, X1)  # time runs right to left
add("reversed-x.svg", frame(yaxis([0, 10, 20, 30, 40, 50], _ys, label="Price ($)")
                            + "\n" + xaxis_numeric([2014, 2016, 2018, 2020, 2022, 2024], _xs)
                            + "\n" + line_path([(_xs(2014 + i), _ys(v)) for i, v in
                                                enumerate([10, 12, 15, 14, 18, 22, 25, 24, 30, 33, 38])], PAL[0])),
    ["inverted-axis"])

add("years-out-of-order.svg", frame(columns([30, 34, 29, 41, 38, 45], ["2019", "2021", "2020", "2023", "2022", "2024"],
                                            ticks=[0, 10, 20, 30, 40, 50], d1=50, label="Sales ($m)")),
    ["item-order"])

add("uneven-years.svg", frame(columns([30, 34, 38, 52, 55], ["1990", "2000", "2010", "2020", "2022"],
                                      ticks=[0, 20, 40, 60], d1=60, label="Population (m)")),
    ["uneven-time-categories"])

# unequal bins: drawn as equal-width columns with range labels
add("unequal-bins.svg", frame(columns([12, 30, 45, 20], ["0–10", "10–20", "20–50", "50–100"],
                                      ticks=[0, 10, 20, 30, 40, 50], d1=50, label="Households (count)")),
    ["inconsistent-binning"])

_xs = lin(0, 5, X0 + 30, X1 - 30)
_ys = lin(0, 100, Y1, Y0)
_cat_line = line_path([(_xs(i), _ys(v)) for i, v in enumerate([40, 72, 35, 80, 55, 62])], PAL[0])
add("line-on-categories.svg", frame(yaxis([0, 25, 50, 75, 100], _ys, label="Score (points)") + "\n" + _cat_line + "\n"
                                    + xaxis_labels(["Paris", "Oslo", "Rome", "Bern", "Kyiv", "Riga"], _xs)),
    ["line-on-categories"])

_xs = lin(2000, 2020, X0, X1)
_ys = lin(0, 1000, Y1, Y0)
add("axis-range-too-wide.svg", frame(yaxis([0, 250, 500, 750, 1000], _ys, label="Index (points)")
                                     + "\n" + xaxis_numeric([2000, 2005, 2010, 2015, 2020], _xs)
                                     + "\n" + line_path([(_xs(2000 + i), _ys(480 + 15 * math.sin(i / 2) + i))
                                                         for i in range(21)], PAL[0])),
    ["axis-range-too-wide"])

# bars whose lengths ignore their printed values
add("value-size-mismatch.svg", frame(hbars([40, 25, 60, 30, 55], ["Ann", "Ben", "Cal", "Dee", "Eve"],
                                           length=lambda v: {40: 300, 25: 120, 60: 180, 30: 320, 55: 150}[v]),
                                     title="Votes by candidate"),
    ["unsorted-bars", "value-size-mismatch"])   # the bars are also, truly, unsorted

add("bar-off-canvas.svg", frame(columns([20, 35, 140, 30], ["Q1 fund", "Q2 fund", "Q3 fund", "Q4 fund"],
                                        ticks=[0, 10, 20, 30, 40], d1=40, label="Spend ($m)")),
    ["marks-outside-canvas"])

# pies
add("pie-many-slices.svg", frame(pie([22, 18, 14, 12, 10, 8, 7, 5, 4],
                                     ["Ash", "Box", "Fir", "Oak", "Yew", "Elm", "Bay", "Fig", "Ivy"], r=110)),
    ["too-many-slices"])
add("pie-labels-not-100.svg", frame(pie([30, 25, 25, 20], ["Email", "Phone", "Chat", "Visit"],
                                        pct_labels=[42, 35, 31, 28])),
    ["pie-not-whole"])
add("pie-gap.svg", frame(pie([35, 25, 20], ["Rent", "Food", "Travel"])), ["pie-not-whole"])
add("pie-3d.svg", frame(pie([40, 30, 20, 10], ["Rent", "Food", "Travel", "Other"], ry=60)), ["three-d-effect"])

# 3D bars: a front face plus slanted side and top faces
_b = []
for i, v in enumerate([120, 160, 200, 230]):
    x = X0 + 30 + i * 120
    y = Y1 - v
    _b.append(f'<rect x="{x}" y="{y}" width="60" height="{v}" fill="{PAL[0]}"/>')
    _b.append(f'<polygon points="{x + 60},{y} {x + 75},{y - 12} {x + 75},{Y1 - 12} {x + 60},{Y1}" fill="#1d5aa3"/>')
    _b.append(f'<polygon points="{x},{y} {x + 15},{y - 12} {x + 75},{y - 12} {x + 60},{y}" fill="#6aa3e8"/>')
    _b.append(f'<text x="{x + 30}" y="{Y1 + 16}" font-size="11" fill="{INK2}" text-anchor="middle">{["Q1", "Q2", "Q3", "Q4"][i]}</text>')
add("bars-3d.svg", frame(yaxis([0, 50, 100, 150, 200, 250], lin(0, 250, Y1, Y1 - 250), label="Revenue ($k)")
                         + "\n" + "\n".join(_b)),
    ["three-d-effect"])

# ---------------------------------------------------------------- clarity flaws

add("no-title-units-source.svg", frame(columns([12, 18, 25, 31, 40], CATS, ticks=[0, 10, 20, 30, 40], d1=40, label=None),
                                       title=None, source=False),
    ["missing-axis-title", "missing-source", "missing-title"])

_years = [2016, 2018, 2020, 2022, 2024]
add("unlabeled-series.svg", frame(year_lines({"A": [10, 14, 13, 18, 22], "B": [12, 11, 15, 16, 15],
                                              "C": [8, 9, 12, 11, 17]}, _years, d0=0, d1=25,
                                             ticks=[0, 5, 10, 15, 20, 25], direct=False)),
    ["unlabeled-series"])

add("legend-only-lines.svg", frame(year_lines({f"Region {k}": [10 + k + 2 * i + (i * k) % 3 for i in range(5)]
                                               for k in range(5)}, _years, d0=0, d1=30,
                                              ticks=[0, 10, 20, 30], direct=False, legend=True)),
    ["legend-lookup"])

_sp = {f"S{k}": [20 + 5 * math.sin(k + i) + k for i in range(5)] for k in range(12)}
add("spaghetti.svg", frame(year_lines(_sp, _years, d0=0, d1=40, ticks=[0, 10, 20, 30, 40], direct=True,
                                      colors=PAL + GRAYS)),
    ["overlapping-labels", "too-many-series"])   # 12 end labels genuinely collide

add("unsorted-bars.svg", frame(columns([31, 12, 44, 27, 8, 39, 18], ["Chile", "Peru", "Cuba", "Togo", "Fiji", "Laos", "Oman"],
                                       ticks=[0, 10, 20, 30, 40, 50], d1=50, label="Exports ($bn)")),
    ["unsorted-bars"])

_xs = lin(2000, 2004, X0 + 150, X0 + 210)   # a tall narrow plot
_ys = lin(0, 100, Y1, Y0)
add("steep-aspect.svg", frame(yaxis([0, 25, 50, 75, 100], _ys, label="Price ($)", x=X0 + 150, x_end=X0 + 210)
                              + "\n" + xaxis_numeric([2000, 2002, 2004], _xs)
                              + "\n" + line_path([(_xs(2000 + i), _ys(v)) for i, v in enumerate([10, 40, 30, 75, 95])], PAL[0])),
    ["aspect-steep"])

_r = rng(7)
_xs = lin(0, 100, X0, X1)
_ys = lin(0, 100, Y1, Y0)
_dots = []
for _ in range(400):
    x = 50 + (_r() - 0.5) * 30
    y = 50 + (_r() - 0.5) * 30
    _dots.append(f'<circle cx="{_xs(x):.1f}" cy="{_ys(y):.1f}" r="5" fill="{PAL[0]}"/>')
add("overplotted-scatter.svg", frame(yaxis([0, 25, 50, 75, 100], _ys, label="Score (points)")
                                     + "\n" + xaxis_numeric([0, 25, 50, 75, 100], _xs, label="Hours studied")
                                     + "\n" + "\n".join(_dots)),
    ["overplotting"])

_tiny = columns([12, 18, 25, 31, 40], CATS, ticks=[0, 10, 20, 30, 40], d1=40, label="Value ($)").replace(
    'font-size="11"', 'font-size="7"')
add("tiny-text.svg", frame(_tiny), ["text-too-small"])

_ol = columns([40, 36, 31, 27, 25, 21, 18, 15, 12],
              ["Massachusetts", "Pennsylvania", "Connecticut", "Mississippi", "Washington", "California",
               "New Hampshire", "North Dakota", "South Carolina"],
              ticks=[0, 10, 20, 30, 40], d1=40, label="Value ($)")
add("overlapping-labels.svg", frame(_ol), ["overlapping-labels"])

_junk = yaxis([0, 10, 20, 30, 40], lin(0, 40, Y1, Y0), label="Value ($)", gridcolor="#333333", gw=1.5)
_jb = []
_ys = lin(0, 40, Y1, Y0)
for i, (v, c) in enumerate(zip([40, 31, 25, 18, 12], CATS)):
    x = X0 + 20 + i * 106
    _jb.append(f'<rect x="{x}" y="{_ys(v):.1f}" width="70" height="{Y1 - _ys(v):.1f}" fill="url(#g)"/>')
    _jb.append(f'<text x="{x + 35}" y="{Y1 + 16}" font-size="11" fill="{INK2}" text-anchor="middle">{c}</text>')
add("chart-junk.svg", frame(f'<rect x="{X0 - 50}" y="{Y0 - 30}" width="{X1 - X0 + 70}" height="{Y1 - Y0 + 60}" '
                            f'fill="none" stroke="#000000" stroke-width="2"/>\n' + _junk + "\n" + "\n".join(_jb),
                            defs=f'<linearGradient id="g" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="{PAL[0]}"/>'
                                 '<stop offset="1" stop-color="#0d366b"/></linearGradient>'),
    ["decorative-effects", "heavy-gridlines", "plot-border"])

_bub = []
_xs = lin(0, 100, X0, X1)
_ys = lin(0, 100, Y1, Y0)
for i, (x, y, v) in enumerate([(15, 30, 10), (35, 60, 40), (55, 40, 90), (75, 70, 20), (85, 25, 60)]):
    _bub.append(f'<circle cx="{_xs(x):.1f}" cy="{_ys(y):.1f}" r="{v * 0.6:.1f}" fill="{PAL[0]}" fill-opacity="0.6">'
                f'<title>City {i}: {v}</title></circle>')
add("bubble-radius.svg", frame(yaxis([0, 25, 50, 75, 100], _ys, label="Growth (%)")
                               + "\n" + xaxis_numeric([0, 25, 50, 75, 100], _xs, label="Density (people/km²)")
                               + "\n" + "\n".join(_bub)),
    ["radius-encodes-value"])

add("no-value-scale.svg", frame("\n".join(
    f'<rect x="{X0 + i * 100}" y="{Y1 - h}" width="60" height="{h}" fill="{PAL[0]}"/>'
    f'<text x="{X0 + 30 + i * 100}" y="{Y1 + 16}" font-size="11" fill="{INK2}" text-anchor="middle">{c}</text>'
    for i, (h, c) in enumerate(zip([220, 180, 140, 90, 60], CATS)))),
    ["no-value-scale"])

_ys = lin(0, 100, Y1, Y0)
_xs = lin(2014, 2024, X0, X1)
add("irregular-tick-steps.svg", frame(yaxis([0, 10, 25, 50, 100], _ys, label="Index (points)")
                                      + "\n" + xaxis_numeric([2014, 2019, 2024], _xs)
                                      + "\n" + line_path([(_xs(2014 + i), _ys(v)) for i, v in
                                                          enumerate([20, 26, 31, 30, 44, 52, 60, 58, 71, 80, 86])], PAL[0])),
    ["irregular-tick-steps"])

# a very wide, very short plot flattens the trend
_xs = lin(2000, 2020, 70, 1370)
_ys = lin(0, 100, 130, 100)
add("flat-aspect.svg", frame(yaxis([0, 50, 100], _ys, label="Output (tonnes)", x=70, x_end=1370)
                             + "\n" + "\n".join(f'<text x="{_xs(y):.1f}" y="148" font-size="11" fill="{INK2}" '
                                                 f'text-anchor="middle">{y}</text>' for y in (2000, 2010, 2020))
                             + "\n" + line_path([(_xs(2000 + i), _ys(v)) for i, v in
                                                 enumerate([5 * i for i in range(21)])], PAL[0]),
                             w=1400, h=190),
    ["aspect-flat"])

add("colored-background.svg", frame(columns([44, 39, 31, 27, 18], CATS, ticks=[0, 10, 20, 30, 40, 50], d1=50,
                                            label="Exports ($bn)"), bg="#f3dca0"),
    ["colored-background"])

# ---------------------------------------------------------------- clean controls

add("clean-bar.svg", frame(columns([44, 39, 31, 27, 18, 12, 8], ["Cuba", "Laos", "Chile", "Togo", "Oman", "Peru", "Fiji"],
                                   ticks=[0, 10, 20, 30, 40, 50], d1=50, label="Exports ($bn)")), [])
add("clean-hbar-labels.svg", frame(hbars([75, 72, 70, 64, 61], ["Idaho", "Maine", "Utah", "Iowa", "Ohio"],
                                         length=lambda v: v * 5, unit="%")), [])
add("clean-time-columns.svg", frame(columns([30, 34, 38, 41, 45], ["2020", "2021", "2022", "2023", "2024"],
                                            ticks=[0, 10, 20, 30, 40, 50], d1=50, label="Sales ($m)")), [])
add("clean-line.svg", frame(year_lines({"Downtown": [1850, 2080, 2290, 2470, 2640], "Midtown": [1620, 1740, 1860, 1950, 2030],
                                        "Westside": [1410, 1510, 1605, 1680, 1745]}, _years, d0=1000, d1=3000,
                                       ticks=[1000, 1500, 2000, 2500, 3000])), [])
add("clean-pie.svg", frame(pie([45, 30, 15, 10], ["Rent", "Food", "Travel", "Other"])), [])
_r = rng(3)
_xs = lin(0, 100, X0, X1)
_ys = lin(0, 100, Y1, Y0)
add("clean-scatter.svg", frame(yaxis([0, 25, 50, 75, 100], _ys, label="Score (points)")
                               + "\n" + xaxis_numeric([0, 25, 50, 75, 100], _xs, label="Hours studied")
                               + "\n" + "\n".join(f'<circle cx="{_xs(5 + _r() * 90):.1f}" cy="{_ys(5 + _r() * 90):.1f}" r="4" '
                                                  f'fill="{PAL[0]}" fill-opacity="0.6"/>' for _ in range(60))), [])
_bub = []
for i, (x, y, v) in enumerate([(15, 30, 10), (35, 60, 40), (55, 40, 90), (75, 70, 20), (85, 25, 60)]):
    _bub.append(f'<circle cx="{_xs(x):.1f}" cy="{_ys(y):.1f}" r="{4 * math.sqrt(v):.1f}" fill="{PAL[0]}" fill-opacity="0.6">'
                f'<title>City {i}: {v}</title></circle>')
add("clean-bubble-area.svg", frame(yaxis([0, 25, 50, 75, 100], _ys, label="Growth (%)")
                                   + "\n" + xaxis_numeric([0, 25, 50, 75, 100], _xs, label="Density (people/km²)")
                                   + "\n" + "\n".join(_bub)), [])
# grouped columns with a legend, two series
_g = [yaxis([0, 10, 20, 30, 40], lin(0, 40, Y1, Y0), label="Value ($)")]
_ys = lin(0, 40, Y1, Y0)
for i, c in enumerate(["North", "South", "East"]):
    for k, v in enumerate([[22, 30], [18, 25], [35, 28]][i]):
        x = X0 + 30 + i * 170 + k * 55
        _g.append(f'<rect x="{x}" y="{_ys(v):.1f}" width="50" height="{Y1 - _ys(v):.1f}" fill="{PAL[k]}"/>')
    _g.append(f'<text x="{X0 + 82 + i * 170}" y="{Y1 + 16}" font-size="11" fill="{INK2}" text-anchor="middle">{c}</text>')
_g.append(f'<rect x="{X1 - 150}" y="50" width="12" height="10" fill="{PAL[0]}"/><text x="{X1 - 134}" y="59" font-size="11" fill="{INK2}">2023</text>')
_g.append(f'<rect x="{X1 - 80}" y="50" width="12" height="10" fill="{PAL[1]}"/><text x="{X1 - 64}" y="59" font-size="11" fill="{INK2}">2024</text>')
add("clean-grouped-bars.svg", frame("\n".join(_g)), [])
add("clean-histogram.svg", frame(
    yaxis([0, 10, 20, 30], lin(0, 30, Y1, Y0), label="Households (count)")
    + "\n" + "\n".join(f'<rect x="{X0 + i * 88.3:.1f}" y="{lin(0, 30, Y1, Y0)(v):.1f}" width="88.3" '
                       f'height="{Y1 - lin(0, 30, Y1, Y0)(v):.1f}" fill="{PAL[0]}" stroke="#ffffff" stroke-width="1"/>'
                       for i, v in enumerate([4, 12, 25, 22, 9, 3]))
    + "\n" + "\n".join(f'<text x="{X0 + i * 88.3:.1f}" y="{Y1 + 16}" font-size="11" fill="{INK2}" text-anchor="middle">{e}</text>'
                       for i, e in enumerate([0, 10, 20, 30, 40, 50, 60]))), [])

# a d3-style chart: axes built from translated <g class="tick"> groups, dy in em
_d3 = ['<g transform="translate(70,70)">', '<g class="axis" font-size="10" text-anchor="end">',
       '<path class="domain" stroke="#000" d="M-6,260.5H0.5V0.5H-6" fill="none"/>']
for v in (0, 10, 20, 30, 40):
    y = 260 - v * 6.5
    _d3.append(f'<g class="tick" transform="translate(0,{y})"><line stroke="#000" x2="-6"/>'
               f'<text fill="#000" x="-9" dy="0.32em">{v}</text></g>')
_d3.append('</g>')
for i, (c, v) in enumerate([("Oak", 38), ("Ash", 30), ("Elm", 21), ("Fir", 12)]):
    _d3.append(f'<rect x="{20 + i * 120}" y="{260 - v * 6.5}" width="80" height="{v * 6.5}" fill="steelblue"/>')
    _d3.append(f'<text x="{60 + i * 120}" y="278" font-size="10" text-anchor="middle">{c}</text>')
_d3.append('<text x="0" y="-14" font-size="12">Trees counted (thousands)</text></g>')
add("clean-d3-bars.svg", frame("\n".join(_d3)), [])



def vega_bars(values, cats, *, d0, d1, ticks, title="Fixture chart title"):
    """Bars the way Vega renders them: `<path d="M..h..v..h..Z">` marks inside
    translated groups, axis labels placed by transform, role-* classes."""
    ph, bw, step = 260.0, 50.0, 80.0
    ys = lin(d0, d1, ph, 0)
    g = ['<g class="mark-group role-frame root" transform="translate(70,70)">',
         '<g class="mark-group role-axis" role="graphics-symbol">'
         '<g transform="translate(0.5,0.5)"><g class="mark-rule role-axis-grid" pointer-events="none">']
    for t in ticks:
        g.append(f'<line transform="translate(0,{ys(t):.1f})" x2="{len(values) * step}" y2="0" stroke="#ddd"/>')
    g.append('</g></g></g><g class="mark-group role-axis"><g transform="translate(0.5,0.5)">'
             '<g class="mark-text role-axis-label" pointer-events="none">')
    for t in ticks:
        g.append(f'<text text-anchor="end" transform="translate(-7,{ys(t) + 3:.1f})" font-family="sans-serif" '
                 f'font-size="10px" fill="#000">{t:g}</text>')
    g.append('</g><g class="mark-text role-axis-title" pointer-events="none">'
             f'<text text-anchor="middle" transform="translate(-34,{ph / 2}) rotate(-90) translate(0,-2)" '
             'font-family="sans-serif" font-size="11px" font-weight="bold" fill="#000">Price ($)</text></g></g></g>')
    g.append('<g class="mark-rect role-mark marks">')
    for i, v in enumerate(values):
        x = 15 + i * step
        y = ys(v)
        g.append(f'<path d="M{x},{y:.1f}h{bw}v{ph - y:.1f}h-{bw}Z" fill="#4c78a8"><title>{cats[i]}: {v}</title></path>')
    g.append('</g><g class="mark-group role-axis"><g transform="translate(0.5,260.5)">'
             '<g class="mark-text role-axis-label">')
    for i, c in enumerate(cats):
        g.append(f'<text text-anchor="middle" transform="translate({15 + i * step + bw / 2},15)" font-size="10px">{c}</text>')
    g.append('</g></g></g></g>')
    return frame("\n".join(g), title=title)


add("vega-truncated-bars.svg", vega_bars([62, 70, 75, 81, 90], ["Q1", "Q2", "Q3", "Q4", "Q5"], d0=60, d1=90,
                                         ticks=[60, 65, 70, 75, 80, 85, 90]), ["truncated-baseline"])
add("clean-vega-bars.svg", vega_bars([90, 81, 75, 70, 62], ["Oslo", "Rome", "Kyiv", "Riga", "Bern"], d0=0, d1=100,
                                     ticks=[0, 20, 40, 60, 80, 100]), [])
# matplotlib's default svg.fonttype='path': every glyph is an outline, no <text>
add("text-as-outlines.svg",
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 400" width="640" height="400">'
    '<rect width="640" height="400" fill="#ffffff"/>'
    + "".join(f'<rect x="{80 + i * 100}" y="{330 - v}" width="60" height="{v}" fill="#1f77b4"/>'
              for i, v in enumerate([240, 200, 150, 110, 60]))
    + '<path d="M20,20 C22,24 26,24 28,20 Z" fill="#000"/></svg>', [])


def main():
    out = HERE
    for name, svg in FIXTURES.items():
        (out / name).write_text(svg + "\n", encoding="utf-8")
    (out / "expected.json").write_text(json.dumps(EXPECTED, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {len(FIXTURES)} fixtures to {out}")


if __name__ == "__main__":
    main()
