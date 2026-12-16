"""The browser playground runs the real vizier package under Pyodide.

These tests run the playground's Python bridge (docs/playground/py/) under
CPython against every sample the page offers, and check that the show /
explore / analyze path imports nothing the browser doesn't have: Pyodide
installs vizier's wheel without its dependencies, adding only PyYAML and the
vendored python-frontmatter wheel (scripts/build_playground.sh).
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PG = REPO / "docs" / "playground"
SAMPLES = PG / "samples"

sys.path.insert(0, str(PG / "py"))
import playground_bridge as B  # noqa: E402


def _catalog() -> dict:
    return json.loads((SAMPLES / "samples.json").read_text(encoding="utf-8"))


def test_sample_catalog_points_at_files():
    cat = _catalog()
    assert len(cat["tables"]) >= 6 and len(cat["charts"]) >= 4
    for t in cat["tables"]:
        assert (SAMPLES / t["file"]).is_file(), t["file"]
        assert t["claim"]
    for c in cat["charts"]:
        assert (SAMPLES / c["file"]).is_file(), c["file"]
    assert "illustrative" in cat["note"].lower()


EXPECTED = {
    "rents": ("supported", "Downtown"),
    "home-prices": ("not-supported", "Boise"),
    "er-waits": ("not-supported", "University of Northern Valley"),
    "pay-gap": ("supported", "Legal"),
    "climate-survey": ("supported", "59.0%"),
    "overdose": ("supported", "Franklin"),
}


@pytest.mark.parametrize("sample_id", list(EXPECTED))
def test_show_runs_each_sample_through_the_bridge(sample_id):
    t = next(t for t in _catalog()["tables"] if t["id"] == sample_id)
    r = json.loads(B.run_show((SAMPLES / t["file"]).read_text(encoding="utf-8"), t["file"], t["claim"]))
    assert "error" not in r, r
    status, word = EXPECTED[sample_id]
    assert r["verification"]["status"] == status
    assert word in r["verification"]["summary"]
    drawn = [o for o in r["options"] if o.get("svg")]
    assert drawn and all(o["svg"].startswith("<svg") for o in drawn)
    assert r["cli"].startswith("vizier show ") and "--for" in r["cli"]


def test_suppressed_sample_carries_the_suppressed_note():
    t = next(t for t in _catalog()["tables"] if t["id"] == "overdose")
    r = json.loads(B.run_show((SAMPLES / t["file"]).read_text(encoding="utf-8"), t["file"], t["claim"]))
    checks = {n["check"] for o in r["options"] for n in (o.get("notes") or [])}
    assert "suppressed-values" in checks


def test_every_suggested_claim_runs():
    for t in _catalog()["tables"]:
        csv = (SAMPLES / t["file"]).read_text(encoding="utf-8")
        for claim in t["also"]:
            r = json.loads(B.run_show(csv, t["file"], claim))
            assert "error" not in r and r["verification"], (t["id"], claim)


def test_explore_inlines_the_contact_sheet():
    r = json.loads(B.run_explore((SAMPLES / "rent-trends.csv").read_text(encoding="utf-8"), "rent-trends.csv"))
    assert "error" not in r
    assert len(r["views"]) >= 10
    assert sum(1 for v in r["views"] if v.get("svg", "").startswith("<svg")) >= 10
    assert r["comparisons_examined"]["pairs"] >= 1


def test_critique_samples_lead_with_the_honesty_finding():
    want = {"truncated-bar": "truncated-baseline", "dual-axes": "dual-axes", "spaghetti": "too-many-series",
            "vl-bar-zero": "zero-baseline-off", "vl-dual-axis": "dual-axis", "vl-legend": "legend-instead-of-labels"}
    for c in _catalog()["charts"]:
        text = (SAMPLES / c["file"]).read_text(encoding="utf-8")
        r = json.loads(B.run_review_spec(text) if c["kind"] == "vega-lite" else B.run_analyze(text))
        assert "error" not in r, (c["id"], r)
        ids = [f["id"] for f in r["findings"]]
        if c["id"] in want:
            assert ids and ids[0] == want[c["id"]], (c["id"], ids)
        else:
            assert not ids, (c["id"], ids)


def test_bad_input_is_reported_not_raised():
    assert "error" in json.loads(B.run_show("", "empty.csv", None))
    assert "error" in json.loads(B.run_review_spec("{not json"))


def test_bridge_respects_tmpdir_and_cleans_up(tmp_path, monkeypatch):
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", None)
    legacy = Path("/tmp/vizier-playground")
    legacy_existed = legacy.exists()

    seen: list[Path] = []
    orig_table_file = B._table_file

    def _spy_table_file(d: Path, csv_text: str, name: str) -> Path:
        seen.append(d)
        return orig_table_file(d, csv_text, name)

    monkeypatch.setattr(B, "_table_file", _spy_table_file)

    csv_text = (SAMPLES / "rent-trends.csv").read_text(encoding="utf-8")
    r_show = json.loads(B.run_show(csv_text, "rent-trends.csv", "Rents rose fastest downtown"))
    assert "error" not in r_show, r_show

    r_explore = json.loads(B.run_explore(csv_text, "rent-trends.csv"))
    assert "error" not in r_explore, r_explore

    # Error paths must also clean up their temp dirs
    assert "error" in json.loads(B.run_show("", "empty.csv", None))
    assert "error" in json.loads(B.run_explore("", "empty.csv"))

    assert len(seen) == 4
    assert len(set(seen)) == 4
    for d in seen:
        assert d.parent == tmp_path
        assert d.name.startswith("vizier-playground-")
        assert not d.exists()
        assert not d.is_relative_to(legacy)

    assert list(tmp_path.glob("vizier-playground-*")) == []
    if not legacy_existed:
        assert not legacy.exists()


def test_bridge_concurrent_calls_do_not_collide(tmp_path, monkeypatch):
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", None)

    seen: list[Path] = []
    orig_table_file = B._table_file

    def _spy_table_file(d: Path, csv_text: str, name: str) -> Path:
        seen.append(d)
        return orig_table_file(d, csv_text, name)

    monkeypatch.setattr(B, "_table_file", _spy_table_file)

    csv_text = (SAMPLES / "rent-trends.csv").read_text(encoding="utf-8")
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [
            pool.submit(B.run_show, csv_text, "rent-trends.csv", "Rents rose fastest downtown"),
            pool.submit(B.run_show, csv_text, "rent-trends.csv", "Rents rose fastest downtown"),
            pool.submit(B.run_explore, csv_text, "rent-trends.csv"),
            pool.submit(B.run_explore, csv_text, "rent-trends.csv"),
        ]
        results = [json.loads(f.result()) for f in futs]

    assert all("error" not in r for r in results), results
    assert len(seen) == 4 and len(set(seen)) == 4
    assert all(d.parent == tmp_path and not d.exists() for d in seen)
    assert list(tmp_path.glob("vizier-playground-*")) == []


_ISOLATION = r"""
import importlib.abc, sys
BLOCKED = {"mcp", "httpx", "numpy", "pydantic", "pydantic_core", "click", "dotenv", "sqlite3",
           "fastembed", "somm", "somm_core", "anyio", "starlette", "uvicorn"}
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name.split(".")[0] in BLOCKED:
            raise ImportError(f"{name} is not available in the browser playground")
sys.meta_path.insert(0, Block())
sys.path.insert(0, sys.argv[1])
import json, playground_bridge as B
csv = open(sys.argv[2], encoding="utf-8").read()
r = json.loads(B.run_show(csv, "rent-trends.csv", "Rents rose fastest downtown"))
assert r["verification"]["status"] == "supported", r
assert json.loads(B.run_explore(csv, "rent-trends.csv"))["views"]
svg = next(o["svg"] for o in r["options"] if o.get("svg"))
assert "findings" in json.loads(B.run_analyze(svg))
assert "findings" in json.loads(B.run_review_spec(open(sys.argv[3], encoding="utf-8").read()))
print("ok")
"""


def test_browser_path_imports_only_what_pyodide_provides():
    """mcp, httpx, numpy, pydantic, click, sqlite3 … must stay lazy on this path."""
    out = subprocess.run(
        [sys.executable, "-c", _ISOLATION, str(PG / "py"), str(SAMPLES / "rent-trends.csv"),
         str(SAMPLES / "critique" / "bar-zero-false.vl.json")],
        capture_output=True, text=True, cwd=REPO, env={"PYTHONPATH": str(REPO / "src"), "PATH": ""},
    )
    assert out.returncode == 0 and out.stdout.strip().endswith("ok"), out.stderr[-2000:]


def test_vendored_wheel_matches_the_manifest():
    m = json.loads((PG / "py" / "manifest.json").read_text(encoding="utf-8"))
    for w in m["wheels"]:
        assert (PG / "py" / w).is_file(), f"{w} missing: run scripts/build_playground.sh"
    wheel = PG / "py" / m["wheels"][0]
    with zipfile.ZipFile(wheel) as z:
        names = z.namelist()
    assert "vizier/show/__init__.py" in names and "vizier/corpus/chart-forms/bar-chart.md" in names
    assert not any(n.endswith(".db") for n in names), "the corpus index must not ride in the wheel"
    assert m["bridge"] == "playground_bridge.py"
    assert m["pyodide_index"].startswith("https://cdn.jsdelivr.net/pyodide/v" + m["pyodide_version"])
