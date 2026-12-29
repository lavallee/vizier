# Releasing vizier

This checklist is the canonical release path. If anything here is wrong or
missing, fix this file *first*, then run the release. It follows the same
conventions as the sibling `somm` package so the two release the same way.

## Versioning

vizier follows [semantic versioning](https://semver.org). The version lives in
**four** places that move in lockstep (`tests/test_plugin.py` fails if either
plugin manifest falls behind):

- `pyproject.toml` → `version`
- `src/vizier/__init__.py` → `__version__`
- `.claude-plugin/plugin.json` → `version`
- `.codex-plugin/plugin.json` → `version`

Bump rules:

- **Patch (0.1.0 → 0.1.1)** — bug fixes, doc updates, corpus refreshes, new
  chart patterns or rubrics. No change to the CLI/MCP/library surface.
- **Minor (0.1.1 → 0.2.0)** — new backward-compatible surface: a new CLI
  command, MCP tool, analyze/critique capability, or a new optional extra.
- **Major (0.x → 1.0)** — breaking changes to the CLI flags, MCP tool
  signatures, the `vizier/chart-spec` schema, or the computable thresholds.

The color-math thresholds (`src/vizier/analyze/color.py`) are a faithful port of
the `dataviz` method's validator. Treat a threshold change as **breaking** — it
changes what vizier passes and suggests — and call it out explicitly in the
changelog.

## The checklist

1. **Tests, lint, and the install test pass locally.**
   ```bash
   uv run pytest -q
   uv run ruff check src/ tests/
   tests/install/run.sh --with-critique
   ```
   Any failure blocks the release. (These are also the CI gate — see
   `.github/workflows/ci.yml`.) The install test is the one that matters most
   at release time: it builds the wheel and checks what a *user* gets — the
   corpus riding along inside it, the index self-building, the MCP server
   answering a handshake, the Claude Code plugin installing from a marketplace,
   and the optional paths naming their own fix. A source checkout hides every
   one of those failures. Also perform the temporary Codex marketplace smoke
   documented in `tests/install/README.md` before publishing either catalog.

2. **Bump the version in all four places.**
   ```bash
   OLD=0.2.0; NEW=0.3.0
   sed -i "s/^version = \"$OLD\"/version = \"$NEW\"/" pyproject.toml
   sed -i "s/__version__ = \"$OLD\"/__version__ = \"$NEW\"/" src/vizier/__init__.py
   sed -i "s/\"version\": \"$OLD\"/\"version\": \"$NEW\"/" .claude-plugin/plugin.json
   sed -i "s/\"version\": \"$OLD\"/\"version\": \"$NEW\"/" .codex-plugin/plugin.json
   ```

   Then update the plugin's entries in the
   [marketplace](https://github.com/lyra-forge/marketplace). Both catalogs
   (`.claude-plugin/marketplace.json` and `.agents/plugins/marketplace.json`)
   **pin vizier to a full commit `sha`**, so every release needs a marketplace
   PR moving both pins to the release commit — otherwise plugin users keep the
   old skills (0.5.0 found them still pinned to a 0.4.0-era commit). Publish
   this repository and push the tag first; then update the pins, run the
   marketplace's checks (`claude plugin validate . --strict`,
   `python3 -m unittest discover tests`), and merge, so
   `/plugin install vizier@lyra-forge` and `codex plugin add vizier@lyra-forge`
   resolve the release.

3. **Refresh the bundled chart-pattern data** if any pattern, rubric, or the
   taxonomy changed. The guide ships a snapshot that goes stale otherwise:
   ```bash
   uv run vizier db build
   uv run vizier patterns export -o docs/reader/data.json
   ```

4. **Update `CHANGELOG.md`.** Add a dated heading at the top:
   ```markdown
   ## [X.Y.Z] — YYYY-MM-DD

   ### Added
   - …

   ### Changed / Fixed
   - …
   ```
   Be specific — future-you reads this.

5. **Update the landing page** (`docs/index.html`). It's a hand-maintained
   marketing surface, not generated. Minimum edits per release:
   - `<span class="lf-ver">vX.Y.Z</span>` in the shared header of every page
     under `docs/`, the reader included
   - the "Status" section version line near the bottom
   - any new user-visible capability added to "What it decides"
   - the browser playground's vendored wheel: run `scripts/build_playground.sh`
     after the version bump, so `docs/playground/py/` carries the release (the
     playground runs that wheel under Pyodide; its version shows in the page)

6. **Run the suite once more** (the version bump can touch version tests), then
   **commit** — a `chore(release): X.Y.Z` commit for the version + changelog +
   landing, so the tag points at a clean state.

7. **Tag and push.**
   ```bash
   git tag -a vX.Y.Z -m "vX.Y.Z — one-line summary"
   git push origin main
   git push origin vX.Y.Z
   ```

8. **Create the GitHub release.**
   ```bash
   gh release create vX.Y.Z \
     --title "vX.Y.Z — short tagline" \
     --notes "$(cat <<'EOF'
   ## Highlights
   …

   **Full diff:** https://github.com/lavallee/vizier/compare/vX.Y.Z-1...vX.Y.Z
   EOF
   )"
   ```

9. **Publish to PyPI** (distribution name: `datavizier`; import + CLI stay
   `vizier`). Publishing is automated: creating the GitHub Release in step 8
   triggers `.github/workflows/publish.yml`, which builds and uploads via PyPI
   trusted publishing (OIDC — no stored token). The trusted publisher is
   configured on PyPI for project `datavizier` with owner `lavallee`, repo
   `vizier`, workflow `publish.yml`, environment `pypi-datavizier`.

   Watch the run under the repo's **Actions** tab; re-dispatch it
   (`workflow_dispatch`) if it fails — `skip-existing` makes re-runs safe.
   Manual fallback if the workflow is unavailable:
   ```bash
   uv build
   uv publish            # needs a PyPI token (UV_PUBLISH_TOKEN) or ~/.pypirc
   ```
   Verify the new version at <https://pypi.org/project/datavizier/>.

## Post-release

- Confirm the release at <https://github.com/lavallee/vizier/releases>.
- If `docs/` changed, wait ~1 minute for GitHub Pages to deploy, then verify
  the site version badge and the guide at `/reader/`.
- `pip install "datavizier[critique]"` resolves `somm`/`somm-core` from PyPI; if you
  bumped the `somm` pin, sanity-check the resolve.

## Conventions worth keeping (the family template)

These are the packaging patterns vizier and somm share; carry them to any new
sibling package:

- **Light core, optional extras.** The default install has no proprietary and
  no heavyweight dependencies. Retrieval, LLM critique, and corpus rebuild are
  opt-in extras (`[search]`, `[critique]`, `[ingest]`). Heavy imports
  (`fastembed`/onnx) are lazy so the core stays turn-key.
- **Pluggable proprietary bits.** Where a private tool would help (e.g. a richer
  fetcher), depend on a *plug point* (an env var / callable), never on the
  private package by name. The open-source path always has a working default.
- **MIT + author metadata** in `pyproject.toml`; `LICENSE` at the root.
- **CI on every PR and push to main** — `ruff check` + `pytest`, on the
  supported Python range.
- **CHANGELOG + git tags + GitHub releases** for every version; the tag points
  at a clean release commit.
- **A GitHub Pages site under `docs/`** with `.nojekyll`, sharing the sibling
  design system, that leads with the product story.
