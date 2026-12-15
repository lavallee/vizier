"""`vizier show` states only true facts: sentences, question answers, compound trends.

- A sentence over a multi-series table never compares values across series:
  every "VALUE in PERIOD" it prints is that series' own value, checked against
  the rows here.
- "Which <dim> …" / "What <dim> …" / "Where …" / "When …" questions are
  answered over that dimension, filtered to the period named.
- A compound trend ("rose through 2022 and fell in 2023") is checked part by
  part, each over its own period.

Runnable: uv run pytest tests/test_show_truth.py -q
"""

from __future__ import annotations

import csv
import re
from pathlib import Path

import pytest

from vizier.show import show
from vizier.show import svg as S
from vizier.show.claim import compound_segments, parse
from vizier.show.profile import parse_number, parse_time, profile_table
from vizier.show.rank import choose_fields
from vizier.show.table import load_table
from vizier.show.verify import verify

ROOT = Path(__file__).parent.parent
RENT = ROOT / "examples" / "rent-trends.csv"
OVERDOSE = ROOT / "evals" / "show-bench" / "cases" / "overdose-suppressed" / "data.csv"
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]


def _write(path: Path, header: list[str], rows: list[list]) -> Path:
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return path


@pytest.fixture
def crossing(tmp_path):
    """Three cities whose lines cross: the lowest start and the highest end are different cities,
    and the leader changes from 2023 to 2024."""
    rows = []
    vals = {"Ashford": [900, 960, 1010, 1080, 1300], "Brill": [1200, 1250, 1290, 1350, 1280],
            "Corran": [700, 820, 905, 1000, 1110]}
    for i, y in enumerate(range(2020, 2025)):
        for city, vs in vals.items():
            rows.append([y, city, vs[i], 100 + 10 * i + len(city)])
    return _write(tmp_path / "crossing.csv", ["year", "city", "median_rent", "permits"], rows)


@pytest.fixture
def unemployment(tmp_path):
    """Monthly unemployment by state, with a suppressed cell."""
    rows = []
    base = {"Ohio": 4.0, "Texas": 3.6, "Maine": 3.1, "Nevada": 5.4}
    slope = {"Ohio": 0.02, "Texas": 0.05, "Maine": -0.01, "Nevada": -0.06}
    for i in range(24):
        y, m = 2022 + i // 12, i % 12
        for st, b in base.items():
            v = round(b + slope[st] * i, 1)
            rows.append([f"{MONTHS[m]} {y}", st, "*" if (st == "Maine" and i == 23) else v])
    return _write(tmp_path / "unemployment.csv", ["month", "state", "unemployment_rate"], rows)


@pytest.fixture
def no_series(tmp_path):
    """Two unlabelled rows per year: nothing tells them apart, so a sentence may only average them."""
    rows = [[2020, 10], [2020, 30], [2021, 12], [2021, 40], [2022, 20], [2022, 44]]
    return _write(tmp_path / "noseries.csv", ["year", "count"], rows)


# ---------------------------------------------------------------- the sentence

_PAIR = re.compile(r"(\$?[\d,]+(?:\.\d+)?%?) in ((?:[A-Z][a-z]{2} )?\d{4})")


def _facts(path: Path, tcol: str, scol: str, mcol: str):
    """(series, formatted period) -> the formatted value, from the rows, with the table's own unit."""
    t = load_table(path)
    p = profile_table(t)
    unit = p.get(mcol).unit
    gran = p.get(tcol).display_granularity
    out, last = {}, {}
    for row in t.rows:
        v = parse_number(row.get(mcol))
        tt = parse_time(row.get(tcol), year_ok=True)
        if v is None or tt is None:
            continue
        out[(row[scol], S.fmt_time(tt[0], gran))] = S.fmt(v, unit)
        last.setdefault(tt[0], {})[row[scol]] = v
    return out, last, unit, gran


def _sentence_of(path: Path, claim: str | None, tmp_path: Path) -> str:
    r = show(str(path), claim=claim, out_dir=tmp_path / "o", top=12)
    texts = [o["text"] for o in r["options"] if o["form"] == "sentence" and o.get("text")]
    assert texts, [o["form"] for o in r["options"]]
    return texts[0]


def _check_attribution(sentence: str, path: Path, tcol: str, scol: str, mcol: str) -> list[str]:
    """Every clause names its series first, and every number in it is that series' own."""
    facts, at, unit, gran = _facts(path, tcol, scol, mcol)
    named = []
    for clause in sentence.rstrip(".").split("; "):
        m = re.match(r"(?i)in (.+?)[, ]", clause)
        assert m, f"clause does not name its series: {clause!r}"
        g = m.group(1)
        assert any(k[0] == g for k in facts), f"{g!r} is not a series in {path.name}"
        named.append(g)
        pairs = _PAIR.findall(clause)
        assert len(pairs) >= 2, clause
        for val, when in pairs:
            assert facts.get((g, when)) == val, f"{val} in {when} is not {g}'s value ({facts.get((g, when))}): {clause!r}"
        # the change is the difference of this series' own two ends
        a, b = parse_number(pairs[0][0]), parse_number(pairs[1][0])
        ch = re.search(r"\b(up|down) (\$?[\d,]+(?:\.\d+)?)", clause)
        if ch:
            assert ch.group(1) == ("up" if b > a else "down")
            assert S.fmt(abs(b - a), unit if unit != "%" else None) == ch.group(2), clause
        # "the highest of N …" is true at that period
        rk = re.search(r"the (highest|lowest|\d+\w\w highest) of (?:the )?(\d+) \w+(?: with a value)? in ((?:[A-Z][a-z]{2} )?\d{4})", clause)
        if rk:
            t_last = max(at)
            vals = at[t_last]
            assert S.fmt_time(t_last, gran) == rk.group(3)
            assert int(rk.group(2)) == len(vals)
            order = sorted(vals, key=lambda k: -vals[k])
            if rk.group(1) == "highest":
                assert order[0] == g
            elif rk.group(1) == "lowest":
                assert order[-1] == g
    return named


@pytest.mark.parametrize("claim", [None, "Rents rose fastest downtown", "Which district had the highest rent in 2024?",
                                   "Northside's rent rose"])
def test_rent_sentence_keeps_each_number_with_its_district(claim, tmp_path):
    s = _sentence_of(RENT, claim, tmp_path)
    named = _check_attribution(s, RENT, "year", "district", "median_rent")
    assert "$1,290 in 2019 to $2,640 in 2024" not in s
    if claim == "Northside's rent rose":
        assert named == ["Northside"]
    elif claim:
        assert named == ["Downtown"]
    else:
        assert named == ["Downtown", "Northside"]     # the leader, then the last, each on its own numbers


def test_crossing_lines_sentence_never_splices_series(crossing, tmp_path):
    s = _sentence_of(crossing, None, tmp_path)
    named = _check_attribution(s, crossing, "year", "city", "median_rent")
    # the global low (Corran, 2020) and the global high (Ashford, 2024) are different cities
    assert "$700 in 2020 to $1,300 in 2024" not in s
    assert named[0] == "Ashford"                      # highest in 2024
    s2 = _sentence_of(crossing, "Brill's rent rose", tmp_path)
    assert _check_attribution(s2, crossing, "year", "city", "median_rent") == ["Brill"]


def test_monthly_states_sentence_with_a_suppressed_cell(unemployment, tmp_path):
    s = _sentence_of(unemployment, None, tmp_path)
    _check_attribution(s, unemployment, "month", "state", "unemployment_rate")
    assert "of the 3 states with a value in Dec 2023" in s     # Maine's last month is suppressed


def test_overdose_sentence_is_about_franklin(tmp_path):
    claim = "Overdose deaths in Franklin County rose through 2022 and fell in 2023"
    s = _sentence_of(OVERDOSE, claim, tmp_path)
    assert _check_attribution(s, OVERDOSE, "month", "county", "overdose_deaths") == ["Franklin"]


def test_rows_with_nothing_to_tell_them_apart_are_averaged_and_labelled(no_series, tmp_path):
    s = _sentence_of(no_series, None, tmp_path)
    assert "averaged across the 2 rows in each period" in s
    assert "from 20 in 2020 to 32 in 2022" in s


# ---------------------------------------------------------------- questions


def _verdict(path, text):
    t = load_table(path)
    p = profile_table(t)
    c = parse(text, t, p)
    f = choose_fields(p, text, None, [c.entity_column or c.answer_dim] if (c.entity_column or c.answer_dim) else None,
                      c.measures if not c.measure_inferred else None)
    return c, verify(c, t, p, f)


def _rows(path):
    with Path(path).open() as f:
        return list(csv.DictReader(f))


@pytest.mark.parametrize("text, dim", [
    ("Which district had the highest rent in 2024?", "district"),
    ("What district has the lowest income?", "district"),
    ("In which year was rent highest?", "year"),
    ("When was Downtown's rent highest?", "year"),
    ("Which year had the most units built?", "year"),
    ("What was the median rent in Downtown in 2024?", None),
])
def test_question_names_the_dimension_it_asks_about(text, dim):
    c, _ = _verdict(RENT, text)
    assert c.answer_dim == dim
    if dim == "district":
        assert all(e.column != "year" for e in c.entities)   # the year is a filter, not the subject


def test_which_district_in_2024_answers_over_districts():
    c, v = _verdict(RENT, "Which district had the highest rent in 2024?")
    rows = [r for r in _rows(RENT) if r["year"] == "2024"]
    top = max(rows, key=lambda r: float(r["median_rent"]))
    assert v.status == "question" and v.column == "district" and v.actual == [top["district"]]
    assert f"{top['district']} has the highest median rent in 2024, ${int(top['median_rent']):,}" in v.summary
    assert "years" not in v.summary


def test_which_city_in_a_year_filters_to_that_year(crossing):
    rows = _rows(crossing)
    for year in ("2023", "2024"):
        _, v = _verdict(crossing, f"Which city had the highest rent in {year}?")
        top = max((r for r in rows if r["year"] == year), key=lambda r: float(r["median_rent"]))
        assert v.actual == [top["city"]], (year, v.summary)
        assert f"${int(top['median_rent']):,}" in v.summary
    # the leader changes between the two years: Brill in 2023, Ashford in 2024
    assert _verdict(crossing, "Which city had the highest rent in 2023?")[1].actual == ["Brill"]
    assert _verdict(crossing, "Which city had the highest rent in 2024?")[1].actual == ["Ashford"]


def test_since_and_between_aggregate_over_the_period_and_say_how(crossing):
    rows = _rows(crossing)
    _, v = _verdict(crossing, "Which city had the most permits since 2022?")
    tot = {}
    for r in rows:
        if int(r["year"]) >= 2022:
            tot[r["city"]] = tot.get(r["city"], 0) + float(r["permits"])
    best = max(tot, key=tot.get)
    assert v.actual == [best] and f"{int(tot[best]):,}" in v.summary
    assert "over 2022–2024 (in total)" in v.summary

    _, v = _verdict(crossing, "Which city had the highest rent between 2020 and 2022?")
    avg = {}
    for r in rows:
        if 2020 <= int(r["year"]) <= 2022:
            avg.setdefault(r["city"], []).append(float(r["median_rent"]))
    avg = {k: sum(x) / len(x) for k, x in avg.items()}
    best = max(avg, key=avg.get)
    assert v.actual == [best] and S.fmt(avg[best], "$") in v.summary
    assert "over 2020–2022 (on average)" in v.summary


def test_when_question_answers_with_a_period_within_the_named_series(crossing):
    _, v = _verdict(crossing, "When was Brill's rent highest?")
    rows = [r for r in _rows(crossing) if r["city"] == "Brill"]
    top = max(rows, key=lambda r: float(r["median_rent"]))
    assert v.column == "year" and v.actual == [top["year"]]
    assert "for Brill" in v.summary and f"${int(top['median_rent']):,}" in v.summary


def test_where_question_answers_over_the_geography(unemployment):
    c, v = _verdict(unemployment, "Where was unemployment highest in 2023?")
    assert c.answer_dim == "state"
    vals = {}
    for r in _rows(unemployment):
        if r["month"].endswith("2023") and r["unemployment_rate"] != "*":
            vals.setdefault(r["state"], []).append(float(r["unemployment_rate"]))
    avg = {k: sum(x) / len(x) for k, x in vals.items()}
    assert v.actual == [max(avg, key=avg.get)]
    assert "in 2023 (on average)" in v.summary


def test_a_year_question_says_its_value_is_a_median_across_districts():
    _, v = _verdict(RENT, "Which year had the highest rent?")
    assert v.column == "year" and v.actual == ["2024"]
    assert "the median across 4 districts" in v.summary


def test_question_end_to_end_emphasizes_the_answer(tmp_path):
    r = show(str(RENT), claim="Which district had the highest rent in 2024?", out_dir=tmp_path / "o")
    assert r["verification"]["status"] == "question"
    assert r["emphasis"]["column"] == "district" and r["emphasis"]["keys"] == ["Downtown"]


# ---------------------------------------------------------------- compound trends


@pytest.mark.parametrize("text, n, dirs", [
    ("Overdose deaths in Franklin County rose through 2022 and fell in 2023", 2, ["up", "down"]),
    ("Rents rose between 2019 and 2021 and fell in 2022", 2, ["up", "down"]),
    ("Rents rose, then fell", 2, ["up", "down"]),
    ("Downtown and Midtown rents rose", 0, []),
    ("Rents rose between 2019 and 2021", 0, []),
])
def test_compound_segments(text, n, dirs):
    segs = compound_segments(text)
    assert len(segs) == n and [s["direction"] for s in segs] == dirs
    if n and "between" in text:
        assert segs[0]["start"] == 2019 and segs[0]["end"] == 2021 and segs[1]["in"] == 2022


def test_overdose_compound_claim_is_checked_part_by_part():
    c, v = _verdict(OVERDOSE, "Overdose deaths in Franklin County rose through 2022 and fell in 2023")
    ann = {}
    for r in _rows(OVERDOSE):
        if r["county"] == "Franklin":
            y = int(r["month"].split()[-1])
            ann[y] = ann.get(y, 0) + int(r["overdose_deaths"])
    assert ann[2020] < ann[2022] and ann[2023] < ann[2022]
    assert v.status == "supported"
    assert f"rose from {ann[2020]} in 2020 to {ann[2022]} in 2022" in v.summary
    assert f"fell to {ann[2023]} in 2023" in v.summary
    assert "annual totals" in v.summary
    assert len([d for d in v.detail if " holds:" in d]) == 2


def test_compound_claim_with_a_false_part_is_not_supported():
    _, v = _verdict(RENT, "Downtown rent rose through 2022 and fell in 2023")
    assert v.status == "not-supported"
    assert any("“fell in 2023” does not hold: $2,290 in 2022 to $2,470 in 2023" in d for d in v.detail)


def test_compound_claim_on_a_year_with_suppressed_months(tmp_path):
    """A year's total with suppressed months is only a floor: a fall into it can't be shown; a rise can."""
    rows = []
    for y, vals in ((2021, [20] * 12), (2022, [30] * 12), (2023, [25] * 10 + ["*", "*"])):
        for m, v in enumerate(vals):
            rows.append([f"{MONTHS[m]} {y}", "Adams", v])
    path = _write(tmp_path / "gaps.csv", ["month", "county", "deaths"], rows)
    _, v = _verdict(path, "Deaths in Adams rose in 2022 and fell in 2023")
    assert v.status == "cant-tell"                       # 250 counted in 2023, but two months are withheld
    assert any("total is only a floor" in d for d in v.detail)
    # a rise into a year whose floor already beats the year before is certain
    rows = [r for r in rows if not r[0].endswith("2023")]
    rows += [[f"{MONTHS[m]} 2023", "Adams", 40 if m < 10 else "*"] for m in range(12)]
    path = _write(tmp_path / "gaps2.csv", ["month", "county", "deaths"], rows)
    _, v = _verdict(path, "Deaths in Adams fell in 2022 and rose in 2023")
    assert v.status == "not-supported"                   # 2022 (360) did not fall from 2021 (240)
    assert any("“rose in 2023” holds: 360 in 2022 to 400 in 2023" in d and "only a floor" in d for d in v.detail)
