"""Honesty and clarity checks for a chart SVG: the part of a critique that is
about whether a reader will be misled or made to work, not about color.

Everything here is deterministic and offline. It reads geometry back out of the
SVG (`scene`), infers what it can (chart type, axes, bars, lines, slices), and
runs checks drawn from how charts mislead in the wild: truncated bar baselines,
dual axes, uneven or inverted scales, missing titles/units/sources, unlabeled
series, spaghetti, pie slices that don't make a whole, 3D, unsorted nominal
bars, slope-distorting aspect ratios, overplotting, tiny or colliding text,
radius-scaled bubbles, and low-severity chart junk.

Inference is never certain, so each finding says how confident it is and shows
the numbers it rests on. When a check can't run (no axis found, no bars), it is
listed under `checks_skipped` with the reason, rather than passing silently.

Each finding is a dict:

    id, check        stable check id (`check` mirrors `id` for the older schema)
    severity         high | medium | low | info
    category         honesty | clarity | junk
    title            one line
    evidence         what was measured, with numbers
    why              what it does to a reader
    fix              what to change, concretely enough for a person or a host
                     model to apply to the spec or the SVG
    confidence       high | medium | low (how sure the inference is)
    data             the raw numbers
    detail           title + evidence in one string (older consumers read this)
"""

from __future__ import annotations

import math
import re
import statistics
from collections import defaultdict

from . import scene as Sc
from .color import contrast, oklch

SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2, "info": 3}
CATEGORY_ORDER = {"honesty": 0, "clarity": 1, "junk": 2}

# form hints vizier (and some other tools) write on the root <svg>
_FORM_TYPES = {
    "bar-chart": "bar", "stacked-bar": "bar", "histogram": "bar", "column-chart": "bar",
    "line-chart": "line", "slope-chart": "line", "stacked-area": "area", "area-chart": "area",
    "scatterplot": "scatter", "scatter-plot": "scatter", "dot-plot": "dot", "strip-plot": "dot",
    "heatmap": "heatmap", "choropleth": "map", "stat-tile": "tile", "pie-chart": "pie",
    "donut-chart": "pie",
}

_CHROME_CLASS = re.compile(r"\b(domain|tick|grid|axis|legend|annotation|vz-median|vz-highlight|"
                           r"vz-missing|_background)\b", re.I)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_ORDINAL = re.compile(
    r"^\s*(?:q[1-4]|h[12]|fy\s?\d+|\d|[<>≤≥]|under\b|over\b|less\b|more\b|up to\b|at least\b|"
    r"(?:very|somewhat|strongly|extremely|not at all|slightly)\b|"
    r"(?:low|lower|medium|mid|middle|high|higher|highest|lowest|none|some|most|all|never|rarely|"
    r"sometimes|often|always|first|second|third|fourth|last|early|late|small|large|big|"
    r"tier|level|grade|stage|phase|before|after|pre|post|agree|disagree|neutral|poor|fair|good|"
    r"excellent|bad)\b)", re.I)
_RANGE = re.compile(r"^\s*[$€£]?(\d[\d,.]*)\s*(?:[-–—]|to)\s*[$€£]?(\d[\d,.]*)\s*[%a-zA-Z]*\s*$")
_SOURCE = re.compile(r"\b(source|sources|data\s*:|data from|data via|credit|via|according to)\b", re.I)


# ----------------------------------------------------------------- finding

def _finding(id_: str, severity: str, category: str, title: str, evidence: str, why: str, fix: str,
             confidence: str = "high", **data) -> dict:
    return {
        "id": id_, "check": id_, "severity": severity, "category": category, "title": title,
        "evidence": evidence, "why": why, "fix": fix, "confidence": confidence, "data": data,
        "detail": f"{title}. {evidence}",
    }


def _fmt(v: float) -> str:
    a = abs(v)
    if float(v).is_integer() and 1800 <= v <= 2100:
        return str(int(v))      # a year, not 2,019
    if a >= 1000 or float(v).is_integer():
        return f"{v:,.0f}"
    if a >= 10:
        return f"{v:,.1f}"
    return f"{v:,.3g}"


# ----------------------------------------------------------------- model

class Axis:
    """A run of numeric tick labels that line up: values at pixel positions."""

    def __init__(self, orient: str, ticks: list[tuple[float, float, Sc.Text]], units: set[str]):
        self.orient = orient                     # 'v' (values up the side) or 'h' (along the bottom/top)
        self.ticks = sorted(ticks, key=lambda t: t[0])   # (pixel, value, text)
        self.units = units
        px = [t[0] for t in self.ticks]
        vs = [t[1] for t in self.ticks]
        self.px, self.vs = px, vs
        n = len(px)
        mx, my = sum(px) / n, sum(vs) / n
        sxx = sum((p - mx) ** 2 for p in px) or 1e-9
        self.slope = sum((p - mx) * (v - my) for p, v in zip(px, vs)) / sxx   # value per pixel
        self.icpt = my - self.slope * mx
        texts = [t[2] for t in self.ticks]
        self.x0 = min(t.bbox()[0] for t in texts)
        self.x1 = max(t.bbox()[2] for t in texts)
        self.y0 = min(t.bbox()[1] for t in texts)
        self.y1 = max(t.bbox()[3] for t in texts)
        self.side = ""                           # left/right/bottom/top, set by the reader

    def value(self, p: float) -> float:
        return self.slope * p + self.icpt

    def pixel(self, v: float) -> float:
        return (v - self.icpt) / self.slope if self.slope else float("nan")

    @property
    def span(self) -> float:
        return max(self.vs) - min(self.vs)

    @property
    def lo(self) -> float:
        return min(self.vs)

    @property
    def hi(self) -> float:
        return max(self.vs)

    def scale_kind(self) -> tuple[str, dict]:
        """'linear', 'log' or 'inconsistent', with the per-gap numbers."""
        gaps = [(self.px[i + 1] - self.px[i], self.vs[i + 1] - self.vs[i]) for i in range(len(self.px) - 1)]
        gaps = [(dp, dv) for dp, dv in gaps if abs(dp) > 0.5]
        if len(gaps) < 2:
            return "linear", {}
        k = [dv / dp for dp, dv in gaps]
        same_sign = all(x > 0 for x in k) or all(x < 0 for x in k)
        ak = [abs(x) for x in k]
        info = {"pixel_gaps": [round(dp, 1) for dp, _ in gaps], "value_steps": [round(dv, 6) for _, dv in gaps]}
        if same_sign and max(ak) / max(min(ak), 1e-12) <= 1.12:
            return "linear", info
        if all(v > 0 for v in self.vs):
            lk = [math.log10(self.vs[i + 1] / self.vs[i]) / (self.px[i + 1] - self.px[i])
                  for i in range(len(self.px) - 1) if abs(self.px[i + 1] - self.px[i]) > 0.5]
            if lk and (all(x > 0 for x in lk) or all(x < 0 for x in lk)):
                al = [abs(x) for x in lk]
                if max(al) / max(min(al), 1e-12) <= 1.12:
                    return "log", info
        return "inconsistent", info


class Chart:
    def __init__(self, sc: Sc.Scene):
        self.sc = sc
        self.type = "unknown"
        self.confidence = "low"
        self.reasons: list[str] = []
        self.bars: list[Sc.Shape] = []
        self.bar_orient = ""                    # 'v' columns | 'h' bars
        self.baseline: float | None = None      # pixel of the shared bar base
        self.lines: list[Sc.Shape] = []
        self.areas: list[Sc.Shape] = []
        self.points: list[Sc.Shape] = []        # scatter/dot circles
        self.markers: list[Sc.Shape] = []       # circles sitting on line vertices
        self.cells: list[Sc.Shape] = []         # heatmap cells
        self.wedges: list[dict] = []            # pie slices: {shape, cx, cy, r, inner, sweep, ry_ratio}
        self.swatches: list[tuple[Sc.Shape, Sc.Text]] = []
        self.vaxes: list[Axis] = []
        self.haxes: list[Axis] = []
        self.data_bbox: tuple[float, float, float, float] | None = None


def _is_chrome(s: Sc.Shape, sc: Sc.Scene) -> bool:
    if _CHROME_CLASS.search(s.classes or ""):
        return True
    if s.opacity < 0.05:
        return True
    return False


def _fill_is_data(h: str | None, sc: Sc.Scene) -> bool:
    if not h or not h.startswith("#"):
        return False
    if h == sc.surface:
        return False
    L, C = oklch(h)
    if C < 0.02 and L > 0.93:      # panel / near-white chrome
        return False
    return True


def _near(a: float, b: float, tol: float) -> bool:
    return abs(a - b) <= tol


def _legend_swatches(sc: Sc.Scene) -> list[tuple[Sc.Shape, Sc.Text]]:
    out = []
    texts = [t for t in sc.texts if abs(t.rotation) < 1]
    for s in sc.shapes:
        if "_background" in s.classes:
            continue
        small = False
        if s.kind == "rect" and s.width <= 22 and s.height <= 22:
            small = True
        elif s.kind == "circle" and s.r <= 8:
            small = True
        elif s.kind in ("line", "path") and s.width <= 32 and s.height <= 3 and s.stroke_width >= 1.5:
            small = True
        if not small or not s.paint:
            continue
        b = s.bbox
        cy = (b[1] + b[3]) / 2
        for t in texts:
            tb = t.bbox()
            if 1 <= tb[0] - b[2] <= 30 and abs((tb[1] + tb[3]) / 2 - cy) <= max(6, 0.8 * t.size):
                out.append((s, t))
                break
    return out


def _numeric_texts(sc: Sc.Scene) -> list[tuple[Sc.Text, float, str]]:
    out = []
    for t in sc.texts:
        if abs(t.rotation) > 1 or len(t.s) > 14 or re.search(r"title", t.classes or "", re.I):
            continue
        r = Sc.parse_number(t.s)
        if r is not None:
            out.append((t, r[0], r[1]))
    return out


def _cluster(items, key, tol):
    items = sorted(items, key=key)
    groups: list[list] = []
    for it in items:
        if groups and abs(key(it) - key(groups[-1][-1])) <= tol:
            groups[-1].append(it)
        else:
            groups.append([it])
    return groups


def _anchor_x(t: Sc.Text) -> float:
    return t.x


def _find_axes(ch: Chart):
    sc = ch.sc
    nums = _numeric_texts(sc)
    hlines = [s for s in sc.shapes if s.kind == "line" and s.height <= 0.5 and s.width >= 3]
    vlines = [s for s in sc.shapes if s.kind == "line" and s.width <= 0.5 and s.height >= 3]
    db = ch.data_bbox

    for g in _cluster(nums, lambda n: _anchor_x(n[0]), 2.5):
        if len(g) < 3:
            continue
        g = sorted(g, key=lambda n: n[0].y)
        ys = [n[0].y for n in g]
        if ys[-1] - ys[0] < 30 or len(set(round(y) for y in ys)) < len(ys):
            continue
        vals = [n[1] for n in g]
        inc = all(vals[i + 1] > vals[i] for i in range(len(vals) - 1))
        dec = all(vals[i + 1] < vals[i] for i in range(len(vals) - 1))
        if not (inc or dec):
            continue
        ticks = []
        for t, v, _ in g:
            guess = t.y - 0.33 * t.size
            snap = min((ln for ln in hlines if abs(ln.points[0][1] - guess) <= 0.6 * t.size),
                       key=lambda ln: abs(ln.points[0][1] - guess), default=None)
            ticks.append((snap.points[0][1] if snap else guess, v, t))
        ax = Axis("v", ticks, {n[2] for n in g if n[2]})
        if db:
            if ax.x1 <= db[0] + 6:
                ax.side = "left"
            elif ax.x0 >= db[2] - 6:
                ax.side = "right"
            else:
                continue          # numbers inside the marks: value labels, not an axis
        else:
            ax.side = "left" if ax.x1 < sc.width / 2 else "right"
        ch.vaxes.append(ax)

    for g in _cluster(nums, lambda n: n[0].y, 2.5):
        if len(g) < 3:
            continue
        g = sorted(g, key=lambda n: n[0].x)
        xs = [n[0].x for n in g]
        if xs[-1] - xs[0] < 40 or len(set(round(x) for x in xs)) < len(xs):
            continue
        vals = [n[1] for n in g]
        inc = all(vals[i + 1] > vals[i] for i in range(len(vals) - 1))
        dec = all(vals[i + 1] < vals[i] for i in range(len(vals) - 1))
        if not (inc or dec):
            continue
        ticks = []
        for t, v, _ in g:
            px = t.bbox()[0] + (t.bbox()[2] - t.bbox()[0]) / 2 if t.anchor != "middle" else t.x
            snap = min((ln for ln in vlines if abs(ln.points[0][0] - px) <= 4),
                       key=lambda ln: abs(ln.points[0][0] - px), default=None)
            ticks.append((snap.points[0][0] if snap else px, v, t))
        ax = Axis("h", ticks, {n[2] for n in g if n[2]})
        if db:
            if ax.y0 >= db[3] - 6:
                ax.side = "bottom"
            elif ax.y1 <= db[1] + 6:
                ax.side = "top"
            else:
                continue
        else:
            ax.side = "bottom" if ax.y0 > sc.height / 2 else "top"
        ch.haxes.append(ax)


def _wedges(sc: Sc.Scene, cands: list[Sc.Shape]) -> list[dict]:
    out = []
    for s in cands:
        if s.kind != "path" or not s.arcs or not _fill_is_data(s.fill, sc):
            continue
        big = max(s.arcs, key=lambda a: max(a["rx"], a["ry"]))
        r = max(big["rx"], big["ry"])
        if r < 10:
            continue
        outer = [a for a in s.arcs if abs(max(a["rx"], a["ry"]) - r) <= 0.5]
        inner = [a for a in s.arcs if max(a["rx"], a["ry"]) < r - 0.5]
        sweep = sum(abs(a["sweep"]) for a in outer)
        out.append({"shape": s, "cx": big["cx"], "cy": big["cy"], "r": r,
                    "inner": max((max(a["rx"], a["ry"]) for a in inner), default=0.0),
                    "sweep": min(sweep, 360.0), "ry_ratio": max(big["rx"], big["ry"]) / max(1e-9, min(big["rx"], big["ry"])),
                    "start": outer[0]["start"] if outer else 0.0})
    # keep the largest group sharing a center
    groups: list[list[dict]] = []
    for w in out:
        for g in groups:
            if _near(g[0]["cx"], w["cx"], 3) and _near(g[0]["cy"], w["cy"], 3):
                g.append(w)
                break
        else:
            groups.append([w])
    groups = [g for g in groups if len(g) >= 2 or (g and g[0]["sweep"] >= 359)]
    return max(groups, key=len) if groups else []


def _monotone_x(pts) -> bool:
    dx = [pts[i + 1][0] - pts[i][0] for i in range(len(pts) - 1)]
    dx = [d for d in dx if abs(d) > 0.01]
    if not dx:
        return False
    pos = sum(1 for d in dx if d > 0) / len(dx)
    return pos >= 0.9 or pos <= 0.1


def build(sc: Sc.Scene) -> Chart:
    ch = Chart(sc)
    ch.swatches = _legend_swatches(sc)
    swatch_ids = {id(s) for s, _ in ch.swatches}
    marks = [s for s in sc.shapes if id(s) not in swatch_ids and not _is_chrome(s, sc)]

    # lines
    for s in marks:
        if s.kind in ("path", "polyline") and not s.closed and s.stroke and s.stroke.startswith("#") \
                and (s.fill in ("none", None) or s.kind == "polyline" or s.fill == "#000000") \
                and len(s.points) >= 3 and s.width >= 0.05 * sc.width and _monotone_x(s.points):
            pts = s.points
            diag = sum(1 for i in range(len(pts) - 1)
                       if abs(pts[i + 1][0] - pts[i][0]) > 0.3 and abs(pts[i + 1][1] - pts[i][1]) > 0.3)
            if s.height > 1 and (diag >= 1 or len(pts) >= 8):
                ch.lines.append(s)
    # areas
    for s in marks:
        if s.kind in ("path", "polygon") and s.closed and not s.arcs and _fill_is_data(s.fill, sc) \
                and len(s.points) >= 4 and s.width >= 0.15 * sc.width and s.height >= 4:
            ymax = max(p[1] for p in s.points)
            flat = sum(1 for p in s.points if abs(p[1] - ymax) <= 1.0)
            if flat >= 2 and not re.search(r"vz-map", s.classes):
                ch.areas.append(s)
    # pie wedges
    ch.wedges = _wedges(sc, marks)
    wedge_ids = {id(w["shape"]) for w in ch.wedges}
    # rects
    rects = [s for s in marks if s.kind == "rect" and (_fill_is_data(s.fill, sc) or s.gradient)
             and s.width >= 1.5 and s.height >= 1.5
             and s.width * s.height < 0.5 * sc.width * sc.height]
    # heatmap: a grid of equal cells
    if len(rects) >= 6:
        ws = [round(r.width) for r in rects]
        hs = [round(r.height) for r in rects]
        mw, mh = statistics.mode(ws), statistics.mode(hs)
        same = [r for r in rects if abs(r.width - mw) <= 1.5 and abs(r.height - mh) <= 1.5]
        xs = {round(r.bbox[0]) for r in same}
        ys = {round(r.bbox[1]) for r in same}
        if len(same) >= 0.8 * len(rects) and len(xs) >= 2 and len(ys) >= 2 and len(same) >= 0.6 * len(xs) * len(ys):
            ch.cells = same
            rects = [r for r in rects if r not in same]
    if len(rects) >= 2:
        def best(edge_a, edge_b):
            counts: dict[float, list] = defaultdict(list)
            for r in rects:
                for e in (edge_a(r), edge_b(r)):
                    counts[round(e)].append(r)
            # merge neighboring keys
            bestk, bestv = None, []
            for k in counts:
                v = {id(r): r for kk in (k - 1, k, k + 1) for r in counts.get(kk, [])}
                if len(v) > len(bestv):
                    bestk, bestv = k, list(v.values())
            return bestk, bestv
        kv, bv = best(lambda r: r.bbox[3], lambda r: r.bbox[1])
        kh, bh = best(lambda r: r.bbox[0], lambda r: r.bbox[2])

        def thickness_ok(rs, attr):
            th = [getattr(r, attr) for r in rs]
            return max(th) / max(min(th), 1e-9) <= 1.6
        okv = len(bv) >= 2 and thickness_ok(bv, "width") and len({round(r.bbox[0]) for r in bv}) >= 2
        okh = len(bh) >= 2 and thickness_ok(bh, "height") and len({round(r.bbox[1]) for r in bh}) >= 2
        if okv and (not okh or len(bv) >= len(bh)):
            ch.bar_orient, ch.baseline = "v", float(kv)
            ch.bars = [r for r in rects if thickness_ok([r, bv[0]], "width")]
        elif okh:
            ch.bar_orient, ch.baseline = "h", float(kh)
            ch.bars = [r for r in rects if thickness_ok([r, bh[0]], "height")]
        if ch.baseline is not None:
            # refine baseline to the exact median edge
            if ch.bar_orient == "v":
                es = [e for r in ch.bars for e in (r.bbox[3], r.bbox[1]) if abs(e - ch.baseline) <= 1.5]
            else:
                es = [e for r in ch.bars for e in (r.bbox[0], r.bbox[2]) if abs(e - ch.baseline) <= 1.5]
            if es:
                ch.baseline = statistics.median(es)
    # circles
    verts = [(p[0], p[1]) for s in ch.lines for p in s.points]
    circles = [s for s in marks if s.kind in ("circle", "ellipse") and s.r <= 60 and id(s) not in wedge_ids
               and (s.paint or "").startswith("#")]
    for c in circles:
        cx, cy = c.points[0]
        if any(abs(cx - x) <= 1.5 and abs(cy - y) <= 1.5 for x, y in verts):
            ch.markers.append(c)
        else:
            ch.points.append(c)

    if ch.cells or (sc.form or "") in ("heatmap", "choropleth"):
        ch.bars = []          # beside a heatmap or map, rects are the color-ramp legend
        ch.bar_orient, ch.baseline = "", None
    allm = ch.bars + ch.lines + ch.areas + ch.points + ch.cells + [w["shape"] for w in ch.wedges]
    if allm:
        bbs = [m.bbox for m in allm]
        ch.data_bbox = (min(b[0] for b in bbs), min(b[1] for b in bbs), max(b[2] for b in bbs), max(b[3] for b in bbs))
    _find_axes(ch)

    # type
    hint = _FORM_TYPES.get((sc.form or "").strip().lower())
    if hint:
        ch.type, ch.confidence = hint, "high"
        ch.reasons.append(f"root declares data-form=\"{sc.form}\"")
        if sc.form == "small-multiples":
            pass
    elif (sc.form or "").strip().lower() == "small-multiples":
        ch.type = "line" if ch.lines else ("bar" if ch.bars else "unknown")
        ch.confidence = "high"
        ch.reasons.append("root declares small multiples")
    if ch.type == "unknown" or not hint:
        geo = "unknown"
        if len(ch.wedges) >= 2 or (ch.wedges and ch.wedges[0]["sweep"] >= 359):
            geo = "pie"
            ch.reasons.append(f"{len(ch.wedges)} arc wedges share a center")
        elif ch.bars and ch.lines:
            geo = "combo"
            ch.reasons.append(f"{len(ch.bars)} bars and {len(ch.lines)} line(s)")
        elif ch.bars and len(ch.bars) >= max(2, len(ch.points) // 2):
            geo = "bar"
            ch.reasons.append(f"{len(ch.bars)} rects share a {'bottom/top' if ch.bar_orient == 'v' else 'left/right'} edge")
        elif ch.areas:
            geo = "area"
            ch.reasons.append(f"{len(ch.areas)} filled area(s) with a flat base")
        elif ch.lines:
            geo = "line"
            ch.reasons.append(f"{len(ch.lines)} open stroked path(s) running left to right")
        elif len(ch.points) >= 5:
            geo = "scatter"
            ch.reasons.append(f"{len(ch.points)} free-standing circles")
        elif ch.cells:
            geo = "heatmap"
            ch.reasons.append(f"{len(ch.cells)} equal cells in a grid")
        if not hint:
            ch.type = geo
            n = len(ch.reasons)
            ch.confidence = "medium" if n and geo != "unknown" else "low"
    return ch


# ----------------------------------------------------------------- helpers for checks

def _value_axis(ch: Chart) -> Axis | None:
    if ch.bar_orient == "h" or (ch.type == "bar" and ch.bar_orient == "h"):
        axes = ch.haxes
    else:
        axes = ch.vaxes
    if not axes:
        return None
    pref = [a for a in axes if a.side in ("left", "bottom")] or axes
    return max(pref, key=lambda a: len(a.ticks))


def _series_colors_lines(ch: Chart) -> dict[str, list[Sc.Shape]]:
    by: dict[str, list[Sc.Shape]] = defaultdict(list)
    for s in ch.lines:
        by[s.stroke].append(s)  # type: ignore[index]
    return by


def _line_series_count(ch: Chart) -> int:
    n = 0
    for _, ss in _series_colors_lines(ch).items():
        ev = []
        for s in ss:
            b = s.bbox
            ev += [(b[0], 1), (b[2], -1)]
        depth = best = 0
        for _, d in sorted(ev, key=lambda e: (e[0], e[1])):
            depth += d
            best = max(best, depth)
        n += max(1, best)
    return n


def _bar_value_pairs(ch: Chart) -> list[tuple[float, float, Sc.Shape]]:
    """(length_px, labeled value, bar) from tooltips or a number at the bar's end."""
    pairs = []
    nums = _numeric_texts(ch.sc)
    for b in ch.bars:
        x0, y0, x1, y1 = b.bbox
        length = (y1 - y0) if ch.bar_orient == "v" else (x1 - x0)
        v = Sc.last_number(b.tip) if b.tip else None
        if v is None:
            for t, val, _ in nums:
                tb = t.bbox()
                cx, cy = (tb[0] + tb[2]) / 2, (tb[1] + tb[3]) / 2
                if ch.bar_orient == "v":
                    far = y0 if abs(y1 - (ch.baseline or y1)) <= 1.5 else y1
                    if x0 - 2 <= cx <= x1 + 2 and abs(cy - far) <= 22:
                        v = val
                        break
                else:
                    far = x1 if abs(x0 - (ch.baseline or x0)) <= 1.5 else x0
                    if y0 - 2 <= cy <= y1 + 2 and (abs(tb[0] - far) <= 30 or abs(tb[2] - far) <= 30):
                        v = val
                        break
        if v is not None:
            pairs.append((length, v, b))
    return pairs


def _category_labels(ch: Chart) -> list[tuple[Sc.Shape, Sc.Text]]:
    """One text per baseline-touching bar, on the category side, in screen order."""
    out = []
    texts = [t for t in ch.sc.texts if abs(t.rotation) < 1 or ch.bar_orient == "v"]
    base = ch.baseline or 0
    bars = [b for b in ch.bars if (abs(b.bbox[3] - base) <= 1.5 or abs(b.bbox[1] - base) <= 1.5)] \
        if ch.bar_orient == "v" else [b for b in ch.bars if abs(b.bbox[0] - base) <= 1.5 or abs(b.bbox[2] - base) <= 1.5]
    seen_slots = set()
    for b in sorted(bars, key=lambda r: r.bbox[0] if ch.bar_orient == "v" else r.bbox[1]):
        x0, y0, x1, y1 = b.bbox
        slot = round(x0) if ch.bar_orient == "v" else round(y0)
        if slot in seen_slots:
            continue
        seen_slots.add(slot)
        for t in texts:
            tb = t.bbox()
            cx, cy = (tb[0] + tb[2]) / 2, (tb[1] + tb[3]) / 2
            if ch.bar_orient == "v":
                ok = x0 - 4 <= (t.x if t.anchor == "middle" else cx) <= x1 + 4 and 0 < tb[1] - base <= 30
            else:
                ok = y0 - 3 <= cy <= y1 + 3 and 0 <= base - tb[2] <= 40
            if ok:
                out.append((b, t))
                break
    return out


def _is_year(s: str) -> bool:
    return bool(re.fullmatch(r"\s*(1[89]\d\d|20\d\d)\s*", s))


def _is_ordinal_label(s: str) -> bool:
    t = s.strip().lower()
    if _is_year(t) or Sc.parse_number(t) is not None or _RANGE.match(t):
        return True
    if t[:3] in _MONTHS or t[:3] in _DAYS:
        return True
    return bool(_ORDINAL.match(t))


def _bar_lengths(ch: Chart, bars) -> list[float]:
    out = []
    for b in bars:
        x0, y0, x1, y1 = b.bbox
        out.append((y1 - y0) if ch.bar_orient == "v" else (x1 - x0))
    return out


# ----------------------------------------------------------------- checks

def check_baseline(ch: Chart) -> list[dict] | str:
    out = []
    if not ch.bars and not ch.areas:
        if ch.type == "line" and ch.vaxes:
            ax = _value_axis(ch)
            if ax and ax.lo > 0 and ax.scale_kind()[0] == "linear":
                out.append(_finding(
                    "line-baseline-nonzero", "info", "honesty",
                    f"Line chart's value axis starts at {_fmt(ax.lo)}, not zero",
                    f"lowest tick {_fmt(ax.lo)}, highest {_fmt(ax.hi)}.",
                    "Fine for a line, where slope and position carry the value rather than length; it only "
                    "misleads if readers compare heights above the bottom edge as if they were totals.",
                    "No change needed for a line. If the point is the size of the values rather than their "
                    "change, start the axis at 0 (Vega-Lite `scale.zero: true`, matplotlib "
                    "`ax.set_ylim(bottom=0)`) or say in the subtitle that the axis does not start at zero.",
                    "high", axis_min=ax.lo, axis_max=ax.hi))
            return out
        return "no bars or filled areas, whose length/area must start at zero"
    ax = _value_axis(ch)
    kind = ax.scale_kind()[0] if ax else None
    if ch.bars and ch.baseline is not None:
        bars = ch.bars
        base = ch.baseline
        if ax and kind == "log":
            out.append(_finding(
                "bars-on-log-scale", "high", "honesty", "Bars drawn on a logarithmic value axis",
                f"tick values {', '.join(_fmt(v) for v in ax.vs)} are evenly spaced by ratio, not by difference.",
                "A bar's length is read as an amount; on a log axis a bar twice as long can mean ten or a "
                "hundred times the value, and there is no zero to stand on.",
                "Draw dots (a dot plot) instead of bars on a log axis, or use a linear axis from 0 "
                "(Vega-Lite `scale.type: \"linear\", zero: true`).", "high", ticks=ax.vs))
        elif ax and kind == "linear":
            vb = ax.value(base)
            far = []
            for b in bars:
                x0, y0, x1, y1 = b.bbox
                if ch.bar_orient == "v":
                    if abs(y1 - base) <= 1.5:
                        far.append(ax.value(y0))
                    elif abs(y0 - base) <= 1.5:
                        far.append(ax.value(y1))
                else:
                    if abs(x0 - base) <= 1.5:
                        far.append(ax.value(x1))
                    elif abs(x1 - base) <= 1.5:
                        far.append(ax.value(x0))
            tol = 0.015 * max(ax.span, 1e-9)
            if far and ((min(far) >= vb - tol and vb > tol) or (max(far) <= vb + tol and vb < -tol)):
                lens = [abs(ax.pixel(v) - base) for v in far]
                vals = [abs(v) for v in far]
                lie = None
                i_lo, i_hi = vals.index(min(vals)), vals.index(max(vals))
                if vals[i_lo] > 0 and lens[i_lo] > 0 and vals[i_hi] > vals[i_lo]:
                    lie = ((lens[i_hi] - lens[i_lo]) / lens[i_lo]) / ((vals[i_hi] - vals[i_lo]) / vals[i_lo])
                ev = f"bars stand on {_fmt(vb)} (axis ticks {_fmt(ax.lo)}–{_fmt(ax.hi)})"
                if lie is not None:
                    ev += (f"; the longest bar is drawn {lens[i_hi] / lens[i_lo]:.1f}× the shortest though its value "
                           f"is {vals[i_hi] / vals[i_lo]:.2f}× (lie factor {lie:.1f})")
                span_px = abs(ax.pixel(ax.hi) - base)
                out.append(_finding(
                    "truncated-baseline", "high", "honesty",
                    f"Bar value axis starts at {_fmt(vb)}, not zero", ev + ".",
                    "Readers judge bars by length. Cutting the base off makes small differences look like "
                    "multiples — the most common way a bar chart misleads.",
                    f"Start the value axis at 0 (Vega-Lite `scale: {{zero: true}}`; matplotlib "
                    f"`ax.set_{'y' if ch.bar_orient == 'v' else 'x'}lim(0, …)`; Datawrapper: custom range 0–max). "
                    f"In the SVG: keep the baseline at {'y' if ch.bar_orient == 'v' else 'x'}≈{base:.0f}, relabel it 0, "
                    f"and rescale every bar to length = value ÷ {_fmt(ax.hi)} × {span_px:.0f}px (the current plot "
                    "extent), with ticks re-spaced from 0. If the differences are the story, switch to a dot plot, "
                    "which doesn't need a zero baseline.",
                    "high", baseline_value=vb, axis_min=ax.lo, axis_max=ax.hi,
                    lie_factor=round(lie, 2) if lie else None))
        if not any(f["id"] in ("truncated-baseline", "bars-on-log-scale") for f in out):
            pairs = _bar_value_pairs(ch)
            pairs = [p for p in pairs if p[1] != 0]
            if len(pairs) >= 3 and len({p[1] for p in pairs}) >= 3 and \
                    max(p[0] for p in pairs) > 1.05 * min(p[0] for p in pairs):
                L = [p[0] for p in pairs]
                V = [abs(p[1]) for p in pairs]
                n = len(L)
                mv, ml = sum(V) / n, sum(L) / n
                svv = sum((v - mv) ** 2 for v in V) or 1e-9
                a = sum((v - mv) * (l - ml) for v, l in zip(V, L)) / svv
                b = ml - a * mv
                if a <= 0:
                    out.append(_finding(
                        "value-size-mismatch", "high", "honesty",
                        "Bar lengths don't follow their labeled values",
                        f"across {n} labeled bars, larger values are drawn shorter (slope {a:.3f} px per unit).",
                        "The picture and the numbers disagree, so a reader who trusts the bars gets the order wrong.",
                        "Redraw every bar with length = scale(value) from a zero baseline; check the scale's "
                        "domain and that labels are attached to the right bars.", "medium"))
                else:
                    v0 = -b / a
                    resid = max(abs(l - (a * v + b)) / max(l, 1e-9) for l, v in zip(L, V))
                    if v0 > 0.05 * max(V) and min(V) > v0:
                        i_lo, i_hi = V.index(min(V)), V.index(max(V))
                        lie = ((L[i_hi] - L[i_lo]) / L[i_lo]) / ((V[i_hi] - V[i_lo]) / V[i_lo]) if V[i_hi] > V[i_lo] else None
                        out.append(_finding(
                            "truncated-baseline", "high", "honesty",
                            f"Bars are drawn as if they start at about {_fmt(v0)}, not zero",
                            f"{n} bars' lengths fit length ∝ value − {_fmt(v0)} (labels {_fmt(min(V))}–{_fmt(max(V))})"
                            + (f"; lie factor {lie:.1f}" if lie else "") + ". No numeric value axis was found, "
                            "so this comes from the bars' own labels.",
                            "Readers judge bars by length; lengths measured from a hidden non-zero base exaggerate "
                            "the differences.",
                            "Make bar length proportional to the value: length = value × (max length / max value), "
                            "drawn from 0 (Vega-Lite `scale.zero: true`).", "medium",
                            implied_baseline=v0, lie_factor=round(lie, 2) if lie else None))
                    elif resid > 0.12 and max(L) > 8:
                        out.append(_finding(
                            "value-size-mismatch", "high", "honesty",
                            "Bar lengths are not proportional to their labeled values",
                            f"the worst bar is off by {resid:.0%} from a straight-line fit of length to value "
                            f"across {n} labeled bars.",
                            "When the drawn size and the printed number disagree, readers believe the picture.",
                            "Recompute every bar length from one linear scale with domain [0, max]; check that "
                            "each label sits on its own bar.", "medium", worst_residual=round(resid, 3)))
        if not ax and ch.sc.texts and not _bar_value_pairs(ch):   # no <text> at all: outlined glyphs, can't tell
            nums_near = _numeric_texts(ch.sc)
            if not nums_near:
                out.append(_finding(
                    "no-value-scale", "medium", "clarity", "Bars have neither a value axis nor value labels",
                    f"{len(ch.bars)} bars, no numeric tick labels and no numbers printed on or by the bars.",
                    "Without a scale the reader can rank the bars but can't say how big anything is.",
                    "Add a value axis with 3–6 ticks from 0, or print each value at the end of its bar.",
                    "medium"))
    for s in ch.areas:
        if not ax or kind != "linear" or ax.orient != "v":
            break
        ymax = max(p[1] for p in s.points)
        vb = ax.value(ymax)
        tol = 0.015 * max(ax.span, 1e-9)
        top = ax.value(min(p[1] for p in s.points))
        if vb > tol and top > vb:
            out.append(_finding(
                "truncated-baseline", "high", "honesty",
                f"Filled area stands on {_fmt(vb)}, not zero",
                f"the area's flat base maps to {_fmt(vb)} on an axis ticked {_fmt(ax.lo)}–{_fmt(ax.hi)}.",
                "A filled area is read as an amount, like a bar; a cut baseline inflates its changes.",
                f"Start the value axis at 0 (Vega-Lite `scale.zero: true`), filling down to the zero line at "
                f"y≈{ax.pixel(0):.0f}; or drop the fill and draw a plain line, which can start above zero.",
                "high", baseline_value=vb))
            break
    return out


def check_axis_scales(ch: Chart) -> list[dict] | str:
    out = []
    # under columns the bottom numbers are category labels (checked by sorting-order);
    # beside horizontal bars the side numbers are, likewise
    axes = ([] if ch.bar_orient == "h" else list(ch.vaxes)) + ([] if ch.bar_orient == "v" else list(ch.haxes))
    if ch.type in ("heatmap", "map"):
        return "heatmap/map: numbers are a binned color legend, not a position scale"
    if not axes:
        return "no numeric axis found"
    for ax in axes:
        kind, info = ax.scale_kind()
        vals = ", ".join(_fmt(v) for v in ax.vs)
        rounded = kind == "inconsistent" and _rounding_explains(ax)
        if rounded:
            fit = [ax.value(p) for p in ax.px]
            out.append(_finding(
                "rounded-tick-labels", "medium", "honesty", "Tick labels are rounded, so the axis looks uneven",
                f"labels {vals} sit at evenly stepped positions that a linear fit puts at "
                f"{', '.join(f'{v:g}' for v in (round(x, 4) for x in fit))}.",
                "Readers take tick labels at face value; rounded labels misstate the values at the gridlines "
                "and make the steps look irregular.",
                "Print ticks with enough decimals to be exact (7.5, 10, 12.5 — not 8, 10, 12), or choose a "
                "round step that needs none (Vega-Lite `axis.format`, d3 `tickFormat` with the step's precision).",
                "medium", ticks=ax.vs, fitted=[round(x, 6) for x in fit]))
        elif kind == "inconsistent":
            gaps = info.get("pixel_gaps", [])
            steps = info.get("value_steps", [])
            out.append(_finding(
                "inconsistent-tick-intervals", "high", "honesty",
                f"{'Vertical' if ax.orient == 'v' else 'Horizontal'} axis spacing doesn't match its values",
                f"ticks {vals} sit {', '.join(f'{abs(g):.0f}' for g in gaps)} px apart for steps of "
                f"{', '.join(_fmt(abs(s)) for s in steps)} — neither a linear nor a log scale.",
                "The same distance on the axis stands for different amounts, so slopes, gaps and lengths "
                "read wrong everywhere on the chart.",
                "Place every tick with one linear (or explicitly labeled log) scale: pixel = range0 + "
                "(value − domain0) × (range span / domain span); in Vega-Lite drop manual tick positions and let "
                "`scale.type` decide.", "medium", ticks=ax.vs, **info))
        elif kind == "log":
            out.append(_finding(
                "log-scale", "info", "clarity", "Logarithmic axis detected",
                f"ticks {vals} are evenly spaced by ratio.",
                "Log scales are right for rates of change and wide ranges, but many readers read them as linear.",
                "Say so in the axis title or subtitle (\"log scale\"), and keep tick values at round multiples.",
                "medium", ticks=ax.vs))
        else:
            steps = [abs(s) for s in info.get("value_steps", [])]
            if len(steps) >= 2 and max(steps) / max(min(steps), 1e-12) > 1.01:
                out.append(_finding(
                    "irregular-tick-steps", "low", "clarity", "Tick values step unevenly",
                    f"ticks {vals} (steps {', '.join(_fmt(s) for s in steps)}) — placed proportionally, so the scale is honest.",
                    "Uneven steps make the reader do arithmetic to interpolate.",
                    "Use evenly stepped round ticks (e.g. 0, 25, 50, 75, 100); Vega-Lite `axis.tickCount` or explicit "
                    "`axis.values` at a constant step.", "medium", ticks=ax.vs))
    return out


def _rounding_explains(ax: Axis) -> bool:
    """Do the labels fit a linear scale once each is allowed half a unit of
    its own printed precision?"""
    tol = []
    for t in ax.ticks:
        s = re.sub(r"[^0-9.]", "", t[2].s)
        dec = len(s.split(".")[1]) if "." in s else 0
        tol.append(0.5 * 10 ** (-dec) * (abs(t[1]) / max(abs(float(s or 1)), 1e-12) if s else 1))
    # least-squares fit is pulled by the rounding itself; try every pair of ticks as anchors
    n = len(ax.ticks)
    for i in range(n):
        for j in range(i + 1, n):
            for di in (-tol[i], 0, tol[i]):
                for dj in (-tol[j], 0, tol[j]):
                    p1, p2 = ax.px[i], ax.px[j]
                    if abs(p2 - p1) < 1:
                        continue
                    k = ((ax.vs[j] + dj) - (ax.vs[i] + di)) / (p2 - p1)
                    b = ax.vs[i] + di - k * p1
                    # + the value of ~0.15px, since positions are themselves printed rounded
                    if all(abs(k * p + b - v) <= tl + abs(k) * 0.15 + 1e-9 for p, v, tl in zip(ax.px, ax.vs, tol)):
                        return True
    return False


def check_reversed(ch: Chart) -> list[dict] | str:
    out = []
    if not ch.vaxes and not ch.haxes:
        return "no numeric axis found"
    for ax in ch.vaxes:
        if ch.bar_orient == "h" or all(_is_year(t[2].s) for t in ax.ticks):
            continue   # category labels beside bars; years listed top-down read in order
        if ax.slope > 0 and ax.scale_kind()[0] != "inconsistent":
            rank = any(re.search(r"\brank", t.s, re.I) for t in ch.sc.texts)
            out.append(_finding(
                "inverted-axis", "low" if rank else "high", "honesty",
                "Vertical axis is upside down: values grow downward",
                f"ticks run {_fmt(ax.vs[0])} at the top to {_fmt(ax.vs[-1])} at the bottom."
                + (" A 'rank' label suggests this may be intentional." if rank else ""),
                "Readers assume up means more. An inverted axis makes a rise look like a fall — the "
                "'Stand Your Ground' chart problem.",
                "Flip the scale so larger values are higher (Vega-Lite remove `scale.reverse: true`; SVG: map "
                "the domain [min, max] to range [bottom, top]). If inversion is intended (ranks), say so in the "
                "axis title.", "high", ticks=ax.vs))
    for ax in ch.haxes:
        if ax.slope < 0 and ax.scale_kind()[0] != "inconsistent" and not (ch.bar_orient == "v" and ch.type == "bar"):
            out.append(_finding(
                "inverted-axis", "medium", "honesty", "Horizontal axis runs right to left",
                f"ticks run {_fmt(ax.vs[0])} on the left to {_fmt(ax.vs[-1])} on the right.",
                "Readers expect values (and time) to increase to the right; a reversed axis flips every trend.",
                "Map the domain [min, max] to range [left, right] (Vega-Lite: remove `scale.reverse`).",
                "high", ticks=ax.vs))
    return out


def check_dual_axes(ch: Chart) -> list[dict] | str:
    left = [a for a in ch.vaxes if a.side == "left"]
    right = [a for a in ch.vaxes if a.side == "right"]
    if not left or not right:
        return "fewer than two vertical axes"
    if (ch.sc.form or "") == "small-multiples":
        return "small multiples: per-panel axes"
    a, b = max(left, key=lambda x: len(x.ticks)), max(right, key=lambda x: len(x.ticks))
    lo, hi = max(min(a.px), min(b.px)), min(max(a.px), max(b.px))
    overlap = (hi - lo) / max(1e-9, min(max(a.px) - min(a.px), max(b.px) - min(b.px)))
    if overlap < 0.5:
        return "left and right number columns don't overlap vertically"
    worst = max(abs(a.value(p) - v) for p, v in zip(b.px, b.vs)) / max(b.span, 1e-9)
    if worst <= 0.03:
        return "right-hand numbers repeat the left scale"
    return [_finding(
        "dual-axes", "high", "honesty", "Two different value scales share one plot",
        f"left axis {_fmt(a.lo)}–{_fmt(a.hi)}, right axis {_fmt(b.lo)}–{_fmt(b.hi)}; the same height means "
        f"different values on each side.",
        "Where two lines cross, how steep each looks and which is 'ahead' are all artifacts of how the "
        "designer chose to stretch the two scales; readers take them as findings.",
        "Split into two charts on a shared x axis (small multiples), or index both series to 100 at a common "
        "start and plot them on one axis.", "high", left=a.vs, right=b.vs)]


def check_titles(ch: Chart) -> list[dict] | str:
    sc = ch.sc
    out = []
    if not sc.texts:
        return ("no <text> elements — text may be drawn as outlines (e.g. matplotlib's default "
                "svg.fonttype='path'), so titles, units and sources can't be read")
    words = [t for t in sc.texts if Sc.parse_number(t.s) is None and len(t.s.strip()) >= 3]
    sizes = [t.size for t in sc.texts] or [12]
    med = statistics.median(sizes)
    top = [t for t in words if t.y <= 0.25 * sc.height + 10 and abs(t.rotation) < 1]
    cands = [t for t in top if "title" in (t.classes or "").lower() or t.size >= 1.2 * med or (t.bold and len(t.s) >= 8)]
    # the headline is the largest of them; smaller top text is subtitle or labels
    big = max((t.size for t in cands), default=0)
    title = [t for t in cands if t.size >= big - 0.5 and (t.size >= 1.2 * med or t.bold or "title" in (t.classes or "").lower())]
    if not title:
        out.append(_finding(
            "missing-title", "medium", "clarity", "No visible title",
            f"no text in the top quarter is larger or bolder than the body type ({med:.0f}px)"
            + (f"; the only title is hidden metadata: \"{sc.meta_title[:60]}\"" if sc.meta_title else "") + ".",
            "Without a headline the reader has to work out what the chart is for, and will often take away "
            "the wrong comparison.",
            "Add a title that states the finding (\"Rents rose fastest downtown\"), not just the variables, "
            "at the top in larger type; Vega-Lite `title`, matplotlib `ax.set_title` / `fig.suptitle`.",
            "medium"))
    ttext = {id(t) for t in title}
    subtitle = [t for t in top if id(t) not in ttext]
    # value-axis title / units
    ax = _value_axis(ch)
    if ax is not None and ch.type not in ("heatmap", "map", "pie", "tile"):
        has_unit = bool(ax.units)
        labelled = False
        for t in words:
            if id(t) in ttext:
                continue
            tb = t.bbox()
            cls = (t.classes or "").lower()
            if "axis-label" in cls or "axis-title" in cls:
                labelled = True
                break
            if ax.orient == "v":
                near_side = (abs(t.rotation) > 45 and (abs(tb[2] - ax.x0) <= 80 or abs(tb[0] - ax.x1) <= 80))
                above = 0 <= ax.y0 - tb[3] <= 40 and (abs(tb[0] - ax.x0) <= 120 or abs(tb[2] - ax.x1) <= 120)
                if near_side or above:
                    labelled = True
                    break
            else:
                below = 0 <= tb[1] - ax.y1 <= 40 and tb[2] >= ax.x0 - 40 and tb[0] <= ax.x1 + 40
                if below:
                    labelled = True
                    break
        if not has_unit and not labelled:
            sev, conf = ("low", "low") if subtitle else ("medium", "medium")
            out.append(_finding(
                "missing-axis-title", sev, "clarity",
                "Value axis has no title or unit",
                f"ticks {', '.join(_fmt(v) for v in ax.vs[:6])} carry no unit symbol and no axis label was found"
                + ("; a subtitle exists and may state the unit" if subtitle else "") + ".",
                "Numbers without a unit are uninterpretable: dollars or percent, per month or per year, "
                "thousands or millions.",
                "Label the value axis with the measure and unit (\"Median rent, $ per month\"), or put the unit "
                "on the top tick (\"$3,000\") or in the subtitle; Vega-Lite `axis.title`, matplotlib `ax.set_ylabel`.",
                conf))
    if not any(_SOURCE.search(t.s) for t in sc.texts):
        out.append(_finding(
            "missing-source", "medium", "clarity", "No source line",
            "no visible text names a source (\"Source:\", \"Data:\", \"via\", \"credit\").",
            "Readers can't check the numbers or judge who produced them; an unsourced chart travels without "
            "its credibility.",
            "Add a source line at the bottom left: \"Source: <publisher>, <dataset>, <year>\"; Datawrapper "
            "`describe.source-name`, Vega-Lite a `title.subtitle` or a text mark below the plot.",
            "high"))
    return out


_PANEL_CLASS = re.compile(r"(^|[\s_-])(panel|facet|header)", re.I)


def _panel_titles(ch: Chart, texts: list) -> list:
    """Texts that title a panel: in a figure declared as small multiples, or marked
    with a panel / facet / header class (vizier's `vz-panel-title`, Vega's facet
    headers). Empty when the figure isn't faceted."""
    faceted = (ch.sc.form or "").strip().lower() == "small-multiples"
    return [t for t in texts if t.rotation == 0 and (_PANEL_CLASS.search(t.classes or "") or faceted)
            and len(t.s.strip()) >= 2]


def _titled_panel(bb: tuple[float, float, float, float], titles: list) -> bool:
    """A title sits above the mark, inside its panel (within a panel's height), and
    starts within the mark's horizontal span."""
    for t in titles:
        tb = t.bbox()
        if tb[3] <= bb[1] + 2 and bb[1] - tb[3] <= 200 and bb[0] - 50 <= tb[0] <= bb[2]:
            return True
    return False


def check_series_labels(ch: Chart) -> list[dict] | str:
    sc = ch.sc
    texts = [t for t in sc.texts if Sc.parse_number(t.s) is None and len(t.s.strip()) >= 1]
    sw_colors = {s.paint for s, _ in ch.swatches}
    colored_text = {t.fill for t in texts if t.fill}
    series: dict[str, list] = {}
    kind = ""
    if ch.lines:
        kind = "line"
        for c, ss in _series_colors_lines(ch).items():
            series[c] = ss
    elif ch.wedges:
        kind = "pie"
        for w in ch.wedges:
            series.setdefault(w["shape"].fill, []).append(w)
    elif ch.areas and len({a.fill for a in ch.areas}) >= 2:
        kind = "area"
        for a in ch.areas:
            series.setdefault(a.fill, []).append(a)
    elif ch.bars and len({b.fill for b in ch.bars}) >= 2 and not ch.cells:
        kind = "bar"
        for b in ch.bars:
            series.setdefault(b.fill, []).append(b)
    elif ch.points and len({p.paint for p in ch.points if Sc.is_chromatic(p.paint)}) >= 2:
        kind = "point"
        for p in ch.points:
            if Sc.is_chromatic(p.paint):
                series.setdefault(p.paint, []).append(p)
    if len(series) < 2:
        return "fewer than two colored series"
    if kind == "bar":
        # a highlight color on one bar of a single series is emphasis, not a series
        fills = [b.fill for b in ch.bars]
        if ch.bar_orient and len(_category_labels(ch)) >= 0.8 * len(ch.bars) and \
                max(fills.count(f) for f in set(fills)) >= len(fills) - 1:
            return "one series with an emphasized bar"
    unlabeled, direct, legend = [], [], []
    panel_titles = _panel_titles(ch, texts)
    for c, items in series.items():
        has_direct = c in colored_text
        if not has_direct and panel_titles and kind in ("line", "bar", "area"):
            # small multiples: each panel is titled by its series, so the title is the label
            has_direct = all(_titled_panel(it.bbox, panel_titles) for it in items)
        if not has_direct and kind == "line":
            for s in items:
                for (px, py) in (s.points[0], s.points[-1]):
                    for t in texts:
                        tb = t.bbox()
                        if (abs(tb[0] - px) <= 45 or abs(tb[2] - px) <= 45) and abs((tb[1] + tb[3]) / 2 - py) <= max(14, t.size * 1.4):
                            has_direct = True
                            break
                    if has_direct:
                        break
        if not has_direct and kind in ("bar", "area", "pie"):
            for it in items:
                if kind == "pie":
                    w = it
                    mid = math.radians(w["start"] + w["shape"].arcs[0]["sweep"] / 2) if w["shape"].arcs else 0
                    for t in texts:
                        d = math.hypot(t.x - w["cx"], t.y - w["cy"])
                        if d <= 1.6 * w["r"] + 40:
                            ang = math.atan2(t.y - w["cy"], t.x - w["cx"])
                            if abs((ang - mid + math.pi) % (2 * math.pi) - math.pi) <= max(
                                    0.35, math.radians(abs(w["sweep"]) / 2)):
                                has_direct = True
                                break
                else:
                    b = it.bbox
                    for t in texts:
                        if b[0] <= t.x <= b[2] and b[1] <= t.y <= b[3] + 2:
                            has_direct = True
                            break
                if has_direct:
                    break
        if has_direct:
            direct.append(c)
        elif c in sw_colors:
            legend.append(c)
        else:
            unlabeled.append(c)
    n = len(series)
    out = []
    if len(unlabeled) == n:
        out.append(_finding(
            "unlabeled-series", "high", "clarity", f"{n} colored series and nothing says which is which",
            f"series colors {', '.join(sorted(series)[:8])}; no legend swatch, no direct label, no text in a series color.",
            "The reader can see that the groups differ but not which group is which — the chart can't be read.",
            "Label each series directly at its last point (lines) or on the segment (bars/slices); a legend "
            "with one swatch per color is the fallback. Vega-Lite: add a text layer at the max-x point per series.",
            "medium", series=sorted(series)))
    elif unlabeled:
        out.append(_finding(
            "unlabeled-series", "medium", "clarity", f"{len(unlabeled)} of {n} series have no label",
            f"no legend entry or direct label found for {', '.join(sorted(unlabeled))}.",
            "An unlabeled series is noise, or worse, gets attributed to the wrong group.",
            "Add the missing labels; check the legend lists every color that appears in the marks.",
            "medium", unlabeled=sorted(unlabeled)))
    if legend and not direct and not unlabeled and n >= 4:
        out.append(_finding(
            "legend-lookup", "medium" if kind == "line" else "low", "clarity",
            f"{n} series identified only by a legend",
            f"{n} series colors, each matched only through a legend swatch; no direct labels.",
            "With four or more series the eye shuttles between legend and marks for every reading, and "
            "similar colors get swapped.",
            "Label each line at its right end (and drop the legend), or facet into small multiples with the "
            "series name as each panel's title.", "medium", series=n))
    return out


def check_too_many(ch: Chart) -> list[dict] | str:
    out = []
    ran = False
    if ch.lines:
        ran = True
        n = _line_series_count(ch)
        if n >= 8:
            out.append(_finding(
                "too-many-series", "medium", "clarity", f"{n} lines in one plot (spaghetti)",
                f"{n} line series counted (by color and overlapping x-extent).",
                "Past about seven lines, crossings hide every individual trend and colors can't be told apart.",
                "Highlight the 1–3 series the story is about in color and draw the rest in light gray, or "
                "split into small multiples (one panel per series, shared axes).", "medium", series=n))
    if ch.bars:
        ran = True
        k = len({b.fill for b in ch.bars})
        if k >= 8:
            out.append(_finding(
                "too-many-series", "medium", "clarity", f"{k} colors of bar segments",
                f"{k} distinct fills across {len(ch.bars)} bars.",
                "Stacked or grouped bars with this many colors can't be matched to a legend reliably.",
                "Keep the 4–5 categories that matter and fold the rest into a gray \"Other\", or use small multiples.",
                "medium", colors=k))
    if ch.wedges:
        ran = True
        n = len(ch.wedges)
        if n > 6:
            out.append(_finding(
                "too-many-slices", "medium", "clarity", f"Pie with {n} slices",
                f"{n} wedges around one center; the smallest spans {min(w['sweep'] for w in ch.wedges):.1f}°.",
                "Angles are hard to compare; past five or six slices the small ones are unreadable and unrankable.",
                "Use a sorted bar chart, or keep the top 4–5 slices and fold the rest into \"Other\".",
                "high", slices=n))
    return out if ran else "no lines, bars or slices"


def check_pie(ch: Chart) -> list[dict] | str:
    if not ch.wedges:
        return "no pie or donut"
    out = []
    total = sum(w["sweep"] for w in ch.wedges)
    if total < 350:
        out.append(_finding(
            "pie-not-whole", "medium", "honesty", f"Pie slices cover {total:.0f}° of 360°",
            f"{len(ch.wedges)} slices sum to {total:.1f}° — {360 - total:.0f}° of the circle is empty.",
            "A pie promises parts of one whole. A gap means a category is missing or the parts aren't shares "
            "of a whole, so every slice's apparent share is wrong.",
            "Add the missing share (e.g. \"Other\" / \"No answer\") so slices sum to 100%, or, if the values "
            "aren't parts of a whole, use a bar chart.", "medium", degrees=round(total, 1)))
    elif total > 365:
        out.append(_finding(
            "pie-not-whole", "high", "honesty", f"Pie slices overlap: {total:.0f}° drawn",
            f"slices sum to {total:.1f}°, more than a full circle.",
            "Overlapping slices mean the shares add to more than 100% — the data are not parts of one whole.",
            "Use a bar chart for values that aren't mutually exclusive shares (e.g. multi-select survey answers).",
            "medium", degrees=round(total, 1)))
    r = max(w["r"] for w in ch.wedges)
    cx, cy = ch.wedges[0]["cx"], ch.wedges[0]["cy"]
    pcts = []
    for t in ch.sc.texts:
        if t.s.strip().endswith("%") and math.hypot(t.x - cx, t.y - cy) <= 2.2 * r:
            v = Sc.parse_number(t.s)
            if v is not None:
                pcts.append(v[0])
    if len(pcts) >= 2 and len(pcts) >= len(ch.wedges) - 1 and abs(sum(pcts) - 100) > 2:
        out.append(_finding(
            "pie-not-whole", "high", "honesty", f"Pie labels add up to {sum(pcts):.0f}%, not 100%",
            f"{len(pcts)} percent labels: {', '.join(_fmt(p) + '%' for p in pcts)} = {sum(pcts):.1f}%.",
            "If the shares don't add to 100% the data aren't parts of one whole and a pie misrepresents them.",
            "Use a bar chart (one bar per answer, from zero) — or fix the shares so they sum to 100%.",
            "high", percents=pcts, total=round(sum(pcts), 1)))
    return out


def check_3d(ch: Chart) -> list[dict] | str:
    sc = ch.sc
    out = []
    data = ch.bars + ch.lines + ch.areas + ch.points + [w["shape"] for w in ch.wedges]
    sheared = [s for s in data if s.sheared]
    if ch.wedges and max(w["ry_ratio"] for w in ch.wedges) > 1.15:
        ratio = max(w["ry_ratio"] for w in ch.wedges)
        out.append(_finding(
            "three-d-effect", "high", "honesty", "Tilted (3D) pie",
            f"slice arcs are elliptical (radius ratio {ratio:.2f}:1), so the pie is drawn in perspective.",
            "Perspective makes front slices look larger than back slices of the same share.",
            "Draw a flat circle (equal rx and ry), or better, a sorted bar chart.", "high", ratio=round(ratio, 2)))
    ellipses = [s for s in sc.shapes if s.kind == "ellipse" and s.rx > 10 and max(s.rx, s.ry) / max(1e-9, min(s.rx, s.ry)) > 1.3
                and _fill_is_data(s.fill, sc)]
    if ellipses and ch.wedges and not out:
        out.append(_finding(
            "three-d-effect", "high", "honesty", "Pie drawn with an elliptical (3D) base",
            f"{len(ellipses)} filled ellipse(s) under the slices.",
            "Perspective distorts slice areas.", "Draw a flat circle, or a sorted bar chart.", "medium"))
    if sheared:
        out.append(_finding(
            "three-d-effect", "high", "honesty", "Data marks are skewed (perspective/3D transform)",
            f"{len(sheared)} data mark(s) sit under a skew/shear transform.",
            "Skewed marks have no consistent baseline or length, so values can't be read off them.",
            "Remove the skew transform; draw marks in plain 2D.", "high", marks=len(sheared)))
    faces = 0
    corners = {(round(x), round(y)) for b in ch.bars for (x, y) in b.points}
    for s in sc.shapes:
        if s.kind in ("polygon", "path") and s.closed and 4 <= len(s.points) <= 6 and not s.arcs and _fill_is_data(s.fill, sc):
            pts = s.points
            diag = sum(1 for i in range(len(pts) - 1)
                       if abs(pts[i + 1][0] - pts[i][0]) > 1 and abs(pts[i + 1][1] - pts[i][1]) > 1)
            touch = sum(1 for (x, y) in pts if any(abs(x - cx) <= 2 and abs(y - cy) <= 2
                                                     for cx, cy in corners))
            if diag >= 2 and touch >= 2:
                faces += 1
    if faces >= 2:
        out.append(_finding(
            "three-d-effect", "high", "honesty", "3D bars (side/top faces)",
            f"{faces} slanted faces attached to bar corners.",
            "With depth, it is unclear whether a bar's value is read at its front or back edge, and the extra "
            "faces add area that isn't data.",
            "Remove the side and top faces; draw flat 2D bars from a zero baseline.", "medium", faces=faces))
    fx = [s for s in data if s.gradient]
    shadows = [s for s in data if s.filtered]
    if fx or shadows:
        bits = []
        if fx:
            bits.append(f"{len(fx)} data mark(s) filled with a gradient")
        if shadows:
            bits.append(f"{len(shadows)} with a filter (drop shadow/blur)")
        out.append(_finding(
            "decorative-effects", "low", "junk", "Gradients or shadows on data marks",
            "; ".join(bits) + ".",
            "Gradients change a mark's apparent color along its length and shadows blur its edge; both add ink "
            "that carries no data.",
            "Use flat fills and remove `filter` attributes from data marks.", "high"))
    return out


def check_sorting(ch: Chart) -> list[dict] | str:
    if not ch.bars or ch.cells:
        return "no bar chart"
    fills = sorted((sum(1 for b in ch.bars if b.fill == f) for f in {b.fill for b in ch.bars}), reverse=True)
    if len(fills) >= 2 and fills[1] >= 2:
        return "multi-series bars"
    labs = _category_labels(ch)
    if len(labs) < 5 or len(labs) < 0.8 * len({round(b.bbox[0] if ch.bar_orient == 'v' else b.bbox[1]) for b in ch.bars}):
        return "fewer than five labeled bars"
    names = [t.s for _, t in labs]
    out = []
    years = [int(n) for n in names if _is_year(n)]
    if len(years) == len(names):
        inc = all(years[i + 1] > years[i] for i in range(len(years) - 1))
        dec = all(years[i + 1] < years[i] for i in range(len(years) - 1))
        if not inc and not dec:
            out.append(_finding(
                "item-order", "medium", "honesty", "Years are out of order",
                f"category order: {', '.join(names)}.",
                "Readers scan time left to right (or top to bottom); a shuffled sequence invents ups and downs.",
                "Sort the categories chronologically (Vega-Lite `sort: null` on a temporal/ordinal field).",
                "high", order=names))
        elif dec and ch.bar_orient == "v":
            out.append(_finding(
                "inverted-axis", "medium", "honesty", "Time runs right to left",
                f"years {names[0]} → {names[-1]} from left to right.",
                "Readers expect time to move rightward; reversed time flips every trend.",
                "Order the years ascending left to right.", "high", order=names))
        else:
            gaps = [abs(years[i + 1] - years[i]) for i in range(len(years) - 1)]
            slots = sorted({round((b.bbox[0] + b.bbox[2]) / 2 if ch.bar_orient == 'v' else (b.bbox[1] + b.bbox[3]) / 2)
                            for b, _ in labs})
            sp = [slots[i + 1] - slots[i] for i in range(len(slots) - 1)]
            even = sp and max(sp) / max(min(sp), 1e-9) <= 1.1
            if even and max(gaps) != min(gaps):
                out.append(_finding(
                    "uneven-time-categories", "medium", "honesty",
                    "Evenly spaced bars stand for uneven time gaps",
                    f"years {', '.join(names)}: gaps of {', '.join(str(g) for g in gaps)} years drawn at equal spacing.",
                    "The reader assumes equal steps in time; skipped years compress or stretch the trend.",
                    "Place bars on a true time scale (Vega-Lite `type: temporal`), mark the gap, or show every year.",
                    "high", years=years, gaps=gaps))
        return out
    if any(_is_ordinal_label(n) for n in names):
        return "categories look ordered (dates, ranges, ranks or scale words)"
    lens = [_bar_lengths(ch, [b])[0] for b, _ in labs]
    inc = all(lens[i + 1] >= lens[i] - 0.5 for i in range(len(lens) - 1))
    dec = all(lens[i + 1] <= lens[i] + 0.5 for i in range(len(lens) - 1))
    if not inc and not dec:
        out.append(_finding(
            "unsorted-bars", "low", "clarity", f"{len(lens)} nominal bars in no particular order",
            f"categories ({', '.join(names[:5])}{'…' if len(names) > 5 else ''}) have no natural order and "
            "the bar lengths go up and down.",
            "Sorted bars let the reader see the ranking and find the largest and smallest at once.",
            "Sort by value, largest first (Vega-Lite `sort: \"-x\"` / `\"-y\"`), unless the categories have a "
            "meaningful order (alphabetical lookup, geography).", "medium", order=names))
    return out


def check_binning(ch: Chart) -> list[dict] | str:
    texts = [t for t in ch.sc.texts if _RANGE.match(t.s)]
    out = []
    ran = False
    if len(texts) >= 3:
        ran = True
        rows = _cluster(texts, lambda t: t.y, 3) + _cluster(texts, lambda t: t.x, 3)
        g = max(rows, key=len)
        if len(g) >= 3:
            spans = []
            for t in g:
                m = _RANGE.match(t.s)
                a, b = float(m.group(1).replace(",", "")), float(m.group(2).replace(",", ""))
                spans.append(round(b - a, 6))
            core = spans[1:-1] if len(spans) > 3 else spans
            if spans and max(core) - min(core) > 0.02 * max(core) + 1e-9:
                out.append(_finding(
                    "inconsistent-binning", "medium", "honesty", "Bins have unequal widths",
                    f"bin labels {', '.join(t.s for t in g)} span {', '.join(_fmt(s) for s in spans)} units.",
                    "When wider bins collect more cases just by being wider, their bars look like peaks that "
                    "aren't in the data.",
                    "Use equal-width bins (Vega-Lite `bin: {step: …}`), or plot density (count ÷ bin width) "
                    "and say so.", "medium", labels=[t.s for t in g], widths=spans))
    if ch.bars and ch.bar_orient == "v" and len(ch.bars) >= 4:
        bs = sorted(ch.bars, key=lambda b: b.bbox[0])
        contiguous = all(abs(bs[i + 1].bbox[0] - bs[i].bbox[2]) <= 1.6 for i in range(len(bs) - 1))
        if contiguous:
            ran = True
            ws = [b.width for b in bs]
            if max(ws) / max(min(ws), 1e-9) > 1.15 and not out:
                out.append(_finding(
                    "inconsistent-binning", "medium", "honesty", "Histogram bars have unequal widths",
                    f"{len(bs)} touching bars, widths {min(ws):.0f}–{max(ws):.0f} px.",
                    "With unequal bins, bar height (count) is not comparable across bins.",
                    "Use equal-width bins, or make height = count ÷ width so area carries the count.",
                    "medium", widths=[round(w, 1) for w in ws]))
    return out if ran else "no bins or histogram"


def check_aspect(ch: Chart) -> list[dict] | str:
    if not ch.lines:
        return "no line chart"
    angles = []
    for s in ch.lines:
        p = s.points
        for i in range(len(p) - 1):
            dx, dy = p[i + 1][0] - p[i][0], p[i + 1][1] - p[i][1]
            if abs(dx) > 0.3:
                angles.append(abs(math.degrees(math.atan2(dy, dx))) if dx > 0 else abs(math.degrees(math.atan2(dy, -dx))))
    if len(angles) < 4:
        return "too few line segments"
    med = statistics.median(angles)
    db = ch.data_bbox or (0, 0, 1, 1)
    asp = (db[2] - db[0]) / max(1e-9, db[3] - db[1])
    if med > 70:
        return [_finding(
            "aspect-steep", "medium", "honesty", f"Lines are very steep (median slope {med:.0f}°)",
            f"median absolute segment angle {med:.1f}° across {len(angles)} segments; plot is {asp:.2f}:1 (w:h).",
            "An over-tall, narrow plot makes every change look dramatic; Cleveland's banking-to-45° heuristic "
            "puts the typical slope near 45°.",
            f"Widen the plot (or shorten it) until the median slope is near 45° — here roughly "
            f"{math.tan(math.radians(med)):.1f}× wider relative to its height.", "medium",
            median_angle=round(med, 1), aspect=round(asp, 2))]
    if med < 2:
        return [_finding(
            "aspect-flat", "low", "clarity", f"Lines are nearly flat (median slope {med:.1f}°)",
            f"median absolute segment angle {med:.1f}° across {len(angles)} segments; plot is {asp:.2f}:1 (w:h).",
            "A very wide, short plot flattens real changes so readers miss them.",
            "Make the plot taller relative to its width, or tighten the value range, so the typical slope "
            "approaches 45°; for small changes on a large base, plot the change itself.", "medium",
            median_angle=round(med, 1), aspect=round(asp, 2))]
    return []


def check_axis_range(ch: Chart) -> list[dict] | str:
    if ch.type not in ("line", "scatter") or not ch.vaxes:
        return "not a line/scatter with a vertical axis"
    ax = _value_axis(ch)
    ys = [p[1] for s in ch.lines for p in s.points] + [c.points[0][1] for c in ch.points]
    if len(ys) < 3 or ax is None or max(ys) - min(ys) < 1:
        return "too few data positions"
    span_px = max(ax.px) - min(ax.px)
    frac = (max(ys) - min(ys)) / max(span_px, 1e-9)
    if frac < 0.2:
        return [_finding(
            "axis-range-too-wide", "medium", "honesty", f"Data fill only {frac:.0%} of the value axis",
            f"marks span {max(ys) - min(ys):.0f} px of a {span_px:.0f} px axis ({_fmt(ax.lo)}–{_fmt(ax.hi)}).",
            "An axis padded far beyond the data flattens the trend and hides variation the reader should see.",
            f"Fit the axis to the data (about {_fmt(ax.value(max(ys)))}–{_fmt(ax.value(min(ys)))}); for a line, "
            "a non-zero baseline is fine (Vega-Lite `scale.zero: false`, `scale.nice: true`).", "medium",
            fraction=round(frac, 3))]
    return []


def check_canvas(ch: Chart) -> list[dict] | str:
    sc = ch.sc
    data = ch.bars + ch.lines + ch.areas + ch.points
    if not data:
        return "no data marks"
    out_of = [s for s in data if s.bbox[0] < -2 or s.bbox[1] < -2 or s.bbox[2] > sc.width + 2 or s.bbox[3] > sc.height + 2]
    if out_of:
        return [_finding(
            "marks-outside-canvas", "medium", "honesty", f"{len(out_of)} data mark(s) run off the canvas",
            f"mark extents exceed the {sc.width:.0f}×{sc.height:.0f} viewBox.",
            "Clipped marks hide their true size; the largest values are the ones cut off.",
            "Extend the value-axis domain to cover the maximum (Vega-Lite `scale.domain`), or enlarge the viewBox.",
            "medium", marks=len(out_of))]
    return []


def check_overplotting(ch: Chart) -> list[dict] | str:
    pts = ch.points
    if len(pts) < 20:
        return "fewer than 20 points"
    cell = max(4.0, max(p.r for p in pts) * 2)
    grid: dict[tuple[int, int], list[int]] = defaultdict(list)
    for i, p in enumerate(pts):
        x, y = p.points[0]
        grid[(int(x // cell), int(y // cell))].append(i)
    over = set()
    dup = 0
    for i, p in enumerate(pts):
        x, y = p.points[0]
        gx, gy = int(x // cell), int(y // cell)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for j in grid.get((gx + dx, gy + dy), []):
                    if j <= i:
                        continue
                    q = pts[j]
                    d = math.hypot(x - q.points[0][0], y - q.points[0][1])
                    if d < max(p.r, q.r):
                        over.add(i)
                        over.add(j)
                        if d < 0.5:
                            dup += 1
    frac = len(over) / len(pts)
    opaque = statistics.median(p.opacity for p in pts) >= 0.85
    thr = 0.3 if opaque else 0.5
    if frac >= thr:
        return [_finding(
            "overplotting", "medium" if opaque else "low", "clarity",
            f"{frac:.0%} of {len(pts)} points overlap another",
            f"{len(over)} points are within one radius of a neighbor ({dup} exact duplicates); "
            f"marks are {'opaque' if opaque else 'translucent'}.",
            "Hidden points make dense regions look as sparse as thin ones, so readers misjudge where the data are.",
            "Make points smaller and translucent (fill-opacity ≈ 0.3–0.5), jitter discrete values, or switch "
            "to a hexbin/2D density.", "medium", fraction=round(frac, 3), duplicates=dup)]
    return []


def check_text(ch: Chart) -> list[dict] | str:
    sc = ch.sc
    out = []
    if not sc.texts:
        return "no text"
    small = [t for t in sc.texts if t.size * sc.scale < 9]
    if small:
        sz = min(t.size * sc.scale for t in small)
        out.append(_finding(
            "text-too-small", "medium", "clarity", f"{len(small)} text element(s) under 9px",
            f"smallest rendered size {sz:.1f}px (e.g. \"{small[0].s[:30]}\")"
            + ("" if sc.scale == 1 else f"; SVG is drawn at {sc.scale:.2f}× its viewBox") + ".",
            "Text under ~9px is unreadable on phones and for many readers; labels that can't be read may as well "
            "not be there.",
            "Set tick and label text to at least 11px (annotations 12px+) at the size the chart is published; "
            "Vega-Lite `config.axis.labelFontSize: 11`.", "high" if sc.scale == 1 else "medium",
            count=len(small), smallest=round(sz, 1)))
    ts = [t for t in sc.texts if abs(t.rotation) < 1 and len(t.s.strip()) >= 2][:1500]
    pairs = []
    for i in range(len(ts)):
        a = ts[i].bbox()
        for j in range(i + 1, len(ts)):
            b = ts[j].bbox()
            if ts[i].s == ts[j].s and abs(ts[i].x - ts[j].x) < 1.5 and abs(ts[i].y - ts[j].y) < 1.5:
                continue   # halo/outline copy
            ix = min(a[2], b[2]) - max(a[0], b[0])
            iy = min(a[3], b[3]) - max(a[1], b[1])
            if ix <= 0 or iy <= 0:
                continue
            area = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
            # estimated widths are approximate: demand a real bite (≥3px across, ≥12% of the smaller box)
            if area > 0 and ix >= 3 and iy >= 0.3 * min(a[3] - a[1], b[3] - b[1]) and ix * iy / area > 0.12:
                pairs.append((ts[i].s, ts[j].s))
    if pairs:
        ex = "; ".join(f"\"{a[:20]}\" × \"{b[:20]}\"" for a, b in pairs[:3])
        out.append(_finding(
            "overlapping-labels", "medium", "clarity", f"{len(pairs)} pair(s) of labels overlap",
            f"estimated text boxes collide: {ex}.",
            "Colliding labels can't be read and can be matched to the wrong mark.",
            "Nudge labels apart (resolve collisions vertically), drop every other tick label, or rotate long "
            "category labels into a horizontal bar chart.", "medium", pairs=len(pairs)))
    return out


def check_junk(ch: Chart) -> list[dict] | str:
    sc = ch.sc
    out = []
    db = ch.data_bbox
    if not db:
        return "no data marks"
    pw, ph = db[2] - db[0], db[3] - db[1]
    grid = [s for s in sc.shapes if s.kind == "line" and ((s.height <= 0.5 and s.width >= 0.5 * pw) or
                                                          (s.width <= 0.5 and s.height >= 0.5 * ph))]
    heavy = [s for s in grid if s.stroke and s.stroke.startswith("#") and
             (contrast(s.stroke, sc.surface) >= 3.0 or s.stroke_width >= 1.6)]
    if len(heavy) >= 3:
        out.append(_finding(
            "heavy-gridlines", "low", "junk", f"{len(heavy)} heavy gridlines",
            f"{len(heavy)} full-width lines with contrast ≥ 3:1 against the surface or ≥ 1.6px wide.",
            "Dark gridlines compete with the data for attention.",
            "Lighten gridlines to a pale gray (≈ 1.2:1 contrast with the background, 1px) or keep only the "
            "zero line.", "high", count=len(heavy)))
    area = sc.width * sc.height
    for s in sc.shapes:
        if s.kind == "rect" and "_background" not in s.classes and s.stroke and s.stroke.startswith("#") \
                and s.width * s.height >= 0.35 * area and (s.fill in ("none", None) or s.fill == sc.surface or
                                                           not _fill_is_data(s.fill, sc)):
            out.append(_finding(
                "plot-border", "low", "junk", "Box drawn around the plot",
                f"a {s.width:.0f}×{s.height:.0f} stroked rectangle frames the plot.",
                "A frame adds ink without data and visually cages the marks.",
                "Remove the border (`stroke=\"none\"`); let whitespace separate the chart.", "high"))
            break
    for s in sc.shapes:
        if s.kind == "rect" and s.fill and s.fill.startswith("#") and s.width * s.height >= 0.35 * area \
                and oklch(s.fill)[1] >= 0.04:
            out.append(_finding(
                "colored-background", "low", "junk", "Colored background behind the data",
                f"a {s.width:.0f}×{s.height:.0f} panel is filled {s.fill}.",
                "A tinted panel lowers contrast for every mark and label and competes with data colors.",
                "Use a neutral background (white or a near-white gray).", "high", fill=s.fill))
            break
    return out


def check_bubble_area(ch: Chart) -> list[dict] | str:
    pts = [p for p in ch.points if p.kind == "circle"]
    if len(pts) < 3:
        return "fewer than three circles"
    rs = [p.r for p in pts]
    if max(rs) / max(min(rs), 1e-9) < 1.5:
        return "circle sizes don't vary"
    nums = _numeric_texts(ch.sc)
    pairs = []
    for p in pts:
        v = Sc.last_number(p.tip) if p.tip else None
        if v is None:
            cx, cy = p.points[0]
            for t, val, _ in nums:
                tb = t.bbox()
                mx, my = (tb[0] + tb[2]) / 2, (tb[1] + tb[3]) / 2
                if abs(mx - cx) <= p.r and abs(my - cy) <= p.r:
                    v = val
                    break
        if v is not None and v > 0:
            pairs.append((p.r, v))
    if len(pairs) < 3 or len({v for _, v in pairs}) < 3:
        return "circle values not readable from labels or tooltips"

    def cv(xs):
        m = sum(xs) / len(xs)
        return statistics.pstdev(xs) / m if m else 1.0
    c_lin = cv([r / v for r, v in pairs])
    c_area = cv([r * r / v for r, v in pairs])
    if c_lin < 0.1 and c_area > 0.25:
        vs = [v for _, v in pairs]
        rs2 = [r for r, _ in pairs]
        i_lo, i_hi = vs.index(min(vs)), vs.index(max(vs))
        ratio_v = vs[i_hi] / vs[i_lo]
        ratio_a = (rs2[i_hi] / rs2[i_lo]) ** 2
        return [_finding(
            "radius-encodes-value", "high", "honesty", "Bubble radius, not area, is proportional to value",
            f"across {len(pairs)} labeled circles r/value is constant (CV {c_lin:.2f}) while r²/value is not "
            f"(CV {c_area:.2f}); the largest is {ratio_v:.1f}× the smallest in value but {ratio_a:.1f}× in area.",
            "Readers compare circles by area, so radius scaling squares every difference.",
            "Scale radius by the square root of the value: r = r_max × √(v / v_max) (d3 `scaleSqrt`, "
            "Vega-Lite `size` channel, which is already area).", "medium",
            cv_radius=round(c_lin, 3), cv_area=round(c_area, 3))]
    return []


def check_line_categories(ch: Chart) -> list[dict] | str:
    if ch.type != "line" or not ch.lines:
        return "no line chart"
    xs = sorted({round(p[0], 1) for s in ch.lines for p in s.points})
    db = ch.data_bbox or (0, 0, 0, 0)
    labs = []
    for t in ch.sc.texts:
        if t.y > db[3] and t.y - db[3] <= 0.3 * ch.sc.height and any(abs(t.x - x) <= 3 for x in xs):
            labs.append(t.s)
    if len(labs) < 3:
        return "no category labels under the line vertices"
    if any(_is_ordinal_label(s) for s in labs):
        return []
    return [_finding(
        "line-on-categories", "medium", "honesty", "A line connects unordered categories",
        f"line vertices sit over category labels {', '.join(labs[:5])}{'…' if len(labs) > 5 else ''}.",
        "A line implies continuity and order between neighbors; between nominal categories the slopes mean nothing.",
        "Use bars or dots for nominal categories; keep lines for time or ordered numeric x.", "medium", labels=labs)]


def check_time_window(ch: Chart) -> list[dict] | str:
    if ch.type != "line":
        return "not a time line chart"
    yrs = [ax for ax in ch.haxes if all(_is_year(t[2].s) for t in ax.ticks)]
    if not yrs:
        return "no year axis"
    ax = yrs[0]
    span = ax.hi - ax.lo
    return [_finding(
        "time-window", "info", "honesty", f"Time window shown: {int(ax.lo)}–{int(ax.hi)}",
        f"the x axis covers {int(span)} year(s). vizier can't see the data outside it.",
        "A chosen start or end year can manufacture a trend (cherry-picking); readers assume the window is natural.",
        "State why the window starts where it does, or extend it to the longest comparable series.",
        "low", start=ax.lo, end=ax.hi)]


CHECKS = [
    ("baseline", check_baseline),
    ("axis-scales", check_axis_scales),
    ("reversed-axes", check_reversed),
    ("dual-axes", check_dual_axes),
    ("titles-units-source", check_titles),
    ("series-labels", check_series_labels),
    ("too-many", check_too_many),
    ("pie", check_pie),
    ("3d-effects", check_3d),
    ("sorting-order", check_sorting),
    ("binning", check_binning),
    ("aspect-ratio", check_aspect),
    ("axis-range", check_axis_range),
    ("canvas", check_canvas),
    ("overplotting", check_overplotting),
    ("text", check_text),
    ("chart-junk", check_junk),
    ("bubble-area", check_bubble_area),
    ("line-on-categories", check_line_categories),
    ("time-window", check_time_window),
]


def critique_svg(markup: str) -> dict:
    """Run every honesty/clarity check on chart SVG/HTML source."""
    sc = Sc.read(markup)
    if sc is None:
        return {"chart": {"type": "unknown", "confidence": "none", "reasons": ["no parseable <svg> found"]},
                "findings": [], "severity_counts": {}, "checks_run": [],
                "checks_skipped": [{"check": "all", "why": "no parseable <svg> found"}]}
    ch = build(sc)
    findings: list[dict] = []
    run, skipped = [], []
    for name, fn in CHECKS:
        try:
            res = fn(ch)
        except Exception as e:  # a check must never take the report down
            skipped.append({"check": name, "why": f"error: {type(e).__name__}: {e}"})
            continue
        if isinstance(res, str):
            skipped.append({"check": name, "why": res})
        else:
            run.append(name)
            findings.extend(res)
    # one finding per id+title
    seen = set()
    uniq = []
    for f in findings:
        k = (f["id"], f["title"])
        if k not in seen:
            seen.add(k)
            uniq.append(f)
    uniq.sort(key=lambda f: (SEVERITY_ORDER.get(f["severity"], 9), CATEGORY_ORDER.get(f["category"], 9)))
    counts = {s: sum(1 for f in uniq if f["severity"] == s) for s in SEVERITY_ORDER}
    chart = {
        "type": ch.type, "confidence": ch.confidence, "reasons": ch.reasons,
        "marks": {"bars": len(ch.bars), "bar_orientation": ch.bar_orient or None, "lines": len(ch.lines),
                  "line_series": _line_series_count(ch) if ch.lines else 0, "areas": len(ch.areas),
                  "points": len(ch.points), "slices": len(ch.wedges), "cells": len(ch.cells)},
        "axes": [{"orient": a.orient, "side": a.side, "ticks": a.vs, "scale": a.scale_kind()[0]}
                 for a in ch.vaxes + ch.haxes],
        "size": [sc.width, sc.height],
    }
    return {"chart": chart, "findings": uniq, "severity_counts": counts,
            "checks_run": run, "checks_skipped": skipped}


_SEV_TAG = {"high": "HIGH", "medium": "MED ", "low": "LOW ", "info": "INFO"}


def format_critique(rep: dict, *, show_info: bool = True) -> str:
    ch = rep["chart"]
    lines = []
    marks = ch.get("marks") or {}
    bits = [f"{k.replace('_', ' ')} {v}" for k, v in marks.items() if v and k != "bar_orientation"]
    lines.append(f"read as: {ch['type']} chart (confidence {ch['confidence']})"
                 + (f" — {', '.join(bits)}" if bits else ""))
    for a in ch.get("axes") or []:
        t = a["ticks"]
        lines.append(f"  {a['side'] or a['orient']} axis: {_fmt(min(t))}–{_fmt(max(t))}, {len(t)} ticks, {a['scale']}")
    c = rep.get("severity_counts") or {}
    fs = [f for f in rep["findings"] if show_info or f["severity"] != "info"]
    lines.append("")
    lines.append("HONESTY & CLARITY — " + (", ".join(f"{c[s]} {s}" for s in SEVERITY_ORDER if c.get(s)) or "no findings"))
    for f in fs:
        lines.append(f"  [{_SEV_TAG.get(f['severity'], f['severity'])}] {f['id']}: {f['title']}  ({f['category']}, confidence {f['confidence']})")
        lines.append(f"         evidence: {f['evidence']}")
        lines.append(f"         why: {f['why']}")
        lines.append(f"         fix: {f['fix']}")
    if not fs:
        lines.append("  nothing flagged by the checks that could run.")
    sk = rep.get("checks_skipped") or []
    if sk:
        lines.append("  not checked: " + "; ".join(f"{s['check']} ({s['why']})" for s in sk))
    return "\n".join(lines)
