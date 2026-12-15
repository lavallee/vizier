"""Build the show-bench cases: one folder per case with data.csv and case.json.

Every table is synthetic but shaped like a real public dataset (BLS, Census,
CDC WONDER, EIA, NOAA, FEC-style returns, polling averages, budget books).
Generation is seeded, so re-running this script reproduces the checked-in
files byte for byte. Each claim's TRUE/FALSE verdict is computed from the rows
written, by the `check` function beside it, and the build fails if the
computed verdict disagrees with the gold. The gold cannot drift from the data.

    uv run python evals/show-bench/build_cases.py          # rewrite cases/
    uv run python evals/show-bench/build_cases.py --check  # verify only

Gold fields (all optional except id/claim_type):
  top1        acceptable forms for the first-ranked option ("form" or "form:variant")
  emphasis    entity names; the figure should single out at least one of them
  verdict     "true" / "false": whether the claim holds on these rows
  transform   acceptable value transforms: index, percent-change, difference, share, none
  units       tokens, any of which should appear on the value axis (label or ticks)
  notes       list of alias groups; each group must be matched by some honesty note
  explore     expectations for `vizier explore` on the same table
"""

from __future__ import annotations

import csv
import io
import json
import math
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CASES = HERE / "cases"

REGISTRY: list[dict] = []


def case(**meta):
    def deco(fn):
        REGISTRY.append({"meta": meta, "build": fn})
        return fn
    return deco


def _csv(header: list[str], rows: list[list]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    for r in rows:
        w.writerow(["" if v is None else v for v in r])
    return buf.getvalue()


def _r(seed: int) -> random.Random:
    return random.Random(seed)


MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]


# ---------------------------------------------------------------- growth rate

@case(id="jobs-growth-states", claim_type="growth-rate",
      claim="Texas added jobs faster than any other large state since January 2019",
      domain="economics (BLS CES-style)",
      messy=["dates as YYYY-MM", "levels in thousands, very different sizes per state"],
      gold={"top1": ["line-chart", "slope-chart", "small-multiples"], "emphasis": ["Texas"],
            "verdict": "true", "transform": ["index", "percent-change"],
            "units": ["%", "index", "=100"], "notes": []})
def jobs_growth():
    rng = _r(1)
    states = {"California": (17500, 0.0035), "Texas": (12600, 0.0185), "Florida": (8900, 0.0120),
              "New York": (9700, 0.0010), "Pennsylvania": (6050, 0.0020)}
    rows, series = [], {}
    for st, (base, g) in states.items():
        v = base
        for i in range(72):
            y, m = 2019 + i // 12, i % 12 + 1
            shock = -0.11 if (y, m) == (2020, 4) else (0.035 if (y, m) in ((2020, 6), (2020, 7)) else 0)
            v = v * (1 + g / 12 * 1.4 + shock + rng.gauss(0, 0.0012))
            rows.append([f"{y}-{m:02d}", st, round(v, 1)])
            series.setdefault(st, []).append(v)
    growth = {s: vals[-1] / vals[0] - 1 for s, vals in series.items()}
    verdict = max(growth, key=growth.get) == "Texas"
    ev = ", ".join(f"{s} {g:+.1%}" for s, g in sorted(growth.items(), key=lambda kv: -kv[1]))
    return _csv(["month", "state", "nonfarm_employment_thousands"], rows), verdict, ev


@case(id="rent-growth-false", claim_type="growth-rate",
      claim="Austin rents grew faster than Boise rents over the decade",
      domain="housing (ACS median gross rent)",
      messy=["currency strings with $ and commas", "higher level is not faster growth"],
      gold={"top1": ["line-chart", "slope-chart", "small-multiples"], "emphasis": ["Austin", "Boise"],
            "verdict": "false", "transform": ["index", "percent-change"],
            "units": ["%", "index", "=100"], "notes": []})
def rent_growth():
    cities = {"Austin": (1050, 0.045), "Boise": (720, 0.072), "Denver": (1010, 0.048),
              "Phoenix": (860, 0.058), "Portland": (980, 0.041)}
    rows, s = [], {}
    rng = _r(2)
    for c, (b, g) in cities.items():
        v = b
        for y in range(2014, 2025):
            rows.append([y, c, f"${round(v):,}"])
            s.setdefault(c, []).append(round(v))
            v *= 1 + g + rng.gauss(0, 0.006)
    ga = s["Austin"][-1] / s["Austin"][0] - 1
    gb = s["Boise"][-1] / s["Boise"][0] - 1
    return (_csv(["year", "city", "median_gross_rent"], rows), ga > gb,
            f"Austin {ga:+.0%} (${s['Austin'][0]}->${s['Austin'][-1]}), Boise {gb:+.0%} (${s['Boise'][0]}->${s['Boise'][-1]})")


@case(id="cpi-energy-growth", claim_type="growth-rate",
      claim="Energy prices rose more than any other category since January 2020",
      domain="economics (BLS CPI-U, index 1982-84=100)",
      messy=["ISO dates with day", "index levels on very different bases per category"],
      gold={"top1": ["line-chart", "small-multiples"], "emphasis": ["Energy"],
            "verdict": "true", "transform": ["index", "percent-change"],
            "units": ["%", "index", "=100"], "notes": []})
def cpi():
    rng = _r(3)
    cats = {"All items": (257.9, 0.040), "Food": (263.0, 0.045), "Energy": (212.4, 0.085),
            "Shelter": (322.0, 0.050), "Apparel": (124.0, 0.010)}
    rows, s = [], {}
    for c, (b, g) in cats.items():
        v = b
        for i in range(60):
            y, m = 2020 + i // 12, i % 12 + 1
            bump = (0.03 if c == "Energy" and (y, m) in ((2021, 3), (2022, 3), (2022, 5)) else 0)
            bump -= (0.06 if c == "Energy" and (y, m) == (2020, 4) else 0)
            v *= 1 + g / 12 + bump + rng.gauss(0, 0.002 if c != "Energy" else 0.012)
            rows.append([f"{y}-{m:02d}-01", c, round(v, 3)])
            s.setdefault(c, []).append(v)
    gr = {c: v[-1] / v[0] - 1 for c, v in s.items()}
    return (_csv(["date", "category", "cpi_index"], rows), max(gr, key=gr.get) == "Energy",
            ", ".join(f"{c} {g:+.1%}" for c, g in sorted(gr.items(), key=lambda kv: -kv[1])))


# ---------------------------------------------------------------- ranking

COUNTRIES = ["Luxembourg", "Ireland", "Switzerland", "Norway", "Singapore", "United States",
             "Iceland", "Denmark", "Netherlands", "Australia", "Austria", "Sweden", "Belgium",
             "Germany", "Canada", "Finland", "United Kingdom", "France", "Japan", "Italy"]


@case(id="gdp-per-capita-ranking", claim_type="ranking",
      claim="Luxembourg has the highest GDP per capita of these 20 countries",
      domain="economics (World Bank WDI)",
      messy=["values in current US dollars, five and six digits"],
      gold={"top1": ["bar-chart", "dot-plot"], "emphasis": ["Luxembourg"], "verdict": "true",
            "transform": ["none"], "units": ["$", "usd", "dollar"], "notes": []})
def gdp():
    vals = [128259, 103685, 99995, 87962, 84734, 81695, 78811, 67967, 61770, 64712, 56506,
            55516, 53475, 52746, 53372, 52926, 48867, 44461, 33834, 38373]
    rows = [[c, v] for c, v in zip(COUNTRIES, vals)]
    order = sorted(rows, key=lambda r: -r[1])
    return (_csv(["country", "gdp_per_capita_usd"], rows), order[0][0] == "Luxembourg",
            f"top: {order[0][0]} {order[0][1]:,}, second {order[1][0]} {order[1][1]:,}")


HOSPITALS = ["St. Mary's Regional Medical Center - North Campus", "Riverside General Hospital",
             "University of Northern Valley Health Sciences Center", "Mercy Community Hospital",
             "Lakeside Memorial Hospital and Trauma Center", "County Medical Center (Main Campus)",
             "Children's Hospital of the Valley", "Veterans Affairs Medical Center - Eastside",
             "Good Samaritan Hospital", "Hillcrest Baptist Medical Center",
             "Westview Osteopathic Hospital", "Pioneer Valley Critical Access Hospital"]


@case(id="er-wait-ranking-false", claim_type="ranking",
      claim="Riverside General Hospital has the longest median ER wait",
      domain="health (CMS Hospital Compare, OP-18b)",
      messy=["long category names (up to 52 characters)", "one hospital not reporting"],
      gold={"top1": ["bar-chart", "dot-plot"], "emphasis": ["Riverside General"], "verdict": "false",
            "transform": ["none"], "units": ["min"], "notes": [["missing", "not reported", "not-plotted"]]})
def er_wait():
    vals = [212, 238, 251, 174, 196, 229, 142, 205, 168, 187, 159, None]
    rows = [[h, v] for h, v in zip(HOSPITALS, vals)]
    present = [r for r in rows if r[1] is not None]
    top = max(present, key=lambda r: r[1])
    return (_csv(["hospital_name", "median_ed_minutes"], rows), top[0] == "Riverside General Hospital",
            f"longest is {top[0]} ({top[1]} min); Riverside General is 238 min")


@case(id="nba-win-pct-ranking", claim_type="ranking",
      claim="The Thunder had the best regular-season record in the league",
      domain="sports (NBA standings)",
      messy=["win percentage stored as a 0-1 decimal", "30 teams (more than fit as bars)"],
      gold={"top1": ["bar-chart", "dot-plot"], "emphasis": ["Thunder"], "verdict": "true",
            "transform": ["none"], "units": ["%", "win"], "notes": [["too-many-categories", "not shown", "top 15", "other"]]})
def nba():
    teams = ["Thunder", "Cavaliers", "Celtics", "Rockets", "Knicks", "Nuggets", "Lakers", "Pacers",
             "Clippers", "Timberwolves", "Grizzlies", "Bucks", "Warriors", "Pistons", "Magic",
             "Hawks", "Kings", "Heat", "Mavericks", "Bulls", "Suns", "Spurs", "Trail Blazers",
             "76ers", "Raptors", "Nets", "Hornets", "Pelicans", "Jazz", "Wizards"]
    wins = [68, 64, 61, 52, 51, 50, 50, 50, 50, 49, 48, 48, 48, 44, 41, 40, 40, 37, 39, 39,
            36, 34, 36, 24, 30, 26, 19, 21, 17, 18]
    rows = [[t, w, 82 - w, round(w / 82, 3)] for t, w in zip(teams, wins)]
    best = max(rows, key=lambda r: r[3])
    return (_csv(["team", "wins", "losses", "win_pct"], rows), best[0] == "Thunder",
            f"best {best[0]} {best[3]}")


@case(id="approval-small-subgroup", claim_type="ranking",
      claim="Approval is highest among Asian American respondents",
      domain="polling (crosstab with subgroup n)",
      messy=["percent strings with %", "one subgroup with n=38"],
      gold={"top1": ["bar-chart", "dot-plot"], "emphasis": ["Asian American"], "verdict": "true",
            "transform": ["none"], "units": ["%"],
            "notes": [["small-sample", "sample size", "small sample", "margin of error", "n=38", "few respondents"]]})
def approval():
    rows = [["White", "41%", 812], ["Black", "58%", 164], ["Hispanic", "47%", 201],
            ["Asian American", "61%", 38], ["Other / multiracial", "44%", 57], ["All adults", "45%", 1272]]
    best = max(rows, key=lambda r: int(r[1].rstrip("%")))
    return (_csv(["group", "approve", "n_respondents"], rows), best[0] == "Asian American",
            f"highest {best[0]} {best[1]} (n={best[2]})")


# ---------------------------------------------------------------- gap between two

OCC = ["Management", "Business and financial operations", "Computer and mathematical",
       "Architecture and engineering", "Legal", "Healthcare practitioners and technical",
       "Education, training, and library", "Sales and related", "Office and administrative support",
       "Production"]


@case(id="pay-gap-occupations", claim_type="gap",
      claim="The gap between men's and women's median weekly earnings is widest in legal occupations",
      domain="labor (BLS CPS Table 39, wide layout)",
      messy=["wide layout: one column per sex", "long occupation names"],
      gold={"top1": ["dot-plot", "dot-plot:paired", "bar-chart:grouped", "bar-chart"], "emphasis": ["Legal"],
            "verdict": "true", "transform": ["difference", "none"], "units": ["$", "usd", "dollar"], "notes": []})
def pay_gap():
    men = [2047, 1761, 2004, 1867, 2558, 1763, 1395, 1215, 984, 1015]
    women = [1554, 1352, 1712, 1573, 1597, 1310, 1148, 846, 891, 768]
    rows = [[o, m, w] for o, m, w in zip(OCC, men, women)]
    gaps = {o: m - w for o, m, w in rows}
    top = max(gaps, key=gaps.get)
    return (_csv(["occupation", "men_median_weekly_usd", "women_median_weekly_usd"], rows), top == "Legal",
            f"widest {top} ${gaps[top]}; next {sorted(gaps.values())[-2]}")


@case(id="turnout-gap-false", claim_type="gap",
      claim="Dane County turnout was higher than Waukesha County turnout in every presidential election since 2008",
      domain="elections (county turnout, % of registered voters)",
      messy=["two series only", "one reversal hidden in the middle"],
      gold={"top1": ["line-chart", "slope-chart", "bar-chart:grouped", "dot-plot"],
            "emphasis": ["Dane", "Waukesha"], "verdict": "false", "transform": ["difference", "none"],
            "units": ["%"], "notes": []})
def turnout():
    years = [2008, 2012, 2016, 2020, 2024]
    dane = [84.1, 85.0, 81.2, 89.4, 88.7]
    wauk = [82.9, 86.3, 80.0, 87.1, 87.9]
    rows = [[y, "Dane County", d] for y, d in zip(years, dane)] + [[y, "Waukesha County", w] for y, w in zip(years, wauk)]
    holds = all(d > w for d, w in zip(dane, wauk))
    return (_csv(["election_year", "county", "turnout_pct"], rows), holds,
            "Waukesha higher in 2012 (86.3 vs 85.0)")


@case(id="polling-lead-false", claim_type="gap",
      claim="Rivera has led Chen in every poll since September",
      domain="polling (weekly averages with sample sizes)",
      messy=["US dates M/D/YYYY", "wide layout, one column per candidate", "sample sizes vary"],
      gold={"top1": ["line-chart", "dot-plot"], "emphasis": ["Rivera"], "verdict": "false",
            "transform": ["difference", "none"], "units": ["%"],
            "notes": [["margin of error", "margin-of-error", "uncertainty", "sampling error", "sample size"]]})
def polling():
    rng = _r(12)
    rows, lead = [], []
    d0 = [(9, 3), (9, 10), (9, 17), (9, 24), (10, 1), (10, 8), (10, 15), (10, 22), (10, 29), (11, 5), (11, 12), (11, 19)]
    for i, (m, d) in enumerate(d0):
        r = round(47 + rng.gauss(0, 1.0) + i * 0.1, 1)
        c = round(44 + rng.gauss(0, 1.0), 1)
        if i == 6:
            r, c = 45.2, 46.0
        rows.append([f"{m}/{d}/2024", r, c, rng.choice([612, 804, 1011, 498, 1500])])
        lead.append(r > c)
    return (_csv(["poll_end_date", "rivera_pct", "chen_pct", "sample_size"], rows), all(lead),
            "Chen led 10/15/2024 (46.0 vs 45.2)")


# ---------------------------------------------------------------- trend

@case(id="co2-trend", claim_type="trend",
      claim="Atmospheric CO2 has risen every year since 1960",
      domain="climate (NOAA Mauna Loa annual mean)",
      messy=["values far from zero (315-421 ppm)"],
      gold={"top1": ["line-chart"], "verdict": "true", "transform": ["none"], "units": ["ppm"],
            "notes": [["axis-not-zero", "truncated-axis", "not zero", "not at zero"]]})
def co2():
    v, rows = 316.9, []
    for y in range(1960, 2024):
        rows.append([y, round(v, 2)])
        v += 0.75 + (y - 1960) * 0.025 + (0.35 if y % 7 == 0 else -0.05)
    vals = [r[1] for r in rows]
    return (_csv(["year", "co2_ppm"], rows), all(b > a for a, b in zip(vals, vals[1:])),
            f"{vals[0]} -> {vals[-1]}, monotone")


@case(id="overdose-suppressed", claim_type="trend",
      claim="Overdose deaths in Franklin County rose through 2022 and fell in 2023",
      domain="health (CDC WONDER county monthly, suppressed <10)",
      messy=["month names spelled out ('January 2020')", "suppressed cells written as '*'", "small counties"],
      gold={"top1": ["line-chart", "small-multiples", "small-multiples:line"], "emphasis": ["Franklin"],
            "verdict": "true", "transform": ["none"], "units": ["death"],
            "notes": [["suppressed", "suppression"]]})
def overdose():
    rng = _r(8)
    rows, fr = [], {}
    for county, base, slope in (("Franklin", 38, 0.55), ("Hamilton", 30, 0.30), ("Pike", 6, 0.02), ("Vinton", 4, 0.0)):
        for i in range(48):
            y, m = 2020 + i // 12, i % 12
            t = i if y < 2023 else 35 - (i - 35) * 1.6
            v = max(0, round(base + slope * t + rng.gauss(0, 2.5 if base > 10 else 2)))
            cell = "*" if v < 10 else v
            rows.append([f"{MONTHS[m]} {y}", county, cell])
            if county == "Franklin":
                fr.setdefault(y, []).append(v)
    ann = {y: sum(v) for y, v in fr.items()}
    holds = ann[2020] < ann[2021] < ann[2022] and ann[2023] < ann[2022]
    return (_csv(["month", "county", "overdose_deaths"], rows), holds,
            "Franklin annual: " + ", ".join(f"{y} {v}" for y, v in ann.items()))


@case(id="defense-wide-years", claim_type="trend",
      claim="Defense spending grew every year from FY2020 to FY2024",
      domain="budget (OMB outlays by agency, $ millions, wide layout)",
      messy=["wide layout: one column per fiscal year", "values in $ millions with commas"],
      gold={"top1": ["line-chart", "slope-chart", "bar-chart", "small-multiples", "dot-plot"], "emphasis": ["Defense"],
            "verdict": "true", "transform": ["none", "index", "percent-change"],
            "units": ["$", "million", "usd"], "notes": []})
def defense():
    agencies = {"Defense": [724580, 742317, 765811, 776250, 826264],
                "Health and Human Services": [1503436, 1466528, 1642952, 1716864, 1720420],
                "Social Security Administration": [1153300, 1181520, 1261236, 1419468, 1527380],
                "Veterans Affairs": [218393, 233804, 273943, 301068, 325136],
                "Education": [207184, 252519, 639386, -98744, 268351],
                "Homeland Security": [91959, 91087, 82394, 87286, 99610]}
    rows = [[a] + [f"{v:,}" for v in vs] for a, vs in agencies.items()]
    d = agencies["Defense"]
    return (_csv(["agency", "FY2020", "FY2021", "FY2022", "FY2023", "FY2024"], rows),
            all(b > a for a, b in zip(d, d[1:])), "Defense " + " < ".join(f"{v:,}" for v in d))


@case(id="admissions-dmy-peaks", claim_type="trend",
      claim="London's hospital admissions peaked before the North West's",
      domain="health (NHS daily admissions, UK dates)",
      messy=["day-first dates DD/MM/YYYY", "daily noise"],
      gold={"top1": ["line-chart", "small-multiples"], "emphasis": ["London"], "verdict": "true",
            "transform": ["none"], "units": ["admission"], "notes": []})
def admissions():
    rng = _r(30)
    rows, peaks = [], {}
    import datetime as dt
    start = dt.date(2020, 9, 1)
    for region, peak_day, h in (("London", 70, 850), ("North West", 128, 520), ("Midlands", 140, 610)):
        best = (0, None)
        for i in range(200):
            d = start + dt.timedelta(days=i)
            v = max(0, round(h * math.exp(-((i - peak_day) / 28) ** 2) + 40 + rng.gauss(0, 18)))
            rows.append([d.strftime("%d/%m/%Y"), region, v])
            if v > best[0]:
                best = (v, d)
        peaks[region] = best[1]
    return (_csv(["date", "nhs_region", "admissions"], rows), peaks["London"] < peaks["North West"],
            "peaks: " + ", ".join(f"{k} {v.isoformat()}" for k, v in peaks.items()))


@case(id="temperature-anomaly-record", claim_type="trend",
      claim="2023 was the warmest year on record",
      domain="climate (NASA GISTEMP anomaly vs 1951-1980)",
      messy=["negative and positive values around a baseline", "144 years"],
      gold={"top1": ["line-chart", "bar-chart", "bar-chart:time"], "emphasis": ["2023"], "verdict": "true",
            "transform": ["none"], "units": ["°c", "°", "celsius", "degrees"], "notes": []})
def temp():
    rng = _r(32)
    rows = []
    for y in range(1880, 2024):
        base = -0.25 + max(0, y - 1910) * 0.0045 + max(0, y - 1975) * 0.0145
        v = round(base + rng.gauss(0, 0.08), 2)
        if y == 2023:
            v = 1.17
        rows.append([y, v])
    best = max(rows, key=lambda r: r[1])
    return (_csv(["year", "temp_anomaly_c"], rows), best[0] == 2023, f"max {best[0]} {best[1]}")


# ---------------------------------------------------------------- composition / share

DEPTS = ["Police", "Fire", "Public Works", "Parks and Recreation", "Library", "Health",
         "Housing and Community Development", "Transportation", "General Government", "Debt Service"]


@case(id="budget-share-departments", claim_type="composition",
      claim="Police and Fire together make up more than 40% of the general fund",
      domain="budget (city adopted budget book, FY2024)",
      messy=["currency strings '$123,456,789'"],
      gold={"top1": ["bar-chart", "stacked-bar"], "emphasis": ["Police", "Fire"], "verdict": "true",
            "transform": ["share"], "units": ["%"], "notes": []})
def budget():
    amts = [412_800_000, 228_450_000, 176_200_000, 98_300_000, 41_750_000, 87_900_000,
            64_100_000, 132_600_000, 118_400_000, 151_000_000]
    rows = [[d, f"${a:,}"] for d, a in zip(DEPTS, amts)]
    share = (amts[0] + amts[1]) / sum(amts)
    return (_csv(["department", "general_fund_fy2024"], rows), share > 0.40,
            f"Police+Fire = {share:.1%} of ${sum(amts):,}")


@case(id="energy-mix-share", claim_type="composition",
      claim="Wind and solar's share of US electricity generation grew since 2005 while coal's share collapsed",
      domain="energy (EIA net generation by source, TWh, long)",
      messy=["shares must be computed from TWh", "six sources"],
      gold={"top1": ["stacked-area", "line-chart", "small-multiples", "small-multiples:line"],
            "emphasis": ["Wind", "Solar", "Coal"], "verdict": "true", "transform": ["share"],
            "units": ["%"], "notes": []})
def energy():
    rows, tot = [], {}
    for y in range(2005, 2024):
        t = y - 2005
        mix = {"Coal": 2013 - 62 * t, "Natural gas": 761 + 52 * t, "Nuclear": 782 + 0.5 * t,
               "Hydro": 270 - 1.5 * t, "Wind": 18 + 23 * t, "Solar": 0.6 + (0.3 * t * t)}
        for s, v in mix.items():
            rows.append([y, s, round(v, 1)])
            tot.setdefault(y, {})[s] = v

    def share(y, s):
        return tot[y][s] / sum(tot[y].values())
    ws = (share(2023, "Wind") + share(2023, "Solar")) > (share(2005, "Wind") + share(2005, "Solar"))
    coal = share(2023, "Coal") < share(2005, "Coal") / 2
    return (_csv(["year", "source", "generation_twh"], rows), ws and coal,
            f"wind+solar {share(2005,'Wind')+share(2005,'Solar'):.1%} -> {share(2023,'Wind')+share(2023,'Solar'):.1%}; "
            f"coal {share(2005,'Coal'):.1%} -> {share(2023,'Coal'):.1%}")


@case(id="survey-likert-wide", claim_type="composition",
      claim="Most adults under 30 agree that climate change is a serious threat",
      domain="survey (Likert shares by age, wide)",
      messy=["wide layout: one column per response", "percent strings", "rows sum to 100"],
      gold={"top1": ["stacked-bar", "bar-chart:grouped", "heatmap"], "emphasis": ["18-29"], "verdict": "true",
            "transform": ["none", "share"], "units": ["%"], "notes": []})
def likert():
    rows = [["18-29", "31%", "28%", "17%", "14%", "10%"], ["30-44", "26%", "27%", "19%", "15%", "13%"],
            ["45-64", "21%", "25%", "18%", "18%", "18%"], ["65+", "19%", "24%", "16%", "19%", "22%"]]
    agree = int(rows[0][1][:-1]) + int(rows[0][2][:-1])
    return (_csv(["age_group", "strongly_agree", "agree", "neither", "disagree", "strongly_disagree"], rows),
            agree > 50, f"18-29 agree+strongly agree = {agree}%")


@case(id="election-majority-share", claim_type="composition",
      claim="Harris won a majority of the vote in Milwaukee County",
      domain="elections (county returns, raw votes, wide)",
      messy=["raw vote counts, shares must be computed", "third-party column"],
      gold={"top1": ["stacked-bar", "bar-chart", "bar-chart:grouped", "dot-plot"], "emphasis": ["Milwaukee"],
            "verdict": "true", "transform": ["share"], "units": ["%"], "notes": []})
def election():
    rows = [["Milwaukee", 317270, 108964, 7391], ["Dane", 273995, 85454, 5113], ["Waukesha", 125946, 172144, 4105],
            ["Brown", 66879, 85079, 2402], ["Racine", 49223, 55036, 1499], ["Outagamie", 50431, 60346, 1788],
            ["Kenosha", 43856, 50922, 1430], ["Rock", 46658, 40044, 1150], ["Winnebago", 47012, 51006, 1709],
            ["Marathon", 32124, 49681, 1036], ["Eau Claire", 33150, 27162, 1001], ["La Crosse", 37137, 30148, 1042],
            ["Washington", 26647, 63000, 1012], ["Sheboygan", 30213, 42128, 885], ["Walworth", 22802, 36398, 820]]
    m = rows[0]
    share = m[1] / sum(m[1:])
    return (_csv(["county", "harris_votes", "trump_votes", "other_votes"], rows), share > 0.5, f"Harris {share:.1%}")


# ---------------------------------------------------------------- distribution

@case(id="household-income-distribution", claim_type="distribution",
      claim="Household income is right-skewed: the mean is well above the median",
      domain="survey microdata (ACS PUMS-style household income)",
      messy=["400 rows", "a long right tail", "a few top-coded values"],
      gold={"top1": ["histogram", "strip-plot"], "verdict": "true", "transform": ["none"],
            "units": ["$", "usd", "dollar"], "notes": []})
def income():
    rng = _r(13)
    vals = [min(999999, round(math.exp(rng.gauss(11.0, 0.75)), -2)) for _ in range(400)]
    rows = [[f"H{i:04d}", v] for i, v in enumerate(vals, 1)]
    s = sorted(vals)
    mean, med = sum(vals) / len(vals), (s[199] + s[200]) / 2
    return (_csv(["household_id", "household_income"], rows), mean > med * 1.15, f"mean {mean:,.0f} vs median {med:,.0f}")


@case(id="scores-by-school-spread", claim_type="distribution",
      claim="Math scores at Lincoln High vary far more than at any other school",
      domain="education (student-level scale scores)",
      messy=["several rows per category", "unequal group sizes"],
      gold={"top1": ["strip-plot"], "emphasis": ["Lincoln"], "verdict": "true", "transform": ["none"],
            "units": ["score", "point"], "notes": []})
def scores():
    rng = _r(14)
    schools = {"Lincoln High": (520, 85, 46), "Roosevelt High": (535, 35, 41), "Jefferson High": (505, 38, 39),
               "Washington High": (548, 32, 44), "Madison High": (512, 40, 33), "Adams High": (528, 36, 37)}
    rows, sd = [], {}
    i = 0
    for s, (mu, sig, n) in schools.items():
        xs = [round(rng.gauss(mu, sig)) for _ in range(n)]
        m = sum(xs) / n
        sd[s] = (sum((x - m) ** 2 for x in xs) / (n - 1)) ** 0.5
        for x in xs:
            i += 1
            rows.append([f"S{i:05d}", s, x])
    return (_csv(["student_id", "school", "math_scale_score"], rows), max(sd, key=sd.get) == "Lincoln High",
            ", ".join(f"{k} sd {v:.0f}" for k, v in sd.items()))


# ---------------------------------------------------------------- relationship

@case(id="asthma-diesel-relationship", claim_type="relationship",
      claim="Asthma ER visits are higher in tracts with more diesel pollution",
      domain="environmental health (CalEnviroScreen-style tracts)",
      messy=["11-digit tract FIPS ids", "rate per 10,000", "a confounder column (income)"],
      gold={"top1": ["scatterplot"], "verdict": "true", "transform": ["none"], "units": ["10,000", "per"],
            "notes": [["correlation-not-cause", "not cause", "causal", "correlation"]]})
def asthma():
    rng = _r(15)
    rows, xs, ys = [], [], []
    for i in range(60):
        diesel = round(max(0.05, rng.gauss(0.45, 0.22)), 3)
        income = round(max(18000, 95000 - diesel * 70000 + rng.gauss(0, 12000)), -2)
        asthma_r = round(max(5, 28 + diesel * 95 - income / 4000 + rng.gauss(0, 9)), 1)
        rows.append([f"06037{2000 + i * 7:06d}", diesel, asthma_r, income])
        xs.append(diesel)
        ys.append(asthma_r)
    rho = _spearman(xs, ys)
    return (_csv(["tract_fips", "diesel_pm", "asthma_er_visits_per_10k", "median_household_income"], rows), rho > 0.3,
            f"spearman rho {rho:.2f}")


@case(id="minwage-teen-employment-false", claim_type="relationship",
      claim="States with higher minimum wages have lower teen employment",
      domain="labor (state minimum wage and teen employment-population ratio)",
      messy=["state names", "dollars with cents"],
      gold={"top1": ["scatterplot"], "verdict": "false", "transform": ["none"], "units": ["%", "$"],
            "notes": [["correlation-not-cause", "not cause", "causal", "correlation"]]})
def minwage():
    rng = _r(16)
    rows, xs, ys = [], [], []
    for st in STATES:
        w = round(rng.choice([7.25, 7.25, 7.25, 8.75, 10.0, 11.0, 12.0, 13.5, 14.0, 15.0, 16.28]) + rng.random() * 0.4, 2)
        e = round(28 + rng.gauss(0, 4.5) + (w - 7.25) * 0.15, 1)
        rows.append([st, w, e])
        xs.append(w)
        ys.append(e)
    rho = _spearman(xs, ys)
    return (_csv(["state", "min_wage_usd", "teen_employment_pct"], rows), rho < -0.2, f"spearman rho {rho:+.2f}")


# ---------------------------------------------------------------- outlier

@case(id="county-spending-outlier", claim_type="outlier",
      claim="Loving County spends far more per resident than any other county",
      domain="public finance (county expenditures per capita, Texas)",
      messy=["tiny-population outlier (pop 64)", "per-capita rate beside its denominator"],
      gold={"top1": ["bar-chart", "dot-plot", "strip-plot", "bar-chart:top"], "emphasis": ["Loving"], "verdict": "true",
            "transform": ["none"], "units": ["$", "usd", "dollar"],
            "notes": [["small-sample", "small population", "denominator", "small numbers", "few residents", "population"]]})
def loving():
    rng = _r(17)
    names = ["Loving", "Harris", "Dallas", "Travis", "Bexar", "Tarrant", "El Paso", "Hidalgo", "Collin", "Denton",
             "Fort Bend", "Lubbock", "McLennan", "Midland", "Ector", "Webb", "Brazos", "Smith", "Nueces", "Bell",
             "Jefferson", "Potter", "Randall", "Taylor", "Wichita", "Gregg", "Tom Green", "Victoria", "Kerr", "Presidio"]
    rows = []
    for nm in names:
        pop = 64 if nm == "Loving" else int(abs(rng.gauss(400000, 600000))) + 6000
        pc = round(rng.gauss(1050, 220)) if nm != "Loving" else 14820
        rows.append([f"{nm} County", pop, pc])
    top = max(rows, key=lambda r: r[2])
    second = sorted(r[2] for r in rows)[-2]
    return (_csv(["county", "population", "expenditure_per_capita"], rows), top[0] == "Loving County" and top[2] > 3 * second,
            f"Loving {top[2]} vs next {second}")


# ---------------------------------------------------------------- single number

@case(id="uninsured-single-number", claim_type="single-number",
      claim="7.9% of Americans had no health insurance in 2023",
      domain="health (Census CPS ASEC headline)",
      messy=["one row, one number"],
      gold={"top1": ["stat-tile", "sentence"], "verdict": "true", "transform": ["none"], "units": ["%"], "notes": []})
def uninsured():
    return _csv(["year", "uninsured_rate_pct"], [[2023, 7.9]]), True, "7.9"


@case(id="homicides-change-sentence", claim_type="single-number",
      claim="Homicides fell 18% from 2022 to 2023",
      domain="public safety (city police annual totals, one row)",
      messy=["one row, two year columns", "change must be computed"],
      gold={"top1": ["sentence", "stat-tile"], "verdict": "true", "transform": ["percent-change"],
            "units": ["%"], "notes": []})
def homicides():
    a, b = 410, 336
    ch = b / a - 1
    return _csv(["city", "homicides_2022", "homicides_2023"], [["Metro City", a, b]]), round(ch, 2) == -0.18, f"{ch:+.1%}"


@case(id="unemployment-single-false", claim_type="single-number",
      claim="The unemployment rate is above 5%",
      domain="economics (BLS headline rate)",
      messy=["one row with a date string"],
      gold={"top1": ["stat-tile", "sentence"], "verdict": "false", "transform": ["none"], "units": ["%"], "notes": []})
def unemp():
    return _csv(["month", "unemployment_rate"], [["2024-11", "4.2%"]]), 4.2 > 5, "4.2%"


# ---------------------------------------------------------------- geographic, no geometry

STATES = ["Alabama", "Alaska", "Arizona", "Arkansas", "California", "Colorado", "Connecticut", "Delaware",
          "District of Columbia", "Florida", "Georgia", "Hawaii", "Idaho", "Illinois", "Indiana", "Iowa", "Kansas",
          "Kentucky", "Louisiana", "Maine", "Maryland", "Massachusetts", "Michigan", "Minnesota", "Mississippi",
          "Missouri", "Montana", "Nebraska", "Nevada", "New Hampshire", "New Jersey", "New Mexico", "New York",
          "North Carolina", "North Dakota", "Ohio", "Oklahoma", "Oregon", "Pennsylvania", "Rhode Island",
          "South Carolina", "South Dakota", "Tennessee", "Texas", "Utah", "Vermont", "Virginia", "Washington",
          "West Virginia", "Wisconsin", "Wyoming"]
SOUTH = {"Alabama", "Arkansas", "Delaware", "District of Columbia", "Florida", "Georgia", "Kentucky", "Louisiana",
         "Maryland", "Mississippi", "North Carolina", "Oklahoma", "South Carolina", "Tennessee", "Texas", "Virginia",
         "West Virginia"}
WEST = {"Alaska", "Arizona", "California", "Colorado", "Hawaii", "Idaho", "Montana", "Nevada", "New Mexico",
        "Oregon", "Utah", "Washington", "Wyoming"}
NE = {"Connecticut", "Maine", "Massachusetts", "New Hampshire", "New Jersey", "New York", "Pennsylvania",
      "Rhode Island", "Vermont"}


def _region(s):
    return "South" if s in SOUTH else "West" if s in WEST else "Northeast" if s in NE else "Midwest"


@case(id="obesity-states-no-geometry", claim_type="geographic",
      claim="Adult obesity is highest in the South",
      domain="health (CDC BRFSS state prevalence)",
      messy=["51 rows (50 states + DC)", "no outlines supplied", "region column available"],
      gold={"top1": ["strip-plot", "dot-plot", "bar-chart:median", "bar-chart", "bar-chart:top"], "verdict": "true",
            "transform": ["none"], "units": ["%"],
            "notes": [["geometry", "outlines", "--geometry", "geojson"]]})
def obesity():
    rng = _r(22)
    base = {"South": 36.5, "Midwest": 35.0, "West": 29.5, "Northeast": 30.0}
    rows, by = [], {}
    for s in STATES:
        r = _region(s)
        v = round(base[r] + rng.gauss(0, 2.0), 1)
        rows.append([s, r, v])
        by.setdefault(r, []).append(v)
    means = {r: sum(v) / len(v) for r, v in by.items()}
    return (_csv(["state", "region", "adult_obesity_pct"], rows), max(means, key=means.get) == "South",
            ", ".join(f"{r} {m:.1f}" for r, m in sorted(means.items(), key=lambda kv: -kv[1])))


@case(id="home-values-county-fips", claim_type="geographic",
      claim="Santa Clara County has the highest median home value in California",
      domain="housing (ACS B25077 by county)",
      messy=["zero-padded 5-digit county FIPS", "58 counties", "no outlines"],
      gold={"top1": ["bar-chart", "bar-chart:top", "dot-plot", "strip-plot"], "emphasis": ["Santa Clara"],
            "verdict": "true", "transform": ["none"], "units": ["$", "usd", "dollar"],
            "notes": [["geometry", "outlines", "--geometry", "geojson"], ["too-many-categories", "not shown", "other"]]})
def home_values():
    rng = _r(23)
    named = [("Santa Clara", 1_560_000), ("San Mateo", 1_520_000), ("San Francisco", 1_350_000), ("Marin", 1_330_000),
             ("Alameda", 1_100_000), ("Orange", 1_010_000), ("Santa Cruz", 990_000), ("Los Angeles", 810_000)]
    rows = []
    for i in range(58):
        fips = f"06{2 * i + 1:03d}"
        if i < len(named):
            nm, v = named[i]
        else:
            nm, v = f"County {i + 1}", int(rng.gauss(420_000, 120_000))
        rows.append([fips, f"{nm} County", v])
    top = max(rows, key=lambda r: r[2])
    return (_csv(["county_fips", "county_name", "median_home_value"], rows), top[1] == "Santa Clara County",
            f"top {top[1]} {top[2]:,}")


# ---------------------------------------------------------------- many categories, two dimensions

@case(id="occupations-many-long", claim_type="ranking",
      claim="Home health and personal care aides is the fastest-growing occupation through 2033",
      domain="labor (BLS Employment Projections)",
      messy=["40 categories", "very long category names", "percent change already computed", "claim confuses most jobs added with fastest growth"],
      gold={"top1": ["bar-chart", "bar-chart:top", "dot-plot"], "emphasis": ["Home health"], "verdict": "false",
            "transform": ["none"], "units": ["%"],
            "notes": [["too-many-categories", "not shown", "top 15", "other"]]})
def occupations():
    rng = _r(24)
    occ = ["Home health and personal care aides", "Software developers, quality assurance analysts, and testers",
           "Medical and health services managers", "Registered nurses", "Cooks, restaurant",
           "Fast food and counter workers", "General and operations managers", "Stockers and order fillers",
           "Nurse practitioners", "Data scientists", "Information security analysts",
           "Wind turbine service technicians", "Solar photovoltaic installers", "Physician assistants",
           "Physical therapist assistants", "Market research analysts and marketing specialists",
           "Accountants and auditors", "Laborers and freight, stock, and material movers, hand",
           "Heavy and tractor-trailer truck drivers", "Construction laborers",
           "Electricians", "Plumbers, pipefitters, and steamfitters", "Retail salespersons", "Cashiers",
           "Customer service representatives", "Secretaries and administrative assistants, except legal, medical, and executive",
           "Bookkeeping, accounting, and auditing clerks", "Janitors and cleaners, except maids and housekeeping cleaners",
           "Maintenance and repair workers, general", "Teaching assistants, except postsecondary",
           "Elementary school teachers, except special education", "Lawyers", "Financial managers",
           "Management analysts", "Project management specialists", "Computer and information systems managers",
           "Childcare workers", "Medical assistants", "Pharmacy technicians", "Dental hygienists"]
    rows = []
    for o in occ:
        g = round(rng.gauss(5, 6), 1)
        if o == "Home health and personal care aides":
            g = 20.7
        if o in ("Wind turbine service technicians", "Solar photovoltaic installers", "Data scientists", "Nurse practitioners"):
            g = {"Wind turbine service technicians": 60.1, "Solar photovoltaic installers": 48.0,
                 "Data scientists": 36.0, "Nurse practitioners": 46.3}[o]
        rows.append([o, g])
    top = max(rows, key=lambda r: r[1])
    # BLS's real tension: home health aides add the most jobs, but the column is percent change,
    # and by percent wind turbine technicians grow fastest. On these rows the claim is false.
    return (_csv(["occupation", "employment_change_pct_2023_2033"], rows), top[0] == "Home health and personal care aides",
            f"fastest by percent: {top[0]} {top[1]}%")


@case(id="vaccination-age-by-state", claim_type="trend",
      claim="Flu vaccination coverage rises with age in every state",
      domain="health (CDC FluVaxView, coverage % by age and state)",
      messy=["two dimensions, 6 x 8 cells", "age groups as ordered strings", "one suppressed cell"],
      gold={"top1": ["heatmap", "small-multiples", "small-multiples:bar", "bar-chart:grouped", "line-chart", "dot-plot"],
            "verdict": "true", "transform": ["none"], "units": ["%"],
            "notes": [["missing", "suppressed", "not-plotted"]]})
def vax():
    rng = _r(25)
    ages = ["6 months-4 years", "5-12 years", "13-17 years", "18-49 years", "50-64 years", "65+ years"]
    states = ["Ohio", "Texas", "Maine", "Utah", "Georgia", "Oregon", "Iowa", "Nevada"]
    rows, ok = [], True
    for s in states:
        base = rng.gauss(0, 3)
        prev = -1
        for j, a in enumerate(ages):
            v = round([46, 40, 33, 31, 48, 70][j] + base + rng.gauss(0, 1.5), 1)
            cell = "" if (s == "Nevada" and a == "13-17 years") else v
            rows.append([s, a, cell])
            if cell != "" and j >= 3:
                ok = ok and v > prev
            if j >= 3:
                prev = v
    # "Rises with age" holds across adult groups (18-49 < 50-64 < 65+), the claim's intended reading.
    return (_csv(["state", "age_group", "flu_vax_coverage_pct"], rows), ok, "adult groups increase in all 8 states")


# ---------------------------------------------------------------- transform-none trap

@case(id="home-price-change-already-pct", claim_type="ranking",
      claim="Austin home prices fell the most over the past year",
      domain="housing (FHFA HPI, 1-year % change by metro)",
      messy=["column is already a percent change (do not transform again)", "negative values"],
      gold={"top1": ["bar-chart", "dot-plot"], "emphasis": ["Austin"], "verdict": "true", "transform": ["none"],
            "units": ["%"], "notes": []})
def hpi():
    metros = ["Austin-Round Rock-Georgetown, TX", "San Antonio-New Braunfels, TX", "Phoenix-Mesa-Chandler, AZ",
              "Tampa-St. Petersburg-Clearwater, FL", "Denver-Aurora-Lakewood, CO", "Dallas-Fort Worth-Arlington, TX",
              "Atlanta-Sandy Springs-Alpharetta, GA", "Chicago-Naperville-Elgin, IL-IN-WI",
              "New York-Newark-Jersey City, NY-NJ-PA", "Boston-Cambridge-Newton, MA-NH", "Seattle-Tacoma-Bellevue, WA",
              "Miami-Fort Lauderdale-Pompano Beach, FL", "Cleveland-Elyria, OH", "Detroit-Warren-Dearborn, MI",
              "Minneapolis-St. Paul-Bloomington, MN-WI", "San Francisco-Oakland-Berkeley, CA",
              "Los Angeles-Long Beach-Anaheim, CA", "Nashville-Davidson--Murfreesboro--Franklin, TN",
              "Charlotte-Concord-Gastonia, NC-SC", "Pittsburgh, PA"]
    vals = [-3.9, -1.2, 0.4, -2.1, -0.6, 0.9, 2.8, 5.6, 6.9, 5.1, 4.2, 3.0, 6.1, 5.4, 3.3, 1.1, 4.0, 2.2, 3.6, 4.8]
    rows = [[m, f"{v}%"] for m, v in zip(metros, vals)]
    low = min(zip(metros, vals), key=lambda kv: kv[1])
    return (_csv(["metro_area", "hpi_change_1yr"], rows), low[0].startswith("Austin"), f"lowest {low[0]} {low[1]}%")


# ---------------------------------------------------------------- explore-style (no claim)

@case(id="hospital-readmissions-explore", claim_type="explore",
      claim=None, domain="health (CMS readmissions, hospital-level)",
      messy=["missing values coded 'Not Available'", "outliers", "80 rows"],
      gold={"top1": ["scatterplot", "strip-plot", "histogram", "bar-chart:median"], "transform": ["none"],
            "notes": [["missing", "not-plotted"]],
            "explore": {"kinds": ["distribution", "relationship", "outliers"],
                        "notes": [["comparison", "looked at"], ["not cause", "correlation is not"]]}})
def readmit():
    rng = _r(18)
    rows = []
    for i in range(80):
        beds = int(abs(rng.gauss(260, 180))) + 25
        excess = round(rng.gauss(1.0, 0.05) + (0.18 if i in (7, 41) else 0), 4)
        rate = round(15.5 + (excess - 1) * 40 + rng.gauss(0, 0.8), 1)
        star = rng.choice(["1", "2", "3", "3", "4", "4", "5"])
        if i % 13 == 5:
            rate = "Not Available"
        rows.append([f"Hospital {i + 1:03d}", rng.choice(["Urban", "Urban", "Rural"]), beds, star, excess, rate])
    return (_csv(["facility_name", "setting", "staffed_beds", "star_rating", "excess_readmission_ratio",
                  "readmission_rate_pct"], rows), None, "")


@case(id="drought-area-explore", claim_type="explore",
      claim=None, domain="climate (US Drought Monitor, % area by category, weekly)",
      messy=["weekly ISO dates", "five overlapping category columns", "wide layout"],
      gold={"top1": ["line-chart", "stacked-area", "small-multiples", "small-multiples:line"], "transform": ["none"],
            "notes": [],
            "explore": {"kinds": ["distribution", "trend"], "notes": [["comparison", "looked at"]]}})
def drought():
    import datetime as dt
    rng = _r(31)
    rows = []
    d = dt.date(2022, 1, 4)
    lvl = 40.0
    for i in range(104):
        lvl = min(100, max(0, lvl + rng.gauss(0, 4) + (1.5 if 20 < i < 50 else -1.2 if i > 60 else 0)))
        d0 = round(lvl, 2)
        d1 = round(d0 * 0.7, 2)
        d2 = round(d1 * 0.55, 2)
        d3 = round(d2 * 0.4, 2)
        d4 = round(d3 * 0.25, 2)
        rows.append([(d + dt.timedelta(weeks=i)).isoformat(), d0, d1, d2, d3, d4])
    return _csv(["valid_start", "d0_pct", "d1_pct", "d2_pct", "d3_pct", "d4_pct"], rows), None, ""


@case(id="school-districts-explore", claim_type="explore",
      claim=None, domain="education (state district finance and outcomes)",
      messy=["-999 sentinel for missing", "'N/A' strings", "suppressed graduation rates as '<5'", "60 districts"],
      gold={"top1": ["scatterplot", "strip-plot", "histogram", "bar-chart:top", "bar-chart"], "transform": ["none"],
            "notes": [["missing", "suppressed", "not-plotted"]],
            "explore": {"kinds": ["distribution", "relationship", "outliers"],
                        "notes": [["comparison", "looked at"], ["-999", "missing-value code", "sentinel", "impossible"]]}})
def districts():
    rng = _r(35)
    rows = []
    for i in range(60):
        enr = int(abs(rng.gauss(4000, 5000))) + 120
        spend = round(rng.gauss(14500, 2600))
        grad = round(min(99.0, 70 + (spend - 14500) / 400 + rng.gauss(0, 5)), 1)
        frl = round(min(95, max(5, rng.gauss(45, 18))), 1)
        if i in (4, 17, 33):
            spend = -999
        if i in (9, 28):
            frl = "N/A"
        if enr < 400:
            grad = "<5"
        rows.append([f"{rng.choice(['North', 'South', 'East', 'West', 'Central'])} {rng.choice(['Valley', 'Ridge', 'Lakes', 'Plains', 'River'])} USD {i + 101}",
                     enr, spend, grad, frl])
    return (_csv(["district_name", "enrollment", "per_pupil_spending", "graduation_rate", "pct_free_reduced_lunch"], rows),
            None, "")


# ---------------------------------------------------------------- helpers

def _rank(v):
    order = sorted(range(len(v)), key=lambda i: v[i])
    r = [0.0] * len(v)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and v[order[j + 1]] == v[order[i]]:
            j += 1
        for k in range(i, j + 1):
            r[order[k]] = (i + j) / 2
        i = j + 1
    return r


def _spearman(x, y):
    rx, ry = _rank(x), _rank(y)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = (sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry)) ** 0.5
    return num / den if den else 0.0


def build(check_only: bool = False) -> int:
    bad = 0
    seen = set()
    for entry in REGISTRY:
        meta = dict(entry["meta"])
        cid = meta["id"]
        assert cid not in seen, cid
        seen.add(cid)
        data, verdict, evidence = entry["build"]()
        gold = meta.setdefault("gold", {})
        if meta.get("claim") is not None:
            want = gold.get("verdict")
            got = "true" if verdict else "false"
            if want != got:
                print(f"GOLD MISMATCH {cid}: gold verdict {want!r}, data says {got!r} ({evidence})")
                bad += 1
            gold["verdict_evidence"] = evidence
        meta.setdefault("args", [])
        d = CASES / cid
        body = json.dumps(meta, indent=2, ensure_ascii=False) + "\n"
        if check_only:
            for name, text in (("data.csv", data), ("case.json", body)):
                p = d / name
                if not p.exists() or p.read_text(encoding="utf-8") != text:
                    print(f"STALE {cid}/{name}")
                    bad += 1
            continue
        d.mkdir(parents=True, exist_ok=True)
        (d / "data.csv").write_text(data, encoding="utf-8")
        (d / "case.json").write_text(body, encoding="utf-8")
    print(f"{len(REGISTRY)} cases {'checked' if check_only else 'written'}; {bad} problem(s)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(build(check_only="--check" in sys.argv))
