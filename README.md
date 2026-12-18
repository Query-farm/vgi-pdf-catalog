# PDF Extractor for DuckDB

In January 2025, Southwest cancelled 3,016 flights. PSA cancelled 1,899. Which airline cancelled more of its schedule? You can answer that question in DuckDB by attaching the [U.S. Department of Transportation report](https://rosap.ntl.bts.gov/view/dot/84113/dot_84113_DS1.pdf#page=27) as a read-only catalog.

Extract tables and repeated records with SQL, then check the results against the original PDF pages, words and cells.

## Try two real reports

1. Install [DuckDB CLI 2.0.1](https://duckdb.org/install/).
2. [Download the flight cancellations demo](https://github.com/Query-farm/vgi-pdf-extractor/releases/download/v0.2.4/flight-cancellations.zip) and unzip it. Open a terminal in the folder containing both PDFs.
3. Run `duckdb -bail :memory: < flights.sql` or start `duckdb` and paste the following statements.

```sql
CREATE EXTENSION REPOSITORY IF NOT EXISTS query.farm;
INSTALL AND LOAD vgi FROM query.farm;

ATTACH 'january.pdf' AS flight_report (
  TYPE vgi,
  LOCATION 'github-auto://Query-farm/vgi-pdf-extractor'
);

SELECT page, label FROM flight_report.find_tables('flight cancellations');

SELECT carrier1 AS airline,
       flight_operations_cancelled AS cancelled,
       round(100.0 * cancelled / flight_operations_scheduled, 2) AS pct
FROM flight_report.read_table('Table 6A', layout := 'report')
ORDER BY cancelled / flight_operations_scheduled DESC
LIMIT 3;
```

PSA cancelled 9.00% of its flights, compared with Southwest’s 2.86%. Open page 27 to check the printed counts. Now try `SHOW TABLES FROM flight_report.extracted;` or [join December and January](examples/flights/flights.sql) to see whose rate rose most. The table moves between reports, so we select it by caption.

VGI downloads and caches a self-contained worker for Apple Silicon Macs, Linux (x64 or ARM64) and Windows x64. The PDFs stay on your machine. To reproduce this release exactly, use `github-auto://Query-farm/vgi-pdf-extractor@v0.2.4` as the location. This example requires no account, OCR engine or AI model. Substitute a local filename for `january.pdf` to explore your own document. Start with `SELECT * FROM flight_report.tables;` to inspect its layout.

The worker uses [pdfplumber](https://github.com/jsvine/pdfplumber) to extract text and ruled tables locally. OCR and local vision are optional. External vision requires explicit configuration. For unattended imports, start with the [production checklist](OPERATIONS.md) and [validated invoice](examples/validated-invoice.sql).

### When a heading spans several lines

The January table has six visible columns. Its PDF stores a banner, split headings and empty spacers across twelve grid rows and nine grid columns. With `layout := 'report'`, the worker looks for two consecutive labeled rows with at least two numeric measures, joins the heading fragments above them, skips empty spacers and recognizes US digit grouping. It preserves physical `_page`, `_table` and `_row`. The printed footnote on the carrier heading becomes the final 1 in `carrier1`.

Use `include_totals := true` to retain summary rows and inspect `_row_type`. Leave it off when summing individual airlines. Use `all_varchar := true` for original cell strings. Report layout handles one ruled table at a time. It rejects ambiguous headings, multiline measures and irregular records. Check `cells` or use the default grid layout for mixed text, identifiers, decimal commas and other layouts. Original tables and cells stay available.

## Upgrading from PDF Catalog

Use `github-auto://Query-farm/vgi-pdf-extractor` for new queries. Existing `vgi-pdf-catalog` URLs and the `pdf_catalog` demo name still work. For a pinned release before v0.2.4, keep the original URL. File attachments and table names are unchanged.

If you already have a source checkout, keep using it. Update the Git remote with `git remote set-url origin https://github.com/Query-farm/vgi-pdf-extractor.git` if you use HTTPS. Existing environment variables and caches keep their original names. If an in-place upgrade removes the old launcher or `vgi-pdf-cache`, run `uv sync --locked --reinstall-package vgi-pdf-extractor-worker` in the checkout to restore both commands. This step applies only to source installations.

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
  LOCATION '.venv/bin/vgi-pdf-extractor-worker'
);
```

To read your own PDF, replace the filename. Use absolute paths for the PDF and executable when starting DuckDB elsewhere. Double any single quote in a path. You can attach several documents under different aliases and join them.

## Query repeated records

Record extraction requires version 0.2.2 or later. The [records demo](https://github.com/Query-farm/vgi-pdf-extractor/releases/download/v0.2.4/records.zip) includes three fictional PDFs and a SQL walkthrough. Extract the folder and run `duckdb -bail :memory: < records.sql` there. The SQL below uses the [source build](#build-from-source).

A personnel directory can print one employee after another, each with four labeled lines. A page break can even split a person’s name from their salary. Open the [fictional directory](examples/directory.pdf) and find employee 00103. The name is on page one and the salary is on page two. To count employees by department we need one row per employee.

After loading VGI as above, try the following in DuckDB. The [complete walkthrough](examples/records.sql) also includes invoices and nested shipping labels.

```sql
ATTACH 'examples/directory.pdf' AS directory (
  TYPE vgi, LOCATION '.venv/bin/vgi-pdf-extractor-worker'
);
SELECT * FROM directory.record_types ORDER BY kind;
```

Each row describes one detected record type. **The `kind` column gives you the table name to use under `records`.** For this directory the worker found three employees across two pages, each starting with the label “Employee ID”.

| kind | records | pages | starts_with | parent_kind |
| --- | ---: | --- | --- | --- |
| employee | 3 | 1–2 | Employee ID | NULL |

Use that table directly to check the page break and calculate the averages.

```sql
SELECT employee_id, name, department, annual_salary, _page, _end_page, _validation
FROM directory.records.employee ORDER BY employee_id;

SELECT department, count(*) AS employees, avg(annual_salary) AS average_salary
FROM directory.records.employee
GROUP BY department ORDER BY department;
```

The reader groups labeled fields in physical order. Employee 00103 has a salary of 118000 and a page range of 1–2. Identifiers stay as text so their leading zeros survive. The worker infers exact decimals for recognized amounts and quantities when all nonblank values parse. Other fields default to text. Inspect the inferred types with `DESCRIBE directory.records.employee`.

### What if the list is empty?

Both `SELECT * FROM directory.record_types;` and `SHOW TABLES FROM directory.records;` work on every attachment. An empty result means the worker found no automatic matches. Check which labels repeat.

```sql
SELECT name, count(*) AS occurrences
FROM directory.fields
GROUP BY name ORDER BY occurrences DESC, name;
```

Choose a label that starts each block and use it as `starts_with` below. You can call `read_records` from either `main` or `records`, even if discovery returned no tables. If the label is missing from `fields`, inspect `lines` or try [local OCR](#recover-text-and-tables-locally) for a scan.

### Specify the boundaries for a repeatable import

```sql
SELECT employee_id, department, annual_salary, _page, _end_page
FROM directory.read_records(
  starts_with := 'Employee ID', ends_with := 'Annual salary',
  columns := {'Employee ID':'VARCHAR', 'Name':'VARCHAR',
              'Department':'VARCHAR', 'Annual salary':'DECIMAL(12,2)'},
  required_fields := 'Employee ID,Name', expected_rows := 3, validation := 'strict'
)
ORDER BY employee_id;
```

Choose either a discovered `kind` or a literal `starts_with` field. The latter matches whole labels after case folding and punctuation normalization. For example, `Employee ID` becomes `employee_id`. A trailing number sign in a label such as `Invoice #` becomes `_number`. Each new occurrence starts a block. A blank start label still separates records and gets a warning. An optional `ends_with` includes the final field and excludes subsequent material. Otherwise the block continues until the next start or the end of the document. The `page` option selects records **starting** on that physical page, including evidence that continues onto later pages.

The optional `columns` struct or JSON object maps up to 64 labels to `VARCHAR`, `INTEGER`, `BIGINT`, `DECIMAL(p,s)` through precision 38, `DATE` (YYYY-MM-DD) or `BOOLEAN` (true or false). Use unique normalized names up to 63 characters. Keep identifiers as `VARCHAR`. Decimals accept supported currency symbols and thousands separators. Mixed currencies within a decimal column, overflow and values requiring rounding produce NULL and a warning.

- The default `validation := 'review'` retains candidates. Missing, duplicate or invalid fields yield NULL. Check `_validation`, `_method`, `_confidence` and `_record_url` before using a value. Confidence describes the evidence and is not a probability.
- `validation := 'strict'` rejects empty selections and records with warnings, including missing projected fields, conflicting identifiers, ambiguous boundaries and low OCR scores. Use an explicit schema to check for labels missing from every block. Checks apply before SQL filters and limits.
- `required_fields` is an optional comma-separated list of labels that must each have one usable value even in review mode. A positive `expected_rows` enforces a known count. Both checks raise errors on failure. When troubleshooting, remove these checks and use review mode.
- Use `output := 'fields'` or `output := 'issues'` with the same boundaries and columns to inspect an explicit read. The automatic equivalents are `main.record_fields` and `main.record_issues`. Join by `_record_id` within one snapshot. Fields retain source values, positions, page links and identifiers for lines or table cells. A warning links to the affected field when possible. See [how to investigate a rejected record](OPERATIONS.md#investigate-a-rejected-record).

Discovery uses common identifiers such as invoice numbers, employee IDs, SKUs, claims and case numbers. When none are present, recurring label pairs can suggest a kind. Inspect `main.fields` for printed labels, spaced numeric fields and PDF form fields, or `main.lines` for unrecognized text. Discovery can miss records, especially with free text, multiple columns, repeated page headings or missing identifiers. Compare against independent counts. Explicit blocks allow up to 256 observations each.

### Check invoices and join their line items

The [three invoices](examples/invoices.pdf) contain five purchases. Two invoices share page one. The third spans two pages. Joining by page would assign some purchases to the wrong invoice.

```sql
ATTACH 'examples/invoices.pdf' AS bills (
  TYPE vgi, LOCATION '.venv/bin/vgi-pdf-extractor-worker'
);
SELECT * FROM bills.record_types ORDER BY kind;
```

| kind | records | pages | starts_with | parent_kind |
| --- | ---: | --- | --- | --- |
| invoice | 3 | 1–3 | Invoice number | NULL |
| line_item | 5 | 1–3 | NULL | invoice |

The `pages` column includes continuation pages. A NULL `starts_with` means there is no single starting label. Here the line items come from table rows. Their `parent_kind` tells you to join each line to an invoice.

```sql
SELECT invoice_number, supplier, invoice_total, _total_status
FROM bills.records.invoice ORDER BY invoice_number;

SELECT page, field_name, issue, viewer_url FROM bills.record_issues;
```

For a checked import, pass the same `kind` to `read_records`. Here we require three invoices and check every total before joining the lines.

```sql
SELECT i.invoice_number, i.supplier, i.invoice_total,
       sum(l.quantity * l.unit_price) AS line_sum, i._total_status
FROM bills.read_records(kind := 'invoice', reconcile := true,
                        validation := 'strict', expected_rows := 3) AS i
JOIN bills.records.line_item AS l ON i._record_id = l._parent_id
GROUP BY ALL ORDER BY i.invoice_number;
```

The line sums are 23.50, 9.00 and 36.00. To calculate supplier spend, sum `invoice_total` directly from `bills.records.invoice` so a two-line invoice contributes only once.

The worker links recognized grids with description, quantity and unit price columns to the current invoice. It checks any printed line amounts and compares the exact sum of quantity times unit price with a single printed invoice total. Inspect `_computed_total` (decimal text) and `_total_status` (matched, mismatch, incomplete or NULL when no lines were recognized). Use `reconcile := true` to require a match on **every** selected invoice. Taxes, discounts, shipping and rounding adjustments need separate business rules.

For custom nested blocks, read the parents and children separately. In the [shipment manifest](examples/shipments.pdf) both shipments have a package P1. The [SQL walkthrough](examples/records.sql) uses `starts_with := 'Package ID', parent_starts_with := 'Shipment ID'` to associate each package with the preceding shipment. Join the child's `_parent_id` to the parent's `_record_id`. The two shipments weigh 5 kg and 4 kg. If the heading changes from “Shipment ID” to “Shipment number”, the next package gets a NULL parent and a `parent_label_changed` warning. Strict mode rejects the read. Check the heading before assigning the package. An orphan package gets a warning. Identifiers refer to physical occurrences within a snapshot. Retain the document digest and business keys for comparisons across files.

### Use scans and optional vision

[Local OCR](#recover-text-and-tables-locally) makes recognized labels available to the same reader. Automatic discovery and native record queries never call a model. To send one page image to a [configured vision provider](#read-a-page-image-with-a-vision-model), explicitly request `method := 'vision'` with `page`, `starts_with` and `columns` including the start label. For example, on the scanned invoice attached with vision enabled, run

```sql
SELECT invoice_number, amount_due, _method, _model, _validation
FROM invoice.read_records(
  method := 'vision', page := 1, starts_with := 'Invoice number',
  columns := {'Invoice number':'VARCHAR', 'Amount due':'DECIMAL(12,2)'}
);
```

Vision supports up to 100 records and 1,024 fields on one page. It has no custom end boundary, nested grouping or invoice reconciliation. A match requires agreement with local evidence on count, order and requested values. Strict reads reject conflicts and vision-only results. An image sent to an external provider includes everything visible on the page. Review provider and cache settings before using sensitive documents.

## Read a pivot table from a PDF

Open the [sample shipping report](examples/pivot.pdf). North shipped 78 cases. How many shipped in the first half of **2025**? The year appears once above both quarter columns. North appears once beside both products. Summing every number on the page would also count the same shipments in the margins.

After `make build`, run the [complete example](examples/pivot.sql) from the project directory, or use the following SQL in the DuckDB session above. These options require version 0.2.2 or later.

```sql
ATTACH 'examples/pivot.pdf' AS shipments (
  TYPE vgi, LOCATION '.venv/bin/vgi-pdf-extractor-worker'
);

SELECT region, product, column_group AS sales_year, column_label AS quarter,
       value AS cases, _row, _col, _cell_url
FROM shipments.read_table('Quarterly shipments', layout := 'pivot',
                          header_row := 2, row_headers := 2, include_links := true)
WHERE region = 'North' AND column_group = '2025'
ORDER BY _row, _col;
```

The four observations are 14 and 16 cases of apples, then 7 and 8 cases of pears. That gives **45 cases**. Use `_cell_url` to check an individual number against the PDF. The viewer determines how it displays a selected region.

- `header_row := 2` says the last heading row is row two. The first row supplies `column_group` (year) and the second supplies `column_label` (quarter).
- `row_headers := 2` says the two leftmost columns identify the observation. The worker carries a region down through blank cells and a year across blank headings. A stand-alone region heading can also introduce a block of products.
- Each argument defaults to one. For deeper nesting, specify the full heading depth and the number of left-hand dimensions. With three heading rows, a year, half-year and quarter appear in `column_group`, `column_group_2` and `column_label`. Additional parent levels continue the numbering. With one heading row, only `column_label` appears on the column axis. Blank corner headings get `row_group` or `row_label` in review mode. Strict mode requires printed names.
- Use a single ruled grid. Duplicate label combinations and missing leaf labels need inspection in `cells`. Check that blank parent labels really indicate a shared group. Inspect the original grid for irregular spans or mixed measures. The worker bounds the size of expanded dimensions and labels.

### Verify the margins before adding values

By default, the pivot returns 16 detail cells. Use `include_totals := true` to see all 35 cells, including the 19 printed summary cells. The worker recognizes English labels such as “North total”, “Subtotal” and “Grand total” on either axis. Use `sum_columns := 'value'` only when the values can be added in both directions.

```sql
SELECT region, product, value AS printed, _sum_value AS recomputed,
       _detail_count, _total_status
FROM shipments.read_table(1, 1, layout := 'pivot', header_row := 2, row_headers := 2,
                          include_totals := true, sum_columns := 'value')
WHERE _row_type <> 'detail' AND _column_type = 'grand_total'
ORDER BY _row;
```

North and South reconcile to 78 and 130 from eight detail cells each. The bottom-right 208 comes directly from all 16 details. The worker excludes other printed totals from every calculation. For a subtotal at the intersection of two groups, it uses only cells belonging to both groups.

### Verify selected columns in a report

In the January flight report, an airport can serve many airlines, and cancellation rates have different denominators. Only scheduled and cancelled counts belong in this check. Run `make test-flights` to get the verified PDFs, then use the local worker.

```sql
ATTACH '.tools/flights/january.pdf' AS dot (
  TYPE vgi, LOCATION '.venv/bin/vgi-pdf-extractor-worker'
);

SELECT _row, _row_type, _detail_count, _total_status,
       flight_operations_scheduled, _sum_flight_operations_scheduled,
       flight_operations_cancelled, _sum_flight_operations_cancelled
FROM dot.read_table('Table 6A', layout := 'report', include_totals := true,
                    sum_columns := 'flight_operations_scheduled,flight_operations_cancelled')
WHERE _total_status IS NOT NULL;
```

The label “TOTAL AIRPORTS SERVED” identifies a summary row. The 14 airline rows independently sum to 539,747 scheduled flights and 16,312 cancellations. The same option works with `stitch := true` across pages. In report and stitched layouts, a subtotal covers detail since the previous subtotal. A final grand total covers all details. Use pivot layout for explicit parent groups.

- `matched` means every requested sum equals its printed value. `mismatch` indicates a difference. `incomplete` means a value could not be verified, for example a blank detail cell. The `_sum_` columns contain exact decimal text. Missing inputs never count as zero.
- If a final detail row with an unrecognized label matches the sums of two or more selected columns over at least two prior detail rows, it stays in the result as `possible_total`. Review its label before aggregating. A numerical coincidence alone cannot establish its meaning.
- With `sum_columns`, strict mode fails before SQL filtering on any unresolved check. Hiding totals also fails on unresolved checks. To investigate, request `include_totals := true` with the default review mode. A request with no checkable summary or candidate raises an error.
- `expected_rows` is optional. It counts the returned observations, including any requested summaries, before DuckDB applies filters. It checks the size of the result independently of the arithmetic.

## Try five PDFs with unusual headings

The [walkthrough](examples/irregular.sql) uses five original PDFs from the [pinned Tabula test collection](https://github.com/tabulapdf/tabula-java/tree/2cdf3b4fd3f7e921dca8cc6814cdd9316be40f0f/src/test/resources/technology/tabula), including three ICDAR competition documents. From the project root, run the following commands. The first verifies the archive by SHA-256, places the files under `.tools/table-examples/` and tests the queries with the local worker. These features require a source build.

```sh
make test-layouts
duckdb -bail :memory: < examples/irregular.sql
```

### Three dates in one cell

Open page 2 of `us-004.pdf`. A mortgage analyst wants to know how residential loans changed over time. The printed dates look separate. Inside the PDF, all three share one box, and the columns underneath repeat the same two labels for amounts in thousands and percentages.

Start DuckDB in the project root after running `make test-layouts`. Ask the worker what it found.

```sql
CREATE EXTENSION REPOSITORY IF NOT EXISTS query.farm;
INSTALL AND LOAD vgi FROM query.farm;

ATTACH '.tools/table-examples/us-004.pdf' AS loans (
  TYPE vgi, LOCATION '.venv/bin/vgi-pdf-extractor-worker'
);

SELECT page, table_no, suggested_layout, suggested_header_row,
       suggested_row_headers, layout_reason
FROM loans.find_tables('//table');
```

The same hints appear in `loans.tables`. Here they suggest a pivot with two heading rows and one left-hand label. The worker checks whether the words in the merged heading line up with repeated groups of child columns. Each group must have a distinct centered label, and the words must reproduce the original text in order. If a proposed pivot has ambiguous axes, discovery suggests `grid` with `header_row := 0` so you can inspect the source. A recommendation never changes the default read.

```sql
SELECT _row_group, loan_type, column_group AS reporting_date,
       column_label AS measure, value, _cell_url
FROM loans.read_table(2, 1, layout := 'pivot', header_row := 2,
                      include_links := true, validation := 'strict')
WHERE loan_type = '1-4 family residential mortgage'
ORDER BY _col;
```

You should see three pairs of values. At the end of 2009, the balance was 4,151,000 in thousands of dollars and the share was 25.0%. In June 2011 those values were 3,925,000 and 24.9%. Keep amounts and percentages separate. The [test](scripts/check_layouts.py) compares 66 values and their headings with the original annotations, then checks their groups and source links.

With one row label, a caption above visibly indented records can supply `_row_group`. Here the first four loan types belong to “Real estate loans”. The next row returns to the left margin, so “Commercial & Industrial” has a NULL group. This is a layout inference. Verify the boundary in the PDF before using it in a report.

### Three scenarios inside a single grid

On page 1 of `spanning_cells.pdf`, each scenario has its own caption followed by the same headings for 2007 through 2011. The first grid contains three such blocks. A single choice of `header_row` would leave two extra headings in the data.

```sql
ATTACH '.tools/table-examples/spanning_cells.pdf' AS servers (
  TYPE vgi, LOCATION '.venv/bin/vgi-pdf-extractor-worker'
);

SELECT _section_no, _section, count(*) AS records, sum(c_2011) AS total_2011
FROM servers.read_table(1, 1, layout := 'sections', validation := 'strict')
GROUP BY ALL ORDER BY _section_no;
```

Each block has five records. The three sums in printed order are 8,461, 6,810 and 7,289. Filter by `_section` or `_section_no` to select one scenario. Physical `_row` values and optional row links still point to the original lines.

Use this layout for a single ruled grid starting with a caption in the first column. Every block must have a caption, matching complete headings and data. The worker stacks records in printed order and keeps any printed totals in each block. Check for summary rows before aggregating. The separate `sections` catalog table describes headings across the entire document.

### Missing observations, accounting signs and multiple tables

The remaining queries in [irregular.sql](examples/irregular.sql) demonstrate three more cases.

- **European retail statistics** on page 9 of `eu-004.pdf` place 1993 and 1994 under two different headings. With `missing_values := '..'`, 43 detail cells are numeric and 13 are NULL. A missing observation still prevents a verified sum.
- **Japanese financial statements** in `twotables.pdf` show treasury stock as `△747`. With `accounting := true` the value becomes `-747`. The same option recognizes `▲`, a Unicode minus sign, parenthesized negatives and comma-grouped numbers with a decimal point. Select `missing_values := '―'` separately to interpret the printed horizontal bar as NULL. The original symbol remains available in `cells`.
- **The survey** in `eu-025.pdf` has three grids on page 2. Selecting the first returns six observations under a single question that spans three responses.

Missing markers are case-sensitive literals separated by a vertical bar, for example `missing_values := '..|N/A|―'`. Matching trims exterior whitespace. Both data options are opt-in for a single native read. They cannot be combined with `all_varchar`, stitching, vision or unit normalization. Strict validation rejects missing detail values. Use review mode to inspect incomplete records.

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

## Link a result to the original table

With the worker built from this checkout, select `viewer_url` from `tables` or `find_tables()`. For a local file the link includes its absolute path, so keep it local. The packaged sales example returns NULL to avoid exposing the installation directory.

To send a link to an editor, supply the publisher’s URL for the **same edition** of the PDF. Use the named catalog with `PDF_PATH` when passing attachment options. Run `make test-flights` to download the verified reports, then run this example from the project root in a fresh DuckDB session.

```sql
CREATE EXTENSION REPOSITORY IF NOT EXISTS query.farm;
INSTALL AND LOAD vgi FROM query.farm;
ATTACH 'pdf_extractor' AS flight_report (
  TYPE vgi, LOCATION '.venv/bin/vgi-pdf-extractor-worker',
  PDF_PATH '.tools/flights/january.pdf',
  SOURCE_URL 'https://rosap.ntl.bts.gov/view/dot/84113/dot_84113_DS1.pdf'
);
SELECT page, label, viewer_url FROM flight_report.find_tables('flight cancellations') ORDER BY page;
SELECT viewer_url FROM flight_report.tables WHERE page = 27 AND table_no = 1;
```

The second query links to [Table 6A on page 27](https://rosap.ntl.bts.gov/view/dot/84113/dot_84113_DS1.pdf#page=27&viewrect=70,92,652,286). The [PDF fragment](https://www.rfc-editor.org/rfc/rfc8118.html#section-3) gives the physical page and the rectangle’s left, top, width and height in points. Viewer support varies. If the viewer ignores the rectangle, use the page and caption to locate the grid. Keep `locator` for reading the exact grid in SQL.

The worker only constructs links. It never fetches or verifies `SOURCE_URL` and never uploads the PDF. Use an HTTPS address without credentials, a query string or a fragment.

### Cite a row or a single number

Your editor wants to check PSA’s 1,899 cancellations. In the same session, run these [citation queries](examples/flights/citations.sql).

```sql
SELECT carrier1 AS airline, flight_operations_cancelled AS cancelled,
       _row_url, _table_url
FROM flight_report.read_table('Table 6A', layout := 'report', include_links := true)
WHERE carrier1 = 'PSA AIRLINES';

SELECT value, viewer_url
FROM flight_report.cells
WHERE page = 27 AND table_no = 1 AND row_no = 26 AND col_no = 6;
```

Open [the entire PSA row](https://rosap.ntl.bts.gov/view/dot/84113/dot_84113_DS1.pdf#page=27&search=PSA%20AIRLINES%2094%2021094%201899%209.0%2014&phrase=true&viewrect=70,330,652,13:~:text=PSA%20AIRLINES%2094%2021094%201899%209.0%2014) or [just the cancellation count](https://rosap.ntl.bts.gov/view/dot/84113/dot_84113_DS1.pdf#page=27&search=1899&phrase=true&viewrect=428,330,95,13:~:text=21094-,1899,-9.0). The count appears again on page 29. The second link includes the neighboring values 21094 and 9.0 to help a viewer identify the correct occurrence. The original PDF stays unchanged.

| Where to look | Citation |
| --- | --- |
| Both forms of `read_table`, plus `extract_data` | Set `include_links := true` to append `_row_url` and `_table_url`. The default result columns stay unchanged. Stitched tables use each row’s physical page. |
| `cells`, `fields`, `extract_fields`, `lines` and `search` | Select `viewer_url` to check a cell, field or matching passage. |
| `elements`, `select_elements`, `read_section`, `footnotes` and `table_notes` | Select `viewer_url` to locate a paragraph, heading, table or note. |
| Recognized tables in `financials` | Use `viewer_url` for the statement and a column such as `net_income_url` for the source cell in printed units. A missing or ambiguous metric has a NULL citation. |

A link can contain **printed text, surrounding words and an absolute local path**. Review it before sharing. For a public PDF, use `SOURCE_URL` with the matching local file as shown above. To omit text, share a table link or just the page.

Highlighting is best effort. The worker uses text search and a text fragment when the phrase can be located in the embedded text. Repeated, missing or long passages can fall back to a rectangle or the page. Image-only scans have no searchable text layer. Estimated text grids and unverified model rows get page links only. Always check the page and printed value, particularly when a viewer ignores part of the link.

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

The [sample invoice](examples/scanned-invoice.pdf) contains one grayscale image and no text layer. The question is whether its item quantities and prices add up to the printed amount due. Both OCR and agent assistance are off by default. The local stdio worker accepts these options when you attach the registered catalog name `pdf_extractor` and supply the filename in `PDF_PATH`. The ordinary filename attachment still works for documents with embedded text.

### Recover text and tables locally

Install the Tesseract executable and its English language data, then verify that `tesseract --list-langs` includes `eng`. After building the worker, run [scan.sql](examples/scan.sql) from the project directory.

```sh
duckdb -bail :memory: < examples/scan.sql
```

The script attaches the scan with `OCR 'auto'`, checks the text source and lists the detected grids. It then runs the following calculation.

```sql
ATTACH 'pdf_extractor' AS invoice (
  TYPE vgi, LOCATION '.venv/bin/vgi-pdf-extractor-worker',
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
ATTACH 'pdf_extractor' AS receipt (
  TYPE vgi, LOCATION '.venv/bin/vgi-pdf-extractor-worker',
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
  TYPE vgi, LOCATION '.venv/bin/vgi-pdf-extractor-worker'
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

The setup script downloads the [MiniLM encoder and tokenizer](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/tree/1110a243fdf4706b3f48f1d95db1a4f5529b4d41), verifies their SHA-256 hashes and stores them under `~/.cache/vgi-pdf-extractor`. Reapply the first command after a base-only environment sync, including `make check`. Start a fresh DuckDB session after changing the worker environment. With the sales report attached as `report`, run `SELECT page, paragraph, score FROM report.search('refund policy', mode := 'semantic') ORDER BY score DESC, page LIMIT 2;` to find both returns notes. The worker computes cosine similarity locally using up to 256 tokens per passage. It never downloads a model during a query. Semantic scores indicate similarity, and even unrelated passages can receive a score.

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
| `record_types` | One row per detected kind with the table name under `records`, count, pages, starting label and parent kind. |
| `record_fields`, `record_issues` | Field evidence and warnings for the [detected records](#query-repeated-records). |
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
- Local filenames are accepted only by the no-argument stdio executable. HTTP, launch mode and flagged invocations serve the packaged demo under the name `pdf_extractor`. Keep local file access confined to trusted SQL sessions.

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

## Record accuracy and release checks

The [native benchmark](benchmarks/record-cases.json) pairs each detected record with a manually transcribed identifier and checks each requested value. [Additional cases](benchmarks/record-layouts.json) cover adjacent columns and wrapped contact fields. A correct result for these labels does not establish that every record in an unfamiliar PDF was found. Use an independent count and inspect warnings before importing.

See [release checks](RELEASE-CHECKS.md) for results, rejected documents and the limits of the benchmark. The [operations guide](OPERATIONS.md) covers deployment and investigating failed reads. Normal validation runs without a model server.

## Verification

```sh
make check
make test-wheel
make test-records
uv run python scripts/make_record_examples.py
uv run python scripts/make_sample.py
uv run python scripts/make_semantic_sample.py
uv run python scripts/make_scan.py
uv run python scripts/make_pivot_sample.py
```

The first command runs formatting, static checks, unit tests, Haybarn SQLLogicTest over three transports and metadata checks. The second installs the wheel in an isolated environment, exercises real file attachments, scans, strict validation and both provider fixtures in stock DuckDB. The third runs just the record walkthrough and regression checks. The last five regenerate the sample PDFs. The project uses the [Query Farm Python starter](https://github.com/Query-farm/vgi-starter-python/tree/bfb4cba1ab63f1846b728035e2dfc829ba705e46) with vgi-python 0.55.0. Original starter examples live under `examples/starter_demo` and stay out of the installed connector.

See [LICENSE](LICENSE) for the 0BSD license.
