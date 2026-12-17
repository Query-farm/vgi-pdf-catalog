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
