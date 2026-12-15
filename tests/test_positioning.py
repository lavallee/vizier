"""Guard the front doors against drifting into a color-checker pitch.

vizier's purpose is exploring a table and showing a finding, drawn from the real
rows with honesty notes, plus a critic of the result (see PRINCIPLES.md, "Lead
with the job, not the easiest number"). Color validation is one capability among
many. Color math is the most computable part, so demo and launch passes keep
drifting toward it; these checks fail if a front door leads with it again.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
COLOR_HEADLINE = re.compile(r"cvd|colou?r[- ]?blind|colou?r[- ]vision|machado|deutan|protan|tritan", re.I)


def _readme_front() -> str:
    text = (REPO / "README.md").read_text(encoding="utf-8")
    return text.split("\n## ", 1)[0]


def _site_head_and_hero() -> str:
    html = (REPO / "docs" / "index.html").read_text(encoding="utf-8")
    head = html.split("</head>", 1)[0]
    metas = " ".join(re.findall(r"<title>.*?</title>|<meta[^>]*>", head, re.S))
    hero = html.split('<section class="adm-hero">', 1)[1].split("</section>", 1)[0]
    return metas + "\n" + hero


def _front_doors() -> dict[str, str]:
    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    roster = tomllib.loads((REPO / "roster.toml").read_text(encoding="utf-8"))
    llms = (REPO / "llms.txt").read_text(encoding="utf-8")
    return {
        "README.md (before the first section)": _readme_front(),
        "docs/index.html (meta + hero)": _site_head_and_hero(),
        "pyproject.toml description": pyproject["project"]["description"],
        "roster.toml app description": roster["app"]["description"],
        "llms.txt summary": llms.split("\n\n", 2)[1],
    }


def test_front_doors_do_not_lead_with_color_vision():
    offenders = {name: COLOR_HEADLINE.findall(text) for name, text in _front_doors().items()}
    offenders = {k: v for k, v in offenders.items() if v}
    assert not offenders, (
        "A front door leads with color-vision checks; vizier's job is explore/show "
        f"(PRINCIPLES.md: 'Lead with the job'). Found: {offenders}"
    )


def test_front_doors_name_the_core_job():
    for name in ("README.md (before the first section)", "docs/index.html (meta + hero)"):
        text = _front_doors()[name]
        assert "show" in text and "explore" in text, f"{name} must show `explore` and `show`"


def test_hero_is_generated_from_real_output():
    hero = (REPO / "docs" / "vizier-hero.svg").read_text(encoding="utf-8")
    assert "vizier show" in hero and "vizier explore" in hero
    assert not COLOR_HEADLINE.search(hero)
