# Which airline cancelled the largest share of its flights?

Install [DuckDB CLI 2.0.1](https://duckdb.org/install/) and [uv](https://docs.astral.sh/uv/getting-started/installation/). Keep the included wheel in the same folder as the two PDFs. Open a terminal there and start `duckdb`. Open `flights.sql` in an editor. Paste one statement at a time into the DuckDB prompt, keeping the session open.

After attaching `flight_report`, try `SHOW TABLES FROM flight_report.extracted;`. After creating `jan_flights`, inspect the source rows with `SELECT * FROM jan_flights;`. The worker runs locally. The first run downloads dependencies. No cloud model, API key or OCR engine is required.

The U.S. Department of Transportation Office of Aviation Consumer Protection publishes the Air Travel Consumer Report. These are unchanged copies from the National Transportation Library. File names describe the month of flight operations. The report issue dates are later.

| File | Source | Table | SHA-256 |
| --- | --- | --- | --- |
| january.pdf | [March 2025 report](https://rosap.ntl.bts.gov/view/dot/84113/dot_84113_DS1.pdf#page=27) | 6A, page 27 | `07c491235289470531c79e40f51bd7dc00605ce2ee9882b2dd35bce7b0a28411` |
| december.pdf | [February 2025 report](https://rosap.ntl.bts.gov/view/dot/82026/dot_82026_DS1.pdf#page=29) | 6A, page 29 | `64ed6608b102c543b82e4a4c4e0addb32794abb74fdf2027e6acaaca5d889610` |

Use Table 6A for the operating carrier. Table 6 groups flights by the marketing carrier and covers a different set of operations. Only compare carriers present in both reports. The two months cannot tell us why a flight was cancelled.

In the source repository, run `make test-flights` to download the originals, check both hashes and run the same queries against your local build. The release includes a [ready-to-run ZIP](https://github.com/Query-farm/vgi-pdf-catalog/releases/download/v0.2.2/flight-cancellations.zip).
