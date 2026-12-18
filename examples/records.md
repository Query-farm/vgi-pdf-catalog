# Query repeated records in DuckDB

Install [DuckDB CLI 2.0.1](https://duckdb.org/install/) and [uv](https://docs.astral.sh/uv/getting-started/installation/). Unzip the entire bundle into a new directory and open a terminal there. Run the following command or paste the statements from `records.sql` into one DuckDB session.

```sh
duckdb -bail :memory: < records.sql
```

Keep the three PDFs, SQL file and included Python wheel together. The first run needs internet access to install VGI, Python and dependencies. Extraction runs locally. The PDFs contain fictional data.

1. Open `directory.pdf`. Employee 00103 starts on page one and finishes on page two. The query on `directory.record_types` shows the detected table name. Query `directory.records.employee` to see one row per person. The second query checks all three IDs, departments, names and salaries against a declared schema.
2. Open `invoices.pdf`. The first page has two invoices. The third invoice continues onto page three. Use `bills.record_types` to discover `invoice` and `line_item`. The join uses their parent keys. Check that the totals are 23.50, 9.00 and 36.00. The field links point to the original pages.
3. Open `shipments.pdf`. Both shipments include a package P1. An explicit parent label keeps their contents separate. The final weights are 5 kg and 4 kg.

For your own documents, inspect the original pages and warnings before accepting a value. Strict validation checks the selected boundaries, values and counts. Independently confirm the expected count and business keys. Automatic detection can miss an entire block.
