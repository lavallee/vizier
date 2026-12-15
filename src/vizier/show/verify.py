"""Check a claim against the rows, and build the view that shows it on its own terms.

`claim.parse` reads the sentence; this module computes whether the table bears
it out — which series actually grew fastest, where the named bar actually
ranks, whether the gap actually narrowed — and returns a `Verdict`:

- ``supported``: the rows say what the claim says, with the numbers;
- ``not-supported``: they don't, and the verdict says what they do say;
- ``cant-tell``: the table can't decide it (no time column for a change
  claim, a share of something that doesn't add up, too few rows), and why;
- ``question``: the claim was a question; the verdict is the answer.

It also turns the claim into an encoding: which marks to emphasize (the
claimed series in accent color, the rest muted), a one-line callout on the
claimed mark, and — where the claim's own terms need a different view than
the raw levels — a derived table drawn as an extra, first-ranked option:
percent change since the first period for growth claims, the difference for
gap-over-time claims, the latest period as sorted bars for rankings, and
shares of the total for share claims.

Deterministic, no model, no network.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field, replace
from statistics import median
from typing import Any

from . import svg as S
from .claim import Claim
from .profile import Profile, lower_label, parse_number, parse_time
from .rank import Fields, Option, _opt
from .table import FieldMeta, Table

SUPPORTED, NOT_SUPPORTED, CANT_TELL, QUESTION = "supported", "not-supported", "cant-tell", "question"
_NOT_ADDITIVE = {"median", "mean", "average", "avg", "rate", "ratio", "index", "per", "pct", "percent", "share",
                 "price", "prices", "rent", "score", "capita", "anomaly"}
_CHANGE_MEASURE = {"change", "chg", "growth", "yoy", "delta", "diff", "difference", "pctchange"}


def _name_tokens(name: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", name.lower()) if t}


def _additive(m) -> bool:
    return m.unit != "%" and not ((_name_tokens(m.name) | _name_tokens(m.label)) & _NOT_ADDITIVE)


def _at(c: Claim) -> list[int]:
    return [c.at_year] if c.at_year else []


def _tcol(fields: Fields, group: str | None) -> str | None:
    """The time column to take a snapshot on — none when the group is the time axis itself."""
    T = fields.time
    return T.name if T is not None and T.name != group else None


@dataclass
class Verdict:
    status: str
    kind: str | None
    summary: str
    detail: list[str] = field(default_factory=list)
    metric: str | None = None
    values: dict[str, float] = field(default_factory=dict)
    claimed: list[str] = field(default_factory=list)
    actual: list[str] = field(default_factory=list)      # what the rows single out (leader, answer)
    column: str | None = None                            # the category column the values are keyed by
    measure: str | None = None
    window: list[float] | None = None
    callouts: dict[str, str] = field(default_factory=dict)
    label: str | None = None                             # what the values are, for a derived view
    #: callouts for a view whose labels already carry the value (the percent-change view)
    rank_callouts: dict[str, str] = field(default_factory=dict)
    #: a share within a row: the columns that make the whole, and those the claim counts
    parts: list[str] = field(default_factory=list)
    numerator: list[str] = field(default_factory=list)
    #: single points the rows single out, by their raw time value: the poll where the lead flipped
    marks: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["values"] = {k: round(v, 4) for k, v in self.values.items()}
        return {k: v for k, v in d.items() if v not in (None, [], {}, "") or k in ("status", "summary")}

    @property
    def line(self) -> str:
        """The verdict as one printable line, numbers included."""
        return " ".join([self.summary] + self.detail[:1])


# ---------------------------------------------------------------- data helpers

def _times(table: Table, col: str) -> list[float | None]:
    out = []
    for v in table.column(col):
        t = parse_time(v, year_ok=True) if v is not None else None
        out.append(t[0] if t else parse_number(v))
    return out


def _series(table: Table, time: str, group: str | None, measure: str) -> dict[str, list[tuple[float, float]]]:
    """group -> [(t, value)] sorted by t; duplicate (group, t) cells are averaged."""
    T = _times(table, time)
    V = [parse_number(v) for v in table.column(measure)]
    G = table.column(group) if group else ["__all__"] * len(T)
    acc: dict[str, dict[float, list[float]]] = {}
    for t, v, g in zip(T, V, G):
        if t is None or v is None or g is None:
            continue
        acc.setdefault(g, {}).setdefault(t, []).append(v)
    return {g: sorted((t, sum(vs) / len(vs)) for t, vs in d.items()) for g, d in acc.items()}


def _gaps(table: Table, time: str, group: str | None, measure: str) -> dict[str, dict[float, str | None]]:
    """group -> {t: state} for the periods whose value is absent (suppressed, not
    collected, missing) and that no other row fills. A derived view keeps these as
    gaps: dropping them would draw a line straight across the hole."""
    T = _times(table, time)
    V = [parse_number(v) for v in table.column(measure)]
    G = table.column(group) if group else ["__all__"] * len(T)
    have = {(g, t) for t, v, g in zip(T, V, G) if t is not None and v is not None and g is not None}
    out: dict[str, dict[float, str | None]] = {}
    for i, (t, v, g) in enumerate(zip(T, V, G)):
        if t is None or g is None or v is not None or (g, t) in have:
            continue
        st = table.state_of(measure, i)
        cur = out.setdefault(g, {})
        cur[t] = cur.get(t) or st
    return out


def _with_gaps(pts: list[tuple[float, float | None]], gaps: dict[float, str | None]) -> list[tuple[float, float | None]]:
    """`pts` plus a (t, None) for each absent period inside their span, sorted by t."""
    if not pts or not gaps:
        return pts
    lo, hi = pts[0][0], pts[-1][0]
    return sorted(pts + [(t, None) for t in gaps if lo < t < hi])


def _window(pts: list[tuple[float, float]], years: list[int]) -> list[tuple[float, float]]:
    if not years:
        return pts
    lo = years[0]
    hi = years[-1] if len(years) >= 2 else None
    w = [p for p in pts if p[0] >= lo - 1e-9 and (hi is None or p[0] <= hi + 1e-9)]
    return w if len(w) >= 2 else pts


def _snapshot(table: Table, profile: Profile, group: str, measure: str, time: str | None, years: list[int],
              *, how: str = "auto") -> tuple[dict[str, float], float | None]:
    """group -> one value: the latest period (or the claimed year) when there is time.

    Several rows per group with no time are summarized by their median (or summed
    when `how="sum"`)."""
    V = [parse_number(v) for v in table.column(measure)]
    G = table.column(group)
    at = None
    keep = list(range(len(V)))
    if time:
        T = _times(table, time)
        ts = sorted({t for t in T if t is not None})
        if ts:
            want = [t for t in ts if years and abs(t - years[-1]) < 1e-9]
            at = want[0] if want else ts[-1]
            keep = [i for i in keep if T[i] is not None and abs(T[i] - at) < 1e-9]
    acc: dict[str, list[float]] = {}
    for i in keep:
        if G[i] is None or V[i] is None:
            continue
        acc.setdefault(G[i], []).append(V[i])
    if how == "sum":
        return {g: sum(v) for g, v in acc.items()}, at
    return {g: (v[0] if len(v) == 1 else median(v)) for g, v in acc.items()}, at


def _plural(label: str) -> str:
    w = label.strip().lower() or "groups"
    if w.endswith("y") and not w.endswith(("ay", "ey", "oy")):
        return w[:-1] + "ies"
    if w.endswith(("s", "x", "ch", "sh")):
        return w + "es"
    return w + "s"


def _possessive(k: str) -> str:
    """Downtown's, Health and Human Services'."""
    return f"{k}'" if k.endswith("s") and not k.endswith("ss") else f"{k}'s"


def _ordinal(n: int) -> str:
    suf = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suf}"


def signed(v: float, unit: str | None = None, *, digits: int | None = None) -> str:
    """+43%, −$1,200, +3.1 pts — a change, signed, with a real minus sign."""
    if unit == "pts":
        s = S.fmt(abs(v), None, digits=1 if digits is None else digits)
        s += " pts"
    else:
        s = S.fmt(abs(v), unit, digits=digits)
    if round(v, 6) == 0:
        return s
    return ("+" if v > 0 else "−") + s


def pct_str(v: float) -> str:
    d = 0 if abs(v) >= 10 else 1
    return signed(v, "%", digits=d)


def _when(t: float | None, gran: str | None) -> str:
    return S.fmt_time(t, gran) if t is not None else ""


# ---------------------------------------------------------------- verification

def verify(c: Claim | None, table: Table, profile: Profile, fields: Fields) -> Verdict | None:
    if c is None or c.kind is None:
        return None
    m = profile.get(c.measures[0]) if c.measures else None
    if m is None:
        return Verdict(CANT_TELL, c.kind, "Can't tell from these rows: the table has no numeric column to check the claim against.")
    fn = {"growth": _v_growth, "trend": _v_trend, "ranking": _v_ranking, "gap": _v_gap,
          "share": _v_share, "relationship": _v_relationship, "outlier": _v_outlier, "spread": _v_spread,
          "distribution": _v_distribution, "peak": _v_peak, "level": _v_level}[c.kind]
    if c.kind in ("growth", "trend") and fields.time is None and not c.axis:
        if _name_tokens(m.name) & _CHANGE_MEASURE or "change" in m.label.lower():
            # the column already is a change ("hpi_change_1yr"): rank it, don't change it again
            c = _copy(c, kind="ranking", extreme=("least" if (c.direction == "down") == (c.extreme != "least")
                                                  else "most"))
            fn = _v_ranking
    v = fn(c, table, profile, fields)
    v.measure = v.measure or m.name
    if c.question and v.status != CANT_TELL or (c.question and v.actual and not v.claimed):
        # A question asserts nothing; the rows answer it. A yes/no question gets its yes or no.
        yes_no = c.text.strip().lower().split(" ", 1)[0] in ("did", "does", "do", "is", "are", "has", "have", "was", "were")
        if v.status == CANT_TELL:
            body = v.summary.split("; ", 1)[1] if "; " in v.summary else re.sub(r"^[^:]+: ", "", v.summary)
            lead = ""
        else:
            body = re.sub(r"^(Supported|Not supported) by these rows: ", "", v.summary)
            lead = ("Yes. " if v.status == SUPPORTED else "No. ") if yes_no and (c.direction or c.extreme) else ""
        v.status = QUESTION
        v.summary = "Answer from these rows: " + lead + body[:1].upper() + body[1:]
    if c.measure_inferred and v.status != CANT_TELL:
        v.detail.append(f"The claim doesn't name a measure; it was checked against {lower_label(m.label)}.")
    return v


def _group_col(c: Claim, fields: Fields) -> str | None:
    if c.answer_dim and c.kind != "trend":
        return c.answer_dim
    if c.entity_column:
        return c.entity_column
    if fields.dims:
        return fields.dims[0].name
    return fields.label.name if fields.label else None


def _changes(series: dict[str, list[tuple[float, float]]], years: list[int]):
    out = {}
    for g, pts in series.items():
        w = _window(pts, years)
        if len(w) < 2:
            continue
        (t0, a), (t1, b) = w[0], w[-1]
        out[g] = {"t0": t0, "t1": t1, "a": a, "b": b, "abs": b - a,
                  "pct": ((b / a - 1) * 100) if a not in (0, None) and a > 0 else None,
                  "peak": max(w, key=lambda p: p[1]), "trough": min(w, key=lambda p: p[1])}
    return out


def _v_growth(c: Claim, table: Table, profile: Profile, fields: Fields) -> Verdict:
    T = fields.time
    if T is None:
        return Verdict(CANT_TELL, "growth", "Can't tell from these rows: a claim about how fast something changed needs "
                       "a time column, and this table has none.")
    m = profile.get(c.measures[0])
    gran = T.display_granularity
    # "Rents rose faster than incomes": the groups are measures, averaged across categories.
    by_measure = len(c.measures) >= 2 and not c.entities
    if by_measure:
        series = {}
        for name in c.measures[:4]:
            s = _series(table, T.name, None, name).get("__all__")
            if s:
                series[profile.get(name).label] = s
        group, noun = None, "measures"
    else:
        group = _group_col(c, fields)
        series = _series(table, T.name, group, m.name)
        noun = _plural(profile.get(group).label) if group else ""
    if len(series) < 2:
        # one series: a growth claim with nothing to compare against is a trend claim
        return _v_trend(c, table, profile, fields)
    ch = _changes(series, c.years)
    if not ch:
        return Verdict(CANT_TELL, "growth", "Can't tell from these rows: no series has two periods with values.")
    pct_ok = all(v["pct"] is not None for v in ch.values())
    is_points = (m.unit == "%") and not by_measure
    metric = "absolute" if (c.metric == "absolute" or not pct_ok or is_points) else "percent"
    unit = "pts" if is_points else (m.unit if not by_measure else None)

    def val(g, how):
        return ch[g]["pct"] if how == "percent" else ch[g]["abs"]

    def fmt(g, how=metric):
        return pct_str(val(g, how)) if how == "percent" else signed(val(g, how), unit)

    sign = 1 if c.direction != "down" else -1
    def keyf(g, how=metric):
        return sign * val(g, how)

    ordered = sorted(ch, key=keyf, reverse=(c.extreme != "least"))
    leader = ordered[0]
    t0 = min(v["t0"] for v in ch.values())
    t1 = max(v["t1"] for v in ch.values())
    span = f"from {_when(t0, gran)} to {_when(t1, gran)}"
    verb = "rose" if c.direction != "down" else "fell"
    fastest = {("up", "most"): "fastest", ("down", "most"): "fastest", ("up", "least"): "slowest",
               ("down", "least"): "slowest"}[(c.direction or "up", c.extreme or "most")]
    if metric == "absolute":
        fastest = {"fastest": "most", "slowest": "least"}[fastest]
    v = Verdict(SUPPORTED, "growth", "", metric=("percentage points" if is_points else metric),
                values={g: val(g, metric) for g in ch}, column=group, measure=m.name, window=[t0, t1])
    v.callouts = {g: f"{fmt(g)} since {_when(ch[g]['t0'], gran)}" for g in ch}
    what = lower_label(m.label) if not by_measure else ""
    n = len(ch)
    claimed = [e.value for e in c.entities if e.value in ch] if not by_measure else \
        [profile.get(x).label for x in c.measures if profile.get(x).label in ch]
    v.claimed = claimed

    def place(g):
        r = ordered.index(g) + 1
        return f"the {fastest} of {n} {noun}" if r == 1 else f"{_ordinal(r)} of {n} {noun}"

    v.rank_callouts = {g: (f"{fastest.capitalize()} of {n}" if ordered.index(g) == 0 else
                           f"{_ordinal(ordered.index(g) + 1)} of {n}") for g in ch}

    def who(g):
        return f"{g}'s {what}".strip() if what else g

    if c.against_rest and claimed:
        a = claimed[0]
        others = [g for g in ch if g != a]
        avg = sum(val(g, metric) for g in others) / len(others)
        ok = sign * val(a, metric) > sign * avg
        v.status = SUPPORTED if ok else NOT_SUPPORTED
        v.summary = (f"{'Supported' if ok else 'Not supported'} by these rows: {who(a)} {verb} {fmt(a).lstrip('+−')} {span}, "
                     f"against an average of {pct_str(avg) if metric == 'percent' else signed(avg, unit)} for the other {len(others)}.")
        v.actual = [leader]
    elif len(claimed) >= 2:
        a, b = claimed[0], claimed[1]
        ok = keyf(a) > keyf(b) if c.extreme != "least" else keyf(a) < keyf(b)
        v.status = SUPPORTED if ok else NOT_SUPPORTED
        v.summary = (f"{'Supported' if ok else 'Not supported'} by these rows: {span}, {a} changed {fmt(a)} "
                     f"and {b} {fmt(b)}.")
        v.actual = [a if ok else b]
    elif len(claimed) == 1:
        a = claimed[0]
        ok = (a == leader or keyf(a) == keyf(leader)) and sign * val(a, metric) > 0
        v.status = SUPPORTED if ok else NOT_SUPPORTED
        if ok:
            nxt = ordered[1] if ordered[0] == a else ordered[0]
            v.summary = (f"Supported by these rows: {who(a)} {verb} {fmt(a).lstrip('+−')} {span}, "
                         f"{place(a)} (next: {nxt}, {fmt(nxt)}).")
        else:
            moved = (("rose " if val(a, metric) > 0 else "fell ") + fmt(a).lstrip("+−")) if val(a, metric) else "was flat"
            v.summary = (f"Not supported by these rows: {who(a)} {moved} {span}, {place(a)}; "
                         f"{leader} {verb} {fastest} ({fmt(leader)}).")
        v.actual = [leader]
    else:
        v.status = CANT_TELL
        v.summary = (f"Can't tell from these rows which {noun[:-1] if noun.endswith('s') else 'series'} the claim means; "
                     f"{leader} {verb} {fastest}, {fmt(leader)} {span}.")
        v.actual = [leader]
    # The other measure of change: say so when it tells a different story.
    if metric == "percent" and not is_points:
        other = sorted(ch, key=lambda g: keyf(g, "absolute"), reverse=(c.extreme != "least"))[0]
        if other != leader:
            ou = m.unit if not by_measure else None
            v.detail.append(f"In absolute terms {other} {verb} {'most' if c.extreme != 'least' else 'least'} "
                            f"({signed(ch[other]['abs'], ou)}); growth rate is percent change, so series that "
                            "start higher don't look faster just for being bigger.")
    elif metric == "absolute" and pct_ok:
        other = sorted(ch, key=lambda g: keyf(g, "percent"), reverse=(c.extreme != "least"))[0]
        if other != leader:
            v.detail.append(f"As a percent of where each started, {other} {verb} "
                            f"{'fastest' if c.extreme != 'least' else 'slowest'} ({pct_str(ch[other]['pct'])}).")
    return v


def _v_trend(c: Claim, table: Table, profile: Profile, fields: Fields) -> Verdict:
    T = fields.time
    m = profile.get(c.measures[0])
    if c.axis:
        return _v_ordered(c, table, profile, fields)
    if T is None:
        return Verdict(CANT_TELL, "trend", f"Can't tell from these rows: a claim that {lower_label(m.label)} "
                       f"{'rose' if c.direction != 'down' else 'fell'} needs a time column, and this table has none.")
    gran = T.display_granularity
    group = c.entity_column
    series = _series(table, T.name, group, m.name)
    keys = [e.value for e in c.entities if e.value in series] if group else []
    if group and not keys:
        return Verdict(CANT_TELL, "trend", "Can't tell from these rows: the series the claim names has no values.")
    if len(c.segments) >= 2:
        return _v_compound(c, table, profile, fields, group, keys[0] if keys else None)
    if not group:
        # no entity: the overall series (averaged across categories, if there are any)
        dim = fields.dims[0].name if fields.dims else None
        allser = _series(table, T.name, dim, m.name) if dim else {}
        agg: dict[float, list[float]] = {}
        for pts in (allser.values() if dim else [_series(table, T.name, None, m.name).get("__all__", [])]):
            for t, v in pts:
                agg.setdefault(t, []).append(v)
        series = {"__all__": sorted((t, sum(v) / len(v)) for t, v in agg.items())}
        keys = ["__all__"]
    ch = _changes(series, c.years)
    k = keys[0]
    if k not in ch:
        return Verdict(CANT_TELL, "trend", "Can't tell from these rows: fewer than two periods have values.")
    d = ch[k]
    unit = "pts" if m.unit == "%" else m.unit
    change = signed(d["abs"], unit)
    pct = f" ({pct_str(d['pct'])})" if d["pct"] is not None and unit != "pts" else ""
    rel = abs(d["pct"]) if d["pct"] is not None else (abs(d["abs"]) / (abs(d["a"]) or 1) * 100)
    went = "up" if d["abs"] > 0 else "down"
    flat = rel < 0.5
    ok = (not flat) and (c.direction is None or went == c.direction)
    name = (_possessive(k) + " " if k != "__all__" else "") + lower_label(m.label)
    name = name[:1].upper() + name[1:]
    a_s, b_s = S.fmt(d["a"], m.unit), S.fmt(d["b"], m.unit)
    w0, w1 = _when(d['t0'], gran), _when(d['t1'], gran)
    span = f"{w0} to {w1}"
    head = "Supported" if ok else "Not supported"
    body = f"{name} went from {a_s} in {w0} to {b_s} in {w1}: {change}{pct}." if not flat else \
        f"{name} was flat, {span}: {a_s} to {b_s}."
    v = Verdict(SUPPORTED if ok else NOT_SUPPORTED, "trend", f"{head} by these rows: {body}", column=group,
                measure=m.name, values={k: d["abs"]}, claimed=[x for x in keys if x != "__all__"],
                actual=[x for x in keys if x != "__all__"], window=[d["t0"], d["t1"]],
                metric="percentage points" if unit == "pts" else "absolute")
    if k != "__all__":
        v.callouts[k] = (f"{pct_str(d['pct'])}" if d["pct"] is not None and unit != "pts" else change) + \
            f" since {_when(d['t0'], gran)}"
    periods = sorted({t for t in _times(table, T.name) if t is not None and d["t0"] < t < d["t1"]})
    have = {t for t, _ in series[k]}
    gaps = [p for p in periods if p not in have]
    if gaps and k != "__all__":
        v.detail.append(f"{k} has no value for {', '.join(_when(p, gran) for p in gaps)}; the change is measured "
                        "across that gap.")
    if c.every and ok:
        w = _window(series[k], c.years)
        bad = [(w[i][0], w[i + 1][0]) for i in range(len(w) - 1)
               if (w[i + 1][1] <= w[i][1] if (c.direction or "up") == "up" else w[i + 1][1] >= w[i][1])]
        if bad:
            v.status = NOT_SUPPORTED
            v.summary = v.summary.replace("Supported by", "Not supported by", 1)
            v.detail.insert(0, f"Not every period: it {'did not rise' if (c.direction or 'up') == 'up' else 'did not fall'} "
                            f"from {_when(bad[0][0], gran)} to {_when(bad[0][1], gran)}"
                            + (f" (and {len(bad) - 1} other step{'s' if len(bad) > 2 else ''})." if len(bad) > 1 else "."))
        else:
            step = {"year": "years", "fiscal-year": "years", "quarter": "quarters", "month": "months"}.get(gran, "steps")
            v.detail.insert(0, f"It {'rose' if (c.direction or 'up') == 'up' else 'fell'} in each of the "
                            f"{len(w) - 1} {step}.")
    if c.number is not None and v.status == SUPPORTED:
        _check_size(v, c, d, unit)
    pk, tr = d["peak"], d["trough"]
    if ok and c.direction != "down" and pk[0] < d["t1"] and pk[1] > d["b"] * 1.02:
        v.detail.append(f"Not a straight climb: it peaked at {S.fmt(pk[1], m.unit)} in {_when(pk[0], gran)}.")
    if ok and c.direction == "down" and tr[0] < d["t1"] and tr[1] < d["b"] * 0.98:
        v.detail.append(f"Not a straight fall: it bottomed at {S.fmt(tr[1], m.unit)} in {_when(tr[0], gran)}.")
    if not c.entities and fields.dims:
        dim = fields.dims[0].name
        per = _changes(_series(table, T.name, dim, m.name), c.years)
        if len(per) < 2:
            return v      # one row per period: nothing was averaged
        same = [g for g, x in per.items() if (x["abs"] > 0) == (c.direction != "down")]
        v.detail.append(f"Averaged across {len(per)} {_plural(fields.dims[0].label)}; "
                        f"{len(same)} of {len(per)} went {c.direction or 'up'} on their own.")
    return v


def _subset(table: Table, keep: list[int]) -> Table:
    """The table cut to some rows, cell states kept in step."""
    return replace(table, rows=[table.rows[i] for i in keep],
                   states={k: [st[i] for i in keep] for k, st in table.states.items()})


def _in_period(t: float, c: Claim) -> bool:
    """Whether decimal-year `t` falls in the claim's period, whole years inclusive:
    "in 2024" is all of 2024; "since 2020" is 2020 on; "between 2020 and 2022" is 2020 through 2022."""
    y = int(t + 1e-9)
    if c.years:
        lo, hi = c.years[0], (c.years[-1] if len(c.years) >= 2 else None)
        return y >= lo and (hi is None or y <= hi)
    if c.at_year:
        return y == c.at_year
    return True


def _filters(c: Claim, group: str) -> dict[str, set[str]]:
    """A question's named values outside the dimension it asks about are filters:
    "When was Downtown's rent highest?" ranks years within Downtown."""
    out: dict[str, set[str]] = {}
    if c.answer_dim:
        for e in c.entities:
            if e.column != group:
                out.setdefault(e.column, set()).add(e.value)
    return out


def _agg(table: Table, group: str, measure: str, how: str) -> dict[str, float]:
    """group -> the sum or the mean of its values."""
    acc: dict[str, list[float]] = {}
    for row in table.rows:
        g, x = row.get(group), parse_number(row.get(measure))
        if g is not None and x is not None:
            acc.setdefault(g, []).append(x)
    return {g: (sum(xs) if how == "sum" else sum(xs) / len(xs)) for g, xs in acc.items()}


def _rank_values(c: Claim, table: Table, profile: Profile, fields: Fields, group: str, measure: str
                ) -> tuple[dict[str, float], float | None, str, str]:
    """group -> the one value a ranking compares, for the period the claim names.

    Returns (values, at, when, how): `at` is the single period used (None for a span),
    `when` the period in words (" in 2024", " over 2020–2022"), and `how` what was done
    to several rows per group ("" when each group had one value)."""
    m = profile.get(measure)
    keep = list(range(len(table)))
    flt = _filters(c, group)
    if flt:
        keep = [i for i in keep if all(table.rows[i].get(col) in vs for col, vs in flt.items())]
    tcol = _tcol(fields, group)
    gran = fields.time.display_granularity if fields.time else None
    if tcol and c.years:
        T = _times(table, tcol)
        keep = [i for i in keep if T[i] is not None and _in_period(T[i], c)]
        ts = sorted({T[i] for i in keep})
        if not ts:
            return {}, None, "", ""
        sub = _subset(table, keep)
        if len(ts) == 1:
            vals, at = _snapshot(sub, profile, group, measure, tcol, [])
            return vals, at, f" in {_when(at, gran)}", ""
        how = "sum" if _additive(m) else "mean"
        vals = _agg(sub, group, measure, how)
        span = f"{_when(ts[0], gran)}–{_when(ts[-1], gran)}"
        return vals, None, f" over {span}", ("in total" if how == "sum" else "on average")
    sub = _subset(table, keep) if len(keep) < len(table) else table
    years = _at(c)
    if tcol and c.at_year:
        T = _times(sub, tcol)
        hit = sorted({t for t in T if t is not None and _in_period(t, c)})
        if len(hit) > 1:     # monthly rows, "in 2024": the whole year, not its first month
            sub = _subset(sub, [i for i, t in enumerate(T) if t is not None and _in_period(t, c)])
            how = "sum" if _additive(m) else "mean"
            vals = _agg(sub, group, measure, how)
            return vals, None, f" in {c.at_year}", ("in total" if how == "sum" else "on average")
    vals, at = _snapshot(sub, profile, group, measure, tcol, years)
    how = ""
    if not tcol:
        G = sub.column(group)
        per: dict[str, int] = {}
        for g, x in zip(G, sub.column(measure)):
            if g is not None and parse_number(x) is not None:
                per[g] = per.get(g, 0) + 1
        if per and max(per.values()) > 1:
            how = "median"
    when = f" in {_when(at, gran)}" if at is not None and fields.time else ""
    return vals, at, when, how


def _across(table: Table, profile: Profile, fields: Fields, group: str, c: Claim) -> str:
    """ "the median across 4 districts": what one value per group stands for, when it summarizes rows."""
    flt = _filters(c, group)
    others = [d for d in fields.dims if d.name != group and d.name not in flt]
    if others:
        d = others[0]
        k = len({v for v in table.column(d.name) if v is not None})
        return f"{k} {_plural(d.label)}"
    return "rows"


_SUB_ANNUAL = ("month", "quarter", "week", "day")


def _compound_points(table: Table, profile: Profile, fields: Fields, group: str | None, key: str | None,
                     measure: str, by_year: bool) -> tuple[list[tuple[float, float, bool]], str]:
    """[(t, value, complete)] for the claimed series (or the average across series), and how
    the values were made. With `by_year`, sub-annual rows become one value per year: a total for a
    count, an average otherwise. A year missing some of its periods (suppressed, not collected)
    is incomplete; its total is then only a lower bound."""
    T = fields.time
    m = profile.get(measure)
    times = _times(table, T.name)
    V = [parse_number(x) for x in table.column(measure)]
    G = table.column(group) if group else [None] * len(V)
    dim = fields.dims[0].name if (not group and fields.dims) else None
    D = table.column(dim) if dim else [None] * len(V)
    # periods present anywhere in the table, per year: what a complete year looks like
    all_periods: dict[int, set[float]] = {}
    for t in times:
        if t is not None:
            all_periods.setdefault(int(t + 1e-9), set()).add(t)
    full = max((len(v) for v in all_periods.values()), default=0)
    if group:
        cells = [(t, x) for t, x, g in zip(times, V, G) if t is not None and g == key]
    elif dim:
        # no named series: the average across the series, each period
        per: dict[float, list[float]] = {}
        for t, x, d in zip(times, V, D):
            if t is not None and x is not None and d is not None:
                per.setdefault(t, []).append(x)
        cells = [(t, sum(xs) / len(xs)) for t, xs in per.items()]
    else:
        cells = [(t, x) for t, x in zip(times, V) if t is not None]
    if not by_year:
        return sorted((t, x, True) for t, x in cells if x is not None), "the values"
    additive = _additive(m) and not dim
    acc: dict[int, list[float]] = {}
    seen: dict[int, set[float]] = {}
    for t, x in cells:
        y = int(t + 1e-9)
        if x is not None:
            acc.setdefault(y, []).append(x)
            seen.setdefault(y, set()).add(t)
    out = []
    for y, xs in sorted(acc.items()):
        complete = len(seen[y]) >= len(all_periods.get(y, ())) and len(all_periods.get(y, ())) >= full
        out.append((float(y), sum(xs) if additive else sum(xs) / len(xs), complete))
    return out, ("annual totals" if additive else "annual averages")


def _v_compound(c: Claim, table: Table, profile: Profile, fields: Fields, group: str | None,
                key: str | None) -> Verdict:
    """ "Rose through 2022 and fell in 2023": each part checked over its own period, each reported."""
    T = fields.time
    m = profile.get(c.measures[0])
    gran = T.display_granularity
    named_years = any(sg.get(k) for sg in c.segments for k in ("start", "end", "in"))
    by_year = named_years and (T.granularity in _SUB_ANNUAL)
    pts, how = _compound_points(table, profile, fields, group, key, m.name, by_year)
    if len(pts) < 2:
        gaps = _gaps(table, T.name, group, m.name).get(key or "__all__", {})
        why = (f" {key or 'The series'} has {len(gaps)} periods suppressed or not collected, and a gap is not a value."
               if gaps else "")
        return Verdict(CANT_TELL, "trend", "Can't tell from these rows: fewer than two periods have values." + why)
    ts = [p[0] for p in pts]
    val = {p[0]: p[1] for p in pts}
    complete = {p[0]: p[2] for p in pts}
    # sum of a year with a hole is a floor; a period with no value at all has no bound
    lower_bound = how == "annual totals"

    def year_of(t: float) -> int:
        return int(t + 1e-9)

    def last_in(y: int) -> float | None:
        hit = [t for t in ts if year_of(t) == y] if not by_year else [t for t in ts if t == float(y)]
        return hit[-1] if hit else None

    def first_in(y: int) -> float | None:
        hit = [t for t in ts if year_of(t) == y] if not by_year else [t for t in ts if t == float(y)]
        return hit[0] if hit else None

    def before(y: int) -> float | None:
        hit = [t for t in ts if year_of(t) < y]
        return hit[-1] if hit else None

    # each part's (start, end) on the points
    bounds: list[list[float | None]] = []
    for sg in c.segments:
        if sg.get("in"):
            y = sg["in"]
            a = before(y) if (by_year or T.granularity not in _SUB_ANNUAL) else (before(y) or first_in(y))
            bounds.append([a, last_in(y)])
        else:
            bounds.append([first_in(sg["start"]) if sg.get("start") else None,
                           last_in(sg["end"]) if sg.get("end") else None])
    if not named_years and len(c.segments) == 2:
        # "rose and then fell": the turn is the extreme between them
        up_first = c.segments[0]["direction"] == "up"
        turn = (max if up_first else min)(pts, key=lambda p: p[1])[0]
        bounds = [[ts[0], turn], [turn, ts[-1]]]
    for i, b in enumerate(bounds):
        if b[0] is None:
            b[0] = bounds[i - 1][1] if i > 0 and bounds[i - 1][1] is not None else ts[0]
        if b[1] is None:
            nxt = bounds[i + 1][0] if i + 1 < len(bounds) else None
            b[1] = nxt if nxt is not None else ts[-1]
    subject = (_possessive(key) + " " if key else "") + lower_label(m.label)
    subject = subject[:1].upper() + subject[1:]
    unit = "pts" if m.unit == "%" else m.unit
    parts, statuses, details = [], [], []
    for sg, (t0, t1) in zip(c.segments, bounds):
        label = f"“{sg['text']}”"
        if t0 is None or t1 is None or t0 >= t1:
            statuses.append(CANT_TELL)
            details.append(f"{label}: the rows have no period before it to compare with.")
            parts.append(None)
            continue
        a, b = val[t0], val[t1]
        lo_a, hi_a = a, (a if complete[t0] or not lower_bound else float("inf"))
        lo_b, hi_b = b, (b if complete[t1] or not lower_bound else float("inf"))
        if sg["direction"] == "up":
            st = SUPPORTED if lo_b > hi_a else (NOT_SUPPORTED if hi_b <= lo_a else CANT_TELL)
        else:
            st = SUPPORTED if hi_b < lo_a else (NOT_SUPPORTED if lo_b >= hi_a else CANT_TELL)
        rel = abs(b - a) / (abs(a) or 1) * 100
        if st != CANT_TELL and rel < 0.5:
            st = NOT_SUPPORTED       # flat is neither a rise nor a fall
        statuses.append(st)
        d = b - a
        pct = f", {pct_str(d / a * 100)}" if a and unit != "pts" else ""
        went = "rose" if d > 0 else ("fell" if d < 0 else "held")
        w0, w1 = _when(t0, "year" if by_year else gran), _when(t1, "year" if by_year else gran)
        parts.append((t0, t1, a, b, went, f"{signed(d, unit)}{pct}"))
        verdict_word = {SUPPORTED: "holds", NOT_SUPPORTED: "does not hold", CANT_TELL: "can't tell"}[st]
        holes = [t for t in (t0, t1) if not complete[t]]
        why = (f"; {', '.join(_when(t, 'year') for t in holes)} is missing suppressed or uncollected periods, so its "
               "total is only a floor") if holes and lower_bound else ""
        details.append(f"{label} {verdict_word}: {S.fmt(a, m.unit)} in {w0} to {S.fmt(b, m.unit)} in {w1} "
                       f"({signed(d, unit)}{pct}){why}.")
    status = NOT_SUPPORTED if NOT_SUPPORTED in statuses else (CANT_TELL if CANT_TELL in statuses else SUPPORTED)
    head = {SUPPORTED: "Supported by these rows", NOT_SUPPORTED: "Not supported by these rows",
            CANT_TELL: "Can't tell from these rows"}[status]
    g = "year" if by_year else gran
    chain = []
    for k, pp in enumerate(parts):
        if pp is None:
            continue
        t0, t1, a, b, went, ch = pp
        start = f" from {S.fmt(a, m.unit)} in {_when(t0, g)}" if k == 0 or parts[k - 1] is None or parts[k - 1][1] != t0 else ""
        chain.append(f"{went}{start} to {S.fmt(b, m.unit)} in {_when(t1, g)} ({ch})")
    of = f" ({how})" if by_year else ""
    body = f"{subject}{of} " + ", then ".join(chain) + "." if chain else "no part could be checked."
    ok_parts = [x for x in parts if x]
    v = Verdict(status, "trend", f"{head}: {body}", detail=details, column=group, measure=m.name,
                claimed=[key] if key else [], actual=[key] if key else [],
                values={key or "__all__": (ok_parts[-1][3] - ok_parts[-1][2]) if ok_parts else 0.0},
                window=[bounds[0][0], bounds[-1][1]],
                metric="percentage points" if unit == "pts" else "absolute")
    if key and ok_parts:
        v.callouts[key] = ", then ".join(f"{x[5].split(',')[0]} to {_when(x[1], g)}" for x in ok_parts)
    if not key and fields.dims:
        v.detail.append(f"Averaged across {len(set(v for v in table.column(fields.dims[0].name) if v))} "
                        f"{_plural(fields.dims[0].label)}.")
    return v


def _v_ranking(c: Claim, table: Table, profile: Profile, fields: Fields) -> Verdict:
    m = profile.get(c.measures[0])
    group = _group_col(c, fields)
    if not group:
        return Verdict(CANT_TELL, "ranking", "Can't tell from these rows: there is no category column to rank.")
    vals, at, when, how = _rank_values(c, table, profile, fields, group, m.name)
    if len(vals) < 2:
        return Verdict(CANT_TELL, "ranking", "Can't tell from these rows: fewer than two values to rank.")
    most = c.extreme != "least"
    ordered = sorted(vals, key=lambda g: vals[g], reverse=most)
    n = len(ordered)
    word = "highest" if most else "lowest"
    own = next((w for w in re.findall(r"[a-z]+", c.text.lower()) if w.endswith("est") and len(w) > 4
                and w not in ("latest", "interest", "forest", "midwest", "southwest", "northwest")
                or w in ("most", "least")), None)
    if how == "median":
        when += f" (the median across {_across(table, profile, fields, group, c)})"
    elif how:
        when += f" ({how})"
    flt = _filters(c, group)
    if flt:
        when += " for " + " and ".join(", ".join(sorted(vs)) for vs in flt.values())
    noun = _plural(profile.get(group).label)
    if fields.time is not None and group == fields.time.name:
        noun = _plural(profile.get(group).label if profile.get(group).granularity != "year" else "year")
    v = Verdict(SUPPORTED, "ranking", "", column=group, measure=m.name, values=vals, actual=[ordered[0]],
                window=[at, at] if at is not None else None, metric="level")

    def rank_of(g):
        return 1 + sum(1 for x in ordered if (vals[x] > vals[g] if most else vals[x] < vals[g]))

    v.callouts = {g: (f"{(own or word).capitalize()} of {n}" if rank_of(g) == 1 else
                      f"{_ordinal(rank_of(g))} {word} of {n}") for g in vals}
    claimed = [e.value for e in c.entities if e.value in vals]
    v.claimed = claimed
    if not claimed and c.question:
        # "Which district had the highest rent in 2024?": the answer, over the dimension asked about
        a = ordered[0]
        nxt = next((g for g in ordered if g != a), None)
        v.summary = (f"Supported by these rows: {a} has the {own or word} {lower_label(m.label)}{when}, "
                     f"{S.fmt(vals[a], m.unit)} ({_ordinal(1)} of {n} {noun}; next: {nxt}, {S.fmt(vals[nxt], m.unit)}).")
        if rank_of(nxt) == 1:
            v.detail.append(f"It is tied with {nxt}.")
        return v
    if not claimed:
        v.status = CANT_TELL
        v.summary = (f"Can't tell from these rows which {lower_label(profile.get(group).label)} the claim means; "
                     f"{ordered[0]} is {word}{when} at {S.fmt(vals[ordered[0]], m.unit)}.")
        return v
    a = claimed[0]
    r = rank_of(a)
    if r == 1:
        nxt = next((g for g in ordered if g != a), None)
        v.summary = (f"Supported by these rows: {a} has the {word} {lower_label(m.label)}{when}, {S.fmt(vals[a], m.unit)} "
                     f"({_ordinal(1)} of {n} {noun}; next: {nxt}, {S.fmt(vals[nxt], m.unit)}).")
        if rank_of(nxt) == 1:
            v.detail.append(f"It is tied with {nxt}.")
    else:
        v.status = NOT_SUPPORTED
        v.summary = (f"Not supported by these rows: {a} ranks {_ordinal(r)} of {n} {noun}{when} at "
                     f"{S.fmt(vals[a], m.unit)}; {ordered[0]} is {word} at {S.fmt(vals[ordered[0]], m.unit)}.")
    return v


def _v_gap(c: Claim, table: Table, profile: Profile, fields: Fields) -> Verdict:
    m = profile.get(c.measures[0])
    group = _group_col(c, fields)
    T = fields.time
    ents = [e.value for e in c.entities]
    if len(ents) < 2 and not c.against_rest and len(c.measures) >= 2 and not c.measure_inferred:
        return _v_gap_measures(c, table, profile, fields)
    if T is not None and c.every and len(ents) >= 2 and group:
        return _v_gap_every(c, table, profile, fields, group)
    if not group or (len(ents) < 2 and not (c.against_rest and ents)):
        return Verdict(CANT_TELL, "gap", "Can't tell from these rows: a gap needs two things the table has, and the "
                       f"claim names {len(ents) or 'none'}" + (f" ({', '.join(ents)})" if ents else "") + ".")
    unit = m.unit
    gran = T.display_granularity if T else None
    # gap over time: widened / narrowed
    if T is not None and c.direction and len(ents) >= 2:
        series = _series(table, T.name, group, m.name)
        a, b = ents[0], ents[1]
        if a not in series or b not in series:
            return Verdict(CANT_TELL, "gap", "Can't tell from these rows: one of the named series has no values.")
        A, B = dict(_window(series[a], c.years)), dict(_window(series[b], c.years))
        ts = sorted(set(A) & set(B))
        if len(ts) < 2:
            return Verdict(CANT_TELL, "gap", "Can't tell from these rows: the two series share fewer than two periods.")
        t0, t1 = ts[0], ts[-1]
        g0, g1 = A[t0] - B[t0], A[t1] - B[t1]
        hi = a if abs(A[t1]) >= abs(B[t1]) else b
        lo = b if hi == a else a
        Hm, Lm = (A, B) if hi == a else (B, A)
        r0, r1 = (Lm[t0] / Hm[t0] * 100 if Hm[t0] else None), (Lm[t1] / Hm[t1] * 100 if Hm[t1] else None)
        widened = abs(g1) > abs(g0)
        ok = widened == (c.direction == "up")
        verb = "widened" if widened else "narrowed"
        s0, s1 = S.fmt(abs(g0), unit), S.fmt(abs(g1), unit)
        v = Verdict(SUPPORTED if ok else NOT_SUPPORTED, "gap",
                    f"{'Supported' if ok else 'Not supported'} by these rows: the gap between {a} and {b} {verb}, "
                    f"from {s0} in {_when(t0, gran)} to {s1} in {_when(t1, gran)}.",
                    column=group, measure=m.name, values={str(_when(t, gran)): A[t] - B[t] for t in ts},
                    claimed=[a, b], actual=[a, b], window=[t0, t1], metric="difference")
        if r0 is not None and r1 is not None:
            ratio_narrowed = r1 > r0
            if ratio_narrowed != (not widened):
                v.detail.append(f"As a ratio it {'narrowed' if ratio_narrowed else 'widened'}: {lo} stood at "
                                f"{r0:.1f}% of {hi} in {_when(t0, gran)} and {r1:.1f}% in {_when(t1, gran)}. "
                                "Say which gap you mean.")
            else:
                v.detail.append(f"As a ratio, {lo} went from {r0:.1f}% to {r1:.1f}% of {hi}.")
        v.callouts = {"__gap__": f"{s1} in {_when(t1, gran)}, " + ("up" if widened else "down") + f" from {s0}"}
        return v
    vals, at = _snapshot(table, profile, group, m.name, T.name if T else None, _at(c))
    when = f" in {_when(at, gran)}" if at is not None and T else ""
    a = ents[0]
    if a not in vals:
        return Verdict(CANT_TELL, "gap", f"Can't tell from these rows: {a} has no value{when}.")
    if c.against_rest and len(ents) < 2:
        others = [g for g in vals if g != a]
        if not others:
            return Verdict(CANT_TELL, "gap", f"Can't tell from these rows: there is nothing but {a} to compare it with.")
        ref = sum(vals[g] for g in others) / len(others)
        b_name, b_val = f"the average of the other {len(others)}", ref
        above_all = all(vals[a] > vals[g] for g in others)
        below_all = all(vals[a] < vals[g] for g in others)
    else:
        b = ents[1]
        if b not in vals:
            return Verdict(CANT_TELL, "gap", f"Can't tell from these rows: {b} has no value{when}.")
        b_name, b_val = b, vals[b]
        above_all = below_all = False
    av = vals[a]
    diff = av - b_val
    more = c.extreme != "less"
    v = Verdict(SUPPORTED, "gap", "", column=group, measure=m.name,
                values={a: av, ("__rest__" if c.against_rest and len(ents) < 2 else b_name): b_val},
                claimed=ents[:2], actual=ents[:2], window=[at, at] if at is not None else None, metric="difference")
    ratio = (av / b_val) if b_val else None
    if c.ratio:
        want = c.ratio if more else 1 / c.ratio
        ok = ratio is not None and (ratio >= want * 0.9 if more else ratio <= want * 1.1)
        rs = f"{ratio:.1f}×" if ratio is not None else "n/a"
        v.status = SUPPORTED if ok else NOT_SUPPORTED
        v.summary = (f"{'Supported' if ok else 'Not supported'} by these rows: {a} ({S.fmt(av, unit)}) is {rs} "
                     f"{b_name} ({S.fmt(b_val, unit)}){when}.")
        if ok and ratio and more and ratio > c.ratio * 1.15:
            v.detail.append(f"It is more than {c.ratio:g}× — closer to {ratio:.1f}×.")
    elif c.extreme in ("more", "less"):
        ok = (diff > 0) if more else (diff < 0)
        rel = abs(diff) / abs(b_val) * 100 if b_val else None
        v.status = SUPPORTED if ok else NOT_SUPPORTED
        v.summary = (f"{'Supported' if ok else 'Not supported'} by these rows: {a} {S.fmt(av, unit)} against "
                     f"{b_name} {S.fmt(b_val, unit)}{when}, a gap of {S.fmt(abs(diff), unit)}"
                     + (f" ({rel:.0f}%)." if rel is not None else "."))
        if c.against_rest and ok and (above_all if more else below_all):
            v.detail.append(f"{a} is {'above' if more else 'below'} every other one, not just the average.")
        elif c.against_rest and ok:
            v.detail.append(f"{a} is {'above' if more else 'below'} the average but not {'above' if more else 'below'} "
                            "every other one.")
    else:
        rel = abs(diff) / max(abs(av), abs(b_val)) * 100 if max(abs(av), abs(b_val)) else 0
        ok = rel >= 5
        v.status = SUPPORTED if ok else NOT_SUPPORTED
        v.summary = (f"{'Supported' if ok else 'Not supported'} by these rows: {a} {S.fmt(av, unit)}, {b_name} "
                     f"{S.fmt(b_val, unit)}{when} — " + (f"a gap of {S.fmt(abs(diff), unit)}." if ok else "close to equal."))
    gap_txt = (f"{ratio:.1f}× {b_name}" if c.ratio and ratio else
               f"{signed(diff, unit)} vs {b_name if len(b_name) < 18 else 'the rest'}")
    v.callouts = {a: gap_txt}
    return v


def _v_share(c: Claim, table: Table, profile: Profile, fields: Fields) -> Verdict:
    m = profile.get(c.measures[0])
    group = _group_col(c, fields)
    if not group:
        return Verdict(CANT_TELL, "share", "Can't tell from these rows: there is no category column to take a share of.")
    fam = _family(c, profile, m, table)
    if fields.time is None and len(fam) >= 2 and c.entities and _one_row_each(table, group):
        return _v_share_row(c, table, profile, fields, group, fam)
    if not _additive(m) and len(fam) >= 2 and c.entities and _one_row_each(table, group):
        return _v_share_row(c, table, profile, fields, group, fam)
    if fields.time is not None and c.direction and c.entities and _additive(m):
        return _v_share_time(c, table, profile, fields, group)
    if not _additive(m) and c.number is not None:
        # "7.9% of Americans had no insurance": the column already is the share, so check the number
        c.kind = "level"
        return _v_level(c, table, profile, fields)
    if not _additive(m):
        return Verdict(CANT_TELL, "share", f"Can't tell from these rows: {lower_label(m.label)} doesn't add up to a total, "
                       "so a share of it has no meaning. A share needs counts or amounts.", column=group, measure=m.name)
    vals, at = _snapshot(table, profile, group, m.name, fields.time.name if fields.time else None, _at(c), how="sum")
    total = sum(v for v in vals.values() if v > 0)
    if not total:
        return Verdict(CANT_TELL, "share", "Can't tell from these rows: the total is zero.")
    shares = {g: v / total * 100 for g, v in vals.items()}
    when = f" in {_when(at, fields.time.display_granularity)}" if at is not None and fields.time else ""
    ents = [e.value for e in c.entities if e.value in shares]
    v = Verdict(CANT_TELL, "share", "", column=group, measure=m.name, values=shares, claimed=ents, metric="share",
                window=[at, at] if at is not None else None)
    v.callouts = {g: f"{s:.0f}% of the total" for g, s in shares.items()}
    top = max(shares, key=shares.get)
    v.actual = ents[:1] or [top]
    if not ents:
        v.summary = (f"Can't tell from these rows which {lower_label(profile.get(group).label)} the claim means; "
                     f"{top} has the largest share{when}, {shares[top]:.0f}%.")
        return v
    a = " and ".join(ents) if len(ents) > 1 else ents[0]
    s = sum(shares[e] for e in ents)
    verb = "are" if len(ents) > 1 else "is"
    base = f"{a} {verb} {s:.1f}% of the {S.fmt(total, m.unit)} total {lower_label(m.label)}{when}"
    if c.threshold is not None:
        op, t = c.threshold_op, c.threshold
        ok = s > t if op == ">" else s < t if op == "<" else abs(s - t) <= 2.5
        v.status = SUPPORTED if ok else NOT_SUPPORTED
        claim_t = {">": "more than", "<": "less than", "≈": "about"}[op]
        v.summary = f"{'Supported' if ok else 'Not supported'} by these rows: {base} (the claim: {claim_t} {t:g}%)."
    elif re.search(r"\b(largest|biggest|most|smallest|least)\b", c.text.lower()):
        most = not re.search(r"\b(smallest|least)\b", c.text.lower())
        want = top if most else min(shares, key=shares.get)
        ok = ents[0] == want
        v.status = SUPPORTED if ok else NOT_SUPPORTED
        v.summary = (f"{'Supported' if ok else 'Not supported'} by these rows: {base}"
                     + ("." if ok else f"; {want} has the {'largest' if most else 'smallest'} share ({shares[want]:.0f}%)."))
    else:
        v.summary = f"Can't tell from these rows what share the claim means; {base}."
    return v


def _v_relationship(c: Claim, table: Table, profile: Profile, fields: Fields) -> Verdict:
    from .explore import spearman
    if len(c.measures) < 2:
        return Verdict(CANT_TELL, "relationship", "Can't tell from these rows: a relationship needs two measures, "
                       "and the claim names one.")
    a, b = profile.get(c.measures[0]), profile.get(c.measures[1])
    A = [parse_number(v) for v in table.column(a.name)]
    B = [parse_number(v) for v in table.column(b.name)]
    pairs = [(x, y) for x, y in zip(A, B) if x is not None and y is not None]
    n = len(pairs)
    if n < 8:
        return Verdict(CANT_TELL, "relationship", f"Can't tell from these rows: {n} rows have both {lower_label(a.label)} "
                       f"and {lower_label(b.label)}; that is too few to say whether they move together.")
    rho = spearman([p[0] for p in pairs], [p[1] for p in pairs])
    if rho is None:
        return Verdict(CANT_TELL, "relationship", "Can't tell from these rows: one of the measures doesn't vary.")
    want = 1 if c.direction != "down" else -1
    strength = "strong" if abs(rho) >= 0.6 else "moderate" if abs(rho) >= 0.3 else "weak"
    ok = abs(rho) >= 0.3 and (rho > 0) == (want > 0)
    together = "rise together" if rho > 0 else "move in opposite directions"
    v = Verdict(SUPPORTED if ok else NOT_SUPPORTED, "relationship",
                f"{'Supported' if ok else 'Not supported'} by these rows: across {n} rows, {lower_label(a.label)} and "
                f"{lower_label(b.label)} {together if strength != 'weak' else 'barely move together'} "
                f"(Spearman ρ = {rho:.2f}, {strength}).", measure=a.name, values={"rho": rho, "n": float(n)},
                metric="spearman")
    if fields.time is not None:
        v.detail.append(f"The rows span several {lower_label(fields.time.label)} values, so time can drive both measures.")
    v.detail.append("Moving together is not one causing the other.")
    return v


def _v_outlier(c: Claim, table: Table, profile: Profile, fields: Fields) -> Verdict:
    m = profile.get(c.measures[0])
    group = _group_col(c, fields)
    if not group:
        return Verdict(CANT_TELL, "outlier", "Can't tell from these rows: there is no category column to single out.")
    vals, at = _snapshot(table, profile, group, m.name, _tcol(fields, group), _at(c))
    if len(vals) < 5:
        return Verdict(CANT_TELL, "outlier", f"Can't tell from these rows: {len(vals)} values are too few to call one unusual.")
    xs = sorted(vals.values())

    def q(p):
        k = (len(xs) - 1) * p
        f = int(k)
        return xs[f] + (xs[min(f + 1, len(xs) - 1)] - xs[f]) * (k - f)
    q1, q3 = q(0.25), q(0.75)
    iqr = q3 - q1
    lo_f, hi_f = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    med = median(xs)
    flagged = [g for g, x in vals.items() if x > hi_f or x < lo_f]
    ents = [e.value for e in c.entities if e.value in vals]
    v = Verdict(CANT_TELL, "outlier", "", column=group, measure=m.name, values=vals, claimed=ents,
                actual=flagged, metric="tukey fences")
    v.callouts = {g: (f"{vals[g] / med:.1f}× the median" if med else S.fmt(vals[g], m.unit)) for g in vals}
    if lo_f < xs[0] and xs[0] >= 0:
        rng = f"values up to {S.fmt(hi_f, m.unit)} are within the usual range (median {S.fmt(med, m.unit)}, Tukey fences)"
    else:
        rng = (f"the usual range runs {S.fmt(lo_f, m.unit)} to {S.fmt(hi_f, m.unit)} "
               f"(median {S.fmt(med, m.unit)}, Tukey fences)")
    if not ents:
        v.summary = ("Can't tell from these rows which one the claim means; "
                     + (f"{', '.join(flagged)} fall outside {rng}." if flagged else f"none falls outside {rng}."))
        return v
    a = ents[0]
    ok = a in flagged
    v.status = SUPPORTED if ok else NOT_SUPPORTED
    v.summary = (f"{'Supported' if ok else 'Not supported'} by these rows: {a} is {S.fmt(vals[a], m.unit)}; {rng}"
                 + ("." if ok else f", and {a} is inside it."))
    return v


# ---------------------------------------------------------------- more claim shapes

def _copy(c: Claim, **kw) -> Claim:
    from dataclasses import replace
    return replace(c, **kw)


def _row_value(table: Table, col: str, c: Claim) -> tuple[float | None, str]:
    """One value of `col`: the claimed entity's row, the only row, or the sum over rows."""
    V = [parse_number(x) for x in table.column(col)]
    if c.entities:
        e = c.entities[0]
        for x, g in zip(V, table.column(e.column)):
            if g == e.value and x is not None:
                return x, f"{e.value}: "
    pres = [x for x in V if x is not None]
    if len(pres) == 1:
        return pres[0], ""
    return (sum(pres), "Summed over rows: ") if pres else (None, "")


def _claim_noun(c: Claim) -> str:
    """The noun right after the named entity: "Defense *spending* grew" -> "spending"."""
    from .claim import CHANGE, DOWN, UP
    if not c.entities:
        return ""
    e = c.entities[0]
    rest = c.text[e.position + len(e.text):] if e.position is not None and e.position >= 0 else ""
    m = re.match(r"\s*(?:'s\s+)?([A-Za-z][a-z-]{3,})", rest)
    if not m or m.group(1).lower() in UP | DOWN | CHANGE | {"has", "had", "have", "was", "were", "is", "are"}:
        return ""
    return m.group(1).capitalize()


_NOUN_STOP = {"the", "a", "an", "total", "overall", "annual", "yearly", "has", "have", "had", "was", "were", "is",
              "are", "every", "each", "all", "our", "its", "their", "this", "that", "u.s.", "us"}
_NOUN_BREAK = {"in", "of", "for", "at", "from", "to", "by", "on", "across", "since", "between", "among", "and", "than"}


def measure_noun(c: Claim | None) -> str:
    """What the claim calls the measure: the words before its verb, without the named
    entity ("Defense *spending* grew" → "spending", "Homicides fell" → "homicides")."""
    from .claim import CHANGE, DOWN, UP
    if c is None:
        return ""
    noun = _claim_noun(c)
    if noun:
        return noun.lower()
    words = re.findall(r"[A-Za-z][\w'.-]*", c.text)
    ent = {w.lower() for e in c.entities for w in (e.text or "").split()}
    out: list[str] = []
    for w in words:
        wl = w.lower().strip(".'")
        if wl in UP | DOWN | CHANGE:
            break
        if wl in _NOUN_BREAK:
            if out:
                break
            continue
        if wl in ent or wl in _NOUN_STOP or re.match(r"^(fy|cy)?\d{2,4}$", wl):
            continue
        out.append(wl)
    return " ".join(out[:3]) if out and len(out) <= 3 else ""


def name_melted_measure(c: Claim | None, table: Table) -> str | None:
    """A wide table melted on load has a `value` column nothing names. When the claim
    names it ("Defense *spending* grew …"), that becomes its label, and a note says
    where the label came from. Returns the label applied, or None."""
    rs = table.reshape
    if c is None or not rs or rs.get("kind") != "melt" or rs.get("value_named"):
        return None
    noun = measure_noun(c)
    col = rs.get("value")
    if not noun or not col:
        return None
    old = table.meta.get(col)
    label = noun[:1].upper() + noun[1:]
    table.meta[col] = FieldMeta(name=col, type=old.type if old else None, unit=old.unit if old else None,
                                title=label, description=old.description if old else None)
    rs["value_label"], rs["value_label_from"] = label, "claim"
    table.notes.append(f"The melted values are labelled “{label}” from the claim; the table itself doesn't say "
                       "what they measure.")
    return label


def _check_size(v: Verdict, c: Claim, d: dict, unit: str | None) -> None:
    """ "fell 18%": the stated size, within rounding."""
    stated = abs(c.number)
    if c.number_unit == "%" and d.get("pct") is not None and unit != "pts":
        actual = abs(d["pct"])
        what = f"{actual:.1f}%"
    else:
        actual = abs(d["abs"])
        what = signed(d["abs"], unit).lstrip("+−")
    dec = len(str(c.number).split(".")[1]) if "." in str(c.number) and not str(c.number).endswith(".0") else 0
    tol = max(0.5 * 10 ** -dec + 1e-9, 0.03 * stated)
    if c.number_op == ">":
        ok = actual > stated
    elif c.number_op == "<":
        ok = actual < stated
    else:
        ok = abs(actual - stated) <= tol
    if ok:
        v.detail.insert(0, f"The size checks out: {what} against the stated {stated:g}"
                        f"{'%' if c.number_unit == '%' else ''}.")
    else:
        v.status = NOT_SUPPORTED
        v.summary = v.summary.replace("Supported by", "Not supported by", 1)
        v.detail.insert(0, f"The direction is right but the size isn't: {what}, not {stated:g}"
                        f"{'%' if c.number_unit == '%' else ''}.")


def _v_gap_measures(c: Claim, table: Table, profile: Profile, fields: Fields) -> Verdict:
    """A gap between two measures: Rivera vs Chen in every poll; men vs women by occupation."""
    A, B = profile.get(c.measures[0]), profile.get(c.measures[1])
    unit = A.unit
    VA = [parse_number(x) for x in table.column(A.name)]
    VB = [parse_number(x) for x in table.column(B.name)]
    T = fields.time
    la, lb = A.label, B.label
    more = c.extreme not in ("less", "least")
    # by category: "the gap is widest in legal occupations"
    group = c.entity_column or (fields.dims[0].name if fields.dims else (fields.label.name if fields.label else None))
    if c.entities and group and T is None:
        G = table.column(group)
        diffs = {g: a - b for g, a, b in zip(G, VA, VB) if g is not None and a is not None and b is not None}
        if not diffs:
            return Verdict(CANT_TELL, "gap", "Can't tell from these rows: no row has both values.")
        big = c.extreme in ("most", "more", None)
        ordered = sorted(diffs, key=lambda g: abs(diffs[g]), reverse=big)
        e = c.entities[0].value
        n = len(ordered)
        r = ordered.index(e) + 1 if e in ordered else None
        word = "widest" if big else "narrowest"
        v = Verdict(SUPPORTED if r == 1 else NOT_SUPPORTED, "gap", "", column=group, measure=A.name,
                    values=diffs, claimed=[e], actual=[ordered[0]], metric="difference")
        v.label = f"Gap: {la} minus {lb}"
        v.callouts = {g: (f"{word.capitalize()} of {n}" if i == 0 else f"{_ordinal(i + 1)} of {n}")
                      for i, g in enumerate(ordered)}
        if r == 1:
            nxt = ordered[1]
            v.summary = (f"Supported by these rows: the gap between {la.lower()} and {lb.lower()} is {word} in {e}, "
                         f"{S.fmt(abs(diffs[e]), unit)} ({_ordinal(1)} of {n}; next: {nxt}, {S.fmt(abs(diffs[nxt]), unit)}).")
        else:
            v.summary = (f"Not supported by these rows: in {e} the gap is {S.fmt(abs(diffs[e]), unit)}"
                         + (f", {_ordinal(r)} of {n}" if r else "") + f"; it is {word} in {ordered[0]} "
                         f"({S.fmt(abs(diffs[ordered[0]]), unit)}).")
        return v
    if T is not None:
        TT = _times(table, T.name)
        rows = sorted((t, a, b, raw) for t, a, b, raw in zip(TT, VA, VB, table.column(T.name))
                      if t is not None and a is not None and b is not None)
        if c.years:
            rows = [r for r in rows if r[0] >= c.years[0] - 1e-9 and (len(c.years) < 2 or r[0] <= c.years[-1] + 1e-9)] or rows
        if len(rows) < 1:
            return Verdict(CANT_TELL, "gap", "Can't tell from these rows: no period has both values.")
        gran = T.display_granularity
        v = Verdict(SUPPORTED, "gap", "", column="__measures__", measure=A.name, claimed=[la, lb], actual=[la, lb],
                    values={raw: a - b for _, a, b, raw in rows}, metric="difference",
                    window=[rows[0][0], rows[-1][0]])
        v.label = f"{la} minus {lb}"
        if c.direction:
            g0, g1 = rows[0][1] - rows[0][2], rows[-1][1] - rows[-1][2]
            widened = abs(g1) > abs(g0)
            ok = widened == (c.direction == "up")
            v.status = SUPPORTED if ok else NOT_SUPPORTED
            v.summary = (f"{'Supported' if ok else 'Not supported'} by these rows: the gap between {la} and {lb} "
                         f"{'widened' if widened else 'narrowed'}, from {S.fmt(abs(g0), unit)} to {S.fmt(abs(g1), unit)}.")
        else:
            lost = [(raw, a, b) for _, a, b, raw in rows if not (a > b if more else a < b)]
            ok = not lost if c.every else ((rows[-1][1] > rows[-1][2]) if more else (rows[-1][1] < rows[-1][2]))
            v.status = SUPPORTED if ok else NOT_SUPPORTED
            ahead = "ahead of" if more else "behind"
            if c.every:
                if ok:
                    v.summary = (f"Supported by these rows: {la} was {ahead} {lb} in all {len(rows)} periods "
                                 f"({_when(rows[0][0], gran)} to {_when(rows[-1][0], gran)}).")
                else:
                    pu = 'pts' if unit == '%' else unit
                    v.marks = {r: (f"{lb} {signed(y - x, pu)}" if x != y else "Tied") for r, x, y in lost[:3]}
                    raw, a, b = lost[0]
                    v.summary = (f"Not supported by these rows: {la} was not {ahead} {lb} in {len(lost)} of {len(rows)} "
                                 f"periods — on {raw}, {la} {S.fmt(a, unit)}, {lb} {S.fmt(b, unit)}.")
            else:
                _, a, b, raw = rows[-1]
                v.summary = (f"{'Supported' if ok else 'Not supported'} by these rows: in the latest period ({raw}), "
                             f"{la} {S.fmt(a, unit)} and {lb} {S.fmt(b, unit)}.")
        last = rows[-1]
        v.callouts = {"__gap__": f"{la} − {lb}: {signed(last[1] - last[2], 'pts' if unit == '%' else unit)}"}
        return v
    # no time, no category: one value each (the only row, or the sums)
    a, _ = _row_value(table, A.name, c)
    b, _ = _row_value(table, B.name, c)
    if a is None or b is None:
        return Verdict(CANT_TELL, "gap", "Can't tell from these rows: one of the two measures has no value.")
    ok = a > b if more else a < b
    return Verdict(SUPPORTED if ok else NOT_SUPPORTED, "gap",
                   f"{'Supported' if ok else 'Not supported'} by these rows: {la} {S.fmt(a, unit)}, {lb} {S.fmt(b, unit)}.",
                   measure=A.name, values={la: a, lb: b}, claimed=[la, lb], actual=[la, lb], metric="difference")


def _v_gap_every(c: Claim, table: Table, profile: Profile, fields: Fields, group: str) -> Verdict:
    """ "A was higher than B in every election since 2008": each period, not just the last."""
    m = profile.get(c.measures[0])
    T = fields.time
    series = _series(table, T.name, group, m.name)
    a, b = c.entities[0].value, c.entities[1].value
    A, B = dict(_window(series.get(a, []), c.years)), dict(_window(series.get(b, []), c.years))
    ts = sorted(set(A) & set(B))
    if not ts:
        return Verdict(CANT_TELL, "gap", "Can't tell from these rows: the two series share no period.")
    more = c.extreme != "less"
    lost = [t for t in ts if not (A[t] > B[t] if more else A[t] < B[t])]
    gran = T.display_granularity
    word = "higher" if more else "lower"
    v = Verdict(NOT_SUPPORTED if lost else SUPPORTED, "gap", "", column=group, measure=m.name, claimed=[a, b],
                actual=[a, b], values={_when(t, gran): A[t] - B[t] for t in ts}, metric="difference",
                window=[ts[0], ts[-1]])
    if lost:
        t = lost[0]
        v.summary = (f"Not supported by these rows: {a} was not {word} than {b} in {len(lost)} of {len(ts)} periods — "
                     f"in {_when(t, gran)}, {a} {S.fmt(A[t], m.unit)} and {b} {S.fmt(B[t], m.unit)}.")
    else:
        v.summary = (f"Supported by these rows: {a} was {word} than {b} in all {len(ts)} periods, "
                     f"{_when(ts[0], gran)} to {_when(ts[-1], gran)}.")
    v.callouts = {a: f"{word.capitalize()} in {len(ts) - len(lost)} of {len(ts)}"}
    return v


def _family(c: Claim, profile: Profile, m, table: Table | None = None) -> list[str]:
    """Measures that are parts of one whole with `m`: harris/trump/other_votes; the five Likert columns.

    Columns in one unit whose rows add up to about 100 are the whole; failing
    that, the largest group of columns sharing a name token with `m`."""
    same = [x.name for x in profile.measures if x.unit and x.unit == m.unit and x.n_present]
    if table is not None and m.name in same and len(same) >= 3:
        sums = []
        for r in table.rows:
            parts = [parse_number(r.get(x)) for x in same]
            if all(p is not None for p in parts):
                sums.append(sum(parts))
        if sums and all(abs(t - 100) <= 2 for t in sums):
            return same
    best: list[str] = []
    for t in sorted(t for t in _name_tokens(m.name) if len(t) >= 3):
        fam = [x.name for x in profile.measures if t in _name_tokens(x.name) and x.n_present]
        others = {x for f in fam for x in _name_tokens(f)} - {t}
        if len(fam) >= 2 and others and len(fam) > len(best):
            best = fam
    if best:
        return best
    return same if len(same) >= 3 else []


def _one_row_each(table: Table, group: str | None) -> bool:
    if not group:
        return False
    vals = [v for v in table.column(group) if v is not None]
    return len(vals) == len(set(vals))


def _v_share_row(c: Claim, table: Table, profile: Profile, fields: Fields, group: str, fam: list[str]) -> Verdict:
    """A share across columns within a row: Harris's share of the vote in a county; "agree" among under-30s."""
    num = [x for x in c.measures if x in fam] or [c.measures[0]]
    if set(num) == set(fam):   # named the whole family: the numerator is the column whose own word is in the claim
        words = set(re.findall(r"[a-z]+", c.text.lower()))
        own = [x for x in fam if (_name_tokens(x) - {t for f in fam for t in _name_tokens(f) if
                                                    sum(t in _name_tokens(g) for g in fam) > 1}) & words]
        num = own or num[:1]
    G = table.column(group)
    shares: dict[str, float] = {}
    for i, g in enumerate(G):
        if g is None:
            continue
        parts = [parse_number(table.rows[i].get(x)) for x in fam]
        tot = sum(p for p in parts if p is not None and p > 0)
        top = sum(parse_number(table.rows[i].get(x)) or 0 for x in num)
        if tot:
            shares[g] = top / tot * 100
    ents = [e.value for e in c.entities if e.value in shares]
    lab = " + ".join(profile.get(x).label for x in num)
    whole = " / ".join(profile.get(x).label for x in fam) if len(fam) <= 3 else f"all {len(fam)} columns"
    v = Verdict(CANT_TELL, "share", "", column=group, measure=num[0], values=shares, claimed=ents, actual=ents[:1],
                metric="share")
    v.label = f"{lab}, share of {whole}" if len(fam) <= 3 else f"{lab}, share of the row total"
    v.parts, v.numerator = list(fam), list(num)
    v.callouts = {g: f"{s:.0f}%" for g, s in shares.items()}
    if not ents:
        v.summary = f"Can't tell from these rows which {lower_label(profile.get(group).label)} the claim means."
        return v
    s = sum(shares[e] for e in ents) / len(ents) if len(ents) > 1 else shares[ents[0]]
    who = " and ".join(ents)
    t, op = c.threshold, c.threshold_op
    if t is None:
        t, op = 50.0, ">"
    ok = s > t if op == ">" else s < t if op == "<" else abs(s - t) <= 2.5
    v.status = SUPPORTED if ok else NOT_SUPPORTED
    v.summary = (f"{'Supported' if ok else 'Not supported'} by these rows: {lab} is {s:.1f}% of "
                 f"{whole if len(fam) <= 3 else 'the total'} in {who} (the claim: "
                 f"{ {'>': 'more than', '<': 'less than', '≈': 'about'}[op]} {t:g}%).")
    return v


def _v_share_time(c: Claim, table: Table, profile: Profile, fields: Fields, group: str) -> Verdict:
    """ "Wind and solar's share grew while coal's collapsed": each named part's share, first period to last."""
    m = profile.get(c.measures[0])
    T = fields.time
    gran = T.display_granularity
    series = _series(table, T.name, group, m.name)
    tot: dict[float, float] = {}
    for pts in series.values():
        for t, x in pts:
            tot[t] = tot.get(t, 0) + max(0.0, x)
    ts = sorted(tot)
    if c.years:
        ts = [t for t in ts if t >= c.years[0] - 1e-9 and (len(c.years) < 2 or t <= c.years[-1] + 1e-9)] or ts
    t0, t1 = ts[0], ts[-1]
    words = re.findall(r"[a-z0-9]+(?:'[a-z]+)?", c.text.lower().replace("’", "'"))
    from .claim import DOWN, UP
    groups: dict[str, list[str]] = {}
    for e in c.entities:
        verb = next((w for w in words[e.position:] if w in UP or w in DOWN), None)
        groups.setdefault(verb or "", []).append(e.value)

    def share(keys, t):
        return sum(dict(series.get(k, [])).get(t, 0) for k in keys) / tot[t] * 100 if tot.get(t) else 0.0

    oks, parts = [], []
    for verb, keys in groups.items():
        a, b = share(keys, t0), share(keys, t1)
        want = "down" if verb in DOWN else "up"
        oks.append((b > a) == (want == "up"))
        parts.append(f"{' + '.join(keys)} went from {a:.1f}% to {b:.1f}%")
    ok = all(oks)
    shares_t1 = {k: share([k], t1) for k in series}
    v = Verdict(SUPPORTED if ok else NOT_SUPPORTED, "share",
                f"{'Supported' if ok else 'Not supported'} by these rows: as a share of total {lower_label(m.label)}, "
                + "; ".join(parts) + f" ({_when(t0, gran)} to {_when(t1, gran)}).",
                column=group, measure=m.name, values=shares_t1, claimed=[e.value for e in c.entities],
                actual=[e.value for e in c.entities], metric="share-over-time", window=[t0, t1])
    v.callouts = {k: f"{share([k], t0):.0f}% → {share([k], t1):.0f}%" for k in series}
    v.label = f"Share of total {lower_label(m.label)}"
    return v


def _order_key(label: str):
    from .claim import _range_of
    r = _range_of(label)
    return (0, r[0]) if r else (1, 0.0)


def _v_ordered(c: Claim, table: Table, profile: Profile, fields: Fields) -> Verdict:
    """ "Coverage rises with age in every state": along an ordered category, within each group."""
    from .explore import spearman
    m = profile.get(c.measures[0])
    ax = profile.get(c.axis)
    levels = sorted(dict.fromkeys(v for v in table.column(ax.name) if v is not None), key=_order_key)
    pos = {lv: i for i, lv in enumerate(levels)}
    other = next((d.name for d in fields.dims if d.name != ax.name), None)
    G = table.column(other) if other else ["__all__"] * len(table)
    V = [parse_number(x) for x in table.column(m.name)]
    groups: dict[str, list[tuple[int, float]]] = {}
    for g, lv, x in zip(G, table.column(ax.name), V):
        if g is not None and lv is not None and x is not None:
            groups.setdefault(g, []).append((pos[lv], x))
    want = 1 if c.direction != "down" else -1
    rhos = {g: spearman([p for p, _ in pts], [x for _, x in pts]) for g, pts in groups.items() if len(pts) >= 3}
    rhos = {g: r for g, r in rhos.items() if r is not None}
    if not rhos:
        return Verdict(CANT_TELL, "trend", f"Can't tell from these rows: too few {lower_label(ax.label)} levels per group.")
    agree = [g for g, r in rhos.items() if r * want > 0.3]
    need = len(rhos) if (c.every or other) else 1
    ok = len(agree) >= need
    noun = _plural(profile.get(other).label) if other else "series"
    v = Verdict(SUPPORTED if ok else NOT_SUPPORTED, "trend",
                f"{'Supported' if ok else 'Not supported'} by these rows: {lower_label(m.label)} "
                f"{'rises' if want > 0 else 'falls'} with {lower_label(ax.label)} in {len(agree)} of {len(rhos)} {noun} "
                f"(Spearman ρ by {lower_label(ax.label)} order, median {sorted(rhos.values())[len(rhos) // 2]:.2f}).",
                column=other, measure=m.name, values=rhos, metric="spearman")
    # say where it isn't step by step, and from which level on it is
    for pts in groups.values():
        pts.sort()
    dips = {g: [i for i in range(len(pts) - 1) if (pts[i + 1][1] - pts[i][1]) * want < 0] for g, pts in groups.items()}
    if any(dips.values()):
        g0 = next(g for g, d in dips.items() if d)
        v.detail.append(f"Not step by step: in {g0 if other else 'the data'} it goes the other way at "
                        f"{', '.join(levels[groups[g0][i + 1][0]] for i in dips[g0][:3])}.")
        start = max((d[-1] + 1 for d in dips.values() if d), default=0)
        if start < len(levels) - 1:
            tail_ok = sum(1 for g, pts in groups.items() if all((pts[i + 1][1] - pts[i][1]) * want > 0
                                                                for i in range(len(pts) - 1) if pts[i][0] >= start))
            v.detail.append(f"From {levels[start]} on, it {'rises' if want > 0 else 'falls'} at every step in "
                            f"{tail_ok} of {len(groups)} {noun}.")
    return v


def _v_spread(c: Claim, table: Table, profile: Profile, fields: Fields) -> Verdict:
    """ "Scores at Lincoln vary far more than at any other school": standard deviation per group."""
    from statistics import pstdev
    m = profile.get(c.measures[0])
    group = c.entity_column
    acc: dict[str, list[float]] = {}
    for g, x in zip(table.column(group), (parse_number(v) for v in table.column(m.name))):
        if g is not None and x is not None:
            acc.setdefault(g, []).append(x)
    sds = {g: pstdev(xs) for g, xs in acc.items() if len(xs) >= 3}
    if len(sds) < 2:
        return Verdict(CANT_TELL, "spread", "Can't tell from these rows: too few rows per group to compare spread.")
    most = c.extreme != "least"
    ordered = sorted(sds, key=sds.get, reverse=most)
    e = c.entities[0].value
    ok = ordered[0] == e
    word = "widest" if most else "narrowest"
    nxt = ordered[1] if ordered[0] == e else ordered[0]
    v = Verdict(SUPPORTED if ok else NOT_SUPPORTED, "spread",
                f"{'Supported' if ok else 'Not supported'} by these rows: {e}'s {lower_label(m.label)} has a standard "
                f"deviation of {S.fmt(sds[e], m.unit)} ({len(acc[e])} rows), the {word if ok else _ordinal(ordered.index(e) + 1)} "
                f"of {len(sds)}" + (f"; next: {nxt}, {S.fmt(sds[nxt], m.unit)}." if ok else
                                     f"; {ordered[0]} varies {'most' if most else 'least'} ({S.fmt(sds[ordered[0]], m.unit)})."),
                column=group, measure=m.name, values=sds, claimed=[e], actual=[ordered[0]], metric="standard deviation")
    v.callouts = {g: f"SD {S.fmt(s, m.unit)}" for g, s in sds.items()}
    return v


def _v_distribution(c: Claim, table: Table, profile: Profile, fields: Fields) -> Verdict:
    """ "Income is right-skewed: the mean is well above the median"."""
    from statistics import mean, pstdev
    m = profile.get(c.measures[0])
    xs = [x for x in (parse_number(v) for v in table.column(m.name)) if x is not None]
    if len(xs) < 10:
        return Verdict(CANT_TELL, "distribution", f"Can't tell from these rows: {len(xs)} values are too few to call a shape.")
    mu, md, sd = mean(xs), median(xs), pstdev(xs)
    skew = 3 * (mu - md) / sd if sd else 0.0
    right = c.direction != "down"
    ok = skew > 0.1 if right else skew < -0.1
    side = "above" if mu > md else "below"
    return Verdict(SUPPORTED if ok else NOT_SUPPORTED, "distribution",
                   f"{'Supported' if ok else 'Not supported'} by these rows: across {len(xs):,} rows the mean "
                   f"{lower_label(m.label)} ({S.fmt(mu, m.unit)}) is {side} the median ({S.fmt(md, m.unit)}); "
                   f"Pearson skewness {skew:+.2f}.", measure=m.name, values={"mean": mu, "median": md, "skew": skew},
                   metric="pearson second skewness")


def _v_peak(c: Claim, table: Table, profile: Profile, fields: Fields) -> Verdict:
    """ "London's admissions peaked before the North West's"."""
    T = fields.time
    m = profile.get(c.measures[0])
    if T is None or not c.entities:
        return Verdict(CANT_TELL, "peak", "Can't tell from these rows: a peak needs a time column and a named series.")
    gran = T.display_granularity
    group = c.entity_column
    series = _series(table, T.name, group, m.name)
    hi = c.direction != "down"
    pk = {g: (max if hi else min)(pts, key=lambda p: p[1]) for g, pts in series.items() if pts}
    ents = [e.value for e in c.entities if e.value in pk]
    if not ents:
        return Verdict(CANT_TELL, "peak", "Can't tell from these rows: the named series has no values.")
    word = "peaked" if hi else "bottomed out"
    desc = "; ".join(f"{g} {word} in {_when(pk[g][0], gran)} at {S.fmt(pk[g][1], m.unit)}" for g in ents)
    v = Verdict(CANT_TELL, "peak", "", column=group, measure=m.name, values={g: pk[g][0] for g in pk},
                claimed=ents, actual=ents)
    v.callouts = {g: f"Peak: {_when(pk[g][0], gran)}" for g in ents}
    if len(ents) >= 2 and c.extreme in ("before", "after"):
        a, b = ents[0], ents[1]
        ok = pk[a][0] < pk[b][0] if c.extreme == "before" else pk[a][0] > pk[b][0]
        v.status = SUPPORTED if ok else NOT_SUPPORTED
        v.summary = f"{'Supported' if ok else 'Not supported'} by these rows: {desc}."
    else:
        v.summary = f"Can't tell from these rows what the peak is compared with; {desc}."
    return v


def _v_level(c: Claim, table: Table, profile: Profile, fields: Fields) -> Verdict:
    """One number against a stated value: "the unemployment rate is above 5%", "7.9% had no insurance"."""
    m = profile.get(c.measures[0])
    T = fields.time
    if c.entities and c.entity_column:
        vals, at = _snapshot(table, profile, c.entity_column, m.name, _tcol(fields, c.entity_column), _at(c))
        x = vals.get(c.entities[0].value)
        is_time = T is not None and c.entity_column == T.name or str(c.entities[0].value) == str(c.at_year)
        who = f"In {c.entities[0].value}, " if is_time else f"{c.entities[0].value}: "
    elif T is not None:
        s = _series(table, T.name, None, m.name).get("__all__", [])
        pick = [p for p in s if c.at_year and int(p[0]) == c.at_year] or s[-1:]
        x = pick[-1][1] if pick else None
        who = f"In {_when(pick[-1][0], T.display_granularity)}, " if pick else ""
    else:
        x, who = _row_value(table, m.name, c)
    if x is None:
        return Verdict(CANT_TELL, "level", "Can't tell from these rows: no value to compare with the claim.")
    stated = c.number
    if c.number_unit == "%" and m.unit != "%" and 0 <= abs(x) <= 1 and stated > 1:
        x = x * 100   # a 0–1 proportion against a stated percent
    dec = len(str(stated).split(".")[1]) if "." in str(stated) and not str(stated).endswith(".0") else 0
    tol = max(0.5 * 10 ** -dec + 1e-9, 0.02 * abs(stated))
    op = c.number_op or "≈"
    ok = x > stated if op == ">" else x < stated if op == "<" else abs(x - stated) <= tol
    unit = m.unit if m.unit else ("%" if c.number_unit == "%" else None)
    claim_s = {">": "above", "<": "below", "≈": "about"}[op]
    v = Verdict(SUPPORTED if ok else NOT_SUPPORTED, "level",
                f"{'Supported' if ok else 'Not supported'} by these rows: {who}{lower_label(m.label)} is {S.fmt(x, unit)} "
                f"(the claim: {claim_s} {S.fmt(stated, '%' if c.number_unit == '%' else unit)}).",
                measure=m.name, values={"value": x, "stated": stated}, metric="level")
    return v


# ---------------------------------------------------------------- encoding: emphasis + derived views

def emphasis(c: Claim | None, v: Verdict | None) -> dict[str, Any] | None:
    """Which marks to emphasize and what to say on them.

    The claimed series first; when the rows single out a different one (the
    claim isn't supported, or the claim names none), that one too, so the
    reader sees both."""
    if c is None:
        return None
    col = (v.column if v and v.column else None) or c.entity_column
    keys: list[str] = []
    if v and v.kind == "gap" and v.claimed:
        keys = [k for k in v.claimed]
    else:
        keys = [e.value for e in c.entities] if c.entities else []
        if v and v.status in (NOT_SUPPORTED, CANT_TELL, QUESTION):
            keys += [a for a in v.actual if a not in keys]
    keys = list(dict.fromkeys(k for k in keys if k))[:3]
    if not keys or not col:
        return None
    callouts = {}
    if v:
        for k in keys:
            if k in v.callouts:
                callouts[k] = v.callouts[k]
        if "__gap__" in v.callouts:
            callouts["__gap__"] = v.callouts["__gap__"]
    ranked = {k: v.rank_callouts[k] for k in keys if v and k in v.rank_callouts}
    return {"column": col, "keys": keys, "callouts": callouts, **({"callouts_change": ranked} if ranked else {})}


def _derived(table: Table, name: str, cols: list[str], rows: list[dict[str, str | None]],
             meta: dict[str, FieldMeta], states: dict[str, list[str | None]] | None = None) -> Table:
    keep = {k: table.meta[k] for k in cols if k in table.meta}
    keep.update(meta)
    st = {k: v for k, v in (states or {}).items() if any(x is not None for x in v)}
    return Table(columns=cols, rows=rows, source=table.source, name=name, meta=keep, package=table.package,
                 states=st)


def _num_s(x: float) -> str:
    return f"{x:.6g}"


def claim_views(c: Claim | None, v: Verdict | None, table: Table, profile: Profile, fields: Fields,
                options: list[Option]) -> list[tuple[Option, Table]]:
    """Views that show the claim on its own terms, as (option, derived table) pairs."""
    if c is None or v is None or c.kind is None or v.status == CANT_TELL and not v.values:
        return []
    if v.kind and v.kind != c.kind:
        c = _copy(c, kind=v.kind)   # the verdict re-read the claim (a growth claim on a change column is a ranking)
    T = fields.time
    m = profile.get(v.measure or c.measures[0]) if (v.measure or c.measures) else None
    if m is None:
        return []
    best = max((o.score for o in options if o.drawable and o.is_chart), default=100)
    out: list[tuple[Option, Table]] = []
    gran = T.display_granularity if T else None
    traw: dict[float, str] = {}
    if T is not None:
        for t, raw in zip(_times(table, T.name), table.column(T.name)):
            if t is not None and raw is not None:
                traw.setdefault(t, raw)

    if c.kind == "growth" and T is not None and v.column and len(v.values) >= 2 and v.window:
        series = _series(table, T.name, v.column, m.name)
        gaps = _gaps(table, T.name, v.column, m.name)
        points = m.unit == "%"
        rows = []
        cstates: list[str | None] = []
        base_t = v.window[0]
        for g, pts in series.items():
            w = _window(pts, c.years)
            if len(w) < 2:
                continue
            a = w[0][1]
            if not points and not (a and a > 0):
                continue
            for t, x in _with_gaps(w, gaps.get(g, {})):
                # a suppressed or missing period stays a gap in the change, never a joined-up line
                val = None if x is None else (x - a if points else (x / a - 1) * 100)
                rows.append({T.name: traw.get(t, _time_str(t, gran)), v.column: g,
                             "__change__": _num_s(val) if val is not None else None})
                cstates.append(gaps[g][t] if x is None else None)
        since = _when(base_t, gran)
        label = f"Change in {lower_label(m.label)} since {since}"
        unit = "percentage points" if points else "%"
        dt = _derived(table, f"{table.name}-change", [T.name, v.column, "__change__"], rows,
                      {"__change__": FieldMeta(name="__change__", title=label, unit=unit, type="number")},
                      {"__change__": cstates})
        what = "percentage-point change" if points else "percent change"
        o = _opt("line-chart", best + 10,
                 f"The claim is about a rate of change (“{' '.join(_cue_words(c))}”), so every "
                 f"{lower_label(profile.get(v.column).label)} starts at zero in {since} and the lines show {what}. "
                 "On the raw levels, a series that starts higher can look like it grew more when it didn't.",
                 {"x": T.name, "y": "__change__", "series": v.column}, variant="change")
        o.transform = {"kind": "points-change" if points else "percent-change", "base": since, "measure": m.name,
                       "signed": True, "label": label}
        out.append((o, dt))

    elif c.kind == "gap" and v.column == "__measures__" and T is not None and v.values:
        # two measures over time: draw the margin itself, on zero
        rows = [{T.name: raw, "__gap__": _num_s(x)} for raw, x in v.values.items()]
        dt = _derived(table, f"{table.name}-gap", [T.name, "__gap__"], rows,
                      {"__gap__": FieldMeta(name="__gap__", title=v.label or "Gap", type="number",
                                            unit="percentage points" if m.unit == "%" else m.unit)})
        a, b = v.claimed[0], v.claimed[1]
        o = _opt("line-chart", best + 10,
                 f"The claim is about who leads, so this draws the margin ({a} minus {b}) on a zero baseline: "
                 f"above zero {a} leads, below it {b} does. Two close lines hide the crossings.",
                 {"x": T.name, "y": "__gap__"}, variant="difference")
        o.transform = {"kind": "difference", "minuend": a, "subtrahend": b, "measure": m.name, "label": v.label}
        if v.marks:
            o.transform["marks"] = dict(v.marks)
        out.append((o, dt))

    elif c.kind == "gap" and v.metric == "difference" and T is None and v.column and v.column != "__measures__" \
            and v.label and v.values:
        # a gap between two measures, per category: the difference as sorted bars
        rows = [{v.column: g, "__gap__": _num_s(x)} for g, x in v.values.items()]
        dt = _derived(table, f"{table.name}-gap", [v.column, "__gap__"], rows,
                      {"__gap__": FieldMeta(name="__gap__", title=v.label, unit=m.unit, type="number")})
        o = _opt("bar-chart", best + 10,
                 f"The claim is about where the gap is {'widest' if c.extreme != 'least' else 'narrowest'}, so each "
                 "bar is the gap itself, sorted. Two bars per category make the reader do the subtraction.",
                 {"x": v.column, "y": "__gap__"}, variant="difference")
        o.transform = {"kind": "difference", "label": v.label, "measure": m.name}
        out.append((o, dt))

    elif c.kind == "share" and v.metric == "share-over-time" and T is not None and v.column:
        series = _series(table, T.name, v.column, m.name)
        gaps = _gaps(table, T.name, v.column, m.name)
        # a period with a part withheld has no known total: every share there is a gap, not a guess
        holed = {t: next((gs[t] for gs in gaps.values() if t in gs and gs[t]), None)
                 for gs in gaps.values() for t in gs}
        tot: dict[float, float] = {}
        for pts in series.values():
            for t, x in pts:
                tot[t] = tot.get(t, 0) + max(0.0, x)
        rows, sstates = [], []
        for g, pts in series.items():
            for t, x in _with_gaps(pts, gaps.get(g, {})):
                if t in holed or x is None:
                    rows.append({T.name: traw.get(t, _time_str(t, gran)), v.column: g, "__share__": None})
                    sstates.append(gaps.get(g, {}).get(t) or holed.get(t))
                elif tot.get(t):
                    rows.append({T.name: traw.get(t, _time_str(t, gran)), v.column: g,
                                 "__share__": f"{x / tot[t] * 100:.2f}"})
                    sstates.append(None)
        label = v.label or "Share of total"
        dt = _derived(table, f"{table.name}-share", [T.name, v.column, "__share__"], rows,
                      {"__share__": FieldMeta(name="__share__", title=label, unit="%", type="number")},
                      {"__share__": sstates})
        o = _opt("line-chart", best + 10,
                 f"The claim is about shares changing, so each line is its percent of the total {lower_label(m.label)} "
                 "each period. Raw amounts would mix the shift in shares with growth in the total.",
                 {"x": T.name, "y": "__share__", "series": v.column}, variant="share")
        o.transform = {"kind": "share", "measure": m.name, "label": label}
        out.append((o, dt))

    elif c.kind == "gap" and T is not None and v.column and c.direction and len(v.claimed) >= 2:
        a, b = v.claimed[0], v.claimed[1]
        series = _series(table, T.name, v.column, m.name)
        A, B = dict(_window(series.get(a, []), c.years)), dict(_window(series.get(b, []), c.years))
        ts = sorted(set(A) & set(B))
        hi, lo = (a, b) if (A and B and A[ts[-1]] >= B[ts[-1]]) else (b, a)
        H, L = (A, B) if hi == a else (B, A)
        gaps = _gaps(table, T.name, v.column, m.name)
        holes = {t: gaps.get(a, {}).get(t) or gaps.get(b, {}).get(t)
                 for t in set(gaps.get(a, {})) | set(gaps.get(b, {})) if ts and ts[0] < t < ts[-1]}
        rows, gstates = [], []
        for t in sorted(set(ts) | set(holes)):
            ok = t in H and t in L and t not in holes
            rows.append({T.name: traw.get(t, _time_str(t, gran)), "__gap__": _num_s(H[t] - L[t]) if ok else None})
            gstates.append(None if ok else holes.get(t))
        label = f"{hi} minus {lo}"
        dt = _derived(table, f"{table.name}-gap", [T.name, "__gap__"], rows,
                      {"__gap__": FieldMeta(name="__gap__", title=f"Gap: {label}", unit=m.unit, type="number")},
                      {"__gap__": gstates})
        o = _opt("line-chart", best + 10,
                 f"The claim is about a gap changing over time, so this draws the gap itself ({hi} minus {lo}) "
                 "on a zero baseline. Two lines drifting apart or together are hard to judge by eye.",
                 {"x": T.name, "y": "__gap__"}, variant="difference")
        o.transform = {"kind": "difference", "minuend": hi, "subtrahend": lo, "measure": m.name, "label": f"Gap: {label}"}
        out.append((o, dt))

    elif T is not None and v.column and v.values and v.column != T.name and v.column != "__measures__" and (
            c.kind in ("ranking", "outlier") or (c.kind == "gap" and not c.direction and not c.every and v.window)):
        if c.kind == "ranking":
            vals, at, when, _how = _rank_values(c, table, profile, fields, v.column, m.name)
            when = when.replace(" in ", "", 1).replace(" over ", "", 1).strip()
        else:
            vals, at = _snapshot(table, profile, v.column, m.name, T.name, _at(c))
            when = _when(at, gran)
        rows = [{v.column: g, m.name: _num_s(x)} for g, x in vals.items()]
        dt = _derived(table, f"{table.name}-latest", [v.column, m.name], rows, {})
        why = {"ranking": "The claim ranks them, so sorted bars of the "
                          f"{when} values put the claimed one in its place.",
               "outlier": f"The claim singles one out, so sorted bars of the {when} values show how far it sits from the rest.",
               "gap": f"The claim compares them, so bars of the {when} values on a zero baseline show the gap at its true size."}
        o = _opt("bar-chart", best + 10, why[c.kind], {"x": v.column, "y": m.name}, variant="latest")
        o.transform = {"kind": "latest", "at": when, "measure": m.name}
        out.append((o, dt))

    elif T is None and c.kind in ("ranking", "outlier") and v.column and v.values:
        # No time: the sorted bars of the raw rows are the claim's view. Promote them, or add them
        # when the ranking didn't offer bars (many labelled rows), with the claimed bar kept past any cut.
        why = ("The claim ranks them, so sorted bars put the claimed one in its place." if c.kind == "ranking"
               else "The claim singles one out, so sorted bars show how far it sits from the rest.")
        bar = next((o for o in options if o.form == "bar-chart" and o.roles.get("x") == v.column
                    and o.roles.get("y") == m.name and o.drawable), None)
        if bar is not None:
            bar.score = max(bar.score, best + 10)
            bar.reason = why + " " + bar.reason
        else:
            many = len(v.values) > 25
            o = _opt("bar-chart", best + 10, why + (" The top values are drawn, plus the claimed one wherever it ranks." if many else ""),
                     {"x": v.column, "y": m.name}, variant="top" if many else None)
            out.append((o, table))

    elif c.kind == "share" and v.metric == "share" and v.column and v.values:
        rows = [{v.column: g, "__share__": f"{s:.1f}"} for g, s in v.values.items()]
        when = f", {_when(v.window[0], gran)}" if v.window and T else ""
        label = v.label or f"Share of total {lower_label(m.label)}{when}"
        dt = _derived(table, f"{table.name}-share", [v.column, "__share__"], rows,
                      {"__share__": FieldMeta(name="__share__", title=label, unit="%", type="number")})
        o = _opt("bar-chart", best + 10,
                 "The claim is about a share of the whole, so each bar is its percent of the total "
                 f"{lower_label(m.label)}{when}, sorted, on a zero baseline.", {"x": v.column, "y": "__share__"}, variant="share")
        o.transform = {"kind": "share", "measure": m.name, "label": label}
        out.append((o, dt))
        if v.parts and 3 <= len(v.parts) <= 7 and _one_row_each(table, v.column):
            out.append(_parts_view(c, v, table, profile, best))
    return out


def _parts_view(c: Claim, v: Verdict, table: Table, profile: Profile, best: float) -> tuple[Option, Table]:
    """Every row split into its parts (the five Likert answers), each bar summing to 100%,
    with the parts the claim counts in accent and the rest gray."""
    rows = []
    labels = {x: profile.get(x).label for x in v.parts}
    for r in table.rows:
        g = r.get(v.column)
        parts = [parse_number(r.get(x)) for x in v.parts]
        tot = sum(p for p in parts if p is not None and p > 0)
        if g is None or not tot:
            continue
        for x, p in zip(v.parts, parts):
            rows.append({v.column: g, "__part__": labels[x],
                         "__pct__": _num_s(p / tot * 100) if p is not None else None})
    dt = _derived(table, f"{table.name}-parts", [v.column, "__part__", "__pct__"], rows,
                  {"__part__": FieldMeta(name="__part__", title="Answer" if len(v.parts) >= 4 else "Part", type="string"),
                   "__pct__": FieldMeta(name="__pct__", title="Percent of each row", unit="%", type="number")})
    num = [labels[x] for x in v.numerator]
    o = _opt("stacked-bar", best + 12,
             f"The claim counts some answers against the whole, so each {lower_label(profile.get(v.column).label)} "
             f"is one bar split into its {len(v.parts)} parts, summing to 100%; "
             f"{' and '.join(num)} {'are' if len(num) > 1 else 'is'} in color, the rest gray, "
             "and the number at the end of each bar is their total.",
             {"x": v.column, "series": "__part__", "y": "__pct__"}, variant="parts")
    o.transform = {"kind": "share", "label": "Percent of each row", "parts": [labels[x] for x in v.parts],
                   "numerator": num, "threshold": c.threshold if c.threshold is not None else 50.0}
    return o, dt


def _time_str(t: float, gran: str | None) -> str:
    return S.fmt_time(t, gran)


def _cue_words(c: Claim) -> list[str]:
    words = [w for w in c.text.split() if w.lower().strip(".,;:!?") in
             {x for x in c.cues if " " not in x}]
    return words[:3] or c.cues[:2]


# ---------------------------------------------------------------- the base under a claimed value

_SAMPLE_NAME = re.compile(r"(^n$|^n_|_n$|respond|sample|^obs|observations|interview|surveyed)", re.I)


def base_note(c: Claim | None, v: Verdict | None, table: Table, profile: Profile) -> dict[str, Any] | None:
    """A note when a claimed (or winning) value rests on a small base.

    Looks for a sample-size or population column beside the measure. A row whose
    base is under 100 respondents, or under 2% of the median population, gets a
    note with its base — and, for a survey, the 95% margin of error — because a
    rate on few people swings on a handful of them."""
    from .rank import is_denominator

    if c is None or v is None:
        return None
    if v.column == "__measures__" and v.metric == "difference" and len(c.measures) >= 2:
        return _poll_note(c, v, table, profile)
    col = v.column or c.entity_column
    if not col or col not in table.columns or not _one_row_each(table, col):
        return None
    keys = list(dict.fromkeys([e.value for e in c.entities if e.column == col] + list(v.actual or [])))
    if not keys:
        return None
    measure = profile.get(v.measure or (c.measures[0] if c.measures else ""))
    bases = [p for p in profile.columns if p.role == "measure" and is_denominator(p)
             and (measure is None or p.name != measure.name)]
    if not bases:
        return None
    b = bases[0]
    sample = bool(_SAMPLE_NAME.search(b.name))
    vals = {g: parse_number(x) for g, x in zip(table.column(col), table.column(b.name)) if g is not None}
    pres = [x for x in vals.values() if x is not None and x > 0]
    if len(pres) < 3:
        return None
    mid = median(pres)
    for k in keys:
        n = vals.get(k)
        if n is None or n <= 0:
            continue
        if sample and n < 100:
            p = None
            if measure is not None:
                x = dict(zip(table.column(col), table.column(measure.name))).get(k)
                x = parse_number(x) if x is not None else None
                if x is not None:
                    p = x / 100 if (measure.unit == "%" or x > 1) else x
            p = p if p is not None and 0 < p < 1 else 0.5
            moe = 1.96 * (p * (1 - p) / n) ** 0.5 * 100
            who = "respondents" if "respond" in b.name.lower() else "in the sample"
            detail = (f"Small sample: {k} rests on n={n:.0f} {who} (the median group has {mid:.0f}), "
                      f"a margin of error of about ±{moe:.0f} points.")
            return {"check": "small-base", "severity": "warn", "applied": True,
                    "misread": "A rate from a few dozen people can lead or trail by chance alone.",
                    "fix": "State the sample size beside the claim, or pool small groups.",
                    "detail": detail, "values": {"n": n, "median_n": mid, "moe_points": round(moe, 1)}}
        if not sample and n < 0.02 * mid:
            detail = (f"Small population: {k} has {S.fmt(n, None)} people (the median is "
                      f"{S.fmt(mid, None)}), so a per-person figure swings on a few cases or payments.")
            return {"check": "small-base", "severity": "warn", "applied": True,
                    "misread": "A per-person rate on a tiny base looks extreme because the denominator is tiny.",
                    "fix": "Show the denominator beside the rate, or flag the smallest units.",
                    "detail": detail, "values": {"n": n, "median_n": mid}}
    return None


def _poll_note(c: Claim, v: Verdict, table: Table, profile: Profile) -> dict[str, Any] | None:
    """The sampling margin on a lead between two shares measured in the same poll."""
    from .rank import is_denominator

    base = next((p for p in profile.columns if p.role == "measure" and is_denominator(p)
                 and _SAMPLE_NAME.search(p.name)), None)
    a, b = profile.get(c.measures[0]), profile.get(c.measures[1])
    if base is None or a is None or b is None or "%" not in (a.unit, b.unit):
        return None
    margins, inside = [], 0
    ns = []
    for r in table.rows:
        n, x, y = (parse_number(r.get(k)) for k in (base.name, a.name, b.name))
        if not n or x is None or y is None or n <= 0:
            continue
        p1, p2 = x / 100, y / 100
        moe = 1.96 * max(0.0, (p1 + p2 - (p1 - p2) ** 2) / n) ** 0.5 * 100
        margins.append(moe)
        ns.append(n)
        inside += abs(x - y) <= moe
    if not margins:
        return None
    lo, hi = min(margins), max(margins)
    span = f"±{lo:.0f}" if round(lo) == round(hi) else f"±{lo:.0f} to ±{hi:.0f}"
    detail = (f"Margin of error: each poll's lead carries about {span} points (n={min(ns):,.0f} to {max(ns):,.0f}); "
              f"{inside} of {len(margins)} leads are inside it.")
    return {"check": "small-base", "severity": "warn", "applied": True,
            "misread": "A lead smaller than its sampling margin of error can flip from poll to poll by chance.",
            "fix": "Read the run of polls, not one; say the margin beside any single lead.",
            "detail": detail, "values": {"moe_min": round(lo, 1), "moe_max": round(hi, 1), "inside": inside,
                                         "polls": len(margins)}}
