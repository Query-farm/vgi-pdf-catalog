"""Check an installed worker's packaged PDF and the invoice reconciliation transaction."""

import os
from decimal import Decimal
from pathlib import Path

import duckdb


def main() -> None:
    """Verify the good invoice and reject a single wrong unit before COMMIT."""
    path = os.getenv("PDF_TEST_WORKER", ".venv/bin/vgi-pdf-extractor-worker").replace("'", "''")
    sql = Path("examples/validated-invoice.sql").read_text().replace(".venv/bin/vgi-pdf-extractor-worker", path)
    with duckdb.connect() as db:
        assert db.execute(sql).fetchall() == [("48217", Decimal("105.50"), Decimal("105.50"))]
        db.execute(f"ATTACH 'pdf_extractor' AS bundled (TYPE vgi, LOCATION '{path}')")
        assert db.execute("SELECT count(*) FROM bundled.tables").fetchone() == (2,)
        db.execute("DROP TABLE verified_invoice")
        db.execute("BEGIN TRANSACTION")
        db.execute("UPDATE invoice_items SET units = units + 1 WHERE product = 'Apples'")
        try:
            db.execute(sql[sql.index("CREATE TEMP TABLE verified_invoice") :])
        except duckdb.Error as exc:
            assert "failed reconciliation" in str(exc), exc
            db.execute("ROLLBACK")
        else:
            raise AssertionError("Mismatched line items accepted")
        assert db.execute("SELECT units FROM invoice_items WHERE product = 'Apples'").fetchone() == (12,)
    print("Bundled catalog, OCR reconciliation and rollback passed.")


if __name__ == "__main__":
    main()
