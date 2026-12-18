-- Run from the project root. All values in annual.pdf are fictional.
CREATE EXTENSION REPOSITORY IF NOT EXISTS query.farm;
INSTALL AND LOAD vgi FROM query.farm;
ATTACH 'examples/annual.pdf' AS annual (TYPE vgi, LOCATION '.venv/bin/vgi-pdf-extractor-worker');

SELECT title, start_page, end_page, source FROM annual.sections ORDER BY section_id;
SELECT page, text FROM annual.read_section('Employment') WHERE element_type = 'paragraph';
SELECT page, label FROM annual.select_elements('//figure');
SELECT * FROM annual.read_table('//section[@name="Employment"]//table[1]');
SELECT annual.field('Report ID') AS id, annual.field('Filed')::DATE AS filed, annual.field('Author') AS author;
SELECT page, value FROM annual.fields WHERE name = 'Office' ORDER BY page;

SELECT page, col_no, marker, text, source FROM annual.table_notes('Employee Compensation') ORDER BY line_no;
SELECT _page, _table, _row, department, wages, bonus_rate
FROM annual.read_table('Employee Compensation', stitch := true, normalize_units := true)
ORDER BY _page, _row;
SELECT _row_type, sum(wages) AS wages_usd
FROM annual.read_table('Employee Compensation', stitch := true, include_totals := true, normalize_units := true)
GROUP BY _row_type ORDER BY _row_type;
SELECT page, section, paragraph, score FROM annual.search('cooperative payroll', mode := 'ranked')
ORDER BY score DESC, page LIMIT 3;
SHOW TABLES FROM annual.financials;
SELECT reporting_period, revenue * scale AS revenue_usd, net_income * scale AS net_income_usd, locator
FROM annual.financials.income_statement ORDER BY reporting_period;
SELECT page, issue, evidence FROM annual.extraction_issues ORDER BY page;
