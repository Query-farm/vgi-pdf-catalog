-- Run make test-flights first, then start DuckDB in the project root.
-- These links use the local build and the publisher's public copy of this report.
CREATE EXTENSION REPOSITORY IF NOT EXISTS query.farm;
INSTALL AND LOAD vgi FROM query.farm;
ATTACH 'pdf_extractor' AS flight_report (
  TYPE vgi, LOCATION '.venv/bin/vgi-pdf-extractor-worker',
  PDF_PATH '.tools/flights/january.pdf',
  SOURCE_URL 'https://rosap.ntl.bts.gov/view/dot/84113/dot_84113_DS1.pdf'
);

SELECT carrier1 AS airline, flight_operations_cancelled AS cancelled,
       _row_url, _table_url
FROM flight_report.read_table('Table 6A', layout := 'report', include_links := true)
WHERE carrier1 = 'PSA AIRLINES';

SELECT value, viewer_url
FROM flight_report.cells
WHERE page = 27 AND table_no = 1 AND row_no = 26 AND col_no = 6;
