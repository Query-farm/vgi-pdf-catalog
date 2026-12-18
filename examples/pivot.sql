-- Run from the repository root after make build.
CREATE EXTENSION REPOSITORY IF NOT EXISTS query.farm;
INSTALL AND LOAD vgi FROM query.farm;
ATTACH 'examples/pivot.pdf' AS shipments (
  TYPE vgi, LOCATION '.venv/bin/vgi-pdf-extractor-worker'
);

-- How many cases did each region ship in the first half of each year?
SELECT region, column_group AS sales_year, sum(value) AS cases
FROM shipments.read_table(1, 1, layout := 'pivot', header_row := 2, row_headers := 2,
                          sum_columns := 'value', validation := 'strict')
GROUP BY region, column_group
ORDER BY region, column_group;

-- Check each region and the bottom-right corner against the original detail cells.
SELECT region, product, value AS printed, _sum_value AS recomputed,
       _detail_count, _total_status, _row, _col
FROM shipments.read_table('Quarterly shipments', layout := 'pivot', header_row := 2,
                          row_headers := 2, include_totals := true, sum_columns := 'value')
WHERE _column_type = 'grand_total' AND _row_type <> 'detail'
ORDER BY _row;
