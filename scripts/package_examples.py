"""Create demo archives using the same wheel verified for this version, then check the extracted SQL."""

import hashlib
import os
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb

ROOT = Path(__file__).resolve().parents[1]
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
WHEEL_NAME = f"vgi_pdf_extractor_worker-{VERSION}-py3-none-any.whl"
LAUNCH = f"github-auto://Query-farm/vgi-pdf-extractor@v{VERSION}"


def bundle(directory, name, sql, readme, pdfs):
    """Run the exact unzipped example in a separate directory with stock DuckDB."""
    text = sql.read_text()
    if name == "records":
        text = (
            text.replace(".venv/bin/vgi-pdf-extractor-worker", LAUNCH)
            .replace("'examples/", "'")
            .replace("from the worker project root after make build", "inside the extracted directory")
        )
    else:
        assert text.count(LAUNCH) == 2
    dest = directory / (name + ".zip")
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as out:
        for asset in [*pdfs, Path("LICENSE")]:
            out.write(asset, asset.name)
        out.write(readme, "README.md")
        out.writestr(sql.name, text)
    with TemporaryDirectory(prefix="pdf demo ") as folder, zipfile.ZipFile(dest) as z:
        z.extractall(folder)
        # VGI may reuse a worker by launch command within a process. Each example
        # needs a fresh worker whose starting directory contains its own PDFs.
        subprocess.run([sys.executable, str(Path(__file__).resolve()), "--verify", sql.name], cwd=folder, check=True)
    print("Verified extracted bundle", dest.name, flush=True)


def verify(sql):
    """Use the verified wheel before publication and the exact GitHub URL afterwards."""
    text = sql.read_text()
    assert text.count(LAUNCH) == (3 if sql.name == "records.sql" else 2)
    if worker := os.getenv("PDF_TEST_WORKER"):
        text = text.replace(LAUNCH, worker.replace("'", "''"))
    with duckdb.connect() as db:
        results = [db.execute(q).fetchall() for q in db.extract_statements(text)]
    if sql.name == "records.sql":
        assert results[-1] == [("S-1", "West", 2, 5), ("S-2", "East", 1, 4)]
        assert len(results[10]) == 3 and all(r[-1] == "matched" for r in results[10])
    else:
        assert sql.name == "flights.sql" and results[-1][0] == ("PSA AIRLINES", 1.10, 9.00, 7.90)


def main():
    """Check both examples and write a version-specific checksum manifest."""
    directory = Path(sys.argv[1]).resolve()
    examples = ROOT / "examples"
    bundle(
        directory,
        "records",
        examples / "records.sql",
        examples / "records.md",
        [examples / (name + ".pdf") for name in ("directory", "invoices", "shipments")],
    )
    bundle(
        directory,
        "flight-cancellations",
        examples / "flights/flights.sql",
        examples / "flights/README.md",
        [Path(".tools/flights") / (name + ".pdf") for name in ("january", "december")],
    )
    artifacts = [
        directory / WHEEL_NAME,
        directory / f"vgi_pdf_extractor_worker-{VERSION}.tar.gz",
        directory / "runtime-constraints.txt",
        directory / "records.zip",
        directory / "flight-cancellations.zip",
    ]
    (directory / "SHA256SUMS").write_text(
        "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n" for p in artifacts)
    )


if __name__ == "__main__":
    if sys.argv[1] == "--verify":
        verify(Path(sys.argv[2]))
    else:
        main()
