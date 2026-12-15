"""The honesty/clarity critic: each check fires on its flaw and stays quiet on
clean controls and on vizier's own `show` output."""

from __future__ import annotations

import importlib.util
import json
from collections import Counter
from pathlib import Path

import pytest
from click.testing import CliRunner

from vizier.analyze import honesty as H, report as Rp
from vizier.analyze.findings import computed_color_findings

ROOT = Path(__file__).resolve().parent.parent
FIX = ROOT / "tests" / "fixtures" / "critique"
EXPECTED: dict[str, list[str]] = json.loads((FIX / "expected.json").read_text())


def _fired(svg: str) -> set[str]:
    return {f["id"] for f in H.critique_svg(svg)["findings"] if f["severity"] != "info"}


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_fixture_fires_exactly_its_flaws(name):
    """Every flawed fixture fires its check(s) and nothing else; controls fire nothing."""
    got = _fired((FIX / name).read_text())
    assert got == set(EXPECTED[name]), f"{name}: expected {sorted(EXPECTED[name])}, got {sorted(got)}"


def test_precision_and_recall_on_fixtures():
    tp, fp, fn = Counter(), Counter(), Counter()
    for name, want in EXPECTED.items():
        got = _fired((FIX / name).read_text())
        for i in got & set(want):
            tp[i] += 1
        for i in got - set(want):
            fp[i] += 1
        for i in set(want) - got:
            fn[i] += 1
    ids = set(tp) | set(fp) | set(fn)
    worst_precision = min(tp[i] / (tp[i] + fp[i]) if tp[i] + fp[i] else 1.0 for i in ids)
    worst_recall = min(tp[i] / (tp[i] + fn[i]) if tp[i] + fn[i] else 1.0 for i in ids)
    assert worst_precision == 1.0 and worst_recall == 1.0, (dict(fp), dict(fn))
    controls = [n for n, w in EXPECTED.items() if not w]
    assert len(controls) >= 10


def test_fixtures_match_their_generator():
    """The committed SVGs are what make_fixtures.py writes, so the flaws are reviewable as code."""
    spec = importlib.util.spec_from_file_location("make_fixtures", FIX / "make_fixtures.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.EXPECTED == EXPECTED
    for name, svg in mod.FIXTURES.items():
        assert (FIX / name).read_text() == svg + "\n", f"{name} is stale: rerun make_fixtures.py"


def test_every_finding_is_complete_and_actionable():
    for name in EXPECTED:
        for f in H.critique_svg((FIX / name).read_text())["findings"]:
            for k in ("id", "check", "severity", "category", "title", "evidence", "why", "fix", "confidence", "detail"):
                assert f.get(k) not in (None, ""), (name, f["id"], k)
            assert f["severity"] in H.SEVERITY_ORDER
            assert f["category"] in H.CATEGORY_ORDER
            assert len(f["fix"]) > 40, (name, f["id"], "fix too vague to apply")


def test_findings_are_ranked_by_severity():
    rep = H.critique_svg((FIX / "no-title-units-source.svg").read_text())
    ranks = [H.SEVERITY_ORDER[f["severity"]] for f in rep["findings"]]
    assert ranks == sorted(ranks)


def test_line_chart_nonzero_baseline_is_info_not_a_flaw():
    rep = H.critique_svg((FIX / "clean-line.svg").read_text())
    sev = {f["id"]: f["severity"] for f in rep["findings"]}
    assert sev.get("line-baseline-nonzero") == "info"


def test_skips_are_reported_not_silent():
    rep = H.critique_svg((FIX / "text-as-outlines.svg").read_text())
    why = {s["check"]: s["why"] for s in rep["checks_skipped"]}
    assert "outlines" in why["titles-units-source"]


def test_unparseable_input_degrades_gracefully():
    rep = H.critique_svg("<svg><rect x='1' </svg")
    assert rep["chart"]["type"] == "unknown" and rep["findings"] == []
    html = "<!doctype html><html><body><p>&nbsp;x</p>" + (FIX / "truncated-bar.svg").read_text() + "</body></html>"
    assert "truncated-baseline" in _fired(html)


# ---------------------------------------------------------------- vizier's own output

SHOW_VARIANTS = [
    ("default", {}, {}),
    ("zero", {}, {"zero": True}),
    ("claim", {}, {"claim": "Rents rose fastest downtown"}),
    ("bar", {"x": "district", "y": "median_rent"}, {}),
    ("units", {"x": "year", "y": "units_built", "series": "district"}, {}),
]


@pytest.mark.parametrize("label,overrides,kw", SHOW_VARIANTS, ids=[v[0] for v in SHOW_VARIANTS])
def test_show_output_has_no_high_severity_findings(tmp_path, label, overrides, kw):
    from vizier.show import show
    res = show(ROOT / "examples" / "rent-trends.csv", overrides=overrides, out_dir=tmp_path, top=5, **kw)
    svgs = sorted(tmp_path.glob("*.svg"))
    assert svgs, "show drew nothing"
    for p in svgs:
        high = [f for f in H.critique_svg(p.read_text())["findings"] if f["severity"] == "high"]
        assert not high, f"{label}/{p.name}: {[(f['id'], f['evidence']) for f in high]}"
    for o in res["options"]:
        if o.get("checks"):
            assert "findings" in o["checks"]
            assert not [f for f in o["checks"]["findings"] if f["severity"] == "high"]


def _panels_svg(titles: bool, form: str = ' data-form="small-multiples"') -> str:
    parts = []
    for i, (name, color) in enumerate((("Downtown", "#2a78d6"), ("Midtown", "#b0afa9"), ("Westside", "#b0afa9"))):
        x0 = 40 + i * 200
        if titles:
            parts.append(f'<text x="{x0}" y="40" font-size="12" font-weight="600" fill="#1a1a19">{name}</text>')
        parts.append(f'<path d="M{x0},{140 - 20 * i} L{x0 + 60},{120 - 20 * i} L{x0 + 120},{100 - 20 * i}" '
                     f'fill="none" stroke="{color}" stroke-width="2"/>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 680 220" width="680" height="220"{form}>'
            '<text x="16" y="20" font-size="18">Rents by district</text>' + "".join(parts) +
            '<text x="16" y="210" font-size="11">Source: city</text></svg>')


def test_panel_titles_label_the_series_in_small_multiples():
    """In small multiples each panel is titled by its series; color there marks emphasis, not identity."""
    assert "unlabeled-series" not in _fired(_panels_svg(titles=True))
    assert "unlabeled-series" in _fired(_panels_svg(titles=False))
    # an undeclared figure still needs a legend or direct labels
    assert "unlabeled-series" in _fired(_panels_svg(titles=True, form=""))


def test_tick_labels_print_exact_values():
    """A 2.5 step must print 7.5 and 12.5, not 8 and 12 (caught by rounded-tick-labels)."""
    from vizier.show import svg as S
    f = S.tick_formatter([7.5, 10, 12.5, 15], "%")
    assert [f(t) for t in (7.5, 12.5)] == ["7.5%", "12.5%"]
    assert S.tick_formatter([0, 10, 20], None)(10) == "10"


# ---------------------------------------------------------------- report surfaces

def test_report_keeps_color_keys_and_leads_with_findings():
    rep = Rp.analyze_markup((FIX / "truncated-bar.svg").read_text())
    for k in ("palette", "achromatic", "counts", "note", "validation", "report", "structure"):
        assert k in rep, k
    for k in ("chart", "findings", "severity_counts", "checks_run", "checks_skipped", "color"):
        assert k in rep, k
    assert rep["sections"] == ["findings", "color"]
    assert list(rep).index("findings") < list(rep).index("palette")
    assert rep["findings"][0]["id"] == "truncated-baseline"


def test_cli_analyze_text_and_json():
    from vizier.cli import main
    r = CliRunner().invoke(main, ["analyze", str(FIX / "dual-axes.svg")])
    assert r.exit_code == 0, r.output
    assert r.output.index("HONESTY & CLARITY") < r.output.index("COLOR")
    assert "dual-axes" in r.output
    r = CliRunner().invoke(main, ["analyze", str(FIX / "dual-axes.svg"), "--json"])
    data = json.loads(r.output)
    assert data["findings"][0]["id"] == "dual-axes"
    r = CliRunner().invoke(main, ["analyze", str(FIX / "clean-line.svg"), "--no-info"])
    assert "line-baseline-nonzero" not in r.output


def test_mcp_analyze_artifact_returns_findings():
    from vizier import mcp_server as M
    fn = getattr(M.analyze_artifact, "fn", M.analyze_artifact)
    out = fn(markup=(FIX / "pie-3d.svg").read_text())
    assert out["findings"][0]["id"] == "three-d-effect"
    assert "structure" in out and "palette" in out


def test_critique_prompt_block_puts_honesty_before_color():
    block = computed_color_findings(markup=(FIX / "truncated-bar.svg").read_text())
    assert block and block.index("honesty & clarity") < block.index("color findings")
    assert "truncated-baseline" in block
