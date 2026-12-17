# Changelog

## 0.1.0

- Reconstruct stacked report headings and compare monthly flight cancellations in the [DOT walkthrough](examples/flights/README.md).
- Attach a local PDF as a read-only DuckDB catalog. Discover recognized grids, query their typed columns, filter by page or label, and retain source evidence.
- Add local OCR, optional semantic search, local Ollama extraction and explicitly enabled Chat Completions and Messages adapters.
- Keep inference out of query planning. Return heading and value lists when vision has no detected grid. Require explicit external inference and use source column identities for comparisons.
- Add strict validation, row-count assertions, encrypted expiring results, daily request accounting, bounded retries and cache maintenance.
- Verify the installed wheel, provider fixtures and invoice rollback in CI. Track PDF regressions with pinned annotated corpora.

See [operations](OPERATIONS.md) for deployment scope, limits and upgrade behavior.
