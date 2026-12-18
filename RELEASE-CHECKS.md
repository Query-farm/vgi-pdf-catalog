# PDF Extractor 0.2.4 release checks

This release targets trusted local DuckDB sessions. Qualify each document layout before unattended import. The HTTP and launch transports serve the packaged demonstration. See the [operating guide](OPERATIONS.md) for deployment and rejected records.

## Inspect the shipped examples

Unzip `records.zip` into a fresh folder, change to that folder and run `duckdb -bail :memory: < records.sql`. The [source walkthrough](examples/records.sql) uses the checkout's worker. Each ZIP pins the matching github-auto release. Before publication, the demo checks substitute the installed wheel for that location. Before publishing, the native workflow uses VGI’s archive reader in stock DuckDB to open each platform package and check tables and records. After publication it repeats the queries through the public github-auto location. To repeat that check manually, dispatch Native workers with the release tag. All example data stays local.

For the shipment regression, two shipments each contain one package. The second heading changes from “Shipment ID” to “Shipment number”. When the reader expects the first spelling it must stop using the first parent's ID. The [installed-wheel test](scripts/check_records.py) checks for a NULL parent and a review status on the second package. Strict validation must reject the read even with `LIMIT 1`.

## Record benchmark

The [primary manifest](benchmarks/record-cases.json) specifies the original downloads, checksums, pages, printed labels and manually transcribed values. It covers invoices, forms, a contract disclosure, a public service directory and sample statements. The [additional cases](benchmarks/record-layouts.json) use eight more pages of the same directory, including phone numbers split over two lines.

| Native result | Primary cases | Additional directory pages |
| --- | ---: | ---: |
| Cases | 14 | 8 |
| Expected records recovered exactly | 16 of 16 | 9 of 9 |
| Requested values matching the annotation | 41 of 41 | 15 of 15 |
| Missing or extra records | 0 | 0 |
| Cases accepted by strict validation | 12 of 14 | 8 of 8 |
| Incorrect records accepted without a warning | 0 | 0 |

The [scorer](scripts/benchmark_records.py) uses explicit labels and the annotated page. It pairs records by their first requested field, once per occurrence. Comparisons ignore whitespace and retain punctuation, case, currency signs and leading zeros. An incorrect identifier can count as both a missed record and an extra record. This tests selected projections, not discovery recall on an entire document. We used these cases during development. They cannot predict accuracy on unseen layouts.

The Flipkart and Heritage examples matched the projected values but failed strict validation of their enclosing blocks. These cases still require review. Inspect [per-case scores](benchmarks/records-native.json) and the [additional scores](benchmarks/records-extra.json). To reproduce on a CI runner with Poppler installed, run `make benchmark-records`. A changed source checksum or changed per-case result fails the check. Verify changes against the original PDFs before replacing a baseline.

### Optional vision

An earlier exploratory run of the same primary cases with local Qwen3-VL 4B Instruct yielded 13 of 16 exact records and 33 of 41 matched fields. One page produced an invalid box and was rejected. Both statement identifiers failed to match the annotations. No incorrect record passed strict validation in that run. The parser changed during development and this run does not certify a release artifact. The release checks use isolated HTTP fixtures for Chat Completions and Messages. No live model, vendor account or API key is required. Review each provider's results before enabling it on a new document family.

### Scale

The local [stress test](scripts/stress_records.py) read 4,500 distinct employees and 13,500 distinct observations on 300 generated pages. A 301-page input was rejected. Sampled worker memory peaked at 181.1 MiB on that workload. Timing from this run is unsuitable as a performance baseline because other workloads were active. Page count alone does not bound memory use. Complex graphics and dense text can increase cost.

## Release procedure

1. Run `make check` for static checks, Python tests, SQLLogicTest over stdio, launch and HTTP, and VGI metadata checks.
2. Run `make release-local` for the source archive, wheel, runtime constraints, both extracted SQL demos and SHA-256 checksums. The isolated worker checks use DuckDB 2.0.1, local OCR, transaction rollback and provider fixtures.
3. The release workflow requires CI and runs `make -j1 test-pdf-corpus benchmark-icdar test-layouts benchmark-records stress-records` before packaging. Publication requires these checks to pass. If a PDF host blocks cloud downloads, a maintainer with verified cached inputs can run `bash ci/verify-records.sh` on the release commit before tagging. The script tests a clean archive of that commit and posts the `pdf-extractor/benchmark-records` commit status only after both baseline comparisons pass. The workflow runs the benchmarks itself when there is no successful result for that exact commit.
4. Only a version tag triggers GitHub Release creation and upload. The workflow checks the tag, signs the artifacts and attests the wheel and platform archives. A local build has checksums but no release signatures.

Local verification used Apple Silicon, Python 3.14, vgi-python 0.55.0 and vgi-rpc 0.57.0. The [verification manifest](vgi-worker.json) contains executable SQL assertions. A previous run of the 67-document ICDAR benchmark reported no per-file regressions. The release workflow checks the larger mixed PDF suite before distribution.

---


# PDF catalog 0.1.0 release checks

These checks cover the local stdio connector on Apple Silicon, Python 3.14, stock DuckDB 2.0.1, the Query Farm VGI extension `a94777f6cb`, `vgi-python` 0.55.0, `vgi-rpc` 0.57.0 and Tesseract 5.5.5. The Python project started from [vgi-starter-python 1.4.1](https://github.com/Query-farm/vgi-starter-python/tree/bfb4cba1ab63f1846b728035e2dfc829ba705e46).

Use the [operations guide](OPERATIONS.md) to qualify a specific workload. The supported use is a trusted local session, with explicit checks for automated imports. Review unfamiliar layouts and uncertain transcriptions. The HTTP and launcher checks cover the bundled demonstration catalog.

## Reproduce a verified query

Run `make build` and start DuckDB in the project root. The following statements are taken from [the verification manifest](vgi-worker.json).

```sql
CREATE EXTENSION REPOSITORY IF NOT EXISTS query.farm;
INSTALL AND LOAD vgi FROM query.farm;
ATTACH 'pdf_catalog' AS "pdf_catalog" (
    TYPE vgi, LOCATION '.venv/bin/vgi-pdf-catalog-worker'
);
SELECT sum(units) FROM pdf_catalog.main.read_table('Q2');
```

The result is 32. For a scanned document, run `duckdb -bail :memory: < examples/validated-invoice.sql`. The checked total is $105.50 on invoice 48217.

## Verification log

| Check | Result |
| --- | --- |
| `make check` | Formatting, Ruff, mypy and pydoclint passed. 146 Python tests passed. Haybarn passed 291 assertions over stdio, 291 over launch and 212 over HTTP. VGI metadata scored 100/100 with zero errors and warnings. |
| `uv run --no-project --with duckdb==2.0.1 python ~/.agents/skills/vgi-worker/scripts/verify_worker.py --project .` | All 12 DuckDB checks passed, including the query above. Requires the VGI worker skill. |
| `make test-wheel` | Fresh wheel install and dependency checks passed. DuckDB tested the installed worker, real filenames, multiple catalogs, typed values, invalid input, strict validation, OCR and rollback. Both protocol fixtures passed without live credentials. |
| `make test-flights` | Two archived DOT releases matched the printed totals. The example checks the named table, original cells, missing keys and month-to-month rate changes. |
| `make test-pdf-corpus` | Matched the existing baseline of 122 fixtures including 13 expected rejections, plus 11 annotated scientific documents. |
| `make benchmark-icdar` | Matched the per-file baseline for 67 government reports. See [the scoring method](README.md#test-against-annotated-government-reports). |
| `uv sync --locked --extra semantic` and the [semantic search example](README.md#search-by-relevance-or-meaning) | Local semantic search returned both returns notes for “refund policy”. |
| `uv run --with duckdb==2.0.1 python scripts/check_provider.py --provider ollama` | The fresh local call matched the invoice number and printed total against OCR. |
| `duckdb -bail :memory: < examples/vision.sql` | Ran the same three functions through local Ollama, Chat Completions and Messages routes. All three matched the invoice rows. Chat Completions missed the supplier. |

The corpus checks establish regression behavior. Across 200 fixture entries there are 196 distinct file hashes. Some tables are undetected, and some recovered values appear in the wrong columns. Instrumented fixture tests also verify that planning does not contact the configured provider and that a bad final row fails strict validation before a first-row LIMIT can hide it.

No remote vendor request, container build, Windows run or public deployment is claimed here. Test each selected gateway and model with a permitted document before enabling it. The [provider check](scripts/check_provider.py) deliberately restricts itself to the fictional invoice.

## Receipt benchmark

The [CORD v2 results](benchmarks/cord-v2.json) cover both complete evaluation splits. The benchmark ran locally on public receipt images with OCR and `qwen3-vl:4b-instruct`. The run began before the final parser and cache changes. We replayed all 200 recorded replies through the final JSON field-list parser, encrypted cache and evidence checks and verified the status and exact score for each receipt. See the [method and limitations](README.md#check-grand-totals-on-photographed-receipts).

Of 193 eligible receipts, 181 matched the printed total annotation after removing whitespace. Of the 12 mismatches, eight retained the same digits with different formatting or symbols, two had digits matching a cash amount instead of the grand total, and two had other digit differences. The diagnostic comparison strips nondigits. **Equal digits cannot establish equal amounts** because punctuation can change decimal placement. All 12 still count as errors.

The model's descriptive prompt supplied no exact source label. Strict validation would accept zero of these requests. For automatic processing, select printed labels from a known layout and reconcile the total to independently read line items. Keep unconfirmed transcriptions in a review queue.

## Verifying the v0.2.3 packages

The original macOS and Linux gzip headers included a filename field that VGI rejected. The [repackaging workflow](https://github.com/Query-farm/vgi-pdf-catalog/actions/runs/50342472156) removed that field, compared the decompressed bytes against the originals and signed the replacement archives, sidecars and checksum manifest. The release tag and executable contents are unchanged. Use the current checksums and bundles from the release.

For those seven files, the Sigstore certificate identity is `https://github.com/Query-farm/vgi-pdf-catalog/.github/workflows/repair-gzip.yml@refs/heads/main` at commit `e4e9b7dc5e4f2b52cf216408f94d3f08b58c620b`. The other v0.2.3 artifacts use `https://github.com/Query-farm/vgi-pdf-catalog/.github/workflows/release.yml@refs/tags/v0.2.3`. Both use the issuer `https://token.actions.githubusercontent.com`.
