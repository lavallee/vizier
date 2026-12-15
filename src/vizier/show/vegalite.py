"""Emit Vega-Lite v5 specs for the options `vizier show` drew.

`vizier show TABLE --format vega-lite` hands each drawn chart to any
Vega-Lite renderer (Altair, Observable, the Vega editor, a notebook) as a
self-contained spec: the table's rows are inlined as ``data.values`` and
vizier's defaults travel with it —

- the title and subtitle `show` wrote, and axis titles with units;
- zero baselines on bars and areas; a line axis that leaves zero only when
  `show` did, with the note that says so;
- direct labels at the end of each line instead of a legend, where they fit;
- muted gridlines and axis chrome;
- the validated colors `show` chose (categorical palette or one-hue ramp);
- the source line and notes as caption text under the chart;
- missing and suppressed values as nulls: never drawn as zero, lines break.

This mirrors `datawrapper.py`: the same ranked `Option` and `Words`, mapped to
another tool's vocabulary, with a sentence for every form that has no
equivalent. Deterministic, no network; the output is checked against the
vendored Vega-Lite v5 JSON schema in the test suite, and round-trips clean
through `vizier review-spec`.
"""

from __future__ import annotations

import re
from typing import Any

from . import svg as S
from .profile import Profile, parse_number, parse_time, profile_table
from .table import Table, load_table

SCHEMA_URL = "https://vega.github.io/schema/vega-lite/v5.json"
BUNDLE_SCHEMA = "vizier/vega-lite/v1"

#: Forms (and variants) that have no Vega-Lite equivalent here, and why.
NO_EQUIVALENT: dict[str, str] = {
    "choropleth": "A choropleth needs the outlines as a TopoJSON/GeoJSON data source and a projection; "
                  "vizier's SVG draws it, the Vega-Lite hand-off does not yet.",
    "sentence": "A sentence is text for the page, not a chart.",
    "stat-tile": "A stat tile is one big number; put it in the page's text, not a Vega-Lite view.",
    "table": "A table is for lookup; render the rows as an HTML table, not a chart.",
}

#: Vega-Lite timeUnit for each vizier time granularity (UTC, so years never slip a day).
TIME_UNIT = {"year": "utcyear", "quarter": "utcyearquarter", "month": "utcyearmonth",
             "day": "utcyearmonthdate", "datetime": "utcyearmonthdatehoursminutes"}
TIME_FORMAT = {"year": "%Y", "quarter": "Q%q %Y", "month": "%b %Y", "day": "%b %-d, %Y",
               "datetime": "%b %-d, %Y %H:%M"}

_YQ = re.compile(r"^(\d{4})[- ]?[Qq]([1-4])$")
_MDY = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")


def config() -> dict[str, Any]:
    """vizier's house chrome, as a Vega-Lite config: muted grid, quiet axes, ink text."""
    return {
        "background": S.SURFACE,
        "font": S.FONT,
        "view": {"stroke": None},
        "title": {"anchor": "start", "fontSize": 17, "fontWeight": 600, "color": S.INK,
                  "subtitleFontSize": 13, "subtitleColor": S.INK2, "subtitlePadding": 6, "offset": 14},
        "axis": {"gridColor": S.GRID, "gridWidth": 1, "domainColor": S.AXIS, "tickColor": S.AXIS,
                 "labelColor": S.INK2, "labelFontSize": 11, "titleColor": S.INK2, "titleFontSize": 12,
                 "titleFontWeight": 400},
        "axisBand": {"grid": False, "ticks": False, "domain": False},
        "legend": {"labelColor": S.INK2, "titleColor": S.INK2, "orient": "top", "labelFontSize": 11},
        "header": {"labelColor": S.INK, "labelFontSize": 12, "labelAnchor": "start", "titleFontSize": 12},
        "text": {"color": S.INK2, "fontSize": 11},
    }


def field_ref(name: str) -> str:
    """A column name as a Vega-Lite field reference (dots and brackets escaped)."""
    return re.sub(r"([.\[\]\\])", r"\\\1", name)


def iso_time(raw: str | None) -> str | None:
    """A date-like cell as a string Vega-Lite parses as UTC ("2019", "2019-04", "2019-04-05")."""
    if raw is None:
        return None
    t = raw.strip()
    m = _YQ.match(t)
    if m:
        return f"{m.group(1)}-{(int(m.group(2)) - 1) * 3 + 1:02d}"
    m = _MDY.match(t)
    if m:
        return f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
    if t.isdigit() and len(t) == 4:
        return t
    m = re.match(r"^(\d{4})/(\d{1,2})$", t)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}"
    return t if parse_time(t) else None


def _num_out(v: float | None) -> float | int | None:
    if v is None:
        return None
    return int(v) if float(v).is_integer() else v


def rows(table: Table, profile: Profile, cols: list[str]) -> list[dict[str, Any]]:
    """Inline data values: numbers as numbers, dates as UTC-parseable strings,
    missing and suppressed values as null (never 0)."""
    out = []
    for r in table.rows:
        d: dict[str, Any] = {}
        for c in cols:
            p = profile.get(c)
            raw = r.get(c)
            if p is None:
                d[c] = raw
            elif p.role == "measure":
                d[c] = _num_out(parse_number(raw))
            elif p.role == "time":
                d[c] = iso_time(raw)
            else:
                d[c] = raw
        out.append(d)
    return out


def _title(profile: Profile, col: str | None, prefix: str = "") -> str:
    p = profile.get(col) if col else None
    if p is None:
        return prefix + (col or "")
    lab = p.label.replace("_", " ")
    lab = lab[:1].upper() + lab[1:]
    if prefix:
        lab = prefix + lab[:1].lower() + lab[1:]
    return f"{lab}{S.unit_suffix(p.unit)}"


def _time_enc(profile: Profile, col: str, *, typ: str = "temporal", title: str | None = None) -> dict[str, Any]:
    p = profile.get(col)
    gran = (p.granularity if p else None) or "year"
    enc: dict[str, Any] = {"field": field_ref(col), "type": typ, "timeUnit": TIME_UNIT.get(gran, "utcyear"),
                           "title": title if title is not None else _title(profile, col)}
    if typ == "temporal":
        enc["axis"] = {"format": TIME_FORMAT.get(gran, "%Y"), "grid": False}
    else:
        enc["axis"] = {}  # Vega-Lite labels a UTC timeUnit band itself (and in UTC)
    return enc


def _color(keys: list[str], colors: dict[str, str], field: str, *, legend: bool = False,
           title: str | None = None) -> dict[str, Any]:
    # Series `show` did not give a hue (the tail past the palette, or the rest of a
    # highlight) are drawn in vizier's gray, as in the SVG.
    dom = list(keys) if keys else list(colors)
    enc: dict[str, Any] = {"field": field_ref(field), "type": "nominal",
                           "scale": {"domain": dom, "range": [colors.get(k, S.OTHER) for k in dom]}}
    enc["legend"] = {"title": title} if legend else None
    return enc


def _keys(table: Table, col: str) -> list[str]:
    return list(dict.fromkeys(v for v in table.column(col) if v is not None))


def _line_zero(vals: list[float], zero: bool, applied: set[str]) -> bool:
    """The same rule `render_line` uses, so the hand-off matches the SVG."""
    if "axis-not-zero" in applied:
        return False
    if zero or not vals:
        return True
    lo, hi = min(vals), max(vals)
    return (lo >= 0 and lo <= 0.25 * hi) or lo < 0 < hi


def _caption(words: dict[str, Any], width: int) -> dict[str, Any] | None:
    lines = []
    src = (words or {}).get("source")
    if src:
        lines.extend(S.wrap(f"Source: {src}", 11, width * 0.9))
    for n in (words or {}).get("notes") or []:
        lines.extend(S.wrap(f"Note: {n}", 11, width * 0.9))
    if not lines:
        return None
    return {
        "name": "vizier-caption",
        "description": "Source and notes for the chart above.",
        "data": {"values": [{"i": i, "text": t} for i, t in enumerate(lines)]},
        "width": width,
        "height": 15 * len(lines),
        "mark": {"type": "text", "align": "left", "baseline": "top", "fontSize": 11, "color": S.MUTED, "x": 0},
        "encoding": {"y": {"field": "i", "type": "ordinal", "axis": None}, "text": {"field": "text"}},
    }


def _end_labels(xenc: dict[str, Any], yfield: str, series_field: str, color: dict[str, Any]) -> dict[str, Any]:
    """A text layer naming each series at its last point (a direct label, not a legend)."""
    x = {k: v for k, v in xenc.items() if k in ("field", "type", "timeUnit")}
    x["aggregate"] = "max"
    x.pop("timeUnit", None)
    return {
        "mark": {"type": "text", "align": "left", "dx": 5, "fontSize": 11, "fontWeight": 600},
        "encoding": {
            "x": x,
            "y": {"aggregate": {"argmax": xenc["field"]}, "field": yfield, "type": "quantitative"},
            "text": {"field": series_field, "type": "nominal"},
            "color": {**color, "legend": None},
        },
    }


def unit_body(table: Table, profile: Profile, entry: dict[str, Any], *, width: int = 680,
              zero: bool = False) -> tuple[dict[str, Any] | None, list[str], str]:
    """(view spec without data/title, the columns it reads, a sentence on the mapping).

    Returns (None, [], why) for a form with no Vega-Lite equivalent."""
    form, variant = entry.get("form"), entry.get("variant")
    r = entry.get("roles") or {}
    colors = dict(entry.get("colors") or {})
    applied = {n["check"] for n in entry.get("notes") or [] if n.get("applied")}
    accent = colors.get("_accent") or "#2a78d6"
    if form in NO_EQUIVALENT:
        return None, [], NO_EQUIVALENT[form]
    W = max(200, width - 140)
    H = 320

    def is_time(c):
        p = profile.get(c) if isinstance(c, str) else None
        return bool(p and p.role == "time")

    def qty(col, *, title=None, zero_=None, agg=None) -> dict[str, Any]:
        e: dict[str, Any] = {"field": field_ref(col), "type": "quantitative",
                             "title": title if title is not None else _title(profile, col)}
        if agg:
            e["aggregate"] = agg
        if zero_ is not None:
            e["scale"] = {"zero": zero_}
        return e

    def cat(col, *, sort: Any = None, title: Any = None) -> dict[str, Any]:
        e: dict[str, Any] = {"field": field_ref(col), "type": "nominal", "title": title}
        if sort is not None:
            e["sort"] = sort
        return e

    # ------------------------------------------------------------------ bars
    if form == "bar-chart":
        if variant == "measures":
            ms = r.get("measures") or []
            unit = profile.get(ms[0]).unit if ms and profile.get(ms[0]) else None
            return ({"_values": [{"measure": _title(profile, m).split(" (")[0],
                                  "value": _num_out(parse_number(table.rows[0].get(m)))} for m in ms],
                     "width": W, "height": max(60, 28 * len(ms)),
                     "layer": [{"mark": {"type": "bar", "color": accent}},
                               {"mark": {"type": "text", "align": "left", "dx": 4},
                                "encoding": {"text": {"field": "value", "type": "quantitative", "format": ",~r"}}}],
                     "encoding": {"y": cat("measure", sort={"field": "value", "op": "sum", "order": "descending"}),
                                  "x": {"field": "value", "type": "quantitative", "title": "Value" + S.unit_suffix(unit),
                                        "scale": {"zero": True}}}},
                    ms, "Bars for each measure, sorted, on a zero baseline.")
        x, y = r.get("x"), r.get("y")
        if variant == "count":
            return ({"width": W, "height": max(80, 22 * len(_keys(table, x))),
                     "layer": [{"mark": {"type": "bar", "color": accent}},
                               {"mark": {"type": "text", "align": "left", "dx": 4},
                                "encoding": {"text": {"aggregate": "count", "type": "quantitative"}}}],
                     "encoding": {"y": cat(x, sort={"op": "count", "order": "descending"}),
                                  "x": {"aggregate": "count", "type": "quantitative", "title": "Rows",
                                        "scale": {"zero": True}}}},
                    [x], "Bars counting rows per category, sorted, on a zero baseline.")
        series = r.get("series")
        if series or variant == "grouped":
            keys = _keys(table, series) if series else []
            color = _color(keys, colors, series, legend=True, title=None)
            if is_time(x):
                # Columns over time, one per series, side by side.
                body = {"width": W, "height": H, "mark": {"type": "bar"},
                        "encoding": {"x": _time_enc(profile, x, typ="ordinal", title=None),
                                     "xOffset": {"field": field_ref(series), "type": "nominal", "sort": keys},
                                     "y": qty(y, zero_=True), "color": color}}
                return body, [x, y, series], "Grouped columns: one per series in each period, on a zero baseline."
            body = {
                "width": W, "height": {"step": 14},
                "mark": {"type": "bar"},
                "encoding": {
                    "y": cat(x, sort={"op": "sum", "field": field_ref(y), "order": "descending"}),
                    "yOffset": {"field": field_ref(series), "type": "nominal", "sort": keys},
                    "x": qty(y, zero_=True),
                    "color": color,
                },
            }
            return body, [x, y, series], "Grouped bars: one bar per series inside each category, on a zero baseline."
        if is_time(x) or variant == "time":
            return ({"width": W, "height": H, "mark": {"type": "bar", "color": accent},
                     "encoding": {"x": _time_enc(profile, x, typ="ordinal", title=None),
                                  "y": qty(y, zero_=True)}},
                    [x, y], "Columns over time on a zero baseline.")
        if variant == "median":
            title = f"Median {_title(profile, y).lower()}, per {_title(profile, x).lower()}"
            return ({"width": W, "height": {"step": 22},
                     "layer": [{"mark": {"type": "bar", "color": accent}},
                               {"mark": {"type": "text", "align": "left", "dx": 4},
                                "encoding": {"text": {"aggregate": "median", "field": field_ref(y),
                                                      "type": "quantitative", "format": ",~r"}}}],
                     "encoding": {"y": cat(x, sort={"field": field_ref(y), "op": "median", "order": "descending"}),
                                  "x": qty(y, title=title, zero_=True, agg="median")}},
                    [x, y], "Bars of the median per group (the aggregate is stated in the spec and the axis title).")
        body = {
            "width": W, "height": {"step": 22},
            "layer": [{"mark": {"type": "bar", "color": accent}},
                      {"mark": {"type": "text", "align": "left", "dx": 4},
                       "encoding": {"text": {"field": field_ref(y), "type": "quantitative", "format": ",~r"}}}],
            "encoding": {"y": cat(x, sort={"field": field_ref(y), "op": "sum", "order": "descending"}),
                         "x": qty(y, zero_=True)},
        }
        if variant == "top":
            top = 15
            body["transform"] = [{"window": [{"op": "row_number", "as": "__rank"}],
                                  "sort": [{"field": field_ref(y), "order": "descending"}]},
                                 {"filter": f"datum.__rank <= {top}"}]
        return body, [x, y], "Sorted bars on a zero baseline, labelled at the end."

    if form == "stacked-bar":
        x, y, series = r.get("x"), r.get("y"), r.get("series")
        keys = _keys(table, series)
        return ({"width": W, "height": {"step": 24}, "mark": {"type": "bar"},
                 "encoding": {"y": cat(x, sort={"op": "sum", "field": field_ref(y), "order": "descending"}),
                              "x": {**qty(y, zero_=True), "stack": "zero"},
                              "color": _color(keys, colors, series, legend=True),
                              "order": {"field": "__order", "type": "quantitative"}},
                 "transform": [{"calculate": "indexof(" + _js_list(keys) + ", datum['" + _js_str(series) + "'])",
                                "as": "__order"}]},
                [x, y, series], "Stacked bars on a zero baseline; the first segment and the total share the baseline.")

    # ------------------------------------------------------------------ lines and areas
    if form in ("line-chart", "stacked-area"):
        x, y, series = r.get("x"), r.get("y"), r.get("series")
        cols = [x] + (y if isinstance(y, list) else [y]) + ([series] if series else [])
        transform: list[dict[str, Any]] = []
        if isinstance(y, list):
            transform.append({"fold": [field_ref(m) for m in y], "as": ["__measure", "__value"]})
            yfield, sfield = "__value", "__measure"
            keys = list(y)
            colors = {m: colors.get(profile.get(m).label if profile.get(m) else m, colors.get(m, accent)) for m in y}
            ytitle = _title(profile, y[0]).split(" (")[0] if len(y) == 1 else ("Value" + S.unit_suffix(profile.get(y[0]).unit if profile.get(y[0]) else None))
        else:
            yfield, sfield = y, series
            keys = _keys(table, series) if series else []
            ytitle = _title(profile, y)
        vals = [v for v in (parse_number(c) for m in (y if isinstance(y, list) else [y]) for c in table.column(m)) if v is not None]
        xenc = _time_enc(profile, x) if is_time(x) else qty(x, zero_=False)
        area = form == "stacked-area"
        yz = True if area else _line_zero(vals, zero, applied)
        yenc = {**qty(yfield, title=ytitle, zero_=yz)}
        if yfield.startswith("__"):
            yenc["field"] = yfield
        if area:
            yenc["stack"] = "zero"
        enc: dict[str, Any] = {"x": xenc, "y": yenc}
        mark: dict[str, Any] = {"type": "area" if area else "line", "invalid": "break-paths-filter-domains"}
        if not area:
            mark.update({"strokeWidth": 2.25, "point": False})
        if not sfield:
            mark["color"] = accent
            body: dict[str, Any] = {"width": W, "height": H, "mark": mark, "encoding": enc}
        else:
            color = _color(keys, colors, sfield, legend=area)
            if sfield.startswith("__"):
                color["field"] = sfield
            sref = field_ref(sfield) if not sfield.startswith("__") else sfield
            yref = field_ref(yfield) if not yfield.startswith("__") else yfield
            hl = [k for k in keys if colors.get(k) and colors[k] != S.OTHER]
            if not area and 0 < len(hl) < len(keys) and len(hl) <= 8:
                # A highlight: the rest in gray underneath, the named few in color, labelled.
                hcolor = _color(hl, colors, sfield)
                hcolor["field"] = sref
                only = {"filter": {"field": sref, "oneOf": hl}}
                lab = _end_labels(xenc, yref, sref, hcolor)
                lab["transform"] = [only]
                body = {"width": W, "height": H, "encoding": enc, "layer": [
                    {"transform": [{"filter": {"not": only["filter"]}}],
                     "mark": {**mark, "color": S.OTHER, "strokeWidth": 1.25},
                     "encoding": {"detail": {"field": sref, "type": "nominal"}}},
                    {"transform": [only], "mark": mark, "encoding": {"color": hcolor}},
                    lab]}
                if transform:
                    body["transform"] = transform
                return body, cols, "The highlighted series in color and labelled at their ends; the rest in gray."
            enc["color"] = color
            if area or len(keys) > 8:
                body = {"width": W, "height": H, "mark": mark, "encoding": enc}
            else:
                body = {"width": W, "height": H, "encoding": enc,
                        "layer": [{"mark": mark}, _end_labels(xenc, yref, sref, color)]}
        if transform:
            body["transform"] = transform
        return body, cols, ("Stacked area on a zero baseline." if area else
                            "Lines with the series named at their ends (no legend); gaps where values are missing.")

    if form == "slope-chart":
        x, y, series = r.get("x"), r.get("y"), r.get("series")
        y = y[0] if isinstance(y, list) else y
        cols = [x, y] + ([series] if series else [])
        T = [parse_time(v) for v in table.column(x)]
        times = sorted({t for t in T if t})
        vals_rows = []
        if times:
            for t, d in zip(T, rows(table, profile, cols)):
                if t in (times[0], times[-1]):
                    vals_rows.append({**d, "__end": "last" if t == times[-1] else "first"})
        keys = _keys(table, series) if series else []
        vals = [v for v in (parse_number(c) for c in table.column(y)) if v is not None]
        xenc = _time_enc(profile, x, typ="ordinal", title=None)
        xenc["axis"] = {**xenc["axis"], "labelAngle": 0, "orient": "top", "domain": False, "ticks": False}
        xenc["scale"] = {"padding": 0.1}
        color = _color(keys, colors, series) if series else None
        enc = {"x": xenc, "y": qty(y, zero_=zero or not vals or min(vals) <= 0)}
        if color:
            enc["color"] = color
        layers: list[dict[str, Any]] = [{"mark": {"type": "line", "strokeWidth": 2}},
                                        {"mark": {"type": "point", "filled": True, "size": 40}}]
        if series:
            layers.append({"mark": {"type": "text", "align": "left", "dx": 8, "fontSize": 11},
                           "transform": [{"filter": {"field": "__end", "equal": "last"}}],
                           "encoding": {"text": {"field": field_ref(series), "type": "nominal"}}})
        return ({"_values": vals_rows, "width": min(W, 360), "height": H, "encoding": enc, "layer": layers},
                cols, "A slope per series between the first and last period (only those two periods' rows are inlined).")

    # ------------------------------------------------------------------ points
    if form == "scatterplot":
        x, y, series, lab = r.get("x"), r.get("y"), r.get("series"), r.get("label")
        enc = {"x": qty(x, zero_=zero), "y": qty(y, zero_=zero)}
        mark = {"type": "point", "filled": True, "size": 48, "opacity": 0.8}
        if series:
            keys = _keys(table, series)
            enc["color"] = _color(keys, colors, series, legend=True)
        else:
            mark["color"] = accent
        tip = [{"field": field_ref(c), "type": "nominal" if not profile.get(c) or profile.get(c).role != "measure" else "quantitative",
                "title": _title(profile, c)} for c in (lab, x, y) if c]
        enc["tooltip"] = tip
        return ({"width": W, "height": H, "mark": mark, "encoding": enc},
                [c for c in (lab, x, y, series) if c], "A scatter of one row per dot; tooltips name the row.")

    if form == "dot-plot":
        x, y = r.get("x"), r.get("y")
        if isinstance(y, list):
            keys = [profile.get(m).label if profile.get(m) else m for m in y]
            col = {k: colors.get(k, accent) for k in keys}
            return ({"width": W, "height": {"step": 22},
                     "transform": [{"fold": [field_ref(m) for m in y], "as": ["__measure", "__value"]},
                                   {"calculate": "{" + ", ".join(f"'{_js_str(m)}': '{_js_str(k)}'" for m, k in zip(y, keys)) + "}[datum.__measure]",
                                    "as": "__label"}],
                     "layer": [{"mark": {"type": "rule", "color": S.AXIS},
                                "encoding": {"x": {"aggregate": "min", "field": "__value"},
                                             "x2": {"aggregate": "max", "field": "__value"}}},
                               {"mark": {"type": "point", "filled": True, "size": 64, "opacity": 1},
                                "encoding": {"color": {**_color(keys, col, "__label", legend=True), "field": "__label"}}}],
                     "encoding": {"y": cat(x, sort={"op": "max", "field": "__value", "order": "descending"}),
                                  "x": {"field": "__value", "type": "quantitative",
                                        "title": _title(profile, y[0]).split(" (")[0] + S.unit_suffix(profile.get(y[0]).unit if profile.get(y[0]) else None),
                                        "scale": {"zero": zero}}}},
                    [x] + list(y), "Paired dots per category on one axis, joined by a line showing the gap.")
        return ({"width": W, "height": {"step": 22}, "mark": {"type": "point", "filled": True, "size": 64, "color": accent},
                 "encoding": {"y": cat(x, sort={"field": field_ref(y), "op": "sum", "order": "descending"}),
                              "x": qty(y, zero_=zero)}},
                [x, y], "A dot per category on a shared axis, sorted.")

    if form == "strip-plot":
        x, y = r.get("x"), r.get("y")
        enc = {"x": qty(x, zero_=zero)}
        if y:
            enc["y"] = cat(y, sort={"op": "median", "field": field_ref(x), "order": "descending"})
        lab = r.get("label")
        if lab:
            enc["tooltip"] = [{"field": field_ref(lab), "type": "nominal"}, {"field": field_ref(x), "type": "quantitative"}]
        return ({"width": W, "height": {"step": 28} if y else 60,
                 "mark": {"type": "tick", "color": accent, "opacity": 0.7, "thickness": 2},
                 "encoding": enc}, [c for c in (x, y, lab) if c], "Every row as a tick on one axis.")

    if form == "histogram":
        x = r.get("x")
        X = [v for v in (parse_number(c) for c in table.column(x)) if v is not None]
        b: dict[str, Any] = {"maxbins": 12}
        if len(X) >= 2 and max(X) > min(X):
            edges = S.nice_ticks(min(X), max(X), 12)
            if len(edges) >= 2:
                b = {"extent": [edges[0], edges[-1]], "step": edges[1] - edges[0]}
        return ({"width": W, "height": 260, "mark": {"type": "bar", "color": accent, "binSpacing": 1},
                 "encoding": {"x": {"field": field_ref(x), "type": "quantitative", "bin": b, "title": _title(profile, x)},
                              "y": {"aggregate": "count", "type": "quantitative", "title": "Rows", "scale": {"zero": True}}}},
                [x], "A histogram: rows counted in equal bins, on a zero baseline.")

    if form == "heatmap":
        x, y, v = r.get("x"), r.get("y"), r.get("value")
        ramp = list(((entry.get("checks") or {}).get("ramp")) or [])
        V = [n for n in (parse_number(c) for c in table.column(v)) if n is not None]
        if not ramp:
            from ..analyze import generate as G
            ramp = list(G.suggest_ramp(5)["ramp"])
        color: dict[str, Any] = {"field": field_ref(v), "type": "quantitative", "title": _title(profile, v)}
        if V and max(V) > min(V):
            edges = S.nice_ticks(min(V), max(V), len(ramp))
            while len(edges) - 1 > len(ramp):
                edges = S.nice_ticks(min(V), max(V), len(edges) - 3)
            rr = ramp[: len(edges) - 1]
            color["scale"] = {"type": "threshold", "domain": [_num_out(e) for e in edges[1:-1]], "range": rr}
        else:
            color["scale"] = {"range": ramp[-2:]}
        xenc = _time_enc(profile, x, typ="ordinal", title=None) if is_time(x) else cat(x)
        enc = {"x": xenc, "y": cat(y, sort={"op": "mean", "field": field_ref(v), "order": "descending"}),
               "color": color,
               "tooltip": [{"field": field_ref(y), "type": "nominal"},
                           {"field": field_ref(x), "type": "ordinal", **({"timeUnit": xenc["timeUnit"]} if "timeUnit" in xenc else {})},
                           {"field": field_ref(v), "type": "quantitative", "title": _title(profile, v)}]}
        return ({"width": W, "height": {"step": 24}, "mark": {"type": "rect", "invalid": "filter"}, "encoding": enc},
                [x, y, v], "A heatmap on vizier's validated one-hue ramp, binned into classes.")

    # ------------------------------------------------------------------ small multiples
    if form == "small-multiples":
        facet = r.get("facet") or r.get("series")
        x, y = r.get("x"), r.get("y")
        if variant == "scatter":
            xs = x if isinstance(x, list) else [x]
            inner = {"width": 200, "height": 180, "mark": {"type": "point", "filled": True, "size": 30, "color": accent},
                     "encoding": {"x": {"field": "__value", "type": "quantitative", "title": None, "scale": {"zero": zero}},
                                  "y": qty(y, zero_=zero)}}
            return ({"transform": [{"fold": [field_ref(c) for c in xs], "as": ["__measure", "__value"]}],
                     "facet": {"field": "__measure", "type": "nominal", "title": None}, "columns": 3,
                     "spec": inner, "resolve": {"scale": {"x": "independent"}}},
                    [y] + xs + ([r["label"]] if r.get("label") else []),
                    "One scatter per measure against the same y; each panel's x is that measure's own scale.")
        n = len(_keys(table, facet)) if facet else 1
        cols = 3 if n > 4 else max(1, n)
        if variant == "bar":
            inner = {"width": 180, "height": {"step": 16}, "mark": {"type": "bar", "color": accent},
                     "encoding": {"y": cat(x, sort={"field": field_ref(y), "op": "sum", "order": "descending"}),
                                  "x": qty(y, zero_=True)}}
        else:
            vals = [v for v in (parse_number(c) for c in table.column(y)) if v is not None]
            yz = _line_zero(vals, zero, applied)
            xenc = _time_enc(profile, x, title=None) if is_time(x) else qty(x, zero_=False)
            if is_time(x):
                xenc["axis"] = {**xenc["axis"], "tickCount": 3}
            inner = {"width": 180, "height": 120,
                     "mark": {"type": "line", "color": accent, "strokeWidth": 2, "invalid": "break-paths-filter-domains"},
                     "encoding": {"x": xenc, "y": qty(y, zero_=yz)}}
        return ({"facet": {"field": field_ref(facet), "type": "nominal", "title": None,
                           "sort": {"op": "max", "field": field_ref(y), "order": "descending"}},
                 "columns": cols, "spec": inner},
                [x, y, facet], "One small panel per group on a shared scale.")

    return None, [], f"No Vega-Lite mapping for {form} yet."


def _js_str(s: str) -> str:
    return str(s).replace("\\", "\\\\").replace("'", "\\'")


def _js_list(xs: list[str]) -> str:
    return "[" + ", ".join(f"'{_js_str(x)}'" for x in xs) + "]"


def spec_for(table: Table, profile: Profile, entry: dict[str, Any], *, width: int = 680,
             zero: bool = False) -> tuple[dict[str, Any] | None, str]:
    """The full Vega-Lite spec for one `show` option entry, or (None, why)."""
    body, cols, why = unit_body(table, profile, entry, width=width, zero=zero)
    if body is None:
        return None, why
    words = entry.get("words") or {}
    values = body.pop("_values", None)
    if values is None:
        values = rows(table, profile, [c for c in dict.fromkeys(cols) if c and profile.get(c)])
    title: dict[str, Any] = {"text": words.get("title") or entry.get("title") or ""}
    if words.get("subtitle"):
        title["subtitle"] = S.wrap(words["subtitle"], 13, width - 40)
    chart = {"name": "vizier-chart", **body}
    caption = _caption(words, max(200, width - 60))
    spec: dict[str, Any] = {
        "$schema": SCHEMA_URL,
        "description": words.get("title") or entry.get("title") or "",
        "title": title,
        "data": {"values": values},
    }
    if caption:
        spec["vconcat"] = [chart, caption]
        spec["spacing"] = 18
    else:
        spec.update(chart)
    spec["config"] = config()
    spec["usermeta"] = {"vizier": {"form": entry.get("form"), "variant": entry.get("variant"),
                                   "rank": entry.get("rank"), "mapping": why,
                                   "notes": [n.get("detail") or n.get("fix") for n in entry.get("notes") or []]}}
    return spec, why


def from_show(result: dict[str, Any], table: Table | str, *, width: int = 680, zero: bool = False,
              datapackage: str | None = None) -> dict[str, Any]:
    """Vega-Lite specs for every drawn chart in a `vizier/show-spec/v1` result."""
    t = table if isinstance(table, Table) else load_table(table, datapackage=datapackage)
    profile = profile_table(t)
    specs, unmapped = [], []
    for e in result.get("options") or []:
        if not e.get("rendered"):
            continue
        spec, why = spec_for(t, profile, e, width=width, zero=zero)
        if spec is None:
            unmapped.append({"rank": e["rank"], "form": e["form"], "variant": e.get("variant"), "why": why})
            continue
        specs.append({"rank": e["rank"], "form": e["form"], "variant": e.get("variant"),
                      "title": (e.get("words") or {}).get("title") or e.get("title"), "mapping": why,
                      "vega_lite": spec})
    chosen = next((s["rank"] for s in specs), None)
    return {"schema": BUNDLE_SCHEMA, "vizier_version": result.get("vizier_version"),
            "source": result.get("source"), "claim": result.get("claim"),
            "chosen": chosen, "specs": specs, "not_mapped": unmapped}


__all__ = ["from_show", "spec_for", "config", "rows", "SCHEMA_URL", "BUNDLE_SCHEMA"]
