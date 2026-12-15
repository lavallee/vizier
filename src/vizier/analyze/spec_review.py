"""Review a Vega-Lite spec someone else (usually a model) made — at spec level.

Coding agents now write charts as code by the thousand, with no graphics desk
between the draft and the reader. Models are better at *applying* a stated fix
than at *noticing* a chart problem, so this module does the noticing,
deterministically, and states each fix as an RFC 6902 JSON Patch against the
spec it was given:

    from vizier.analyze.spec_review import review_spec
    rep = review_spec(spec, rows=None, claim="Rents rose fastest downtown")
    rep["findings"]     # id, severity, evidence, why, fix, patch
    rep["fixed_spec"]   # every patch applied in turn, re-reviewed after each

Checks read the spec and, where they need it, the data (inline ``values``, a
local ``url``, or rows passed in). Nothing is fetched: a remote ``url`` is
reported and the data-dependent checks are skipped. When the form itself is
wrong for the data, the review also returns the forms vizier's ranker would
draw instead, built from the same rows (`vizier.show.rank`).

Schema of the result: ``vizier/spec-review/v1``.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import __version__
from ..jsonpatch import JsonPatchError, apply_patch, pointer

SCHEMA = "vizier/spec-review/v1"

SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}

#: Findings that mean the form itself is wrong — they bring back vizier's alternatives.
FORM_FINDINGS = {"line-over-nominal", "pie-too-many-slices", "pie-not-part-of-whole",
                 "stacked-bar-comparison", "dual-axis", "too-many-series"}

CATEGORICAL_SCHEMES = {
    "accent", "category10", "category20", "category20b", "category20c", "dark2", "paired",
    "pastel1", "pastel2", "set1", "set2", "set3", "tableau10", "tableau20", "observable10",
}
RAINBOW_SCHEMES = {"rainbow", "sinebow", "turbo", "spectral", "jet", "hsv"}

#: The palette ceiling: past this many hues, colors stop being tell-apart-able.
MAX_SERIES = 8

UNIT_MARK = re.compile(r"(\$|%|€|£|¥|\bpercent|\bdollars?\b|\busd\b|\(|\bper\b|\bin\s+\w+)", re.I)
_COUNTY = re.compile(r"(^|_)(n|num|count|total|sum|amount|units|number|qty|quantity|population|pop)(_|$)", re.I)
_RATE = re.compile(r"(rate|pct|percent|share|ratio|per_|_per|avg|average|mean|median|index|score)", re.I)

TIME_UNIT_FOR = {"year": "utcyear", "quarter": "utcyearquarter", "month": "utcyearmonth",
                 "day": "utcyearmonthdate", "datetime": "utcyearmonthdatehoursminutes"}


# --------------------------------------------------------------------------- views

@dataclass
class View:
    """One unit view (a node with a `mark`), with what it inherits."""

    path: str
    node: dict[str, Any]
    mark: str
    encoding: dict[str, Any]
    enc_path: dict[str, str]
    transforms: list[dict[str, Any]]
    data: dict[str, Any] | None
    data_path: str | None
    layer_parent: str | None = None
    facet_fields: list[str] = field(default_factory=list)
    in_facet: bool = False

    def chan(self, c: str) -> dict[str, Any] | None:
        d = self.encoding.get(c)
        return d if isinstance(d, dict) else None

    def fld(self, c: str) -> str | None:
        d = self.chan(c)
        f = d.get("field") if d else None
        return unescape(f) if isinstance(f, str) else None

    @property
    def is_annotation(self) -> bool:
        name = str(self.node.get("name") or "")
        if name.startswith("vizier-caption"):
            return True
        return self.mark == "text" or (self.mark == "rule" and not (self.fld("x") or self.fld("y")))


def unescape(f: str) -> str:
    return re.sub(r"\\(.)", r"\1", f)


def _mark_type(node: dict[str, Any]) -> str:
    m = node.get("mark")
    if isinstance(m, dict):
        return str(m.get("type") or "")
    return str(m or "")


def _facet_fields(node: dict[str, Any]) -> list[str]:
    f = node.get("facet")
    out = []
    if isinstance(f, dict):
        if isinstance(f.get("field"), str):
            out.append(unescape(f["field"]))
        for k in ("row", "column"):
            if isinstance(f.get(k), dict) and isinstance(f[k].get("field"), str):
                out.append(unescape(f[k]["field"]))
    return out


def walk(spec: dict[str, Any]) -> list[View]:
    """Every unit view in a (possibly layered / faceted / concatenated) spec."""
    out: list[View] = []

    def go(node, path, data, data_path, enc, enc_path, transforms, layer_parent, facets, in_facet):
        if not isinstance(node, dict):
            return
        if "data" in node and isinstance(node["data"], dict):
            data, data_path = node["data"], path + "/data"
        tr = transforms + [t for t in node.get("transform") or [] if isinstance(t, dict)]
        my_enc = dict(enc)
        my_path = dict(enc_path)
        for c, d in (node.get("encoding") or {}).items():
            my_enc[c] = d
            my_path[c] = path + pointer("encoding", c)
        for c in ("facet", "row", "column"):
            d = my_enc.get(c)
            if isinstance(d, dict) and isinstance(d.get("field"), str):
                facets = facets + [unescape(d["field"])]
        if "layer" in node:
            for i, ch in enumerate(node["layer"]):
                go(ch, path + pointer("layer", i), data, data_path, my_enc, my_path, tr, path, facets, in_facet)
            return
        if "spec" in node and ("facet" in node or "repeat" in node):
            go(node["spec"], path + "/spec", data, data_path, {}, {}, tr, None,
               facets + _facet_fields(node), True)
            return
        for k in ("vconcat", "hconcat", "concat"):
            if isinstance(node.get(k), list):
                for i, ch in enumerate(node[k]):
                    go(ch, path + pointer(k, i), data, data_path, {}, {}, tr, None, facets, in_facet)
                return
        if "mark" in node:
            out.append(View(path=path, node=node, mark=_mark_type(node), encoding=my_enc, enc_path=my_path,
                            transforms=tr, data=data, data_path=data_path, layer_parent=layer_parent,
                            facet_fields=facets, in_facet=in_facet))

    go(spec, "", None, None, {}, {}, [], None, [], False)
    return out


# --------------------------------------------------------------------------- data

@dataclass
class DataCtx:
    override: list[dict[str, Any]] | None = None
    base_dir: Path | None = None
    datasets: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    source: str = "none"


def _load_rows(path: Path) -> list[dict[str, Any]]:
    from ..show.table import load_table
    t = load_table(path)
    return [dict(r) for r in t.rows]


def raw_rows(view: View, ctx: DataCtx, root: dict[str, Any]) -> list[dict[str, Any]] | None:
    d = view.data
    is_root_data = view.data_path in (None, "/data")
    if ctx.override is not None and (is_root_data or (d or {}).get("url") or (d or {}).get("name")):
        return ctx.override
    if d is None:
        return None
    if isinstance(d.get("values"), list):
        vals = d["values"]
        return [v if isinstance(v, dict) else {"data": v} for v in vals]
    if isinstance(d.get("name"), str) and isinstance(ctx.datasets.get(d["name"]), list):
        return ctx.datasets[d["name"]]
    url = d.get("url")
    if isinstance(url, str):
        if re.match(r"^[a-z]+://", url, re.I):
            msg = f"data.url {url} is remote; vizier fetches nothing, so data-dependent checks were skipped (pass --data)."
            if msg not in ctx.notes:
                ctx.notes.append(msg)
            return None
        p = (ctx.base_dir / url) if ctx.base_dir else Path(url)
        if p.exists():
            try:
                return _load_rows(p)
            except (OSError, ValueError) as e:
                ctx.notes.append(f"could not read data.url {url}: {e}")
                return None
        msg = f"data.url {url} not found locally; data-dependent checks were skipped (pass --data)."
        if msg not in ctx.notes:
            ctx.notes.append(msg)
    return None


def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        from ..show.profile import parse_number
        return parse_number(v)
    return None


def _pred(p: dict[str, Any], row: dict[str, Any]) -> bool | None:
    f = p.get("field")
    if not isinstance(f, str) or p.get("timeUnit"):
        return None
    v = row.get(unescape(f))
    if "equal" in p:
        return v == p["equal"] or str(v) == str(p["equal"])
    if "oneOf" in p:
        return v in p["oneOf"] or str(v) in [str(x) for x in p["oneOf"]]
    if "valid" in p:
        return (v is not None) == bool(p["valid"])
    n = _num(v)
    for k, fn in (("lt", lambda a, b: a < b), ("lte", lambda a, b: a <= b),
                  ("gt", lambda a, b: a > b), ("gte", lambda a, b: a >= b)):
        if k in p:
            b = _num(p[k])
            return None if n is None or b is None else fn(n, b)
    if "range" in p and isinstance(p["range"], list) and len(p["range"]) == 2:
        lo, hi = (_num(x) for x in p["range"])
        return None if n is None or lo is None or hi is None else lo <= n <= hi
    return None


def view_rows(view: View, ctx: DataCtx, root: dict[str, Any]) -> tuple[list[dict[str, Any]] | None, bool]:
    """(rows after the transforms vizier can evaluate, exact?).

    `fold` and field predicates in `filter` are applied; any other transform
    makes the rows approximate (count-based checks then stand down)."""
    rows = raw_rows(view, ctx, root)
    if rows is None:
        return None, False
    exact = True
    for t in view.transforms:
        if "fold" in t:
            fs = [unescape(f) for f in t["fold"]]
            k, v = (t.get("as") or ["key", "value"])[:2]
            new = []
            for r in rows:
                base = {a: b for a, b in r.items() if a not in fs}
                for f in fs:
                    new.append({**base, k: f, v: r.get(f)})
            rows = new
        elif "filter" in t:
            p = t["filter"]
            if isinstance(p, dict):
                keep = []
                for r in rows:
                    ok = _pred(p, r)
                    if ok is None:
                        exact = False
                        keep = rows
                        break
                    if ok:
                        keep.append(r)
                rows = keep
            else:
                exact = False
        elif "calculate" in t:
            continue  # adds a field vizier can't see; checks on that field skip themselves
        else:
            exact = False
    return rows, exact


def values(rows: list[dict[str, Any]] | None, f: str | None) -> list[Any]:
    if not rows or not f:
        return []
    return [r.get(f) for r in rows if r.get(f) is not None]


def looks_temporal(vals: list[Any]) -> str | None:
    """The granularity if every value reads as a date or a year, else None."""
    from ..show.profile import parse_time
    if not vals:
        return None
    grans = set()
    for v in vals[:500]:
        if isinstance(v, bool):
            return None
        if isinstance(v, (int, float)):
            if float(v).is_integer() and 1500 <= v <= 2199:
                grans.add("year-number")
                continue
            return None
        t = parse_time(str(v))
        if t is None:
            return None
        grans.add(t[1])
    if len(grans) != 1:
        return "mixed" if grans <= {"year", "year-number"} else None
    return grans.pop()


# --------------------------------------------------------------------------- words

def humanize(f: str) -> str:
    s = unescape(f).replace("_", " ").replace(".", " ").strip()
    return s[:1].upper() + s[1:]


def _unit_suffix(unit: str | None) -> str:
    from ..show.svg import unit_suffix
    return unit_suffix(unit)


def _profile(rows: list[dict[str, Any]] | None):
    if not rows:
        return None
    from ..show.profile import profile_table
    from ..show.table import table_from_records
    try:
        return profile_table(table_from_records(rows[:5000], name="spec-data"))
    except Exception:  # noqa: BLE001 - profiling is best-effort context here
        return None


def _unit(profile, f: str | None) -> str | None:
    if profile is None or not f:
        return None
    p = profile.get(f)
    return p.unit if p else None


def _title_of(d: dict[str, Any]) -> str | None:
    t = d.get("title")
    if t is None and isinstance(d.get("axis"), dict):
        t = d["axis"].get("title")
    if isinstance(t, list):
        t = " ".join(str(x) for x in t)
    return t if isinstance(t, str) else None


def _has_title_key(d: dict[str, Any]) -> bool:
    return "title" in d or (isinstance(d.get("axis"), dict) and "title" in d["axis"])


def _sentence(s: str) -> str:
    s = s.strip()
    return s[:1].upper() + s[1:] if s else s


def _is_question(s: str) -> bool:
    c = s.strip().lower()
    return c.endswith("?") or c.split(" ", 1)[0] in ("how", "what", "where", "which", "who", "when", "why",
                                                      "does", "do", "is", "are", "did")


# --------------------------------------------------------------------------- findings

@dataclass
class Finding:
    id: str
    severity: str
    view: str
    evidence: str
    why: str
    fix: str
    patch: list[dict[str, Any]] | None = None
    patch_note: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d = {"id": self.id, "severity": self.severity, "view": self.view or "/", "evidence": self.evidence,
             "why": self.why, "fix": self.fix, "patch": self.patch}
        if self.patch_note:
            d["patch_note"] = self.patch_note
        return d


def _set(path: str, value: Any, exists: bool) -> dict[str, Any]:
    return {"op": "replace" if exists else "add", "path": path, "value": value}


def _ensure_obj(spec: dict[str, Any], path: str, key: str, ops: list[dict[str, Any]]) -> str:
    """Make sure `path/key` is an object (adding `{}` if absent); return its pointer."""
    from ..jsonpatch import exists, resolve
    p = path + pointer(key)
    if not exists(spec, p) or not isinstance(resolve(spec, p), dict):
        ops.append(_set(p, {}, exists(spec, p)))
    return p


def _sort_by(d: dict[str, Any] | None, desc: bool = True) -> dict[str, Any]:
    """An explicit encoding sort by the value channel `d` (a bare "-x" is dropped in layered specs)."""
    d = d or {}
    agg = d.get("aggregate")
    order = "descending" if desc else "ascending"
    if agg == "count" or not d.get("field"):
        return {"op": "count", "order": order}
    op = agg if isinstance(agg, str) else "sum"
    return {"field": d["field"], "op": op, "order": order}


def _quant_and_domain(v: View) -> tuple[str | None, str | None]:
    """For a bar/area/line view: (the length channel, the domain channel)."""
    x, y = v.chan("x"), v.chan("y")

    def is_q(d):
        return bool(d) and (d.get("type") == "quantitative" or (d.get("aggregate") and not d.get("type"))
                            or d.get("aggregate") == "count") and not d.get("bin")
    if v.mark in ("bar", "area") and isinstance(v.node.get("mark"), dict) and v.node["mark"].get("orient") == "horizontal":
        return ("x" if is_q(x) else None), ("y" if y else None)
    if is_q(y) and not is_q(x):
        return "y", ("x" if x else None)
    if is_q(x) and not is_q(y):
        return "x", ("y" if y else None)
    if is_q(y) and is_q(x):
        return "y", "x"  # both continuous (a scatter, or a line over a numeric x): y is the value
    return None, None


class Reviewer:
    def __init__(self, spec: dict[str, Any], ctx: DataCtx, claim: str | None):
        self.spec = spec
        self.ctx = ctx
        self.claim = claim
        self.findings: list[Finding] = []
        self.views = walk(spec)
        self._seen: set[tuple[str, str]] = set()
        self.form_views: list[View] = []
        main = next((v for v in self.views if not v.is_annotation), None)
        self.main_rows = view_rows(main, ctx, spec)[0] if main else None
        if self.main_rows is None and main is not None:
            self.main_rows = raw_rows(main, ctx, spec)
        self.profile = _profile(self.main_rows)

    def add(self, f: Finding, key: str | None = None, view: View | None = None) -> None:
        k = (f.id, key or f.view)
        if k in self._seen:
            return
        self._seen.add(k)
        self.findings.append(f)
        if f.id in FORM_FINDINGS and view is not None:
            self.form_views.append(view)

    def label(self, f: str | None, d: dict[str, Any] | None = None) -> str:
        if d is not None and _title_of(d):
            return str(_title_of(d))
        if not f:
            return "Number of rows" if d and d.get("aggregate") == "count" else ""
        p = self.profile.get(f) if self.profile else None
        lab = p.label if p and p.label and p.label != f else humanize(f)
        return lab[:1].upper() + lab[1:]

    # ----------------------------------------------------------------- run
    def run(self) -> None:
        self.check_title()
        for v in self.views:
            if v.is_annotation:
                continue
            rows, exact = view_rows(v, self.ctx, self.spec)
            self.check_temporal(v, rows)
            self.check_line_nominal(v, rows)
            self.check_pie(v, rows, exact)
            self.check_zero(v)
            self.check_stacked(v, rows, exact)
            self.check_aggregation(v, rows, exact)
            self.check_unsorted(v, rows, exact)
            self.check_series(v, rows, exact)
            self.check_color_scheme(v, rows)
            self.check_legend(v, rows, exact)
            self.check_axis_titles(v, rows)
            self.check_log(v)
        self.check_dual_axis()

    # ----------------------------------------------------------------- title
    def check_title(self) -> None:
        t = self.spec.get("title")
        text = t.get("text") if isinstance(t, dict) else t
        if isinstance(text, list):
            text = " ".join(map(str, text))
        if text and str(text).strip():
            return
        if any(isinstance(v.node.get("title"), (str, dict)) and v.node.get("title") for v in self.views):
            return
        main = next((v for v in self.views if not v.is_annotation), None)
        if self.claim and not _is_question(self.claim):
            sugg = _sentence(self.claim)
            note = "Title from --claim: the headline the chart has to carry."
        elif main is not None:
            q, d = _quant_and_domain(main)
            qd, dd = (main.chan(q) if q else None), (main.chan(d) if d else None)
            yl = (self.label(main.fld(q), qd) if q and (main.fld(q) or (qd or {}).get("aggregate")) else "") or "Values"
            dl = self.label(main.fld(d), dd).lower() if d and main.fld(d) else ""
            tmp = bool(dd and (dd.get("type") == "temporal" or dd.get("timeUnit")))
            sugg = f"{yl} over time" if tmp else (f"{yl} by {dl}" if dl else yl)
            note = "Placeholder wording built from the fields: replace it with the claim the chart supports."
        else:
            sugg, note = "Title", "Placeholder: write the claim the chart supports."
        if self.claim and _is_question(self.claim):
            note += " The question you passed belongs in the subtitle."
        self.add(Finding(
            "missing-title", "medium", "",
            "The spec has no title (top level or on any view).",
            "Without a title the reader has to work out what the chart claims; a headline that states the "
            "finding is the single most-read line on a chart.",
            "Add a title that states the finding (not just the variables), and a subtitle for units or scope.",
            [{"op": "add", "path": "/title", "value": {"text": sugg}}], note))

    # ----------------------------------------------------------------- temporal typing
    def check_temporal(self, v: View, rows) -> None:
        for c in ("x", "y"):
            d = v.chan(c)
            f = v.fld(c)
            if not d or not f or d.get("timeUnit"):
                continue
            typ = d.get("type")
            vals = values(rows, f)
            g = looks_temporal(vals)
            if not g:
                continue
            p = v.enc_path[c]
            if typ == "nominal" or (typ == "ordinal" and v.mark in ("line", "area", "trail")):
                sev = "high" if v.mark in ("line", "area", "trail") else "medium"
                ops: list[dict[str, Any]] = []
                discrete = v.mark in ("bar", "rect", "tick")
                if g in ("year-number", "mixed"):
                    if discrete:
                        ops.append({"op": "replace", "path": p + "/type", "value": "ordinal"})
                    else:
                        tr = v.path + "/transform"
                        calc = {"calculate": f"utc(datum[{json.dumps(f)}], 0, 1)", "as": f}
                        ops.append({"op": "add", "path": tr + "/0", "value": calc} if "transform" in v.node
                                   else {"op": "add", "path": tr, "value": [calc]})
                        ops.append({"op": "replace", "path": p + "/type", "value": "temporal"})
                        ops.append({"op": "add", "path": p + "/timeUnit", "value": "utcyear"})
                else:
                    ops.append({"op": "replace", "path": p + "/type", "value": "ordinal" if discrete else "temporal"})
                    ops.append({"op": "add", "path": p + "/timeUnit", "value": TIME_UNIT_FOR.get(g, "utcyear")})
                self.add(Finding(
                    "temporal-typed-nominal", sev, v.path,
                    f"{c} field '{f}' holds dates/years ({_span(vals)}) but is typed {typ}.",
                    "As nominal, time is sorted as text and spaced evenly whatever the gaps, and a line over it "
                    "reads as a category comparison; missing periods silently disappear.",
                    f"Type '{f}' as temporal (with a UTC timeUnit) for lines and areas, or ordinal for columns.",
                    ops), key=p)
            elif typ == "quantitative" and g == "year-number" and "axis" not in d or (
                    typ == "quantitative" and g == "year-number" and isinstance(d.get("axis"), dict)
                    and not d["axis"].get("format")):
                ops = []
                ap = _ensure_obj(self.spec, p, "axis", ops)
                ops.append({"op": "add", "path": ap + "/format", "value": "d"})
                self.add(Finding(
                    "year-as-number", "low", v.path,
                    f"{c} field '{f}' holds years ({_span(vals)}) typed quantitative with no axis format.",
                    "Vega-Lite formats numbers with thousands separators, so the axis reads 2,019 and 2,020.",
                    f"Give the axis a plain integer format (\"d\"), or type '{f}' as temporal.",
                    ops), key=p)

    # ----------------------------------------------------------------- line over categories
    def check_line_nominal(self, v: View, rows) -> None:
        if v.mark not in ("line", "trail", "area"):
            return
        q, dch = _quant_and_domain(v)
        if not dch:
            return
        d = v.chan(dch)
        f = v.fld(dch)
        if not d or d.get("type") != "nominal" or d.get("timeUnit") or looks_temporal(values(rows, f)):
            return
        ops = []
        mp = v.path + "/mark"
        if isinstance(v.node.get("mark"), dict):
            ops.append({"op": "replace", "path": mp + "/type", "value": "bar"})
            for k in ("point", "interpolate", "strokeWidth", "invalid"):
                if k in v.node["mark"]:
                    ops.append({"op": "remove", "path": mp + "/" + k})
        else:
            ops.append({"op": "replace", "path": mp, "value": "bar"})
        if q and not (v.chan(dch) or {}).get("sort"):
            ops.append({"op": "add", "path": v.enc_path[dch] + "/sort", "value": _sort_by(v.chan(q))})
        n = len(set(map(str, values(rows, f))))
        self.add(Finding(
            "line-over-nominal", "high", v.path,
            f"A {v.mark} mark joins the {n or 'unordered'} categories of '{f}' (typed nominal) on {dch}.",
            "A line between categories says there is a path, an order and a trend between them. Unordered "
            "categories have none, so the slope a reader sees is an artifact of the sort order.",
            "Draw the categories as sorted bars (or dots on a shared axis); keep lines for time or another ordered axis.",
            ops), view=v)

    # ----------------------------------------------------------------- pies
    def check_pie(self, v: View, rows, exact: bool) -> None:
        if v.mark != "arc" or not v.chan("theta"):
            return
        th = v.chan("theta")
        tf = v.fld("theta")
        cf = v.fld("color")
        n = len(set(map(str, values(rows, cf)))) if cf else (len(rows) if rows else 0)
        tv = [x for x in (_num(a) for a in values(rows, tf)) if x is not None]
        why_not = None
        agg = th.get("aggregate")
        if any(x < 0 for x in tv):
            why_not = f"'{tf}' has negative values ({min(tv):,.4g}), which can't be slices of a whole."
        elif agg in ("mean", "average", "median", "min", "max"):
            why_not = f"theta is the {agg} of '{tf}'; averages don't add up to a whole."
        elif tf and _RATE.search(tf) and tv:
            s = sum(tv)
            if not (95 <= s <= 105 or 0.95 <= s <= 1.05):
                why_not = f"'{tf}' looks like a rate or average and its values sum to {s:,.4g}, not a whole (100% or 1)."
        ops = self._pie_to_bar(v)
        if why_not:
            self.add(Finding(
                "pie-not-part-of-whole", "high", v.path, why_not,
                "A pie says the slices are the parts of one whole. When they aren't, the angles mean nothing and "
                "the reader is told a share story the numbers don't support.",
                "Show the values as sorted bars on a zero baseline.", ops), view=v)
        if exact and n > 5:
            self.add(Finding(
                "pie-too-many-slices", "high" if n > 7 else "medium", v.path,
                f"The pie has {n} slices.",
                "Past about five slices, angles and areas can't be compared: similar slices look the same and "
                "the small ones become unreadable, and each needs a legend lookup.",
                "Use sorted bars (exact comparison), or keep the biggest few and fold the rest into 'Other'.",
                ops), view=v)

    def _pie_to_bar(self, v: View) -> list[dict[str, Any]] | None:
        th, tp = v.chan("theta"), v.enc_path.get("theta")
        if not th or not tp:
            return None
        ops: list[dict[str, Any]] = []
        x = {k: th[k] for k in ("field", "aggregate", "title") if k in th}
        x["type"] = "quantitative"
        x["scale"] = {"zero": True}
        enc_base = tp.rsplit("/", 1)[0]
        ops.append({"op": "remove", "path": tp})
        ops.append({"op": "add", "path": enc_base + "/x", "value": x})
        cp = v.enc_path.get("color")
        c = v.chan("color")
        if c and cp:
            y = {k: c[k] for k in ("field", "title") if k in c}
            y["type"] = "nominal"
            y["sort"] = _sort_by(th)
            ops.append({"op": "add", "path": cp.rsplit("/", 1)[0] + "/y", "value": y})
            ops.append({"op": "remove", "path": cp})
        for ch in ("radius", "order"):
            if ch in v.enc_path and v.enc_path[ch].startswith(v.path + "/encoding"):
                ops.append({"op": "remove", "path": v.enc_path[ch]})
        ops.append({"op": "replace", "path": v.path + "/mark", "value": "bar"})
        # sibling text/arc layers that position by radius: drop the radius so labels sit at the bar ends
        if v.layer_parent is not None:
            parent = _get(self.spec, v.layer_parent)
            for i, ch in enumerate(parent.get("layer") or []):
                cpath = v.layer_parent + pointer("layer", i)
                if cpath == v.path:
                    continue
                if "radius" in (ch.get("encoding") or {}):
                    ops.append({"op": "remove", "path": cpath + "/encoding/radius"})
                if isinstance(ch.get("mark"), dict) and "radius" in ch["mark"]:
                    ops.append({"op": "remove", "path": cpath + "/mark/radius"})
                if _mark_type(ch) == "arc":
                    ops.append({"op": "replace", "path": cpath + "/mark", "value": "bar"})
                elif _mark_type(ch) == "text":
                    m = ch.get("mark")
                    if isinstance(m, dict):
                        for k, val in (("align", "left"), ("dx", 4)):
                            ops.append(_set(cpath + "/mark/" + k, val, k in m))
                    else:
                        ops.append({"op": "replace", "path": cpath + "/mark",
                                    "value": {"type": "text", "align": "left", "dx": 4}})
        return ops

    # ----------------------------------------------------------------- zero baseline
    def check_zero(self, v: View) -> None:
        if v.mark not in ("bar", "area"):
            return
        q, _ = _quant_and_domain(v)
        if not q:
            return
        d = v.chan(q)
        sc = d.get("scale") if isinstance(d.get("scale"), dict) else {}
        if sc.get("type") in ("log", "symlog", "pow", "sqrt"):
            return
        p = v.enc_path[q]
        dom = sc.get("domain")
        bad_dom = isinstance(dom, list) and len(dom) == 2 and all(isinstance(x, (int, float)) for x in dom) \
            and (min(dom) > 0 or max(dom) < 0)
        if sc.get("zero") is False or bad_dom:
            ops = []
            if bad_dom:
                ops.append({"op": "remove", "path": p + "/scale/domain"})
            if "zero" in sc:
                ops.append({"op": "replace", "path": p + "/scale/zero", "value": True})
            what = f"scale.domain {dom}" if bad_dom else "scale.zero: false"
            self.add(Finding(
                "zero-baseline-off", "high", v.path,
                f"The {v.mark} length channel {q} ('{v.fld(q) or d.get('aggregate') or json.dumps(d.get('field'))}') has {what}.",
                f"A {v.mark}'s length is its value. Cut the baseline and a 10% difference can look like 3x; "
                "readers compare lengths, not tick labels.",
                "Start the value axis at zero. If the differences are the story, plot the change, or use dots/lines "
                "which don't encode by length.", ops), key=p)

    # ----------------------------------------------------------------- stacked bars
    def check_stacked(self, v: View, rows, exact: bool) -> None:
        if v.mark != "bar":
            return
        q, dch = _quant_and_domain(v)
        cf = v.fld("color")
        if not q or not dch or not cf or cf == v.fld(dch):
            return
        if v.chan("xOffset") or v.chan("yOffset"):
            return
        qd = v.chan(q)
        if "stack" in qd and qd["stack"] in (None, False):
            return
        segs = list(dict.fromkeys(map(str, values(rows, cf))))
        if len(segs) < 3:
            return
        claim = (self.claim or "").lower()
        whole = bool(re.search(r"\b(share|total|composition|makeup|make up|split|breakdown|mix)\b", claim))
        named = [s for s in segs[1:] if re.search(r"\b" + re.escape(s.lower()) + r"\b", claim)] if claim else []
        sev = "high" if named else ("low" if whole else "medium")
        off = "yOffset" if dch == "y" else "xOffset"
        cdef = v.chan("color")
        ops = [{"op": "add", "path": v.enc_path[dch].rsplit("/", 1)[0] + "/" + off,
                "value": {"field": cdef["field"], "type": cdef.get("type", "nominal")}},
               {"op": "add", "path": v.enc_path[q] + "/stack", "value": None}]
        ev = f"Bars stack {len(segs)} segments of '{cf}' ({', '.join(segs[:5])}{'…' if len(segs) > 5 else ''})."
        if named:
            ev += f" The claim is about {', '.join(named)}, which floats on other segments."
        self.add(Finding(
            "stacked-bar-comparison", sev, v.path, ev,
            "Only the first segment and the total share a baseline. Every other segment floats, so comparing it "
            "across bars means judging lengths that start in different places — readers get it wrong.",
            "Group the bars (one bar per segment, side by side), or draw one small panel per segment. Keep the "
            "stack only if the total is the point.",
            ops, "Grouped bars: the segments get their own baseline. If the total is the story, keep the stack."),
            view=v)

    # ----------------------------------------------------------------- aggregation
    def check_aggregation(self, v: View, rows, exact: bool) -> None:
        if v.mark not in ("bar", "line", "area", "trail") or not rows or not exact:
            return
        q, dch = _quant_and_domain(v)
        if not q or not dch:
            return
        qd = v.chan(q)
        qf = v.fld(q)
        df = v.fld(dch)
        if not qf or qd.get("aggregate") or not df or qf not in rows[0] and not any(qf in r for r in rows[:20]):
            return
        if (v.chan(dch) or {}).get("bin"):
            return
        keys_f = [df] + [v.fld(c) for c in ("color", "xOffset", "yOffset", "detail", "facet", "row", "column")
                         if v.fld(c)] + v.facet_fields
        tu = (v.chan(dch) or {}).get("timeUnit")
        seen: dict[tuple, int] = {}
        for r in rows:
            k = tuple(_tu_key(r.get(f), tu) if f == df else str(r.get(f)) for f in keys_f)
            seen[k] = seen.get(k, 0) + 1
        dup = {k: n for k, n in seen.items() if n > 1}
        if not dup:
            return
        k0, n0 = next(iter(dup.items()))
        agg = "sum" if _COUNTY.search(qf) else "mean"
        p = v.enc_path[q]
        t = _title_of(qd)
        new_t = f"{'Total' if agg == 'sum' else 'Average'} {(t or self.label(qf)).lower()}"
        ops = [{"op": "add", "path": p + "/aggregate", "value": agg},
               _set(p + "/title", new_t, "title" in qd)]
        what = "stacks them (an implicit sum)" if v.mark in ("bar", "area") else "draws a zig-zag through them"
        self.add(Finding(
            "aggregation-ambiguous", "high", v.path,
            f"{len(dup)} {'/'.join(keys_f)} key(s) repeat (e.g. {', '.join(map(str, k0))} has {n0} rows) and "
            f"'{qf}' has no aggregate, so Vega-Lite {what}.",
            "The reader can't tell whether a mark is a sum, an average, or one of several rows drawn on top of "
            "each other — and a sum of rates or averages is a number that means nothing.",
            f"Say how the rows combine: aggregate '{qf}' explicitly (sum for counts and amounts, mean or median "
            "for rates) and put it in the axis title; or add the field that tells the rows apart.",
            ops, f"vizier chose {agg} from the field name; if the rows are parts of a total use sum, if they are "
                 "samples of a rate use mean or median — and say which in the title."), key=p)

    # ----------------------------------------------------------------- sorting
    def check_unsorted(self, v: View, rows, exact: bool) -> None:
        if v.mark != "bar":
            return
        q, dch = _quant_and_domain(v)
        if not q or not dch:
            return
        d = v.chan(dch)
        f = v.fld(dch)
        if not d or not f or d.get("type") != "nominal" or "sort" in d or d.get("timeUnit"):
            return
        vals = list(dict.fromkeys(map(str, values(rows, f))))
        if not exact or len(vals) < 4 or looks_temporal(vals):
            return
        if all(_num(x) is not None for x in vals):
            return
        sort = _sort_by(v.chan(q))
        self.add(Finding(
            "unsorted-bars", "medium", v.path,
            f"{len(vals)} bars of '{f}' have no sort, so Vega-Lite orders them alphabetically.",
            "Alphabetical order makes the reader hunt for the biggest and the smallest; sorted by value, the "
            "ranking is the first thing they see.",
            "Sort the categories by value (largest first) unless their order means something.",
            [{"op": "add", "path": v.enc_path[dch] + "/sort", "value": sort}]), key=v.enc_path[dch])

    # ----------------------------------------------------------------- too many series
    def check_series(self, v: View, rows, exact: bool) -> None:
        if v.mark not in ("line", "trail", "area", "point", "circle", "bar", "square"):
            return
        c = v.chan("color")
        cf = v.fld("color")
        if not c or not cf or c.get("type") not in ("nominal", None) or not exact:
            return
        keys = list(dict.fromkeys(map(str, values(rows, cf))))
        n = len(keys)
        if n <= MAX_SERIES:
            return
        rng = (c.get("scale") or {}).get("range") if isinstance(c.get("scale"), dict) else None
        if isinstance(rng, list) and rng and len(set(map(str, rng))) <= MAX_SERIES and len(rng) >= n:
            return  # a highlight: a few hues, the rest share one gray
        sev = "high" if n > 12 else "medium"
        ops = self._facet_ops(v, c)
        self.add(Finding(
            "too-many-series", sev, v.path,
            f"Color separates {n} values of '{cf}'; about {MAX_SERIES} is the most hues a reader can tell apart "
            "(and match to a legend).",
            "Past the palette ceiling, colors repeat or blur together, so the reader can't follow any one series — "
            "the chart shows a tangle, not a comparison.",
            "Split into small multiples (one panel per value, shared scale), or highlight the few the claim is "
            "about in color and draw the rest in gray.",
            ops, "Small multiples: one panel per value on a shared scale." if ops else None), key=v.enc_path.get("color"),
            view=v)

    def _facet_ops(self, v: View, c: dict[str, Any]) -> list[dict[str, Any]] | None:
        root = self.spec
        root_unit = v.path == "" and "mark" in root
        root_layer = v.layer_parent == "" and "layer" in root
        if not (root_unit or root_layer) or "facet" in root or "repeat" in root:
            return None
        facet = {"field": c["field"], "type": "nominal", "title": None}
        ops: list[dict[str, Any]] = [{"op": "add", "path": "/spec", "value": {}}]
        for k in ("mark", "encoding", "layer", "width", "height", "params", "projection"):
            if k in root:
                ops.append({"op": "move", "from": "/" + k, "path": "/spec/" + k})
        ops.append({"op": "add", "path": "/facet", "value": facet})
        ops.append({"op": "add", "path": "/columns", "value": 4})
        ops.append(_set("/spec/width", 160, "width" in root))
        ops.append(_set("/spec/height", 110, "height" in root))
        # the color channel goes (the panel title names the series), wherever it is defined
        for vv in self.views:
            cp = vv.enc_path.get("color")
            if cp and vv.fld("color") == unescape(c["field"]):
                np = "/spec" + cp
                op = {"op": "remove", "path": np}
                if op not in ops:
                    ops.append(op)
            tp = vv.enc_path.get("text")
            if tp and vv.fld("text") == unescape(c["field"]) and vv.mark == "text":
                lp = "/spec" + vv.path
                op = {"op": "remove", "path": lp}
                if op not in ops:
                    ops.append(op)
        # remove later layers first so indices stay valid
        rem = [o for o in ops if o["op"] == "remove" and re.search(r"/layer/\d+$", o["path"])]
        for o in rem:
            ops.remove(o)
        ops.extend(sorted(rem, key=lambda o: -int(o["path"].rsplit("/", 1)[1])))
        return ops

    # ----------------------------------------------------------------- color schemes
    def check_color_scheme(self, v: View, rows) -> None:
        from . import color as C
        from . import generate as G
        c = v.chan("color") or v.chan("fill")
        if not c:
            return
        ch = "color" if v.chan("color") else "fill"
        p = v.enc_path[ch]
        sc = c.get("scale") if isinstance(c.get("scale"), dict) else {}
        typ = c.get("type")
        scheme = sc.get("scheme")
        scheme = scheme.get("name") if isinstance(scheme, dict) else scheme
        cf = v.fld(ch)
        n = len(set(map(str, values(rows, cf)))) if cf else 0
        if typ in ("quantitative", "ordinal") and isinstance(scheme, str):
            s = scheme.lower()
            if s in CATEGORICAL_SCHEMES or s in RAINBOW_SCHEMES:
                steps = max(3, min(7, n if typ == "ordinal" and n else 5))
                ramp = G.suggest_ramp(steps)["ramp"]
                kind = "rainbow" if s in RAINBOW_SCHEMES else "categorical"
                self.add(Finding(
                    "categorical-scheme-on-ordered", "high" if kind == "rainbow" and typ == "quantitative" else "medium",
                    v.path,
                    f"{ch} encodes {typ} '{cf or c.get('aggregate')}' with the {kind} scheme '{scheme}'.",
                    "Ordered values need ordered color: light to dark in one hue. Hue jumps make readers see "
                    "boundaries that aren't in the data and can't tell which end is high (and many fail for "
                    "colorblind readers).",
                    "Use a one-hue sequential ramp (vizier's is validated for monotone lightness and contrast).",
                    [{"op": "remove", "path": p + "/scale/scheme"}, {"op": "add", "path": p + "/scale/range", "value": ramp}]),
                    key=p)
                return
        rng = sc.get("range")
        if isinstance(rng, list) and len(rng) >= 2 and all(isinstance(x, str) and x.startswith("#") for x in rng):
            try:
                if typ in ("quantitative", "ordinal"):
                    rep = C.validate_ordinal(rng)
                    if not rep.ok:
                        ramp = G.suggest_ramp(max(3, min(7, len(rng))))["ramp"]
                        self.add(Finding(
                            "categorical-scheme-on-ordered", "medium", v.path,
                            f"The {ch} range for {typ} '{cf}' is not an ordered ramp: {_fails(rep)}.",
                            "Ordered values need lightness that steps one way; otherwise the high end isn't obvious.",
                            "Use a one-hue sequential ramp.",
                            [{"op": "replace", "path": p + "/scale/range", "value": ramp}]), key=p)
                else:
                    used = [x for x in rng if x.lower() not in ("#a3a29c", "#999999", "#aaaaaa", "#bbbbbb", "#cccccc", "#888888")]
                    if len(used) >= 2:
                        rep = C.validate_categorical(used, pairs="all")
                        if not rep.ok:
                            pal = G.suggest_palette(len(rng))["palette"]
                            if len(pal) >= len(rng):
                                self.add(Finding(
                                    "palette-not-cvd-safe", "medium", v.path,
                                    f"The {ch} palette fails vizier's color checks: {_fails(rep)}.",
                                    "Some readers (about 1 in 12 men) won't be able to tell these series apart.",
                                    "Use a validated categorical palette, and label series directly so color isn't the only cue.",
                                    [{"op": "replace", "path": p + "/scale/range", "value": pal[: len(rng)]}]), key=p)
            except (ValueError, KeyError):
                pass

    # ----------------------------------------------------------------- legend vs labels
    def check_legend(self, v: View, rows, exact: bool) -> None:
        if v.mark not in ("line", "trail"):
            return
        c = v.chan("color")
        cf = v.fld("color")
        if not c or not cf or c.get("type") not in ("nominal", "ordinal", None) or "legend" in c and c["legend"] is None:
            return
        n = len(set(map(str, values(rows, cf)))) if rows else 0
        if rows and not (2 <= n <= 6):
            return
        # already labelled directly? (a text layer whose text is the series field)
        for o in self.views:
            if o.mark == "text" and o.fld("text") == cf:
                return
        xf, yf = v.fld("x"), v.fld("y")
        yd = v.chan("y") or {}
        ops: list[dict[str, Any]] | None = []
        ops.append(_set(v.enc_path["color"] + "/legend", None, "legend" in c))
        if xf and yf and not yd.get("aggregate") and v.chan("x"):
            xd = v.chan("x")
            label = {"mark": {"type": "text", "align": "left", "dx": 5, "fontSize": 11},
                     "encoding": {"x": {"field": xd["field"], "type": xd.get("type", "quantitative"), "aggregate": "max"},
                                  "y": {"aggregate": {"argmax": xd["field"]}, "field": yd["field"], "type": "quantitative"},
                                  "text": {"field": c["field"], "type": "nominal"},
                                  "color": {"field": c["field"], "type": c.get("type", "nominal"),
                                            **({"scale": c["scale"]} if "scale" in c else {}), "legend": None}}}
            if v.layer_parent is not None:
                ops.append({"op": "add", "path": v.layer_parent + "/layer/-", "value": label})
            else:
                mark = v.node["mark"]
                ops.append({"op": "add", "path": v.path + "/layer", "value": [{"mark": mark}, label]})
                ops.append({"op": "remove", "path": v.path + "/mark"})
        else:
            ops = ops if ops else None
        self.add(Finding(
            "legend-instead-of-labels", "low", v.path,
            f"{n or 'Several'} lines are told apart by a legend for '{cf}'.",
            "A legend makes the reader look away, memorize a color, and look back — for every line. A name at the "
            "end of each line is read in place.",
            "Label each line at its last point and drop the legend.", ops), key=v.enc_path.get("color"))

    # ----------------------------------------------------------------- axis titles and units
    def check_axis_titles(self, v: View, rows) -> None:
        if v.mark in ("arc", "text", "rule"):
            return
        for ch in ("x", "y"):
            d = v.chan(ch)
            if not d or d.get("type") not in ("quantitative", None) or d.get("type") is None and not d.get("aggregate"):
                continue
            if d.get("axis", {}) is None or isinstance(d.get("field"), dict):
                continue  # no axis, or a repeat/param reference vizier can't name
            p = v.enc_path[ch]
            f = v.fld(ch)
            if f and f.startswith("__") and not _has_title_key(d):
                continue
            unit = _unit(self.profile, f)
            if not _has_title_key(d):
                agg = d.get("aggregate")
                base = self.label(f, None) if f else "Number of rows"
                default = (f"{str(agg).capitalize()} of {f}" if agg and f else (f or "Count of Records"))
                t = base + _unit_suffix(unit)
                if agg and f and agg not in ("count",):
                    t = f"{'Total' if agg == 'sum' else str(agg).capitalize()} {t[:1].lower() + t[1:]}"
                self.add(Finding(
                    "missing-axis-title", "medium" if (agg or "_" in (f or "") or unit) else "low", v.path,
                    f"The {ch} axis has no title, so Vega-Lite prints '{default}'.",
                    "A raw field name is not a label: the reader needs what was measured and in what unit "
                    "(dollars? percent? per what?).",
                    "Title the axis in words, with the unit.",
                    [{"op": "add", "path": p + "/title", "value": t}]), key=p)
            else:
                t = _title_of(d)
                if t and unit and not UNIT_MARK.search(t):
                    tp = p + "/title" if "title" in d else p + "/axis/title"
                    self.add(Finding(
                        "missing-unit", "low", v.path,
                        f"The {ch} axis title '{t}' doesn't say the unit ({unit}).",
                        "Without the unit, the reader can't tell dollars from percent or a count from a rate.",
                        "Put the unit in the axis title.",
                        [{"op": "replace", "path": tp, "value": t + _unit_suffix(unit)}]), key=p)

    # ----------------------------------------------------------------- log scales
    def check_log(self, v: View) -> None:
        for ch in ("x", "y"):
            d = v.chan(ch)
            if not d or not isinstance(d.get("scale"), dict):
                continue
            st = d["scale"].get("type")
            if st not in ("log", "symlog", "pow", "sqrt"):
                continue
            t = _title_of(d)
            word = "log" if st in ("log", "symlog") else st
            if t and re.search(r"\b(log|logarithmic|sqrt|square root|power)\b", t, re.I):
                continue
            p = v.enc_path[ch]
            new = (t or (self.label(v.fld(ch)) + _unit_suffix(_unit(self.profile, v.fld(ch))))) + f" ({word} scale)"
            tp = p + "/title" if "title" in d or not _has_title_key(d) else p + "/axis/title"
            self.add(Finding(
                "log-scale-unlabeled", "medium", v.path,
                f"The {ch} axis uses a {st} scale and its title doesn't say so.",
                "On a log axis equal distances mean equal ratios, not equal amounts. A reader who doesn't know "
                "reads a tenfold gap as a small one.",
                f"Say '{word} scale' in the axis title (and in the subtitle if the audience is general).",
                [_set(tp, new, "title" in d or tp.endswith("/axis/title"))]), key=p)

    # ----------------------------------------------------------------- dual axes
    def check_dual_axis(self) -> None:
        layers: dict[str, list[View]] = {}
        for v in self.views:
            if v.layer_parent is not None and not v.is_annotation:
                layers.setdefault(v.layer_parent, []).append(v)
        for lp, vs in layers.items():
            node = _get(self.spec, lp)
            res = ((node.get("resolve") or {}).get("scale") or {})
            for ch in ("y", "x"):
                if res.get(ch) != "independent":
                    continue
                fields = list(dict.fromkeys(v.fld(ch) or json.dumps(v.chan(ch), sort_keys=True) for v in vs if v.chan(ch)))
                if len(fields) < 2:
                    continue
                ops = self._split_layers(lp, node)
                self.add(Finding(
                    "dual-axis", "high", lp,
                    f"Layers plot {', '.join(repr(f) for f in fields)} on independent {ch} scales (two {ch}-axes).",
                    "Two axes with arbitrary scales let the chart maker put the lines wherever they like: crossings, "
                    "gaps and 'tracking' are artifacts of the scale choice, and readers take them as findings.",
                    "Give each measure its own panel sharing the x axis; or, to compare change, index both to 100 "
                    "at a common start on one axis.",
                    ops, "Two panels stacked, sharing x." if ops else None), key=lp + ch, view=vs[0])

    def _split_layers(self, lp: str, node: dict[str, Any]) -> list[dict[str, Any]] | None:
        if lp.endswith("/spec"):
            return None  # a facet's inner spec can't be a concat
        parent_enc = node.get("encoding") or {}
        kids = []
        for ch in node.get("layer") or []:
            k = copy.deepcopy(ch)
            enc = copy.deepcopy(parent_enc)
            enc.update(k.get("encoding") or {})
            k["encoding"] = enc
            for dim in ("width", "height"):
                if dim in node and dim not in k:
                    k[dim] = node[dim]
            if "height" in k and isinstance(k["height"], (int, float)):
                k["height"] = max(80, int(k["height"] * 0.55))
            kids.append(k)
        ops: list[dict[str, Any]] = [{"op": "add", "path": lp + "/vconcat", "value": kids},
                                     {"op": "remove", "path": lp + "/layer"},
                                     {"op": "remove", "path": lp + "/resolve"}]
        for k in ("encoding", "width", "height"):
            if k in node:
                ops.append({"op": "remove", "path": lp + "/" + k})
        return ops

    # ----------------------------------------------------------------- alternatives
    def alternatives(self) -> list[dict[str, Any]]:
        if not self.form_views or not self.main_rows:
            return []
        from ..show.profile import profile_table
        from ..show.rank import rank_forms
        from ..show.table import table_from_records
        try:
            table = table_from_records(self.main_rows, name="spec-data")
            prof = profile_table(table)
        except Exception:  # noqa: BLE001
            return []
        v = self.form_views[0]
        cols = set(table.columns)
        q, dch = _quant_and_domain(v)
        if v.mark == "arc":
            q, dch = "theta", "color"
        ov: dict[str, Any] = {}
        if dch and v.fld(dch) in cols:
            ov["x"] = v.fld(dch)
        if q and v.fld(q) in cols:
            ov["y"] = v.fld(q)
        cf = v.fld("color")
        if cf in cols and cf != ov.get("x"):
            ov["series"] = cf
        try:
            opts, _ = rank_forms(prof, self.claim, overrides=ov)
        except ValueError:
            try:
                opts, _ = rank_forms(prof, self.claim)
            except ValueError:
                return []
        out = []
        for o in opts:
            if not o.drawable or not o.is_chart:
                continue
            if v.mark == "arc" and o.form in ("pie-chart", "donut-chart"):
                continue
            args = []
            for k in ("x", "y", "series", "facet", "label"):
                val = o.roles.get(k)
                if isinstance(val, str) and not val.startswith("__") and k in ("x", "y", "series", "label"):
                    args += [f"--{k}", val]
            out.append({"form": o.form, "variant": o.variant, "title": o.title, "reason": o.reason,
                        "roles": o.roles, "show_args": args})
            if len(out) >= 3:
                break
        return out


def _get(doc: Any, ptr: str) -> Any:
    from ..jsonpatch import resolve
    return resolve(doc, ptr)


def _span(vals: list[Any]) -> str:
    s = sorted({str(x) for x in vals})
    if not s:
        return "no values"
    return s[0] if len(s) == 1 else f"{s[0]}…{s[-1]}"


def _fails(rep) -> str:
    bad = [c for c in rep.checks if getattr(c, "state", "") == "fail"]
    return "; ".join(f"{c.name}: {c.detail}" for c in bad[:3]) or "see vizier validate"


def _tu_key(v: Any, tu: str | None) -> str:
    if v is None:
        return "None"
    if not tu:
        return str(v)
    s = str(v)
    m = re.match(r"^(\d{4})(?:-(\d{1,2}))?(?:-(\d{1,2}))?", s)
    if not m:
        return s
    y, mo, d = m.group(1), m.group(2) or "01", m.group(3) or "01"
    t = tu.replace("utc", "")
    if t == "year":
        return y
    if t == "yearquarter":
        return f"{y}Q{(int(mo) - 1) // 3 + 1}"
    if t == "yearmonth":
        return f"{y}-{mo}"
    if t in ("yearmonthdate", "date"):
        return f"{y}-{mo}-{d}"
    return s


# --------------------------------------------------------------------------- entry points

def _review_once(spec: dict[str, Any], ctx: DataCtx, claim: str | None) -> Reviewer:
    rv = Reviewer(spec, ctx, claim)
    rv.run()
    rv.findings.sort(key=lambda f: SEVERITY_ORDER.get(f.severity, 3))
    return rv


def fix_spec(spec: dict[str, Any], ctx: DataCtx, claim: str | None, *, max_steps: int = 30
             ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Apply findings' patches one at a time, re-reviewing after each, until none apply."""
    cur = copy.deepcopy(spec)
    applied: list[dict[str, Any]] = []
    tried: set[str] = set()
    for _ in range(max_steps):
        rv = _review_once(cur, DataCtx(ctx.override, ctx.base_dir, ctx.datasets, [], ctx.source), claim)
        nxt = None
        for f in rv.findings:
            key = f"{f.id}|{f.view}|{json.dumps(f.patch, sort_keys=True)}"
            if f.patch and key not in tried:
                nxt = (f, key)
                break
        if nxt is None:
            break
        f, key = nxt
        tried.add(key)
        try:
            cur = apply_patch(cur, f.patch)
        except JsonPatchError as e:
            applied.append({"id": f.id, "view": f.view or "/", "applied": False, "error": str(e)})
            continue
        applied.append({"id": f.id, "view": f.view or "/", "applied": True})
    return cur, applied


def review_spec(spec: dict[str, Any] | str | Path, *, rows: list[dict[str, Any]] | None = None,
                data: str | Path | None = None, claim: str | None = None,
                base_dir: str | Path | None = None, fix: bool = True) -> dict[str, Any]:
    """Review a Vega-Lite spec. Returns the `vizier/spec-review/v1` result."""
    path = None
    if isinstance(spec, (str, Path)) and not (isinstance(spec, str) and spec.lstrip().startswith("{")):
        path = Path(spec)
        base_dir = base_dir or path.parent
        spec = json.loads(path.read_text(encoding="utf-8"))
    elif isinstance(spec, str):
        spec = json.loads(spec)
    if not isinstance(spec, dict):
        raise ValueError("a Vega-Lite spec is a JSON object")
    ctx = DataCtx(base_dir=Path(base_dir) if base_dir else None,
                  datasets=spec.get("datasets") if isinstance(spec.get("datasets"), dict) else {})
    if data is not None:
        ctx.override = _load_rows(Path(data))
        ctx.source = f"--data {data}"
    elif rows is not None:
        ctx.override = list(rows)
        ctx.source = "rows"
    rv = _review_once(spec, ctx, claim)
    views = [v for v in rv.views if not v.is_annotation]
    if ctx.source == "none":
        d = views[0].data if views else None
        ctx.source = ("inline values" if d and "values" in d else f"url {d['url']}" if d and "url" in d
                      else f"dataset {d['name']}" if d and "name" in d else "none")
    sv = str(spec.get("$schema") or "")
    notes = list(ctx.notes)
    if sv and "vega-lite" not in sv:
        notes.append(f"$schema is {sv}; this reviewer reads Vega-Lite (v5) specs.")
    elif sv and not re.search(r"/v5(\.\d+)*(\.\d+)?\.json$", sv):
        notes.append(f"$schema is {sv}; checks are written against Vega-Lite v5.")
    if not views:
        notes.append("No chart views found (no `mark` anywhere in the spec).")
    out: dict[str, Any] = {
        "schema": SCHEMA,
        "vizier_version": __version__,
        "input": {"path": str(path) if path else None, "data": ctx.source,
                  "rows": len(rv.main_rows) if rv.main_rows is not None else None,
                  "views": [{"path": v.path or "/", "mark": v.mark} for v in views]},
        "claim": claim,
        "summary": {s: sum(1 for f in rv.findings if f.severity == s) for s in ("high", "medium", "low")},
        "findings": [f.to_dict() for f in rv.findings],
        "alternatives": rv.alternatives(),
        "notes": notes,
    }
    out["summary"]["clean"] = out["summary"]["high"] == 0
    out["summary"]["total"] = len(rv.findings)
    if fix and any(f.patch for f in rv.findings):
        fixed, applied = fix_spec(spec, ctx, claim)
        after = _review_once(fixed, DataCtx(ctx.override, ctx.base_dir, ctx.datasets, [], ctx.source), claim)
        out["fixed_spec"] = fixed
        out["fixes_applied"] = applied
        out["remaining_after_fixes"] = [{"id": f.id, "severity": f.severity, "view": f.view or "/"} for f in after.findings]
    return out


def format_review(rep: dict[str, Any]) -> str:
    """A readable text report of a `vizier/spec-review/v1` result."""
    s = rep["summary"]
    inp = rep["input"]
    head = (f"{inp.get('path') or 'spec'}: {s['high']} high, {s['medium']} medium, {s['low']} low"
            f"  (data: {inp['data']}" + (f", {inp['rows']} rows" if inp.get("rows") is not None else "") + ")")
    lines = [head]
    if rep.get("claim"):
        lines.append(f"for: {rep['claim']}")
    lines.append("")
    if not rep["findings"]:
        lines.append("No findings: the spec passes vizier's spec-level checks.")
    for f in rep["findings"]:
        lines.append(f"{f['severity'].upper():<6} {f['id']}  [{f['view']}]")
        lines.append(f"       evidence: {f['evidence']}")
        lines.append(f"       why: {f['why']}")
        lines.append(f"       fix: {f['fix']}")
        if f.get("patch"):
            lines.append("       patch: " + json.dumps(f["patch"], ensure_ascii=False)[:600])
        if f.get("patch_note"):
            lines.append(f"       note: {f['patch_note']}")
        lines.append("")
    if rep.get("alternatives"):
        lines.append("vizier would draw instead:")
        for i, a in enumerate(rep["alternatives"], 1):
            lines.append(f"  {i}. {a['title']}" + (f" ({a['variant']})" if a.get("variant") else "") + f" — {a['reason']}")
            if a.get("show_args"):
                lines.append("     vizier show DATA " + " ".join(a["show_args"]))
        lines.append("")
    if rep.get("fixes_applied") is not None:
        ok = [a for a in rep["fixes_applied"] if a.get("applied")]
        rem = rep.get("remaining_after_fixes") or []
        lines.append(f"Applying the patches in turn: {len(ok)} applied; {len(rem)} finding(s) remain"
                     + (": " + ", ".join(sorted({r['id'] for r in rem})) if rem else "") + ".")
        lines.append("  (--write-fixed PATH writes the fixed spec; --json includes it as fixed_spec)")
    for n in rep.get("notes") or []:
        lines.append(f"note: {n}")
    return "\n".join(lines).rstrip()
