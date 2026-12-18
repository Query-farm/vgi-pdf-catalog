# Common tasks. `make help` lists them. Requires uv (https://docs.astral.sh/uv/).
# managed-by: vgi-starters (language section below is python-specific)

HAYBARN_VERSION ?= 2.0.1rc3
# vgi-lint is deliberately not pinned: the gate tracks the current quality bar.
VGI_LINT        := uvx --prerelease=allow --from 'vgi-lint-check>=2,<3' vgi-lint lint
LINT_ARGS       ?=
WORKER          := $(CURDIR)/.venv/bin/vgi-pdf-extractor-worker
TOOLS           := $(CURDIR)/.tools
HAYBARN_UNITTEST := $(TOOLS)/bin/haybarn-unittest
TRANSPORT       ?= stdio

.DEFAULT_GOAL := help
.PHONY: help build test test-unit test-sql test-sql-all lint lint-explain lint-ai fmt check run run-http debug tools template-diff clean

help: ## List the targets
	@awk 'BEGIN{FS=":.*## "} /^[a-zA-Z_-]+:.*## /{printf "  %-14s %s\n",$$1,$$2}' $(MAKEFILE_LIST)


build: ## Install the worker and dev tools into .venv
	uv sync --locked

tools: ## Install the pinned SQL test runner into .tools
	@test -x $(HAYBARN_UNITTEST) || { uv venv -q $(TOOLS) && uv pip install -q -p $(TOOLS) haybarn-unittest==$(HAYBARN_VERSION); }

fmt: ## Format the code
	uv run ruff format src tests test examples
	uv run ruff check --fix src tests test examples

lint: build ## Static checks: ruff, mypy, pydoclint
	uv run ruff format --check src tests test examples
	uv run ruff check src tests test examples
	uv run mypy
	uvx --python 3.14 pydoclint --config=pyproject.toml src

test-unit: build ## Unit tests (pytest)
	uv run pytest -q

test-sql: build tools ## SQL tests through DuckDB: make test-sql TRANSPORT=stdio|launch|http
	WORKER=$(WORKER) RECIPES_WORKER="$(CURDIR)/.venv/bin/python $(CURDIR)/examples/run.py" HAYBARN_UNITTEST=$(HAYBARN_UNITTEST) TRANSPORT=$(TRANSPORT) PYTHON="uv run --no-project python" ci/run-integration.sh

test-sql-all: ## SQL tests over every transport
	$(MAKE) test-sql TRANSPORT=stdio
	$(MAKE) test-sql TRANSPORT=launch
	$(MAKE) test-sql TRANSPORT=http

test: test-unit test-sql ## Unit + SQL tests

lint-explain: build ## Metadata quality report (vgi-lint, settings in vgi-lint.toml). LINT_ARGS="--format agent" for agents
	$(VGI_LINT) "$(WORKER)" $(LINT_ARGS)

lint-ai: ## Opt-in L3 check: an agent runs vgi-agent-tests.yaml and docs are reviewed (needs the claude CLI)
	@$(MAKE) --no-print-directory lint-explain LINT_ARGS="--ai $(LINT_ARGS)"

check: lint test-unit test-sql-all lint-explain ## Everything CI runs. Done = this passes.

run: build ## Serve over stdio (what DuckDB launches)
	$(WORKER)

run-http: build ## Serve over HTTP on port 8000
	$(WORKER) --http --host 127.0.0.1 --port 8000

debug: build tools ## Run one query against the worker with debug logging on stderr
	@printf "LOAD vgi;\nATTACH 'pdf_extractor' (TYPE vgi, LOCATION '$(WORKER) --debug');\nSELECT page, text FROM pdf_extractor.main.pages ORDER BY page;\n" \
	  | uvx --from haybarn-cli==$(HAYBARN_VERSION) haybarn -no-agent

template-diff: ## Show upstream template changes since this project was created
	uv run --no-project python scripts/vgi_template.py template-diff --stat

clean: ## Remove build outputs and tool caches
	rm -rf .venv .tools dist build .mypy_cache .ruff_cache .pytest_cache

.PHONY: benchmark-icdar
benchmark-icdar: build ## Compare 67 annotated PDFs against the recorded per-file results
	uv run --with duckdb==2.0.1 python scripts/benchmark_icdar.py --baseline benchmarks/icdar-2013.json

.PHONY: test-pdf-corpus
test-pdf-corpus: build ## Verify Tabula, pdfplumber and PubTables PDFs with stock DuckDB
	uv run --with duckdb==2.0.1 python scripts/check_corpus.py

.PHONY: test-wheel benchmark-receipts
test-wheel: build ## Verify a fresh production wheel in DuckDB with both vision protocol fixtures
	bash ci/check-wheel.sh

benchmark-receipts: build ## Score 200 annotated receipt images locally using Tesseract and Ollama
	uv run python scripts/benchmark_receipts.py

.PHONY: test-flights
test-flights: build ## Verify the two DOT reports and build the downloadable demo
	uv run --with duckdb==2.0.1 python scripts/check_flights.py

.PHONY: test-layouts
test-layouts: build ## Check grouped headings and repeated sections against five pinned PDFs
	uv run --with duckdb==2.0.1 python scripts/check_layouts.py

.PHONY: test-records
test-records: build ## Check labeled blocks, invoice joins, totals and OCR in stock DuckDB
	uv run --with duckdb==2.0.1 python scripts/check_records.py

.PHONY: benchmark-records benchmark-record-vision stress-records release-local
benchmark-records: build ## Score labeled public documents and reject per-document regressions
	uv run --with duckdb==2.0.1 python scripts/benchmark_records.py --baseline benchmarks/records-native.json
	uv run --with duckdb==2.0.1 python scripts/benchmark_records.py --extra-layouts --output .tools/extra.json --baseline benchmarks/records-extra.json

benchmark-record-vision: build ## Opt in to real page transcription on local Ollama
	uv run --with duckdb==2.0.1 python scripts/benchmark_records.py --vision --output .tools/record-vision.json

stress-records: build ## Check multi-batch imports and sample peak worker memory at the page limit
	uv run --with duckdb==2.0.1 --with psutil python scripts/stress_records.py

release-local: build ## Build and verify a versioned release directory without tagging or uploading
	bash ci/package-release.sh
