#!/usr/bin/env bash
# The tag workflow signs these files only after CI succeeds. Local runs never publish.
set -euo pipefail
version="$(uv run --locked python -c 'import tomllib; print(tomllib.load(open("pyproject.toml","rb"))["project"]["version"])')"
dest="dist/v$version"
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
ci/check-version.sh "v$version"
uv build --out-dir "$stage"
uvx twine check --strict "$stage"/*.whl "$stage"/*.tar.gz
uv export --quiet --locked --no-dev --no-emit-project --no-hashes -o "$stage/runtime-constraints.txt"
uv venv --python 3.14 "$stage/runtime"
uv pip install --python "$stage/runtime/bin/python" -c "$stage/runtime-constraints.txt" "$stage"/*.whl
bash ci/verify-installed.sh "$stage/runtime"
export PDF_TEST_WORKER="$stage/runtime/bin/vgi-pdf-extractor-worker"
uv run --with duckdb==2.0.1 python scripts/check_flights.py
uv run --with duckdb==2.0.1 python scripts/package_examples.py "$stage"
mkdir -p "$dest"
cp "$stage"/*.whl "$stage"/*.tar.gz "$stage"/*.zip "$stage/runtime-constraints.txt" "$stage/SHA256SUMS" "$dest/"
(cd "$dest" && shasum -a 256 --check SHA256SUMS)
