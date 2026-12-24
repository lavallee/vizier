# Changelog

All notable changes to vizier are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and vizier adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). See
[RELEASING.md](RELEASING.md) for the release process.

## [Unreleased]

### Documentation
- README credits the source of the leak guard, beside the influences already listed.

## [0.5.2] — 2026-12-16

### Fixed
- **Read-only corpus DB safety:** `vizier doctor` and all corpus read queries (`search`, `recommend-form`, `guide`, `stats`) now open existing SQLite DBs read-only (`PRAGMA query_only = ON`) with `mode=ro&immutable=1` fallback for WAL-mode DBs on read-only filesystems, closing connections cleanly on `BaseException` and never mutating disk during `doctor`.
- **Playground bridge temp-dir isolation:** Replaced the hardcoded `/tmp/vizier-playground` global path in `docs/playground/py/playground_bridge.py` with per-call `tempfile.TemporaryDirectory(prefix="vizier-playground-")` so calls respect `TMPDIR`, run safely under concurrency, and always clean up while preserving Pyodide import isolation.
- **Docs & Artoo compliance:** Removed inline GTM scripts from `docs/{index,methodology,playground}.html` (added post-verify `scripts/inject_analytics.py`), fixed all `docs/reader/` `artoo doctor` errors/warnings (`1/1 artifacts clean`, 0 errors, 0 warnings), synced `vega-lite` into `llms.txt`/`docs/llms.txt`, and expanded `tests/test_cli_surface.py`.

## [0.5.1] — 2026-12-15

### Changed
- **The browser playground runs the real vizier.** `docs/playground.html` loads
  vizier's own wheel in Pyodide (in a worker) and runs `show`, `explore`,
  `analyze` and `review-spec` on a pasted table, claim, SVG or Vega-Lite spec —
  one engine, no hand-ported checks. It replaces the color-vision-centered demo.
  `scripts/build_playground.sh` rebuilds the vendored wheel; four imports were made
  lazy so the show/explore/analyze path needs only the standard library,
  python-frontmatter and PyYAML.

### Fixed
- **The "A sentence" option no longer splices series together.** On a table with a
  series column (`examples/rent-trends.csv`) it wrote "rose from $1,290 in 2019 to
  $2,640 in 2024": Northside's start and Downtown's end. The sentence now describes
  one series at a time on its own numbers — the claimed series, or without a claim
  the leader and the last — with its rank in the latest period ("In Downtown, the
  highest of 4 districts in 2024, median rent rose from $1,850 in 2019 to $2,640 in
  2024, up $790 (43%)"). Rows that share a period with nothing to tell them apart
  are averaged, and the sentence says so. A range sentence names each row by enough
  of its keys to identify it.
- **Questions are answered over the dimension they ask about.** "Which district had
  the highest rent in 2024?" answered about years ("2024 has the highest median
  rent, $1,888"); it now answers "Downtown has the highest median rent in 2024,
  $2,640 (1st of 4 districts; next: Midtown, $2,030)". The claim parse carries
  `answer_dim`: "which/what <dimension>", "where" (the geography) and "when" (the
  time column). A year in the question filters the rows: "in 2024" is the whole
  year (a total or an average of monthly rows), "since 2020" and "between 2020 and
  2022" rank the total (counts) or the average (levels) over the period, labelled
  as such. Values named outside the asked dimension filter too ("When was
  Downtown's rent highest?"). A value that summarizes several rows says so ("the
  median across 4 districts").
- **Compound trend claims are checked part by part.** "Overdose deaths in Franklin
  County rose through 2022 and fell in 2023" was read as one change from Jan 2022
  to Jan 2023 and came out not supported (show-bench `overdose-suppressed`). Each
  part now gets its own direction and period, monthly rows are compared as annual
  totals (or averages) when the claim talks in years, and every part is reported:
  505 in 2020 to 653 in 2022, then 629 in 2023 — supported. A year with
  suppressed months has a total that is only a floor; a part that depends on it is
  "can't tell" unless the floor already decides it. show-bench headline 0.973 →
  0.976.

## [0.5.0] — 2026-12-15

The release that recenters vizier on its job — explore a table, show a finding,
judge the result — and makes `show` claim-aware. On `evals/show-bench` (35 cases,
7 with false claims) the headline score goes from 0.46 (0.4.1) to 0.97.

### Added
- **Claim-aware `vizier show TABLE --for "CLAIM"`** (`show/claim.py`, `show/verify.py`).
  The claim is parsed (growth, ranking, gap, trend, share, relationship, outlier,
  spread, peak, single number) and checked against the rows: supported, not
  supported, or can't tell — always with the numbers. A claim the rows don't bear
  out is never used as a title; the figure says so above a neutral title and shows
  what the rows do say. The claim decides the drawing: the claimed series or bar in
  the accent with the rest muted, a one-line callout on it, growth as percent change
  (or percentage points), a gap as a difference on a zero baseline, a ranking as
  sorted bars that keep the claimed bar. Small samples get n and a margin of error.
  Labels are humanized and units inferred. `--format spec` carries `claim_parse`,
  `verification`, `emphasis` and the transform.
- **`vizier analyze` is a journalism-grade honesty critic.** 38 deterministic checks
  read from the SVG's geometry and text (`analyze/scene.py`, `honesty.py`,
  `report.py`): truncated bar/area baselines with a lie factor, dual axes, inverted
  axes, uneven ticks, inconsistent binning, unsorted bars, pies that don't sum,
  3D effects, radius-encoded values, banking, overplotting, missing titles, units
  and sources, unlabeled series, overlapping and tiny text, chart junk. Findings are
  ranked by severity, each with evidence, why it matters and a fix concrete enough
  for a model to apply; color is its own section at the end. New `--json`,
  `--no-info`; `vizier critique --svg`. Coverage against the Misviz and Misleading
  ChartQA taxonomies: `docs/misleading-chart-coverage.md`. `show` runs the checks
  on every figure it draws.
- **`evals/show-bench`**: a deterministic benchmark for `show` and `explore` —
  35 cases, 15 dimensions, `--compare` against an earlier run, optional VLM judge.
- **`docs/landscape-2026-12.md`**: a sourced gap analysis against the late-2026
  state of the art in AI-assisted visualization.
- **`examples/build_hero.py`** regenerates the README/site hero from real `show`
  and `explore` output.
- **`vizier review-spec` / MCP `review_chart_spec`: a graphics desk for
  agent-made charts.** Deterministic, spec-level review of a Vega-Lite spec
  (Altair's `to_dict()` included): wrong form for the data, bars/areas off
  zero, dual axes, missing titles/axis titles/units, unsorted bars, too many
  colored series, categorical or rainbow color on ordered data, legend where
  direct labels would do, ambiguous aggregation, dates typed nominal,
  unlabelled log scales. Each finding carries an RFC 6902 JSON Patch; the
  result (`vizier/spec-review/v1`) also has the fully patched spec and, when
  the form is wrong, the forms vizier's ranker would draw instead. A
  stdlib JSON Patch applier ships as `vizier.jsonpatch`.
- **`vizier show --format vega-lite`** emits a Vega-Lite v5 spec per drawn
  chart (inline data; titles, units, zero-baseline policy, end-of-line
  labels, muted grid, validated colors, source and notes as a caption). The
  test suite validates the output against the vendored Vega-Lite v5 schema
  and checks it reviews clean. MCP `show` takes `include_vega_lite`.

### Changed
- **Positioning.** The README, site, llms.txt, roster and MCP instructions lead with
  explore and show; color is the last step and is handled, not the pitch.
  `tests/test_positioning.py` fails if a front door leads with color-vision checks.
- **Loading normalises tables by default** (behavior change): period-in-columns
  tables (`2019…`, `FY2020…`, `2020Q1…`) are melted to long form and day-first
  slashed dates rewritten to ISO, recorded in `spec.source.reshape` and the notes.
  `load_table(..., tidy=False)` keeps the old behavior.

### Fixed — `vizier show` profiling (found by `evals/show-bench`)
- Inline missing and suppressed tokens (`*`, `<5`, `(D)`, `Not Available`, `—` …) no
  longer turn a numeric column into a label: missing tokens become gaps, suppression
  tokens become gaps with a `suppressed` state, so the suppressed-values note fires and
  lines break instead of dropping to zero. `..` is read as missing (World Bank, UN,
  OECD, Eurostat, ABS and StatCan use it for "not available").
- Dates `January 2020`, `Jan 2020`, `2020Q1`, `Q1 2020`, `FY2021`, `15 March 2020` and
  day-first `15/03/2020` columns (disambiguated from the column's values) are time.
- Country, state and county name columns are categories (geography role kept), so with
  no outlines a one-row-per-place table ranks as sorted bars, not a histogram.
- Range labels (`18-29`, `65+`, `$50k–$75k`, `<18`) are ordered categories, kept in
  their natural order on bars, dots, strips and heatmaps.
- Period-named columns (`2019`…, `FY2020`…, `2020Q1`…) are melted to long form; the
  reshape is in `spec.source.reshape` and the profile notes. Headers with one
  measure stem (`homicides_2022`, `homicides_2023`) melt too, and the values take the
  stem's name; fiscal periods stay `FY2020` on axes, sentences and verdicts. When nothing
  names the melted values, a claim's word for them ("Defense *spending* grew") becomes the
  label, and a note says so. This is the only wide-layout path: claim checks and claim
  views read the melted table (the separate year-column verifier and years view are gone).
- Claim views derived from the rows (percent change, gap over time, share over time) keep
  suppressed and missing periods as gaps instead of joining the line across them, and
  carry the suppressed-values note; stacked areas break at a withheld layer instead of
  stacking it as zero.
- Small multiples: panel titles count as series labels for the `unlabeled-series` check
  (panels are `<g class="vz-panel">` with a `vz-panel-title`), so an accent-plus-grey
  claim emphasis isn't reported as unlabeled series.
- 26–60 named rows with one number each rank sorted top-15 bars (with the
  "top 15 of N; full list in the table" note) and a dot plot above the histogram.

## [0.4.1] — 2026-12-12

### Added
- **Before/After Critique & Repair proof & static Critique Playground:**
  visual before/after critique proof SVG and interactive static critique
  playground showcasing `vizier` chart diagnosis and repair.
- **DevEx polish:** root `llms.txt`, `vizier --version` flag and CLI help
  improvements, runnable `examples/run.sh`, and MCP server tool sync.

## [0.4.0] — 2026-11-23

### Changed — the stance
- **vizier now shows people how to visualize their data, instead of deciding
  whether they should.** A request to see data is treated as a good request:
  vizier ranks the ways to show it, draws the best ones, states the
  trade-offs, and — when a sentence, a stat tile or a table would serve the
  reader better — says so *and provides it*, beside any chart it can draw. It
  no longer answers with a refusal. Rendering is now a goal; being a general
  charting library is the non-goal. `VISION.md`, `PRINCIPLES.md`, the README,
  the `chart-design` skill, the plugin manifests and the roster are rewritten
  to match; the taste (strong defaults, honest warnings) stays.
- Derisive wording softened where it was tone rather than substance: the
  skill's "'See the data' is not a job — it's a request for a table", the
  gate's "Be strict — the prose alone is often enough", "Is it even a chart?"
  in the dataviz-method rubric, "one lonely bar" in the bar-chart pattern,
  and "Essays without a question are decoration" in the Pudding critique lens.

### Added
- **`vizier explore <table.csv|.json>`** — exploration as a first-class
  purpose: "what is in this table?", before there is a claim. Also an MCP
  tool (`explore`) and `vizier.show.explore.explore`. Draws a contact sheet
  of small static views — a field sheet with oddities (round-number spikes,
  long tails, dominant values, impossible values, likely missing-value
  codes), missingness by field and by group, relationships ranked by
  Spearman's ρ with a leverage check and a view conditioned on the likeliest
  confounder (partial rank correlation, shared-scale panels), breakdowns
  ranked by Kruskal–Wallis ε², trends, and an outliers table — and writes
  `index.html`, the SVGs and `explore.json` (`vizier/explore/v1`). Its
  honesty is built in as notes: comparisons examined are counted, n is given
  beside every statistic, rankings are withheld (not hidden) under n=10 for
  pairs and n=5 for groups, associations that rest on a handful of rows are
  marked, nothing is called a cause, and small multiples share scales.
  `--focus`, `--by`, `--where` and `--view ID` (redraw one view larger). Each
  view carries `show_args` for `vizier show`: look first; then show.
- **`vizier show <table.csv|.json>`** — the new front door, also an MCP tool
  (`show`) and a library call (`vizier.show.show`). Deterministic, no model,
  no network:
  - profiles the table (types, date granularity, cardinality, geography hints
    — FIPS, ZIP/ZCTA, ISO codes, state names, lat/lon — identifiers, ranges,
    missingness), reading a Frictionless `datapackage.json` beside it for
    titles, units, descriptions and `missingValues`, and `<field>__state`
    columns that mark values suppressed or not collected;
  - ranks forms from the pattern corpus plus sentence / stat tile / table,
    each with what it shows well, what it hides and its common mistakes;
  - draws the top options from the real rows as self-contained SVG and an
    offline HTML page (no scripts, no network): bar (grouped, stacked, top-N,
    median), line (gaps for missing), stacked area, scatter, dot, strip,
    histogram, slope, small multiples, heatmap, choropleth (GeoJSON or an SVG
    path column; otherwise it says what's needed) and stat tile. Suppressed
    and missing values are drawn as gaps or marked — never as zero;
  - puts the words on the figure: a claim from `--for` becomes the title (a
    question becomes the subtitle), axis labels carry units, a source line,
    `--annotate KEY=TEXT` slots, and `--caveats FILE` notes;
  - attaches honesty notes — axis not at zero, dual axis (never drawn), too
    many series, small sample, rate without a denominator, suppressed and
    missing values, correlation-not-cause, area weight on maps — each with
    what could be misread and the fix, applied where mechanical;
  - runs vizier's own `analyze` color and structure checks on every SVG it
    draws and reports the result;
  - `--format datawrapper` builds the chart through Datawrapper's v3 API when
    `DATAWRAPPER_API_TOKEN` is set (unpublished draft by default, `--publish`
    to publish), and prints the exact requests otherwise. Tested against a
    fake server only;
  - `--format spec` prints a neutral `vizier/show-spec/v1` JSON (chosen form,
    field roles, colors, words, notes, alternatives) for other tools.
- `python -m vizier.gate <bundle>` now actually runs (it was documented but
  `gate.py` had no entry point), and exits 1 when a decision fails.

### Changed — behaviour
- **Palette and ramp requests that can't be met no longer error.**
  `suggest_palette(n)` past the validated ceiling returns the largest palette
  that passes, with `met: false`, `requested`, and `advice` (fold the tail
  into "Other", small multiples, direct labels); a theme with no variant for
  the mode falls back to the default theme and says so. `suggest_ramp` returns
  the longest ramp the hue holds, with `met: false` and `advice`. Returned
  colors are still always valid. Malformed requests (n < 1, an unknown theme
  or hue name) still raise. The CLI prints the advice on stderr and exits 0;
  the MCP `suggest_palette` accepts `n` up to 64.
- **Gate output shape (`vizier/gate-decision/v2`).** `Decision` gains
  `status` (`ok` / `no_candidates` / `error`), `error`, `raw_response` and an
  `ok` flag; each `ChartVerdict` gains `improve` (kept: how to make it
  better), `instead` (dropped: `{form, why, how}` — what to show in its
  place) and `instead_source` (`model` or `default`). A model reply that
  can't be parsed is now `status: "error"` with `needs_charts: null` — it
  used to be reported as `needs_charts: false`, indistinguishable from a real
  "no charts". Existing field names are unchanged. The prompt now asks for an
  alternative for every dropped candidate and an improvement for every kept
  one. `somm` is imported only when the gate makes a call.
- `recommend_form` notes now offer the stat tile or table alongside the chart
  forms rather than as "not a chart"; "distributed" now routes to the
  Distribution family.

## [0.3.1] — 2026-08-11

### Fixed
- **An upgraded install kept serving the corpus of the version before it.** The
  index is a cache, and for a packaged install it lives in
  `~/.cache/vizier/corpus.db` — which outlives the package that filled it. The
  auto-build only ran when that index was *empty*, so upgrading to 0.3.0 left
  the renamed `weaver/*` rows in place, answering `list_principles` and
  `search` alongside the new `principles/*` ones. `vizier doctor` on a
  freshly-upgraded install showed the source that no longer exists.

  The index now records which vizier built it, and a read refreshes it whenever
  that differs from the running version. The rebuild already pruned rows whose
  files are gone; nothing was ever reaching it.

## [0.3.0] — 2026-08-11

### Changed
- **The `weaver` corpus source is now `principles`.** vizier's 41 house
  principles kept the name of the tool they were first written for; that tool
  is deprecated and its repo is private, so the public package, the site, and
  every `list_principles` / `lookup` response were naming something nobody
  outside could see — and the two public links to it 404'd.

  **Breaking for anyone addressing items by key:** `weaver/principle-x` is now
  `principles/principle-x`, `source="weaver"` filters become
  `source="principles"`, and the ingest module is `vizier.ingest.principles`.
  The principle bodies themselves are unchanged.

- **The companion project on the site and in the README is now
  [artoo](https://github.com/lavallee/artoo)**, which is public and current:
  artoo builds and ships the artifact — a self-contained HTML mini-site
  carrying the research behind the presentation — and vizier decides and judges
  the chart on it. This repo's own chart-forms guide is an artoo artifact.
  Where the old text described a renderer specifically, it now describes *any*
  renderer, which is what vizier actually supports.

- Eval ground-truth notes moved behind `$VIZIER_EVAL_NOTES_ROOT`
  (`ground_truth_source: house-notes`) instead of a hardcoded sibling repo, and
  `vizier ingest principles` reads `$VIZIER_PRINCIPLES_ROOT`. Neither ships;
  the already-ingested items are committed under `corpus/principles/`.

### Added
- `vizier patterns export` now warns when example links fail to resolve. The
  guide's example titles and URLs are transcluded from the *third-party* corpus,
  which isn't redistributed — so exporting from a machine that hasn't run
  `vizier ingest` silently stripped 112 of 117 links and still reported success.

## [0.2.1] — 2026-08-11

### Fixed
- **Upgrading from 0.1.0 left vizier reading an empty corpus.** 0.1.0 created
  an empty `corpus/` directory next to site-packages as a side effect of
  opening its index; that directory survives an upgrade, and 0.2.0's
  source-checkout detection accepted any directory that merely *existed*. An
  upgraded install therefore served nothing while the packaged corpus sat
  unused a directory away. Detection now asks whether the directory actually
  holds corpus items. An explicit `VIZIER_CORPUS_ROOT` is still honored even
  when empty, so `vizier ingest` can fill a fresh one.

  Fresh installs of 0.2.0 were unaffected; anyone who had run 0.1.0 was not.
  The install test now simulates the leftover directory.

## [0.2.0] — 2026-08-11

Ships vizier as a Claude Code plugin, and fixes the three defects that made a
plain `pip install datavizier` much less useful than the source checkout.

### Added
- **Claude Code plugin** (`.claude-plugin/`, `skills/`, `.mcp.json`). Two skills
  — `chart-design`, which fires before any chart code gets written and decides
  the form from the reader's question, and `chart-critique`, which judges a
  chart that already exists — plus vizier's MCP server, bundled and launched by
  `bin/vizier-mcp` (uses an installed `vizier`, falls back to `uvx`, and
  explains itself if neither is available). Install with
  `/plugin install vizier@lyra-forge`.
- **`vizier doctor`** — reports the corpus index, which optional extras are
  installed, which provider keys are visible, and what to run to fix each gap.
  `--json` for scripts; exits non-zero only when something is actually broken.
- **`vizier patterns show <id>`** — one chart form in full (when to use, when
  not, alternatives, common mistakes, reading checklist) at the CLI, matching
  what the `get_pattern` MCP tool already returned.
- **Install tests** (`tests/install/run.sh`) — provisions a sandboxed wheel
  install and asserts what a source checkout can't: the corpus travels in the
  wheel, the index self-builds, the MCP server completes a handshake, the plugin
  installs from a marketplace, and the optional paths explain themselves. Runs
  in CI as its own job.

### Fixed
- **The authored corpus now ships in the wheel.** It never had, so every
  `recommend-form`, `guide`, and `patterns` call on a `pip install` silently
  returned nothing — the corpus root resolved to a path outside site-packages.
  The 43 patterns, rubrics, FT-vocabulary parse, and house principles are
  packaged under `vizier/corpus/`; third-party sources remain unredistributed.
- **The index builds itself on first use**, into a per-user cache directory when
  the corpus is the packaged one (site-packages is often read-only, and is never
  the right home for user state). `VIZIER_DB_PATH` overrides it.
- **`vizier mcp` works on current MCP SDKs.** SDK 2.0 renamed
  `mcp.server.fastmcp.FastMCP` to `mcp.server.mcpserver.MCPServer`; the server
  now imports either, so it no longer dies on any install that didn't have the
  locked SDK version.
- **The critique path explains itself instead of tracebacking.** A missing
  `[critique]` extra, a missing provider key, a missing vision key, and bad
  image input are now messages naming the command that fixes them (exit 2).
- **`.env` is read from the working directory upward**, not from a repo-relative
  path that doesn't exist in an installed package.

### Changed
- Site and README lead with the plugin, and are rebalanced around the decision
  that actually matters — which form answers the reader's question, and whether
  the comparison is fair. Color is presented as what it is: the last five
  percent, handled in one command.
- Fixed a button-label contrast bug on the site: a bare `a:visited` rule
  outranked `.btn` on specificity, repainting button text in the accent color it
  sat on (1.00:1) once the link had been visited.

## [0.1.0] — 2026-07-11

First public release. Published to PyPI as **`datavizier`** (the bare `vizier`
name was already taken); the import package and CLI are both `vizier`.

### Added
- **Computable toolkit** (deterministic, no LLM, no keys): `validate`,
  `suggest-palette`, `suggest-ramp`, `ink`, `analyze`, and `recommend-form`.
  Every suggestion is validated before it's returned; unsatisfiable requests
  error rather than returning something that fails. Color math is a faithful
  port of the `dataviz` method's validator (Machado-2009 CVD transforms, OKLCH
  lightness/chroma, WCAG contrast).
- **Chart-pattern library**: 43 chart-form patterns across the nine FT Visual
  Vocabulary families, each with when-to-use / when-not / alternatives /
  common-mistakes / reading-checklist, queryable via BM25.
- **Corpus-backed critique** (optional `[critique]` extra): retrieval-augmented
  judgment of a chart against a corpus of critical writing, routed through
  `somm`.
- **MCP server** (`vizier mcp`): 16 tools exposing the toolkit and corpus query.
- **Chart-forms guide** (`docs/reader/`): a self-contained static reader
  rendering the whole pattern library with live d3 demos — no build step, its
  own vendored d3 and design tokens.
- **GitHub Pages site** (`docs/`): landing page leading with the journalistic
  generate-and-critique story, plus the guide.
- `INFLUENCES.md` describing the families of source vizier emulates and the
  philosophy of distilling broad expert taste into a determination.
- Minimal CI (`.github/workflows/ci.yml`): `ruff` + `pytest` on Python
  3.12–3.13; `RELEASING.md` release checklist.

### Changed
- Framing now leads with **building journalistic data visualizations —
  generating and critiquing**; colorblind-safe color is one supporting
  capability, not the front door.
- The corpus fetcher is pluggable via a generic plug point (`$VIZIER_FETCHER`
  or a `FETCHER` callable) with an httpx default — no proprietary fetcher named
  in the source or required for open-source use.
- `[critique]` pins `somm>=0.7` / `somm-core>=0.7` (both on PyPI).

### Removed
- `SOURCES.md` (heavy with internal sourcing detail); replaced by the lighter,
  public `INFLUENCES.md`.
