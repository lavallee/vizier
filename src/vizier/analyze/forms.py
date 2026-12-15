"""Form-dimension generation — the counterpart to critiquing a chart against its
pattern. Given a data-job, route to the right chart form(s) over the 43-pattern
library, with the form heuristic's notes on when a stat tile or a table serves
alongside or instead of a chart.

Where `suggest_palette` answers "which colors," `recommend_form` answers "which
form" — the other half of a generation-time decision a renderer would
otherwise make on its own.
"""

from __future__ import annotations

FAMILIES = [
    "Deviation", "Correlation", "Ranking", "Distribution", "Change over time",
    "Magnitude", "Part-to-whole", "Spatial", "Flow",
]


# Keyword → FT family, so a job phrased in words the pattern bodies don't literally
# contain still routes (BM25 alone misses "before and after per item"). Broad on
# purpose — a job can hit several families, and we merge with the BM25 hits.
_FAMILY_HINTS: dict[str, tuple[str, ...]] = {
    "Part-to-whole": ("part-to-whole", "part to whole", "composition", "share of", "proportion",
                      "breakdown", "makeup", "percent of", "% of", "made up of", "out of 100",
                      "split into", "split by", "parts of", "one total", "single total",
                      "revenue mix", "source mix", "funding mix", "by source", "by category",
                      "sources of", "funding sources"),
    "Change over time": ("over time", "trend", "time series", "change over", "across years",
                         "timeline", "growth", "before and after", "before/after", "year over year",
                         "annual", "annually", "by year", "per year", "school years",
                         "budget years", "over years"),
    "Ranking": ("rank", "ranking", "top ", "largest", "biggest", "order by", "sorted", "leaderboard"),
    "Distribution": ("distribution", "distributed", "spread", "histogram", "frequency", "density", "variation", "outliers"),
    "Correlation": ("correlation", "relationship", " vs ", "versus", "against", "scatter", "x and y"),
    "Magnitude": ("magnitude", "compare amounts", "how many", "how much", "size of", "counts by"),
    "Deviation": ("deviation", "above below", "above/below", "surplus", "deficit", "vs baseline",
                  "vs target", "diverge", "net change"),
    "Flow": ("flow", "sankey", "from-to", "pathway", "transition", "funnel", "conserved"),
    "Spatial": ("map", "geographic", "by state", "by county", "by region", "spatial", "location", "where"),
}


_PART_TO_WHOLE_FORM_HINTS = (
    "split into", "split by", "parts of", "one total", "single total",
    "revenue mix", "source mix", "funding mix", "operating revenue",
    "by source", "by category", "non-hierarchical categories",
)
_TIME_FORM_HINTS = (
    "annual", "annually", "by year", "per year", "school years",
    "budget years", "over years", "across years", "time series", "trend",
)
_CALENDAR_HINTS = ("day", "daily", "week", "weekly", "calendar", "date", "month", "monthly")
_SCHEDULE_HINTS = ("task", "project", "schedule", "duration", "start date", "end date", "milestone")
_HIERARCHY_HINTS = ("hierarchy", "hierarchical", "tree", "nested", "taxonomy", "cluster")
_HIERARCHY_FORMS = {"dendrogram", "icicle-plot", "sunburst"}


def _has_any(job: str, hints: tuple[str, ...]) -> bool:
    jl = " " + job.lower() + " "
    return any(h in jl for h in hints)


def _form_boosts(job: str | None, target: list[str]) -> dict[str, int]:
    if not job:
        return {}
    boosts: dict[str, int] = {}
    has_part = "Part-to-whole" in target or _has_any(job, _PART_TO_WHOLE_FORM_HINTS)
    has_time = "Change over time" in target or _has_any(job, _TIME_FORM_HINTS)
    if has_part:
        boosts["stacked-bar"] = boosts.get("stacked-bar", 0) + 5
        if _has_any(job, ("out of 100", "percent", "%", "share")):
            boosts["waffle-chart"] = boosts.get("waffle-chart", 0) + 1
    if has_part and has_time:
        boosts["stacked-area"] = boosts.get("stacked-area", 0) + 4
    if has_time:
        boosts["line-chart"] = boosts.get("line-chart", 0) + 5
    return boosts


def _suppress_form(pattern_id: str, job: str | None) -> bool:
    if not job:
        return False
    if pattern_id == "calendar-heatmap" and not _has_any(job, _CALENDAR_HINTS):
        return True
    if pattern_id == "gantt-chart" and not _has_any(job, _SCHEDULE_HINTS):
        return True
    if pattern_id in _HIERARCHY_FORMS and (
        "non-hierarchical" in job.lower() or (
            _has_any(job, _PART_TO_WHOLE_FORM_HINTS) and not _has_any(job, _HIERARCHY_HINTS)
        )
    ):
        return True
    return False


def _infer_families(job: str) -> list[str]:
    jl = " " + job.lower() + " "
    return [fam for fam, hints in _FAMILY_HINTS.items() if any(h in jl for h in hints)]


def _match_family(f: str) -> str:
    fl = f.strip().lower()
    for fam in FAMILIES:
        if fam.lower() == fl or fl in fam.lower() or fam.lower() in fl:
            return fam
    return f  # pass through; list_patterns will simply return nothing for a bad family


def recommend_form(
    job: str | None = None,
    *,
    family: str | None = None,
    n_series: int | None = None,
    k: int = 4,
) -> dict:
    """Recommend chart form(s) for a data-job.

    Pass a free-text `job` ("part-to-whole over time, 5 series"), and/or an FT
    `family`, and optionally `n_series`. Returns ranked patterns (capsule,
    when-to / when-not, alternatives, common mistakes) plus form-heuristic
    `notes` — including when a stat tile or a table would serve the reader better,
    offered beside the chart forms rather than instead of them.
    """
    if not job and not family:
        raise ValueError("give a `job` (free-text data-question) or a `family`")

    notes: list[str] = []
    target: list[str] = [_match_family(family)] if family else []
    if job:
        target += [f for f in _infer_families(job) if f not in target]

    # Form-heuristic notes: when a tile or a table is the better offer.
    if isinstance(n_series, int):
        if n_series <= 1:
            if "Change over time" not in target:
                notes.append(
                    "A single current value reads best as a stat tile / hero figure with "
                    "its benchmark (a single ratio against a limit is a meter); a one-bar "
                    "bar chart or a 2-slice pie adds ink without a comparison. "
                    "`vizier show` draws the tile."
                )
        elif n_series > 7:
            notes.append(
                f"{n_series} classes all carrying meaning: past ~7 the categorical "
                "color channel blurs, so pair the chart with a table, fold the tail "
                "into 'Other', or facet into small multiples."
            )

    # The corpus index (sqlite3, frontmatter) loads only when a query runs, so
    # `vizier.show` imports without it (the browser playground runs it under Pyodide).
    from ..db import query as Q

    # BM25 relevance rank over the pattern text (used as a tiebreak / for job words
    # the families miss).
    bm25_rank: dict[str, int] = {}
    if job:
        for i, h in enumerate(Q.search(job, k=k * 4, source="chart-forms")):
            bm25_rank.setdefault(h.item_id, i)

    # Score family candidates by fit: a *primary* target-family match is worth more
    # than a secondary one, so the canonical form (scatterplot for Correlation,
    # stacked-area for Part-to-whole) rises above patterns that only claim the family
    # in passing (arc/chord claim Correlation secondarily).
    score: dict[str, int] = {}
    for fam in target:
        for p in Q.list_patterns(purpose_family=fam):
            pf = p.get("purpose_families") or []
            s = sum((2 if i == 0 else 1) for i, f in enumerate(pf) if f in target)
            score[p["id"]] = max(score.get(p["id"], 0), s)
    for pid in bm25_rank:            # job matched a pattern no family caught → keep it
        score.setdefault(pid, 0)
    for pid, boost in _form_boosts(job, target).items():
        score[pid] = score.get(pid, 0) + boost
    for pid in list(score):
        if _suppress_form(pid, job):
            del score[pid]

    ids = sorted(score, key=lambda pid: (-score[pid], bm25_rank.get(pid, 999), pid))[:k]

    forms: list[dict] = []
    for pid in ids[:k]:
        p = Q.get_pattern(pid, transclude=True)
        if not p:
            continue
        forms.append({
            "id": p["id"],
            "title": p.get("title"),
            "purpose_families": p.get("purpose_families"),
            "capsule": p.get("capsule"),
            "when_to_use": p.get("when_to_use"),
            "when_not_to_use": p.get("when_not_to_use"),
            "alternatives": p.get("alternatives"),
            "common_mistakes": p.get("common_mistakes"),
        })

    return {"job": job, "family": family, "n_series": n_series, "notes": notes, "forms": forms}


def format_recommendation(rec: dict) -> str:
    """Render `recommend_form`'s result for the CLI."""
    lines: list[str] = []
    for n in rec.get("notes") or []:
        lines.append(f"! {n}")
    if rec.get("notes"):
        lines.append("")
    if not rec.get("forms"):
        lines.append("(no matching chart pattern — try a different job description or family)")
        return "\n".join(lines)
    for i, f in enumerate(rec["forms"], 1):
        fams = ", ".join(f.get("purpose_families") or [])
        lines.append(f"{i}. {f['title']}  ({f['id']}) [{fams}]")
        if f.get("capsule"):
            lines.append(f"   {f['capsule'].strip()}")
        alts = f.get("alternatives") or []
        if alts:
            alt_str = "; ".join(f"{a.get('id')} — {a.get('when')}" for a in alts if isinstance(a, dict))
            if alt_str:
                lines.append(f"   alternatives: {alt_str}")
        lines.append("")
    return "\n".join(lines).rstrip()
