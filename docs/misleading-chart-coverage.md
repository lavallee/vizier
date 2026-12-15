# Misleading-chart coverage of `vizier analyze`

What `vizier analyze chart.svg` (and the MCP tool `analyze_artifact`) catches
from two published taxonomies of misleading charts, and how. The checks live in
`src/vizier/analyze/honesty.py`. They read geometry, text and structure back
out of the SVG with no model and no network.

- **Deterministic**: caught from SVG geometry whenever the chart has the parts
  the check reads (a numeric axis, or values in labels or tooltips).
- **Partial**: caught for the common construction only. The note says what is
  missed.
- **Not**: the SVG alone can't show it (it needs the underlying data or the
  intent), or no check exists yet.

Taxonomies:

- Misviz, 12 types: Tonglet, Zimny, Tuytelaars, Gurevych, *Is this chart lying
  to me? Automating the detection of misleading visualizations*,
  arXiv:2508.21675.
- Misleading ChartQA, 21 types: *Unmasking Deceptive Visuals: Benchmarking
  Multimodal Large Language Models on Misleading Chart Question Answering*,
  arXiv:2503.18172, Table 2. "Lack of labeling" and "Mismatched encoding" are
  parent types with two children each. They are listed as four rows here to
  make 21.

## Misviz (12)

| Misviz type | vizier check id(s) | Coverage | Notes |
|---|---|---|---|
| Misrepresentation | `value-size-mismatch`, `truncated-baseline` (label-based), `radius-encodes-value` | Partial | Needs the values printed on the marks or in `<title>` tooltips. Bar lengths and bubble radii are fit against them. |
| 3D | `three-d-effect`, `decorative-effects` | Partial | Elliptical pies, skew transforms, and slanted faces attached to bars. 3D drawn as a single raster or as unusual geometry is missed. |
| Truncated axis | `truncated-baseline` (bars, filled areas), `line-baseline-nonzero` (info) | Deterministic | Bars and areas only. A non-zero line axis is reported as info, because it is fine for lines. Includes the Tufte lie factor. |
| Inappropriate use of pie chart | `pie-not-whole`, `too-many-slices` | Partial | Slice angles short of or over 360°, or % labels that don't sum to 100. It can't tell that the categories aren't parts of a whole when they do sum to 100. |
| Inconsistent binning size | `inconsistent-binning` | Partial | Range labels ("0–10", "20–50") or touching histogram bars of unequal width. Bins described only in prose are missed. |
| Discretized continuous variable | — | Not | Needs the data. |
| Inconsistent tick intervals | `inconsistent-tick-intervals`, `rounded-tick-labels`, `uneven-time-categories`, `irregular-tick-steps` (low) | Deterministic | Tick values against pixel positions: linear, log or neither. Also flags labels rounded so the steps look uneven, and evenly spaced bars standing for uneven years. |
| Dual axis | `dual-axes` | Deterministic | Two vertical number columns on opposite sides with different value-per-pixel mappings. A mirrored copy of the same scale is not flagged. |
| Inappropriate use of line chart | `line-on-categories` | Partial | A line whose vertices sit over nominal category labels. Other misuse is missed. |
| Inappropriate item order | `item-order`, `unsorted-bars` (low) | Partial | Years out of sequence on bar categories, and unsorted nominal bars. Months or other ordinal labels out of order are not checked. |
| Inverted axis | `inverted-axis` | Deterministic | A vertical value axis that grows downward (low severity if a "rank" label explains it), or a horizontal axis or time running right to left. |
| Inappropriate axis range | `axis-range-too-wide`, `truncated-baseline` | Partial | Data filling under 20% of a line or scatter axis (too wide), and truncated bars (too narrow). Ranges that are "too narrow" for a line are a judgment call and are not flagged. |

## Misleading ChartQA (21)

| Category | Type | vizier check id(s) | Coverage |
|---|---|---|---|
| Manipulated scale | Misuse of cumulative relationship | — | Not |
| Manipulated scale | Small size | `text-too-small` | Partial (text under 9px only; small marks are not checked) |
| Manipulated scale | Dual axes | `dual-axes` | Deterministic |
| Manipulated scale | Exceeding the canvas | `marks-outside-canvas` | Partial (marks beyond the viewBox; marks beyond the axis range are not checked) |
| Manipulated scale | Unconventional scale directions | `inverted-axis` | Deterministic |
| Manipulated scale | Inappropriate scale range | `truncated-baseline`, `axis-range-too-wide` | Partial |
| Manipulated scale | Inappropriate scale functions | `inconsistent-tick-intervals`, `bars-on-log-scale`, `log-scale` (info) | Partial (linear vs log vs neither; other transforms read as "neither") |
| Manipulated annotation | Deceptive labeling | `rounded-tick-labels`, `pie-not-whole` (labels), `value-size-mismatch` | Partial (numeric labels only; misleading words are not checked) |
| Manipulated annotation | Lack of labeling: legend | `unlabeled-series`, `legend-lookup` | Deterministic (for colored series) |
| Manipulated annotation | Lack of labeling: scales | `no-value-scale`, `missing-axis-title` | Partial (unit detection is heuristic; a subtitle is assumed to state the unit) |
| Manipulated annotation | Inappropriate aggregation | — | Not |
| Manipulated visual encoding | Dual encoding | — | Not |
| Manipulated visual encoding | Data-visual disproportion | `truncated-baseline` (lie factor), `value-size-mismatch`, `radius-encodes-value`, `three-d-effect` | Partial |
| Manipulated visual encoding | Mismatched encoding: continuous | — | Not in `analyze`, which validates extracted colors as a categorical palette. `show` checks its own ramps as ordinal. |
| Manipulated visual encoding | Mismatched encoding: categorical | `line-on-categories` | Partial |
| Manipulated data | Cherry picking | `time-window` (info) | Not caught. The info note names the window shown, but the SVG can't show what was left out. |
| Manipulated data | Missing data | — | Not (`show` marks gaps and suppressed values when it draws) |
| Manipulated data | Overplotting | `overplotting` | Deterministic (circle marks) |
| Manipulated data | Inappropriate order | `item-order`, `unsorted-bars` | Partial |
| Manipulated data | Missing normalization | — | Not (`show` raises `rate-without-denominator` from the table) |
| Manipulated data | Concealed uncertainty | — | Not |

## Clarity and junk checks outside both taxonomies

`missing-title`, `missing-source`, `too-many-series` (spaghetti, 8 or more
lines, or 8 or more bar colors), `aspect-steep` / `aspect-flat` (banking to
45°, median segment angle), `overlapping-labels`, `heavy-gridlines`,
`plot-border`, `colored-background`. Color (colorblind ΔE, contrast, and text
in series colors) is its own section of the report.

## How it is tested

`tests/fixtures/critique/` holds 49 generated SVGs (`make_fixtures.py`). There
is one flaw family per chart, each on an otherwise complete chart, plus 12
clean controls. The controls include a d3-style chart, a Vega-style chart and
a chart whose text is drawn as outlines. `expected.json` lists the checks each
fixture should fire. `tests/test_honesty.py` asserts the fired set (above
info) equals the expected set for every fixture. It also asserts that
`vizier show` output for `examples/rent-trends.csv` carries no high-severity
finding across five option variants.

These are synthetic fixtures written alongside the checks. Perfect precision on
them shows the checks do what they claim on these constructions. It is not a
measured precision on real-world charts. Scoring `analyze` on the Misviz
benchmark is the next step.
