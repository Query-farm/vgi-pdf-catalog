-- Run in the vgi-pdf-extractor project directory with DuckDB 2.0.1.
CREATE EXTENSION REPOSITORY IF NOT EXISTS query.farm;
INSTALL AND LOAD vgi FROM query.farm;

ATTACH 'src/pdf_catalog_worker/sales.pdf' AS report (
  TYPE vgi,
  LOCATION '.venv/bin/vgi-pdf-extractor-worker'
);

-- Discover the typed tables in this PDF. Pick the first name from the list.
SHOW TABLES FROM report.extracted;
DESCRIBE report.extracted.page_001_table_01;
SELECT * FROM report.extracted.page_001_table_01 ORDER BY _row;

-- Search across pages, then choose the unique Q2 heading.
SELECT page, label, label_source, locator FROM report.find_tables('sales') ORDER BY page, table_no;
SELECT product, units, unit_price FROM report.read_table('Q2') ORDER BY product;

-- Find tables by column name and use the path of the second grid.
SELECT locator FROM report.find_tables('//table[column/@name="unit_price"]') ORDER BY page, table_no;
SELECT sum(units) AS q2_units FROM report.read_table('/document/page[2]/table[1]');

-- Each page of this fictional report covers one quarter.
SELECT title, page_count, table_count, dataset_count FROM report.document;
SELECT page, text FROM report.lines WHERE line_no = 1 ORDER BY page;

-- Check the terms before calculating sales. The note appears in both quarters.
SELECT page, line_no, text FROM report.search('returns') ORDER BY page, line_no;

-- Both grids feed report.data. Inspect the inferred types before doing arithmetic.
SELECT page, extracted_name, table_name, data_table FROM report.tables ORDER BY page, table_no;
SELECT heading, column_name, data_type, null_count
FROM report.columns ORDER BY data_table, col_no;

-- Let DuckDB pick the last page containing a grid. No generated table names are needed.
SET VARIABLE last_pdf_page = (SELECT max(page) FROM report.tables);
SELECT product, units, unit_price
FROM report.read_table(getvariable('last_pdf_page'), 1)
ORDER BY product;

-- The unit prices in this report are US dollars. Keep exact cents.
SELECT _page, sum(units * unit_price) AS revenue_usd
FROM report.data
GROUP BY _page
ORDER BY _page;

-- Which product gained the most units from Q1 to Q2?
SELECT product,
       sum(units) FILTER (_page = 1) AS q1,
       sum(units) FILTER (_page = 2) AS q2,
       q2 - q1 AS gain
FROM report.data
GROUP BY product
ORDER BY gain DESC, product;

-- Trace the winning product's Q2 quantity back to the extracted cell.
SELECT c.page, c.table_no, c.row_no, c.col_no, c.value
FROM report.data d
JOIN report.cells c
  ON (d._page, d._table, d._row) = (c.page, c.table_no, c.row_no)
WHERE d.product = 'Apples' AND d._page = 2 AND c.column_name = 'units';

DETACH report;
