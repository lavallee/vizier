#!/usr/bin/env bash
# Rebuild the browser playground's Python payload (docs/playground/py/).
#
# The playground (docs/playground.html) runs the real vizier package in the
# browser with Pyodide. This script builds vizier's wheel exactly as it ships to
# PyPI (`uv build`), vendors it beside the page with the one pure-Python
# dependency the show/explore/analyze path imports that Pyodide doesn't bundle
# (python-frontmatter, which reads the chart-form patterns), and writes the
# manifest the page's worker reads. PyYAML comes from Pyodide's own
# package index; nothing else is needed (tests/test_playground.py checks that).
#
# Run it after any change under src/ or corpus/ that the playground should
# show, and at release time (RELEASING.md).
#
#   scripts/build_playground.sh
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$REPO/docs/playground/py"
PYODIDE_VERSION="${PYODIDE_VERSION:-314.0.8}"
FRONTMATTER_VERSION="${FRONTMATTER_VERSION:-1.1.0}"

TMP="$(mktemp -d "${TMPDIR:-/tmp}/vizier-playground.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

cd "$REPO"
echo "== building the vizier wheel"
uv build --wheel --out-dir "$TMP/dist" >/dev/null
WHEEL="$(cd "$TMP/dist" && ls datavizier-*.whl | head -1)"
test -n "$WHEEL"

mkdir -p "$OUT"
rm -f "$OUT"/datavizier-*.whl
cp "$TMP/dist/$WHEEL" "$OUT/"

FM="python_frontmatter-$FRONTMATTER_VERSION-py3-none-any.whl"
if [ ! -f "$OUT/$FM" ]; then
  echo "== fetching $FM"
  rm -f "$OUT"/python_frontmatter-*.whl
  uvx --from pip pip download --quiet --no-deps --only-binary=:all: \
    "python-frontmatter==$FRONTMATTER_VERSION" -d "$TMP/fm"
  cp "$TMP/fm/$FM" "$OUT/"
fi

VERSION="$(uv run --quiet python -c 'import vizier; print(vizier.__version__)')"
COMMIT="$(git rev-parse --short HEAD 2>/dev/null || echo unknown)"
# cache key for the wheels and the bridge: changes whenever either does
SHA="$(cat "$OUT/$WHEEL" "$OUT/playground_bridge.py" | sha256sum | cut -c1-12)"

cat > "$OUT/manifest.json" <<JSON
{
  "vizier_version": "$VERSION",
  "built_from_commit": "$COMMIT",
  "pyodide_version": "$PYODIDE_VERSION",
  "pyodide_index": "https://cdn.jsdelivr.net/pyodide/v$PYODIDE_VERSION/full/",
  "pyodide_packages": ["pyyaml"],
  "wheels": ["$WHEEL", "$FM"],
  "cache_key": "$SHA",
  "bridge": "playground_bridge.py"
}
JSON

echo "== docs/playground/py"
ls -l "$OUT" | grep -v __pycache__ | awk 'NR>1 {printf "  %8d  %s\n", $5, $9}'
echo "vizier $VERSION (commit $COMMIT), Pyodide $PYODIDE_VERSION"
