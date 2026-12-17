#!/usr/bin/env bash
# Keep the test harness and the installed worker in separate Python environments.
set -euo pipefail
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
uv build --out-dir "$work/artifacts"
uv venv --python 3.14 "$work/runtime"
uv export --quiet --locked --no-dev --no-emit-project --no-hashes -o "$work/constraints.txt"
uv pip install --python "$work/runtime/bin/python" -c "$work/constraints.txt" "$work"/artifacts/*.whl
uv pip check --python "$work/runtime/bin/python"
export PDF_TEST_WORKER="$work/runtime/bin/vgi-pdf-catalog-worker"
export PDF_CATALOG_VISION_CACHE="$work/cache"
"$work/runtime/bin/vgi-pdf-cache" stats
uv run --with duckdb==2.0.1 python scripts/check_duckdb.py
uv run --with duckdb==2.0.1 python scripts/check_vision.py
uv run --with duckdb==2.0.1 python scripts/check_invoice.py
