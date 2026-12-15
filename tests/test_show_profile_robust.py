"""Profiling robustness for `vizier show`: inline absence tokens, date formats,
place names as categories, range labels as ordered categories, wide time
columns, and many long category names. Each fixture is a small CSV in
tests/fixtures/show/robust/.

Runnable: uv run pytest tests/test_show_profile_robust.py -q
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from vizier.show import show
from vizier.show.profile import parse_time, profile_table, range_lower
from vizier.show.rank import rank_forms
from vizier.show.table import load_table, table_from_records

FIX = Path(__file__).parent / "fixtures" / "show" / "robust"


def _profile(name: str):
    return profile_table(load_table(FIX / name))


def _top(name: str, claim: str | None = None, **kw):
    opts, _ = rank_forms(_profile(name), claim, **kw)
    return opts


def _key(o) -> str:
    return o.form + (f":{o.variant}" if o.variant else "")


# ---------------------------------------------------------------- 2. inline tokens

def test_inline_tokens_keep_the_column_numeric_and_split_missing_from_suppressed():
    p = _profile("inline_tokens.csv")
    deaths = p.get("deaths")
    assert deaths.role == "measure" and deaths.kind == "integer"
    assert deaths.n == 24 and deaths.n_missing == 12
    # *, <10, (D), (S), suppressed, <5 are suppressed; n/a, Not Available, N/A, NA, -, — are missing.
    assert deaths.states == {"suppressed": 6}
    assert deaths.n_suppressed == 6
    assert p.get("rate").role == "measure" and p.get("rate").kind == "number"
    notes = " ".join(p.notes)
    # notes name the column by its reader-facing label ("Deaths"), not the raw header
    assert "Deaths: 6 value(s) recorded as suppressed" in notes
    assert "Deaths: 6 of 24 value(s) missing" in notes
    assert "'*' (1)" in notes and "'<10' (1)" in notes and "'(D)' (1)" in notes


def test_double_dot_is_missing_not_suppressed():
    t = table_from_records([{"y": "1.5"}, {"y": ".."}, {"y": "2.5"}, {"y": "*"}])
    c = profile_table(t).get("y")
    assert c.role == "measure" and c.n_missing == 2 and c.states == {"suppressed": 1}


def test_less_than_in_a_label_column_is_a_label_not_a_suppressed_value():
    p = _profile("age_suppressed_labels.csv")
    band = p.get("age_band")
    assert band.n_missing == 0 and band.states == {}
    assert band.order == ["<18", "18-29", "30-44", "45-64", "65+"]
    cases = p.get("cases")
    assert cases.role == "measure" and cases.states == {"suppressed": 2}


def test_explicit_state_column_wins_over_inline_token(tmp_path):
    f = tmp_path / "t.csv"
    f.write_text("year,v,v__state\n2020,*,not_collected\n2021,5,\n2022,*,\n2023,7,\n")
    c = profile_table(load_table(f)).get("v")
    assert c.states == {"not_collected": 1, "suppressed": 1}


def test_suppressed_cells_draw_as_gaps_and_the_note_fires(tmp_path):
    f = tmp_path / "od.csv"
    rows = ["month,county,deaths"]
    for i, m in enumerate(["January", "February", "March", "April", "May", "June"]):
        rows.append(f"{m} 2020,Franklin,{30 + i}")
        rows.append(f"{m} 2020,Pike,{'*' if i in (2, 3) else 8 + i}")
    f.write_text("\n".join(rows) + "\n")
    r = show(f, claim="Overdose deaths rose in Franklin", out_dir=tmp_path / "out")
    top = next(o for o in r["options"] if o["rendered"])
    assert top["form"] == "line-chart"
    assert any(n["check"] == "suppressed-values" for n in top["notes"])
    svg = (tmp_path / "out" / top["files"]["svg"]).read_text()
    # Pike's line is broken where the suppressed months are, not drawn down to zero.
    # Franklin is one unbroken path of six points; Pike is two pieces of two.
    # (the claimed series is drawn as `class="vz-mark vz-emph"`, so match any vz-mark path)
    marks = re.findall(r'<path d="(M[^"]+)"[^>]*class="vz-mark[ "]', svg)
    assert sorted(m.count(" L") + 1 for m in marks) == [2, 2, 6]


def _pike_gaps(tmp_path):
    f = tmp_path / "od.csv"
    rows = ["month,county,deaths"]
    for i, m in enumerate(["January", "February", "March", "April", "May", "June"]):
        rows.append(f"{m} 2020,Franklin,{30 + i}")
        rows.append(f"{m} 2020,Pike,{'*' if i in (2, 3) else 8 + i}")
    f.write_text("\n".join(rows) + "\n")
    return f


@pytest.mark.parametrize("claim,variant", [
    ("Deaths grew faster in Franklin than in Pike", "change"),     # percent change since the start
    ("The gap between Franklin and Pike widened", "difference"),   # Franklin minus Pike
    ("Franklin's share of deaths fell", "share"),                  # share of the total each month
])
def test_claim_views_keep_suppressed_cells_as_gaps(tmp_path, claim, variant):
    """A derived view (change, gap, share) must not join a line across withheld months."""
    r = show(_pike_gaps(tmp_path), claim=claim, out_dir=tmp_path / "out", top=3)
    view = next(o for o in r["options"] if o["rendered"] and o.get("variant") == variant)
    svg = (tmp_path / "out" / view["files"]["svg"]).read_text()
    marks = re.findall(r'<path d="(M[^"]+)"[^>]*class="vz-mark[ "]', svg)
    assert marks and all(m.count(" L") + 1 <= 2 or variant == "change" for m in marks)
    if variant == "change":   # Franklin whole, Pike two pieces
        assert sorted(m.count(" L") + 1 for m in marks) == [2, 2, 6]
    assert 'class="vz-missing"' in svg
    assert any(n["check"] == "suppressed-values" for n in view["notes"])


def test_stacked_area_breaks_at_a_withheld_layer(tmp_path):
    r = show(_pike_gaps(tmp_path), claim="Franklin's share of deaths fell", out_dir=tmp_path / "out", top=3)
    sa = next(o for o in r["options"] if o["rendered"] and o["form"] == "stacked-area")
    svg = (tmp_path / "out" / sa["files"]["svg"]).read_text()
    areas = re.findall(r'<path d="(M[^"]+)"[^>]*class="vz-mark"', svg)
    assert len(areas) == 4 and 'class="vz-missing"' in svg


# ---------------------------------------------------------------- 3. dates

@pytest.mark.parametrize("s,gran,value", [
    ("January 2020", "month", 2020.0),
    ("Jan 2020", "month", 2020.0),
    ("Sept. 2021", "month", 2021 + 8 / 12),
    ("2020-01", "month", 2020.0),
    ("2020Q1", "quarter", 2020.0),
    ("Q3 2020", "quarter", 2020.5),
    ("2020 Q4", "quarter", 2020.75),
    ("FY2021", "year", 2021.0),
    ("FY 2021", "year", 2021.0),
    ("FY21", "year", 2021.0),
    ("15/03/2020", "day", None),
    ("March 15, 2020", "day", None),
    ("15 March 2020", "day", None),
])
def test_parse_time_formats(s, gran, value):
    t = parse_time(s)
    assert t is not None and t[1] == gran
    if value is not None:
        assert t[0] == pytest.approx(value)
    if gran == "day":
        assert t[0] == pytest.approx(parse_time("2020-03-15")[0])


def test_day_first_column_is_disambiguated_from_its_values():
    t = load_table(FIX / "dates_dayfirst.csv")
    assert t.rows[0]["date"] == "2020-03-01"      # 01/03/2020 is 1 March, not 3 January
    p = profile_table(t)
    d = p.get("date")
    assert d.role == "time" and d.granularity == "day"
    assert d.n_distinct == 20
    assert any("day-first" in n for n in p.notes)


def test_ambiguous_slashed_dates_are_read_month_first_with_a_note():
    t = load_table(FIX / "dates_ambiguous.csv")
    assert t.rows[3]["date"] == "03/04/2020"
    p = profile_table(t)
    assert p.get("date").role == "time"
    assert any("month/day/year" in n for n in p.notes)


@pytest.mark.parametrize("name,col,gran", [
    ("dates_monthname.csv", "month", "month"),
    ("dates_monthabbr.csv", "period", "month"),
    ("dates_quarters.csv", "period", "quarter"),
    ("dates_quarters.csv", "alt", "quarter"),
    ("dates_fiscal.csv", "budget", "year"),
])
def test_date_columns_are_time(name, col, gran):
    c = _profile(name).get(col)
    assert c.role == "time" and c.kind == "date" and c.granularity == gran


def test_month_name_series_ranks_a_line_first():
    assert _key(_top("dates_monthname.csv")[0]) == "line-chart"


# ---------------------------------------------------------------- 5. places as categories

def test_country_names_are_a_category_and_ranking_puts_bars_first():
    p = _profile("countries.csv")
    c = p.get("country")
    assert c.kind == "category" and c.role == "geography" and c.geo == "country"
    opts = _top("countries.csv", "Luxembourg has the highest GDP per capita of these 21 countries")
    assert _key(opts[0]) in ("bar-chart", "dot-plot")
    assert opts[0].roles["x"] == "country"
    keys = [_key(o) for o in opts if o.drawable]
    assert keys.index("bar-chart") < keys.index("histogram") if "histogram" in keys else True
    # The map is still offered, as needing outlines.
    assert any(o.form == "choropleth" and not o.drawable for o in opts)


def test_country_names_detected_without_a_country_header():
    assert _profile("entity_countries.csv").get("entity").geo == "country"


def test_state_names_rank_as_bars_over_20_rows():
    opts = _top("states_ranking.csv", "Maryland has the highest median income")
    assert _key(opts[0]) in ("bar-chart", "dot-plot", "bar-chart:top")


def test_with_geometry_a_place_column_is_not_forced_into_a_category():
    opts, f = rank_forms(_profile("states_ranking.csv"), None, geometry_available=True)
    assert f.dims == []
    assert any(o.form == "choropleth" and o.drawable for o in opts)


# ---------------------------------------------------------------- 6. range labels

@pytest.mark.parametrize("s,lo", [
    ("18-29", 18), ("65+", 65), ("$50k–$75k", 50_000), ("<18", 17.5), ("Under 5", 4.5),
    ("65 years and over", 65), ("$100,000 or more", 100_000), ("6 months-4 years", 0.5),
    ("18 to 24", 18),
])
def test_range_lower(s, lo):
    assert range_lower(s) == pytest.approx(lo, abs=1e-3)


def test_range_labels_are_ordered_categories():
    a = _profile("age_bands.csv").get("age_group")
    assert a.kind == "category" and a.role == "dimension"
    assert a.order == ["<18", "18-29", "30-44", "45-64", "65+"]
    inc = _profile("income_brackets.csv").get("income")
    assert inc.role == "dimension"
    assert inc.order == ["Under $25k", "$25k–$50k", "$50k–$75k", "$75k–$100k", "$100k+"]
    assert range_lower("Ohio") is None


def test_range_label_bars_keep_their_natural_order(tmp_path):
    r = show(FIX / "age_bands.csv", out_dir=tmp_path / "out")
    bar = next(o for o in r["options"] if o["form"] == "bar-chart" and o["rendered"])
    svg = (tmp_path / "out" / bar["files"]["svg"]).read_text()
    pos = [svg.find(f">{lab}<") for lab in ("&lt;18", "18-29", "30-44", "45-64", "65+")]
    assert all(p > 0 for p in pos) and pos == sorted(pos)


# ---------------------------------------------------------------- 7. wide time columns

def test_wide_year_columns_melt_to_long():
    t = load_table(FIX / "wide_years.csv")
    assert t.columns == ["state", "year", "value"]
    assert len(t) == 12
    assert t.reshape["time_columns"] == ["2019", "2020", "2021", "2022"]
    p = profile_table(t)
    assert p.get("year").role == "time" and p.get("value").role == "measure"
    assert any("melted to long form" in n for n in p.notes)
    keys = [_key(o) for o in rank_forms(p)[0]]
    assert keys[0] in ("line-chart", "small-multiples:line", "slope-chart")


def test_wide_fiscal_years_melt_and_carry_suppression(tmp_path):
    r = show(FIX / "wide_fy.csv", claim="Defense spending grew every year", out_dir=tmp_path / "out")
    assert r["source"]["reshape"]["time"] == "fiscal_year"
    assert r["source"]["reshape"]["rows_after"] == 15
    top = next(o for o in r["options"] if o["rendered"])
    assert top["form"] in ("line-chart", "slope-chart", "small-multiples")
    val = next(c for c in r["profile"]["columns"] if c["name"] == "value")
    assert val["states"] == {"suppressed": 1}
    spec = json.loads((tmp_path / "out" / "spec.json").read_text())
    assert spec["source"]["reshape"]["kind"] == "melt"


def test_period_headers_with_a_measure_stem_melt_and_name_the_values():
    t = table_from_records([{"city": "Metro", "homicides_2022": "410", "homicides_2023": "336"}])
    assert t.columns == ["city", "year", "homicides"] and t.column("year") == ["2022", "2023"]
    assert t.reshape["value_named"] and profile_table(t).get("homicides").label == "Homicides"


def test_two_measures_across_periods_are_not_melted_into_one():
    t = table_from_records([{"city": "Metro", "rent_2020": "1", "rent_2021": "2", "income_2020": "3", "income_2021": "4"}])
    assert t.reshape is None


def test_fiscal_periods_keep_their_labels_and_the_claim_names_the_values(tmp_path):
    r = show(FIX / "wide_fy.csv", claim="Defense spending grew every year", out_dir=tmp_path / "out")
    assert r["source"]["reshape"]["value_label"] == "Spending"
    assert any("labelled “Spending” from the claim" in n for n in r["profile"]["notes"])
    fy = next(c for c in r["profile"]["columns"] if c["name"] == "fiscal_year")
    assert fy["period"] == "fiscal" and "FY2020" in r["verification"]["summary"]


def test_a_lone_year_column_beside_measures_is_not_melted():
    t = load_table(FIX / "not_wide.csv")
    assert t.reshape is None and t.columns == ["city", "population", "2020"]


def test_tidy_can_be_turned_off():
    t = load_table(FIX / "wide_years.csv", tidy=False)
    assert t.reshape is None and "2019" in t.columns


# ---------------------------------------------------------------- many long categories

def test_forty_long_names_rank_sorted_bars_first_with_a_top_n_note(tmp_path):
    r = show(FIX / "occupations_many.csv",
             claim="Health and support occupations, all other specialised workers grew fastest",
             out_dir=tmp_path / "out")
    top = next(o for o in r["options"] if o["rendered"])
    assert (top["form"], top.get("variant")) in (("bar-chart", "top"), ("dot-plot", None), ("bar-chart", None))
    note = next(n for n in top["notes"] if n["check"] == "too-many-categories")
    assert "top 15 of 40" in note["detail"] and "table" in note["detail"]
    assert any(o["form"] == "table" for o in r["options"])


def test_win_loss_records_are_not_range_labels():
    t = table_from_records([{"team": f"T{i}", "record": f"{60 - i}-{20 + i}"} for i in range(8)])
    assert profile_table(t).get("record").order == []
