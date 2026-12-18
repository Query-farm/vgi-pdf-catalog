"""Send only the bundled fictional invoice to a selected provider and check both critical fields."""

import argparse
import hashlib
import os
from pathlib import Path

import duckdb


def main() -> None:
    """Use explicit operator configuration and the normal TLS and budget settings with a fresh model call."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", required=True, choices=["openai", "anthropic", "ollama"])
    args = parser.parse_args()
    if args.provider != "ollama" and args.provider != os.getenv("PDF_CATALOG_EXTERNAL_PROVIDER"):
        parser.error("Select the same provider in PDF_CATALOG_EXTERNAL_PROVIDER before starting.")
    worker = os.getenv("PDF_TEST_WORKER", ".venv/bin/vgi-pdf-extractor-worker").replace("'", "''")
    file = Path("examples/scanned-invoice.pdf").read_bytes()

    if hashlib.sha256(file).hexdigest() != "e1d5aa8baffbd4accf62ebcf6e69146dc548c1fd1e6256fa514a12d19f52f9d7":
        parser.error("Expected the original fictional invoice. Refusing to send a different file.")
    os.environ["PDF_CATALOG_VISION_CACHE_TTL_SECONDS"] = "0"
    with duckdb.connect() as db:
        db.execute("CREATE EXTENSION REPOSITORY IF NOT EXISTS query.farm; INSTALL AND LOAD vgi FROM query.farm;")
        db.execute(f"""ATTACH 'pdf_extractor' AS invoice (TYPE vgi, LOCATION '{worker}',
            PDF_PATH 'examples/scanned-invoice.pdf', OCR 'auto', VISION '{args.provider}')""")
        values = db.execute("""SELECT name, value FROM invoice.extract_fields('Invoice number,Amount due',
            method := 'vision', validation := 'strict') ORDER BY name""").fetchall()
        if values != [("Amount due", "$105.50"), ("Invoice number", "48217")]:
            raise SystemExit("The extracted fields did not agree with the fictional invoice.")
    print(args.provider, "passed the invoice field check.")


if __name__ == "__main__":
    main()
