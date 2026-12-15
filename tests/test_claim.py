"""Claim-aware `vizier show`: parse the claim, check it against the rows, draw it on its own terms.

All offline and deterministic — keyword rules and the table's values, no model.

Runnable: uv run pytest tests/test_claim.py -q
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from vizier.show import show
from vizier.show import svg as S
from vizier.show.claim import parse
from vizier.show.profile import _unit_hint, humanize, profile_table
from vizier.show.rank import rank_forms
from vizier.show.table import load_table
from vizier.show.verify import verify

ROOT = Path(__file__).parent.parent
RENT = ROOT / "examples" / "rent-trends.csv"
FIX = Path(__file__).parent / "fixtures" / "claims"
UNINSURED = FIX / "uninsured.csv"
EARNINGS = FIX / "earnings.csv"
HOMES = FIX / "home-prices.csv"
RATES = Path(__file__).parent / "fixtures" / "show" / "suppressed" / "rates.csv"


def _parse(path, text):
    t = load_table(path)
    p = profile_table(t)
    return parse(text, t, p), t, p


def _verdict(path, text):
    c, t, p = _parse(path, text)
    _, fields = rank_forms(p, text, prefer_dims=[c.entity_column] if c.entity_column else None)
    return verify(c, t, p, fields)


# ------------------------------------------------------------------ labels and units

@pytest.mark.parametrize("name,unit,label", [
    ("median_rent", "USD", "Median rent"),
    ("income_usd", "USD", "Income"),              # the unit token moves to the unit
    ("uninsured_pct", "%", "Uninsured"),
    ("unitsBuilt", None, "Units built"),
    ("pm25_avg", None, "PM2.5 average"),
    ("county_fips", None, "County FIPS"),
    ("gdp_per_capita", None, "GDP per capita"),
    ("no_of_cases", None, "Number of cases"),
    ("Chronic absence rate", None, "Chronic absence rate"),   # already words: left alone
])
def test_humanize(name, unit, label):
    assert humanize(name, unit) == label


@pytest.mark.parametrize("name,vals,unit", [
    ("median_rent", ["1850"], "USD"),
    ("median_home_value", ["300000"], "USD"),     # "value" needs a second money cue
    ("home_value_index", ["300"], None),          # an index is not money
    ("units_built", ["420"], None),
    ("x", ["$3", "$4"], "USD"),                   # from the values
    ("x", ["€3", "€4"], "EUR"),
    ("x", ["4%", "5%"], "%"),
    ("rate_pct", ["4.1"], "%"),
    ("score", ["3"], None),
])
def test_unit_inference(name, vals, unit):
    assert _unit_hint(name, vals) == unit


def test_profile_labels_and_units_and_datapackage_wins():
    p = profile_table(load_table(RENT))
    rent = p.get("median_rent")
    assert rent.label == "Median rent" and rent.unit == "USD"
    # a datapackage title and unit win over inference
    r = profile_table(load_table(RATES)).get("rate")
    assert r.label == "Chronic absence rate" and r.unit == "%"


def test_axis_label_is_humanized_with_unit(tmp_path):
    r = show(RENT, out_dir=tmp_path / "o")
    svg = (tmp_path / "o" / r["options"][0]["files"]["svg"]).read_text()
    assert "Median rent ($)" in svg and ">median_rent<" not in svg


# ------------------------------------------------------------------ parser

@pytest.mark.parametrize("path,text,kind,ents,extra", [
    (RENT, "Rents rose fastest downtown", "growth", ["Downtown"],
     {"direction": "up", "extreme": "most", "metric": "percent", "measures": ["median_rent"]}),
    (RENT, "Northside rents grew the slowest", "growth", ["Northside"], {"extreme": "least"}),
    (RENT, "Downtown's rent rose faster than Midtown's", "growth", ["Downtown", "Midtown"], {}),
    (RENT, "Rents rose in Westside since 2019", "trend", ["Westside"], {"direction": "up", "years": [2019]}),
    (RENT, "Downtown accounts for more than a third of new units built", "share", ["Downtown"],
     {"threshold": 33.3, "threshold_op": ">", "measures": ["units_built"]}),
    (RENT, "Rents are higher where incomes are higher", "relationship", [],
     {"measures": ["median_rent", "median_income"], "direction": "up"}),
    (RENT, "Downtown rents are higher than the rest of the city", "gap", ["Downtown"],
     {"against_rest": True, "extreme": "more"}),
    (RENT, "Which district's rent rose fastest?", "growth", [], {"question": True}),
    (UNINSURED, "Texas has the highest uninsured rate", "ranking", ["Texas"], {"extreme": "most"}),
    (UNINSURED, "Massachusetts has fewer uninsured than any other state", "ranking", ["Massachusetts"],
     {"extreme": "least"}),
    (UNINSURED, "Texas has twice the uninsured rate of California", "gap", ["Texas", "California"], {"ratio": 2.0}),
    (UNINSURED, "Texas is an outlier", "outlier", ["Texas"], {"measure_inferred": True}),
    (EARNINGS, "The gap between men's and women's earnings narrowed", "gap", ["Men", "Women"], {"direction": "down"}),
    (EARNINGS, "Women earn less than men", "gap", ["Women", "Men"], {"extreme": "less"}),
    (HOMES, "Home prices rose fastest in Boston", "growth", ["Boston"], {"measures": ["median_home_price"]}),
    (HOMES, "Austin home prices fell after 2022", "trend", ["Austin"], {"direction": "down", "years": [2022]}),
    (RATES, "Absence fell in Cedar", "trend", ["Cedar"], {"measures": ["rate"]}),
])
def test_parser(path, text, kind, ents, extra):
    c, _, _ = _parse(path, text)
    assert c.kind == kind, c
    assert c.entity_values == ents
    for k, v in extra.items():
        assert getattr(c, k) == v, (k, getattr(c, k))


def test_parser_matches_entities_case_space_and_possessive_insensitively(tmp_path):
    p = tmp_path / "t.csv"
    p.write_text("area,v\nNorth Side,1\nNew York,2\nYork,3\nSouth End,4\n")
    t = load_table(p)
    prof = profile_table(t)
    assert parse("northside beat york", t, prof).entity_values == ["North Side", "York"]
    # the longest value wins its words: "New York" is not also "York"
    assert parse("New York's v is highest", t, prof).entity_values == ["New York"]


def test_parser_no_claim_and_no_match():
    t = load_table(RENT)
    prof = profile_table(t)
    assert parse(None, t, prof) is None and parse("  ", t, prof) is None
    c = parse("Look at this table", t, prof)
    assert c.kind is None and c.entities == []


# ------------------------------------------------------------------ verification

@pytest.mark.parametrize("path,text,status,needle", [
    (RENT, "Rents rose fastest downtown", "supported", "43%"),
    (RENT, "Rents rose fastest in Westside", "not-supported", "Downtown rose fastest"),
    (RENT, "Northside rents grew the slowest", "supported", "slowest of 4"),
    (RENT, "Midtown rents rose faster than Downtown rents", "not-supported", "+25%"),
    (HOMES, "Home prices rose fastest in Boston", "not-supported", "Boise rose fastest (+129%)"),
    (HOMES, "Austin home prices fell after 2022", "supported", "−20%"),
    (HOMES, "Austin home prices rose after 2022", "not-supported", "$560,000 to $450,000"),
    (UNINSURED, "Texas has the highest uninsured rate", "supported", "16.6%"),
    (UNINSURED, "Florida has the highest uninsured rate", "not-supported", "Texas is highest"),
    (UNINSURED, "Texas has twice the uninsured rate of California", "supported", "2.6×"),
    (UNINSURED, "Texas has twice the uninsured rate of Oklahoma", "not-supported", "1.2×"),
    (UNINSURED, "Texas is an outlier", "not-supported", "inside it"),
    (EARNINGS, "Women earn less than men", "supported", "$204"),
    (EARNINGS, "The gap between men's and women's earnings narrowed", "not-supported", "widened"),
    (EARNINGS, "The gap between men's and women's earnings widened", "supported", "$152"),
    (RENT, "Downtown accounts for more than a third of new units built", "supported", "37.5%"),
    (RENT, "Downtown accounts for more than half of new units built", "not-supported", "37.5%"),
    (RENT, "Rents are higher where incomes are higher", "supported", "ρ ="),
    (RENT, "Which district's rent rose fastest?", "question", "Downtown rose fastest"),
])
def test_verify(path, text, status, needle):
    v = _verdict(path, text)
    assert v.status == status, v.line
    assert needle in v.line, v.line


def test_verify_says_when_rate_and_amount_disagree():
    v = _verdict(HOMES, "Home prices rose fastest in Boston")
    assert any("In absolute terms Boston rose most" in d for d in v.detail)


def test_verify_says_when_a_gap_narrows_one_way_and_widens_another():
    v = _verdict(EARNINGS, "The gap between men's and women's earnings narrowed")
    assert any("As a ratio it narrowed" in d for d in v.detail)


@pytest.mark.parametrize("text,needle", [
    ("Downtown accounts for more than a third of median rent", "doesn't add up"),   # a share of a median
])
def test_verify_cant_tell(text, needle):
    v = _verdict(RENT, text)
    assert v.status == "cant-tell" and needle in v.summary


def test_verify_cant_tell_without_time(tmp_path):
    p = tmp_path / "t.csv"
    p.write_text("district,rent\nA,1\nB,2\nC,3\n")
    v = _verdict(p, "Rents rose fastest in A")
    assert v.status == "cant-tell" and "time column" in v.summary


# ------------------------------------------------------------------ encoding + ranking + rendering

def _svg(tmp_path, r, rank=1):
    o = next(o for o in r["options"] if o["rank"] == rank)
    return o, (tmp_path / "o" / o["files"]["svg"]).read_text()


def test_growth_claim_ranks_percent_change_view_first_with_emphasis(tmp_path):
    r = show(RENT, claim="Rents rose fastest downtown", out_dir=tmp_path / "o")
    o, svg = _svg(tmp_path, r)
    assert (o["form"], o["variant"]) == ("line-chart", "change")
    assert o["transform"]["kind"] == "percent-change" and o["transform"]["base"] == "2019"
    assert "rate of change" in o["reason"] and "rose fastest" in o["reason"]
    ET.fromstring(svg)
    accent = r["emphasis"]["colors"]["Downtown"]
    assert f'stroke="{accent}"' in svg and f'stroke="{S.MUTE}"' in svg   # claimed in accent, the rest muted
    assert "vz-emph" in svg and "Fastest of 4" in svg and "+43%" in svg
    assert "Midtown +25%" in svg                                          # muted series keep their labels
    assert "Supported by these rows" in svg                               # the verdict is on the figure
    assert svg.count('class="vz-title"') == 1 and "Rents rose fastest downtown" in svg
    # the untransformed view is still offered, emphasized, with the callout
    lvl = next(x for x in r["options"] if x["form"] == "line-chart" and not x.get("variant"))
    lsvg = (tmp_path / "o" / lvl["files"]["svg"]).read_text()
    assert "+43% since 2019" in lsvg and "Median rent ($)" in lsvg
    assert o["checks"]["structure"] == [] and lvl["checks"]["structure"] == []


def test_false_claim_is_never_the_headline(tmp_path):
    r = show(HOMES, claim="Home prices rose fastest in Boston", out_dir=tmp_path / "o")
    assert r["verification"]["status"] == "not-supported"
    o, svg = _svg(tmp_path, r)
    assert o["words"]["title"] != "Home prices rose fastest in Boston"
    assert "CLAIM NOT SUPPORTED BY THESE ROWS" in svg
    assert "Boise rose fastest" in o["words"]["subtitle"]
    note = next(n for n in o["notes"] if n["check"] == "claim-support")
    assert note["status"] == "not-supported" and note["severity"] == "warn"
    # both the claimed series and the one that actually rose fastest are emphasized
    assert r["emphasis"]["keys"] == ["Boston", "Boise"]
    assert "Fastest of 5" in svg and "3rd of 5" in svg
    assert o["checks"]["structure"] == []


def test_ranking_claim_highlights_the_claimed_bar(tmp_path):
    r = show(UNINSURED, claim="Texas has the highest uninsured rate", out_dir=tmp_path / "o")
    o, svg = _svg(tmp_path, r)
    assert o["form"] == "bar-chart" and o["emphasis"]["keys"] == ["Texas"]
    acc = r["emphasis"]["colors"]["Texas"]
    assert svg.count(f'fill="{acc}"') == 1 and svg.count(f'fill="{S.MUTE_BAR}"') == 11
    assert "Highest of 12" in svg and "12.0%" in svg   # one number of decimals on every label


def test_ranking_claim_keeps_claimed_bar_past_a_top_n_cut(tmp_path):
    names = [f"Town {a}{b}" for a in "ABCD" for b in "abcdefg"]       # 28 categories: top 15 + the rest
    p = tmp_path / "t.csv"
    p.write_text("town,score\n" + "\n".join(f"{n},{100 - i}" for i, n in enumerate(names)))
    r = show(p, claim="Town Dg has the highest score", out_dir=tmp_path / "o")
    assert r["verification"]["status"] == "not-supported" and "ranks 28th of 28" in r["verification"]["summary"]
    bar = next(o for o in r["options"] if o["form"] == "bar-chart" and o.get("files"))
    assert bar["variant"] == "top"
    svg = (tmp_path / "o" / bar["files"]["svg"]).read_text()
    assert ">Town Dg<" in svg and ">Town Aa<" in svg and ">Town Cd<" not in svg


def test_ranking_over_time_draws_the_latest_period(tmp_path):
    r = show(RENT, claim="Northside has the lowest rent", out_dir=tmp_path / "o")
    o = r["options"][0]
    assert (o["form"], o["variant"]) == ("bar-chart", "latest") and o["transform"]["at"] == "2024"
    assert r["verification"]["status"] == "supported"


def test_gap_over_time_draws_the_difference_on_zero(tmp_path):
    r = show(EARNINGS, claim="The gap between men's and women's earnings narrowed", out_dir=tmp_path / "o")
    o, svg = _svg(tmp_path, r)
    assert (o["form"], o["variant"]) == ("line-chart", "difference")
    assert o["transform"]["minuend"] == "Men" and "Gap: Men minus Women" in svg
    assert ">$0<" in svg                                     # read against zero
    assert "$204 in 2024, up from $152" in svg               # the callout on the claimed mark
    assert not any(n["check"] == "axis-not-zero" for n in o["notes"])


def test_share_claim_draws_shares(tmp_path):
    r = show(RENT, claim="Downtown accounts for more than a third of new units built", out_dir=tmp_path / "o")
    o, svg = _svg(tmp_path, r)
    assert (o["form"], o["variant"]) == ("bar-chart", "share")
    assert "37.5%" in svg and "Share of total units built, 2024 (%)" in svg


def test_trend_claim_emphasizes_without_a_transform(tmp_path):
    r = show(HOMES, claim="Austin home prices fell after 2022", out_dir=tmp_path / "o")
    o, svg = _svg(tmp_path, r)
    assert o["form"] == "line-chart" and not o.get("transform")
    assert "−20% since 2022" in svg and o["words"]["title"] == "Austin home prices fell after 2022"


def test_relationship_claim_keeps_scatter_and_says_not_cause(tmp_path):
    p = tmp_path / "t.csv"
    p.write_text("tract,diesel,asthma\n" + "\n".join(f"t{i},{i * 1.5 + (i % 3)},{4 + i * 0.4 - (i % 2)}" for i in range(20)))
    r = show(p, claim="Asthma is higher where diesel is higher", out_dir=tmp_path / "o")
    assert r["options"][0]["form"] == "scatterplot"
    assert r["verification"]["status"] == "supported"
    assert "not one causing the other" in " ".join(r["verification"]["detail"])


def test_question_gets_an_answer_and_keeps_the_question_as_subtitle(tmp_path):
    r = show(RENT, claim="Which district's rent rose fastest?", out_dir=tmp_path / "o")
    assert r["verification"]["status"] == "question"
    o = r["options"][0]
    assert o["variant"] == "change" and o["words"]["title"] != "Which district's rent rose fastest?"
    assert o["words"]["subtitle"].startswith("Which district's rent rose fastest?")
    assert "Downtown" in r["emphasis"]["keys"]


def test_no_claim_means_no_emphasis_and_no_claim_view(tmp_path):
    r = show(RENT, out_dir=tmp_path / "o")
    assert r["claim_parse"] is None and r["verification"] is None and r["emphasis"] is None
    assert all(not o.get("transform") for o in r["options"])
    svg = (tmp_path / "o" / r["options"][0]["files"]["svg"]).read_text()
    assert "vz-emph" not in svg and S.MUTE not in svg


def test_explicit_series_override_is_respected_with_a_claim(tmp_path):
    r = show(RENT, claim="Rents rose fastest downtown", overrides={"series": "district"}, out_dir=tmp_path / "o")
    assert r["options"][0]["roles"]["series"] == "district"


def test_claim_rendering_is_deterministic(tmp_path):
    a = show(HOMES, claim="Home prices rose fastest in Boston", out_dir=tmp_path / "a")
    show(HOMES, claim="Home prices rose fastest in Boston", out_dir=tmp_path / "b")
    fa = a["options"][0]["files"]["svg"]
    assert (tmp_path / "a" / fa).read_text() == (tmp_path / "b" / fa).read_text()


def test_spec_carries_claim_parse_verification_and_emphasis(tmp_path):
    from click.testing import CliRunner

    from vizier.cli import main
    res = CliRunner().invoke(main, ["show", str(RENT), "--for", "Rents rose fastest downtown", "--format", "spec"])
    assert res.exit_code == 0, res.output
    spec = json.loads(res.output)
    assert spec["claim_parse"]["kind"] == "growth"
    assert spec["claim_parse"]["entities"][0] == {"column": "district", "value": "Downtown", "text": "downtown",
                                                  "position": 3}
    assert spec["verification"]["status"] == "supported"
    assert spec["verification"]["values"]["Downtown"] == pytest.approx(42.7027, abs=1e-3)
    assert spec["emphasis"]["keys"] == ["Downtown"] and spec["emphasis"]["muted"] == S.MUTE
    assert spec["chosen"]["transform"]["kind"] == "percent-change"
    assert spec["chosen"]["emphasis"]["callouts"]["Downtown"] == "Fastest of 4"
    assert any(a.get("transform") is None and a["form"] == "line-chart" for a in spec["alternatives"])
    # the text report leads with the verdict
    res = CliRunner().invoke(main, ["show", str(HOMES), "--for", "Home prices rose fastest in Boston",
                                    "--out", str(tmp_path / "o")])
    assert res.exit_code == 0 and "claim check [NOT SUPPORTED]" in res.output


def test_html_page_shows_the_verdict(tmp_path):
    show(HOMES, claim="Home prices rose fastest in Boston", out_dir=tmp_path / "o")
    html = (tmp_path / "o" / "index.html").read_text()
    assert "Claim check — Not supported." in html


def test_datawrapper_gets_the_derived_rows(tmp_path):
    r = show(RENT, claim="Rents rose fastest downtown", datawrapper=True,
             dw_client=__import__("vizier.show.datawrapper", fromlist=["x"]).DatawrapperClient(token=""))
    dw = r["datawrapper"]
    assert dw["form"] == "line-chart" and dw["variant"] == "change"
    put = next(q for q in dw["requests"] if q["method"] == "PUT")
    assert "Change in median rent since 2019" in put["body"] or "Downtown" in put["body"]
    assert "42.7" in put["body"]


def test_trend_across_a_missing_period_says_so():
    v = _verdict(RATES, "Absence fell in Cedar")
    assert v.status == "supported" and "−2.5 pts" in v.summary
    assert any("no value for 2022" in d for d in v.detail)


@pytest.mark.parametrize("step,label", [(2.5, "7.5%"), (0.25, "0.75%"), (50, "150%"), (1, "3%")])
def test_tick_labels_print_their_step_exactly(step, label):
    # a 2.5 step used to print 7.5 as "8%"
    assert S.tick_formatter([0, step, 2 * step, 3 * step], "%")(3 * step) == label
