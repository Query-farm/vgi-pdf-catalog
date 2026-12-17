# Query a PDF as a DuckDB catalog

In January 2025, Southwest cancelled 3,016 flights. PSA cancelled 1,899. Which airline cancelled more of its schedule? You can answer that question in DuckDB by attaching the [U.S. Department of Transportation report](https://rosap.ntl.bts.gov/view/dot/84113/dot_84113_DS1.pdf#page=27) as a read-only catalog.

## Try two real reports

1. Install [DuckDB CLI 2.0.1](https://duckdb.org/install/) and [uv](https://docs.astral.sh/uv/getting-started/installation/).
2. [Download the flight cancellations demo](https://github.com/Query-farm/vgi-pdf-catalog/releases/download/v0.1.0/flight-cancellations.zip) and unzip it. Open a terminal in the folder containing both PDFs.
3. Run `duckdb -bail :memory: < flights.sql` or start `duckdb` and paste the following statements.

```sql
CREATE EXTENSION REPOSITORY IF NOT EXISTS query.farm;
INSTALL AND LOAD vgi FROM query.farm;

ATTACH 'january.pdf' AS january (
  TYPE vgi,
  LOCATION 'uvx --python 3.14 --from https://github.com/Query-farm/vgi-pdf-catalog/releases/download/v0.1.0/vgi_pdf_catalog_worker-0.1.0-py3-none-any.whl vgi-pdf-catalog-worker'
);

SELECT page, label FROM january.find_tables('flight cancellations');

SELECT carrier1 AS airline,
       flight_operations_cancelled AS cancelled,
       round(100.0 * cancelled / flight_operations_scheduled, 2) AS pct
FROM january.read_table('Table 6A', layout := 'report')
ORDER BY cancelled / flight_operations_scheduled DESC
LIMIT 3;
```

PSA cancelled 9.00% of its flights, compared with Southwest’s 2.86%. Open page 27 to check the printed counts. Now try `SHOW TABLES FROM january.extracted;` or [join December and January](examples/flights/flights.sql) to see whose rate rose most. The table moves between reports, so we select it by caption.

The first run downloads the extension, Python and the versioned worker. DuckDB launches the worker locally via `uvx`. This example requires no account, OCR engine or AI model. Substitute a local filename for `january.pdf` to explore your own document. Start with `SELECT * FROM january.tables;` to inspect its layout.

The worker uses [pdfplumber](https://github.com/jsvine/pdfplumber) to extract text and ruled tables locally. OCR and local vision are optional. External vision requires explicit configuration. For unattended imports, start with the [production checklist](OPERATIONS.md) and [validated invoice](examples/validated-invoice.sql).

### When a heading spans several lines

The January table has six visible columns. Its PDF stores a banner, split headings and empty spacers across twelve grid rows and nine grid columns. With `layout := 'report'`, the worker looks for two consecutive labeled rows with at least two numeric measures, joins the heading fragments above them, skips empty spacers and recognizes US digit grouping. It preserves physical `_page`, `_table` and `_row`. The printed footnote on the carrier heading becomes the final 1 in `carrier1`.

Use `include_totals := true` to retain summary rows and inspect `_row_type`. Leave it off when summing individual airlines. Use `all_varchar := true` for original cell strings. Report layout handles one ruled table at a time. It rejects ambiguous headings, multiline measures and irregular records. Check `cells` or use the default grid layout for mixed text, identifiers, decimal commas and other layouts. Original tables and cells stay available.

## Build from source


Use Python 3.14, [uv](https://docs.astral.sh/uv/) and the [DuckDB CLI](https://duckdb.org/install/) 2.0.1. In the project directory, run the [complete SQL example](examples/sales.sql) with the bundled fictional report.

```sh
make build
duckdb -bail :memory: < examples/sales.sql
```

The first run downloads dependencies and installs VGI. To explore interactively, start `duckdb` in the project directory and run the blocks below in one session.

```sql
CREATE EXTENSION REPOSITORY IF NOT EXISTS query.farm;
INSTALL AND LOAD vgi FROM query.farm;

ATTACH 'src/pdf_catalog_worker/sales.pdf' AS report (
  TYPE vgi,
  LOCATION '.venv/bin/vgi-pdf-catalog-worker'
);
```

To read your own PDF, replace the filename. Use absolute paths for the PDF and executable when starting DuckDB elsewhere. Double any single quote in a path. You can attach several documents under different aliases and join them.

## Find the tables in a PDF

After attaching any PDF, start here.

```sql
SHOW TABLES FROM report.extracted;
```

The sample lists `page_001_table_01` and `page_002_table_01`. Each name identifies one detected grid. Pages start at 1 in file order, and the table number restarts on each page. Select a name from the list to see its inferred column types and contents.

```sql
DESCRIBE report.extracted.page_001_table_01;
SELECT * FROM report.extracted.page_001_table_01 ORDER BY _row;
```

The first row supplies the column names. The connector infers types from the remaining rows of that grid, just as `report.read_table(1, 1)` does. The `_page`, `_table` and `_row` columns identify the source. Use this inventory to find the matching raw cells or a combined dataset.

```sql
SELECT page, table_no, extracted_name, table_name, data_table,
       row_count, column_count, x0, top, x1, bottom
FROM report.main.tables
ORDER BY page, table_no;
```

The `extracted` schema stays empty when the connector finds no ruled grids. Try the text search below or [extract a borderless area](#try-a-page-without-borders). Automatic discovery leaves out speculative columns inferred from word spacing.

DuckDB still needs `TYPE vgi` and the worker `LOCATION` for a local PDF. You can leave out `AS report` to use the filename stem, which gives the sample the name `sales`. Bare `SHOW TABLES` follows DuckDB's current search path. Include the catalog and schema to see only the grids for one attachment.

## Find a table without knowing the page

If a payroll report contains one table called “Weekly wages”, use `payroll.read_table('wages')`. A name can occur on more than one page. In the sample report both quarterly tables include the word “sales”, so begin by looking at the candidates.

```sql
SELECT page, table_no, label, label_source, locator
FROM report.find_tables('sales')
ORDER BY page, table_no;
```

| page | table_no | label | label_source | locator |
| ---: | ---: | --- | --- | --- |
| 1 | 1 | Orchard sales / Q1 | nearby_heading | `/document/page[1]/table[1]` |
| 2 | 1 | Orchard sales / Q2 | nearby_heading | `/document/page[2]/table[1]` |

Only one heading includes “Q2”. Read the table directly by that phrase.

```sql
SELECT product, units, unit_price
FROM report.read_table('Q2')
ORDER BY product;
```

Plain label searches match whole words in order, ignoring case, punctuation and spacing. `find_tables` returns all candidates, including longer labels, and returns zero rows when nothing matches. `read_table` gives a complete label priority, then requires exactly one match. If several candidates remain, the error shows paths you can use to disambiguate. Use `report.read_table('sales', page := 2)` or `report.read_table(2, 'sales')` to limit a label search to a known page.

### Select by path or column

The connector supports a small XPath-style syntax over the tables it detected. The paths describe a document containing physical pages and tables. They work in untagged PDFs too. General XPath expressions and traversal of the PDF's internal structure tree are outside this syntax.

| Selector | What it matches |
| --- | --- |
| `/document/page[2]/table[1]` | First detected grid on physical page 2 |
| `//page[2]/table` | Every grid on page 2 |
| `//table` | All detected grids, including unlabeled ones |
| `//table[1]` | First grid on each page |
| `//table[@page=2][@table_no=1]` | Physical page 2, grid 1 |
| `//table[@label="Orchard sales / Q2"]` | A full label, including punctuation. `@name` is an alias for `@label` |
| `//table[contains(@label,"sales")]` | A substring anywhere in a label |
| `//table[column/@name="unit_price"]` | Tables containing the normalized SQL column `unit_price` |

Path positions start at one. Path attribute values ignore case. Quoted text can use either single or double quotes. Adjacent filters must all match. A locator identifies a grid in the attached version of the document. Its location can change if another version adds pages or moves a table.

```sql
SELECT page, label, locator
FROM report.find_tables('//table[column/@name="unit_price"]')
ORDER BY page, table_no;

SELECT sum(units * unit_price) AS revenue_usd
FROM report.read_table('/document/page[2]/table[1]');
```

The second query returns $127.00. You can also pick a path with SQL. DuckDB needs to know the output columns before running the query, so store the selected path in a variable first.

```sql
SET VARIABLE q2_path = (SELECT locator FROM report.find_tables('Q2'));
SELECT sum(units) AS q2_units FROM report.read_table(getvariable('q2_path'));
```

The label and path forms of `read_table` accept `header_row`, `last_row` and `all_varchar`. For a table spanning several pages, inspect `report.tables.data_table` to see whether the connector grouped the grids into a combined dataset.

### How the connector chooses labels

A PDF can encode a [structure element title](https://opensource.adobe.com/dc-acrobat-sdk-docs/standards/pdfstandards/pdf/PDF32000_2008.pdf#page=567) or a [caption inside a tagged table](https://pdf-issues.pdfa.org/32000-2-2020/clause14.html). These labels are optional and can repeat. The connector keeps the physical table names stable. Read `label_source` to see how it chose a label for a detected grid.

| Source | What the connector used |
| --- | --- |
| `tagged_title` | The title of a tagged table whose marked content overlaps the grid. |
| `tagged_caption` | Text in the tagged table’s caption when there is no title. |
| `printed_caption` | A nearby numbered caption, such as “Table 2. Weekly wages”. |
| `nearby_heading` | A short heading above the grid. The sample uses this fallback. |
| NULL | No usable label. Use the grid number. |

Printed captions and headings are estimates. Check the original page when captions wrap across lines or several tables appear together. Name lookup covers grids in `report.tables`. For an undetected borderless table, use [text mode](#try-a-page-without-borders) with a page and area.

## Start with the text

These queries work even when the PDF has no tables. Check the page count, look for pages without embedded text, then read the returns policy in context.

```sql
SELECT title, page_count, pages_without_text, table_count, dataset_count
FROM report.document;

SELECT page, line_no, excerpt
FROM report.search('returns', context := 1)
ORDER BY page, line_no;
```

Line 7 of each page says “Returns are excluded from these quantities.” That matters when comparing these totals with a ledger that includes refunds.

`search` finds a literal phrase within a single line, ignoring case. Each matching line appears once. `text` contains the matching line and `excerpt` includes up to 10 neighboring lines on each side, always on the same page. The default context is zero. Limit the search to one page with `page := 2` or use the default of zero for all pages. The bounding box describes the matching line.

```sql
SELECT page, line_no, text, x0, top, x1, bottom
FROM report.search('returns', page := 2);
```

For a phrase that may wrap across lines, normalize whitespace in the full page text.

```sql
SELECT page FROM report.pages
WHERE regexp_replace(text, '\s+', ' ', 'g') ILIKE '%returns are excluded%'
ORDER BY page;
```

## Calculate sales across pages

First check the page headings, the grids that share a layout and the types DuckDB will use.

```sql
SELECT page, text FROM report.lines WHERE line_no = 1 ORDER BY page;
SELECT page, table_name, data_table FROM report.tables ORDER BY page, table_no;
SELECT data_table, heading, column_name, data_type, null_count
FROM report.columns ORDER BY data_table, col_no;
```

Page 1 covers Q1 and page 2 covers Q2. Both grids have the same three headings, so their rows appear together in `report.data`. The connector reads units as whole numbers and prices as exact decimals. The report specifies US dollars on both pages.

```sql
SELECT _page, sum(units * unit_price) AS revenue_usd
FROM report.data
GROUP BY _page
ORDER BY _page;
```

Revenue rose from **$100.25 in Q1 to $127.00 in Q2**. To compare quantities by product, pivot the same rows on their source page.

```sql
PIVOT report.data ON _page USING sum(units) GROUP BY product ORDER BY product;
```

| product | 1 | 2 |
| --- | ---: | ---: |
| Apples | 12 | 17 |
| Pears | 8 | 9 |
| Plums | 5 | 6 |

Apples had the largest increase, up five units. To verify the 17 units shown for Q2, use the source coordinates carried by every row.

```sql
SELECT c.page, c.table_no, c.row_no, c.col_no, c.value
FROM report.data d
JOIN report.cells c
  ON (d._page, d._table, d._row) = (c.page, c.table_no, c.row_no)
WHERE d.product = 'Apples' AND d._page = 2 AND c.column_name = 'units';
```

The quantity comes from page 2, grid 1, row 2, column 2. Row 1 holds the headings.

## Extract one table by page and table number

Use `report.read_table(page, table_no)` to choose a grid without constructing a SQL identifier. If a report grows every quarter, you can ask for the last page with a table. In the sample, the following query returns the three Q2 products and their prices.

```sql
SET VARIABLE last_pdf_page = (SELECT max(page) FROM report.tables);
SELECT product, units, unit_price
FROM report.read_table(getvariable('last_pdf_page'), 1)
ORDER BY product;
```

DuckDB needs the page and table number or label when it binds the query so it can determine the output columns. Use literals or variables set before the query. For a different grid on every input row, join `report.tables` to `report.cells` on `page` and `table_no`.

The default `strategy := 'lines'` uses the same grids as `report.tables`. Row 1 supplies names and the remaining rows determine the types within that grid. The columns `_page`, `_table` and `_row` preserve the original positions. To check a headerless grid, include row 1 and keep the original values, including blank strings. Missing cells remain NULL.

```sql
SELECT * FROM report.read_table(2, 1, header_row := 0, all_varchar := true)
ORDER BY _row;
```

### Try a page without borders

When you can see columns on a page but no grid appears in `report.tables`, try `strategy := 'text'`. It uses repeated gaps between words to estimate one grid across the page. Always use table number 1 for this strategy. Start by inspecting the rows. You can try it on page 2 of the sample even though that page also has borders.

```sql
SELECT * FROM report.read_table(2, 1, strategy := 'text', header_row := 0, all_varchar := true)
ORDER BY _row;
```

This includes the title, explanatory prose and footnotes. Row 3 holds the headings and row 6 is the final product. Set both limits before inferring the column types. The following query returns 32 units and $127.00.

```sql
SELECT sum(units) AS quantity, sum(units * unit_price) AS revenue_usd
FROM report.read_table(2, 1, strategy := 'text', header_row := 3, last_row := 6);
```

The heading row and all earlier rows are skipped. `last_row` is inclusive and defaults to zero for the end of the grid. Text mode numbers its own rows from one. Those coordinates refer to the estimated grid, which has no entries in `report.cells`. Use the PDF to verify column boundaries. Prose, wrapped rows and multiple tables on one page can produce misleading results.

### Isolate a table when the page has other content

If two tables are printed side by side or a paragraph distorts column detection, limit text extraction to a rectangle. You can read the positions of words from `report.words`. For the sample, `report.tables` gives the edges of the printed grid on page 2.

```sql
SELECT x0, top, x1, bottom FROM report.tables WHERE page = 2 AND table_no = 1;

SELECT product, units, unit_price
FROM report.read_table(2, 1, strategy := 'text',
                       x0 := 60, top := 176, x1 := 514, bottom := 320)
ORDER BY _row;
```

Coordinates are in PDF points from the top left. Only words whose centers fall inside the rectangle contribute to column detection. The column names now come from the first row inside the rectangle. Omit any edge to leave that side open. The `_row` positions count rows within the estimated area.

## Read a scanned invoice

The [sample invoice](examples/scanned-invoice.pdf) contains one grayscale image and no text layer. The question is whether its item quantities and prices add up to the printed amount due. Both OCR and agent assistance are off by default. The local stdio worker accepts these options when you attach the registered catalog name `pdf_catalog` and supply the filename in `PDF_PATH`. The ordinary filename attachment still works for documents with embedded text.

### Recover text and tables locally

Install the Tesseract executable and its English language data, then verify that `tesseract --list-langs` includes `eng`. After building the worker, run [scan.sql](examples/scan.sql) from the project directory.

```sh
duckdb -bail :memory: < examples/scan.sql
```

The script attaches the scan with `OCR 'auto'`, checks the text source and lists the detected grids. It then runs the following calculation.

```sql
ATTACH 'pdf_catalog' AS invoice (
  TYPE vgi, LOCATION '.venv/bin/vgi-pdf-catalog-worker',
  PDF_PATH 'examples/scanned-invoice.pdf', OCR 'auto'
);
SELECT page, text_source, has_embedded_text, ocr_confidence FROM invoice.pages;
SHOW TABLES FROM invoice.extracted;
SELECT sum(units * price) AS calculated, invoice.field('Amount due') AS printed
FROM invoice.read_table(1, 1);
SELECT name, value, status, evidence
FROM invoice.extract_fields('Invoice number,Amount due', page := 1)
ORDER BY name;
DETACH invoice;
```

The three products total $105.50, matching the printed amount. The OCR text is available to search, field detection and text-based table extraction. Clearly ruled, rectangular grids can also appear in `extracted`. Inspect `tables.grid_source` and `extraction_issues`. Skew, broken borders, merged cells, handwriting or low contrast can cause missing tables and misread values. Check important amounts against the image.

| Option | When to use it |
| --- | --- |
| `OCR 'off'` | Default. Read only the PDF’s embedded text and vector grids. |
| `OCR 'auto'` | Run Tesseract only on pages with no nonblank embedded text. This includes blank pages. |
| `OCR 'force'` | Use OCR text and image grids on every page. Useful if a scan has an unreliable text layer or only a digital footer. |
| `OCR_LANGUAGE 'eng+fra'` | Use installed Tesseract language packs. The default is `eng`. |

OCR runs during attachment. Rendering is capped at 250 dpi, approximately 12 million pixels and 6,400 pixels per side. Tesseract has a 45-second time limit per page. `pages.has_embedded_text` and `document.pages_without_text` describe the original PDF. `pages.has_text` describes the text available after processing. Scores in `words.ocr_confidence` come from Tesseract. Lines and pages report the mean word score. These scores do not establish that a value is correct.

### Ask a local model for a field without a printed label

The invoice has a supplier name at the top, but no “Supplier” label. The [optional agent example](examples/agent.sql) uses Ollama to locate the name and the delivery instruction. It also requests a purchase order that is absent from the invoice.

Use a trusted local Ollama server on `127.0.0.1:11434`. The example uses an installed `llama3.2` model. You can select another installed text model that supports structured JSON by setting `PDF_CATALOG_OLLAMA_MODEL` before launching DuckDB. The worker does not install models. To reproduce the test with Ollama installed, start the server in one terminal and check available models in another.

```sh
OLLAMA_NO_CLOUD=1 OLLAMA_HOST=127.0.0.1:11434 ollama serve
```

```sh
ollama list
# If needed, download the example model once with ollama pull llama3.2
duckdb -bail :memory: < examples/agent.sql
```

The agent example adds `AGENT 'ollama'` to the attachment. The model runs only when `extract_fields` has unresolved names. You can also enable it on ordinary PDFs with OCR off. Request one physical page and up to twelve comma-separated field names per call. For example, use `SELECT name, value, status, line_no, evidence FROM invoice.extract_fields('Supplier,Purchase order', page := 1);`.

The worker first checks printed and embedded form fields. For unmatched requests it sends only the requested names and the selected page’s numbered text to the local model. It sends no PDF file, filename or images. The model cannot execute SQL, follow links or call tools. A selected page over 12,000 characters in its serialized representation raises an error before prompting the model. Repeated requests can reuse cached results in the same worker process.

| Status | Interpretation |
| --- | --- |
| `exact` | A printed label or form field matched. Check the original for OCR errors. |
| `quoted` | The proposed value appears verbatim on the cited line. Verify that it answers the question. |
| `missing` | No value was found. |
| `ambiguous` | An exact name has conflicting values on this page. Inspect `fields`. |
| `unverified` | The proposed value or citation failed validation. |
| `no_text` | No usable text was available on this page. Check OCR settings. |

Unresolved requests return NULL values. A valid quote can refer to the wrong concept. For example, the delivery location may be the full delivery instruction. Check `evidence`, coordinates and `model` before using these results. This text-only agent depends on OCR. The vision option below can read the page image directly.

## Read a page image with a vision model

Use vision when a scan has no usable text, OCR breaks the table apart, or the layout matters. The worker renders one physical page and sends its image directly to a model. This works with OCR off. Enabling OCR on the same scan gives you a second reading to check the model against.

### Start with a local model

The [local example](examples/vision.sql) uses the [fictional scanned invoice](examples/scanned-invoice.pdf), Tesseract with English data and Ollama on `127.0.0.1:11434`. With the server running, use an installed vision model or download the one used in the example. Set `PDF_CATALOG_OLLAMA_VISION_MODEL` before starting DuckDB to choose a different local model.

```sh
ollama pull qwen3-vl:4b-instruct
duckdb -bail :memory: < examples/vision.sql
```

The following queries demonstrate three distinct requests. On a cold cache the example can make three model calls. The local worker checks the installed model’s vision capability. It never downloads a model itself.

```sql
ATTACH 'pdf_catalog' AS receipt (
  TYPE vgi, LOCATION '.venv/bin/vgi-pdf-catalog-worker',
  PDF_PATH 'examples/scanned-invoice.pdf',
  OCR 'auto', VISION 'ollama'
);

SELECT name, value, status, evidence
FROM receipt.extract_fields('Invoice number,Amount due,Supplier,Purchase order',
                            page := 1, method := 'vision')
ORDER BY name;

SELECT product, units, price, _validation, _reference
FROM receipt.read_table('Produce orders', method := 'vision')
ORDER BY _row;

SELECT description, quantity, unit_price, _validation
FROM receipt.extract_data(
  'Extract every invoice line item',
  columns := {'description':'VARCHAR','quantity':'INTEGER','unit_price':'DECIMAL(18,2)'},
  method := 'vision',
  source_columns := '{"description":"product","quantity":"units","unit_price":"price"}',
  page := 1
)
ORDER BY _row;
DETACH receipt;
```

The tested local model read invoice 48217 and $105.50, found the supplier at the top of the image and left the absent purchase order NULL. It returned the same quantities and prices as OCR. When working with your own documents, verify important values against the page image.

* `extract_fields` and `read_table` use their existing extraction methods unless you request `method := 'vision'`. Use a plain description and an explicit page for a table that has no detected grid. A unique detected title can supply the page. A one-page PDF needs no page argument.
* Planning, including `DESCRIBE` and plain `EXPLAIN`, uses local metadata. Only execution can invoke the model. `EXPLAIN ANALYZE` executes its query. A detected table supplies the output names and types. When no table is detected, `read_table` returns parallel string lists named `_headers` and `_values` alongside provenance. For example, select `_headers[1], _values[1]` to inspect the first column. Vision reads one whole page with default row settings.
* `extract_data` binds its output types from the declared schema. With `VISION 'ollama'`, the default method uses local vision. With vision off it projects a detected table. With an external provider, choose `method := 'vision'` to send the image or `method := 'native'` to read a detected grid locally. Fields and typed requests default to page one.
* The `columns` argument accepts a DuckDB struct or a JSON object. Use distinct names beginning with a letter, followed by letters, digits or underscores. The worker lowercases names and accepts up to 64 columns of type `VARCHAR`, `INTEGER`, `BIGINT`, `DECIMAL(p,s)` up to precision 38, `BOOLEAN` or `DATE`. Blank values become NULL. Invalid dates, overflowing integers and lossy decimal casts fail. For printed currency symbols, grouping separators or other uncertain formats, request `VARCHAR` first.

### Check the evidence

For field names containing commas, pass a JSON array as the first argument, for example `extract_fields('["Total price (grand total, amount only, preserve separators)"]', method := 'vision')`. Both forms accept up to twelve distinct names of at most 80 characters.

Field results include the model, provider, page and bounding box. A corroborated field uses the source line box when available. Other boxes are model estimates in PDF points from the top left. `matched` means the field agreed with an independently extracted label and value. `quoted` means the value occurs on one source line. A `conflict` keeps the model output alongside the independent evidence for review. `vision_only` means there is no independent confirmation. The confidence column refers only to the OCR line.

Table results include `_page`, `_table`, `_row`, `_source`, `_model`, `_reference`, `_validation` and table bounds `_x0`, `_top`, `_x1`, `_bottom`. The box covers the entire table. Row numbering starts at two because the heading counts as row one. A detected reference must have complete, unambiguous headings. Table reads compare printed headings, row counts and values in order. Typed requests map by source column name. For aliases, supply a JSON map from the output names to the printed grid’s SQL names in `source_columns`. Identical cell values alone cannot establish which column is which. Check any conflict against `cells`. A NULL table number indicates that no grid was linked. Vision reads leave the original catalog unchanged.

### Reject an incomplete import

The default `validation := 'review'` lets you examine uncertainty. Use the following controls when you need the query to fail on a bad extraction.

| SQL argument | Applies to | Effect |
| --- | --- | --- |
| `expected_rows := 3` | `read_table`, `extract_data` | Require exactly three data rows before SQL filtering or LIMIT. Zero disables the check. |
| `require_evidence := true` | All three functions | Require nonempty results supported by source evidence. Fields allow a verbatim quote. Model rows must agree with an independent grid. |
| `validation := 'strict'` | All three functions | Require exact or matched fields, reject incomplete or duplicate rows, ambiguous headings and OCR scores below 60 in the relevant line or grid. Estimated text grids are excluded. |

Strict mode can reject legitimate duplicates, optional blanks and repeated prices in a single-column projection. Include an identifying column when the document supplies one. A quoted value can occur beside a different label. A high OCR score can still accompany a wrong digit. For business decisions, check document totals and identifiers separately.

Run `duckdb -bail :memory: < examples/validated-invoice.sql` with English Tesseract installed. The query first requires the invoice number, printed amount and three line items. It stages the result in a transaction and compares the sum of the line items with the printed total. The sample passes with invoice 48217 and $105.50. The test suite changes one quantity and checks that DuckDB rolls back.

### Configure an external vision provider

Only the local stdio worker exposes `VISION`. It defaults to `off`. **External requests send the entire selected page image, the extraction request and its schema to the configured endpoint.** The worker does not send the original PDF, path or other pages. Use documents you are authorized to share with that service. Review the endpoint’s retention policy and pricing first.

Set the following process environment variables before starting DuckDB. Inject the API key through a secret manager or the launching process. Keep credentials out of SQL, command history and source control.

| Variable | OpenAI-compatible Chat Completions | Anthropic Messages |
| --- | --- | --- |
| `PDF_CATALOG_EXTERNAL_PROVIDER` | `openai` | `anthropic` |
| `PDF_CATALOG_VISION_BASE_URL` | `https://api.openai.com/v1` or a compatible base URL | `https://api.anthropic.com/v1` or a compatible gateway |
| `PDF_CATALOG_VISION_API_KEY` | Bearer credential | API key |
| `PDF_CATALOG_VISION_MODEL` | A vision model ID served at that endpoint | A vision model ID served at that endpoint |
| SQL attachment setting | `VISION 'openai'` | `VISION 'anthropic'` |

The [external example](examples/vision-external.sql) makes one field request. Choose the same protocol in SQL and in the environment. The connector appends `/chat/completions` or `/messages` to the base URL. It uses direct HTTPS without redirects. Plain HTTP and omitted credentials are allowed only for loopback test servers at 127.0.0.1 or ::1. The adapters expect inline base64 PNG support, an output token limit and a JSON object in the text response. The default limit parameter is `max_tokens`. Set `PDF_CATALOG_VISION_TOKEN_PARAMETER=max_completion_tokens` for Chat Completions models that require that spelling. See the [Chat Completions interface](https://platform.openai.com/docs/api-reference/chat/create) and [Anthropic image input](https://platform.claude.com/docs/en/build-with-claude/vision). Compatibility varies by model and gateway.

For example, after supplying the key and model through your environment, use the following shell commands to select an OpenAI-compatible server.

```sh
export PDF_CATALOG_EXTERNAL_PROVIDER=openai
export PDF_CATALOG_VISION_BASE_URL=https://api.openai.com/v1
export PDF_CATALOG_VISION_MAX_CALLS=1
export PDF_CATALOG_VISION_MAX_TOKENS=2048
duckdb -bail :memory: < examples/vision-external.sql
```

### Control cost and storage

- The default cap allows **one uncached external request per UTC day** per cache directory. Failed attempts count. Retries are disabled by default. The output limit defaults to 2,048 tokens. Input images also affect fees. Set provider-side billing limits separately.
- The worker sends a PNG with a longest edge of at most 1,600 pixels. The cache key covers the PDF digest, page, provider, endpoint, model, request, token settings and schema. A local cache hit still requires Ollama to identify the installed model and revision.
- Validated replies expire after 24 hours by default. The worker encrypts them with AES-256-GCM. Set `PDF_CATALOG_VISION_CACHE_TTL_SECONDS=0` to skip storing and reusing replies. A generated key resides beside the database by default. For stronger separation supply an independent key. See the [operator settings](OPERATIONS.md) for key management, cleanup, timeouts and retries.
- Run `.venv/bin/vgi-pdf-cache stats` to see the number of stored answers, encrypted bytes and external attempts today. Run `.venv/bin/vgi-pdf-cache purge` with the workers stopped to clear replies and preserve the daily count.
- Run `make test-wheel` for a fresh installation and local provider fixtures. The tests exercise both wire protocols through DuckDB, including planning, conflicts, repeated requests from new workers and budget refusal. They need English Tesseract and use no cloud credentials.

## Follow a payroll table across three pages

The [annual report](examples/annual.pdf) is a second, fictional example. Its payroll table repeats the headings on page 2 and starts page 3 with a department. Two subtotals and a grand total also appear. Adding every number in the wages column would overstate payroll. Run [annual.sql](examples/annual.sql) for the whole example or continue in the same session.

```sql
ATTACH 'examples/annual.pdf' AS annual (
  TYPE vgi, LOCATION '.venv/bin/vgi-pdf-catalog-worker'
);
SELECT title, start_page, end_page, source FROM annual.sections ORDER BY section_id;
SELECT page, text FROM annual.read_section('Employment') WHERE element_type = 'paragraph';
SELECT * FROM annual.read_table('//section[@name="Employment"]//table[1]');
```

Employment spans pages 1 through 3. The last query returns the first physical grid in the section. Inspect the evidence for combining it with the next two.

```sql
SELECT page, label, logical_locator FROM annual.tables ORDER BY page, table_no;
SELECT page, row_no, row_type FROM annual.row_roles WHERE page <= 3 ORDER BY page, row_no;
SELECT page, col_no, marker, text, source
FROM annual.table_notes('Employee Compensation') ORDER BY line_no;
```

The asterisk on the second column links wages to a note about overtime. The source line below it is associated by proximity. Both are available in `annual.footnotes`. A unique marker on the same page can identify the source row and column. When the reference is unclear, inspect the coordinates before relying on the association.

```sql
SELECT _page, _table, _row, department, wages, bonus_rate
FROM annual.read_table('Employee Compensation', stitch := true, normalize_units := true)
ORDER BY _page, _row;
```

| Source page | Grid | Row | Department | Wages in USD | Bonus rate |
| --- | --- | --- | --- | --- | --- |
| 1 | 1 | 2 | Warehouse | 1200000 | 0.10 |
| 2 | 1 | 2 | Retail | 350000 | 0.08 |
| 3 | 1 | 1 | Delivery | 450000 | 0.06 |

`stitch := true` reads the whole continuation group containing the selected grid. It keeps rows classified as detail. To reconcile the result with the printed total, include summary rows and group by role.

```sql
SELECT _row_type, sum(wages) AS wages_usd
FROM annual.read_table('Employee Compensation', stitch := true,
                       include_totals := true, normalize_units := true)
GROUP BY _row_type ORDER BY _row_type;
```

The detail rows and grand total each give $2,000,000. Only two departments have subtotals. Adding those to the other two groups would produce $5,550,000.

The worker checks adjacent pages for matching titles, column counts and horizontal alignment. It looks for repeated headers or a continued caption and compatible numeric positions on the first data row. Repeated headings, stand-alone labels, blank rows and recognized notes are omitted from stitched reads. A matching layout can still describe a different population. Check the labels and `row_roles` before summing. A physical read without stitching keeps the original behavior.

`normalize_units := true` converts supported currency formats, grouped decimals and parenthesized negatives, applies thousands, millions or billions from nearby text, and converts percentages to ratios. The option does no currency exchange. Check `columns.semantic_type`, `unit` and `scale` against the original cells. Conflicting units or mixed numeric formats can block conversion. Both options require complete ruled grids with the default header. Use `all_varchar := true` separately to inspect original strings.

## Find fields, figures and evidence

```sql
SELECT annual.field('Report ID') AS id, annual.field('Filed')::DATE AS filed,
       annual.field('Author') AS author;
SELECT page, name, value, inferred_type, source
FROM annual.fields WHERE name = 'Office' ORDER BY page;
SELECT page, label FROM annual.select_elements('//figure');
SELECT page, text FROM annual.select_elements('//section[@name="Employment"]//paragraph');
SELECT page, issue, confidence, evidence FROM annual.extraction_issues ORDER BY page;
```

The ID stays `00017`. The date comes from a printed label, and the author comes from an AcroForm widget. The scalar lookup ignores case, returns NULL for a missing name and raises an error for conflicting values. Filter `fields` by page for the two different offices. Printed pairs use a colon or a wide gap before a numeric value. Embedded values come from page widgets. Password and signature widgets are skipped.

Section detection uses bookmarks, tagged headings, numbering and typography. `read_section` requires one exact title ignoring case and includes text from child sections. In `sections`, `parent_id` references another section. In `elements`, it references the parent element. Use `element_id` to join the two. Element paths accept a type such as `//heading`, `//table`, `//figure` or `//paragraph`, an optional title scope and a one-based position. A figure can be an image or a visible caption. A single illustration may yield both. These paths describe the extracted structure and support a limited grammar.

Warnings identify missing text, unlabeled grids, unresolved notes, mixed columns and ambiguous boundaries. Informational rows explain inferred continuations. Confidence describes the evidence for an interpretation. It is a rule-based label with no statistical calibration. Check source pages even when there are no warnings.

## Search by relevance or meaning

```sql
SELECT page, section, paragraph, score
FROM annual.search('cooperative payroll', mode := 'ranked')
ORDER BY score DESC, page, line_no LIMIT 3;
```

Ranked search uses BM25 to score words in passages and table lines. The default search still finds literal substrings. Both work offline with the base installation. For paraphrases, install the optional local model once from the project directory.

```sh
uv sync --locked --extra semantic
uv run --extra semantic python scripts/setup_semantic.py
```

The setup script downloads the [MiniLM encoder and tokenizer](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/tree/1110a243fdf4706b3f48f1d95db1a4f5529b4d41), verifies their SHA-256 hashes and stores them under `~/.cache/vgi-pdf-catalog`. Reapply the first command after a base-only environment sync, including `make check`. Start a fresh DuckDB session after changing the worker environment. With the sales report attached as `report`, run `SELECT page, paragraph, score FROM report.search('refund policy', mode := 'semantic') ORDER BY score DESC, page LIMIT 2;` to find both returns notes. The worker computes cosine similarity locally using up to 256 tokens per passage. It never downloads a model during a query. Semantic scores indicate similarity, and even unrelated passages can receive a score.

## Inspect recognized financial statements

```sql
SHOW TABLES FROM annual.financials;
SELECT reporting_period, revenue * scale AS revenue_usd,
       net_income * scale AS net_income_usd, locator
FROM annual.financials.income_statement ORDER BY reporting_period;
DETACH annual;
```

The example reports a 2024 loss of $20,000 and 2025 net income of $150,000. Values in the statement tables retain their printed units. Multiply by `scale` once. Inspect `currency` before comparing documents.

The worker recognizes selected English statement titles and line items with years or ISO periods on either axis. The schema appears when a grid yields a recognized period and metric. It can contain `income_statement`, `balance_sheet`, `cash_flow_statement` and `shareholders_equity`. Each row describes one period in one source grid. Missing or conflicting metrics can be NULL. Follow `locator` back to the printed figures. The worker does no accounting reconciliation or validation.

## How to read a different PDF

Use `SHOW TABLES FROM report.main;` to list the helpers and original grids. The following names are always present under the attachment alias.

| Relation | Contents |
| --- | --- |
| `document` | One row with title, author, SHA-256 digest, counts of pages, words, lines, links, grids, layouts and pages without text. |
| `metadata` | Original document properties as key-value pairs. |
| `pages` | Text, dimensions in points, rotation and `has_text` per page. |
| `lines`, `words` | Text and position of each extracted line or word. |
| `links` | URI annotations and their positions. The worker never follows the links. |
| `tables` | Each grid’s page, size, bounding box, locator, label, typed name in `extracted`, original text table name and combined table name. Row counts include headings. |
| `columns` | Original heading, SQL name, type and missing-value count for each combined column. Row counts exclude headings. |
| `sections`, `elements` | Heading hierarchy, document order, parent references and source evidence. |
| `fields`, `footnotes` | Printed fields, form values, notes and source references. |
| `row_roles`, `extraction_issues` | Classification of source rows and evidence for decisions that merit review. |
| `cells` | Extracted text for every cell including headings. Missing cells are NULL. |

Page, line, word, table, row and column numbers start at one. Page numbers refer to physical pages in file order. Bounding boxes use PDF points from the top left.

### Which table should I use?

- **One layout** gives you `report.data`. Its columns include `_page`, `_table` and `_row` for tracing values back to the PDF.
- **Several layouts** give you `report.data_1`, `report.data_2` and so on in order of first appearance. Check `report.tables.data_table` to see where each grid went.
- **No grids** means no generated data tables. Use `report.search`, `report.lines` or `report.pages`.
- **Each detected grid** is also available by its own name, such as `report.page_1_table_1`. It preserves each data column as text. Use `report.cells` if the first row contains data or the heading spans several rows.

The connector groups grids only when their first rows have the same nonempty, unique headings in the same order after normalizing whitespace. Case and punctuation matter. Identical headings can occur in unrelated tables. Check the units and captions before adding values. SQL names use lowercase letters and underscores, with generated names for blanks and suffixes for duplicates.

For each combined column, the connector checks every nonblank value across every contributing grid. Signed whole numbers that fit become `BIGINT`, decimal numbers become `DECIMAL` with up to 38 digits, and valid YYYY-MM-DD dates become `DATE`. Blank values become NULL. Common identifier headings, leading zeros, mixed types, currency symbols and ambiguous formats keep the column as `VARCHAR`. Use the original grid to inspect formatting or apply your own conversion.

```sql
SELECT * FROM report.page_1_table_1 ORDER BY _row;
DETACH report;
```

## Scope and limits

- The worker extracts embedded text and detects ruled grids. Decorative borders, merged cells, borderless tables and multi-column layouts can confuse it. Check the source before interpreting the values. A PDF can contain useful text even when `tables` is empty.
- Image-only pages need OCR. A false `has_text` also occurs on blank pages. Use the optional local Tesseract setup described above for scans. Embeddings run only in the optional semantic search mode.
- Use a readable local `.pdf` file. Supply a decrypted copy for password-protected documents. The worker parses the full PDF at attachment. It limits inputs to 32 MiB, 300 pages, 2,048 tables, 256 columns per grid, 16 million text and metadata characters and 500,000 combined words and cells. Per-page complexity checks also apply. These limits do not guarantee a fixed peak memory footprint.
- Each attachment identifies a specific file version. The worker keeps up to three parsed documents in memory per process. Detach and reattach to see file edits. If the original version disappears after eviction, a query can fail instead of reading new values under old headings.
- Local filenames are accepted only by the no-argument stdio executable. HTTP, launch mode and flagged invocations serve the packaged demo under the name `pdf_catalog`. Keep local file access confined to trusted SQL sessions.

## Test against annotated government reports

Run `make benchmark-icdar` separately from the offline fixtures. The [benchmark](scripts/benchmark_icdar.py) downloads and verifies a pinned [Tabula archive](https://github.com/tabulapdf/tabula-java/tree/2cdf3b4fd3f7e921dca8cc6814cdd9316be40f0f/src/test/resources/technology/tabula/icdar2013-dataset) on first use. It attaches the 67 PDFs from the [ICDAR 2013 Table Competition](https://www.tamirhassan.com/html/competition.html) through stock DuckDB 2.0.1, reads the detected grids with and without type inference and compares the extracted text with the XML annotations. PDFs stay in the local cache. The repository contains only [per-file measurements](benchmarks/icdar-2013.json).

| Measurement | Ruled grids | Also try text on pages without grids |
| --- | ---: | ---: |
| Files with candidate data | 52 of 67 | 67 of 67 |
| Reference cells recovered | 3,886 of 14,114 | 11,215 of 14,114 |
| Extracted cells matching the reference | 88.5% | 53.9% |
| Reference rows recovered | 917 of 2,580 | 1,629 of 2,580 |

These are local content checks. Each nonempty reference cell can match one extracted value on the same physical page, with Unicode and whitespace normalized. Each row must match the ordered sequence of its nonempty values. The comparison ignores table identity, bounding boxes, spans, empty positions and vertical order. A match can occur in the wrong column. These numbers measure neither full table correctness nor the official competition score.

The benchmark tries the text strategy on every page with embedded text and no detected grid, including pages containing prose. The extra matches come with many unrelated values. The connector leaves text mode off by default. Inspect candidate rows and choose bounds before analyzing a document.

The command writes `.tools/icdar-results.json` and fails on SQL errors, lost matches or additional unmatched cells in any file. To evaluate intentional changes without comparing to the baseline, run `uv run --with duckdb==2.0.1 python scripts/benchmark_icdar.py` and inspect the per-file differences.

### Compare native, OCR and vision results

After running `make benchmark-icdar`, run `uv run --with duckdb==2.0.1 python scripts/benchmark_vision.py` with Tesseract and the local vision model available. This [benchmark](scripts/benchmark_vision.py) uses only local inference. It takes the first two files in filename order for each of the EU and US series with a single annotated region of at most 60 cells. Each method processes the corresponding page without the annotated rectangle. Native and forced OCR use ruled grid detection. Vision receives the prompt “the main table on this page”. Original values and per-page counts are available in the source annotations and the [recorded results](benchmarks/vision-icdar.json), respectively. New counts go into `.tools/vision-results.json`.

| ICDAR fixture | Reference | Native matches | OCR matches | Qwen3-VL matches |
| --- | ---: | ---: | ---: | ---: |
| eu-002 | 33 | 33 | 32 | 28 |
| eu-008 | 58 | 8 | 6 | 58 |
| us-003 | 19 | 0 | 0 | 19 |
| us-005 | 10 | 10 | 10 | 10 |
| Total | 120 | 51 | 48 | 115 |

Counts compare nonempty, whitespace-normalized cell text on the same page. Duplicates count up to their reference frequency. Native and OCR each returned 55 values. Vision returned 116, including one unmatched value on us-003. The metric does not check row and column positions. This small sample tests reading a page image from an existing PDF. It does not measure general scan quality, handwriting accuracy or the reliability of external providers.

## Check difficult PDFs and scientific tables

Run `make test-pdf-corpus` from the project directory. The [test script](scripts/check_corpus.py) verifies downloaded files by SHA-256, caches them in `.tools` and compares results with the [per-file baseline](benchmarks/wide.json). It checks these groups separately.

- **37 additional [Tabula fixtures](https://github.com/tabulapdf/tabula-java/tree/2cdf3b4fd3f7e921dca8cc6814cdd9316be40f0f/src/test/resources/technology/tabula) and 85 [pdfplumber fixtures](https://github.com/jsvine/pdfplumber/tree/af4c1b149d736e876197c345a6b0378d17b3d189)** cover rotated pages, annotations, spanning cells, multiple tables, password protection and malformed inputs. Of these 122 cases, 109 open and 13 return an expected error. The tests check that the paths from `find_tables`, the typed tables in `extracted` and the numeric form of `read_table` return the same rows. They also verify two complete upstream CSVs cell by cell after removing whitespace and check individual upstream examples.
- **11 original PubMed Central PDFs** cover 25 annotated tables from the [PubTables-1M test split](https://huggingface.co/datasets/bsmock/pubtables-1m). The test takes the complete test examples in a fixed 1,024,000-byte prefix of the PDF annotation archive and retrieves matching [source PDFs](https://registry.opendata.aws/pmc-oa/) by identifier. [Checksums](benchmarks/pmc-sha256.json) pin the source versions. The sample is small and measures this connector's behavior on these files only.

In the scientific sample, ruled grids recovered 175 of 1,416 nonempty reference cells. Trying text across pages without grids raised that count to 475 while also collecting prose. A separate run supplied each annotated rectangle to text extraction and matched 956 cells within the corresponding tables. The last measurement assumes known table locations and cannot be used as an automatic detection score.

Across both commands, 200 fixture entries represent 196 distinct file contents by SHA-256. Some suites repeat the same file. Check `.tools/wide-results.json` for per-file counts after running the wider suite.

## Check grand totals on photographed receipts

Run `make benchmark-receipts` with Tesseract and the local Ollama vision model installed. The [benchmark](scripts/benchmark_receipts.py) verifies the pinned [CORD v2 dataset](https://huggingface.co/datasets/naver-clova-ix/cord-v2), uses all 100 test and 100 validation images, and renders each as a one-page PDF with a 720-pixel long edge for the model. The model receives one request for the printed grand total. OCR supplies a separate evidence check. The [per-receipt results](benchmarks/cord-v2.json) contain no images or extracted amounts. A fresh run can take an hour or more depending on the hardware.

With `qwen3-vl:4b-instruct`, all 200 receipts processed. Of 193 with a single nonempty string annotation for `total.total_price`, **181 matched exactly (93.8%)** after removing whitespace. The test split had 88 matches in 95 scored receipts. The validation split had 93 in 98. Seven receipts had no eligible reference and were excluded. Formatting differences, including decimal or thousands separators, count as errors.

Of the 193 scored responses, 44 appeared verbatim on a unique OCR line. One of these still differed from the annotated total. The other 149 responses had no independent confirmation. None had an exact matching label for the descriptive prompt, so strict mode would reject them all. This benchmark measures one transcription task in review mode. It does not establish a safe rate of automated invoice acceptance. See the [release checks](RELEASE-CHECKS.md) for the error analysis.

## Verification

```sh
make check
make test-wheel
uv run python scripts/make_sample.py
uv run python scripts/make_semantic_sample.py
uv run python scripts/make_scan.py
```

The first command runs formatting, static checks, unit tests, Haybarn SQLLogicTest over three transports and metadata checks. The second installs the wheel in an isolated environment, exercises real file attachments, scans, strict validation and both provider fixtures in stock DuckDB. The last three regenerate the sample PDFs. The project uses the [Query Farm Python starter](https://github.com/Query-farm/vgi-starter-python/tree/bfb4cba1ab63f1846b728035e2dfc829ba705e46) with vgi-python 0.55.0. Original starter examples live under `examples/starter_demo` and stay out of the installed connector.

See [LICENSE](LICENSE) for the 0BSD license.
