"""Read a chart SVG back into geometry: texts, rects, lines, paths and circles in
absolute canvas coordinates.

The honesty checks in `honesty` need to know where things *are*, not just what
colors they wear: which numbers line up into an axis, where the bars stand, how
steep the lines run. This module does that reading and nothing else. It is
deliberately small and forgiving: transforms (translate/scale/rotate/skew/matrix)
are composed, inline `style` and simple `<style>` class rules are honored, and
anything it cannot place (`<use>`, CSS it can't resolve, text on a path) is left
out rather than guessed at. Every check downstream treats what is missing as
"can't tell", never as evidence of a flaw.
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from .color import CHROMA_FLOOR, oklch
from .extract import _norm

Matrix = tuple[float, float, float, float, float, float]  # a b c d e f
IDENTITY: Matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

_NAMED = {
    "black": "#000000", "white": "#ffffff", "gray": "#808080", "grey": "#808080",
    "silver": "#c0c0c0", "lightgray": "#d3d3d3", "lightgrey": "#d3d3d3",
    "darkgray": "#a9a9a9", "darkgrey": "#a9a9a9", "dimgray": "#696969",
    "red": "#ff0000", "green": "#008000", "blue": "#0000ff", "yellow": "#ffff00",
    "orange": "#ffa500", "purple": "#800080", "steelblue": "#4682b4",
    "navy": "#000080", "teal": "#008080", "brown": "#a52a2a", "pink": "#ffc0cb",
    "gold": "#ffd700", "crimson": "#dc143c", "tomato": "#ff6347", "lime": "#00ff00",
    "magenta": "#ff00ff", "cyan": "#00ffff", "olive": "#808000", "maroon": "#800000",
    "whitesmoke": "#f5f5f5", "gainsboro": "#dcdcdc", "darkred": "#8b0000",
    "darkgreen": "#006400", "darkblue": "#00008b", "skyblue": "#87ceeb",
    "lightblue": "#add8e6", "salmon": "#fa8072", "coral": "#ff7f50",
    "seagreen": "#2e8b57", "indianred": "#cd5c5c", "slategray": "#708090",
}

_SKIP_TAGS = {"defs", "clipPath", "mask", "pattern", "marker", "symbol", "title", "desc",
              "metadata", "style", "script", "linearGradient", "radialGradient", "filter"}
_INHERITED = ("fill", "stroke", "stroke-width", "font-size", "text-anchor", "font-weight",
              "fill-opacity", "stroke-opacity", "stroke-dasharray", "font-family", "visibility")


# ----------------------------------------------------------------- primitives

@dataclass
class Text:
    x: float
    y: float
    s: str
    size: float              # effective px (canvas units, after transform scale)
    anchor: str = "start"
    weight: str = ""
    fill: str | None = None
    rotation: float = 0.0    # degrees
    classes: str = ""        # own + ancestor classes, space-joined

    @property
    def bold(self) -> bool:
        w = (self.weight or "").lower()
        return w in ("bold", "bolder") or (w.isdigit() and int(w) >= 600)

    def bbox(self) -> tuple[float, float, float, float]:
        """Estimated (x0, y0, x1, y1) of the rendered string, unrotated."""
        w = text_width(self.s, self.size)
        if self.anchor == "middle":
            x0 = self.x - w / 2
        elif self.anchor == "end":
            x0 = self.x - w
        else:
            x0 = self.x
        return (x0, self.y - 0.75 * self.size, x0 + w, self.y + 0.22 * self.size)


@dataclass
class Shape:
    kind: str                       # rect | circle | ellipse | line | path | polyline | polygon
    points: list[tuple[float, float]]   # vertices in canvas coordinates
    fill: str | None                # normalized hex, 'none', 'url', or None (unset → black for fills)
    stroke: str | None
    stroke_width: float = 1.0
    opacity: float = 1.0            # combined opacity × fill-opacity
    classes: str = ""
    tip: str = ""                   # text of a child <title> (tooltip)
    closed: bool = False
    arcs: list[dict] = field(default_factory=list)   # resolved arc segments (center, radii, angles)
    r: float = 0.0                  # circle radius (canvas units)
    rx: float = 0.0                 # ellipse radii
    ry: float = 0.0
    sheared: bool = False           # transform has a skew/shear component
    filtered: bool = False          # has a filter (shadow/blur)
    dashed: bool = False
    gradient: bool = False          # fill is a gradient paint server
    subpaths: int = 1

    @property
    def bbox(self) -> tuple[float, float, float, float]:
        xs = [p[0] for p in self.points] or [0.0]
        ys = [p[1] for p in self.points] or [0.0]
        if self.kind == "circle":
            cx, cy = self.points[0]
            return (cx - self.r, cy - self.r, cx + self.r, cy + self.r)
        if self.kind == "ellipse":
            cx, cy = self.points[0]
            return (cx - self.rx, cy - self.ry, cx + self.rx, cy + self.ry)
        return (min(xs), min(ys), max(xs), max(ys))

    @property
    def width(self) -> float:
        b = self.bbox
        return b[2] - b[0]

    @property
    def height(self) -> float:
        b = self.bbox
        return b[3] - b[1]

    @property
    def paint(self) -> str | None:
        """The color that carries identity: fill for filled shapes, stroke otherwise."""
        if self.fill and self.fill not in ("none", "url"):
            return self.fill
        if self.stroke and self.stroke not in ("none", "url"):
            return self.stroke
        return None


@dataclass
class Scene:
    width: float
    height: float
    texts: list[Text]
    shapes: list[Shape]
    surface: str | None
    form: str | None = None         # data-form / data-chart-type hint on the root, if any
    meta_title: str = ""            # <title> / aria-label (not visible)
    scale: float = 1.0              # rendered px per canvas unit (width attr / viewBox width)
    gradients: set[str] = field(default_factory=set)
    has_shadow_filter: bool = False

    def by_kind(self, *kinds: str) -> list[Shape]:
        return [s for s in self.shapes if s.kind in kinds]


def text_width(s: str, size: float) -> float:
    """Rough rendered width of `s` at `size` in a sans UI face (same heuristic
    `show` lays text out with, so the two agree on what fits)."""
    w = 0.0
    for ch in str(s):
        if ch in "il.,:;|!'’ ":
            w += 0.3
        elif ch in "mwMW@%":
            w += 0.85
        elif ch.isupper() or ch.isdigit():
            w += 0.62
        else:
            w += 0.53
    return w * size


# ----------------------------------------------------------------- helpers

def norm_color(v: str | None) -> str | None:
    if v is None:
        return None
    t = v.strip().lower()
    if not t:
        return None
    if t in ("none", "transparent"):
        return "none"
    if t.startswith("url("):
        return "url"
    if t == "currentcolor":
        return "#000000"
    if t in _NAMED:
        return _NAMED[t]
    h = _norm(t)
    return h


def is_chromatic(h: str | None) -> bool:
    return bool(h) and h.startswith("#") and oklch(h)[1] >= CHROMA_FLOOR


def lightness(h: str) -> float:
    return oklch(h)[0]


_NUM = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def _f(v, default: float = 0.0, ref: float | None = None) -> float:
    if v is None:
        return default
    s = str(v).strip()
    if s.endswith("%") and ref is not None:
        try:
            return float(s[:-1]) / 100.0 * ref
        except ValueError:
            return default
    m = _NUM.match(s)
    if not m:
        return default
    x = float(m.group(0))
    if s.endswith("pt"):
        x *= 4 / 3
    elif s.endswith("em"):
        x *= 16
    return x


def _em(v, size: float) -> float:
    """A dx/dy length; `em` is relative to the text's own font size (d3 writes dy="0.32em")."""
    if v is None:
        return 0.0
    s = str(v).strip()
    if s.endswith("em"):
        m = _NUM.match(s)
        return float(m.group(0)) * size if m else 0.0
    return _f(s, 0.0)


def _mul(m: Matrix, n: Matrix) -> Matrix:
    a, b, c, d, e, f = m
    a2, b2, c2, d2, e2, f2 = n
    return (a * a2 + c * b2, b * a2 + d * b2, a * c2 + c * d2, b * c2 + d * d2,
            a * e2 + c * f2 + e, b * e2 + d * f2 + f)


def _apply(m: Matrix, x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = m
    return (a * x + c * y + e, b * x + d * y + f)


_TF = re.compile(r"(matrix|translate|scale|rotate|skewX|skewY)\s*\(([^)]*)\)", re.IGNORECASE)


def parse_transform(s: str | None) -> Matrix:
    m = IDENTITY
    if not s:
        return m
    for name, args in _TF.findall(s):
        v = [float(x) for x in _NUM.findall(args)]
        name = name.lower()
        if name == "matrix" and len(v) == 6:
            t = tuple(v)
        elif name == "translate" and v:
            t = (1, 0, 0, 1, v[0], v[1] if len(v) > 1 else 0)
        elif name == "scale" and v:
            t = (v[0], 0, 0, v[1] if len(v) > 1 else v[0], 0, 0)
        elif name == "rotate" and v:
            a = math.radians(v[0])
            r = (math.cos(a), math.sin(a), -math.sin(a), math.cos(a), 0, 0)
            if len(v) == 3:
                t = _mul(_mul((1, 0, 0, 1, v[1], v[2]), r), (1, 0, 0, 1, -v[1], -v[2]))
            else:
                t = r
        elif name == "skewx" and v:
            t = (1, 0, math.tan(math.radians(v[0])), 1, 0, 0)
        elif name == "skewy" and v:
            t = (1, math.tan(math.radians(v[0])), 0, 1, 0, 0)
        else:
            continue
        m = _mul(m, t)  # type: ignore[arg-type]
    return m


def _scale_of(m: Matrix) -> float:
    a, b, c, d, _, _ = m
    return math.sqrt(abs(a * d - b * c)) or 1.0


def _sheared(m: Matrix) -> bool:
    a, b, c, d, _, _ = m
    # columns (a,b) and (c,d) not orthogonal → shear
    na, nc = math.hypot(a, b), math.hypot(c, d)
    if na == 0 or nc == 0:
        return False
    return abs(a * c + b * d) / (na * nc) > 0.05


def _rotation_of(m: Matrix) -> float:
    a, b, _, _, _, _ = m
    return math.degrees(math.atan2(b, a))


def _style(el: ET.Element) -> dict[str, str]:
    out: dict[str, str] = {}
    st = el.get("style")
    if st:
        for part in st.split(";"):
            if ":" in part:
                k, v = part.split(":", 1)
                out[k.strip().lower()] = v.strip()
    return out


_CSS_RULE = re.compile(r"([^{}]+)\{([^}]*)\}")


def _css_rules(root: ET.Element) -> list[tuple[str, dict[str, str]]]:
    """Simple `<style>` rules: `.cls`, `tag`, `tag.cls`, comma-separated. Anything
    fancier is ignored (we only claim what we can resolve)."""
    rules: list[tuple[str, dict[str, str]]] = []
    for el in root.iter():
        if _local(el.tag) != "style" or not el.text:
            continue
        css = re.sub(r"/\*.*?\*/", "", el.text, flags=re.S)
        for sel, body in _CSS_RULE.findall(css):
            decl: dict[str, str] = {}
            for part in body.split(";"):
                if ":" in part:
                    k, v = part.split(":", 1)
                    decl[k.strip().lower()] = v.strip().replace("!important", "").strip()
            for s in sel.split(","):
                s = s.strip()
                if re.fullmatch(r"[a-zA-Z]*(\.[\w-]+)?", s) and s:
                    rules.append((s, decl))
    return rules


def _match(sel: str, tag: str, classes: set[str]) -> bool:
    t, _, c = sel.partition(".")
    if t and t != tag:
        return False
    if c and c not in classes:
        return False
    return True


def _local(tag) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


# ----------------------------------------------------------------- paths

_PATH_TOK = re.compile(r"[MmLlHhVvCcSsQqTtAaZz]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def _arc_center(x1, y1, rx, ry, phi, fa, fs, x2, y2):
    """SVG arc endpoint → center parameterization (SVG 1.1 F.6.5). Returns
    (cx, cy, rx, ry, theta1_deg, dtheta_deg) or None."""
    if rx == 0 or ry == 0 or (x1 == x2 and y1 == y2):
        return None
    rx, ry = abs(rx), abs(ry)
    p = math.radians(phi)
    cp, sp = math.cos(p), math.sin(p)
    dx, dy = (x1 - x2) / 2, (y1 - y2) / 2
    x1p = cp * dx + sp * dy
    y1p = -sp * dx + cp * dy
    lam = (x1p ** 2) / (rx ** 2) + (y1p ** 2) / (ry ** 2)
    if lam > 1:
        s = math.sqrt(lam)
        rx, ry = rx * s, ry * s
    num = rx * rx * ry * ry - rx * rx * y1p * y1p - ry * ry * x1p * x1p
    den = rx * rx * y1p * y1p + ry * ry * x1p * x1p
    co = math.sqrt(max(0.0, num / den)) if den else 0.0
    if fa == fs:
        co = -co
    cxp = co * rx * y1p / ry
    cyp = -co * ry * x1p / rx
    cx = cp * cxp - sp * cyp + (x1 + x2) / 2
    cy = sp * cxp + cp * cyp + (y1 + y2) / 2

    def ang(ux, uy, vx, vy):
        d = math.hypot(ux, uy) * math.hypot(vx, vy)
        if d == 0:
            return 0.0
        c = max(-1.0, min(1.0, (ux * vx + uy * vy) / d))
        a = math.degrees(math.acos(c))
        return -a if ux * vy - uy * vx < 0 else a

    t1 = ang(1, 0, (x1p - cxp) / rx, (y1p - cyp) / ry)
    dt = ang((x1p - cxp) / rx, (y1p - cyp) / ry, (-x1p - cxp) / rx, (-y1p - cyp) / ry)
    if not fs and dt > 0:
        dt -= 360
    elif fs and dt < 0:
        dt += 360
    return cx, cy, rx, ry, t1, dt


def parse_path(d: str) -> tuple[list[tuple[float, float]], list[dict], bool, int]:
    """Vertices (segment endpoints; curve control points dropped), arcs, whether
    any subpath closes, and the subpath count."""
    toks = _PATH_TOK.findall(d or "")
    pts: list[tuple[float, float]] = []
    arcs: list[dict] = []
    closed = False
    subpaths = 0
    i = 0
    cmd = ""
    cx = cy = sx = sy = 0.0

    def nums(k):
        nonlocal i
        out = []
        for _ in range(k):
            if i >= len(toks) or toks[i].isalpha():
                return None
            out.append(float(toks[i]))
            i += 1
        return out

    while i < len(toks):
        if toks[i].isalpha():
            cmd = toks[i]
            i += 1
            if cmd in "Zz":
                closed = True
                cx, cy = sx, sy
                pts.append((cx, cy))
                continue
        elif not cmd:
            i += 1
            continue
        rel = cmd.islower()
        c = cmd.upper()
        if c == "M":
            v = nums(2)
            if v is None:
                break
            cx, cy = (cx + v[0], cy + v[1]) if rel else (v[0], v[1])
            sx, sy = cx, cy
            subpaths += 1
            pts.append((cx, cy))
            cmd = "l" if rel else "L"
        elif c == "L" or c == "T":
            v = nums(2)
            if v is None:
                break
            cx, cy = (cx + v[0], cy + v[1]) if rel else (v[0], v[1])
            pts.append((cx, cy))
        elif c == "H":
            v = nums(1)
            if v is None:
                break
            cx = cx + v[0] if rel else v[0]
            pts.append((cx, cy))
        elif c == "V":
            v = nums(1)
            if v is None:
                break
            cy = cy + v[0] if rel else v[0]
            pts.append((cx, cy))
        elif c in ("C", "S", "Q"):
            k = {"C": 6, "S": 4, "Q": 4}[c]
            v = nums(k)
            if v is None:
                break
            ex, ey = v[-2], v[-1]
            cx, cy = (cx + ex, cy + ey) if rel else (ex, ey)
            pts.append((cx, cy))
        elif c == "A":
            v = nums(7)
            if v is None:
                break
            ex, ey = (cx + v[5], cy + v[6]) if rel else (v[5], v[6])
            arcs.append({"from": (cx, cy), "rx": v[0], "ry": v[1], "phi": v[2],
                         "large": int(v[3]), "sweep": int(v[4]), "to": (ex, ey)})
            cx, cy = ex, ey
            pts.append((cx, cy))
        else:
            i += 1
    return pts, arcs, closed, max(1, subpaths)


def _is_axis_rect(pts: list[tuple[float, float]]) -> bool:
    """A closed path that is an axis-aligned rectangle (how Vega draws bars)."""
    uniq: list[tuple[float, float]] = []
    for p in pts:
        if not uniq or abs(p[0] - uniq[-1][0]) > 0.01 or abs(p[1] - uniq[-1][1]) > 0.01:
            uniq.append(p)
    if len(uniq) > 1 and abs(uniq[0][0] - uniq[-1][0]) <= 0.01 and abs(uniq[0][1] - uniq[-1][1]) <= 0.01:
        uniq.pop()
    if len(uniq) != 4:
        return False
    xs = {round(p[0], 1) for p in uniq}
    ys = {round(p[1], 1) for p in uniq}
    return len(xs) == 2 and len(ys) == 2


# ----------------------------------------------------------------- the reader

def _svg_root(markup: str) -> ET.Element | None:
    s = markup
    i = s.find("<svg")
    if i < 0:
        return None
    j = s.rfind("</svg>")
    s = s[i: j + 6] if j > i else s[i:]
    # tolerate HTML entities ElementTree doesn't know
    s = re.sub(r"&(?!(amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)\w+;", " ", s)
    if "xmlns=" not in s[:400]:
        s = s.replace("<svg", '<svg xmlns="http://www.w3.org/2000/svg"', 1)
    try:
        return ET.fromstring(s)
    except ET.ParseError:
        return None


def read(markup: str) -> Scene | None:
    """Parse SVG (or HTML containing one SVG) into a Scene. None if no SVG parses."""
    root = _svg_root(markup)
    if root is None:
        return None
    vb = [float(x) for x in _NUM.findall(root.get("viewBox") or "")]
    if len(vb) == 4 and vb[2] > 0 and vb[3] > 0:
        W, H = vb[2], vb[3]
        base: Matrix = (1, 0, 0, 1, -vb[0], -vb[1])
    else:
        W, H = _f(root.get("width"), 640.0), _f(root.get("height"), 400.0)
        base = IDENTITY
    wattr = root.get("width")
    scale = 1.0
    if wattr and not wattr.strip().endswith("%") and len(vb) == 4 and vb[2] > 0:
        scale = _f(wattr, W) / W
    rules = _css_rules(root)
    gradients = {el.get("id") for el in root.iter()
                 if _local(el.tag) in ("linearGradient", "radialGradient") and el.get("id")}
    filters = {el.get("id"): el for el in root.iter() if _local(el.tag) == "filter" and el.get("id")}
    shadow = any(any(_local(c.tag) in ("feDropShadow", "feOffset", "feGaussianBlur") for c in f.iter())
                 for f in filters.values())

    meta_title = root.get("aria-label") or ""
    for ch in root:
        if _local(ch.tag) == "title" and (ch.text or "").strip():
            meta_title = ch.text.strip()
            break

    texts: list[Text] = []
    shapes: list[Shape] = []
    form = root.get("data-form") or root.get("data-chart-type") or None
    inherited0 = {"font-size": "16", "fill": "#000000", "text-anchor": "start"}

    def props(el: ET.Element, parent: dict[str, str], classes: str) -> dict[str, str]:
        tag = _local(el.tag)
        own: dict[str, str] = {}
        cls = set((el.get("class") or "").split())
        for sel, decl in rules:
            if _match(sel, tag, cls):
                own.update(decl)
        for k in _INHERITED + ("opacity", "display", "filter", "transform"):
            if el.get(k) is not None:
                own[k] = el.get(k)  # type: ignore[assignment]
        own.update(_style(el))
        out = {k: v for k, v in parent.items() if k in _INHERITED}
        for k in _INHERITED:
            if k in own:
                out[k] = own[k]
        out["opacity"] = str(_f(parent.get("_op"), 1.0) * _f(own.get("opacity"), 1.0))
        out["_op"] = out["opacity"]
        if own.get("display", "").strip() == "none":
            out["_hidden"] = "1"
        if own.get("filter") and own["filter"] != "none":
            out["_filter"] = "1"
        elif parent.get("_filter"):
            out["_filter"] = "1"
        if parent.get("_hidden"):
            out["_hidden"] = "1"
        return out

    def tip_of(el: ET.Element) -> str:
        for ch in el:
            if _local(ch.tag) == "title":
                return "".join(ch.itertext()).strip()
        return ""

    def visible_text(el: ET.Element) -> str:
        parts = [el.text or ""]
        for ch in el:
            if _local(ch.tag) not in ("title", "desc"):
                parts.append(visible_text(ch))
            parts.append(ch.tail or "")
        return "".join(parts)

    def walk(el: ET.Element, m: Matrix, parent: dict[str, str], classes: str):
        tag = _local(el.tag)
        if tag in _SKIP_TAGS:
            return
        p = props(el, parent, classes)
        if p.get("_hidden") or (p.get("visibility") or "").strip() == "hidden":
            return
        mm = _mul(m, parse_transform(el.get("transform"))) if el.get("transform") else m
        cls = (classes + " " + (el.get("class") or "")).strip()
        sw = _f(p.get("stroke-width"), 1.0) * _scale_of(mm)
        op = _f(p.get("opacity"), 1.0)
        fill_raw = p.get("fill")
        fill = norm_color(fill_raw)
        stroke = norm_color(p.get("stroke"))
        grad = bool(fill_raw and fill_raw.strip().startswith("url(") and
                    fill_raw.strip()[5:-1].strip() in gradients)
        common = dict(fill=fill, stroke=stroke, stroke_width=sw,
                      opacity=op * _f(p.get("fill-opacity"), 1.0), classes=cls,
                      sheared=_sheared(mm), filtered=bool(p.get("_filter")),
                      dashed=bool((p.get("stroke-dasharray") or "none").strip() not in ("none", "0", "")),
                      gradient=grad)

        if tag == "text":
            fs = _f(p.get("font-size"), 16.0) * _scale_of(mm)
            # multi-line tspans with their own position become separate texts
            positioned = [t for t in el if _local(t.tag) == "tspan" and (t.get("y") or t.get("dy"))]
            x0, y0 = _f(el.get("x")), _f(el.get("y"))
            if positioned:
                yy = y0
                head = (el.text or "").strip()
                if head:
                    ax, ay = _apply(mm, x0, y0)
                    texts.append(Text(ax, ay, head, fs, p.get("text-anchor", "start"), p.get("font-weight", ""),
                                      fill, _rotation_of(mm), cls))
                for t in positioned:
                    xx = _f(t.get("x"), x0)
                    yy = _f(t.get("y"), yy) if t.get("y") else yy + _em(t.get("dy"), fs / _scale_of(mm))
                    s = visible_text(t).strip()
                    if s:
                        tp = props(t, p, cls)
                        ax, ay = _apply(mm, xx, yy)
                        texts.append(Text(ax, ay, s, _f(tp.get("font-size"), fs / _scale_of(mm)) * _scale_of(mm),
                                          tp.get("text-anchor", "start"), tp.get("font-weight", ""),
                                          norm_color(tp.get("fill")), _rotation_of(mm), cls))
                return
            s = " ".join(visible_text(el).split())
            if s:
                ax, ay = _apply(mm, x0 + _em(el.get("dx"), fs / _scale_of(mm)),
                                y0 + _em(el.get("dy"), fs / _scale_of(mm)))
                texts.append(Text(ax, ay, s, fs, p.get("text-anchor", "start"), p.get("font-weight", ""),
                                  fill, _rotation_of(mm), cls))
            return

        tip = tip_of(el)
        if tag == "rect":
            x, y = _f(el.get("x")), _f(el.get("y"))
            w, h = _f(el.get("width"), 0, W), _f(el.get("height"), 0, H)
            if w > 0 and h > 0:
                corners = [_apply(mm, x, y), _apply(mm, x + w, y), _apply(mm, x + w, y + h), _apply(mm, x, y + h)]
                shapes.append(Shape("rect", corners, fill if fill is not None else "#000000", stroke,
                                    tip=tip, closed=True, **{k: v for k, v in common.items() if k not in ("fill", "stroke")}))
        elif tag in ("circle", "ellipse"):
            cxv, cyv = _f(el.get("cx")), _f(el.get("cy"))
            sc = _scale_of(mm)
            if tag == "circle":
                r = _f(el.get("r")) * sc
                rx = ry = r
            else:
                a, b, c, d, _, _ = mm
                rx = _f(el.get("rx")) * math.hypot(a, b)
                ry = _f(el.get("ry")) * math.hypot(c, d)
                r = (rx + ry) / 2
            if r > 0:
                k = "circle" if abs(rx - ry) <= 0.05 * max(rx, ry) else "ellipse"
                shapes.append(Shape(k, [_apply(mm, cxv, cyv)], fill if fill is not None else "#000000", stroke,
                                    tip=tip, closed=True, r=r, rx=rx, ry=ry,
                                    **{k2: v for k2, v in common.items() if k2 not in ("fill", "stroke")}))
        elif tag == "line":
            a = _apply(mm, _f(el.get("x1")), _f(el.get("y1")))
            b = _apply(mm, _f(el.get("x2")), _f(el.get("y2")))
            shapes.append(Shape("line", [a, b], "none", stroke, tip=tip,
                                **{k: v for k, v in common.items() if k not in ("fill", "stroke")}))
        elif tag in ("polyline", "polygon"):
            vals = [float(v) for v in _NUM.findall(el.get("points") or "")]
            pts = [_apply(mm, vals[i], vals[i + 1]) for i in range(0, len(vals) - 1, 2)]
            if pts:
                shapes.append(Shape(tag, pts, fill if fill is not None else "#000000", stroke, tip=tip,
                                    closed=(tag == "polygon"),
                                    **{k: v for k, v in common.items() if k not in ("fill", "stroke")}))
        elif tag == "path":
            pts, arcs, closed, sub = parse_path(el.get("d") or "")
            if pts:
                apts = [_apply(mm, *q) for q in pts]
                sc = _scale_of(mm)
                rarcs = []
                for a in arcs:
                    f0 = _apply(mm, *a["from"])
                    t0 = _apply(mm, *a["to"])
                    res = _arc_center(f0[0], f0[1], a["rx"] * sc, a["ry"] * sc, a["phi"],
                                      a["large"], a["sweep"] if mm[0] * mm[3] - mm[1] * mm[2] > 0 else 1 - a["sweep"],
                                      t0[0], t0[1])
                    if res:
                        cxx, cyy, rx, ry, t1, dt = res
                        rarcs.append({"cx": cxx, "cy": cyy, "rx": rx, "ry": ry, "start": t1, "sweep": dt,
                                      "from": f0, "to": t0})
                kind = "rect" if (closed and not rarcs and sub == 1 and _is_axis_rect(apts)) else "path"
                shapes.append(Shape(kind, apts, fill if fill is not None else "#000000", stroke, tip=tip,
                                    closed=closed, arcs=rarcs, subpaths=sub,
                                    **{k: v for k, v in common.items() if k not in ("fill", "stroke")}))
        for ch in el:
            walk(ch, mm, p, cls)

    walk(root, base, inherited0, "")

    # the surface: the first shape covering ~the whole canvas
    surface = None
    for s in shapes:
        if s.kind == "rect" and s.width >= 0.9 * W and s.height >= 0.9 * H and s.fill and s.fill.startswith("#"):
            surface = s.fill
            s.classes += " _background"
            break
    return Scene(width=W, height=H, texts=texts, shapes=shapes, surface=surface or "#ffffff",
                 form=form, meta_title=meta_title, scale=scale, gradients=gradients,  # type: ignore[arg-type]
                 has_shadow_filter=shadow)


# ----------------------------------------------------------------- numbers in text

_NUMTXT = re.compile(
    r"^\s*\(?\s*([-+−–]?)\s*([$€£¥]?)\s*([-−]?)\s*(\d{1,3}(?:[,   ]\d{3})+(?:\.\d+)?|\d*\.?\d+)\s*"
    r"(%|k|K|M|m|B|bn|T|x|×|pp|pts?)?\s*\)?\s*$"
)


def parse_number(s: str) -> tuple[float, str] | None:
    """A tick-label-shaped number: '1,250', '$1.5k', '−20%', '2.5M'. Returns
    (value, unit_hint) or None for anything that isn't purely a number."""
    m = _NUMTXT.match(s.replace("−", "-"))
    if not m:
        return None
    sign1, cur, sign2, body, suf = m.groups()
    try:
        v = float(re.sub(r"[,   ]", "", body))
    except ValueError:
        return None
    if (sign1 and sign1 in "-−–") or (sign2 and sign2 in "-−"):
        v = -v
    if s.strip().startswith("(") and s.strip().endswith(")"):
        v = -abs(v)
    mult = {"k": 1e3, "K": 1e3, "M": 1e6, "m": 1e6, "B": 1e9, "bn": 1e9, "T": 1e12}.get(suf or "", 1)
    unit = cur or ("%" if suf == "%" else (suf if suf in ("x", "×", "pp", "pt", "pts") else ""))
    return v * mult, unit


def last_number(s: str) -> float | None:
    """The last number-looking token in free text (for tooltips like 'Downtown · 2019: 1,850')."""
    toks = re.findall(r"[-−]?[$€£]?\d[\d,]*\.?\d*\s*[%kKMB]?", s or "")
    for t in reversed(toks):
        r = parse_number(t.strip())
        if r is not None:
            return r[0]
    return None
