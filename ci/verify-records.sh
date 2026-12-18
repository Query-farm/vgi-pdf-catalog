#!/usr/bin/env bash
# Publish the two native baseline comparisons for a pushed release commit.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
sha=$(git rev-parse HEAD)
repo=$(gh repo view --json nameWithOwner --jq .nameWithOwner)
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
git archive "$sha" | tar -x -C "$stage"
mkdir -p "$stage/.tools/record-inputs"
# The benchmark verifies every cached file against the committed SHA-256 digest.
for file in .tools/record-inputs/{invoices,contracts,forms}.zip .tools/record-inputs/{directory,heritage,bluente}.pdf; do
  if [[ -f "$file" ]]; then cp "$file" "$stage/.tools/record-inputs/"; fi
done
(cd "$stage" && make -j1 benchmark-records)
gh api "repos/$repo/statuses/$sha" -f context=pdf-extractor/benchmark-records -f state=success \
  -f description='Native record and additional layout results match both pinned baselines' \
  -f target_url="https://github.com/$repo/tree/$sha/benchmarks" --jq '[.context, .state]'
