-- Run make test-layouts once to fetch and verify the source PDFs. Start DuckDB in the project root.
CREATE EXTENSION REPOSITORY IF NOT EXISTS query.farm;
INSTALL AND LOAD vgi FROM query.farm;

-- Three reporting dates occupy a single cell above alternating amounts and percentages.
ATTACH '.tools/table-examples/us-004.pdf' AS loans (
    TYPE vgi, LOCATION '.venv/bin/vgi-pdf-extractor-worker'
);
SELECT page, table_no, suggested_layout, suggested_header_row, suggested_row_headers, layout_reason
FROM loans.find_tables('//table');

-- Keep the amount in thousands and the printed percentage in separate columns.
SELECT _row_group, loan_type, column_group AS reporting_date,
       max(value) FILTER (WHERE column_label = '$000''s') AS amount_thousands,
       max(value) FILTER (WHERE column_label = '%') AS printed_pct
FROM loans.read_table(2, 1, layout := 'pivot', header_row := 2, validation := 'strict')
WHERE loan_type = '1-4 family residential mortgage'
GROUP BY _row_group, loan_type, column_group ORDER BY strptime(column_group, '%m/%d/%Y');

-- Three independent scenarios share a single grid and repeat the same year headings.
ATTACH '.tools/table-examples/spanning_cells.pdf' AS servers (
    TYPE vgi, LOCATION '.venv/bin/vgi-pdf-extractor-worker'
);
SELECT _section_no, _section, count(*) AS records, sum(c_2011) AS total_2011
FROM servers.read_table(1, 1, layout := 'sections', validation := 'strict')
GROUP BY ALL ORDER BY _section_no;

-- Identical years under different headings. Dots mean the publisher omitted a value.
ATTACH '.tools/table-examples/eu-004.pdf' AS retail (
    TYPE vgi, LOCATION '.venv/bin/vgi-pdf-extractor-worker'
);
SELECT column_group, column_label AS report_year, count(value) AS reported,
       count(*) - count(value) AS missing
FROM retail.read_table(9, 1, layout := 'pivot', header_row := 2, missing_values := '..')
GROUP BY ALL ORDER BY column_group, report_year;

-- Check the printed Japanese accounting notation alongside the parsed amount.
ATTACH '.tools/table-examples/twotables.pdf' AS equity (
    TYPE vgi, LOCATION '.venv/bin/vgi-pdf-extractor-worker'
);
SELECT p.column_label, c.value AS printed, p.value AS amount
FROM equity.read_table(1, 1, layout := 'pivot', header_row := 2,
                       accounting := true, missing_values := '―') AS p
JOIN equity.cells AS c
  ON (c.page, c.table_no, c.row_no, c.col_no) = (p._page, p._table, p._row, p._col)
WHERE p._row = 3 ORDER BY p._col;

-- Three tables share the survey page. Only query the first one.
ATTACH '.tools/table-examples/eu-025.pdf' AS survey (
    TYPE vgi, LOCATION '.venv/bin/vgi-pdf-extractor-worker'
);
SELECT gender, column_label AS response, value AS responses
FROM survey.read_table(2, 1, layout := 'pivot', header_row := 2, validation := 'strict')
ORDER BY _row, _col;
