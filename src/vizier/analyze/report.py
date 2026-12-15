"""The full `vizier analyze` report for one chart artifact.

Honesty and clarity come first, ranked by severity: what would mislead a reader
or make them work. Color (colorblind separation, contrast, text in series
colors) follows as its own section. It matters, but it is one concern among
many, not the headline.

The dict keeps every key the color-only report had (`palette`, `achromatic`,
`counts`, `note`, `validation`, `report`, `structure`) so existing callers keep
working, and adds `chart`, `findings`, `severity_counts`, `checks_run`,
`checks_skipped`, `color` and `sections`.
"""

from __future__ import annotations

from typing import Any

from . import color as C, extract as X, honesty as H, structure as St


def analyze_markup(markup: str, *, mode: str = "light", surface: str | None = None,
                   pairs: str = "all") -> dict[str, Any]:
    crit = H.critique_svg(markup)
    ex = X.extract(markup, surface=surface)
    out: dict[str, Any] = {
        "sections": ["findings", "color"],
        "chart": crit["chart"],
        "findings": crit["findings"],
        "severity_counts": crit["severity_counts"],
        "checks_run": crit["checks_run"],
        "checks_skipped": crit["checks_skipped"],
    }
    out.update(ex.to_dict())
    color: dict[str, Any] = {"palette": ex.palette, "achromatic": ex.achromatic, "ok": None}
    if ex.palette:
        r = C.validate_categorical(ex.palette, mode=mode, surface=surface, pairs=pairs)
        out["validation"] = r.to_dict()
        out["report"] = C.format_report(r)
        color["ok"] = r.ok
    out["structure"] = St.lint_svg(markup, surface=surface)["findings"]
    color["structure"] = out["structure"]
    if color["ok"] is None:
        color["summary"] = "no chromatic data colors found"
    else:
        color["summary"] = ("palette passes the colorblind/contrast checks" if color["ok"]
                            else "palette has a FAIL in the color checks")
        if out["structure"]:
            color["summary"] += "; " + ", ".join(f["check"] for f in out["structure"])
    out["color"] = color
    return out


def format_report(rep: dict[str, Any], *, show_info: bool = True) -> str:
    lines = [H.format_critique(rep, show_info=show_info), "", "COLOR"]
    lines.append(f"  data palette ({len(rep['palette'])}): {', '.join(rep['palette']) or '—'}")
    if rep.get("achromatic"):
        lines.append(f"  chrome/gray ({len(rep['achromatic'])}): {', '.join(rep['achromatic'])}")
    if rep.get("report"):
        lines.append("")
        lines += ["  " + ln if ln else "" for ln in rep["report"].splitlines()]
    else:
        lines.append("  no chromatic data colors found — is this a chart SVG/HTML?")
    if rep.get("structure"):
        lines.append("")
        lines.append("  text and color:")
        lines += ["  " + ln for ln in St.format_findings(rep["structure"]).splitlines()]
    return "\n".join(lines)
