"""The browser playground's bridge to the real vizier package.

The playground (docs/playground.html) runs vizier itself in the browser with
Pyodide; this module is the only glue. It calls the same functions the CLI
calls — `vizier.show.show`, `vizier.show.explore.explore`,
`vizier.analyze.report.analyze_markup`, `vizier.analyze.spec_review.review_spec`
— writes the pasted table to the in-memory file system the way the CLI reads
a file, and returns their results as JSON with the drawn SVGs inlined. No
logic is re-implemented here; tests/test_playground.py runs it under CPython.
"""

from __future__ import annotations

import csv
import io
import json
import re
import shlex
import tempfile
import time
from pathlib import Path
from typing import Any


def _table_file(d: Path, csv_text: str, name: str) -> Path:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(name or "table.csv").stem).strip("-.") or "table"
    p = d / "in" / f"{stem}.csv"
    p.parent.mkdir(parents=True)
    p.write_text(csv_text.strip("﻿\n\r ") + "\n", encoding="utf-8")
    return p


def _dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


def _error(e: Exception) -> str:
    return _dumps({"error": str(e) or e.__class__.__name__, "kind": e.__class__.__name__})


def _cli(cmd: str, table: str, args: list[tuple[str, str | None]]) -> str:
    parts = ["vizier", cmd, table]
    for flag, val in args:
        if val:
            parts += [flag, val]
    return " ".join(shlex.quote(p) for p in parts)


def _sentence_text(r: dict[str, Any]) -> str | None:
    """The sentence `show` wrote, when the sentence is among the options it drew."""
    return next((o["text"] for o in r["options"] if o["form"] == "sentence" and o.get("text")), None)


def run_show(csv_text: str, name: str = "table.csv", claim: str | None = None,
             overrides_json: str | None = None, top: int = 3) -> str:
    """`vizier show TABLE --for CLAIM`: verdict, ranked options, drawn SVGs, notes."""
    from vizier.show import show

    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="vizier-playground-") as tmpdir:
        d = Path(tmpdir)
        try:
            src = _table_file(d, csv_text, name)
            overrides = {k: v for k, v in json.loads(overrides_json or "{}").items() if v}
            claim = (claim or "").strip() or None
            r = show(str(src), claim=claim, overrides=overrides, out_dir=d / "out", top=int(top))
        except Exception as e:  # ValueError for unreadable tables; anything else is a bug to show, not hide
            return _error(e)
        out = d / "out"
        for o in r["options"]:
            svg = (o.get("files") or {}).get("svg")
            if svg and (out / svg).exists():
                o["svg"] = (out / svg).read_text(encoding="utf-8")
        r["sentence"] = _sentence_text(r)
        r["cli"] = _cli("show", src.name, [("--for", claim)] + [(f"--{k}", str(v)) for k, v in overrides.items()])
        r["elapsed_ms"] = round((time.perf_counter() - t0) * 1000)
        return _dumps(r)


def run_explore(csv_text: str, name: str = "table.csv", max_views: int = 24) -> str:
    """`vizier explore TABLE`: the contact sheet, with each view's SVG inlined."""
    from vizier.show.explore import explore

    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="vizier-playground-") as tmpdir:
        d = Path(tmpdir)
        try:
            src = _table_file(d, csv_text, name)
            r = explore(str(src), out_dir=d / "out", max_views=int(max_views))
        except Exception as e:
            return _error(e)
        out = d / "out"
        for v in r["views"]:
            f = v.get("file")
            if not f or not (out / f).exists():
                continue
            if f.endswith(".svg"):
                v["svg"] = (out / f).read_text(encoding="utf-8")
            elif f.endswith(".csv"):
                v["rows"] = list(csv.DictReader(io.StringIO((out / f).read_text(encoding="utf-8"))))
        r["cli"] = _cli("explore", src.name, [])
        r["elapsed_ms"] = round((time.perf_counter() - t0) * 1000)
        return _dumps(r)


def run_analyze(markup: str) -> str:
    """`vizier analyze chart.svg`: honesty and clarity findings first, then color."""
    from vizier.analyze.report import analyze_markup

    t0 = time.perf_counter()
    try:
        r = analyze_markup(markup)
    except Exception as e:
        return _error(e)
    r["cli"] = "vizier analyze chart.svg"
    r["elapsed_ms"] = round((time.perf_counter() - t0) * 1000)
    return _dumps(r)


def run_review_spec(spec_text: str, claim: str | None = None) -> str:
    """`vizier review-spec chart.vl.json`: spec-level findings, each with a JSON Patch."""
    from vizier.analyze.spec_review import review_spec

    t0 = time.perf_counter()
    try:
        spec = json.loads(spec_text)
        claim = (claim or "").strip() or None
        r = review_spec(spec, claim=claim)
    except Exception as e:
        return _error(e)
    r["cli"] = _cli("review-spec", "chart.vl.json", [("--claim", claim)])
    r["elapsed_ms"] = round((time.perf_counter() - t0) * 1000)
    return _dumps(r)


def version() -> str:
    import vizier

    return vizier.__version__
