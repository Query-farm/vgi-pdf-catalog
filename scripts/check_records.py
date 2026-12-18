"""Exercise the record walkthrough through the installed wheel and fail on silent data loss."""

import os
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb
from make_record_examples import invoices
from reportlab.pdfgen.canvas import Canvas


def main() -> None:
    """Exercise joins, citations, OCR, pagination and failed imports in stock DuckDB."""
    worker = os.environ.get("PDF_TEST_WORKER", ".venv/bin/vgi-pdf-extractor-worker").replace("'", "''")
    sql = Path("examples/records.sql").read_text().replace(".venv/bin/vgi-pdf-extractor-worker", worker)
    with duckdb.connect() as db, TemporaryDirectory() as tmp:
        (
            _,
            _,
            _,
            people,
            departments,
            employees,
            _,
            types,
            names,
            preview,
            checked,
            spend,
            sources,
            warnings,
            _,
            shipments,
        ) = [db.execute(stmt).fetchall() for stmt in db.extract_statements(sql)]
        assert people == [("employee", 3, "1\u20132", "Employee ID", None)]
        assert types == [
            ("invoice", 3, "1\u20133", "Invoice number", None),
            ("line_item", 5, "1\u20133", None, "invoice"),
        ]
        assert names == [(row[0],) for row in types]
        assert preview == [(r[0], r[1], r[4], r[6]) for r in checked]
        assert [(r[0], r[3], r[4]) for r in employees] == [("00102", 1, 1), ("00103", 1, 2), ("00104", 2, 2)]
        assert departments == [("Engineering", 2, 128000), ("Finance", 1, 118000)]
        assert [r[:4] for r in checked] == [
            ("00072", "Hill Farm", 1, 1),
            ("00073", "River Orchard", 1, 1),
            ("00074", "Hill Farm", 2, 3),
        ]
        assert all(r[4] == r[5] and r[6] == "matched" for r in checked)
        assert spend == [("Hill Farm", Decimal("59.50")), ("River Orchard", 9)]
        assert sources[-1][4].startswith(Path("examples/invoices.pdf").resolve().as_uri() + "#page=3")
        assert warnings == []
        assert shipments == [("S-1", "West", 2, 5), ("S-2", "East", 1, 4)]
        try:
            db.execute("SELECT * FROM bills.read_records(kind := 'invoices')").fetchall()
        except duckdb.Error as exc:
            assert "Unknown record kind 'invoices'" in str(exc)
            assert "'invoice', 'line_item'" in str(exc) and "record_types" in str(exc)
        else:
            raise AssertionError("Unknown kind did not raise an error")
        assert db.execute("""SELECT count(*) FROM directory.records.employee JOIN
            directory.read_records(starts_with:='Employee ID') USING (_record_id)""").fetchone() == (3,)
        assert db.execute("""SELECT count(*) FROM bills.record_fields WHERE _kind='line_item'
            AND viewer_url IS NOT NULL AND table_no IS NOT NULL""").fetchone() == (15,)
        db.execute(f"""ATTACH 'pdf_extractor' AS scan (TYPE vgi,LOCATION '{worker}',
                       PDF_PATH 'examples/scanned-invoice.pdf',OCR 'auto')""")
        assert db.execute("""SELECT _method, invoice_number, amount_due FROM
            scan.read_records(kind:='invoice',reconcile:=true,validation:='strict')""").fetchall() == [
            ("ocr", "48217", Decimal("105.50"))
        ]
        # The parent heading changes, while both packages still have plausible IDs and weights.
        drift = Path(tmp) / "changed-heading.pdf"
        pdf = Canvas(str(drift), invariant=True)
        for i, line in enumerate(
            [
                "Shipment ID: S1",
                "Package ID: P1",
                "Weight kg: 2",
                "Shipment number: S2",
                "Package ID: P2",
                "Weight kg: 3",
            ]
        ):
            pdf.drawString(54, 740 - 28 * i, line)
        pdf.save()
        db.execute(f"ATTACH '{drift}' AS drift (TYPE vgi,LOCATION '{worker}')")
        packages = """SELECT package_id, _parent_id IS NULL, _validation FROM drift.read_records(
                    starts_with:='Package ID', parent_starts_with:='Shipment ID',ends_with:='Weight kg',
                    columns:={'Package ID':'VARCHAR','Weight kg':'INTEGER'},expected_rows:=2"""
        assert db.execute(packages + ") ORDER BY package_id").fetchall() == [
            ("P1", False, "native"),
            ("P2", True, "review"),
        ]
        try:
            db.execute(packages + ",validation:='strict') LIMIT 1").fetchall()
        except duckdb.Error as exc:
            assert "parent_label_changed" in str(exc), exc
        else:
            raise AssertionError("A changed heading silently reused a parent ID")
        bad = Path(tmp) / "incorrect.pdf"
        invoices(bad, bad_total=True)
        db.execute(f"ATTACH '{bad}' AS wrong (TYPE vgi,LOCATION '{worker}')")
        assert db.execute("""SELECT _computed_total,invoice_total,_validation FROM wrong.records.invoice
                            WHERE _total_status='mismatch'""").fetchall() == [("36.00", Decimal("36.01"), "review")]
        assert db.execute("SELECT issue, page FROM wrong.record_issues").fetchall() == [("total_mismatch", 3)]
        for args in ("reconcile:=true", "validation:='strict'", "expected_rows:=2"):
            try:
                db.execute(f"""SELECT supplier FROM wrong.read_records(kind:='invoice',{args})
                            WHERE _page=1 LIMIT 1""").fetchall()
            except duckdb.Error as exc:
                assert any(
                    t in str(exc) for t in ("reconciliation failed", "total_mismatch", "Expected 2 data rows")
                ), exc
            else:
                raise AssertionError("Filtering hid an invalid final record")
        # A caller can roll back earlier documents in a batch if a later one fails validation.
        db.execute("CREATE TABLE ledger(number VARCHAR PRIMARY KEY, total DECIMAL(14,2))")
        stage = """INSERT INTO ledger SELECT invoice_number, invoice_total FROM
                   bills.read_records(kind:='invoice', validation:='strict', reconcile:=true, expected_rows:=3)"""
        db.begin()
        db.execute(stage)
        try:
            db.execute(stage.replace("bills.read_records", "wrong.read_records"))
        except duckdb.Error as exc:
            assert "reconciliation failed" in str(exc), exc
            db.rollback()
        else:
            raise AssertionError("A failed reconciliation must prevent the import")
        assert db.execute("SELECT count(*) FROM ledger").fetchone() == (0,)
        db.begin()
        db.execute(stage)
        db.commit()
        assert db.execute("SELECT count(*), sum(total) FROM ledger").fetchone() == (3, Decimal("68.50"))
        many = Path(tmp) / "directory.pdf"
        pdf = Canvas(str(many), invariant=1)
        for i in range(1030):
            if i and i % 20 == 0:
                pdf.showPage()
            y = 778 - 37 * (i % 20)
            pdf.drawString(50, y, f"Employee ID: E{i}")
            pdf.drawString(50, y - 16, f"Name: Employee {i}")
        pdf.save()
        db.execute(f"ATTACH '{many}' AS many (TYPE vgi,LOCATION '{worker}')")
        assert db.execute("""SELECT count(*),count(DISTINCT _record_id),count(DISTINCT employee_id)
                             FROM many.records.employee""").fetchone() == (1030, 1030, 1030)
        assert db.execute("SELECT count(*) FROM many.record_fields").fetchone() == (2060,)
        assert db.execute("SELECT count(*) FROM directory.records.employee").fetchone() == (3,)
    print(
        "Record discovery, OCR, typed fields, page boundaries, invoice totals, rollback and multi-batch scans passed."
    )


if __name__ == "__main__":
    main()
