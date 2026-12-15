"""Vega-Lite in both directions: `show --format vega-lite` and `review-spec`.

The Vega-Lite v5 JSON schema is vendored, gzipped, at
tests/fixtures/vegalite/vega-lite-v5.schema.json.gz (fetched 2026-12-14 from
https://vega.github.io/schema/vega-lite/v5.json — npm `vega-lite` 5.23.0;
BSD-3-Clause, (c) the University of Washington Interactive Data Lab). It is
test-only: nothing at runtime reads it or reaches the network.
"""

from __future__ import annotations

import copy
import gzip
import json
from functools import lru_cache
from pathlib import Path

import pytest
from click.testing import CliRunner

from vizier.analyze.spec_review import review_spec, walk
from vizier.cli import main
from vizier.jsonpatch import JsonPatchError, apply_patch, pointer
from vizier.show import show
from vizier.show import vegalite as VL
from vizier.show.table import table_from_records

ROOT = Path(__file__).resolve().parent.parent
FIX = ROOT / "tests" / "fixtures" / "vegalite"
RENT = ROOT / "examples" / "rent-trends.csv"


@lru_cache(maxsize=1)
def _validator():
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads(gzip.open(FIX / "vega-lite-v5.schema.json.gz").read())
    return jsonschema.Draft7Validator(schema)


def schema_errors(spec: dict) -> list[str]:
    return [f"{list(e.absolute_path)}: {e.message[:200]}" for e in _validator().iter_errors(spec)][:5]


def load(name: str) -> dict:
    return json.loads((FIX / name).read_text())


# ----------------------------------------------------------------------------- JSON Patch

def test_json_patch_rfc6902_operations():
    doc = {"foo": ["bar", "baz"], "a/b": 1, "m~n": 2, "obj": {"x": 1}}
    out = apply_patch(doc, [
        {"op": "add", "path": "/foo/1", "value": "qux"},
        {"op": "add", "path": "/foo/-", "value": "end"},
        {"op": "remove", "path": "/a~1b"},
        {"op": "replace", "path": "/m~0n", "value": 3},
        {"op": "move", "from": "/obj/x", "path": "/obj/y"},
        {"op": "copy", "from": "/foo/0", "path": "/first"},
        {"op": "test", "path": "/first", "value": "bar"},
    ])
    assert out == {"foo": ["bar", "qux", "baz", "end"], "m~n": 3, "obj": {"y": 1}, "first": "bar"}
    assert doc["foo"] == ["bar", "baz"], "input must not be mutated"
    assert pointer("layer", 0, "a/b") == "/layer/0/a~1b"
    with pytest.raises(JsonPatchError):
        apply_patch(doc, [{"op": "test", "path": "/foo/0", "value": "nope"}])
    with pytest.raises(JsonPatchError):
        apply_patch(doc, [{"op": "replace", "path": "/missing", "value": 1}])
    with pytest.raises(JsonPatchError):
        apply_patch(doc, [{"op": "remove", "path": "/foo/9"}])
    assert apply_patch(doc, [{"op": "replace", "path": "", "value": {"whole": True}}]) == {"whole": True}


# ----------------------------------------------------------------------------- the reviewer

#: fixture -> the findings that must fire on it.
FLAWED = {
    "line-over-nominal.vl.json": {"line-over-nominal", "missing-title"},
    "pie-many-slices.vl.json": {"pie-too-many-slices"},
    "pie-not-whole.vl.json": {"pie-not-part-of-whole"},
    "stacked-segments.vl.json": {"stacked-bar-comparison"},
    "bar-zero-false.vl.json": {"zero-baseline-off"},
    "dual-axis.vl.json": {"dual-axis"},
    "unsorted-bars.vl.json": {"unsorted-bars"},
    "too-many-series.vl.json": {"too-many-series"},
    "scheme-on-ordered.vl.json": {"categorical-scheme-on-ordered"},
    "legend-lines.vl.json": {"legend-instead-of-labels"},
    "aggregation-ambiguous.vl.json": {"aggregation-ambiguous"},
    "temporal-nominal.vl.json": {"temporal-typed-nominal"},
    "year-numbers.vl.json": {"temporal-typed-nominal"},
    "log-unlabeled.vl.json": {"log-scale-unlabeled"},
    "url-data.vl.json": {"zero-baseline-off", "missing-title", "unsorted-bars", "missing-axis-title"},
    "altair-datasets.vl.json": {"missing-title", "unsorted-bars", "missing-axis-title"},
}
CLEAN = ["clean-bars.vl.json", "clean-lines.vl.json"]


def test_fixtures_are_valid_vega_lite():
    for name in list(FLAWED) + CLEAN:
        assert schema_errors(load(name)) == [], name


@pytest.mark.parametrize("name", sorted(FLAWED))
def test_flawed_spec_findings_fire(name):
    rep = review_spec(FIX / name)
    assert rep["schema"] == "vizier/spec-review/v1"
    ids = {f["id"] for f in rep["findings"]}
    assert FLAWED[name] <= ids, (name, ids)
    for f in rep["findings"]:
        assert f["severity"] in ("high", "medium", "low")
        for k in ("evidence", "why", "fix"):
            assert f[k], (name, f["id"], k)


@pytest.mark.parametrize("name", sorted(FLAWED))
def test_each_patch_applies_and_clears_its_finding(name):
    spec = load(name)
    rep = review_spec(FIX / name)
    for f in rep["findings"]:
        assert f["patch"], f"{name}: {f['id']} has no patch"
        fixed = apply_patch(spec, f["patch"])
        assert schema_errors(fixed) == [], (name, f["id"])
        again = review_spec(fixed, base_dir=FIX)
        still = [g for g in again["findings"] if g["id"] == f["id"]]
        assert not still, (name, f["id"], still)


@pytest.mark.parametrize("name", sorted(FLAWED))
def test_fixed_spec_is_valid_and_clean(name):
    rep = review_spec(FIX / name)
    assert "fixed_spec" in rep
    assert schema_errors(rep["fixed_spec"]) == []
    assert all(a["applied"] for a in rep["fixes_applied"]), rep["fixes_applied"]
    assert rep["remaining_after_fixes"] == []
    assert load(name) == json.loads((FIX / name).read_text()), "the input file is untouched"


@pytest.mark.parametrize("name", CLEAN)
def test_clean_specs_have_no_findings(name):
    rep = review_spec(FIX / name)
    assert rep["findings"] == [], rep["findings"]
    assert rep["summary"]["clean"] and "fixed_spec" not in rep


def test_form_findings_bring_vizier_alternatives():
    rep = review_spec(FIX / "line-over-nominal.vl.json", claim="Downtown rents are highest")
    forms = [a["form"] for a in rep["alternatives"]]
    assert forms and forms[0] == "bar-chart"
    assert rep["alternatives"][0]["show_args"] == ["--x", "district", "--y", "rent"]
    title = next(f for f in rep["findings"] if f["id"] == "missing-title")
    assert title["patch"][0]["value"] == {"text": "Downtown rents are highest"}
    pie = review_spec(FIX / "pie-many-slices.vl.json")
    assert pie["alternatives"] and all(a["form"] != "pie-chart" for a in pie["alternatives"])
    # a cosmetic-only finding brings no alternatives
    assert review_spec(FIX / "log-unlabeled.vl.json")["alternatives"] == []


def test_specific_patches_are_the_right_fix():
    p = {f["id"]: f["patch"] for f in review_spec(FIX / "bar-zero-false.vl.json")["findings"]}
    assert p["zero-baseline-off"] == [{"op": "replace", "path": "/encoding/x/scale/zero", "value": True}]
    p = {f["id"]: f["patch"] for f in review_spec(FIX / "temporal-nominal.vl.json")["findings"]}
    assert {"op": "replace", "path": "/encoding/x/type", "value": "temporal"} in p["temporal-typed-nominal"]
    p = {f["id"]: f["patch"] for f in review_spec(FIX / "stacked-segments.vl.json")["findings"]}
    assert {"op": "add", "path": "/encoding/x/stack", "value": None} in p["stacked-bar-comparison"]
    dual = review_spec(FIX / "dual-axis.vl.json")["fixed_spec"]
    assert "vconcat" in dual and "layer" not in dual and "resolve" not in dual
    assert [v["encoding"]["y"]["field"] for v in dual["vconcat"]] == ["ice_cream_sales", "drownings"]
    pie = review_spec(FIX / "pie-not-whole.vl.json")["fixed_spec"]
    marks = [v.mark for v in walk(pie)]
    assert "arc" not in marks and "bar" in marks
    many = review_spec(FIX / "too-many-series.vl.json")["fixed_spec"]
    assert many["facet"]["field"] == "county" and "color" not in many["spec"]["encoding"]


def test_claim_raises_stacked_severity_when_it_names_a_floating_segment():
    base = {f["id"]: f["severity"] for f in review_spec(FIX / "stacked-segments.vl.json")["findings"]}
    named = {f["id"]: f["severity"] for f in
             review_spec(FIX / "stacked-segments.vl.json", claim="Retail jobs lead in the West")["findings"]}
    whole = {f["id"]: f["severity"] for f in
             review_spec(FIX / "stacked-segments.vl.json", claim="The total split of jobs by region")["findings"]}
    assert (base["stacked-bar-comparison"], named["stacked-bar-comparison"], whole["stacked-bar-comparison"]) == \
        ("medium", "high", "low")


def test_data_override_and_remote_url():
    spec = load("url-data.vl.json")
    spec["data"] = {"url": "https://example.org/rows.csv"}
    rep = review_spec(spec)
    assert rep["input"]["rows"] is None
    assert any("remote" in n for n in rep["notes"])
    ids = {f["id"] for f in rep["findings"]}
    assert "zero-baseline-off" in ids and "unsorted-bars" not in ids  # data-dependent check stands down
    rep = review_spec(spec, data=FIX / "url-data.csv")
    assert rep["input"]["rows"] == 5 and "unsorted-bars" in {f["id"] for f in rep["findings"]}
    rows = [{"neighborhood": "A", "median_income": 1}, {"neighborhood": "B", "median_income": 2}]
    rep = review_spec(spec, rows=rows)
    assert rep["input"]["data"] == "rows" and rep["input"]["rows"] == 2


def test_highlight_palette_is_not_too_many_series():
    spec = load("too-many-series.vl.json")
    keys = sorted({r["county"] for r in spec["data"]["values"]})
    spec["encoding"]["color"]["scale"] = {"domain": keys, "range": ["#2a78d6", "#eda100"] + ["#a3a29c"] * (len(keys) - 2)}
    spec["encoding"]["color"]["legend"] = None
    assert "too-many-series" not in {f["id"] for f in review_spec(spec)["findings"]}


def test_review_does_not_mutate_input():
    spec = load("dual-axis.vl.json")
    before = copy.deepcopy(spec)
    review_spec(spec)
    assert spec == before


# ----------------------------------------------------------------------------- the emitter

def _bundle(path, **kw):
    r = show(path, top=10, **kw)
    return VL.from_show(r, path)


def test_rent_trends_vega_lite_is_valid_and_reviews_clean():
    b = _bundle(RENT)
    assert b["schema"] == "vizier/vega-lite/v1"
    forms = [s["form"] for s in b["specs"]]
    assert forms[:3] == ["line-chart", "small-multiples", "heatmap"]
    assert {u["form"] for u in b["not_mapped"]} >= {"table", "sentence"}
    for s in b["specs"]:
        spec = s["vega_lite"]
        assert schema_errors(spec) == [], s["form"]
        rep = review_spec(spec, claim="Rents rose fastest downtown")
        assert rep["summary"]["high"] == 0, (s["form"], rep["findings"])
        assert rep["findings"] == [], (s["form"], rep["findings"])
    line = b["specs"][0]["vega_lite"]
    chart = line["vconcat"][0]
    assert line["data"]["values"][0] == {"year": "2019", "median_rent": 1850, "district": "Downtown"}
    assert chart["encoding"]["x"]["timeUnit"] == "utcyear"
    assert chart["encoding"]["color"]["legend"] is None, "direct labels, not a legend"
    assert any(lyr["mark"]["type"] == "text" for lyr in chart["layer"]), "an end-of-line label layer"
    assert chart["encoding"]["y"]["scale"] == {"zero": False}, "the same baseline rule as the SVG"
    caption = line["vconcat"][1]["data"]["values"]
    assert caption[0]["text"] == "Source: rent-trends.csv"
    assert any("not zero" in c["text"] for c in caption), "the axis-not-zero note travels"
    assert line["config"]["axis"]["gridColor"] == "#e6e5e0"


def _write(tmp_path: Path, name: str, header: list[str], rows: list[list]) -> Path:
    p = tmp_path / name
    p.write_text(",".join(header) + "\n" + "\n".join(",".join(map(str, r)) for r in rows) + "\n")
    return p


def test_every_mapped_form_emits_valid_vega_lite(tmp_path):
    import random
    rnd = random.Random(3)
    cases = [
        (_write(tmp_path, "cats.csv", ["state", "spend", "budget"], [[f"S{i}", 100 + i * 7, 90 + i * 9] for i in range(12)]), {}),
        (_write(tmp_path, "two.csv", ["region", "sector", "jobs"],
                [[r, s, rnd.randint(10, 99)] for r in "ABCDE" for s in ["farm", "mill", "shop"]]), {"claim": "share of jobs by sector"}),
        (_write(tmp_path, "many.csv", ["town", "pop", "area"], [[f"T{i:02d}", rnd.randint(100, 9000), rnd.randint(5, 90)] for i in range(40)]), {}),
        (_write(tmp_path, "groups.csv", ["school", "district", "score", "spend"],
                [[f"sc{i}", rnd.choice("XYZ"), rnd.randint(40, 99), rnd.randint(5, 20)] for i in range(60)]), {}),
        (_write(tmp_path, "meas.csv", ["a", "b", "c", "d"], [[rnd.random(), rnd.random() * 5, rnd.random() * 3, rnd.random()] for _ in range(50)]), {}),
        (_write(tmp_path, "slope.csv", ["year", "team", "wins"], [[y, t, rnd.randint(10, 60)] for y in (2010, 2020) for t in "PQRS"]), {}),
        (_write(tmp_path, "one.csv", ["x_pct", "y_pct", "z_pct"], [[12, 30, 45]]), {}),
        (_write(tmp_path, "months.csv", ["month", "kind", "tons"],
                [[f"2024-{m:02d}", k, rnd.randint(5, 50)] for m in range(1, 13) for k in ["paper", "glass", "metal"]]),
         {"claim": "share of recycling by kind"}),
        (_write(tmp_path, "manyser.csv", ["year", "county", "rate"],
                [[y, f"C{c}", rnd.randint(5, 50)] for y in range(2010, 2020) for c in range(9)]), {}),
    ]
    seen = set()
    for path, kw in cases:
        b = _bundle(path, **kw)
        for s in b["specs"]:
            seen.add((s["form"], s.get("variant")))
            assert schema_errors(s["vega_lite"]) == [], (path.name, s["form"], s.get("variant"))
            rep = review_spec(s["vega_lite"], claim=kw.get("claim"))
            assert rep["summary"]["high"] == 0, (path.name, s["form"], rep["findings"])
    forms = {f for f, _ in seen}
    assert forms >= {"bar-chart", "stacked-bar", "line-chart", "scatterplot", "strip-plot", "histogram",
                     "slope-chart", "small-multiples", "heatmap", "stacked-area"}, forms
    assert {("bar-chart", "grouped"), ("bar-chart", "median"), ("bar-chart", "measures"),
            ("small-multiples", "scatter"), ("line-chart", "highlight")} <= seen


def test_dot_plot_and_missing_values_never_zero():
    rows = [{"district": d, "y2020": a, "y2024": b} for d, a, b in
            [("North", 10, 14), ("South", 12, None), ("East", 9, 11), ("West", 15, 18), ("Mid", 8, 13)]]
    t = table_from_records(rows, name="pairs")
    r = show(t, top=4, overrides={"x": "district", "y": "y2020,y2024"})
    b = VL.from_show(r, t)
    dots = [s for s in b["specs"] if s["form"] == "dot-plot"]
    assert dots, [s["form"] for s in b["specs"]]
    for s in b["specs"]:
        assert schema_errors(s["vega_lite"]) == []
        vals = s["vega_lite"]["data"]["values"]
        south = [v for v in vals if v.get("district") == "South"]
        assert all(v.get("y2024") is None for v in south if "y2024" in v), "missing stays null, not 0"


# ----------------------------------------------------------------------------- CLI and MCP

def test_cli_show_format_vega_lite(tmp_path):
    out = tmp_path / "out"
    res = CliRunner().invoke(main, ["show", str(RENT), "--format", "vega-lite", "--out", str(out)])
    assert res.exit_code == 0, res.output
    bundle = json.loads(res.output)
    assert bundle["chosen"] == 1 and bundle["specs"][0]["form"] == "line-chart"
    files = sorted(p.name for p in out.glob("*.vl.json"))
    assert files == ["01-line-chart.vl.json", "02-small-multiples-line.vl.json", "03-heatmap.vl.json"]
    # without --out nothing is written
    res = CliRunner().invoke(main, ["show", str(RENT), "--format", "vega-lite", "--top", "1"])
    assert res.exit_code == 0 and json.loads(res.output)["specs"][0]["form"] == "line-chart"


def test_cli_review_spec(tmp_path):
    fixed = tmp_path / "fixed.vl.json"
    res = CliRunner().invoke(main, ["review-spec", str(FIX / "line-over-nominal.vl.json"),
                                    "--claim", "Downtown rents are highest", "--write-fixed", str(fixed)])
    assert res.exit_code == 0, res.output
    assert "HIGH   line-over-nominal" in res.output
    assert "vizier would draw instead:" in res.output and "--x district --y rent" in res.output
    assert "0 finding(s) remain" in res.output
    assert schema_errors(json.loads(fixed.read_text())) == []
    res = CliRunner().invoke(main, ["review-spec", str(FIX / "clean-bars.vl.json"), "--json"])
    rep = json.loads(res.output)
    assert rep["findings"] == [] and rep["summary"]["clean"]
    res = CliRunner().invoke(main, ["review-spec", str(FIX / "url-data.vl.json"), "--data", str(FIX / "url-data.csv")])
    assert res.exit_code == 0 and "5 rows" in res.output


def test_mcp_review_chart_spec_tool():
    from vizier.mcp_server import review_chart_spec, show as mcp_show
    rep = review_chart_spec(spec=load("bar-zero-false.vl.json"))
    assert rep["findings"][0]["id"] == "zero-baseline-off" and "fixed_spec" in rep
    rep = review_chart_spec(spec=json.dumps(load("pie-many-slices.vl.json")), include_fixed_spec=False)
    assert "fixed_spec" not in rep and rep["findings"][0]["id"] == "pie-too-many-slices"
    assert review_chart_spec(spec=str(FIX / "clean-lines.vl.json"))["findings"] == []
    assert "error" in review_chart_spec(spec="[1, 2]")
    r = mcp_show(path=str(RENT), top=2, include_vega_lite=True)
    drawn = [o for o in r["options"] if o.get("vega_lite")]
    assert [o["form"] for o in drawn] == ["line-chart", "small-multiples"]
