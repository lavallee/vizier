"""Normalise a loaded table before it is profiled. Deterministic, no model.

Two things a profiler can't do one cell at a time:

- **Day-first dates.** `03/04/2020` is March 4 in the US and 3 April almost
  everywhere else. The column decides: if any first field is above 12 (and no
  second field is), the column is day-first, and every cell is rewritten as
  an ISO date (`2020-04-03`) so every later reader agrees. If no field is above
  12 the column is ambiguous; it is read month-first and a note says so.
- **Time in the columns.** A table whose headers are periods (`2019`, `2020`
  … or `FY2020` … or `2020Q1` …) holding numbers is the wide layout of a time
  series. It is melted to long form — the other columns, then one period column
  and one `value` column — so a line or slope chart can be drawn. The reshape is
  recorded on `table.reshape` and in `table.notes`.
"""

from __future__ import annotations

import re

from .profile import parse_number, parse_time
from .table import FieldMeta, Table

_SLASHED = re.compile(r"^(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})$")
_ID_LIKE = re.compile(r"(^|[_\s.-])(id|key|code|fips|geoid|zip|zcta|uuid)([_\s.-]|$)|_id$|^id$", re.I)
_FY_HEADER = re.compile(r"^\s*FY", re.I)

#: Wide tables bigger than this (cells after melting) are left as they are.
MAX_MELT_CELLS = 500_000


def tidy(table: Table) -> Table:
    """Day-first dates to ISO, then wide time columns to long. Returns a Table
    (the same object when nothing changed)."""
    _dayfirst_dates(table)
    return _melt_wide_time(table)


# ---------------------------------------------------------------- dates

def _dayfirst_dates(table: Table) -> None:
    for c in table.columns:
        vals = [v for v in table.column(c) if v is not None]
        if not vals:
            continue
        ms = [_SLASHED.match(v) for v in vals]
        if sum(m is not None for m in ms) < 0.95 * len(vals):
            continue
        firsts = [int(m.group(1)) for m in ms if m]
        seconds = [int(m.group(2)) for m in ms if m]
        day_first = any(a > 12 for a in firsts)
        month_first = any(b > 12 for b in seconds)
        if day_first and month_first:
            table.notes.append(f"{c}: some dates only make sense day-first and some only month-first; "
                               "they are left as text.")
            continue
        if not day_first:
            if not month_first and any(a != b for a, b in zip(firsts, seconds)):
                table.notes.append(f"{c}: dates like {vals[0]} could be day/month or month/day; read as "
                                   "month/day/year (US). Write them as YYYY-MM-DD to be sure.")
            continue
        for r in table.rows:
            v = r.get(c)
            m = _SLASHED.match(v) if v is not None else None
            if m:
                r[c] = f"{int(m.group(3)):04d}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
        table.notes.append(f"{c}: dates read day-first (DD/MM/YYYY), since a first field is above 12; "
                           "rewritten as YYYY-MM-DD.")


# ---------------------------------------------------------------- wide → long

_STEM_PERIOD = re.compile(r"^(?P<stem>[A-Za-z][\w .-]*?)[_\s.-]+(?P<period>(?:fy|cy)?\s?\d{4}(?:\s?[-_]?q[1-4])?)$", re.I)


def _header_period(h: str) -> tuple[float, str, str, str] | None:
    """(time, granularity, stem, period label) for a period header: `2020`, `FY2020`,
    `2020Q1`, or a measure stem before one (`homicides_2022`, `rent FY2021`)."""
    t = parse_time(h, year_ok=True)
    if t is not None:
        return t[0], t[1], "", h.strip()
    m = _STEM_PERIOD.match(h.strip())
    if m:
        per = m.group("period").replace("_", "").strip()
        t = parse_time(per, year_ok=True) or parse_time(per.replace(" ", ""), year_ok=True)
        if t is not None:
            return t[0], t[1], m.group("stem").strip(), per
    return None


def _header_time(h: str) -> tuple[float, str] | None:
    p = _header_period(h)
    return (p[0], p[1]) if p else None


def _numeric_frac(vals: list[str | None]) -> float:
    present = [v for v in vals if v is not None]
    if not present:
        return 1.0
    return sum(parse_number(v) is not None for v in present) / len(present)


def _fresh(name: str, taken: set[str]) -> str:
    out, i = name, 2
    while out in taken:
        out = f"{name}_{i}"
        i += 1
    return out


def wide_time_columns(table: Table) -> list[str]:
    """Columns whose headers are periods and whose cells are numbers — the
    signature of a time series laid out across the columns. Empty if the
    table isn't laid out that way."""
    timed = []
    for c in table.columns:
        p = _header_period(c)
        if p is not None and _numeric_frac(table.column(c)) >= 0.9:
            timed.append((c, (p[0], p[1]), p[2].lower()))
    stems = {st for _, _, st in timed}
    if len(stems) != 1:
        return []      # two measures across the periods (rent_2020, income_2020): not one series
    timed = [(c, t) for c, t, _ in timed]
    if len(timed) < 2:
        return []
    grans = {g for _, (_, g) in timed}
    if len(grans) != 1:
        return []
    names = [c for c, _ in timed]
    rest = [c for c in table.columns if c not in names]
    if not rest:
        return []
    # The other columns must identify rows, not measure them: a numeric column
    # beside the period columns would be duplicated across every period.
    for c in rest:
        if _numeric_frac(table.column(c)) >= 0.95 and not _ID_LIKE.search(c) and not _zero_padded(table.column(c)):
            return []
    return names


def _zero_padded(vals: list[str | None]) -> bool:
    return any(v is not None and len(v) > 1 and v[0] == "0" and v.isdigit() for v in vals)


def _measure_title(table: Table, tcols: list[str]) -> str | None:
    """What the melted values are, when the period columns say so: their datapackage
    titles with the period taken out ("Outlays FY2020" … → "Outlays"), if they agree."""
    rest = set()
    for c in tcols:
        m = table.meta.get(c)
        if not (m and m.title):
            return None
        p = _header_period(m.title)
        rest.add(p[2] if p else re.sub(r"\s*\b(fy|cy)?\s?\d{4}\b\s*", " ", m.title, flags=re.I).strip())
    return rest.pop() if len(rest) == 1 and "" not in rest else None


def _melt_wide_time(table: Table) -> Table:
    tcols = wide_time_columns(table)
    if not tcols or len(table.rows) * len(tcols) > MAX_MELT_CELLS:
        return table
    ids = [c for c in table.columns if c not in tcols]
    periods = {c: _header_period(c) for c in tcols}
    gran = periods[tcols[0]][1]
    stem = periods[tcols[0]][2]
    #: the period as the header wrote it ("FY2020", "2022"), kept as the cell so labels read as the source does
    labels = {c: periods[c][3] for c in tcols}
    fiscal = all(_FY_HEADER.match(labels[c]) for c in tcols)
    taken = set(ids)
    tname = _fresh("fiscal_year" if fiscal else {"year": "year", "quarter": "quarter", "month": "month"}.get(gran, "date"), taken)
    taken.add(tname)
    # the values are named for what they measure when the headers say (homicides_2022 → homicides)
    vname = _fresh(re.sub(r"[^\w]+", "_", stem).strip("_").lower() if stem else "value", taken)
    rows: list[dict[str, str | None]] = []
    vstates: list[str | None] = []
    id_states = {c: [] for c in ids if c in table.states}
    for i, r in enumerate(table.rows):
        for c in tcols:
            row = {k: r.get(k) for k in ids}
            row[tname] = labels[c]
            row[vname] = r.get(c)
            rows.append(row)
            vstates.append(table.state_of(c, i))
            for k in id_states:
                id_states[k].append(table.states[k][i])
    states: dict[str, list[str | None]] = dict(id_states)
    if any(s is not None for s in vstates):
        states[vname] = vstates
    meta = {k: v for k, v in table.meta.items() if k in ids}
    units = {(table.meta[c].unit if c in table.meta else None) for c in tcols}
    unit = units.pop() if len(units) == 1 and None not in units else None
    title = _measure_title(table, tcols)
    if unit or title:
        meta[vname] = FieldMeta(name=vname, unit=unit, title=title)
    span = f"{tcols[0]}–{tcols[-1]}"
    reshape = {"kind": "melt", "from": "wide-time-columns", "id_columns": ids, "time_columns": tcols,
               "time": tname, "value": vname, "periods": labels,
               # False: nothing in the table says what the values are; a claim may name them
               "value_named": bool(stem or title),
               "rows_before": len(table.rows), "rows_after": len(rows)}
    notes = list(table.notes) + [
        f"Wide layout: {len(tcols)} period columns ({span}) melted to long form — "
        f"{', '.join(ids)}, {tname}, {vname} ({len(table.rows)} row{'s' if len(table.rows) != 1 else ''} → {len(rows)})."]
    return Table(columns=ids + [tname, vname], rows=rows, source=table.source, name=table.name, meta=meta,
                 states=states, package=table.package, missing_values=table.missing_values,
                 notes=notes, reshape=reshape)
