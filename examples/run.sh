#!/usr/bin/env bash
# Runnable end-to-end smoke test for the vizier examples.
# Works against either an installed `vizier` or a custom binary via VIZIER_BIN.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VIZIER="${VIZIER_BIN:-vizier}"
CSV="$REPO/examples/rent-trends.csv"

OUT="$(mktemp -d "${TMPDIR:-/tmp}/vizier-example.XXXXXX")"
trap 'rm -rf "$OUT"' EXIT

echo "== vizier --version =="
"$VIZIER" --version

echo "== vizier explore =="
"$VIZIER" explore "$CSV" --out "$OUT/explore"
test -f "$OUT/explore/index.html"
test -f "$OUT/explore/explore.json"

echo "== vizier show (HTML + SVG) =="
"$VIZIER" show "$CSV" --for "Rents rose fastest downtown" --out "$OUT/show"
test -f "$OUT/show/index.html"
test -f "$OUT/show/spec.json"
SVG="$(ls "$OUT/show"/*.svg | head -1)"
test -n "$SVG"

echo "== vizier show --format spec =="
"$VIZIER" show "$CSV" --x year --y median_rent --series district --format spec > "$OUT/neutral-spec.json"
grep -q '"vizier/show-spec/v1"' "$OUT/neutral-spec.json"

echo "== vizier analyze (self-check generated SVG) =="
"$VIZIER" analyze "$SVG" | tee "$OUT/after-analyze.txt"
grep -q 'ALL CHECKS PASS' "$OUT/after-analyze.txt"

echo "== vizier before/after critique & repair proof =="
PYTHON_BIN="${PYTHON_BIN:-$(dirname "$VIZIER")/python}"
if [ ! -x "$PYTHON_BIN" ]; then
  PYTHON_BIN="$(command -v python3 || command -v python)"
fi
"$PYTHON_BIN" "$REPO/examples/build_proof.py" --out-dir "$OUT/proof"
test -f "$OUT/proof/rent-trends-before.svg"
test -f "$OUT/proof/critique-repair-proof.svg"
diff -u "$REPO/examples/critique-repair-proof.svg" "$OUT/proof/critique-repair-proof.svg"
"$VIZIER" analyze "$OUT/proof/rent-trends-before.svg" | tee "$OUT/before-analyze.txt"
grep -q '\[FAIL\] CVD separation' "$OUT/before-analyze.txt"
grep -q 'painted in data-series colors' "$OUT/before-analyze.txt"

echo "== vizier suggest-palette =="
"$VIZIER" suggest-palette 5

echo "All vizier example checks passed."
