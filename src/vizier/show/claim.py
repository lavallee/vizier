"""Read a claim: what it names, what it measures, and what kind of statement it is.

``vizier show TABLE --for "Rents rose fastest downtown"`` is a claim about the
table. This module turns that sentence into structure, deterministically —
keyword rules and the table's own values, no model:

- **entities**: category values in the table that the claim names
  ("downtown" → ``district = Downtown``), matched case-, space- and
  possessive-insensitively, longest first;
- **measures**: columns the claim names ("rents" → ``median_rent``), in the
  order it names them, with the table's primary measure as an inferred
  fallback;
- **kind**: growth (a rate of change compared across series), trend (a
  direction over time), ranking (most / least), gap (A against B), share
  (part of a whole), relationship (two measures together) or outlier;
- **direction / extreme**: up or down; the most or the least;
- **years**: a time window ("since 2019", "from 2010 to 2020").

The parse is only a reading. `verify.py` checks it against the rows, and the
figure says when the rows don't bear it out.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from .profile import Profile
from .rank import claim_score, mention_position
from .table import Table

KINDS = ("growth", "trend", "ranking", "gap", "share", "relationship", "outlier")

_W = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")

UP = {
    "rose", "rise", "rises", "rising", "risen", "grew", "grow", "grows", "growing", "grown", "growth",
    "increase", "increased", "increases", "increasing", "climb", "climbed", "climbing", "climbs",
    "jump", "jumped", "jumps", "soar", "soared", "soaring", "gain", "gained", "gains", "surge", "surged",
    "doubled", "tripled", "rebounded", "recovered", "spiked", "swelled", "expanded", "accelerated", "up",
    "widened", "widen", "widening",
}
DOWN = {
    "fell", "fall", "falls", "falling", "fallen", "drop", "dropped", "drops", "dropping", "decline",
    "declined", "declines", "declining", "decrease", "decreased", "decreases", "decreasing", "shrank",
    "shrink", "shrinks", "shrinking", "shrunk", "plunge", "plunged", "plummeted", "slid", "slipped",
    "slump", "slumped", "sank", "sink", "tumbled", "halved", "dipped", "eased", "contracted", "down",
    "narrowed", "narrow", "narrowing", "closed", "closing",
}
CHANGE = UP | DOWN | {"change", "changed", "changes", "changing", "moved", "shifted"}

#: Rate words: the claim is about how fast, not how much.
RATE = {"fastest", "quickest", "slowest", "faster", "quicker", "slower", "rapidly", "fastest-growing",
        "steepest", "sharpest", "sharper", "steeper"}
MOST = {"most", "fastest", "quickest", "biggest", "largest", "greatest", "highest", "steepest", "sharpest",
        "top", "best", "worst", "leads", "led", "leading", "first", "more", "faster", "quicker", "steeper",
        "sharper", "bigger", "larger", "greater", "higher", "outpaced", "outpace", "outpaces", "exceeds",
        "exceeded", "beat", "beats", "ahead", "above", "over"}
LEAST = {"least", "slowest", "smallest", "lowest", "fewest", "bottom", "last", "less", "slower", "smaller",
         "lower", "fewer", "trails", "trailed", "behind", "below", "under", "lags", "lagged"}
SUPERLATIVE = {"most", "least", "fastest", "slowest", "quickest", "biggest", "largest", "greatest", "highest",
               "lowest", "smallest", "fewest", "top", "bottom", "best", "worst", "leads", "led", "leading",
               "steepest", "sharpest"}
COMPARATIVE = {"more", "less", "higher", "lower", "bigger", "larger", "greater", "smaller", "fewer", "faster",
               "slower", "quicker", "steeper", "sharper", "outpaced", "outpace", "outpaces", "exceeds",
               "exceeded", "trails", "trailed", "behind", "ahead", "above", "below", "lags", "lagged",
               "twice", "times", "double", "half"}
GAP_WORDS = {"gap", "gaps", "difference", "differences", "vs", "versus", "compared", "comparison",
             "disparity", "disparities", "divide", "spread"}
REST_WORDS = ("rest", "elsewhere", "others", "other", "average", "everywhere", "anywhere")
SHARE_CUES = ("share of", "percent of", "% of", "proportion of", "fraction of", "makes up", "make up",
              "made up", "accounts for", "account for", "accounted for", "majority of", "the majority",
              "half of", "third of", "quarter of", "most of the", "composition", "breakdown", "split between")
RELATION_CUES = ("correlat", "associated with", "association", "relationship", "related to", "relates to",
                 "linked to", "link between", "goes with", "go with", "go together", "go hand in hand",
                 "tracks", "track with", "the more", "the higher", "the lower", "higher where", "lower where",
                 "vary with", "varies with", "depends on", "depend on", "predicts", "predict", "in step with",
                 "move together", "moves with")
OUTLIER_CUES = ("outlier", "stands out", "stand out", "standout", "unusual", "anomal", "exception",
                "off the charts", "spike", "unlike any", "far above", "far below", "extreme")
QUESTION_START = ("how", "what", "where", "which", "who", "when", "why", "does", "do", "is", "are", "did",
                  "has", "have", "can", "will")
_YEAR = re.compile(r"\b(1[89]\d\d|20\d\d|21\d\d)\b")
_PCT = re.compile(r"(\d+(?:\.\d+)?)\s*(%|percent\b|per cent\b)")
_FRACTIONS = {"half": 50.0, "a third": 33.3, "one third": 33.3, "a quarter": 25.0, "one quarter": 25.0,
              "two thirds": 66.7, "two-thirds": 66.7, "three quarters": 75.0, "a fifth": 20.0, "a tenth": 10.0}
_TIMES = re.compile(r"\b(twice|double|triple|three times|(\d+(?:\.\d+)?)\s*(?:times|x))\b")
#: A few everyday words for category values that are usually coded otherwise.
SYNONYMS = {
    "women": ("female", "f", "woman", "women"), "woman": ("female", "f", "woman", "women"),
    "men": ("male", "m", "man", "men"), "man": ("male", "m", "man", "men"),
    "girls": ("female", "girl", "girls"), "boys": ("male", "boy", "boys"),
}


@dataclass
class Entity:
    """A category value the claim names."""

    column: str
    value: str
    text: str          # the words in the claim that matched
    position: int      # word index of the match in the claim


@dataclass
class Claim:
    text: str
    kind: str | None = None                 # one of KINDS, or None when no rule matched
    direction: str | None = None            # "up" | "down" (growth, trend, gap-over-time)
    extreme: str | None = None              # "most" | "least" (growth, ranking) / A "more" | "less" than B (gap)
    entities: list[Entity] = field(default_factory=list)
    measures: list[str] = field(default_factory=list)
    measure_inferred: bool = False          # no measure named; the table's primary measure was used
    years: list[int] = field(default_factory=list)
    metric: str | None = None               # growth: "percent" | "absolute"
    against_rest: bool = False              # "A is higher than the rest / elsewhere"
    threshold: float | None = None          # share: a stated percent ("more than a third" → 33.3)
    threshold_op: str | None = None         # ">" | "<" | "≈"
    ratio: float | None = None              # gap: "twice" → 2.0
    question: bool = False
    cues: list[str] = field(default_factory=list)   # the rule words that decided the reading

    @property
    def entity_values(self) -> list[str]:
        return [e.value for e in self.entities]

    @property
    def entity_column(self) -> str | None:
        return self.entities[0].column if self.entities else None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        return {k: v for k, v in d.items() if v not in (None, [], "") or k in ("kind", "entities", "measures")}


def is_question(text: str | None) -> bool:
    if not text:
        return False
    c = text.strip().lower()
    return c.endswith("?") or c.split(" ", 1)[0] in QUESTION_START


def _norm(s: str) -> str:
    return " ".join(_W.findall(s.lower().replace("’", "'")))


def _strip_possessive(w: str) -> str:
    return w[:-2] if w.endswith("'s") else (w[:-1] if w.endswith("'") else w)


def _entity_columns(profile: Profile) -> list[str]:
    """Columns whose values a claim can name: categories, low-cardinality places, labels."""
    cols = []
    for c in profile.columns:
        if c.role in ("dimension",) or (c.role == "geography" and c.kind in ("category", "identifier")
                                        and c.geo not in ("lat", "lon")) or c.role == "label":
            if 0 < c.n_distinct <= 5000:
                cols.append(c.name)
    return cols


def match_entities(text: str, table: Table, profile: Profile) -> list[Entity]:
    """Category values named in `text`, longest match first, each span used once."""
    words = [_strip_possessive(w) for w in _W.findall(text.lower().replace("’", "'"))]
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
    # everyday synonyms for coded values (women → Female)
    for i, w in enumerate(words):
        if used[i] or w not in SYNONYMS:
            continue
        for toks, col, val in cands:
            if len(toks) == 1 and toks[0] in SYNONYMS[w] and not any(e.value == val for e in out):
                used[i] = True
                out.append(Entity(column=col, value=val, text=w, position=i))
                break
    # Only keep the column most of the matches come from, so one claim's entities are comparable.
    if len({e.column for e in out}) > 1:
        counts: dict[str, int] = {}
        for e in out:
            counts[e.column] = counts.get(e.column, 0) + 1
        best = max(counts, key=lambda c: (counts[c], -min(e.position for e in out if e.column == c)))
        out = [e for e in out if e.column == best] + [e for e in out if e.column != best]
    out.sort(key=lambda e: e.position)
    return out


def _has(text: str, cues) -> list[str]:
    return [c for c in cues if c in text]


def parse(text: str | None, table: Table, profile: Profile) -> Claim | None:
    """Parse a claim against a table. None when there is no claim."""
    if not text or not text.strip():
        return None
    t = " " + _norm(text) + " "
    words = t.split()
    wset = set(words)
    c = Claim(text=text.strip(), question=is_question(text))

    c.entities = match_entities(text, table, profile)
    ent_words = {w for e in c.entities for w in e.text.split()}
    # Measures: named columns, in the order the claim names them; entity words don't count.
    masked = " ".join(w for w in words if w not in ent_words)
    named = [m for m in profile.measures if m.n_present > 0 and claim_score(m, masked) > 0]
    named.sort(key=lambda m: mention_position(m, masked))
    c.measures = [m.name for m in named]
    if not c.measures:
        usable = [m for m in profile.measures if m.n_present > 0]
        if usable:
            c.measures = [usable[0].name]
            c.measure_inferred = True
    c.years = sorted({int(y) for y in _YEAR.findall(text)})

    up = [w for w in words if w in UP]
    down = [w for w in words if w in DOWN]
    change = [w for w in words if w in CHANGE]
    sup = [w for w in words if w in SUPERLATIVE]
    comp = [w for w in words if w in COMPARATIVE]
    rate_cue = [w for w in words if w in RATE] + _has(t, (" growth rate", " percent change", " % change",
                                                          " pct change", " fastest growing", " per year"))
    gap_cue = [w for w in words if w in GAP_WORDS]
    n_ent = len({e.value for e in c.entities})
    rest = n_ent >= 1 and " than " in t and any(f" {w} " in t for w in REST_WORDS) \
        and not re.search(r"\bthan (any|every) other\b", t) and not re.search(r"\bthan anywhere\b", t)
    any_other = bool(re.search(r"\bthan (any|every) other\b|\bthan anywhere( else)?\b", t))
    measure_words = {w for m in profile.measures for w in _norm(m.name.replace("_", " ") + " " + m.label).split()}

    def _dir() -> str | None:
        if up and not down:
            return "up"
        if down and not up:
            return "down"
        if up and down:  # "fell, then rose": the last verb is the claim's end state
            return "up" if words.index(up[-1]) > words.index(down[-1]) else "down"
        return None

    def _extreme(pool) -> str | None:
        hits = [w for w in pool if w in MOST or w in LEAST]
        if not hits:
            return None
        return "most" if hits[0] in MOST else "least"

    share_cue = [s for s in _has(t, SHARE_CUES) if not (set(s.split()) & measure_words and "of" not in s)]
    if " share " in t and "share" not in measure_words:
        share_cue.append("share")
    rel_cue = _has(t, RELATION_CUES)
    out_cue = _has(t, OUTLIER_CUES)

    if rel_cue and (len(c.measures) >= 2 or "correlat" in t) and not c.measure_inferred:
        c.kind, c.cues = "relationship", rel_cue
        c.direction = "down" if re.search(r"\b(lower|less|fewer|inverse|negative)", t) and \
            re.search(r"\b(higher|more|greater)", t) else "up"
        if "negative" in t or "inverse" in t:
            c.direction = "down"
    elif len(c.measures) >= 2 and not c.measure_inferred and re.search(r"\b(higher|lower|more|less) where\b", t):
        c.kind, c.cues = "relationship", ["… where …"]
        c.direction = "down" if re.search(r"\b(higher|more)\b.*\b(lower|less)\b|\b(lower|less)\b.*\b(higher|more)\b", t) else "up"
    elif share_cue:
        c.kind, c.cues = "share", share_cue
        _share_threshold(c, t)
    elif out_cue:
        c.kind, c.cues = "outlier", out_cue
        c.direction = "down" if re.search(r"\b(low|lower|lowest|below)\b", t) else "up"
    elif gap_cue and change and (n_ent >= 2 or "gap" in wset):
        # "the gap between A and B narrowed": a gap, over time
        c.kind, c.cues = "gap", gap_cue + change
        c.direction = _dir()
    elif change and (rate_cue or (sup and not any_other) or (comp and (n_ent >= 2 or len(c.measures) >= 2 or rest))):
        c.kind = "growth"
        c.cues = change + sup + comp + rate_cue
        c.direction = _dir() or "up"
        c.extreme = _extreme(sup + comp) or "most"
        # "fell fastest": the most negative change; "grew slowest": the least positive
        c.metric = "percent" if (rate_cue or c.extreme == "least" and "slow" in t) else (
            "absolute" if {"most", "more", "biggest", "largest", "greatest", "bigger", "larger", "greater"} & set(sup + comp)
            and not rate_cue else "percent")
        c.against_rest = rest
    elif change:
        c.kind, c.cues = "trend", change
        c.direction = _dir()
    elif gap_cue or (comp and (n_ent >= 2 or rest)) or _TIMES.search(t):
        c.kind = "gap"
        c.cues = gap_cue + comp
        c.extreme = _extreme(comp)
        c.against_rest = rest
        m = _TIMES.search(t)
        if m:
            g = m.group(1)
            c.ratio = 2.0 if g in ("twice", "double") else 3.0 if g in ("triple", "three times") else float(m.group(2))
            if re.search(r"\b(half|less|fewer|lower|smaller)\b", t) and c.ratio:
                c.extreme = "less"
            else:
                c.extreme = c.extreme or "more"
    elif sup or any_other or re.search(r"\b(ranks?|ranked|no 1|number one)\b", t):
        c.kind = "ranking"
        c.cues = sup or (["than any other"] if any_other else ["rank"])
        c.extreme = _extreme(sup + comp) or "most"
    elif comp and n_ent == 1:
        c.kind, c.cues = "gap", comp
        c.extreme = _extreme(comp)
        c.against_rest = True
    if c.kind == "gap" and c.extreme in ("most", "least"):
        c.extreme = "more" if c.extreme == "most" else "less"
    return c


def _share_threshold(c: Claim, t: str) -> None:
    m = _PCT.search(t.replace(" %", "%"))
    val = float(m.group(1)) if m else None
    if val is None:
        for k, v in _FRACTIONS.items():
            if f" {k} " in t:
                val = v
                break
    if val is None and re.search(r"\b(majority|most of)\b", t):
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
