"""Profile a table: what each column is and what role it can play in a figure.

Deterministic, no model. For every column: a kind (number, integer, date,
category, text, identifier, boolean, geometry), a role (measure, dimension,
time, geography, identifier, label, geometry), ranges, missingness, recorded
absence-states (suppressed / not collected), and geography hints (FIPS, ZIP/
ZCTA, ISO country codes, US state names or postal codes, latitude/longitude).

The profile is the input to the form ranking, and it is also returned to the
caller as-is: it is a useful thing to read on its own.
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from typing import Any

from .table import Table

US_STATES = {
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut",
    "delaware", "district of columbia", "florida", "georgia", "hawaii", "idaho", "illinois",
    "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine", "maryland",
    "massachusetts", "michigan", "minnesota", "mississippi", "missouri", "montana",
    "nebraska", "nevada", "new hampshire", "new jersey", "new mexico", "new york",
    "north carolina", "north dakota", "ohio", "oklahoma", "oregon", "pennsylvania",
    "rhode island", "south carolina", "south dakota", "tennessee", "texas", "utah",
    "vermont", "virginia", "washington", "west virginia", "wisconsin", "wyoming",
    "puerto rico",
}
US_POSTAL = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI", "ID", "IL", "IN",
    "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH",
    "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT",
    "VT", "VA", "WA", "WV", "WI", "WY", "PR",
}

#: Country names (and the common short forms) for spotting a country column
#: whose header doesn't say so ("entity", "location", "nation").
COUNTRIES = {
    "afghanistan", "albania", "algeria", "andorra", "angola", "argentina", "armenia", "australia",
    "austria", "azerbaijan", "bahamas", "bahrain", "bangladesh", "barbados", "belarus", "belgium",
    "belize", "benin", "bhutan", "bolivia", "bosnia and herzegovina", "botswana", "brazil", "brunei",
    "bulgaria", "burkina faso", "burundi", "cambodia", "cameroon", "canada", "cape verde",
    "central african republic", "chad", "chile", "china", "colombia", "comoros", "congo",
    "democratic republic of the congo", "dr congo", "costa rica", "cote d'ivoire", "côte d'ivoire",
    "ivory coast", "croatia", "cuba", "cyprus", "czechia", "czech republic", "denmark", "djibouti",
    "dominica", "dominican republic", "ecuador", "egypt", "el salvador", "equatorial guinea", "eritrea",
    "estonia", "eswatini", "ethiopia", "fiji", "finland", "france", "gabon", "gambia", "georgia",
    "germany", "ghana", "greece", "grenada", "guatemala", "guinea", "guinea-bissau", "guyana", "haiti",
    "honduras", "hong kong", "hungary", "iceland", "india", "indonesia", "iran", "iraq", "ireland",
    "israel", "italy", "jamaica", "japan", "jordan", "kazakhstan", "kenya", "kiribati", "kosovo",
    "kuwait", "kyrgyzstan", "laos", "latvia", "lebanon", "lesotho", "liberia", "libya",
    "liechtenstein", "lithuania", "luxembourg", "madagascar", "malawi", "malaysia", "maldives", "mali",
    "malta", "mauritania", "mauritius", "mexico", "moldova", "monaco", "mongolia", "montenegro",
    "morocco", "mozambique", "myanmar", "namibia", "nepal", "netherlands", "new zealand", "nicaragua",
    "niger", "nigeria", "north korea", "north macedonia", "norway", "oman", "pakistan", "palestine",
    "panama", "papua new guinea", "paraguay", "peru", "philippines", "poland", "portugal", "qatar",
    "romania", "russia", "russian federation", "rwanda", "saudi arabia", "senegal", "serbia",
    "seychelles", "sierra leone", "singapore", "slovakia", "slovenia", "solomon islands", "somalia",
    "south africa", "south korea", "korea", "south sudan", "spain", "sri lanka", "sudan", "suriname",
    "sweden", "switzerland", "syria", "taiwan", "tajikistan", "tanzania", "thailand", "timor-leste",
    "togo", "tonga", "trinidad and tobago", "tunisia", "turkey", "türkiye", "turkmenistan", "uganda",
    "ukraine", "united arab emirates", "uae", "united kingdom", "uk", "united states",
    "united states of america", "usa", "us", "uruguay", "uzbekistan", "vanuatu", "venezuela",
    "vietnam", "viet nam", "yemen", "zambia", "zimbabwe",
}

_NUM_STRIP = re.compile(r"[,$€£¥%\s]")
_NUM = re.compile(r"^[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?$")
_YEAR = re.compile(r"^(1[5-9]\d\d|20\d\d|21\d\d)$")
_YM = re.compile(r"^(\d{4})[-/](\d{1,2})$")
_YQ = re.compile(r"^(\d{4})[- /]?[Qq]([1-4])$")
_QY = re.compile(r"^[Qq]([1-4])[- /]?(\d{4})$")
_FY = re.compile(r"^FY\s?[-']?(\d{4}|\d{2})$", re.I)
_MON = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
        r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?")
_MONTH_Y = re.compile(r"^" + _MON + r"[\s,/-]+(\d{4})$", re.I)
_MONTH_D_Y = re.compile(r"^" + _MON + r"\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})$", re.I)
_D_MONTH_Y = re.compile(r"^(\d{1,2})(?:st|nd|rd|th)?[\s-]+" + _MON + r"[\s,-]+(\d{4})$", re.I)
_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
_YMD = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})")
_MDY = re.compile(r"^(\d{1,2})[/-](\d{1,2})[/-](\d{4})$")
_DOTTED_DMY = re.compile(r"^(\d{1,2})\.(\d{1,2})\.(\d{4})$")
_SVG_PATH = re.compile(r"^\s*[Mm]\s*-?\d")

_TIME_NAME = re.compile(r"(^|[_\s.-])(year|yr|date|month|quarter|period|week|day|time|fy|when)([_\s.-]|$)", re.I)
_ID_NAME = re.compile(r"(^|[_\s.-])(id|key|code|uuid|slug|geoid|fips|zcta|zip|zipcode)([_\s.-]|$)|_id$|^id$", re.I)
_LABEL_NAME = re.compile(r"(^|[_\s.-])(name|label|title|place|area|town|city|municipality)([_\s.-]|$)", re.I)
_LAT = re.compile(r"^(lat|latitude|y_lat)$", re.I)
_LON = re.compile(r"^(lon|lng|long|longitude|x_lon)$", re.I)
_GEOM_NAME = re.compile(r"^(path|d|svg_path|geometry|shape|geom)$", re.I)


def parse_number(s: str | None) -> float | None:
    if s is None:
        return None
    t = s.strip()
    neg = t.startswith("(") and t.endswith(")")
    if neg:
        t = t[1:-1]
    t = _NUM_STRIP.sub("", t)
    if not _NUM.match(t):
        return None
    try:
        v = float(t)
    except ValueError:
        return None
    if math.isinf(v) or math.isnan(v):
        return None
    return -v if neg else v


def _decimal_year(d: date) -> float:
    start = date(d.year, 1, 1)
    days = (date(d.year + 1, 1, 1) - start).days
    return d.year + (d - start).days / days


def parse_time(s: str | None, *, year_ok: bool = True) -> tuple[float, str] | None:
    """(decimal year, granularity) for a date-like string, else None."""
    if s is None:
        return None
    t = s.strip()
    if year_ok and _YEAR.match(t):
        return float(t), "year"
    m = _YQ.match(t)
    if m:
        return int(m.group(1)) + (int(m.group(2)) - 1) / 4, "quarter"
    m = _QY.match(t)
    if m:
        return int(m.group(2)) + (int(m.group(1)) - 1) / 4, "quarter"
    m = _FY.match(t)
    if m:
        y = int(m.group(1))
        if y < 100:
            y += 2000 if y < 70 else 1900
        return float(y), "year"
    m = _MONTH_Y.match(t)
    if m:
        return int(m.group(2)) + (_MONTHS[m.group(1)[:3].lower()] - 1) / 12, "month"
    m = _MONTH_D_Y.match(t) or _D_MONTH_Y.match(t)
    if m:
        if m.re is _MONTH_D_Y:
            mon, day, yr = m.group(1), int(m.group(2)), int(m.group(3))
        else:
            day, mon, yr = int(m.group(1)), m.group(2), int(m.group(3))
        try:
            return _decimal_year(date(yr, _MONTHS[mon[:3].lower()], day)), "day"
        except ValueError:
            return None
    m = _YM.match(t)
    if m and 1 <= int(m.group(2)) <= 12:
        return int(m.group(1)) + (int(m.group(2)) - 1) / 12, "month"
    m = _YMD.match(t)
    if m:
        try:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
        gran = "datetime" if len(t) > 10 and ("T" in t or ":" in t) else "day"
        if gran == "datetime":
            try:
                dt = datetime.fromisoformat(t.replace("Z", "+00:00"))
                return _decimal_year(dt.date()) + (dt.hour * 3600 + dt.minute * 60) / (86400 * 365.25), gran
            except ValueError:
                pass
        return _decimal_year(d), gran
    m = _MDY.match(t)
    if m:
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        # Month-first (US) unless the first field can't be a month. A whole
        # column is disambiguated on load (reshape.tidy rewrites day-first
        # columns as ISO); this per-cell fallback only rescues the obvious.
        mo, dd = (b, a) if a > 12 else (a, b)
        try:
            return _decimal_year(date(y, mo, dd)), "day"
        except ValueError:
            return None
    m = _DOTTED_DMY.match(t)
    if m:
        try:
            return _decimal_year(date(int(m.group(3)), int(m.group(2)), int(m.group(1)))), "day"
        except ValueError:
            return None
    return None


_RNUM = r"\$?\s*(\d[\d,]*(?:\.\d+)?)\s*([kKmMbB](?![a-z]))?"
_RANGE = re.compile(r"^" + _RNUM + r"\s*(?:[a-z ]*?)\s*(?:-|–|—|to|through|thru)\s*" + _RNUM + r"(?:\s*[a-z% ]*)?$", re.I)
_OPEN_HI = re.compile(r"^" + _RNUM + r"\s*(?:\+|plus|(?:[a-z ]*?)\s*(?:and|or)\s+(?:over|older|above|more|up|higher))(?:\s*[a-z% ]*)?$", re.I)
_OPEN_HI_PRE = re.compile(r"^(?:>|≥|>=|over|above|more than|at least)\s*" + _RNUM + r"(?:\s*[a-z% +]*)?$", re.I)
_OPEN_LO = re.compile(r"^(?:<|≤|<=|under|below|less than|up to|fewer than)\s*" + _RNUM + r"(?:\s*[a-z% ]*)?$", re.I)
_SCALE = {"k": 1e3, "m": 1e6, "b": 1e9}


def _rnum(num: str, scale: str | None, rest: str = "") -> float:
    v = float(num.replace(",", ""))
    if scale:
        v *= _SCALE[scale.lower()]
    if re.match(r"\s*months?\b", rest or "", re.I):
        v /= 12  # "6 months-4 years": put a months bound on the years scale
    return v


def range_lower(s: str | None) -> float | None:
    """The lower bound of a range label, for sorting it in its natural order.

    `18-29` → 18, `65+` → 65, `$50k–$75k` → 50000, `<18` → just under 18,
    `6 months-4 years` → 0.5. None if `s` isn't a range label."""
    if s is None:
        return None
    t = s.strip()
    m = _RANGE.match(t)
    if m:
        after = t[m.end(2) if m.group(2) else m.end(1):]
        return _rnum(m.group(1), m.group(2), after)
    m = _OPEN_HI.match(t)
    if m:
        return _rnum(m.group(1), m.group(2))
    m = _OPEN_HI_PRE.match(t)
    if m:
        return _rnum(m.group(1), m.group(2)) + 1e-6
    m = _OPEN_LO.match(t)
    if m:
        return _rnum(m.group(1), m.group(2)) - 0.5
    return None


#: More distinct values than this and a column of "N-M" strings is more likely
#: records, scores or codes than a set of bands.
MAX_ORDINAL = 20


def _well_formed_range(s: str) -> bool:
    """A two-ended range must run low to high: `18-29`, not a score like `68-14`."""
    m = _RANGE.match(s.strip())
    if not m:
        return True
    lo = _rnum(m.group(1), m.group(2), s.strip()[m.end(2) if m.group(2) else m.end(1):])
    hi = _rnum(m.group(3), m.group(4), s.strip()[m.end(4) if m.group(4) else m.end(3):])
    return lo <= hi


def _ordinal_order(distinct: list[str]) -> list[str] | None:
    """Distinct values in their natural order if every one is a range label."""
    if not 2 <= len(distinct) <= MAX_ORDINAL:
        return None
    if not all(_well_formed_range(v) for v in distinct):
        return None
    keys = [range_lower(v) for v in distinct]
    if any(k is None for k in keys):
        return None
    # Bare "2019-2020"-style spans are periods, not bands; leave those to time.
    if all(re.match(r"^\d{4}\s*[-–]\s*\d{2,4}$", v.strip()) for v in distinct):
        return None
    return [v for _, v in sorted(zip(keys, distinct), key=lambda kv: kv[0])]


@dataclass
class ColumnProfile:
    name: str
    label: str
    kind: str            # number | integer | date | category | text | identifier | boolean | geometry
    role: str            # measure | dimension | time | geography | identifier | label | geometry
    n: int
    n_missing: int
    n_distinct: int
    unit: str | None = None
    description: str | None = None
    min: float | None = None
    max: float | None = None
    mean: float | None = None
    median: float | None = None
    granularity: str | None = None   # for time columns
    geo: str | None = None           # fips-state | fips-county | zcta | iso2 | iso3 | us-state | us-postal | lat | lon
    states: dict[str, int] = field(default_factory=dict)   # absence-state -> count
    examples: list[str] = field(default_factory=list)
    top: list[tuple[str, int]] = field(default_factory=list)  # most frequent categories
    order: list[str] = field(default_factory=list)  # ordinal categories (range labels), natural order

    @property
    def n_suppressed(self) -> int:
        return sum(self.states.values())

    @property
    def n_present(self) -> int:
        return self.n - self.n_missing

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["n_suppressed"] = self.n_suppressed
        d["top"] = [list(t) for t in self.top]
        return {k: v for k, v in d.items() if v not in (None, [], {})}


@dataclass
class Profile:
    name: str
    source: str
    n_rows: int
    columns: list[ColumnProfile]
    notes: list[str] = field(default_factory=list)

    def by_role(self, *roles: str) -> list[ColumnProfile]:
        return [c for c in self.columns if c.role in roles]

    def get(self, name: str) -> ColumnProfile | None:
        for c in self.columns:
            if c.name == name:
                return c
        return None

    @property
    def measures(self) -> list[ColumnProfile]:
        return self.by_role("measure")

    @property
    def times(self) -> list[ColumnProfile]:
        return self.by_role("time")

    @property
    def dimensions(self) -> list[ColumnProfile]:
        return self.by_role("dimension")

    @property
    def geographies(self) -> list[ColumnProfile]:
        return self.by_role("geography")

    @property
    def geometry(self) -> ColumnProfile | None:
        g = self.by_role("geometry")
        return g[0] if g else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "source": self.source,
            "n_rows": self.n_rows,
            "columns": [c.to_dict() for c in self.columns],
            "notes": self.notes,
        }


def _frac(xs: list[bool]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def _geo_hint(name: str, vals: list[str]) -> str | None:
    nl = name.lower()
    if not vals:
        return None
    if _LAT.match(name):
        return "lat"
    if _LON.match(name):
        return "lon"
    if _frac([v.strip().lower() in US_STATES for v in vals]) >= 0.9:
        return "us-state"
    if len(set(vals)) >= 3 and _frac([v.strip().lower() in COUNTRIES for v in vals]) >= 0.9:
        return "country"
    if _frac([v.strip() in US_POSTAL for v in vals]) >= 0.95 and ("state" in nl or "st" == nl or len(set(vals)) > 3):
        return "us-postal"
    digits = _frac([v.isdigit() for v in vals]) >= 0.98
    lens = {len(v) for v in vals}
    if digits and ("zcta" in nl or "zip" in nl) and lens <= {5}:
        return "zcta"
    if digits and ("fips" in nl or "geoid" in nl or "county" in nl):
        if lens <= {5}:
            return "fips-county"
        if lens <= {2}:
            return "fips-state"
        if lens <= {11}:
            return "fips-tract"
    if digits and lens <= {5} and any(v.startswith("0") for v in vals) and ("id" in nl or "code" in nl):
        # 5-digit zero-padded codes: ZIP/ZCTA or county FIPS. Say which is ambiguous.
        return "zcta-or-fips"
    upper = _frac([v.isalpha() and v.isupper() for v in vals]) >= 0.98
    if upper and lens <= {3} and ("iso" in nl or "country" in nl):
        return "iso3"
    if upper and lens <= {2} and ("iso" in nl or "country" in nl):
        return "iso2"
    if "county" in nl or "state" in nl or "country" in nl or "region" in nl or "district" in nl:
        return "named-area"
    return None


def profile_column(table: Table, name: str) -> ColumnProfile:
    raw = table.column(name)
    n = len(raw)
    present = [v for v in raw if v is not None]
    meta = table.meta.get(name)
    states: dict[str, int] = {}
    if name in table.states:
        for i in range(n):
            s = table.state_of(name, i)
            if s:
                states[s] = states.get(s, 0) + 1
    distinct = list(dict.fromkeys(present))
    base = dict(
        name=name,
        label=table.label(name),
        n=n,
        n_missing=n - len(present),
        n_distinct=len(distinct),
        unit=table.unit(name),
        description=meta.description if meta else None,
        states=states,
        examples=distinct[:4],
    )

    declared = (meta.type or "").lower() if meta else ""

    # Geometry: SVG path strings (pre-projected outlines) carried in a column.
    if present and (_GEOM_NAME.match(name) or _frac([bool(_SVG_PATH.match(v)) for v in present[:50]]) > 0.9) \
            and _frac([bool(_SVG_PATH.match(v)) for v in present[:50]]) > 0.9:
        base["examples"] = [present[0][:40] + "…"]
        return ColumnProfile(kind="geometry", role="geometry", **base)

    nums = [parse_number(v) for v in present]
    num_frac = _frac([x is not None for x in nums]) if present else 0.0
    looks_time_name = bool(_TIME_NAME.search(name))
    looks_id_name = bool(_ID_NAME.search(name))
    geo = _geo_hint(name, present[:500])

    # Time: declared, or values parse as dates; bare 4-digit years only when the
    # name says time (a column of 4-digit numbers is otherwise just numbers).
    is_time_declared = declared in ("date", "datetime", "year", "yearmonth", "time")
    times = [parse_time(v, year_ok=looks_time_name or is_time_declared) for v in present]
    time_frac = _frac([t is not None for t in times]) if present else 0.0
    zero_padded = any(v[:1] == "0" and len(v) > 1 and v.isdigit() for v in present[:200])
    if present and (is_time_declared or time_frac >= 0.95) and not zero_padded and not geo:
        ts = [t for t in times if t]
        grans = {g for _, g in ts}
        gran = next((g for g in ("datetime", "day", "month", "quarter", "year") if g in grans), None)
        vals = [v for v, _ in ts]
        return ColumnProfile(kind="date", role="time", granularity=gran,
                             min=min(vals) if vals else None, max=max(vals) if vals else None, **base)

    if present and declared in ("boolean",) or (present and {v.lower() for v in distinct} <= {"true", "false", "yes", "no", "y", "n"} and len(distinct) <= 2):
        return ColumnProfile(kind="boolean", role="dimension", top=_top(present), **base)

    # Lat / lon are numbers, but they place, they don't measure.
    if geo in ("lat", "lon") and num_frac >= 0.95:
        vals = [x for x in nums if x is not None]
        return ColumnProfile(kind="number", role="geography", geo=geo, min=min(vals), max=max(vals), **base)

    # Numbers: zero-padded codes and code-named columns are identifiers, not measures.
    if present and num_frac >= 0.95 and declared not in ("string",):
        if zero_padded or (looks_id_name and not declared.startswith(("number", "integer"))) or geo in ("zcta", "fips-county", "fips-state", "fips-tract", "zcta-or-fips"):
            role = "geography" if geo else "identifier"
            return ColumnProfile(kind="identifier", role=role, geo=geo, **base)
        vals = [x for x in nums if x is not None]
        is_int = all(float(x).is_integer() for x in vals)
        srt = sorted(vals)
        mid = len(srt) // 2
        median = srt[mid] if len(srt) % 2 else (srt[mid - 1] + srt[mid]) / 2
        unit = base.pop("unit") or _unit_hint(name, present)
        if looks_time_name and is_int and vals and 1500 <= min(vals) and max(vals) <= 2200:
            return ColumnProfile(kind="date", role="time", granularity="year", unit=unit,
                                 min=min(vals), max=max(vals), **base)
        return ColumnProfile(
            kind="integer" if is_int else "number", role="measure", unit=unit,
            min=srt[0], max=srt[-1], mean=sum(vals) / len(vals), median=median, **base,
        )

    if not present:
        # An all-missing column: if it carries states it is a measure with no
        # usable values; otherwise there's nothing to place.
        role = "measure" if states else "identifier"
        return ColumnProfile(kind="number" if states else "text", role=role, **base)

    # Strings.
    order = _ordinal_order(distinct)
    if order:
        # Range labels (18-29, 65+, $50k–$75k, <18) are ordered categories, not ids.
        return ColumnProfile(kind="category", role="dimension", top=_top(present), order=order, **base)
    if geo:
        # Place names (and string codes) name areas: they group and compare like
        # any category, and can also key a map. One per row is still a category.
        return ColumnProfile(kind="category", role="geography", geo=geo, top=_top(present), **base)
    unique = len(distinct) == len(present) and len(present) > 1
    if unique and (looks_id_name or _frac([any(ch.isdigit() for ch in v) for v in present]) > 0.8 and not _LABEL_NAME.search(name)):
        return ColumnProfile(kind="identifier", role="identifier", **base)
    if unique and len(present) > 30:
        return ColumnProfile(kind="text", role="label", **base)
    # Mostly-distinct names (places, people) label rows; they don't group them.
    if len(present) > 30 and len(distinct) > 0.5 * len(present):
        return ColumnProfile(kind="text", role="label", **base)
    avg_len = sum(len(v) for v in present) / len(present)
    if avg_len > 60 and unique:
        return ColumnProfile(kind="text", role="label", **base)
    if avg_len > 80:
        return ColumnProfile(kind="text", role="label", **base)
    return ColumnProfile(kind="category", role="dimension", top=_top(present), **base)


def _top(vals: list[str], k: int = 8) -> list[tuple[str, int]]:
    counts: dict[str, int] = {}
    for v in vals:
        counts[v] = counts.get(v, 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:k]


def _unit_hint(name: str, vals: list[str]) -> str | None:
    nl = name.lower()
    if any("%" in v for v in vals[:50]) or re.search(r"(^|_)(pct|percent|share|rate_pct)(_|$)", nl):
        return "%"
    if any(v.strip().startswith("$") for v in vals[:50]) or re.search(r"(usd|dollars|income|salary|wage|revenue|cost|price|spend)", nl):
        return "USD"
    return None


def profile_table(table: Table) -> Profile:
    cols = [profile_column(table, c) for c in table.columns]
    notes: list[str] = list(table.notes)
    # A single text column alongside identifiers is a label, not a category of one.
    for c in cols:
        if c.role == "dimension" and c.n_distinct == c.n and c.n > 12 and not c.order:
            c.role = "label"
            c.kind = "text"
    supp = [c for c in cols if c.n_suppressed]
    for c in supp:
        notes.append(
            f"{c.label}: {c.n_suppressed} value(s) recorded as "
            + ", ".join(f"{k} ({v})" for k, v in c.states.items())
            + " — drawn as gaps or marked, never as zero."
        )
    for c in cols:
        if c.n_missing and c.role in ("measure", "time") and c.n_missing > c.n_suppressed:
            notes.append(f"{c.label}: {c.n_missing - c.n_suppressed} of {c.n} value(s) missing.")
    if any(c.geo == "zcta-or-fips" for c in cols):
        notes.append("A 5-digit zero-padded code could be a ZIP/ZCTA or a county FIPS; "
                     "say which in the column name or datapackage so a map joins the right outlines.")
    return Profile(name=table.name, source=table.source, n_rows=len(table), columns=cols, notes=notes)
