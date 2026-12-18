"""Run both extraction paths in stock DuckDB against an unpacked archive or published release."""

import hashlib
import os
import sys
from pathlib import Path

import duckdb


def check(location, archive=None):
    """Verify the local stdio catalog and its bundled data."""
    with duckdb.connect(config={"threads": 2}) as db:
        db.execute("CREATE EXTENSION REPOSITORY IF NOT EXISTS query.farm")
        db.execute("INSTALL AND LOAD vgi FROM query.farm")
        if archive:
            # Use VGI's own decompressor and archive reader before publication.
            entry = "vgi-pdf-extractor.exe" if os.name == "nt" else "vgi-pdf-extractor"
            db.execute(
                """
                CREATE TABLE packages AS SELECT * FROM vgi_worker_package(
                    ?, 'pdf', 'test', entrypoint := ?)
            """,
                [str(archive), entry],
            )
        print(db.execute("PRAGMA platform").fetchall(), location, flush=True)
        for filename, alias in [("examples/directory.pdf", "staff"), ("src/pdf_catalog_worker/sales.pdf", "report")]:
            db.execute(f"ATTACH '{filename}' AS {alias} (TYPE vgi, LOCATION '{location}')")
        assert db.execute("SELECT count(*) FROM staff.records.employee").fetchone() == (3,)
        assert db.execute("SELECT sum(units) FROM report.read_table('Q2')").fetchone() == (32,)
        assert db.execute("SELECT page_count, table_count FROM report.document").fetchone() == (2, 2)


if __name__ == "__main__":
    if len(sys.argv) == 2:
        for repo in ("vgi-pdf-extractor", "vgi-pdf-catalog"):
            check(f"github-auto://Query-farm/{repo}@{sys.argv[1]}")
    else:
        folder = Path("build/assets")
        (checksum,) = folder.glob("*.sha256")
        digest, filename = checksum.read_text().split()
        with (folder / filename).open("rb") as stream:
            assert digest == hashlib.file_digest(stream, "sha256").hexdigest()
        check("database://memory/main/packages/pdf?package_version=test", folder / filename)
        print("Verified packaged worker", filename)
