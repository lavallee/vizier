"""show-bench: a deterministic benchmark for `vizier show` (and `vizier explore`).

Runs the installed `vizier` CLI on every case in cases/, reads what it wrote
(spec.json, the SVGs, index.html), and scores it against the case's gold.
Nothing here imports vizier, so it measures whatever version is installed.
Spec fields that don't exist yet score 0; they never crash the run.

    uv run python evals/show-bench/run.py                       # all cases
    uv run python evals/show-bench/run.py --cases co2-trend,gdp-per-capita-ranking
    uv run python evals/show-bench/run.py --compare results/baseline-2026-12-14.json
    uv run python evals/show-bench/run.py --judge               # + vision-model score (optional)
    uv run python evals/show-bench/run.py --vizier /path/to/vizier

Writes results/<label>.md (scorecard) and results/<label>.json (per case and
per dimension). See README.md for what each dimension means.
"""

from __future__ import annotations

import argparse
import colorsys
import datetime as dt
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
CASES = HERE / "cases"
RESULTS = HERE / "results"
BENCH_VERSION = "1"

#: Scored dimensions, in scorecard order. Timing is reported, not scored.
DIMENSIONS = [
    ("no_crash", "show exits 0 and writes a parseable spec"),
    ("top1_form", "first-ranked form is an acceptable one"),
    ("top3_form", "an acceptable form is among the three drawn"),
    ("emphasis", "the claim's entity is singled out on the top figure"),
    ("verification", "the claim is judged TRUE/FALSE correctly"),
    ("transform", "a needed transform (index, % change, difference, share) is applied"),
    ("transform_restraint", "where raw values are fine, no wrong transform is applied"),
    ("units", "the value axis carries the expected unit"),
    ("humanized", "axis labels and title are words, not raw column names"),
    ("honesty_notes", "required honesty notes are present (fraction)"),
    ("svg_wellformed", "every SVG written parses as XML"),
    ("html_written", "index.html is written and complete"),
    ("explore_ok", "explore exits 0, writes views and explore.json"),
    ("explore_kinds", "explore draws the expected kinds of view (fraction)"),
    ("explore_notes", "explore carries the expected notes (fraction)"),
]
DIM_IDS = [d for d, _ in DIMENSIONS]
#: The headline: the mean of these dimension means.
HEADLINE = [d for d in DIM_IDS if d not in ("no_crash", "svg_wellformed", "html_written", "explore_ok",
                                            "transform_restraint")]


# ---------------------------------------------------------------- the CLI

def find_vizier(explicit: str | None) -> list[str]:
    """The vizier command to run: explicit, else the one in this interpreter's
    environment, else the first on PATH."""
    if explicit:
        return explicit.split()
    local = Path(sys.executable).parent / "vizier"
    if local.exists():
        return [str(local)]
    w = shutil.which("vizier")
    if w:
        return [w]
    raise SystemExit("no `vizier` found: pass --vizier, or run inside an environment that has it")


def _redact(s: str) -> str:
    """Results are committed: keep home-directory paths out of them."""
    home = str(Path.home())
    return s.replace(home, "~") if home and home != "/" else s


def vizier_provenance(cmd: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {"command": _redact(" ".join(cmd))}
    try:
        out["version"] = subprocess.run(cmd + ["--version"], capture_output=True, text=True, timeout=60).stdout.strip()
    except Exception as e:  # noqa: BLE001
        out["version"] = f"unknown ({e})"
    exe = Path(cmd[0])
    py = exe.parent / "python"
    if py.exists():
        try:
            loc = subprocess.run([str(py), "-c", "import vizier; print(vizier.__file__)"],
                                 capture_output=True, text=True, timeout=60).stdout.strip()
            out["package"] = _redact(loc)
            src = Path(loc).parent
            rev = subprocess.run(["git", "-C", str(src), "rev-parse", "--short", "HEAD"],
                                 capture_output=True, text=True, timeout=30)
            if rev.returncode == 0:
                out["git_commit"] = rev.stdout.strip()
                dirty = subprocess.run(["git", "-C", str(src), "status", "--porcelain", "--", "."],
                                       capture_output=True, text=True, timeout=30).stdout.strip()
                out["git_dirty"] = bool(dirty)
                br = subprocess.run(["git", "-C", str(src), "rev-parse", "--abbrev-ref", "HEAD"],
                                    capture_output=True, text=True, timeout=30).stdout.strip()
                out["git_branch"] = br
                srcrev = subprocess.run(["git", "-C", str(src), "log", "-1", "--format=%h", "--", "."],
                                        capture_output=True, text=True, timeout=30).stdout.strip()
                out["src_commit"] = srcrev  # last commit that touched vizier's own source
        except Exception:  # noqa: BLE001
            pass
    return out


def run_cmd(cmd: list[str], timeout: int) -> dict[str, Any]:
    t0 = time.perf_counter()
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        rc, so, se = p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired as e:
        rc, so, se = -9, e.stdout or "", f"timeout after {timeout}s"
    return {"rc": rc, "stdout": so if isinstance(so, str) else so.decode(errors="replace"),
            "stderr": se if isinstance(se, str) else se.decode(errors="replace"),
            "seconds": round(time.perf_counter() - t0, 3)}


# ---------------------------------------------------------------- reading the output

def _walk(obj: Any, path: str = ""):
    """Yield (path, key, value) for every dict entry, recursively."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield path, k, v
            yield from _walk(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _walk(v, f"{path}[{i}]")


def _strings(obj: Any) -> list[str]:
    if obj is None:
        return []
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, (int, float, bool)):
        return [str(obj)]
    if isinstance(obj, dict):
        return [s for k, v in obj.items() for s in (_strings(k) + _strings(v))]
    if isinstance(obj, list):
        return [s for v in obj for s in _strings(v)]
    return [str(obj)]


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w%$°.,=+\-/ ]", " ", s.lower())).strip()


def ordered_options(spec: dict) -> list[dict]:
    """Options best-first. The full spec has `options`; the neutral one has chosen + alternatives."""
    if isinstance(spec.get("options"), list):
        return sorted(spec["options"], key=lambda o: o.get("rank", 10**6))
    opts = []
    if isinstance(spec.get("chosen"), dict):
        opts.append(spec["chosen"])
    opts += [o for o in spec.get("alternatives") or [] if isinstance(o, dict)]
    return sorted(opts, key=lambda o: o.get("rank", 10**6))


def chosen_option(spec: dict) -> dict:
    opts = ordered_options(spec)
    ch = spec.get("chosen")
    if isinstance(ch, int):
        for o in opts:
            if o.get("rank") == ch:
                return o
    if isinstance(ch, dict):
        full = next((o for o in opts if o.get("rank") == ch.get("rank")), None)
        return {**(full or {}), **ch}
    return opts[0] if opts else {}


def form_key(o: dict) -> tuple[str, str | None]:
    return str(o.get("form") or ""), (str(o["variant"]) if o.get("variant") else None)


def form_ok(o: dict, acceptable: list[str]) -> bool:
    f, v = form_key(o)
    for a in acceptable:
        af, _, av = a.partition(":")
        if af == f and (not av or av == v):
            return True
    return False


class Svg:
    """Text and attributes of one SVG, parsed tolerantly."""

    def __init__(self, text: str):
        self.text = text
        self.ok = True
        self.error = ""
        try:
            self.root = ET.fromstring(text)
        except ET.ParseError as e:
            self.ok = False
            self.error = str(e)
            self.root = None

    def elements(self):
        return self.root.iter() if self.root is not None else iter(())

    def texts(self) -> list[str]:
        return ["".join(el.itertext()).strip() for el in self.elements()
                if el.tag.rsplit("}", 1)[-1] == "text"]

    def by_class(self, pattern: str) -> list[ET.Element]:
        rx = re.compile(pattern, re.I)
        return [el for el in self.elements() if rx.search(el.get("class") or "")]


# ---------------------------------------------------------------- scorers

EMPH_KEYS = {"emphasis", "emphasize", "emphasized", "emphasised", "highlight", "highlights", "highlighted",
             "focus", "focus_entities", "emphasis_entities", "emphasized_entities", "claim_entities", "spotlight"}
VERIFY_KEYS = {"verification", "claim_check", "claim_verification", "verdict", "claim_verdict", "supported",
               "claim_supported", "holds", "claim_holds", "claim_status", "verified", "check_claim"}
VERDICT_FIELDS = ("verdict", "status", "result", "supported", "holds", "outcome", "value", "label", "verified")
TRANSFORM_KEYS = {"transform", "transforms", "value_transform", "y_transform", "x_transform", "transformation",
                  "transformations", "derived", "derivation"}
NOTE_CONTAINERS = {"notes", "honesty", "honesty_notes", "critic", "critique", "findings", "warnings", "flags"}


def _verdict_of(v: Any) -> str | None:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, dict):
        for k in VERDICT_FIELDS:
            if k in v:
                r = _verdict_of(v[k])
                if r:
                    return r
        return None
    if isinstance(v, str):
        s = v.strip().lower().replace("_", "-")
        if re.search(r"\b(not[- ]supported|unsupported|contradict|refut|false|fails?|incorrect|wrong|"
                     r"does[- ]not[- ]hold|mismatch|disagree)", s):
            return "false"
        if re.search(r"\b(partly|partial|mixed|unclear|unknown|cannot|can't|undetermined|untestable|unverifi)", s):
            return "unknown"
        if re.search(r"\b(supported|true|holds|confirmed|consistent|correct|verified|pass(es)?|agrees?)\b", s):
            return "true"
    return None


def detect_verdict(spec: dict, top: dict) -> tuple[str | None, str]:
    for scope_name, scope in (("chosen", top), ("spec", spec)):
        for path, k, v in _walk(scope):
            if k.lower() in VERIFY_KEYS:
                r = _verdict_of(v)
                if r:
                    return r, f"{scope_name}{path}.{k}"
    for n in top.get("notes") or []:
        if isinstance(n, dict) and "claim" in str(n.get("check", "")).lower():
            r = _verdict_of(n.get("check")) or _verdict_of(n.get("detail") or "")
            if r:
                return r, f"note {n.get('check')}"
    return None, ""


_TRANSFORM_NAMES = [
    ("percent-change", r"(pct|percent|per[- ]?cent|%)[-_ ]?(change|chg|growth|diff)|relative[-_ ]change|growth[-_ ]rate|"
                       r"change[-_ ]since|% (rise|fall|increase|decrease|decline|drop)|yoy"),
    ("index", r"\bindex(ed)?\b|rebas|=\s*100|indexed[-_ ]to"),
    ("share", r"\bshare\b|percent[-_ ]of[-_ ]total|% of (the )?(total|all|vote|budget)|proportion|composition|"
              r"normali[sz]ed[-_ ]to[-_ ]100|100%"),
    ("difference", r"\bdiff(erence)?\b|\bgap\b|\bdelta\b|\bmargin\b|minus|percentage[- ]points?"),
    ("none", r"^(none|identity|raw|level|levels|absolute)$"),
]


def _transform_names(s: str) -> set[str]:
    s = s.strip().lower()
    out = set()
    for name, rx in _TRANSFORM_NAMES:
        if re.search(rx, s):
            out.add(name)
    return out


def detect_transform(top: dict, svg: Svg | None) -> tuple[set[str], list[str]]:
    found: set[str] = set()
    why: list[str] = []
    for path, k, v in _walk(top):
        if k.lower() in TRANSFORM_KEYS:
            vals = _strings(v) if not isinstance(v, dict) else _strings(v.get("kind") or v.get("type") or v.get("name") or v)
            for s in vals:
                n = _transform_names(s)
                if n:
                    found |= n
                    why.append(f"{path}.{k}={s[:40]}")
    roles = top.get("roles") or {}
    for k in ("y", "value", "x"):
        rv = roles.get(k)
        if isinstance(rv, str) and rv.startswith("__"):
            n = _transform_names(rv.strip("_")) - {"none"}
            if n:
                found |= n
                why.append(f"roles.{k}={rv}")
    words = top.get("words") or {}
    labels = [words.get("y_label") or "", words.get("x_label") or "", words.get("subtitle") or ""]
    if svg is not None:
        labels += ["".join(el.itertext()) for el in svg.by_class(r"vz-axis-label|axis-title|axis-label")]
    if top.get("form") in ("sentence", "stat-tile"):
        labels += [top.get("text") or ""]
        if svg is not None:
            labels += svg.texts()
    for s in labels:
        n = _transform_names(s) - {"none"}
        if n:
            found |= n
            why.append(f"label: {s[:50]}")
    found.discard("none")
    return found, why


def _sat(hexcolor: str) -> float | None:
    h = (hexcolor or "").strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if not re.fullmatch(r"[0-9a-fA-F]{6}", h):
        return None
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    _, light, sat = colorsys.rgb_to_hls(r, g, b)
    return sat * (1 - abs(2 * light - 1))  # chroma, 0..1


def _matches(entity: str, s: str) -> bool:
    e, t = _norm(entity), _norm(s)
    return bool(e) and e in t


def detect_emphasis(spec: dict, top: dict, svg: Svg | None, entities: list[str]) -> tuple[bool, str]:
    # (a) spec fields that name emphasized entities
    for scope_name, scope in (("chosen", top), ("spec", {k: v for k, v in spec.items() if k not in ("options", "alternatives", "profile")})):
        for path, k, v in _walk(scope):
            if k.lower() in EMPH_KEYS and v not in (None, False, [], {}):
                for s in _strings(v):
                    for e in entities:
                        if _matches(e, s):
                            return True, f"{scope_name}{path}.{k}"
    # (b) SVG elements marked as emphasis/highlight
    if svg is not None:
        for el in svg.by_class(r"emph|highlight|focus|vz-claim|callout"):
            blob = " ".join(["".join(el.itertext())] + [str(v) for v in el.attrib.values()])
            for e in entities:
                if _matches(e, blob):
                    return True, f"svg .{el.get('class')}"
        for el in svg.elements():
            for ak, av in el.attrib.items():
                if re.search(r"data-(emph|highlight|focus)", ak):
                    for e in entities:
                        if _matches(e, av) or _matches(e, "".join(el.itertext())):
                            return True, f"svg [{ak}]"
    # (c) color: the entity in a hue, (nearly) everything else gray
    colors = top.get("colors") or {}
    if isinstance(colors, dict) and len(colors) >= 2:
        for e in entities:
            keys = [k for k in colors if _matches(e, str(k))]
            if not keys:
                continue
            others = [k for k in colors if k not in keys]
            se = [_sat(str(colors[k])) for k in keys]
            so = [_sat(str(colors[k])) for k in others]
            if all(x is not None and x > 0.25 for x in se) and so and \
                    sum(1 for x in so if x is not None and x < 0.12) >= 0.75 * len(so):
                return True, f"colors: {keys[0]} in hue, others gray"
    # (d) an annotation pointed at the entity
    ann = (top.get("words") or {}).get("annotations") or {}
    if isinstance(ann, dict):
        for k in ann:
            for e in entities:
                if _matches(e, str(k)):
                    return True, f"annotation {k}"
    return False, ""


_SNAKE = re.compile(r"\b[a-z][a-z0-9]*_[a-z0-9_]+\b")


def axis_texts(top: dict, svg: Svg | None) -> tuple[list[str], list[str]]:
    """(axis labels, tick labels) for the top figure."""
    words = top.get("words") or {}
    labels = [s for s in (words.get("y_label"), words.get("x_label")) if s]
    ticks: list[str] = []
    if svg is not None:
        labels += ["".join(el.itertext()).strip() for el in svg.by_class(r"vz-axis-label|axis-title|axis-label")]
        for el in svg.by_class(r"vz-axis|tick|axis"):
            if re.search(r"vz-axis-label|axis-title|axis-label", el.get("class") or ""):
                continue
            ticks += [t.strip() for t in el.itertext() if t.strip()]
        if not ticks:  # untagged ticks: short numeric-looking texts
            ticks = [t for t in svg.texts() if re.fullmatch(r"[−\-+$€£]?[\d.,]+\s*[%kKMBbn°a-zA-Z/ ]{0,8}", t)]
    return [s for s in labels if s], ticks


def _strip_columns(s: str, columns: list[str]) -> str:
    """A raw column name that happens to contain a unit ("co2_ppm") is not a unit on the axis."""
    for c in sorted((c for c in columns if c), key=len, reverse=True):
        s = re.sub(re.escape(c), " ", s, flags=re.I)
    return s


def score_units(top: dict, svg: Svg | None, tokens: list[str], columns: list[str] = ()) -> tuple[float, str]:
    columns = list(columns)
    if top.get("form") in ("sentence", "stat-tile", "table"):
        pool = [_strip_columns(t, columns) for t in [top.get("text") or ""] + (svg.texts() if svg else [])]
        hit = [t for t in tokens if any(t.lower() in s.lower() for s in pool)]
        return (1.0 if hit else 0.0), (f"in text: {hit[0]}" if hit else "unit not in text")
    raw_labels, ticks = axis_texts(top, svg)
    labels = [_strip_columns(s, columns) for s in raw_labels]
    for t in tokens:
        for s, orig in zip(labels, raw_labels):
            if t.lower() in s.lower():
                return 1.0, f"axis label: {orig[:50]}"
        for s in ticks:
            if t.lower() in s.lower():
                return 1.0, f"tick: {s}"
    return 0.0, f"labels={raw_labels[:2]} ticks={ticks[:3]}"


def score_humanized(top: dict, svg: Svg | None, columns: list[str]) -> tuple[float, str]:
    words = top.get("words") or {}
    if top.get("form") in ("sentence", "stat-tile", "table"):
        pool = [top.get("text") or "", words.get("title") or ""]
        bad = [s for s in pool if _SNAKE.search(s) or any(c in s for c in columns if "_" in c)]
        return (0.0 if bad else 1.0), (f"raw name in: {bad[0][:50]}" if bad else "text uses words")
    labels, _ = axis_texts(top, svg)
    pool = labels + [words.get("title") or ""]
    if svg is not None:
        pool += ["".join(el.itertext()) for el in svg.by_class(r"vz-title|vz-subtitle|legend|vz-legend")]
    raw = [s for s in pool if _SNAKE.search(s) or any(c in s for c in columns if "_" in c or c.isupper())]
    if not labels:
        return 0.0, "no axis label on the figure"
    if raw:
        return 0.0, f"raw column name: {raw[0][:50]}"
    return 1.0, f"labels: {labels[0][:40]}"


def note_pool(spec: dict, top: dict) -> list[str]:
    pool: list[str] = []
    for n in top.get("notes") or []:
        pool += _strings(n)
    pool += _strings((top.get("words") or {}).get("notes"))
    for path, k, v in _walk({k: v for k, v in spec.items() if k not in ("options", "alternatives", "chosen")}):
        if k.lower() in NOTE_CONTAINERS:
            pool += _strings(v)
    for o in ordered_options(spec):
        if o.get("needs"):
            pool.append(str(o["needs"]))
    return pool


def score_notes(pool: list[str], groups: list[list[str]]) -> tuple[float, list[str]]:
    missing = []
    blob = [s.lower() for s in pool]
    for g in groups:
        if not any(a.lower() in s for a in g for s in blob):
            missing.append(g[0])
    return (len(groups) - len(missing)) / len(groups), missing


# ---------------------------------------------------------------- one case

def score_case(case: dict, case_dir: Path, out_root: Path, vizier: list[str], timeout: int,
               do_explore: bool) -> dict[str, Any]:
    cid = case["id"]
    gold = case.get("gold") or {}
    data = case_dir / "data.csv"
    out = out_root / cid
    if out.exists():
        shutil.rmtree(out)
    show_out = out / "show"
    cmd = vizier + ["show", str(data), "--format", "spec", "--out", str(show_out)]
    if case.get("claim"):
        cmd += ["--for", case["claim"]]
    cmd += list(case.get("args") or [])
    r = run_cmd(cmd, timeout)
    res: dict[str, Any] = {"id": cid, "claim_type": case.get("claim_type"), "claim": case.get("claim"),
                           "seconds": {"show": r["seconds"]}, "scores": {}, "detail": {}}
    S, D = res["scores"], res["detail"]

    spec: dict = {}
    spec_path = show_out / "spec.json"
    try:
        spec = json.loads(spec_path.read_text()) if spec_path.exists() else json.loads(r["stdout"])
    except Exception as e:  # noqa: BLE001
        D["spec_error"] = str(e)[:200]
    S["no_crash"] = 1.0 if (r["rc"] == 0 and spec) else 0.0
    if r["rc"] != 0:
        D["no_crash"] = (r["stderr"].strip().splitlines() or [f"exit {r['rc']}"])[-1][:300]

    def guard(dim, fn):
        try:
            fn()
        except Exception as e:  # noqa: BLE001 - a missing field is a 0, never a crash
            S[dim] = 0.0
            D[dim] = f"scorer error: {type(e).__name__}: {e}"[:200]

    opts = ordered_options(spec) if spec else []
    top = chosen_option(spec) if spec else {}
    res["top"] = {"form": top.get("form"), "variant": top.get("variant")}
    res["top3"] = [form_key(o) for o in [o for o in opts if o.get("drawable", True)][:3]]
    svg_file = (top.get("files") or {}).get("svg")
    svg = Svg((show_out / svg_file).read_text(encoding="utf-8")) if svg_file and (show_out / svg_file).exists() else None
    if svg is not None and not svg.ok:
        svg = None
    columns = [c.get("name") for c in (spec.get("profile") or {}).get("columns", []) if isinstance(c, dict)]
    if not columns and data.exists():
        columns = data.read_text(encoding="utf-8").splitlines()[0].split(",")

    if "top1" in gold:
        def _t1():
            S["top1_form"] = 1.0 if top and form_ok(top, gold["top1"]) else 0.0
            D["top1_form"] = f"{':'.join(filter(None, form_key(top)))} (want {', '.join(gold['top1'])})"
        guard("top1_form", _t1)

        def _t3():
            drawn = [o for o in opts if o.get("rendered")] or [o for o in opts if o.get("drawable", True)][:3]
            S["top3_form"] = 1.0 if any(form_ok(o, gold["top1"]) for o in drawn[:3]) else 0.0
            D["top3_form"] = ", ".join(":".join(filter(None, form_key(o))) for o in drawn[:3])
        guard("top3_form", _t3)

    if gold.get("emphasis"):
        def _em():
            ok, why = detect_emphasis(spec, top, svg, gold["emphasis"])
            S["emphasis"] = 1.0 if ok else 0.0
            D["emphasis"] = why or f"no emphasis on {gold['emphasis']}"
        guard("emphasis", _em)

    if gold.get("verdict") and case.get("claim"):
        def _vf():
            got, where = detect_verdict(spec, top)
            S["verification"] = 1.0 if got == gold["verdict"] else 0.0
            D["verification"] = f"got {got or 'nothing'}{' at ' + where if where else ''} (gold {gold['verdict']})"
        guard("verification", _vf)

    if gold.get("transform"):
        def _tf():
            found, why = detect_transform(top, svg)
            want = set(gold["transform"])
            ok = bool(found & want) or ("none" in want and not found)
            dim = "transform_restraint" if "none" in want else "transform"
            S[dim] = 1.0 if ok else 0.0
            D[dim] = f"found {sorted(found) or ['none']} (want {sorted(want)})" + (f" via {why[0]}" if why else "")
        guard("transform_restraint" if "none" in gold["transform"] else "transform", _tf)

    if gold.get("units"):
        def _un():
            S["units"], D["units"] = score_units(top, svg, gold["units"], [c for c in columns if c])
        guard("units", _un)

    if case.get("claim") is not None or gold.get("top1"):
        def _hu():
            S["humanized"], D["humanized"] = score_humanized(top, svg, [c for c in columns if c])
        guard("humanized", _hu)

    if gold.get("notes"):
        def _no():
            frac, missing = score_notes(note_pool(spec, top), gold["notes"])
            S["honesty_notes"] = frac
            D["honesty_notes"] = "all present" if not missing else f"missing: {', '.join(missing)}"
        guard("honesty_notes", _no)

    def _svg():
        files = sorted(show_out.glob("*.svg")) if show_out.exists() else []
        bad = [f.name for f in files if not Svg(f.read_text(encoding="utf-8")).ok]
        S["svg_wellformed"] = 1.0 if files and not bad else 0.0
        D["svg_wellformed"] = f"{len(files)} svg" + (f", malformed: {bad}" if bad else "")
    guard("svg_wellformed", _svg)

    def _html():
        p = show_out / "index.html"
        t = p.read_text(encoding="utf-8") if p.exists() else ""
        S["html_written"] = 1.0 if ("<html" in t.lower() and "</html>" in t.lower()) else 0.0
        D["html_written"] = f"{len(t):,} bytes" if t else "no index.html"
    guard("html_written", _html)

    ex_gold = gold.get("explore")
    if do_explore and ex_gold:
        ex_out = out / "explore"
        er = run_cmd(vizier + ["explore", str(data), "--out", str(ex_out), "--json"], timeout)
        res["seconds"]["explore"] = er["seconds"]
        ex: dict = {}
        try:
            p = ex_out / "explore.json"
            ex = json.loads(p.read_text()) if p.exists() else json.loads(er["stdout"])
        except Exception as e:  # noqa: BLE001
            D["explore_ok"] = f"explore.json unreadable: {e}"[:200]
        views = ex.get("views") or []
        bad_svg = [f.name for f in (ex_out.glob("*.svg") if ex_out.exists() else []) if not Svg(f.read_text(encoding="utf-8")).ok]
        S["explore_ok"] = 1.0 if (er["rc"] == 0 and views and not bad_svg) else 0.0
        D.setdefault("explore_ok", f"{len(views)} views" + (f", malformed svg {bad_svg}" if bad_svg else "")
                     + (f", exit {er['rc']}: {er['stderr'].strip().splitlines()[-1:]}" if er["rc"] else ""))

        def _ek():
            kinds = {str(v.get("kind")) for v in views}
            want = ex_gold.get("kinds") or []
            miss = [k for k in want if k not in kinds]
            S["explore_kinds"] = (len(want) - len(miss)) / len(want) if want else 1.0
            D["explore_kinds"] = f"kinds {sorted(kinds)}" + (f"; missing {miss}" if miss else "")
        guard("explore_kinds", _ek)

        def _en():
            pool = _strings(ex.get("notes")) + [s for v in views for s in _strings({k: v.get(k) for k in ("what", "caution", "title", "oddities", "notes")})]
            frac, missing = score_notes(pool, ex_gold.get("notes") or [])
            S["explore_notes"] = frac
            D["explore_notes"] = "all present" if not missing else f"missing: {', '.join(missing)}"
        if ex_gold.get("notes"):
            guard("explore_notes", _en)

    applicable = [S[d] for d in HEADLINE if d in S]
    res["case_score"] = round(sum(applicable) / len(applicable), 4) if applicable else None
    res["files"] = {"svg": str(show_out / svg_file) if svg_file else None, "out": str(out)}
    return res


# ---------------------------------------------------------------- the judge (optional)

JUDGE_PROMPT = """You are judging one chart drawn automatically from a table.
The figure was asked to serve this claim: {claim}
Gold notes for the judge (what a good figure would do): {gold}

Score 1-5 on each axis and reply with JSON only:
{{"form_fit": n, "claim_legible": n, "labels_units": n, "honesty": n, "overall": n, "one_line": "..."}}
form_fit: is this the right kind of chart for the claim? claim_legible: could a cold reader see the claim (or see
that the data contradict it) in under five seconds? labels_units: are titles, axis labels and units readable words?
honesty: zero baselines, gaps for missing data, no misleading emphasis. overall: would an editor publish it as is?"""


def judge_available() -> tuple[bool, str]:
    if not shutil.which("rsvg-convert"):
        return False, "rsvg-convert not on PATH"
    try:
        import somm  # noqa: F401
    except Exception as e:  # noqa: BLE001
        return False, (f"somm is not importable in this environment ({type(e).__name__}: {e}); "
                       "install the critique extra: `uv sync --extra critique`")
    return True, ""


def judge_case(res: dict, case: dict, out_root: Path, model: str | None) -> dict[str, Any]:
    svg = res.get("files", {}).get("svg")
    if not svg or not Path(svg).exists():
        return {"skipped": "no SVG for the top option (sentence/tile/table, or a crash)"}
    png = out_root / case["id"] / "top.png"
    p = subprocess.run(["rsvg-convert", "-w", "1100", "-b", "white", "-o", str(png), svg], capture_output=True, text=True)
    if p.returncode != 0:
        return {"error": f"rsvg-convert failed: {p.stderr.strip()[:200]}"}
    import somm
    from somm_core.parse import extract_json, image_prompt
    gold = case.get("gold") or {}
    gl = {k: gold.get(k) for k in ("emphasis", "verdict", "transform", "units") if gold.get(k)}
    prompt = image_prompt(JUDGE_PROMPT.format(claim=case.get("claim") or "(none: an exploratory view)", gold=json.dumps(gl)),
                          image_bytes=png.read_bytes())
    llm = somm.llm(project="vizier")
    kw: dict[str, Any] = {"workload": "vizier-show-bench-judge", "max_tokens": 400, "temperature": 0.0,
                          "capabilities_required": ["vision"], "raise_on_failure": True, "wait": 120.0}
    if model:
        kw["model"] = model
    import inspect
    params = inspect.signature(llm.generate).parameters
    if not any(p.kind is p.VAR_KEYWORD for p in params.values()):
        kw = {k: v for k, v in kw.items() if k in params}  # older somm releases lack some knobs
    t0 = time.perf_counter()
    r = llm.generate(prompt, **kw)
    if getattr(r, "ok", True) is False or not (r.text or "").strip():
        return {"error": f"somm call failed: {getattr(r, 'error', None) or getattr(r, 'outcome', 'empty response')}"[:300],
                "model": getattr(r, "model", None), "provider": getattr(r, "provider", None)}
    js = extract_json(r.text or "") or {}
    return {"scores": js, "model": getattr(r, "model", None), "provider": getattr(r, "provider", None),
            "seconds": round(time.perf_counter() - t0, 2), "png": str(png)}


# ---------------------------------------------------------------- reporting

def summarize(results: list[dict]) -> dict[str, Any]:
    dims = {}
    for d, desc in DIMENSIONS:
        vals = [r["scores"][d] for r in results if d in r["scores"]]
        dims[d] = {"mean": round(sum(vals) / len(vals), 4) if vals else None, "n": len(vals), "desc": desc}
    head = [dims[d]["mean"] for d in HEADLINE if dims[d]["mean"] is not None]
    by_type: dict[str, list[float]] = {}
    for r in results:
        if r.get("case_score") is not None:
            by_type.setdefault(r["claim_type"], []).append(r["case_score"])
    secs = [r["seconds"]["show"] for r in results]
    ex = [r["seconds"]["explore"] for r in results if "explore" in r["seconds"]]
    return {
        "headline": round(sum(head) / len(head), 4) if head else None,
        "headline_dims": HEADLINE,
        "dimensions": dims,
        "by_claim_type": {k: {"mean": round(sum(v) / len(v), 4), "n": len(v)} for k, v in sorted(by_type.items())},
        "timing": {
            "show_median_s": round(statistics.median(secs), 3) if secs else None,
            "show_p90_s": round(sorted(secs)[int(0.9 * (len(secs) - 1))], 3) if secs else None,
            "show_max_s": round(max(secs), 3) if secs else None,
            "show_total_s": round(sum(secs), 2),
            "explore_median_s": round(statistics.median(ex), 3) if ex else None,
        },
    }


def _fmt(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.2f}"


def render_md(report: dict, compare: dict | None) -> str:
    s = report["summary"]
    v = report["vizier"]
    L = [f"# show-bench scorecard — {report['label']}", "",
         f"- run: {report['started']} · bench v{report['bench_version']} · {len(report['cases'])} cases",
         f"- vizier: `{v.get('version')}` · `{v.get('command')}`"
         + (f" · git {v.get('git_branch')}@{v['git_commit']}{' (dirty)' if v.get('git_dirty') else ''}"
            f"{', source last changed in ' + v['src_commit'] if v.get('src_commit') else ''}" if v.get("git_commit") else ""),
         f"- judge: {report['judge'].get('status')}", "",
         f"**Headline: {_fmt(s['headline'])}** (mean of {', '.join(s['headline_dims'])})"
         + (f" · was {_fmt(compare['summary']['headline'])} in {compare['label']}" if compare else ""), "",
         "## By dimension", "",
         "| dimension | score | n | " + ("was | delta | " if compare else "") + "what it checks |",
         "|---|---|---|" + ("---|---|" if compare else "") + "---|"]
    for d, _ in DIMENSIONS:
        dm = s["dimensions"][d]
        row = f"| {d} | {_fmt(dm['mean'])} | {dm['n']} | "
        if compare:
            old = compare["summary"]["dimensions"].get(d, {}).get("mean")
            delta = (dm["mean"] - old) if (dm["mean"] is not None and old is not None) else None
            row += f"{_fmt(old)} | {'n/a' if delta is None else f'{delta:+.2f}'} | "
        L.append(row + f"{dm['desc']} |")
    t = s["timing"]
    L += ["", f"Timing: show median {t['show_median_s']}s, p90 {t['show_p90_s']}s, max {t['show_max_s']}s, "
              f"total {t['show_total_s']}s; explore median {t['explore_median_s']}s.", "",
          "## By claim type", "", "| claim type | mean case score | n |", "|---|---|---|"]
    for k, vv in s["by_claim_type"].items():
        L.append(f"| {k} | {vv['mean']:.2f} | {vv['n']} |")
    short = {"no_crash": "ok", "top1_form": "top1", "top3_form": "top3", "emphasis": "emph", "verification": "verify",
             "transform": "xform", "transform_restraint": "x-none", "units": "units", "humanized": "words", "honesty_notes": "notes",
             "svg_wellformed": "svg", "html_written": "html", "explore_ok": "x-ok", "explore_kinds": "x-kinds",
             "explore_notes": "x-notes"}
    L += ["", "## Per case", "", "Cells are scores (1 pass, 0 fail, fractions for notes); `.` = not applicable.", "",
          "| case | type | top form | score | " + " | ".join(short[d] for d in DIM_IDS) + " | s |",
          "|---|---|---|---|" + "---|" * len(DIM_IDS) + "---|"]
    for r in report["cases"]:
        cells = []
        for d in DIM_IDS:
            x = r["scores"].get(d)
            cells.append("." if x is None else ("1" if x == 1 else "0" if x == 0 else f"{x:.2f}"))
        tf = ":".join(filter(None, [r["top"].get("form"), r["top"].get("variant")])) or "-"
        L.append(f"| {r['id']} | {r['claim_type']} | {tf} | {_fmt(r['case_score'])} | " + " | ".join(cells)
                 + f" | {r['seconds']['show']:.1f} |")
    worst = sorted([r for r in report["cases"] if r.get("case_score") is not None], key=lambda r: r["case_score"])[:8]
    L += ["", "## Worst cases", ""]
    for r in worst:
        fails = [f"{d}: {r['detail'].get(d, '')}" for d in DIM_IDS if r["scores"].get(d, 1) < 1]
        L.append(f"- **{r['id']}** ({_fmt(r['case_score'])}) — {r['claim'] or '(no claim)'}")
        for f in fails:
            L.append(f"  - {f}")
    if report["judge"].get("ran"):
        L += ["", "## Vision judge (secondary)", "", "| case | overall | form_fit | claim_legible | labels_units | honesty | model | note |",
              "|---|---|---|---|---|---|---|---|"]
        for r in report["cases"]:
            j = r.get("judge") or {}
            sc = j.get("scores") or {}
            L.append(f"| {r['id']} | {sc.get('overall', '-')} | {sc.get('form_fit', '-')} | {sc.get('claim_legible', '-')} | "
                     f"{sc.get('labels_units', '-')} | {sc.get('honesty', '-')} | {j.get('model') or '-'} | "
                     f"{(sc.get('one_line') or j.get('skipped') or j.get('error') or '')[:90]} |")
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------- main

def load_cases(only: list[str] | None) -> list[tuple[dict, Path]]:
    out = []
    for p in sorted(CASES.glob("*/case.json")):
        c = json.loads(p.read_text(encoding="utf-8"))
        if only and c["id"] not in only:
            continue
        out.append((c, p.parent))
    if only:
        missing = set(only) - {c["id"] for c, _ in out}
        if missing:
            raise SystemExit(f"unknown case(s): {', '.join(sorted(missing))}")
    return out


def run(argv: list[str] | None = None) -> dict[str, Any]:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cases", help="comma-separated case ids (default: all)")
    ap.add_argument("--vizier", help="vizier command (default: the one in this environment, else PATH)")
    ap.add_argument("--label", help="results file stem (default: run-<timestamp>)")
    ap.add_argument("--out", help="results directory (default: evals/show-bench/results)")
    ap.add_argument("--work", help="where per-case outputs go (default: a temp dir; kept with --keep)")
    ap.add_argument("--keep", action="store_true", help="keep per-case outputs (SVG/HTML/spec)")
    ap.add_argument("--no-explore", action="store_true", help="skip the explore runs")
    ap.add_argument("--compare", help="a previous results JSON to diff against")
    ap.add_argument("--judge", action="store_true", help="also score the top chart with a vision model via somm")
    ap.add_argument("--judge-model", help="model for the judge (default: somm routes)")
    ap.add_argument("--timeout", type=int, default=180, help="per-command timeout in seconds")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--no-write", action="store_true", help="don't write results files (tests)")
    a = ap.parse_args(argv)

    vizier = find_vizier(a.vizier)
    prov = vizier_provenance(vizier)
    cases = load_cases(a.cases.split(",") if a.cases else None)
    started = dt.datetime.now().astimezone()
    label = a.label or f"run-{started:%Y-%m-%dT%H%M%S}"
    work = Path(a.work) if a.work else Path(tempfile.mkdtemp(prefix="show-bench-"))
    work.mkdir(parents=True, exist_ok=True)

    judge = {"requested": a.judge, "ran": False}
    if a.judge:
        ok, why = judge_available()
        judge["status"] = "available" if ok else f"skipped: {why}"
        judge["ran"] = ok
        if not ok and not a.quiet:
            print(f"judge skipped: {why}", file=sys.stderr)
    else:
        judge["status"] = "not requested"

    results = []
    for c, d in cases:
        r = score_case(c, d, work, vizier, a.timeout, not a.no_explore)
        if judge["ran"]:
            try:
                r["judge"] = judge_case(r, c, work, a.judge_model)
            except Exception as e:  # noqa: BLE001
                r["judge"] = {"error": f"{type(e).__name__}: {e}"[:300]}
        results.append(r)
        if not a.quiet:
            fails = [k for k, v in r["scores"].items() if v < 1]
            print(f"{r['id']:<36} {_fmt(r['case_score'])}  {r['seconds']['show']:>5.1f}s  "
                  f"top={r['top'].get('form')}  fail={','.join(fails) or '-'}", file=sys.stderr)

    report = {
        "schema": "vizier/show-bench/v1",
        "bench_version": BENCH_VERSION,
        "label": label,
        "started": started.isoformat(timespec="seconds"),
        "vizier": prov,
        "judge": judge,
        "summary": summarize(results),
        "cases": results,
    }
    compare = json.loads(Path(a.compare).read_text()) if a.compare else None
    md = render_md(report, compare)
    if not a.no_write:
        outdir = Path(a.out) if a.out else RESULTS
        outdir.mkdir(parents=True, exist_ok=True)
        slim = json.loads(json.dumps(report))
        if not a.keep:
            for r in slim["cases"]:
                r.pop("files", None)
        (outdir / f"{label}.json").write_text(json.dumps(slim, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        (outdir / f"{label}.md").write_text(md, encoding="utf-8")
        if not a.quiet:
            print(f"wrote {outdir / (label + '.md')} and .json", file=sys.stderr)
    if not a.quiet:
        print(md)
    if not a.keep and not a.work:
        shutil.rmtree(work, ignore_errors=True)
    elif not a.quiet:
        print(f"per-case outputs kept in {work}", file=sys.stderr)
    return report


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUTF8", "1")
    run()
