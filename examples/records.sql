-- Run from the worker project root after make build.
CREATE EXTENSION REPOSITORY IF NOT EXISTS query.farm;
INSTALL AND LOAD vgi FROM query.farm;
ATTACH 'examples/directory.pdf' AS directory (
  TYPE vgi, LOCATION '.venv/bin/vgi-pdf-extractor-worker'
);

-- Start here for any PDF. An empty result means no automatic matches.
SELECT * FROM directory.record_types ORDER BY kind;

SELECT department, count(*) AS employees, avg(annual_salary) AS average_salary
FROM directory.records.employee
GROUP BY department ORDER BY department;

-- The middle employee starts on page one and finishes on page two.
SELECT employee_id, department, annual_salary, _page, _end_page
FROM directory.read_records(
  starts_with := 'Employee ID', ends_with := 'Annual salary',
  columns := {'Employee ID':'VARCHAR', 'Name':'VARCHAR',
              'Department':'VARCHAR', 'Annual salary':'DECIMAL(12,2)'},
  required_fields := 'Employee ID,Name', expected_rows := 3, validation := 'strict'
)
ORDER BY employee_id;

ATTACH 'examples/invoices.pdf' AS bills (
  TYPE vgi, LOCATION '.venv/bin/vgi-pdf-extractor-worker'
);
SELECT * FROM bills.record_types ORDER BY kind;
SHOW TABLES FROM bills.records;

-- Each kind is a table. Inspect the invoices directly before adding checks.
SELECT invoice_number, supplier, invoice_total, _total_status
FROM bills.records.invoice ORDER BY invoice_number;

-- For a checked import, pass a kind from record_types to read_records.
SELECT i.invoice_number, i.supplier, i._page, i._end_page, i.invoice_total,
       sum(l.quantity * l.unit_price) AS line_sum, i._total_status
FROM bills.read_records(kind := 'invoice', reconcile := true,
                        validation := 'strict', expected_rows := 3) AS i
JOIN bills.records.line_item AS l ON i._record_id = l._parent_id
GROUP BY ALL ORDER BY i.invoice_number;

-- Count each supplier invoice once, regardless of the number of line items.
SELECT supplier, sum(invoice_total) AS spend
FROM bills.records.invoice GROUP BY supplier ORDER BY supplier;

-- Follow a printed field back to the PDF.
SELECT i.invoice_number, f.page, f.printed_label, f.value, f.viewer_url
FROM bills.records.invoice AS i
JOIN bills.record_fields AS f USING (_record_id)
WHERE f.field_name = 'invoice_total' ORDER BY i.invoice_number;

SELECT page, field_name, issue FROM bills.record_issues ORDER BY page, field_name;

-- Each shipment numbers its own packages starting at P1.
ATTACH 'examples/shipments.pdf' AS manifest (
  TYPE vgi, LOCATION '.venv/bin/vgi-pdf-extractor-worker'
);

WITH shipments AS (
  SELECT * FROM manifest.read_records(
    starts_with := 'Shipment ID', ends_with := 'Destination',
    validation := 'strict', expected_rows := 2
  )
), packages AS (
  SELECT * FROM manifest.read_records(
    starts_with := 'Package ID', parent_starts_with := 'Shipment ID',
    ends_with := 'Weight kg',
    columns := {'Package ID':'VARCHAR', 'Weight kg':'INTEGER'},
    validation := 'strict', expected_rows := 3
  )
)
SELECT s.shipment_id, s.destination, count(p._record_id) AS packages,
       sum(p.weight_kg) AS total_kg
FROM shipments AS s LEFT JOIN packages AS p ON p._parent_id = s._record_id
GROUP BY ALL ORDER BY s.shipment_id;
