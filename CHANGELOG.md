# Changelog

## 0.2.4

- PDF Catalog is now **PDF Extractor**. Use `LOCATION 'github-auto://Query-farm/vgi-pdf-extractor'` to query local PDF tables, repeated records and document structure.
- Existing `vgi-pdf-catalog` URLs, the `pdf_catalog` demo name and the original Python command still work. Keep the old repository name when pinning earlier versions.

## 0.2.3

- Attach local PDFs with `LOCATION 'github-auto://Query-farm/vgi-pdf-catalog'`. VGI downloads and caches a worker with Python and its dependencies included. Supports macOS ARM64, Linux x64 and ARM64, and Windows x64.
- Both downloadable SQL examples pin v0.2.3. The optional Tesseract OCR engine and semantic search models still require separate setup.

## 0.2.2

- Initialize VGI from the Query.Farm repository on each isolated stress-test connection. Reuse the checksum-verified flight PDFs from the previous public release during packaging.

## 0.2.1

- Allow the release workflow to reuse a successful native record benchmark on the same commit when a PDF host refuses downloads from GitHub runners. The 0.2.0 tag did not publish because a fixture request returned HTTP 403.

## 0.2.0

- List detected kinds in `record_types`, query their tables under `records` and use [`read_records`](README.md#query-repeated-records) for typed multi-page imports, nested blocks and invoice reconciliation.
- Follow a value back to the original page through `record_fields`. Inspect `record_issues` before accepting ambiguous results.
- Support local OCR and opt-in vision for records. Validate one-page model transcriptions against independently detected values.
- Clear ambiguous parent links when an identifier changes labels, repeats or appears in overlapping columns. Strict reads reject these blocks.
- Read aligned stacked labels, selected wrapped phone numbers and explicit continuation headings. Review uncertain boundaries before import.
- Expose pivoted report data, grouped headers, subtotal checks and viewer links for tables, rows and individual cells.
- Package the records and flight examples with the verified wheel. Both examples run from their extracted folders.

## 0.1.0

- Reconstruct stacked report headings and compare monthly flight cancellations in the [DOT walkthrough](examples/flights/README.md).
- Attach a local PDF as a read-only DuckDB catalog. Discover recognized grids, query their typed columns, filter by page or label, and retain source evidence.
- Add local OCR, optional semantic search, local Ollama extraction and explicitly enabled Chat Completions and Messages adapters.
- Keep inference out of query planning. Return heading and value lists when vision has no detected grid. Require explicit external inference and use source column identities for comparisons.
- Add strict validation, row-count assertions, encrypted expiring results, daily request accounting, bounded retries and cache maintenance.
- Verify the installed wheel, provider fixtures and invoice rollback in CI. Track PDF regressions with pinned annotated corpora.

See [operations](OPERATIONS.md) for deployment scope, limits and upgrade behavior.
