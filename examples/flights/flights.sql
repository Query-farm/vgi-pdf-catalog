-- Run inside the unzipped directory with DuckDB 2.0.1 and uv on PATH.
-- The first run downloads VGI, Python 3.14 and the versioned worker.
CREATE EXTENSION REPOSITORY IF NOT EXISTS query.farm;
INSTALL AND LOAD vgi FROM query.farm;

ATTACH 'january.pdf' AS flight_report (
  TYPE vgi,
  LOCATION 'uvx --python 3.14 --from https://github.com/Query-farm/vgi-pdf-catalog/releases/download/v0.2.0/vgi_pdf_catalog_worker-0.2.0-py3-none-any.whl vgi-pdf-catalog-worker'
);

-- To browse every grid interactively, run SHOW TABLES FROM flight_report.extracted;
SELECT page, table_no, label
FROM flight_report.find_tables('flight cancellations')
ORDER BY page;

-- Use the airline operating the flight. The 1 in carrier1 is a printed footnote.
CREATE TEMP TABLE jan_flights AS
SELECT carrier1 AS airline,
       flight_operations_scheduled AS scheduled,
       flight_operations_cancelled AS cancelled,
       _page, _row
FROM flight_report.read_table('Table 6A', layout := 'report',
                        validation := 'strict', expected_rows := 14);

-- First check our denominator against the printed total on page 27.
SELECT count(*) AS airlines, sum(scheduled) AS scheduled,
       sum(cancelled) AS cancelled,
       round(100.0 * sum(cancelled) / sum(scheduled), 2) AS pct
FROM jan_flights;

-- Which airline had the most cancellations?
SELECT airline, scheduled, cancelled
FROM jan_flights
ORDER BY cancelled DESC, airline
LIMIT 3;

-- Which airline cancelled the largest share of its schedule?
SELECT airline, scheduled, cancelled,
       round(100.0 * cancelled / scheduled, 2) AS pct
FROM jan_flights
ORDER BY cancelled / scheduled DESC, airline
LIMIT 3;

-- Check the underlying text in the original row.
SELECT col_no, value
FROM flight_report.cells
WHERE page = 27 AND table_no = 1 AND row_no = 26
  AND nullif(trim(value), '') IS NOT NULL
ORDER BY col_no;

-- The same table was on a different page the previous month.
ATTACH 'december.pdf' AS prior_report (
  TYPE vgi,
  LOCATION 'uvx --python 3.14 --from https://github.com/Query-farm/vgi-pdf-catalog/releases/download/v0.2.0/vgi_pdf_catalog_worker-0.2.0-py3-none-any.whl vgi-pdf-catalog-worker'
);

CREATE TEMP TABLE dec_flights AS
SELECT carrier1 AS airline,
       flight_operations_scheduled AS scheduled,
       flight_operations_cancelled AS cancelled,
       _page, _row
FROM prior_report.read_table('Table 6A', layout := 'report',
                         validation := 'strict', expected_rows := 15);

-- Check for missing keys and duplicate names in either month before joining.
SELECT airline, count(DISTINCT d._row) AS dec_rows,
       count(DISTINCT j._row) AS jan_rows
FROM dec_flights d FULL JOIN jan_flights j USING (airline)
GROUP BY airline
HAVING dec_rows <> 1 OR jan_rows <> 1
ORDER BY airline;

-- Compare the same operator in both months. Round only for display.
WITH rates AS (
  SELECT airline,
         100.0 * d.cancelled / d.scheduled AS dec_pct,
         100.0 * j.cancelled / j.scheduled AS jan_pct
  FROM dec_flights d JOIN jan_flights j USING (airline)
)
SELECT airline, round(dec_pct, 2) AS dec_pct,
       round(jan_pct, 2) AS jan_pct,
       round(jan_pct - dec_pct, 2) AS change_pp
FROM rates
ORDER BY jan_pct - dec_pct DESC, airline
LIMIT 3;
