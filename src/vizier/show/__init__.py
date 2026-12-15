"""`vizier show` — someone asked to see their data; show them how.

Profile the table, rank the ways to show it (charts, and a sentence, a stat
tile or a table when one of those serves better), draw the best few from the
real rows, put the words on them, attach the honesty notes, check the drawn
SVG with vizier's own analyzers, and optionally build the chart in
Datawrapper. Works with no model and no network.

    from vizier.show import show
    result = show("table.csv", claim="Asthma is higher where diesel is", out_dir="out/")
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .. import __version__
from . import claim as CL
from . import compose as Cm
from . import datawrapper as DW
from . import notes as N
from . import render as R
from . import svg as S
from . import verify as V
from .profile import Profile, profile_table
from .rank import Option, rank_forms
from .table import Table, load_table

SPEC_SCHEMA = "vizier/show-spec/v1"

__all__ = ["show", "load_table", "profile_table", "rank_forms", "SPEC_SCHEMA"]


def _is_question(claim: str | None) -> bool:
    return CL.is_question(claim)


def _sentence_case(s: str) -> str:
    s = s.strip()
    return s[:1].upper() + s[1:] if s else s


def _lab(profile: Profile, c: Any) -> str:
    if isinstance(c, list):
        return ", ".join(_lab(profile, x) for x in c)
    p = profile.get(c) if isinstance(c, str) else None
    return p.label if p else str(c or "")


def _auto_title(profile: Profile, o: Option) -> str:
    r = o.roles
    f = o.form
    if o.transform:
        t = o.transform
        if t["kind"] in ("percent-change", "points-change") and r.get("series"):
            return f"{t['label']}, by {_lab(profile, r['series']).lower()}"
        if t["kind"] == "latest":
            return f"{_lab(profile, r['y'])} by {_lab(profile, r['x']).lower()}, {t['at']}"
        if t.get("label"):
            return t["label"]
    if f == "scatterplot":
        return f"{_lab(profile, r['y'])} against {_lab(profile, r['x']).lower()}"
    if f in ("histogram", "strip-plot"):
        return f"How {_lab(profile, r['x']).lower()} is distributed"
    if f in ("line-chart", "stacked-area", "slope-chart"):
        return f"{_lab(profile, r['y'])} over time"
    if f == "small-multiples":
        return f"{_lab(profile, r['y'])} by {_lab(profile, r.get('facet') or r.get('series') or r.get('x')).lower()}"
    if f == "heatmap":
        return f"{_lab(profile, r['value'])} by {_lab(profile, r['y']).lower()} and {_lab(profile, r['x']).lower()}"
    if f == "choropleth":
        return f"{_lab(profile, r['value'])}, mapped"
    if f in ("bar-chart", "stacked-bar", "dot-plot") and r.get("x") and r.get("y") and not str(r["x"]).startswith("__"):
        return f"{_lab(profile, r['y'])} by {_lab(profile, r['x']).lower()}"
    if f == "stat-tile":
        return _lab(profile, r.get("values") or r.get("value"))
    return o.title


def _source_line(table: Table, explicit: str | None) -> str:
    if explicit:
        return explicit
    pkg = table.package or {}
    srcs = pkg.get("sources") or []
    for res in pkg.get("resources") or []:
        srcs = srcs or res.get("sources") or []
    names = [s.get("title") or s.get("path") for s in srcs if isinstance(s, dict)]
    names = [n for n in names if n]
    if names:
        return "; ".join(names)
    return Path(table.source).name if table.source else ""


def _subtitle(table: Table, profile: Profile, o: Option, claim: str | None, explicit: str | None) -> str:
    if explicit:
        return explicit
    parts = []
    if claim and _is_question(claim):
        parts.append(_sentence_case(claim))
    r = o.roles
    t = o.transform or {}
    if t.get("kind") == "percent-change":
        parts.append(f"Percent change since {t['base']}; every line starts at zero, so slopes compare growth, not size.")
    elif t.get("kind") == "points-change":
        parts.append(f"Change in percentage points since {t['base']}: every line starts at zero.")
    elif t.get("kind") == "difference" and t.get("minuend"):
        parts.append(f"{t['minuend']} minus {t['subtrahend']}, each period.")
    elif t.get("kind") == "difference":
        parts.append(f"{t.get('label', 'The gap')}, per {_lab(profile, r.get('x')).lower()}, sorted.")
    elif t.get("kind") == "latest":
        parts.append(f"{t['at']}, sorted.")
    if o.form == "scatterplot":
        n = _n_plotted(table, [r.get("x"), r.get("y")])
        parts.append(f"Each dot is one row ({n:,} of {profile.n_rows:,} have both values)." if n < profile.n_rows
                     else f"Each dot is one row ({n:,} rows).")
    elif o.form == "strip-plot":
        n = _n_plotted(table, [r.get("x")])
        parts.append(f"Each dot is one row ({n:,} rows).")
    if o.form == "choropleth":
        parts.append(f"{profile.n_rows:,} areas, shaded by {_lab(profile, r['value']).lower()}.")
    seen = set()
    for c in (r.get("y"), r.get("value"), r.get("x")):
        p = profile.get(c) if isinstance(c, str) else None
        if p and p.description and p.role == "measure" and c not in seen and o.form not in ("sentence", "table"):
            seen.add(c)
            parts.append(f"{p.label}: {p.description.rstrip('.')}.")
    return " ".join(parts)


def _n_plotted(table: Table, cols: list) -> int:
    """Rows with a usable number in every one of `cols`."""
    from .profile import parse_number
    cs = [c for c in cols if isinstance(c, str)]
    return sum(1 for r in table.rows if all(parse_number(r.get(c)) is not None for c in cs))


def _checks(svg: str, ramp: list[str] | None = None) -> dict[str, Any]:
    """Run vizier's own artifact checks on the SVG it just drew.

    A figure colored by a sequential ramp is checked as an ordinal ramp (monotone
    lightness, visible steps); categorical colors are checked pairwise."""
    from ..analyze import color as C, extract as X, structure as St
    ex = X.extract(svg)
    out: dict[str, Any] = {"palette": ex.palette, "achromatic": ex.achromatic}
    if ramp:
        rep = C.validate_ordinal(ramp)
        out["ramp"] = ramp
        out["color_ok"] = rep.ok
        out["color_report"] = C.format_report(rep)
    elif ex.palette:
        rep = C.validate_categorical(ex.palette, pairs="all") if len(ex.palette) > 1 else None
        if rep is not None:
            out["color_ok"] = rep.ok
            out["color_report"] = C.format_report(rep)
    st = St.lint_svg(svg)["findings"]
    out["structure"] = st
    from ..analyze import honesty as Hn
    crit = Hn.critique_svg(svg)
    out["findings"] = [f for f in crit["findings"] if f["severity"] != "info"]
    out["chart_read_as"] = crit["chart"]["type"]
    bits = [f"{len(ramp)}-step ordinal ramp" if ramp else f"{len(ex.palette)} data color(s)"]
    if "color_ok" in out:
        what = "ramp" if ramp else "palette"
        bits.append(f"{what} passes the {'ordinal' if ramp else 'colorblind/contrast'} checks" if out["color_ok"]
                    else f"{what} has a FAIL in the color checks (see report)")
    bits.append("no structural findings" if not st else f"{len(st)} structural finding(s): " + "; ".join(f["check"] for f in st))
    fs = out["findings"]
    bits.append("no honesty/clarity findings" if not fs else
                f"{len(fs)} honesty/clarity finding(s): " + "; ".join(f"{f['id']} ({f['severity']})" for f in fs))
    try:
        import xml.etree.ElementTree as ET
        ET.fromstring(svg)
        bits.append("well-formed SVG")
        out["well_formed"] = True
    except ET.ParseError as e:  # pragma: no cover - would be a renderer bug
        bits.append(f"NOT well-formed: {e}")
        out["well_formed"] = False
    out["summary"] = ", ".join(bits)
    return out


def _dual_axis(profile: Profile, overrides: dict[str, Any]) -> tuple[str, str] | None:
    y = (overrides or {}).get("y")
    if not y or "," not in str(y):
        return None
    cols = [profile.get(c.strip()) for c in str(y).split(",") if c.strip()]
    cols = [c for c in cols if c is not None and c.role == "measure"]
    for i in range(len(cols)):
        for j in range(i + 1, len(cols)):
            if (cols[i].unit or "") != (cols[j].unit or ""):
                return cols[i].name, cols[j].name
    return None


_STATUS_FIX = {
    V.SUPPORTED: "Checked against the rows; the numbers are in the note. The claim keeps the headline.",
    V.NOT_SUPPORTED: "The headline no longer states the claim, and the subtitle says what the rows show instead. "
                     "Rewrite the claim, or check whether the data is the right data.",
    V.CANT_TELL: "Say what the claim compares, or add the column it needs; the note says what is missing.",
    V.QUESTION: "The question is answered from the rows in the note.",
}


def _claim_note(claim: str | None, v: V.Verdict | None) -> dict[str, Any] | None:
    """The verdict as an honesty note: supported, not supported, or can't tell — with the numbers."""
    if v is None:
        return None
    return {
        "check": "claim-support", "status": v.status,
        "severity": "info" if v.status in (V.SUPPORTED, V.QUESTION) else "warn",
        "misread": "A figure titled with a claim reads as proof of it, whether or not the rows bear it out.",
        "fix": _STATUS_FIX[v.status], "applied": True,
        "detail": v.line,
        # what goes on the figure: the subtitle already carries a refutation, so only the detail is repeated
        "figure": (" ".join(v.detail[:1]) if v.status == V.NOT_SUPPORTED else v.line),
    }


def _num_label(x) -> str:
    return str(int(x)) if isinstance(x, float) and x.is_integer() else str(x)


def _transform_note(o: Option) -> dict[str, Any]:
    t = o.transform or {}
    if t.get("parts"):
        return {"check": "claim-view", "severity": "info", "applied": True,
                "misread": "Parts of a whole hide the counts behind them.",
                "fix": "The raw table is offered beside it in the ranking.",
                "detail": f"Drawn as each row split into its {len(t['parts'])} parts, as percents of the row, "
                          f"with {' + '.join(t['numerator'])} totalled at the end of each bar."}
    if t.get("in_text"):
        return {"check": "claim-view", "severity": "info", "applied": True,
                "misread": "A computed change can hide the levels it came from.",
                "fix": "The sentence keeps both levels beside the change.",
                "detail": f"The sentence states the percent change since {t.get('base')}, computed from the rows."}
    what = {"percent-change": f"percent change since {t.get('base')} (each series indexed to its own start)",
            "points-change": f"change in percentage points since {t.get('base')}",
            "difference": f"the difference, {t.get('minuend')} minus {t.get('subtrahend')}",
            "latest": f"the {t.get('at')} values only, sorted",
            "share": "each value as a percent of the total"}.get(t.get("kind"), t.get("kind"))
    return {"check": "claim-view", "severity": "info", "applied": True,
            "misread": "A transformed view answers the claim's question but hides the raw levels.",
            "fix": "The untransformed view is offered beside it in the ranking.",
            "detail": f"Drawn as {what}, because of what the claim says."}


def _emphasize(ctx: R.Ctx, o: Option, emph: dict[str, Any] | None, table: Table) -> dict[str, Any] | None:
    """Put the claim's emphasis on this view if it draws the claimed column. Returns what was applied."""
    if not emph:
        return None
    col = emph["column"]
    roles = o.roles
    drawn = [roles.get(k) for k in ("series", "x", "facet", "label", "y")]
    if col == "__measures__":
        ys = roles.get("y") if isinstance(roles.get("y"), list) else []
        if len(ys) < 2 or o.form not in ("line-chart", "dot-plot"):
            return None
    elif col not in drawn:
        return None
    if o.form == "scatterplot":
        keys = set(emph["keys"])
        ctx.highlight = {i for i, v in enumerate(table.column(col)) if v in keys}
        return {"column": col, "keys": emph["keys"], "how": "ringed and labelled"} if ctx.highlight else None
    if o.form in ("bar-chart", "stacked-bar") and roles.get("series") == col and o.variant in ("grouped",):
        return None  # color already codes the series in a legend
    if o.form == "dot-plot" and isinstance(roles.get("y"), list):
        roles_ok = roles.get("x") == col
        if not roles_ok:
            return None
    ctx.emphasis = dict(emph["colors"])
    callouts = dict(emph.get("callouts") or {})
    if o.transform and o.transform.get("kind") in ("percent-change", "points-change") and emph.get("callouts_change"):
        callouts.update(emph["callouts_change"])
    if o.transform and o.transform.get("kind") == "share":
        callouts = {k: v for k, v in callouts.items() if "of the total" not in v}
    ctx.callouts = callouts
    return {"column": col, "keys": emph["keys"], "colors": emph["colors"], "muted": emph["muted"],
            "callouts": {k: v for k, v in callouts.items() if k in emph["keys"] or k == "__gap__"}}


def _pick(options: list[Option], top: int) -> list[Option]:
    drawable = [o for o in options if o.drawable]
    pick = drawable[:top]
    charts = [o for o in drawable if o.is_chart]
    if charts and not any(o.is_chart for o in pick):
        pick = pick[: max(0, top - 1)] + [charts[0]]
    return pick


def show(
    source: str | Path | Table,
    *,
    claim: str | None = None,
    overrides: dict[str, Any] | None = None,
    out_dir: str | Path | None = None,
    top: int = 3,
    caveats: list[dict[str, str]] | str | Path | None = None,
    geometry: str | Path | dict | None = None,
    geo_key: str | None = None,
    zero: bool = False,
    width: int = 680,
    title: str | None = None,
    subtitle: str | None = None,
    source_line: str | None = None,
    annotations: dict[str, str] | None = None,
    datawrapper: bool = False,
    publish: bool = False,
    dw_client: DW.DatawrapperClient | None = None,
    datapackage: str | Path | None = None,
    bar_top: int = 15,
) -> dict[str, Any]:
    """Profile, rank, render and annotate. Returns the `vizier/show-spec/v1` dict."""
    table = source if isinstance(source, Table) else load_table(source, datapackage=datapackage)
    profile = profile_table(table)
    gj = None
    if geometry is not None:
        gj = geometry if isinstance(geometry, dict) else json.loads(Path(geometry).read_text())
    overrides = {k: v for k, v in (overrides or {}).items() if v}
    parsed = CL.parse(claim, table, profile) if claim else None
    if parsed is not None and V.name_melted_measure(parsed, table):
        # the melt's `value` column now carries the claim's word for it: read the claim against that
        profile = profile_table(table)
        parsed = CL.parse(claim, table, profile)
    options, fields = rank_forms(profile, claim, overrides=overrides,
                                 geometry_available=(profile.geometry is not None or gj is not None),
                                 prefer_dims=[parsed.entity_column or parsed.answer_dim]
                                 if parsed and (parsed.entity_column or parsed.answer_dim)
                                 and not overrides.get("series") and not overrides.get("x") else None,
                                 prefer_measures=parsed.measures if parsed and not parsed.measure_inferred
                                 and not overrides.get("y") else None,
                                 claim_kind=parsed.kind if parsed and parsed.kind else None)
    if gj is not None:
        for o in options:
            if o.form == "choropleth":
                o.drawable = True
                o.needs = None
                o.roles["geometry"] = "__geojson__"
                o.roles.setdefault("key", geo_key)
        options.sort(key=lambda o: (not o.drawable, -o.score))
        for i, o in enumerate(options, 1):
            o.rank = i
    cav = N.load_caveats(caveats) if isinstance(caveats, (str, Path)) else list(caveats or [])
    dual = _dual_axis(profile, overrides)
    if dual and fields.time is not None:
        # Never two y-axes: the second measure gets a figure of its own.
        second = profile.get(dual[1])
        base = next((o for o in options if o.form == "line-chart"), None)
        if base is not None and second is not None:
            extra = Option(form="line-chart", title=base.title, score=base.score - 0.5,
                           reason=f"{second.label} in its own figure, on its own axis — not a second y-axis.",
                           roles={**base.roles, "y": second.name}, shows=base.shows, hides=base.hides,
                           mistakes=list(base.mistakes), variant="second-measure")
            base.roles["y"] = dual[0]
            options.insert(options.index(base) + 1, extra)
            for i, o in enumerate(options, 1):
                o.rank = i

    # The claim: read it, check it against the rows, and add the view that shows it on its own terms.
    verdict = V.verify(parsed, table, profile, fields)
    derived: dict[int, tuple[Table, Profile]] = {}
    for o, dt in V.claim_views(parsed, verdict, table, profile, fields, options):
        options.append(o)
        if dt is not table:
            derived[id(o)] = (dt, profile_table(dt))
    two_periods = fields.time is not None and len({v for v in table.column(fields.time.name) if v is not None}) == 2
    if verdict is not None and verdict.kind in ("growth", "trend") and verdict.window and verdict.metric != "percentage points" \
            and (two_periods or (verdict.metric == "percent" and len(verdict.values) == 2)):
        # the sentence computes the change between the two periods: say so in the spec
        for o in options:
            if o.form == "sentence" and o.transform is None:
                o.transform = {"kind": "percent-change", "base": _num_label(verdict.window[0]),
                               "measure": verdict.measure, "in_text": True}
    if parsed is not None and parsed.kind:
        options.sort(key=lambda o: (not o.drawable, -o.score))
        for i, o in enumerate(options, 1):
            o.rank = i
    emph = V.emphasis(parsed, verdict)
    if emph:
        pal = R.G.suggest_palette(len(emph["keys"]))["palette"]
        emph["colors"] = {k: pal[i] for i, k in enumerate(emph["keys"])}
        emph["muted"] = S.MUTE
    claim_note = _claim_note(claim, verdict)
    small_base = V.base_note(parsed, verdict, table, profile)

    picked = _pick(options, top)
    out = Path(out_dir) if out_dir else None
    if out:
        out.mkdir(parents=True, exist_ok=True)

    svgs: dict[int, str] = {}
    sentences: dict[int, str] = {}
    tables: dict[int, str] = {}
    entries: list[dict[str, Any]] = []
    words_by_rank: dict[int, S.Words] = {}
    primary = fields.measures[0].name if fields.measures else None

    for o in options:
        e = o.to_dict()
        e["rendered"] = o in picked
        t, why = DW.dw_type(o)
        e["datawrapper"] = {"type": t, "why": why}
        entries.append(e)
        if o not in picked:
            continue
        i = o.rank - 1
        otable, oprofile = derived.get(id(o), (table, profile))
        refuted = verdict is not None and verdict.status == V.NOT_SUPPORTED
        words = S.Words(
            # A claim the rows don't bear out is not printed as the headline.
            title=title or (_sentence_case(claim) if claim and not _is_question(claim) and not refuted
                            else _sentence_case(_auto_title(oprofile, o))),
            subtitle=_subtitle(otable, oprofile, o, claim, subtitle),
            source=_source_line(table, source_line),
            annotations=dict(annotations or {}),
        )
        if refuted:
            words.flag = "Claim not supported by these rows"
            if not subtitle:
                rest = verdict.summary.split(": ", 1)[-1]
                words.subtitle = (f"“{claim.strip()}”: {rest} " + words.subtitle).strip()
        if o.form in ("bar-chart", "dot-plot", "strip-plot") and isinstance(o.roles.get("y"), str) and o.variant not in ("time",):
            ycol = o.roles["y"] if o.form != "strip-plot" else o.roles["x"]
            p = oprofile.get(ycol)
            if p:
                words.x_label = f"{p.label}{S.unit_suffix(p.unit)}"
        e["words"] = None
        if o.form == "sentence":
            sentences[i] = Cm.sentence(table, profile, o,
                                       focus=(emph["column"], list(emph["keys"])) if emph else None)
            e["text"] = sentences[i]
            e["notes"] = ([claim_note] if claim_note else []) + ([small_base] if small_base else [])
        elif o.form == "table":
            tables[i] = Cm.table_html(table, profile, sort_by=primary)
            e["notes"] = N.honesty_notes(profile, fields, o, applied=[])
            e["notes"] = ([claim_note] if claim_note else []) + ([small_base] if small_base else []) + \
                [n for n in e["notes"] if n["check"] in ("suppressed-values", "rate-without-denominator")]
        else:
            ctx = R.Ctx(table=otable, profile=oprofile, option=o, words=words, width=width, zero=zero,
                        geojson=gj, geo_key=geo_key, top=bar_top)
            ctx.signed = bool(o.transform and o.transform.get("signed"))
            if o.transform and o.transform.get("kind") == "difference":
                ctx.zero = True   # a gap is read against zero
                if emph and emph.get("callouts", {}).get("__gap__"):
                    ctx.callouts = {"__gap__": emph["callouts"]["__gap__"]}
                    e["emphasis"] = {"callouts": dict(ctx.callouts)}
            used = _emphasize(ctx, o, emph, otable)
            if used:
                e["emphasis"] = used
            body, h = R.RENDERERS[o.form](ctx)
            notes = N.honesty_notes(oprofile, fields, o, applied=ctx.applied,
                                    dual_axis=dual if o.form == "line-chart" else None)
            if o.transform:
                notes.insert(0, _transform_note(o))
            if small_base:
                notes.insert(0, small_base)
            if claim_note:
                notes.insert(0, claim_note)
            if any(n["check"] == "small-sample" for n in notes):
                k = next(n for n in notes if n["check"] == "small-sample")["detail"]
                words.subtitle = (words.subtitle + " " if words.subtitle else "") + k.replace(" is stated on the figure.", "") + "."
            words.notes = N.figure_notes(notes, cav)
            svg = S.frame(body, h, words, width=width, aria=R._aria(ctx), form=o.form)
            svgs[i] = svg
            e["notes"] = notes
            e["colors"] = {k: v for k, v in ctx.colors.items()}
            if ctx.palette_advice:
                e["palette_advice"] = ctx.palette_advice
            e["checks"] = _checks(svg, ctx.ramp or None)
        if o.form in ("sentence", "table") and cav:
            e.setdefault("notes", [])
        e["words"] = {"title": words.title, "subtitle": words.subtitle, "flag": words.flag, "x_label": words.x_label,
                      "y_label": words.y_label, "source": words.source, "notes": words.notes,
                      "annotations": words.annotations}
        words_by_rank[o.rank] = words
        if out:
            files = {}
            stem = f"{o.rank:02d}-{o.form}" + (f"-{o.variant}" if o.variant else "")
            if i in svgs:
                (out / f"{stem}.svg").write_text(svgs[i], encoding="utf-8")
                files["svg"] = f"{stem}.svg"
            if i in sentences:
                (out / f"{stem}.txt").write_text(sentences[i] + "\n", encoding="utf-8")
                files["text"] = f"{stem}.txt"
            if i in tables:
                (out / f"{stem}.csv").write_text(table.to_csv([c.name for c in profile.columns if c.role != "geometry"]), encoding="utf-8")
                files["csv"] = f"{stem}.csv"
            e["files"] = files

    result: dict[str, Any] = {
        "schema": SPEC_SCHEMA,
        "vizier_version": __version__,
        "source": {"path": table.source, "name": table.name, "rows": len(table),
                   "datapackage": bool(table.package),
                   **({"reshape": table.reshape} if table.reshape else {})},
        "claim": claim,
        "claim_parse": parsed.to_dict() if parsed else None,
        "verification": verdict.to_dict() if verdict else None,
        "emphasis": emph,
        "fields": fields.names(),
        "profile": profile.to_dict(),
        "chosen": next((e["rank"] for e in entries if e["rendered"]), 1),
        "options": entries,
        "caveats": cav,
    }

    if datawrapper:
        result["datawrapper"] = _datawrapper(table, profile, options, picked, words_by_rank, publish, dw_client, bar_top,
                                             derived)

    if out:
        result["files"] = {"html": "index.html", "spec": "spec.json"}
        html = Cm.page(result, svgs=svgs, sentences=sentences, tables=tables,
                       data_table=Cm.table_html(table, profile, sort_by=primary), profile=profile)
        (out / "index.html").write_text(html, encoding="utf-8")
        (out / "spec.json").write_text(json.dumps(result, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        result["out_dir"] = str(out)
    return result


def _datawrapper(table, profile, options, picked, words_by_rank, publish, client, bar_top, derived=None) -> dict[str, Any]:
    chosen = None
    skipped = []
    for o in picked + [x for x in options if x not in picked and x.drawable]:
        t, why = DW.dw_type(o)
        if t:
            chosen = o
            break
        skipped.append({"form": o.form, "why": why})
    if chosen is None:
        return {"sent": False, "why": "None of the ranked forms has a Datawrapper equivalent.", "skipped": skipped}
    words = words_by_rank.get(chosen.rank) or S.Words(title=chosen.title, source=_source_line(table, None))
    table, profile = (derived or {}).get(id(chosen), (table, profile))
    plan = DW.build_requests(table, profile, chosen, words, publish=publish, top=bar_top)
    out = {"form": chosen.form, "variant": chosen.variant, "type": plan.get("type"), "why": plan.get("why"),
           "skipped": skipped, "requests": plan["requests"]}
    token = client.token if client else DW.token_from_env()
    if not token:
        out["sent"] = False
        out["dry_run"] = True
        out["message"] = ("DATAWRAPPER_API_TOKEN is not set, so nothing was sent. These are the exact requests "
                          "vizier would make (plus an Authorization: Bearer header).")
        return out
    cl = client or DW.DatawrapperClient(token=token)
    out.update(cl.run(plan))
    out["sent"] = True
    out["dry_run"] = False
    return out
