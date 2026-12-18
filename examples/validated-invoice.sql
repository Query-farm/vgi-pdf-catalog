-- Requires Tesseract with English data. Run in a fresh DuckDB session with -bail.
-- The sample supplier always prints three items and a dollar total with two decimals.
CREATE EXTENSION REPOSITORY IF NOT EXISTS query.farm;
INSTALL AND LOAD vgi FROM query.farm;

ATTACH 'pdf_extractor' AS invoice (
  TYPE vgi,
  LOCATION '.venv/bin/vgi-pdf-extractor-worker',
  PDF_PATH 'examples/scanned-invoice.pdf',
  OCR 'auto'
);

BEGIN TRANSACTION;
CREATE TEMP TABLE invoice_fields AS
SELECT name, value, status, evidence
FROM invoice.extract_fields('Invoice number,Amount due', validation := 'strict');

CREATE TEMP TABLE invoice_items AS
SELECT _page, _row, product, units, price
FROM invoice.extract_data('Produce orders',
  columns := {'product':'VARCHAR', 'units':'INTEGER', 'price':'DECIMAL(18,2)'},
  page := 1, method := 'native', expected_rows := 3, validation := 'strict'
);

-- Reject unexpected formats before casting. Never round the printed value to make it fit.
CREATE TEMP TABLE verified_invoice AS
WITH summary AS (
  SELECT max(value) FILTER (name = 'Invoice number') AS invoice_number,
         max(value) FILTER (name = 'Amount due') AS amount
  FROM invoice_fields
), totals AS (
  SELECT sum(units * price) AS calculated FROM invoice_items
)
SELECT invoice_number, calculated,
       CASE WHEN regexp_full_match(amount, '[$][0-9]+[.][0-9]{2}')
                 AND calculated = try_cast(substr(amount, 2) AS DECIMAL(18,2))
            THEN calculated
            ELSE error('Invoice total failed reconciliation. Review the original page.')
       END AS verified_amount
FROM summary CROSS JOIN totals;
COMMIT;

SELECT * FROM verified_invoice;
