"""Exercise real filenames with stock DuckDB. Run from the project root with uv run --with duckdb==2.0.1."""

import os
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb
from reportlab.pdfgen.canvas import Canvas


def literal(path: Path) -> str:
    """Quote a filesystem path as one SQL string literal."""
    return "'" + str(path).replace("'", "''") + "'"


def main() -> None:
    """Test concurrent catalogs, a long scan, malformed input and a local file change."""
    worker = literal(Path(os.getenv("PDF_TEST_WORKER", ".venv/bin/vgi-pdf-extractor-worker")).resolve())
    with TemporaryDirectory() as tmp, duckdb.connect() as db:
        filename = Path(tmp) / "Ada's roster.pdf"
        pdf = Canvas(str(filename), invariant=1)
        pdf.grid([50, 180, 310], [710, 680, 650])
        for x, y, text in [(60, 690, "Name"), (190, 690, "Age"), (60, 660, "Ada"), (190, 660, "36")]:
            pdf.drawString(x, y, text)
        for i in range(60):
            pdf.drawString(50, 635 - i * 10, "one two three four five six seven eight nine ten " * 2)
        pdf.save()
        db.execute("CREATE EXTENSION REPOSITORY IF NOT EXISTS query.farm; INSTALL AND LOAD vgi FROM query.farm;")
        db.execute(f"ATTACH 'src/pdf_catalog_worker/sales.pdf' AS sales (TYPE vgi, LOCATION {worker})")
        db.execute(f"ATTACH {literal(filename)} AS roster (TYPE vgi, LOCATION {worker})")
        db.execute("CREATE TEMP TABLE cells(dummy INT)")
        source = filename.resolve().as_uri() + "#page=1"
        for expression in (
            "roster.read_table(1, 1, include_links:=true)",
            "roster.extract_data('//table', method:='native', columns:={'name':'VARCHAR'}, include_links:=true)",
        ):
            row = db.execute(f"SELECT _row_url, _table_url FROM {expression}").fetchone()
            assert row and row[0].startswith(source + "&search=Ada%2036&") and row[1].startswith(source + "&viewrect=")
        assert "_row_url" not in [c[0] for c in db.execute("FROM roster.read_table(1,1)").description]
        assert (
            db.execute("SELECT viewer_url FROM roster.cells WHERE row_no=2 AND col_no=1")
            .fetchone()[0]
            .startswith(source + "&search=Ada&")
        )
        assert db.execute("FROM roster.page_1_table_1 SELECT name, age").fetchall() == [("Ada", "36")]
        assert db.execute("SELECT count(*) FROM roster.words").fetchone() == (1204,)
        assert db.execute("SELECT count(*) FROM roster.words WHERE text='two'").fetchone() == (120,)
        assert db.execute("SELECT count(*) FROM roster.words WHERE text='absent'").fetchone() == (0,)
        assert db.execute("""SELECT table_catalog, count(*) FROM information_schema.tables
                              WHERE table_catalog IN ('roster','sales') AND table_schema='main'
                              GROUP BY 1 ORDER BY 1""").fetchall() == [
            ("roster", 20),
            ("sales", 21),
        ]
        assert (
            db.execute("""SELECT a.product, b.units::INT-a.units::INT AS gain FROM sales.page_1_table_1 a
                              JOIN sales.page_2_table_1 b USING (product) ORDER BY gain DESC, product""").fetchall()
            == [("Apples", 5), ("Pears", 1), ("Plums", 1)]
        )
        assert db.execute("FROM roster.data SELECT name, age").fetchall() == [("Ada", 36)]
        assert db.execute("SELECT count(*) FROM roster.search('two')").fetchone() == (60,)
        assert db.execute("SELECT sum(units*unit_price) FROM sales.data").fetchone() == (Decimal("227.25"),)
        assert db.execute("SHOW TABLES FROM roster.extracted").fetchall() == [("page_001_table_01",)]
        assert db.execute("SHOW TABLES FROM sales.extracted").fetchall() == [
            ("page_001_table_01",),
            ("page_002_table_01",),
        ]
        assert db.execute("""SELECT r.name, r.age, s.units FROM roster.extracted.page_001_table_01 r
                CROSS JOIN sales.extracted.page_001_table_01 s WHERE s.product='Apples'""").fetchone() == (
            "Ada",
            36,
            12,
        )
        assert db.execute(
            "SELECT sum(units) FROM sales.read_table('Q2',validation:='strict',expected_rows:=3)"
        ).fetchone() == (32,)
        assert db.execute("""SELECT sum(qty) FROM sales.extract_data('Q2',page:=2,
            columns:={'product':'VARCHAR','qty':'INTEGER'},source_columns:='{"qty":"units"}',
            validation:='strict', expected_rows:=3)""").fetchone() == (32,)
        assert db.execute("SELECT value FROM sales.extract_fields('Report type',validation:='strict')").fetchone() == (
            "Fictional sales example",
        )
        for query, error in [
            ("SELECT * FROM sales.read_table(1,1,expected_rows:=2) LIMIT 1", "Expected 2"),
            (
                "SELECT * FROM sales.extract_fields('Report type,Unknown',require_evidence:=true) LIMIT 1",
                "Field validation",
            ),
            (
                "SELECT * FROM sales.extract_data('Q2',page:=2,columns:={'units':'INTEGER'},expected_rows:=4)",
                "Expected 4",
            ),
        ]:
            try:
                db.execute(query).fetchall()
            except duckdb.Error as exc:
                assert error in str(exc), exc
            else:
                raise AssertionError(query)
        db.execute("DETACH roster")

        mixed = Path(tmp) / "inventory.pdf"
        pdf = Canvas(str(mixed), invariant=1)
        for header, values in [
            (["SKU", "Day", "Amount"], ["0042", "2026-04-30", "10.50"]),
            (["Name", "Value"], ["Returns", "N/A"]),
        ]:
            pdf.grid([50 + 140 * i for i in range(len(header) + 1)], [710, 680, 650])
            for i, (label, value) in enumerate(zip(header, values, strict=True)):
                pdf.drawString(60 + 140 * i, 690, label)
                pdf.drawString(60 + 140 * i, 660, value)
            pdf.showPage()
        pdf.save()
        db.execute(f"ATTACH {literal(mixed)} AS inventory (TYPE vgi, LOCATION {worker})")
        assert db.execute("SELECT data_table FROM inventory.tables ORDER BY page").fetchall() == [
            ("data_1",),
            ("data_2",),
        ]
        assert db.execute("SELECT sku, day, amount FROM inventory.data_1").fetchall() == [
            ("0042", date(2026, 4, 30), Decimal("10.50"))
        ]
        assert db.execute("SELECT name, value FROM inventory.data_2").fetchall() == [("Returns", "N/A")]
        assert db.execute("SELECT sku, day, amount FROM inventory.read_table(1, 1)").fetchall() == [
            ("0042", date(2026, 4, 30), Decimal("10.50"))
        ]
        assert db.execute("SELECT name, value FROM inventory.read_table(2, 1)").fetchall() == [("Returns", "N/A")]
        assert db.execute("SELECT sum(units) FROM sales.read_table(2, 1)").fetchone() == (32,)
        db.execute("DETACH inventory")

        payroll = Path(tmp) / "payroll.pdf"
        pdf = Canvas(str(payroll), invariant=1)
        for _ in range(2):
            pdf.drawString(50, 700, "Fictional payroll report")
            pdf.showPage()
        for y, label, amount in [(720, "Table 1. Travel expenses", "30"), (490, "Table 2. Weekly wages", "900")]:
            pdf.drawString(50, y, label)
            pdf.grid([50, 210, 350], [y - 20, y - 50, y - 80])
            for x, dy, text in [(60, 40, "Team"), (220, 40, "USD"), (60, 70, "Service"), (220, 70, amount)]:
                pdf.drawString(x, y - dy, text)
        pdf.save()
        db.execute(f"ATTACH {literal(payroll)} AS payroll (TYPE vgi, LOCATION {worker})")
        assert db.execute("SELECT _page, _table, team, usd FROM payroll.read_table(3, 'wages')").fetchall() == [
            (3, 2, "Service", 900)
        ]
        for selector in ("wages", "/document/page[3]/table[2]", '//table[contains(@label,"wages")]'):
            assert db.execute("SELECT _page, _table, team, usd FROM payroll.read_table(?)", [selector]).fetchall() == [
                (3, 2, "Service", 900)
            ]
        assert db.execute("SELECT locator FROM payroll.find_tables('wages')").fetchone() == (
            "/document/page[3]/table[2]",
        )
        db.execute("DETACH payroll")
        loose = Path(tmp) / "unruled.pdf"
        pdf = Canvas(str(loose), invariant=1)
        for i, (name, units) in enumerate([("Item", "Units"), ("One", "1"), ("Two", "2"), ("Three", "3")]):
            pdf.drawString(60, 700 - 20 * i, name)
            pdf.drawString(240, 700 - 20 * i, units)
        pdf.save()
        db.execute(f"ATTACH {literal(loose)} AS loose (TYPE vgi, LOCATION {worker})")
        assert db.execute("SHOW TABLES FROM loose.extracted").fetchall() == []
        assert db.execute("SELECT count(*) FROM loose.tables").fetchone() == (0,)
        assert db.execute("SELECT sum(units) FROM loose.read_table(1, 1, strategy := 'text')").fetchone() == (6,)
        db.execute("DETACH loose")

        notes = Path(tmp) / "notes.pdf"
        pdf = Canvas(str(notes), invariant=1)
        for page in range(1, 10):
            pdf.setFont("Helvetica", 9)
            for i in range(60):
                pdf.drawString(50, 750 - i * 12, f"Note {page}.{i + 1}")
            if page == 1:
                pdf.linkURL("https://query.farm/", (50, 748, 130, 760))
            pdf.showPage()
        pdf.save()
        db.execute(f"ATTACH {literal(notes)} AS notes (TYPE vgi, LOCATION {worker})")
        assert db.execute("SELECT dataset_count, link_count FROM notes.document").fetchone() == (0, 1)
        assert db.execute("SELECT page, uri FROM notes.links").fetchall() == [(1, "https://query.farm/")]
        assert db.execute("SELECT count(*) FROM notes.search('NOTE')").fetchone() == (540,)
        assert db.execute("SELECT excerpt FROM notes.search('Note 2.1', context := 1) WHERE line_no=1").fetchone() == (
            "Note 2.1\nNote 2.2",
        )
        for term in ["'   '", "'note', context := 11", "'note', page := -1"]:
            try:
                db.execute(f"SELECT * FROM notes.search({term})").fetchall()
            except duckdb.Error:
                continue
            raise AssertionError(f"Search accepted invalid input {term}")
        db.execute("DETACH notes")
        filename.write_bytes(b"invalid PDF")
        try:
            db.execute(f"ATTACH {literal(filename)} AS broken (TYPE vgi, LOCATION {worker})")
        except duckdb.Error as exc:
            assert "Expected a PDF" in str(exc), str(exc)
        else:
            raise AssertionError("Invalid PDF was accepted")
        assert db.execute("SELECT count(*) FROM sales.pages").fetchone() == (2,)
        db.execute(f"ATTACH 'examples/pivot.pdf' AS shipments (TYPE vgi, LOCATION {worker})")
        pivot = "layout:='pivot',header_row:=2,row_headers:=2,sum_columns:='value'"
        assert db.execute(f"""SELECT region, column_group, sum(value)
            FROM shipments.read_table('Quarterly shipments',{pivot},validation:='strict',expected_rows:=16)
            GROUP BY ALL ORDER BY ALL""").fetchall() == [
            ("North", "2024", 33),
            ("North", "2025", 45),
            ("South", "2024", 59),
            ("South", "2025", 71),
        ]
        assert db.execute(f"""SELECT count(*), countif(_total_status='matched'), count(_cell_url)
            FROM shipments.read_table(1,1,{pivot},include_totals:=true,include_links:=true,
                validation:='strict',expected_rows:=35)""").fetchall() == [(35, 19, 35)]
        assert (
            db.execute(f"""SELECT _cell_url FROM shipments.read_table(1,1,{pivot},include_links:=true)
            WHERE _row=4 AND _col=5""").fetchone()
            == db.execute("SELECT viewer_url FROM shipments.cells WHERE row_no=4 AND col_no=5").fetchone()
        )
        db.execute("DETACH shipments")
        damaged = Path(tmp) / "incorrect-total.pdf"
        pdf = Canvas(str(damaged), invariant=1)
        pdf.grid([50, 160, 270, 380], [710, 680, 650, 620, 590])
        for i, line in enumerate([("City", "Q1", "Q2"), ("East", "1", "2"), ("West", "3", "4"), ("Total", "4", "9")]):
            for j, item in enumerate(line):
                pdf.drawString(60 + 110 * j, 690 - 30 * i, item)
        pdf.save()
        db.execute(f"ATTACH {literal(damaged)} AS damaged (TYPE vgi, LOCATION {worker})")
        for layout, columns in [("pivot", "value"), ("report", "q1,q2")]:
            options = f"layout:='{layout}',sum_columns:='{columns}',include_totals:=true"
            assert db.execute(f"""SELECT _detail_count FROM damaged.read_table(1,1,{options})
                WHERE _total_status='mismatch'""").fetchall() == [(2,)]
            try:
                db.execute(f"""FROM damaged.read_table(1,1,{options},validation:='strict')
                    WHERE _row_type='detail' LIMIT 1""").fetchall()
            except duckdb.Error as exc:
                assert "Total check mismatch" in str(exc), exc
            else:
                raise AssertionError(f"A filtered query hid a {layout} mismatch")
        db.execute("DETACH damaged")
        db.execute(f"ATTACH 'examples/annual.pdf' AS annual (TYPE vgi, LOCATION {worker})")
        assert db.execute(
            "SELECT annual.field('Report ID'),annual.field('Filed')::DATE,annual.field('Author'),"
            "sales.field('Report ID')"
        ).fetchone() == ("00017", date(2026, 1, 31), "Sam Green", None)
        assert db.execute("SELECT name FROM (SHOW TABLES FROM annual.financials) ORDER BY name").fetchall() == [
            ("balance_sheet",),
            ("cash_flow_statement",),
            ("income_statement",),
            ("shareholders_equity",),
        ]
        assert db.execute(
            "SELECT net_income*scale FROM annual.financials.income_statement WHERE reporting_period='2024'"
        ).fetchone() == (-20000,)
        assert db.execute(
            "SELECT total_assets FROM annual.financials.balance_sheet WHERE reporting_period='2025'"
        ).fetchone() == (1500,)
        assert db.execute(
            "SELECT investing_cash_flow FROM annual.financials.cash_flow_statement WHERE reporting_period='2025'"
        ).fetchone() == (-45,)
        assert db.execute(
            "SELECT retained_earnings FROM annual.financials.shareholders_equity WHERE reporting_period='2025'"
        ).fetchone() == (120,)
        assert db.execute(
            "SELECT _page,_row,wages,bonus_rate FROM annual.read_table('Employee Compensation',"
            "stitch:=true,normalize_units:=true) ORDER BY _page"
        ).fetchall() == [
            (1, 2, 1200000, Decimal("0.10")),
            (2, 2, 350000, Decimal("0.08")),
            (3, 1, 450000, Decimal("0.06")),
        ]
        assert db.execute(
            "SELECT sum(wages) FROM annual.read_table(2,1,stitch:=true,normalize_units:=true,"
            "include_totals:=true) WHERE _row_type='grand_total'"
        ).fetchone() == (2000000,)
        assert db.execute(
            "SELECT col_no FROM annual.table_notes('Employee Compensation') WHERE marker='*'"
        ).fetchone() == (2,)
        assert db.execute(
            "SELECT count(*) FROM annual.select_elements('//section[@name=\"Employment\"]//table')"
        ).fetchone() == (3,)
        for query in [
            "SELECT annual.field('Office')",
            "SELECT * FROM annual.read_section('Employee Compensation (continued)')",
        ]:
            try:
                db.execute(query).fetchall()
            except duckdb.Error as exc:
                assert "ambiguous" in str(exc).lower()
            else:
                raise AssertionError(query)
        # Links must describe original physical evidence, including across continuations and numeric scaling.
        prefix = Path("examples/annual.pdf").resolve().as_uri()
        citations = db.execute("""
            SELECT _page, _row_url, _table_url FROM annual.read_table(
                'Employee Compensation', stitch:=true, normalize_units:=true, include_links:=true
            ) ORDER BY _page""").fetchall()
        assert len(citations) == 3
        for page, row_url, table_url in citations:
            assert row_url.startswith(f"{prefix}#page={page}&search=")
            assert table_url.startswith(f"{prefix}#page={page}&viewrect=")
        assert "%241%2C200" in citations[0][1] and "1200000" not in citations[0][1]
        for query in [
            "SELECT viewer_url FROM annual.search('Employment')",
            "SELECT viewer_url FROM annual.search('Employment', mode:='ranked')",
            "SELECT viewer_url FROM annual.fields WHERE name='Report ID'",
            "SELECT viewer_url FROM annual.extract_fields('Report ID')",
            "SELECT viewer_url FROM annual.select_elements('//paragraph')",
            "SELECT viewer_url FROM annual.read_section('Employment') WHERE element_type='paragraph'",
            "SELECT viewer_url FROM annual.table_notes('Employee Compensation')",
        ]:
            urls = db.execute(query).fetchall()
            assert urls and all(url.startswith(prefix + "#page=") for (url,) in urls), (query, urls)
        assert db.execute("SELECT viewer_url FROM annual.extract_fields('Missing')").fetchone() == (prefix + "#page=1",)
        evidence = db.execute("""SELECT viewer_url, net_income_url FROM annual.financials.income_statement
            WHERE reporting_period='2024'""").fetchone()
        assert evidence and evidence[0].startswith(prefix + "#page=4&viewrect=")
        assert evidence[1].startswith(prefix + "#page=4&search=%2820%29&")
        db.execute("DETACH annual")

        # The first row of a second Arrow batch must retain its original coordinates.
        tall = Path(tmp) / "tall.pdf"
        pdf = Canvas(str(tall), pagesize=(400, 12500), invariant=1)
        pdf.grid([20, 180, 350], [12480 - 12 * i for i in range(1027)])
        pdf.setFont("Helvetica", 8)
        for i in range(1026):
            pdf.drawString(24, 12471 - i * 12, f"Sku{i}" if i else "Product")
            pdf.drawString(185, 12471 - i * 12, str(i) if i else "Units")
        pdf.save()
        db.execute(f"ATTACH {literal(tall)} AS tall (TYPE vgi, LOCATION {worker})")
        for sql in (
            "tall.read_table(1,1,include_links:=true)",
            "tall.extract_data('//table',columns:={'units':'INTEGER'},include_links:=true)",
        ):
            rows = db.execute(f"SELECT _row,units,_row_url FROM {sql} ORDER BY _row").fetchall()
            assert len(rows) == 1025 and rows[-1][:2] == (1026, 1025)
            assert "search=Sku1025%201025&" in rows[-1][2]
        db.execute("DETACH tall")
        db.execute("DETACH sales")
        print(
            "Stock DuckDB",
            duckdb.__version__,
            "passed file attachment, typed layouts, search, links, isolation, batches and invalid input.",
        )


if __name__ == "__main__":
    main()
