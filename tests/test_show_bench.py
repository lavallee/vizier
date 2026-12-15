"""Smoke test for evals/show-bench: the scorer runs end to end on three cases,
tolerates spec fields that don't exist yet, and credits them once they do."""

from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path

import pytest

BENCH = Path(__file__).resolve().parents[1] / "evals" / "show-bench"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"show_bench_{name}", BENCH / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def bench():
    return _load("run")


def test_cases_match_their_generator():
    build = _load("build_cases")
    assert build.build(check_only=True) == 0


def _vizier_cmd() -> str | None:
    local = Path(sys.executable).parent / "vizier"
    return str(local) if local.exists() else shutil.which("vizier")


@pytest.mark.skipif(_vizier_cmd() is None, reason="no vizier CLI in this environment")
def test_three_cases_end_to_end(bench, tmp_path):
    ids = ["co2-trend", "uninsured-single-number", "hospital-readmissions-explore"]
    rep = bench.run(["--cases", ",".join(ids), "--vizier", _vizier_cmd(), "--no-write", "--quiet",
                     "--work", str(tmp_path)])
    assert sorted(c["id"] for c in rep["cases"]) == sorted(ids)
    for c in rep["cases"]:
        assert c["scores"]["no_crash"] == 1.0, c["detail"]
        assert c["scores"]["svg_wellformed"] == 1.0, c["detail"]
        assert 0.0 <= c["case_score"] <= 1.0
    dims = rep["summary"]["dimensions"]
    assert set(dims) == set(bench.DIM_IDS)
    assert dims["explore_ok"]["n"] == 1
    md = bench.render_md(rep, None)
    assert "## By dimension" in md and "co2-trend" in md


def test_missing_fields_score_zero_not_crash(bench):
    top = {"form": "line-chart", "words": {}, "notes": []}
    assert bench.detect_verdict({}, top) == (None, "")
    assert bench.detect_emphasis({}, top, None, ["Texas"]) == (False, "")
    assert bench.detect_transform(top, None)[0] == set()


def test_future_fields_are_credited(bench):
    """The shapes other branches may add are picked up without scorer changes."""
    top = {"form": "line-chart", "variant": "highlight",
           "roles": {"x": "month", "y": "jobs", "series": "state"},
           "emphasis": {"entities": ["Texas"]},
           "transform": {"kind": "index", "base": "2019-01"},
           "words": {"y_label": "Jobs (index, Jan 2019 = 100)", "title": "Texas added jobs fastest"},
           "colors": {"Texas": "#2a78d6", "Ohio": "#b9b8b2", "Utah": "#b9b8b2"}}
    spec = {"claim_check": {"verdict": "supported", "evidence": "Texas +10.5%"}, "chosen": top}
    assert bench.detect_verdict(spec, top)[0] == "true"
    assert bench.detect_verdict({"verification": {"status": "contradicted"}}, {})[0] == "false"
    assert bench.detect_emphasis(spec, top, None, ["Texas"])[0]
    assert bench.detect_emphasis({}, {**top, "emphasis": None}, None, ["Texas"])[1].startswith("colors")
    assert bench.detect_transform(top, None)[0] == {"index"}
    assert bench.score_units(top, None, ["index", "%"], ["jobs"])[0] == 1.0
    assert bench.score_humanized(top, None, ["nonfarm_jobs"])[0] == 1.0
    raw = {**top, "words": {"y_label": "nonfarm_jobs"}}
    assert bench.score_humanized(raw, None, ["nonfarm_jobs"])[0] == 0.0
    # a unit buried in a raw column name is not a unit on the axis
    assert bench.score_units({"form": "line-chart", "words": {"y_label": "co2_ppm"}}, None, ["ppm"], ["co2_ppm"])[0] == 0.0


def test_form_matching_and_notes(bench):
    assert bench.form_ok({"form": "bar-chart", "variant": "top"}, ["bar-chart"])
    assert bench.form_ok({"form": "bar-chart", "variant": "top"}, ["bar-chart:top"])
    assert not bench.form_ok({"form": "bar-chart"}, ["bar-chart:grouped"])
    frac, missing = bench.score_notes(["suppressed-values: 3 cells"], [["suppressed"], ["not cause"]])
    assert frac == 0.5 and missing == ["not cause"]
