#!/usr/bin/env bash
# Exercise the installed artifact against real SQL and local provider fixtures.
set -euo pipefail
runtime="${1:?expected the isolated runtime directory}"
export PDF_TEST_WORKER="$runtime/bin/vgi-pdf-extractor-worker"
export PDF_CATALOG_VISION_CACHE="$runtime/vision-fixtures"
uv pip check --python "$runtime/bin/python"
"$runtime/bin/vgi-pdf-cache" stats
for check in check_duckdb check_records check_vision check_invoice; do
    uv run --with duckdb==2.0.1 python "scripts/$check.py"
done
