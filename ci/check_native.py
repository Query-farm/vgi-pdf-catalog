"""Run both extraction paths in stock DuckDB against an unpacked archive or published release."""

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import duckdb


def check(location):
    """Verify the local stdio catalog and its bundled data."""
    with duckdb.connect(config={"threads": 2}) as db:
        db.execute("CREATE EXTENSION REPOSITORY IF NOT EXISTS query.farm")
        db.execute("INSTALL AND LOAD vgi FROM query.farm")
        print(db.execute("PRAGMA platform").fetchall(), location, flush=True)
        for filename, alias in [("examples/directory.pdf", "staff"), ("src/pdf_catalog_worker/sales.pdf", "report")]:
            db.execute(f"ATTACH '{filename}' AS {alias} (TYPE vgi, LOCATION '{location}')")
        assert db.execute("SELECT count(*) FROM staff.records.employee").fetchone() == (3,)
        assert db.execute("SELECT sum(units) FROM report.read_table('Q2')").fetchone() == (32,)
        assert db.execute("SELECT page_count, table_count FROM report.document").fetchone() == (2, 2)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--local":
        check(sys.argv[2].replace("'", "''"))
    elif len(sys.argv) == 2:
        check("github-auto://Query-farm/vgi-pdf-catalog@" + sys.argv[1])
    else:
        folder = Path("build/assets")
        (checksum,) = folder.glob("*.sha256")
        digest, filename = checksum.read_text().split()
        with (folder / filename).open("rb") as stream:
            assert digest == hashlib.file_digest(stream, "sha256").hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            shutil.unpack_archive(folder / filename, tmp)
            worker = Path(tmp) / ("vgi-pdf-catalog.exe" if os.name == "nt" else "vgi-pdf-catalog")
            # VGI can pool workers until interpreter shutdown. Windows keeps
            # loaded DLLs locked, so exit DuckDB before cleaning the archive.
            subprocess.run([sys.executable, __file__, "--local", worker.as_posix()], check=True)
