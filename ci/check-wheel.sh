#!/usr/bin/env bash
# Keep the test harness and the installed worker in separate Python environments.
set -euo pipefail
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
uv build --out-dir "$work/artifacts"
uv venv --python 3.14 "$work/runtime"
uv export --quiet --locked --no-dev --no-emit-project --no-hashes -o "$work/constraints.txt"
uv pip install --python "$work/runtime/bin/python" -c "$work/constraints.txt" "$work"/artifacts/*.whl
bash ci/verify-installed.sh "$work/runtime"
