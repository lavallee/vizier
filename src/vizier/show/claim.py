"""Read a claim: what it names, what it measures, and what kind of statement it is.

``vizier show TABLE --for "Rents rose fastest downtown"`` is a claim about the
table. This module turns that sentence into structure, deterministically —
keyword rules and the table's own values, no model:

- **entities**: category values in the table that the claim names
  ("downtown" → ``district = Downtown``), matched case-, space- and
  possessive-insensitively, longest first; a unique leading word
  ("Austin" → "Austin-Round Rock-Georgetown, TX"); an age range
  ("under 30" → "18-29"); or a year on the time axis ("2023 was …");
- **measures**: columns the claim names ("rents" → ``median_rent``,
  "approval" → ``approve``, "spends per resident" →
  ``expenditure_per_capita``), in the order it names them. A denominator
  (n, sample size, population, respondents) is never the measure while a
  rate or amount is there to read;
- **kind**: growth (a rate of change compared across series), trend (a
  direction over time, or along an ordered category: "rises with age"),
  ranking (most / least), gap (A against B — two categories or two
  measures), share (part of a whole), relationship (two measures
  together), outlier, spread ("varies more"), distribution ("right-skewed"),
  peak ("peaked before"), or level (one number against a stated value);
- **direction / extreme**: up or down; the most or the least;
- **years**: a window ("since 2019", "from 2010 to 2020") or a point
  ("in 2023"), and "every year / in every poll";
- **number**: a stated value ("fell 18%", "above 5%", "more than 40%");
- **answer dimension**: the column a question asks about ("Which district …",
  "What state …", "Where …" → the geography, "When …" → the time axis). A
  year in the question is then a period filter, not the thing to rank;
- **segments**: the parts of a compound trend ("rose through 2022 and fell
  in 2023"), each with its own direction and period, checked one by one.

The parse is only a reading. `verify.py` checks it against the rows, and the
figure says when the rows don't bear it out.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from .profile import ColumnProfile, Profile
from .rank import _tokens, is_denominator
from .table import Table

KINDS = ("growth", "trend", "ranking", "gap", "share", "relationship", "outlier", "spread", "distribution",
         "peak", "level")

_W = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")
_WI = re.compile(r"[A-Za-z0-9]+(?:'[A-Za-z]+)?")

UP = {
    "rose", "rise", "rises", "rising", "risen", "grew", "grow", "grows", "growing", "grown", "growth",
    "increase", "increased", "increases", "increasing", "climb", "climbed", "climbing", "climbs",
    "jump", "jumped", "jumps", "soar", "soared", "soaring", "gain", "gained", "gains", "surge", "surged",
    "doubled", "tripled", "rebounded", "recovered", "spiked", "swelled", "expanded", "accelerated",
    "widened", "widen", "widening", "added", "adding", "adds", "boomed", "higher", "up",
}
DOWN = {
    "fell", "fall", "falls", "falling", "fallen", "drop", "dropped", "drops", "dropping", "decline",
    "declined", "declines", "declining", "decrease", "decreased", "decreases", "decreasing", "shrank",
    "shrink", "shrinks", "shrinking", "shrunk", "plunge", "plunged", "plummeted", "slid", "slipped",
    "slump", "slumped", "sank", "sink", "tumbled", "halved", "dipped", "eased", "contracted",
    "narrowed", "narrow", "narrowing", "collapsed", "collapse", "crashed", "shed", "lost", "losing",
    "cratered", "lower", "down",
}
#: verbs of change; "higher/lower/up/down" are also comparatives, so they count only beside a verb
CHANGE = (UP | DOWN | {"changed", "changing", "moved", "shifted"}) - {"higher", "lower", "up", "down"}

#: Rate words: the claim is about how fast, not how much.
RATE = {"fastest", "quickest", "slowest", "faster", "quicker", "slower", "rapidly", "steepest", "sharpest",
        "sharper", "steeper"}
LEAST_WORDS = {"least", "slowest", "smallest", "lowest", "fewest", "bottom", "last", "less", "slower", "smaller",
               "lower", "fewer", "trails", "trailed", "behind", "below", "under", "lags", "lagged", "shortest",
               "cheapest", "coldest", "coolest", "youngest", "poorest", "narrowest", "thinnest", "weakest",
               "safest", "quietest", "least", "worse"}
SUPERLATIVE = {"most", "least", "top", "bottom", "best", "worst", "leads", "led", "leading", "record"}
COMPARATIVE = {"more", "less", "higher", "lower", "bigger", "larger", "greater", "smaller", "fewer", "faster",
               "slower", "quicker", "steeper", "sharper", "outpaced", "outpace", "outpaces", "exceeds",
               "exceeded", "trails", "trailed", "behind", "ahead", "above", "below", "lags", "lagged",
               "twice", "times", "double", "half", "led", "leads", "beat", "beats", "outpolled", "wider", "longer",
               "shorter", "older", "younger", "richer", "poorer", "worse", "better", "warmer", "colder"}
_EST_STOP = {"interest", "forest", "test", "rest", "west", "harvest", "protest", "request", "suggest",
             "contest", "honest", "modest", "digest", "invest", "arrest", "chest", "guest", "nest", "pest",
             "quest", "vest", "earnest", "manifest", "latest", "midwest", "southwest", "northwest", "priest"}
GAP_WORDS = {"gap", "gaps", "difference", "differences", "vs", "versus", "compared", "comparison",
             "disparity", "disparities", "divide", "margin", "lead"}
REST_WORDS = ("rest", "elsewhere", "others", "other", "average", "everywhere", "anywhere")
SHARE_CUES = ("share of", "percent of", "% of", "proportion of", "fraction of", "makes up", "make up",
              "made up", "accounts for", "account for", "accounted for", "majority", "half of", "third of",
              "quarter of", "most of the", "composition", "breakdown", "split between", "'s share", " share ")
RELATION_CUES = ("correlat", "associated with", "association", "relationship", "related to", "relates to",
                 "linked to", "link between", "goes with", "go with", "go together", "go hand in hand",
                 "tracks", "track with", "the more", "the higher", "the lower", "higher where", "lower where",
                 "vary with", "varies with", "depends on", "depend on", "predicts", "predict", "in step with",
                 "move together", "moves with")
OUTLIER_CUES = ("outlier", "stands out", "stand out", "standout", "unusual", "anomal", "exception",
                "off the charts", "unlike any", "far above", "far below", "extreme")
SPREAD_CUES = (" vary ", " varies ", " varied ", "variation", "variability", " spread ", "dispersion",
               "volatil", "inconsistent", "consistent", "range of", "widest range", "more uneven", "unequal")
SKEW_CUES = ("skew", "long tail", "long right tail", "long left tail", "mean is well above the median",
             "mean is above the median", "mean above the median", "mean is below the median", "bimodal")
PEAK_CUES = ("peaked", "peak", "topped out", "bottomed", "hit its high", "hit its low")
EVERY_CUES = ("every year", "each year", "every month", "each month", "every quarter", "every poll", "every election",
              "in every", "each of", "every single", "always", "year after year", "consecutive", "straight year",
              "without exception", "every presidential", "all years")
QUESTION_START = ("how", "what", "where", "which", "who", "when", "why", "does", "do", "is", "are", "did",
                  "has", "have", "can", "will", "was", "were")
_YEAR = re.compile(r"\b(1[89]\d\d|20\d\d|21\d\d)\b")
_WINDOW = re.compile(r"\b(since|from|between|after|through|until|to|starting|over|past|before)\b[^.;]{0,30}?\b(1[89]\d\d|20\d\d)\b")
_NUM = re.compile(r"(?<![\w.])([-−]?\d[\d,]*(?:\.\d+)?)\s*(%|percent\b|per cent\b|percentage points?|pts?\b|points?\b)?")
_FRACTIONS = {"half": 50.0, "a third": 33.3, "one third": 33.3, "a quarter": 25.0, "one quarter": 25.0,
              "two thirds": 66.7, "two-thirds": 66.7, "three quarters": 75.0, "a fifth": 20.0, "a tenth": 10.0}
_TIMES = re.compile(r"\b(twice|double|triple|three times|(\d+(?:\.\d+)?)\s*(?:times|x))\b")
#: A few everyday words for category values that are usually coded otherwise.
SYNONYMS = {
    "women": ("female", "f", "woman", "women"), "woman": ("female", "f", "woman", "women"),
    "men": ("male", "m", "man", "men"), "man": ("male", "m", "man", "men"),
    "girls": ("female", "girl", "girls"), "boys": ("male", "boy", "boys"),
}
#: Claim words → column-name words they usually stand for.
MEASURE_SYNONYMS = {
    "spend": ("expenditure", "spending", "spend", "expenditures", "outlays"),
    "spends": ("expenditure", "spending", "spend", "expenditures", "outlays"),
    "spent": ("expenditure", "spending", "spend", "expenditures"),
    "resident": ("capita",), "residents": ("capita",), "person": ("capita",), "head": ("capita",),
    "jobs": ("employment", "jobs", "payroll", "nonfarm"), "job": ("employment", "jobs", "nonfarm"),
    "employed": ("employment",), "pay": ("earnings", "wage", "wages", "salary"),
    "earn": ("earnings", "wage", "wages", "salary", "income"), "earns": ("earnings", "wage", "income"),
    "earned": ("earnings", "wage", "income"), "paid": ("earnings", "wage", "wages", "salary"),
    "warmest": ("temp", "temperature", "anomaly"), "hottest": ("temp", "temperature", "anomaly"),
    "coldest": ("temp", "temperature", "anomaly"), "warmer": ("temp", "temperature", "anomaly"),
    "wait": ("minutes", "wait", "time"), "deaths": ("deaths", "mortality", "died"),
    "died": ("deaths", "mortality"), "uninsured": ("uninsured",), "insurance": ("uninsured", "insured"),
    "record": ("wins", "win", "pct"), "won": ("votes", "wins", "win"), "vote": ("votes", "vote"),
    "turnout": ("turnout",), "unemployment": ("unemployment", "unemployed"),
}


@dataclass
class Entity:
    """A category value (or a time point) the claim names."""

    column: str
    value: str
    text: str          # the words in the claim that matched
    position: int      # word index of the match in the claim


@dataclass
class Claim:
    text: str
    kind: str | None = None                 # one of KINDS, or None when no rule matched
    direction: str | None = None            # "up" | "down"
    extreme: str | None = None              # "most" | "least" (ranking, growth); "more" | "less" (gap)
    entities: list[Entity] = field(default_factory=list)
    measures: list[str] = field(default_factory=list)
    measure_inferred: bool = False          # no measure named; the table's primary measure was used
    years: list[int] = field(default_factory=list)   # a window: "since 2019", "from 2010 to 2020"
    at_year: int | None = None              # a point: "in 2023", "2023 was …"
    every: bool = False                     # "every year", "in every poll": check each period, not the ends
    metric: str | None = None               # growth: "percent" | "absolute"
    against_rest: bool = False              # "A is higher than the rest / elsewhere"
    threshold: float | None = None          # share: a stated percent ("more than a third" → 33.3)
    threshold_op: str | None = None         # ">" | "<" | "≈"
    number: float | None = None             # a stated value ("fell 18%", "above 5%")
    number_unit: str | None = None          # "%" | "pts" | None
    number_op: str | None = None            # ">" | "<" | "≈"
    ratio: float | None = None              # gap: "twice" → 2.0
    axis: str | None = None                 # trend along an ordered category ("rises with age" → age_group)
    question: bool = False
    #: a question's subject column: "Which district …" → district, "When …" → the time column
    answer_dim: str | None = None
    #: a compound trend, one dict per part: {"text", "direction", "start", "end", "in"} (years or None)
    segments: list[dict[str, Any]] = field(default_factory=list)
    cues: list[str] = field(default_factory=list)   # the rule words that decided the reading

    @property
    def entity_values(self) -> list[str]:
        return [e.value for e in self.entities]

    @property
    def entity_column(self) -> str | None:
        return self.entities[0].column if self.entities else None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        return {k: v for k, v in d.items() if v not in (None, [], "", False) or k in ("kind", "entities", "measures")}


def is_question(text: str | None) -> bool:
    if not text:
        return False
    c = text.strip().lower()
    return c.endswith("?") or c.split(" ", 1)[0] in QUESTION_START


def _norm(s: str) -> str:
    return " ".join(_W.findall(s.lower().replace("’", "'")))


def _strip_possessive(w: str) -> str:
    return w[:-2] if w.endswith("'s") else (w[:-1] if w.endswith("'") else w)


def _is_superlative(w: str) -> bool:
    return w in SUPERLATIVE or (w.endswith("est") and len(w) > 4 and w not in _EST_STOP)


def _entity_columns(profile: Profile) -> list[str]:
    """Columns whose values a claim can name: categories, low-cardinality places, labels."""
    cols = []
    for c in profile.columns:
        if c.role in ("dimension",) or (c.role == "geography" and c.kind in ("category", "identifier")
                                        and c.geo not in ("lat", "lon")) or c.role == "label" \
                or (c.role == "identifier" and c.kind in ("identifier", "text", "category") and c.n_distinct <= 200):
            if 0 < c.n_distinct <= 5000:
                cols.append(c.name)
    return cols


def _range_of(label: str) -> tuple[float, float] | None:
    """The numeric range a category label spans: "18-29" → (18, 29); "65+" → (65, inf); "under 18" → (0, 17.99)."""
    s = label.lower().replace("–", "-").replace("—", "-")
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", s)]
    if not nums:
        return None
    if "month" in s and "year" not in s.split("month", 1)[0]:
        lo = nums[0] / 12
        return (lo, nums[1] if len(nums) > 1 else lo)
    if re.search(r"\+|and (over|older|up)|or older|plus\b|over", s):
        return (nums[0], float("inf"))
    if re.search(r"under|less than|younger than|<", s):
        return (0.0, nums[0] - 1e-6)
    return (nums[0], nums[-1])


def _range_entities(text: str, table: Table, profile: Profile, used_cols: set[str]) -> list[Entity]:
    """ "under 30" / "over 65" / "65 and older" → the category labels inside that range."""
    t = text.lower()
    m = re.search(r"\b(under|below|younger than|less than)\s+(\d+)|\b(over|above|older than)\s+(\d+)|\b(\d+)\s*(?:\+|and (?:over|older|up)|or older)",
                  t)
    if not m:
        return []
    if m.group(2):
        lo, hi = None, float(m.group(2))
    elif m.group(4):
        lo, hi = float(m.group(4)), None
    else:
        lo, hi = float(m.group(5)), None
    pos = len(_W.findall(t[:m.start()]))
    for col in _entity_columns(profile):
        if col in used_cols:
            continue
        vals = list(dict.fromkeys(v for v in table.column(col) if v is not None))
        rngs = {v: _range_of(v) for v in vals}
        if sum(1 for r in rngs.values() if r) < max(2, 0.6 * len(vals)):
            continue
        if hi is not None:
            hit = [v for v, r in rngs.items() if r and r[1] < hi and r[0] >= 13]
            if not hit:
                hit = [v for v, r in rngs.items() if r and r[1] < hi]
        else:
            hit = [v for v, r in rngs.items() if r and r[0] >= lo]
        if hit:
            return [Entity(column=col, value=v, text=f"{m.group(0)}", position=pos) for v in hit]
    return []


def match_entities(text: str, table: Table, profile: Profile) -> list[Entity]:
    """Category values named in `text`, longest match first, each span used once."""
    raw_words = _WI.findall(text.replace("’", "'"))
    words = [_strip_possessive(w.lower()) for w in raw_words]
    if not words:
        return []
    # candidate phrases: value -> (column, value); compare on normalized word tuples and on
    # the space-free form, so "North Side" matches "northside".
    cands: list[tuple[tuple[str, ...], str, str]] = []
    for col in _entity_columns(profile):
        seen = set()
        for v in table.column(col):
            if v is None or v in seen:
                continue
            seen.add(v)
            toks = tuple(_strip_possessive(w) for w in _W.findall(v.lower().replace("’", "'")))
            if not toks or (len(toks) == 1 and (len(toks[0]) < 2 or toks[0].isdigit())):
                continue
            cands.append((toks, col, v))
    cands.sort(key=lambda c: (-len(c[0]), -sum(len(t) for t in c[0])))
    used = [False] * len(words)
    out: list[Entity] = []

    def _take(i: int, n: int, col: str, val: str) -> None:
        for k in range(i, i + n):
            used[k] = True
        out.append(Entity(column=col, value=val, text=" ".join(words[i:i + n]), position=i))

    for toks, col, val in cands:
        n = len(toks)
        joined = "".join(toks)
        for i in range(len(words)):
            if any(used[i:i + n]) or i + n > len(words):
                continue
            span = tuple(words[i:i + n])
            plural = span[:-1] + (span[-1][:-1],) if span[-1].endswith("s") and len(span[-1]) > 3 else None
            if span == toks or plural == toks:
                _take(i, n, col, val)
                break
            # "northside" vs "north side": a single claim word equal to the space-free value
            if n > 1 and not used[i] and words[i] == joined:
                _take(i, 1, col, val)
                break
    # a capitalized claim word that starts exactly one value: "Austin" → "Austin-Round Rock-Georgetown, TX"
    if not out:
        for i, rw in enumerate(raw_words):
            if used[i] or not rw[:1].isupper() or len(rw) < 4 or i == 0 and rw.lower() in ("the", "most", "home"):
                continue
            w = words[i]
            hits = [(col, val) for toks, col, val in cands if toks[0] == w and len(toks) > 1]
            if len({h[1] for h in hits}) == 1:
                used[i] = True
                out.append(Entity(column=hits[0][0], value=hits[0][1], text=w, position=i))
    # everyday synonyms for coded values (women → Female)
    for i, w in enumerate(words):
        if used[i] or w not in SYNONYMS:
            continue
        for toks, col, val in cands:
            if len(toks) == 1 and toks[0] in SYNONYMS[w] and not any(e.value == val for e in out):
                used[i] = True
                out.append(Entity(column=col, value=val, text=w, position=i))
                break
    if not out:
        out = _range_entities(text, table, profile, set())
    # Keep the column most of the matches come from first, so one claim's entities are comparable.
    if len({e.column for e in out}) > 1:
        counts: dict[str, int] = {}
        for e in out:
            counts[e.column] = counts.get(e.column, 0) + 1
        best = max(counts, key=lambda c: (counts[c], -min(e.position for e in out if e.column == c)))
        out = [e for e in out if e.column == best]
    out.sort(key=lambda e: e.position)
    return out


_RATE_TOKENS = {"pct", "percent", "rate", "share", "ratio", "per", "capita", "proportion"}


def _is_rate(m: ColumnProfile) -> bool:
    return m.unit == "%" or bool(set(re.split(r"[^a-z0-9]+", m.name.lower())) & _RATE_TOKENS)


def _measure_words(m: ColumnProfile) -> set[str]:
    return _tokens(" ".join(filter(None, [m.name.replace("_", " "), m.label])))


def match_measures(text: str, profile: Profile, skip: set[str] = frozenset()) -> list[str]:
    """Measures the claim names, in the order it names them: exact words, synonyms, then shared stems.

    A denominator (n, sample size, population) only counts when nothing else is named."""
    words = [w for w in _W.findall(text.lower().replace("’", "'")) if w not in skip]
    if not words:
        return []
    scored: list[tuple[int, int, ColumnProfile]] = []
    for m in profile.measures:
        if m.n_present == 0:
            continue
        mw = _measure_words(m)
        best = None
        for i, w0 in enumerate(words):
            w = _strip_possessive(w0)
            if len(w) < 3:
                continue
            ws = {w, w[:-1] if w.endswith("s") and len(w) > 4 else w}
            hit = bool(ws & mw) or any(s in mw for s in MEASURE_SYNONYMS.get(w, ()))
            if not hit and len(w) >= 5:
                hit = any(len(x) >= 5 and x[:5] == w[:5] for x in mw)
            if hit:
                best = i if best is None else min(best, i)
        if best is not None:
            scored.append((best, profile.columns.index(m), m))
    # named by the same word: a rate or share before a count ("best record" is the win percentage)
    scored.sort(key=lambda s: (s[0], 0 if _is_rate(s[2]) else 1, s[1]))
    names = [m for _, _, m in scored]
    real = [m for m in names if not is_denominator(m)]
    if real:
        names = real + [m for m in names if is_denominator(m)]
        # a denominator named only as the noun of the claim ("among … respondents") is not the measure
        names = real if any(is_denominator(m) for m in names) else names
    return [m.name for m in names]


def _has(text: str, cues) -> list[str]:
    return [c for c in cues if c in text]


def _stated_number(c: Claim, text: str, years: set[int]) -> None:
    raw = text.lower().replace("−", "-").replace("–", "-")
    for m in _NUM.finditer(raw):
        s = m.group(1).replace(",", "")
        try:
            v = float(s)
        except ValueError:
            continue
        if m.group(2) is None and (v in years or int(v) == v and 1800 <= v <= 2199):
            continue
        # "under 30", "aged 65 and older": an age range names a group, it doesn't state a value
        if m.group(2) is None and (re.search(r"(under|over|aged?|ages|older than|younger than|than)\s*$",
                                             raw[max(0, m.start() - 14):m.start()])
                                   or re.match(r"\s*(\+|and (older|over|up)|or older|years? old)", raw[m.end():])):
            continue
        unit = None
        if m.group(2):
            unit = "pts" if re.match(r"(percentage )?points?|pts?", m.group(2)) and "percent" not in m.group(2) else "%"
            if m.group(2).startswith("percentage"):
                unit = "pts"
        c.number, c.number_unit = v, unit
        before = raw[max(0, m.start() - 24):m.start()]
        if re.search(r"(more than|over|above|at least|exceed\w*|greater than|higher than|beyond)\s*$", before):
            c.number_op = ">"
        elif re.search(r"(less than|under|below|fewer than|at most|lower than)\s*$", before):
            c.number_op = "<"
        else:
            c.number_op = "≈"
        return


_WH_DIM = re.compile(r"^\s*(?:in|for|on|at|across)?\s*(which|what)\s+(?:of the\s+|the\s+)?([a-z][a-z' -]*)")
_TIME_NOUNS = {"year", "years", "month", "months", "quarter", "quarters", "period", "periods", "date", "dates",
               "week", "weeks", "day", "days", "fy", "season", "seasons", "time"}


def _answer_dim(text: str, profile: Profile) -> str | None:
    """The column a question asks about: "Which district …" → district; "Where …" → the geography;
    "When …" → the time column. None for questions about a value ("What was the rent in 2024?")."""
    t = text.lower().replace("’", "'").strip()
    first = t.split(" ", 1)[0] if t else ""
    times = profile.times
    if first == "when" or re.match(r"^\s*(in|during|by)\s+(which|what)\s+(year|month|quarter|period)\b", t):
        return times[0].name if times else None
    cand = [c for c in profile.columns if c.role in ("dimension", "geography", "label", "identifier", "time")
            and c.geo not in ("lat", "lon") and c.n_distinct > 1]
    if first == "where":
        geo = [c for c in cand if c.role == "geography" or c.geo]
        return geo[0].name if geo else None
    m = _WH_DIM.match(t)
    if not m:
        return None
    words = [_strip_possessive(w) for w in _W.findall(m.group(2))][:3]
    for n in (2, 1):          # "which school district" before "which school"
        for k in range(min(n, len(words)), 0, -1):
            phrase = words[:k]
            ws = {phrase[-1], phrase[-1][:-1] if phrase[-1].endswith("s") and len(phrase[-1]) > 3 else phrase[-1]}
            for c in cand:
                toks = _tokens(c.name.replace("_", " ") + " " + c.label)
                if ws & toks and (k == 1 or set(phrase[:-1]) <= toks | {phrase[-1]}):
                    return c.name
    if words and words[0] in _TIME_NOUNS and times:
        return times[0].name
    return None


_COMPOUND_SPLIT = re.compile(r"\s*(?:,\s*)?(?:\band then\b|\bthen\b|\band\b|\bbut\b|;)\s*", re.I)


def _segment_period(piece: str) -> dict[str, int | None]:
    out: dict[str, int | None] = {"start": None, "end": None, "in": None}
    m = re.search(r"\bbetween (\d{4})–(\d{4})\b", piece) or re.search(r"\bfrom (\d{4}) (?:to|through|until) (\d{4})\b", piece)
    if m:
        out["start"], out["end"] = int(m.group(1)), int(m.group(2))
        return out
    m = re.search(r"\b(?:through|thru|until|till|to|up to|by)\s+(?:the end of\s+)?(\d{4})\b", piece)
    if m:
        out["end"] = int(m.group(1))
    m = re.search(r"\b(?:since|from|after|starting in)\s+(\d{4})\b", piece)
    if m:
        out["start"] = int(m.group(1))
    m = re.search(r"\b(?:in|during)\s+(\d{4})\b", piece)
    if m and out["start"] is None and out["end"] is None:
        out["in"] = int(m.group(1))
    return out


def compound_segments(text: str) -> list[dict[str, Any]]:
    """ "rose through 2022 and fell in 2023" → two parts, each with a direction and a period.

    Pieces without a change verb ("Downtown and Midtown") join the piece before them; a part
    with both an up and a down verb is ambiguous, and the claim is then not split."""
    low = re.sub(r"\bbetween (\d{4}) and (\d{4})\b", r"between \1–\2", text.replace("’", "'"), flags=re.I)
    pieces = [p for p in _COMPOUND_SPLIT.split(low) if p.strip()]
    merged: list[str] = []
    for p in pieces:
        ws = set(_W.findall(p.lower()))
        if ws & CHANGE or not merged:
            merged.append(p)
        else:
            merged[-1] += " and " + p
    segs = []
    for p in merged:
        ws = _W.findall(p.lower())
        up = [w for w in ws if w in UP and w in CHANGE]
        down = [w for w in ws if w in DOWN and w in CHANGE]
        if bool(up) == bool(down):
            if not up and not down and segs:
                continue
            return []
        segs.append({"text": p.strip(" ,.?"), "direction": "up" if up else "down", **_segment_period(p.lower())})
    return segs if len(segs) >= 2 else []


def parse(text: str | None, table: Table, profile: Profile) -> Claim | None:
    """Parse a claim against a table. None when there is no claim."""
    if not text or not text.strip():
        return None
    t = " " + _norm(text) + " "
    tl = " " + text.lower().replace("’", "'") + " "
    words = t.split()
    wset = set(words)
    c = Claim(text=text.strip(), question=is_question(text))

    c.entities = match_entities(text, table, profile)
    ent_words = {w for e in c.entities for w in e.text.split()}
    c.measures = match_measures(" ".join(w for w in words if w not in ent_words), profile)
    if not c.measures:
        usable = [m for m in profile.measures if m.n_present > 0]
        usable.sort(key=lambda m: is_denominator(m))
        if usable:
            c.measures = [usable[0].name]
            c.measure_inferred = True
    yrs = sorted({int(y) for y in _YEAR.findall(text)})
    window = [int(m.group(2)) for m in _WINDOW.finditer(text.lower())]
    if window or len(yrs) >= 2:
        c.years = sorted(set(window) | (set(yrs) if len(yrs) >= 2 else set()))
    elif yrs:
        c.at_year = yrs[0]
    c.every = bool(_has(t, EVERY_CUES))
    _stated_number(c, text, set(yrs))
    times = profile.times
    if c.question:
        c.answer_dim = _answer_dim(text, profile)
        if c.answer_dim and (not times or c.answer_dim != times[0].name):
            # "Which district … in 2024?": the year filters the rows; it is not a series to answer about
            c.entities = [e for e in c.entities if not (times and e.column == times[0].name)]

    # a year on the time axis named as the subject: "2023 was the warmest year"
    if c.at_year and not c.entities and times and not c.answer_dim:
        tcol = times[0]
        raw = next((v for v in table.column(tcol.name) if v and v.strip().startswith(str(c.at_year))), None)
        if raw is not None:
            c.entities = [Entity(column=tcol.name, value=raw, text=str(c.at_year), position=words.index(str(c.at_year))
                                 if str(c.at_year) in words else 0)]

    change = [w for w in words if w in CHANGE]
    sup = [w for w in words if _is_superlative(w)]
    comp = [w for w in words if w in COMPARATIVE]
    rate_cue = [w for w in words if w in RATE] + _has(t, (" growth rate", " percent change", " pct change",
                                                          " fastest growing", " per year", " faster than"))
    gap_cue = [w for w in words if w in GAP_WORDS]
    n_ent = len({e.value for e in c.entities})
    # "in 2023" names a period, not a thing to compare: a stated number with it is still one level
    year_subject = bool(c.entities) and all(t is not None and e.column == t.name
                                            for e in c.entities for t in [times[0] if times else None])
    any_other = bool(re.search(r"\bthan (any|every) other\b|\bthan anywhere( else)?\b|\bthan all (the )?other", t))
    rest = n_ent >= 1 and " than " in t and any(f" {w} " in t for w in REST_WORDS) and not any_other
    measure_words = {w for m in profile.measures for w in _measure_words(m)}
    named = [profile.get(x) for x in c.measures if not c.measure_inferred]

    def _dir(ws=None) -> str | None:
        u = [w for w in (ws or words) if w in UP]
        d = [w for w in (ws or words) if w in DOWN]
        if u and not d:
            return "up"
        if d and not u:
            return "down"
        if u and d:  # "rose through 2022 and fell in 2023": the last verb is the claim's end state
            return "up" if words.index(u[-1]) > words.index(d[-1]) else "down"
        return None

    def _extreme(pool) -> str | None:
        for w in pool:
            if w in LEAST_WORDS:
                return "least"
            if _is_superlative(w) or w in COMPARATIVE:
                return "most"
        return None

    share_cue = [s for s in _has(tl, SHARE_CUES) if not (set(s.split()) & measure_words and "of" not in s)]
    if re.match(r"\s*(most|a majority of|the majority of|nearly all|almost all|few)\b", t) and not change:
        share_cue.append("most …")   # "Most adults under 30 agree": a majority claim
    rel_cue = _has(t, RELATION_CUES)
    out_cue = _has(t, OUTLIER_CUES)
    spread_cue = _has(t, SPREAD_CUES)
    skew_cue = _has(t, SKEW_CUES)
    peak_cue = _has(t, PEAK_CUES)
    two_measures = len(named) >= 2
    # "States with higher X have lower Y", "Y is higher in tracts with more X"
    cmp_pairs = re.findall(r"\b(higher|more|greater|larger|bigger|lower|less|fewer|smaller)\b", t)
    paired = two_measures and len(cmp_pairs) >= 2 and re.search(r"\b(with|where|in)\b", t) and not n_ent
    # "rises with age": change along a named ordered category
    axis = None
    m_with = re.search(r"\b(rises|rise|increases|increase|grows|climbs|falls|declines|decreases|drops)\s+with\s+(\w+)", t)
    if m_with:
        for d in profile.dimensions:
            if _tokens(m_with.group(2)) & _tokens(d.name.replace("_", " ") + " " + d.label):
                axis = d.name
    if axis:
        c.kind, c.cues, c.axis = "trend", [m_with.group(0)], axis
        c.direction = "up" if m_with.group(1) in UP else "down"
    elif rel_cue and (two_measures or "correlat" in t) or paired:
        c.kind, c.cues = "relationship", rel_cue or ["… with more/higher …"]
        pol = ["+" if w in ("higher", "more", "greater", "larger", "bigger") else "-" for w in cmp_pairs]
        c.direction = "down" if ("negative" in t or "inverse" in t or (len(pol) >= 2 and pol[0] != pol[1])) else "up"
    elif two_measures and re.search(r"\b(higher|lower|more|less) where\b", t):
        c.kind, c.cues = "relationship", ["… where …"]
        c.direction = "down" if re.search(r"\b(higher|more)\b.*\b(lower|less)\b|\b(lower|less)\b.*\b(higher|more)\b", t) else "up"
    elif peak_cue and change == [] or (peak_cue and n_ent >= 2):
        c.kind, c.cues = "peak", peak_cue
        c.extreme = "before" if " before " in t or " earlier " in t else ("after" if " after " in t or " later " in t else None)
        c.direction = "down" if "bottom" in t or " low" in t else "up"
    elif skew_cue:
        c.kind, c.cues = "distribution", skew_cue
        c.direction = "down" if re.search(r"left[- ]skew|skewed left|long left tail|below the median", t) else "up"
    elif spread_cue and n_ent >= 1:
        c.kind, c.cues = "spread", spread_cue
        c.extreme = "least" if re.search(r"\b(less|least|more consistent|most consistent|narrow)", t) else "most"
        c.against_rest = any_other or rest
    elif share_cue and (n_ent or c.number is not None or "majority" in t or change):
        c.kind, c.cues = "share", share_cue
        _share_threshold(c, t, tl)
        if change:
            c.direction = _dir()
    elif c.number is not None and not change and (not n_ent or year_subject) and not (sup or comp and not c.number_op) \
            and (profile.n_rows == 1 or len(named) == 1 or c.number_unit):
        c.kind, c.cues = "level", [str(c.number)]
    elif out_cue:
        c.kind, c.cues = "outlier", out_cue
        c.direction = "down" if re.search(r"\b(low|lower|lowest|below)\b", t) else "up"
    elif gap_cue and change and (n_ent >= 2 or "gap" in wset or two_measures):
        # "the gap between A and B narrowed": a gap, over time
        c.kind, c.cues = "gap", gap_cue + change
        c.direction = _dir(change)
    elif change and (rate_cue or (sup and not c.every) or any_other
                     or (comp and (n_ent >= 2 or two_measures or rest))):
        c.kind = "growth"
        c.cues = change + sup + comp + rate_cue
        c.direction = _dir(change) or "up"
        c.extreme = _extreme(sup + comp + [w for w in words if w in RATE]) or "most"
        absolute_verbs = {"added", "adding", "adds", "gained", "lost", "shed"}
        c.metric = "absolute" if (set(change) & absolute_verbs and not rate_cue) else "percent"
        c.against_rest = rest
    elif change:
        c.kind, c.cues = "trend", change
        c.direction = _dir(change)
    elif "change" in wset and c.question:
        c.kind, c.cues = "trend", ["change"]
    elif gap_cue or (comp and (n_ent >= 2 or rest or two_measures)) or _TIMES.search(t):
        c.kind = "gap"
        c.cues = gap_cue + comp
        c.extreme = _extreme(comp)
        c.against_rest = rest
        if re.search(r"\b(widest|largest|biggest|narrowest|smallest)\b", t) and n_ent <= 1:
            c.extreme = "least" if re.search(r"\b(narrowest|smallest)\b", t) else "most"
        m = _TIMES.search(t)
        if m:
            g = m.group(1)
            c.ratio = 2.0 if g in ("twice", "double") else 3.0 if g in ("triple", "three times") else float(m.group(2))
            c.extreme = "less" if re.search(r"\b(half|less|fewer|lower|smaller)\b", t) else (c.extreme or "more")
    elif sup or any_other or re.search(r"\b(ranks?|ranked|no 1|number one)\b", t):
        c.kind = "ranking"
        c.cues = sup or (["than any other"] if any_other else ["rank"])
        c.extreme = _extreme(sup + comp) or "most"
    elif comp and n_ent == 1:
        c.kind, c.cues = "gap", comp
        c.extreme = _extreme(comp)
        c.against_rest = True
    elif c.number is not None:
        c.kind, c.cues = "level", [str(c.number)]
    if c.kind == "gap" and c.extreme in ("most", "least") and not (n_ent <= 1 and two_measures):
        c.extreme = "more" if c.extreme == "most" else "less"
    if c.kind == "level" and not c.number_op:
        c.number_op = "≈"
    if c.kind == "trend" and not c.axis:
        c.segments = compound_segments(text)
    return c


def _share_threshold(c: Claim, t: str, tl: str) -> None:
    if c.number is not None and c.number_unit in ("%", None) and c.number <= 100:
        val = c.number
        c.threshold_op = c.number_op if c.number_op != "≈" else None
    else:
        val = None
        for k, v in _FRACTIONS.items():
            if f" {k} " in t:
                val = v
                break
    if val is None and re.search(r"\b(majority|most of)\b|^\s*most\b", t):
        val = 50.0
        c.threshold_op = ">"
    if val is None:
        return
    c.threshold = val
    if c.threshold_op:
        return
    if re.search(r"\b(more than|over|above|at least|nearly all|majority|exceeds?)\b", t):
        c.threshold_op = ">"
    elif re.search(r"\b(less than|under|below|fewer than|at most)\b", t):
        c.threshold_op = "<"
    else:
        c.threshold_op = "≈"
