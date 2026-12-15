"""The non-chart forms and the page: sentences, tables, and the offline HTML."""

from __future__ import annotations


from html import escape
from statistics import median
from typing import Any

from . import svg as S
from .profile import Profile, parse_number, parse_time
from .rank import Option
from .table import Table


def _v(table: Table, col: str, i: int) -> float | None:
    return parse_number(table.rows[i].get(col))


def _label(profile: Profile, col: str) -> str:
    p = profile.get(col)
    return p.label if p else col


def _unit(profile: Profile, col: str) -> str | None:
    p = profile.get(col)
    return p.unit if p else None


def _diff_phrase(a: float, b: float, unit: str | None) -> str:
    d = b - a
    word = "higher" if d > 0 else "lower"
    if d == 0:
        return "the same"
    head = f"{S.fmt(abs(d), unit if unit != '%' else None)}{' percentage points' if unit == '%' else ''} {word}"
    if a not in (0, None) and unit != "%":
        return f"{head} ({abs(d) / abs(a) * 100:.0f}%)"
    return head


def _change_phrase(a: float, b: float, unit: str | None) -> str:
    """"down 74 (18%)", "up 2.5 percentage points": the change between two levels."""
    d = b - a
    head = f"{'up' if d > 0 else 'down'} {S.fmt(abs(d), unit if unit != '%' else None)}"
    if unit == "%":
        return head + " percentage points"
    return head + (f" ({abs(d) / abs(a) * 100:.0f}%)" if a else "")


def sentence(table: Table, profile: Profile, option: Option,
             focus: tuple[str, list[str]] | None = None) -> str:
    """Write the sentence the ranking offered. Plain, exact, with units.

    Every number belongs to the series it is said of: with a series column the
    sentence describes the claimed series (`focus`: column, values), or without
    one the leader and the last, never a start from one series and an end from
    another. Rows that share a period with no series to tell them apart are
    averaged, and the sentence says so."""
    s = _sentence(table, profile, option, focus)
    return s[:1].upper() + s[1:] if s else s


def _series_col(table: Table, profile: Profile, tcol: str, col: str) -> str | None:
    """The column that tells apart rows sharing a period: the one the ranking named, else the
    category column with the fewest values that makes (period, value) unique."""
    keys = [table.rows[i].get(tcol) for i in range(len(table)) if _v(table, col, i) is not None]
    if len(set(keys)) == len(keys):
        return None
    best = None
    for c in profile.columns:
        if c.name in (tcol, col) or c.role not in ("dimension", "geography", "label", "identifier") \
                or c.geo in ("lat", "lon") or c.n_distinct < 2:
            continue
        pairs = [(table.rows[i].get(tcol), table.rows[i].get(c.name)) for i in range(len(table))
                 if _v(table, col, i) is not None]
        if len(set(pairs)) == len(pairs) and (best is None or c.n_distinct < best.n_distinct):
            best = c
    return best.name if best else None


def _points(table: Table, tcol: str, col: str, rows) -> list[tuple[float, float]]:
    pts = []
    for i in rows:
        t = parse_time(table.rows[i].get(tcol), year_ok=True)
        tv = t[0] if t else parse_number(table.rows[i].get(tcol))
        v = _v(table, col, i)
        if tv is not None and v is not None:
            pts.append((tv, v))
    return sorted(pts)


def _change_clause(pts: list[tuple[float, float]], unit: str | None, gran: str | None) -> tuple[str, str]:
    """(verb, "from A in t0 to B in t1, up …, peaking at …") for one series' own points."""
    (t0, a), (t1, b) = pts[0], pts[-1]
    verb = "rose" if b > a else ("fell" if b < a else "held")
    s = f"from {S.fmt(a, unit)} in {S.fmt_time(t0, gran)} to {S.fmt(b, unit)} in {S.fmt_time(t1, gran)}"
    if verb != "held":
        s += f", {_change_phrase(a, b, unit)}"
    if len(pts) > 2:
        tm, vm = max(pts, key=lambda p: p[1])
        if tm not in (t0, t1):
            s += f", peaking at {S.fmt(vm, unit)} in {S.fmt_time(tm, gran)}"
    return verb, s


def _ordinal(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def _plural(label: str) -> str:
    w = label.strip().lower() or "series"
    if w.endswith("y") and not w.endswith(("ay", "ey", "oy")):
        return w[:-1] + "ies"
    return w + ("es" if w.endswith(("s", "x", "ch", "sh")) else "s")


def _series_sentence(table: Table, profile: Profile, col: str, tcol: str, scol: str,
                     focus: tuple[str, list[str]] | None) -> str:
    unit = _unit(profile, col)
    gran = profile.get(tcol).display_granularity if profile.get(tcol) else None
    rows: dict[str, list[int]] = {}
    for i in range(len(table)):
        g = table.rows[i].get(scol)
        if g is not None:
            rows.setdefault(g, []).append(i)
    by = {g: _points(table, tcol, col, ix) for g, ix in rows.items()}
    by = {g: p for g, p in by.items() if len(p) >= 2}
    if not by:
        return ""
    t_last = max(p[-1][0] for p in by.values())
    at_last = {g: p[-1][1] for g, p in by.items() if p[-1][0] == t_last}
    order = sorted(at_last, key=lambda g: -at_last[g])
    keys = [k for k in (focus[1] if focus and focus[0] == scol else []) if k in by][:2]
    if not keys:
        keys = [order[0]] + ([order[-1]] if len(order) > 1 else []) if order else [next(iter(by))]
    noun = _plural(_label(profile, scol))
    n = len(at_last)

    def rank_of(g: str) -> str:
        if g not in at_last or n < 2:
            return ""
        r = 1 + sum(1 for x in at_last.values() if x > at_last[g])
        lo = 1 + sum(1 for x in at_last.values() if x < at_last[g])
        place = "the highest" if r == 1 else ("the lowest" if lo == 1 else f"the {_ordinal(r)} highest")
        of = f"{n} {noun}" if n == len(by) else f"the {n} {noun} with a value"
        return f", {place} of {of} in {S.fmt_time(t_last, gran)},"

    clauses = []
    for k, g in enumerate(keys):
        verb, rest = _change_clause(by[g], unit, gran)
        subject = "it"
        if k == 0:
            subject = _label(profile, col)
            subject = subject[:1].lower() + subject[1:] if not subject[:2].isupper() else subject
        clauses.append(f"in {g}{rank_of(g)} {subject} {verb} {rest}")
    return "; ".join(clauses) + "."


def _sentence(table: Table, profile: Profile, option: Option,
              focus: tuple[str, list[str]] | None = None) -> str:
    r = option.roles
    vals = r.get("values") or []
    n = len(table)
    if r.get("by") and vals:
        col, by = vals[0], r["by"]
        unit = _unit(profile, col)
        items = [(table.rows[i].get(by), _v(table, col, i)) for i in range(n)]
        if len(items) == 2 and all(v is not None for _, v in items):
            (k1, a), (k2, b) = items
            return (f"{_label(profile, col)} is {S.fmt(a, unit)} for {k1} and {S.fmt(b, unit)} for {k2} — "
                    f"{k2} is {_diff_phrase(a, b, unit)}.")
    if r.get("time") and vals:
        col, tcol = vals[0], r["time"]
        unit = _unit(profile, col)
        gran = profile.get(tcol).display_granularity if profile.get(tcol) else None
        scol = r.get("series") or _series_col(table, profile, tcol, col)
        if scol:
            s = _series_sentence(table, profile, col, tcol, scol, focus)
            if s:
                return s
        pts = _points(table, tcol, col, range(n))
        label = _label(profile, col)
        if len({t for t, _ in pts}) < len(pts):
            # several rows per period and nothing to tell them apart: average, and say so
            acc: dict[float, list[float]] = {}
            for t, v in pts:
                acc.setdefault(t, []).append(v)
            k = max(len(v) for v in acc.values())
            pts = sorted((t, sum(v) / len(v)) for t, v in acc.items())
            label = f"{label}, averaged across the {k} rows in each period,"
        if len(pts) >= 2:
            verb, rest = _change_clause(pts, unit, gran)
            return f"{label} {verb} {rest}."
    if n == 1 and vals:
        parts = [f"{_label(profile, c)} is {S.fmt(_v(table, c, 0), _unit(profile, c))}" for c in vals]
        if len(parts) == 2:
            a, b = (_v(table, c, 0) for c in vals)
            same_unit = _unit(profile, vals[0]) == _unit(profile, vals[1])
            tail = ""
            if same_unit and a is not None and b is not None:
                tail = f" — the second is {_diff_phrase(a, b, _unit(profile, vals[0]))}"
            return f"{parts[0]}; {parts[1][0].lower() + parts[1][1:]}{tail}."
        return "; ".join(parts) + "."
    if vals:
        col = vals[0]
        unit = _unit(profile, col)
        keyed = [c.name for c in profile.columns if c.role in ("label", "dimension", "identifier", "geography", "time")
                 and c.geo not in ("lat", "lon")]
        label_col = next((c.name for c in profile.columns if c.role in ("label", "dimension", "identifier")), None)
        # a row is named by enough of its keys to be that row: "(Downtown, 2019)", not "(Downtown)"
        name_cols = [label_col] if label_col else []
        if label_col and len({table.rows[i].get(label_col) for i in range(n)}) < n:
            name_cols += [c for c in keyed if c != label_col][:2]

        def _name(i):
            parts = [table.rows[i].get(c) for c in name_cols]
            return ", ".join(p for p in parts if p) or None

        pts = [(_name(i), _v(table, col, i)) for i in range(n)]
        pts = [(k, v) for k, v in pts if v is not None]
        if not pts:
            return f"No usable values of {_label(profile, col)}."
        lo = min(pts, key=lambda p: p[1])
        hi = max(pts, key=lambda p: p[1])
        md = median(v for _, v in pts)
        name = lambda p: f" ({p[0]})" if p[0] else ""  # noqa: E731
        return (f"Across {len(pts)} rows, {_label(profile, col).lower()} ranges from {S.fmt(lo[1], unit)}{name(lo)} "
                f"to {S.fmt(hi[1], unit)}{name(hi)}, with a median of {S.fmt(md, unit)}.")
    return ""


def table_html(table: Table, profile: Profile, *, sort_by: str | None = None, limit: int = 200) -> str:
    cols = [c for c in profile.columns if c.role != "geometry"]
    idx = list(range(len(table)))
    if sort_by:
        idx.sort(key=lambda i: (_v(table, sort_by, i) is None, -(_v(table, sort_by, i) or 0)))
    head = "".join(
        f'<th class="{"num" if c.role == "measure" else ""}">{escape(c.label)}'
        f'{escape(S.unit_suffix(c.unit)) if c.unit else ""}</th>' for c in cols)
    body = []
    for i in idx[:limit]:
        tds = []
        for c in cols:
            raw = table.rows[i].get(c.name)
            st = table.state_of(c.name, i)
            if raw is None:
                tds.append(f'<td class="{"num" if c.role == "measure" else ""} gap">{escape(st or "–")}</td>')
            elif c.role == "measure":
                tds.append(f'<td class="num">{escape(S.fmt(parse_number(raw), None))}</td>')
            else:
                tds.append(f"<td>{escape(raw)}</td>")
        body.append("<tr>" + "".join(tds) + "</tr>")
    more = f'<p class="muted">Showing {limit} of {len(table)} rows.</p>' if len(table) > limit else ""
    return f'<div class="tbl"><table><thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table></div>{more}'


CSS = """
:root{--ink:#1a1a19;--ink2:#5f5e5a;--muted:#8a8984;--rule:#e6e5e0;--surface:#fcfcfb;--tint:#f3f2ee;--accent:#2a78d6}
*{box-sizing:border-box}body{margin:0;background:var(--surface);color:var(--ink);font:15px/1.5 system-ui,-apple-system,'Segoe UI',Roboto,Arial,sans-serif}
main{max-width:760px;margin:0 auto;padding:32px 20px 80px}h1{font-size:24px;margin:0 0 4px}h2{font-size:18px;margin:40px 0 8px;padding-top:16px;border-top:1px solid var(--rule)}
h3{font-size:15px;margin:20px 0 6px}.muted{color:var(--muted)}.lede{color:var(--ink2);margin:0 0 20px}
figure{margin:12px 0 8px}figure svg{max-width:100%;height:auto;display:block}
.rank{display:inline-block;min-width:1.6em;padding:0 6px;border-radius:10px;background:var(--tint);color:var(--ink2);font-size:13px;text-align:center;margin-right:6px}
.why{margin:4px 0 8px}.tradeoffs{display:grid;grid-template-columns:7em 1fr;gap:2px 12px;font-size:14px;color:var(--ink2);margin:6px 0}
.tradeoffs dt{color:var(--muted)}.tradeoffs dd{margin:0}
.sentence{font-size:20px;line-height:1.4;padding:16px 20px;background:var(--tint);border-radius:6px;margin:10px 0}
.verdict{font-size:15px;padding:10px 14px;border-left:4px solid #2a78d6;background:#f3f6fb}.verdict.not-supported{border-color:#c2410c;background:#fbf3ee}.verdict.cant-tell{border-color:#8a8984;background:#f4f4f1}
.notes{font-size:14px;padding-left:18px}.notes li{margin:4px 0}.tag{font-size:11px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted);margin-right:4px}
.applied{color:#1d6b3f}.files{font-size:13px;color:var(--muted)}.files a{color:var(--ink2)}
.tbl{overflow-x:auto;max-height:480px;overflow-y:auto;border:1px solid var(--rule);border-radius:4px}
table{border-collapse:collapse;font-size:13px;width:100%}th,td{padding:4px 8px;border-bottom:1px solid var(--rule);text-align:left;white-space:nowrap}
th{position:sticky;top:0;background:var(--surface);font-weight:600}td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}td.gap{color:var(--muted);font-style:italic}
details{margin:8px 0}summary{cursor:pointer;color:var(--ink2)}code{font-size:13px;background:var(--tint);padding:1px 4px;border-radius:3px}
"""


def _tradeoffs(o: dict[str, Any]) -> str:
    rows = []
    if o.get("shows"):
        rows.append(f"<dt>Shows well</dt><dd>{escape(o['shows'])}</dd>")
    if o.get("hides"):
        rows.append(f"<dt>Hides</dt><dd>{escape(o['hides'])}</dd>")
    for i, m in enumerate(o.get("mistakes") or []):
        rows.append(f"<dt>{'Common mistakes' if i == 0 else ''}</dt><dd>{escape(m)}</dd>")
    return f'<dl class="tradeoffs">{"".join(rows)}</dl>'


def _notes_html(notes: list[dict[str, Any]]) -> str:
    if not notes:
        return ""
    items = []
    for n in notes:
        tag = '<span class="tag applied">applied</span>' if n.get("applied") else f'<span class="tag">{escape(n.get("severity", ""))}</span>'
        detail = f" <em>{escape(n['detail'])}</em>" if n.get("detail") else ""
        items.append(f"<li>{tag}<strong>{escape(n['check'])}</strong> — could be misread: {escape(n['misread'])} "
                     f"Fix: {escape(n['fix'])}{detail}</li>")
    return f'<h3>Honesty notes</h3><ul class="notes">{"".join(items)}</ul>'


def page(result: dict[str, Any], *, svgs: dict[int, str], sentences: dict[int, str], tables: dict[int, str],
         data_table: str, profile: Profile) -> str:
    """A single offline HTML page: best option first, then the others, then the ranking."""
    opts = result["options"]
    claim = result.get("claim")
    out = [f"<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
           f"<title>{escape(result['source']['name'])} — vizier show</title><style>{CSS}</style></head><body><main>",
           f"<h1>How to show {escape(result['source']['name'])}</h1>",
           f"<p class=lede>{result['source']['rows']} rows · {len(profile.columns)} columns"
           + (f" · for: <em>{escape(claim)}</em>" if claim else "") + "</p>"]
    ver = result.get("verification")
    if ver:
        label = {"supported": "Supported", "not-supported": "Not supported", "cant-tell": "Can't tell",
                 "question": "Answer"}.get(ver["status"], ver["status"])
        out.append(f"<p class='verdict {escape(ver['status'])}'><strong>Claim check — {escape(label)}.</strong> "
                   f"{escape(' '.join([ver['summary']] + list(ver.get('detail') or [])))}</p>")
    rendered = [o for o in opts if o.get("rendered")]
    for k, o in enumerate(rendered):
        i = o["rank"] - 1
        if k == 0:
            out.append("<h2>Best first</h2>")
        elif k == 1:
            out.append("<h2>Other ways to show it</h2>")
        out.append(f"<h3><span class=rank>{o['rank']}</span>{escape(o['title'])}</h3>")
        out.append(f"<p class=why>{escape(o['reason'])}</p>")
        if i in svgs:
            out.append(f"<figure>{svgs[i]}</figure>")
        if i in sentences:
            out.append(f"<p class=sentence>{escape(sentences[i])}</p>")
        if i in tables:
            out.append(tables[i])
        out.append(_tradeoffs(o))
        out.append(_notes_html(o.get("notes") or []))
        files = o.get("files") or {}
        if files:
            out.append("<p class=files>" + " · ".join(f'<a href="{escape(v)}">{escape(v)}</a>' for v in files.values()) + "</p>")
        if o.get("checks") and o["checks"].get("summary"):
            out.append(f"<p class=files>Checks on the drawn SVG: {escape(o['checks']['summary'])}</p>")
    out.append("<h2>The full ranking</h2><table><thead><tr><th>#</th><th>Form</th><th>Why</th></tr></thead><tbody>")
    for o in opts:
        why = o["reason"] + (f" Needs: {o['needs']}" if o.get("needs") else "")
        out.append(f"<tr><td>{o['rank']}</td><td>{escape(o['title'])}{'' if o.get('drawable', True) else ' <span class=muted>(not drawable yet)</span>'}</td>"
                   f"<td style='white-space:normal'>{escape(why)}</td></tr>")
    out.append("</tbody></table>")
    out.append("<h2>What's in the table</h2><table><thead><tr><th>Column</th><th>Kind</th><th>Role</th><th>Range / values</th><th>Missing</th></tr></thead><tbody>")
    for c in profile.columns:
        rng = (f"{S.fmt(c.min, c.unit)} – {S.fmt(c.max, c.unit)}" if c.min is not None and c.role == "measure"
               else (f"{c.n_distinct} distinct" + (f" · {c.granularity}" if c.granularity else "") + (f" · {c.geo}" if c.geo else "")))
        miss = str(c.n_missing) + (f" ({c.n_suppressed} suppressed / not collected)" if c.n_suppressed else "")
        out.append(f"<tr><td>{escape(c.label)}</td><td>{c.kind}</td><td>{c.role}</td><td style='white-space:normal'>{escape(rng)}</td><td>{escape(miss)}</td></tr>")
    out.append("</tbody></table>")
    for note in profile.notes:
        out.append(f"<p class=muted>{escape(note)}</p>")
    out.append(f"<details><summary>The data</summary>{data_table}</details>")
    out.append(f"<p class=muted>Made by vizier {escape(result.get('vizier_version', ''))} · works offline, no scripts.</p>")
    out.append("</main></body></html>")
    return "\n".join(out)
