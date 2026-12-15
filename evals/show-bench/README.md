# show-bench

A deterministic benchmark for `vizier show` (table + optional claim → ranked,
drawn charts with honesty notes) and `vizier explore`. It tells you whether a
change to vizier made the output better, case by case and dimension by
dimension. No model and no network are needed. The vision-model judge is
optional and secondary.

## Run it

```bash
uv sync
uv run python evals/show-bench/run.py                         # all 35 cases, ~15 s
uv run python evals/show-bench/run.py --compare evals/show-bench/results/baseline-2026-12-14.json
uv run python evals/show-bench/run.py --cases co2-trend,gdp-per-capita-ranking --keep --work /tmp/sb
uv run python evals/show-bench/run.py --label my-branch       # writes results/my-branch.{md,json}
uv run python evals/show-bench/run.py --vizier "/other/venv/bin/vizier"
uv run pytest -q tests/test_show_bench.py                     # smoke test: 3 cases + scorer unit tests
```

The runner shells out to the `vizier` CLI and never imports vizier, so it
measures whatever version is installed. It uses the `vizier` beside the
running Python if there is one, else the first one on `PATH`, else
`--vizier`. The scorecard records the version, path and git commit it ran.
For each case it runs
`vizier show data.csv --for "<claim>" --format spec --out DIR`, which writes
the full `spec.json`, every SVG and `index.html`. Explore cases also run
`vizier explore data.csv --out DIR --json`. `--keep` keeps those outputs for
inspection.

### Optional vision judge

`--judge` renders the top chart to PNG with `rsvg-convert` and asks a vision
model, through somm, for 1–5 scores on form fit, claim legibility,
labels/units, honesty and overall. somm is in the `critique` extra, not the
base environment:

```bash
uv run --with "somm==0.31.1" python evals/show-bench/run.py --judge     # or: uv sync --extra critique
```

If somm or `rsvg-convert` is missing, the judge is skipped and the scorecard
says why. The call waits up to 120 s for a cooling provider. Treat the judge
as a second opinion. In the first trial it gave `labels_units` 5/5 to a chart
whose axis reads `co2_ppm`.

## Read it

`results/<label>.md` is the scorecard and `results/<label>.json` holds the
same numbers per case, with the evidence string behind each score
(`detail`).

- **Headline**: the mean of the dimension means for the dimensions that judge
  quality. It leaves out the hygiene checks (crash, SVG, HTML, explore-ok),
  because those should simply stay at 1.00.
- **By dimension**: `n` is how many cases the dimension applies to. A
  dimension applies only where the case's gold states an expectation.
- **Per case**: 1 means pass, 0 means fail, a fraction is the share of
  required notes found, and `.` means not applicable.
- **Worst cases**: every failing dimension, with what the scorer saw.

| dimension | passes when |
|---|---|
| `no_crash` | show exits 0 and writes a parseable spec |
| `top1_form` | the first-ranked option's form (or `form:variant`) is in the gold `top1` list |
| `top3_form` | one of the three drawn options is acceptable |
| `emphasis` | the claim's entity is singled out (see below) |
| `verification` | vizier states the claim is TRUE/FALSE, and that matches the gold verdict |
| `transform` | a needed transform is applied (index, percent-change, difference, share) |
| `transform_restraint` | where raw values serve, no transform is applied (not in the headline) |
| `units` | an expected unit token is on the value axis label or ticks. A unit that only appears inside a raw column name (`co2_ppm`) does not count |
| `humanized` | the figure has axis labels and neither they nor the title show snake_case or raw column names. For sentences and tiles, the text is checked instead |
| `honesty_notes` | the fraction of the gold's note alias-groups matched in the top option's notes, top-level note lists, or an alternative's `needs` |
| `svg_wellformed`, `html_written` | every SVG parses; `index.html` is complete |
| `explore_ok`, `explore_kinds`, `explore_notes` | explore runs, draws the expected view kinds, and carries the expected notes |

### Fields that don't exist yet

Some dimensions measure features that are still being built: claim
verification, emphasis, transforms and humanized labels. The scorer probes
for them by several plausible names, so a new branch gets credit without a
scorer change. Anything absent scores 0, never a crash.

- **Verdict**: any key named `verification`, `claim_check`,
  `claim_verification`, `verdict`, `claim_verdict`, `supported`, `holds`,
  `claim_status` … in the chosen option or the spec. Its value can be a
  bool, a string (`supported`, `contradicted`, `refuted`, `partly` …) or a
  dict with `verdict`/`status`/`result`. A note whose `check` contains
  `claim` also counts.
- **Emphasis** passes on any one of these:
  - a key such as `emphasis`, `highlight` or `focus` naming the entity;
  - an SVG element with class `emph`/`highlight`/`focus`/`callout`, or a
    `data-emphasis` attribute, naming the entity;
  - the `colors` map giving the entity a hue while at least 75% of the other
    series are gray;
  - an annotation keyed on the entity.
- **Transform**: keys `transform`/`transforms`/`value_transform` …, a role
  such as `__share__`, or the axis label or subtitle wording ("% change",
  "index, 2019 = 100", "share of", "difference").

If your branch emits one of these under another name, add the name to the
matching `*_KEYS` set in `run.py` and say so in the PR. A name change on its
own should not move the score.

## The cases

`cases/<id>/data.csv` + `cases/<id>/case.json`. There are 35 cases across
these claim types: growth rate, ranking, gap, trend, composition, distribution,
relationship, outlier, single number, geographic without geometry, and
explore (no claim). Seven claims are false on their data. The tables are
synthetic, shaped like real public datasets: BLS, CPI, ACS, CDC WONDER,
BRFSS, EIA, NOAA, county returns, polling averages and budget books. They
include messy realities:

- `*`, `<5`, `Not Available` and `-999` cells;
- DD/MM/YYYY dates, `January 2020` dates and US M/D/YYYY dates;
- wide layouts, with years or responses as columns;
- long and many category names;
- percent and currency strings, and 0–1 proportions;
- zero-padded FIPS codes, and a subgroup with n=38.

The cases are generated by `build_cases.py`, which is seeded, so output is
reproducible. That script computes each claim's verdict from the rows it
writes and refuses to build if the computed verdict disagrees with the gold.
`verdict_evidence` in each `case.json` shows the numbers. To add or change a
case, edit `build_cases.py` and run it. The smoke test runs
`build_cases.py --check` and fails if the checked-in files are stale.

Gold for `top1` lists every form a careful designer would accept. It is
deliberately generous, so a pass means "not wrong", not "the one best form".
Tighten it once vizier clears it routinely.

## Baseline

`results/baseline-2026-12-14.{md,json}` is main at 5c0204b (vizier 0.4.1),
headline 0.46. Compare new branches against it with `--compare`.
