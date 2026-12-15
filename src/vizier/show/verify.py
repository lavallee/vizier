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
from dataclasses import asdict, dataclass, field
from statistics import median
from typing import Any

from . import svg as S
from .claim import Claim
from .profile import Profile, parse_number, parse_time
from .rank import Fields, Option, _opt
from .table import FieldMeta, Table

SUPPORTED, NOT_SUPPORTED, CANT_TELL, QUESTION = "supported", "not-supported", "cant-tell", "question"
_NOT_ADDITIVE = re.compile(r"(median|mean|average|avg|rate|ratio|index|per[_\s]|pct|percent|share|price|rent|score)", re.I)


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
    #: callouts for a view whose labels already carry the value (the percent-change view)
    rank_callouts: dict[str, str] = field(default_factory=dict)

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
          "share": _v_share, "relationship": _v_relationship, "outlier": _v_outlier}[c.kind]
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
        v.detail.append(f"The claim doesn't name a measure; it was checked against {m.label.lower()}.")
    return v


def _group_col(c: Claim, fields: Fields) -> str | None:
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
    gran = T.granularity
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
    what = m.label.lower() if not by_measure else ""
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
    if T is None:
        return Verdict(CANT_TELL, "trend", f"Can't tell from these rows: a claim that {m.label.lower()} "
                       f"{'rose' if c.direction != 'down' else 'fell'} needs a time column, and this table has none.")
    gran = T.granularity
    group = c.entity_column
    series = _series(table, T.name, group, m.name)
    keys = [e.value for e in c.entities if e.value in series] if group else []
    if group and not keys:
        return Verdict(CANT_TELL, "trend", "Can't tell from these rows: the series the claim names has no values.")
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
    name = (k + "'s " if k != "__all__" else "") + m.label.lower()
    name = name[:1].upper() + name[1:]
    a_s, b_s = S.fmt(d["a"], m.unit), S.fmt(d["b"], m.unit)
    span = f"{_when(d['t0'], gran)} to {_when(d['t1'], gran)}"
    head = "Supported" if ok else "Not supported"
    body = f"{name} went from {a_s} to {b_s}, {span}: {change}{pct}." if not flat else \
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
    pk, tr = d["peak"], d["trough"]
    if ok and c.direction != "down" and pk[0] < d["t1"] and pk[1] > d["b"] * 1.02:
        v.detail.append(f"Not a straight climb: it peaked at {S.fmt(pk[1], m.unit)} in {_when(pk[0], gran)}.")
    if ok and c.direction == "down" and tr[0] < d["t1"] and tr[1] < d["b"] * 0.98:
        v.detail.append(f"Not a straight fall: it bottomed at {S.fmt(tr[1], m.unit)} in {_when(tr[0], gran)}.")
    if not c.entities and fields.dims:
        dim = fields.dims[0].name
        per = _changes(_series(table, T.name, dim, m.name), c.years)
        same = [g for g, x in per.items() if (x["abs"] > 0) == (c.direction != "down")]
        v.detail.append(f"Averaged across {len(per)} {_plural(fields.dims[0].label)}; "
                        f"{len(same)} of {len(per)} went {c.direction or 'up'} on their own.")
    return v


def _v_ranking(c: Claim, table: Table, profile: Profile, fields: Fields) -> Verdict:
    m = profile.get(c.measures[0])
    group = _group_col(c, fields)
    if not group:
        return Verdict(CANT_TELL, "ranking", "Can't tell from these rows: there is no category column to rank.")
    vals, at = _snapshot(table, profile, group, m.name, fields.time.name if fields.time else None, c.years)
    if len(vals) < 2:
        return Verdict(CANT_TELL, "ranking", "Can't tell from these rows: fewer than two values to rank.")
    most = c.extreme != "least"
    ordered = sorted(vals, key=lambda g: vals[g], reverse=most)
    n = len(ordered)
    word = "highest" if most else "lowest"
    when = f" in {_when(at, fields.time.granularity)}" if at is not None and fields.time else ""
    noun = _plural(profile.get(group).label)
    v = Verdict(SUPPORTED, "ranking", "", column=group, measure=m.name, values=vals, actual=[ordered[0]],
                window=[at, at] if at is not None else None, metric="level")

    def rank_of(g):
        return 1 + sum(1 for x in ordered if (vals[x] > vals[g] if most else vals[x] < vals[g]))

    v.callouts = {g: (f"{word.capitalize()} of {n}" if rank_of(g) == 1 else f"{_ordinal(rank_of(g))} {word} of {n}")
                  for g in vals}
    claimed = [e.value for e in c.entities if e.value in vals]
    v.claimed = claimed
    if not claimed:
        v.status = CANT_TELL
        v.summary = (f"Can't tell from these rows which {profile.get(group).label.lower()} the claim means; "
                     f"{ordered[0]} is {word}{when} at {S.fmt(vals[ordered[0]], m.unit)}.")
        return v
    a = claimed[0]
    r = rank_of(a)
    if r == 1:
        nxt = next((g for g in ordered if g != a), None)
        v.summary = (f"Supported by these rows: {a} has the {word} {m.label.lower()}{when}, {S.fmt(vals[a], m.unit)} "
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
    if not group or (len(ents) < 2 and not (c.against_rest and ents)):
        return Verdict(CANT_TELL, "gap", "Can't tell from these rows: a gap needs two things the table has, and the "
                       f"claim names {len(ents) or 'none'}" + (f" ({', '.join(ents)})" if ents else "") + ".")
    unit = m.unit
    gran = T.granularity if T else None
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
    vals, at = _snapshot(table, profile, group, m.name, T.name if T else None, c.years)
    when = f" in {_when(at, gran)}" if at is not None and T else ""
    a = ents[0]
    if a not in vals:
        return Verdict(CANT_TELL, "gap", f"Can't tell from these rows: {a} has no value{when}.")
    if c.against_rest and len(ents) < 2:
        others = [g for g in vals if g != a]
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
    if m.unit == "%" or _NOT_ADDITIVE.search(m.name) or _NOT_ADDITIVE.search(m.label):
        return Verdict(CANT_TELL, "share", f"Can't tell from these rows: {m.label.lower()} doesn't add up to a total, "
                       "so a share of it has no meaning. A share needs counts or amounts.", column=group, measure=m.name)
    vals, at = _snapshot(table, profile, group, m.name, fields.time.name if fields.time else None, c.years, how="sum")
    total = sum(v for v in vals.values() if v > 0)
    if not total:
        return Verdict(CANT_TELL, "share", "Can't tell from these rows: the total is zero.")
    shares = {g: v / total * 100 for g, v in vals.items()}
    when = f" in {_when(at, fields.time.granularity)}" if at is not None and fields.time else ""
    ents = [e.value for e in c.entities if e.value in shares]
    v = Verdict(CANT_TELL, "share", "", column=group, measure=m.name, values=shares, claimed=ents, metric="share",
                window=[at, at] if at is not None else None)
    v.callouts = {g: f"{s:.0f}% of the total" for g, s in shares.items()}
    top = max(shares, key=shares.get)
    v.actual = ents[:1] or [top]
    if not ents:
        v.summary = (f"Can't tell from these rows which {profile.get(group).label.lower()} the claim means; "
                     f"{top} has the largest share{when}, {shares[top]:.0f}%.")
        return v
    a = ents[0]
    s = shares[a]
    base = f"{a} is {s:.1f}% of the {S.fmt(total, m.unit)} total {m.label.lower()}{when}"
    if c.threshold is not None:
        op, t = c.threshold_op, c.threshold
        ok = s > t if op == ">" else s < t if op == "<" else abs(s - t) <= 2.5
        v.status = SUPPORTED if ok else NOT_SUPPORTED
        claim_t = {">": "more than", "<": "less than", "≈": "about"}[op]
        v.summary = f"{'Supported' if ok else 'Not supported'} by these rows: {base} (the claim: {claim_t} {t:g}%)."
    elif re.search(r"\b(largest|biggest|most|smallest|least)\b", c.text.lower()):
        most = not re.search(r"\b(smallest|least)\b", c.text.lower())
        want = top if most else min(shares, key=shares.get)
        ok = a == want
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
        return Verdict(CANT_TELL, "relationship", f"Can't tell from these rows: {n} rows have both {a.label.lower()} "
                       f"and {b.label.lower()}; that is too few to say whether they move together.")
    rho = spearman([p[0] for p in pairs], [p[1] for p in pairs])
    if rho is None:
        return Verdict(CANT_TELL, "relationship", "Can't tell from these rows: one of the measures doesn't vary.")
    want = 1 if c.direction != "down" else -1
    strength = "strong" if abs(rho) >= 0.6 else "moderate" if abs(rho) >= 0.3 else "weak"
    ok = abs(rho) >= 0.3 and (rho > 0) == (want > 0)
    together = "rise together" if rho > 0 else "move in opposite directions"
    v = Verdict(SUPPORTED if ok else NOT_SUPPORTED, "relationship",
                f"{'Supported' if ok else 'Not supported'} by these rows: across {n} rows, {a.label.lower()} and "
                f"{b.label.lower()} {together if strength != 'weak' else 'barely move together'} "
                f"(Spearman ρ = {rho:.2f}, {strength}).", measure=a.name, values={"rho": rho, "n": float(n)},
                metric="spearman")
    if fields.time is not None:
        v.detail.append(f"The rows span several {fields.time.label.lower()} values, so time can drive both measures.")
    v.detail.append("Moving together is not one causing the other.")
    return v


def _v_outlier(c: Claim, table: Table, profile: Profile, fields: Fields) -> Verdict:
    m = profile.get(c.measures[0])
    group = _group_col(c, fields)
    if not group:
        return Verdict(CANT_TELL, "outlier", "Can't tell from these rows: there is no category column to single out.")
    vals, at = _snapshot(table, profile, group, m.name, fields.time.name if fields.time else None, c.years)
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
             meta: dict[str, FieldMeta]) -> Table:
    keep = {k: table.meta[k] for k in cols if k in table.meta}
    keep.update(meta)
    return Table(columns=cols, rows=rows, source=table.source, name=name, meta=keep, package=table.package)


def _num_s(x: float) -> str:
    return f"{x:.6g}"


def claim_views(c: Claim | None, v: Verdict | None, table: Table, profile: Profile, fields: Fields,
                options: list[Option]) -> list[tuple[Option, Table]]:
    """Views that show the claim on its own terms, as (option, derived table) pairs."""
    if c is None or v is None or c.kind is None or v.status == CANT_TELL and not v.values:
        return []
    T = fields.time
    m = profile.get(v.measure or c.measures[0]) if (v.measure or c.measures) else None
    if m is None:
        return []
    best = max((o.score for o in options if o.drawable and o.is_chart), default=100)
    out: list[tuple[Option, Table]] = []
    gran = T.granularity if T else None
    traw: dict[float, str] = {}
    if T is not None:
        for t, raw in zip(_times(table, T.name), table.column(T.name)):
            if t is not None and raw is not None:
                traw.setdefault(t, raw)

    if c.kind == "growth" and T is not None and v.column and len(v.values) >= 2 and v.window:
        series = _series(table, T.name, v.column, m.name)
        points = m.unit == "%"
        rows = []
        base_t = v.window[0]
        for g, pts in series.items():
            w = _window(pts, c.years)
            if len(w) < 2:
                continue
            a = w[0][1]
            for t, x in w:
                if points:
                    val = x - a
                elif a and a > 0:
                    val = (x / a - 1) * 100
                else:
                    continue
                rows.append({T.name: traw.get(t, _time_str(t, gran)), v.column: g,
                             "__change__": _num_s(val)})
        since = _when(base_t, gran)
        label = f"Change in {m.label.lower()} since {since}"
        unit = "percentage points" if points else "%"
        dt = _derived(table, f"{table.name}-change", [T.name, v.column, "__change__"], rows,
                      {"__change__": FieldMeta(name="__change__", title=label, unit=unit, type="number")})
        what = "percentage-point change" if points else "percent change"
        o = _opt("line-chart", best + 10,
                 f"The claim is about a rate of change (“{' '.join(_cue_words(c))}”), so every "
                 f"{profile.get(v.column).label.lower()} starts at zero in {since} and the lines show {what}. "
                 "On the raw levels, a series that starts higher can look like it grew more when it didn't.",
                 {"x": T.name, "y": "__change__", "series": v.column}, variant="change")
        o.transform = {"kind": "points-change" if points else "percent-change", "base": since, "measure": m.name,
                       "signed": True, "label": label}
        out.append((o, dt))

    elif c.kind == "gap" and T is not None and v.column and c.direction and len(v.claimed) >= 2:
        a, b = v.claimed[0], v.claimed[1]
        series = _series(table, T.name, v.column, m.name)
        A, B = dict(_window(series.get(a, []), c.years)), dict(_window(series.get(b, []), c.years))
        ts = sorted(set(A) & set(B))
        hi, lo = (a, b) if (A and B and A[ts[-1]] >= B[ts[-1]]) else (b, a)
        H, L = (A, B) if hi == a else (B, A)
        rows = [{T.name: traw.get(t, _time_str(t, gran)), "__gap__": _num_s(H[t] - L[t])}
                for t in ts]
        label = f"{hi} minus {lo}"
        dt = _derived(table, f"{table.name}-gap", [T.name, "__gap__"], rows,
                      {"__gap__": FieldMeta(name="__gap__", title=f"Gap: {label}", unit=m.unit, type="number")})
        o = _opt("line-chart", best + 10,
                 f"The claim is about a gap changing over time, so this draws the gap itself ({hi} minus {lo}) "
                 "on a zero baseline. Two lines drifting apart or together are hard to judge by eye.",
                 {"x": T.name, "y": "__gap__"}, variant="difference")
        o.transform = {"kind": "difference", "minuend": hi, "subtrahend": lo, "measure": m.name, "label": f"Gap: {label}"}
        out.append((o, dt))

    elif T is not None and v.column and v.values and (
            c.kind in ("ranking", "outlier") or (c.kind == "gap" and not c.direction and v.window)):
        vals, at = _snapshot(table, profile, v.column, m.name, T.name, c.years)
        rows = [{v.column: g, m.name: _num_s(x)} for g, x in vals.items()]
        dt = _derived(table, f"{table.name}-latest", [v.column, m.name], rows, {})
        when = _when(at, gran)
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
        label = f"Share of total {m.label.lower()}{when}"
        dt = _derived(table, f"{table.name}-share", [v.column, "__share__"], rows,
                      {"__share__": FieldMeta(name="__share__", title=label, unit="%", type="number")})
        o = _opt("bar-chart", best + 10,
                 "The claim is about a share of the whole, so each bar is its percent of the total "
                 f"{m.label.lower()}{when}, sorted, on a zero baseline.", {"x": v.column, "y": "__share__"}, variant="share")
        o.transform = {"kind": "share", "measure": m.name, "label": label}
        out.append((o, dt))
    return out


def _time_str(t: float, gran: str | None) -> str:
    return S.fmt_time(t, gran)


def _cue_words(c: Claim) -> list[str]:
    words = [w for w in c.text.split() if w.lower().strip(".,;:!?") in
             {x for x in c.cues if " " not in x}]
    return words[:3] or c.cues[:2]
