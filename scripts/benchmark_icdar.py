"""Exercise the local VGI worker against the pinned ICDAR 2013 PDFs and structure annotations in Tabula."""

import argparse
import hashlib
import json
import unicodedata
import urllib.request
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree
from zipfile import ZipFile

import duckdb

REVISION = "2cdf3b4fd3f7e921dca8cc6814cdd9316be40f0f"
URL = f"https://codeload.github.com/tabulapdf/tabula-java/zip/{REVISION}"
SHA256 = "52365866df98280ed684944baa432c0a49b8dbd86914a878bd78271a07c13987"


def normalize(value: str | None) -> str:
    """Ignore whitespace runs and normalize Unicode, preserving punctuation and case."""
    return " ".join(unicodedata.normalize("NFC", value or "").split())


type CellBag = Counter[tuple[int, str]]
type RowBag = Counter[tuple[int, tuple[str, ...]]]


def record(page: int, values: list[str | None], cells: CellBag, rows: RowBag) -> None:
    """Match repeated entries at most once on the same page. Exclude blank positions."""
    row = tuple(s for value in values if (s := normalize(value)))
    if row:
        rows[page, row] += 1
        cells.update((page, text) for text in row)


def measure(db: duckdb.DuckDBPyConnection, filename: Path, xml: bytes) -> dict[str, int]:
    """Compare independent reference cells and ordered row contents with DuckDB results."""
    expected: CellBag = Counter()
    expected_rows: RowBag = Counter()
    root = ElementTree.fromstring(xml)
    for region in root.findall("table/region"):
        by_row: dict[int, dict[int, str]] = {}
        for cell in region.findall("cell"):
            row = by_row.setdefault(int(cell.attrib["start-row"]), {})
            row[int(cell.attrib["start-col"])] = cell.findtext("content") or ""
        for row in by_row.values():
            record(int(region.attrib["page"]), [row[i] for i in sorted(row)], expected, expected_rows)
    return compare(db, filename, expected, expected_rows, len(root.findall("table")))


def compare(
    db: duckdb.DuckDBPyConnection, filename: Path, expected: CellBag, expected_rows: RowBag, table_count: int
) -> dict[str, int]:
    """Exercise DuckDB discovery and both detection strategies against independently labeled data."""
    actual: CellBag = Counter()
    actual_rows: RowBag = Counter()
    path = str(filename).replace("'", "''")
    db.execute(f"ATTACH '{path}' AS pdf (TYPE vgi, LOCATION '.venv/bin/vgi-pdf-extractor-worker')")
    try:
        grids = db.execute("SELECT page, table_no, row_count, column_count FROM pdf.tables ORDER BY 1,2").fetchall()
        names = {
            (p, t): name
            for p, t, name in db.execute("SELECT page, table_no, extracted_name FROM pdf.tables").fetchall()
        }
        paths = {
            (p, t): loc
            for p, t, loc in db.execute("SELECT page, table_no, locator FROM pdf.find_tables('//table')").fetchall()
        }
        if paths.keys() != names.keys():
            raise ValueError("find_tables returned a different set of tables")
        if sorted(names.values()) != sorted(row[0] for row in db.execute("SHOW TABLES FROM pdf.extracted").fetchall()):
            raise ValueError("Extracted schema differs from the grid inventory")
        for page, num, height, width in grids:
            raw = db.execute(f"""SELECT * FROM pdf.read_table({page}, {num}, header_row := 0, all_varchar := true)
                                 ORDER BY _row""").fetchall()
            if len(raw) != height:
                raise ValueError("Row count differs from pdf.tables")
            for i, (p, t, r, *values) in enumerate(raw, 1):
                if (p, t, r, len(values)) != (page, num, i, width):
                    raise ValueError("Unexpected table dimensions or coordinates")
                record(page, values, actual, actual_rows)
        if filename.name == "eu-004.pdf":
            named = db.execute("FROM pdf.read_table(2, 'retail food outlets') ORDER BY _row").fetchall()
            if db.execute("FROM pdf.read_table('retail food outlets') ORDER BY _row").fetchall() != named:
                raise ValueError("Document-wide lookup disagrees with page-specific lookup")
            if len(named) != 15 or named != db.execute("FROM pdf.read_table(2, 2) ORDER BY _row").fetchall():
                raise ValueError("Printed caption selected the wrong grid")
        # Separately exercise the default dynamic types, including any unusual headings.
        for page, num, height, _ in grids:
            typed = db.execute(f"SELECT * FROM pdf.read_table({page}, {num}) ORDER BY _row").fetchall()
            discovered = db.execute(f'SELECT * FROM pdf.extracted."{names[page, num]}" ORDER BY _row').fetchall()
            by_path = db.execute("FROM pdf.read_table(?) ORDER BY _row", [paths[page, num]]).fetchall()
            if by_path != typed:
                raise ValueError("A locator returned different rows than the physical grid")
            if discovered != typed:
                raise ValueError("Extracted table differs from read_table")
            if len(typed) != height - 1:
                raise ValueError("Default header handling changed the number of data rows")
        combined = actual.copy()
        combined_rows = actual_rows.copy()
        text_pages = 0
        for (page,) in db.execute(
            "SELECT page FROM pdf.pages WHERE has_text EXCEPT SELECT page FROM pdf.tables"
        ).fetchall():
            try:
                extra = db.execute(f"""SELECT * FROM pdf.read_table({page}, 1, strategy := 'text',
                                   header_row := 0, all_varchar := true) ORDER BY _row""").fetchall()
            except duckdb.Error as exc:
                if "No aligned text grid found" in str(exc):
                    continue
                raise
            text_pages += 1
            for p, _, _, *values in extra:
                record(p, values, combined, combined_rows)
    finally:
        db.execute("DETACH pdf")
    return {
        "text_pages": text_pages,
        "combined_cells": combined.total(),
        "combined_matches": (expected & combined).total(),
        "combined_rows": combined_rows.total(),
        "combined_row_matches": (expected_rows & combined_rows).total(),
        "reference_tables": table_count,
        "grids": len(grids),
        "reference_cells": expected.total(),
        "extracted_cells": actual.total(),
        "matched_cells": (expected & actual).total(),
        "reference_rows": expected_rows.total(),
        "extracted_rows": actual_rows.total(),
        "matched_rows": (expected_rows & actual_rows).total(),
    }


def main() -> None:
    """Download only on first use. Keep failures visible and exit unsuccessfully on any SQL error."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=Path(".tools/icdar-tabula.zip"))
    parser.add_argument("--output", type=Path, default=Path(".tools/icdar-results.json"))
    parser.add_argument(
        "--baseline", type=Path, help="Fail if any file loses matching cells or rows or produces more unmatched cells."
    )
    args = parser.parse_args()
    baseline = json.loads(args.baseline.read_text()) if args.baseline else None
    if baseline and baseline["revision"] != REVISION:
        raise SystemExit("Baseline uses a different Tabula revision")
    if not args.archive.exists():
        args.archive.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(URL, timeout=60) as response:
            args.archive.write_bytes(response.read())
    if hashlib.sha256(args.archive.read_bytes()).hexdigest() != SHA256:
        raise SystemExit("Unexpected archive checksum. Verify the pinned Tabula archive before running.")
    results = {}
    failures = {}
    totals: Counter[str] = Counter()
    with TemporaryDirectory() as tmp, ZipFile(args.archive) as archive, duckdb.connect() as db:
        db.execute("CREATE EXTENSION REPOSITORY IF NOT EXISTS query.farm; INSTALL AND LOAD vgi FROM query.farm;")
        names = sorted(n for n in archive.namelist() if "/icdar2013-dataset/" in n and n.endswith(".pdf"))
        if len(names) != 67:
            raise ValueError("Expected 67 competition files")
        for name in names:
            path = Path(tmp) / Path(name).name
            path.write_bytes(archive.read(name))
            try:
                result = measure(db, path, archive.read(name[:-4] + "-str.xml"))
            except Exception as exc:
                failures[path.name] = str(exc)
                print(path.name, str(exc)[:180], flush=True)
                continue
            results[path.name] = result
            totals.update(result)
            print(
                path.name,
                result["grids"],
                "grids,",
                result["matched_cells"],
                "/",
                result["reference_cells"],
                "cells",
                flush=True,
            )
    summary = {
        "revision": REVISION,
        "duckdb": duckdb.__version__,
        "files_completed": len(results),
        "files_with_either": sum(r["grids"] + r["text_pages"] > 0 for r in results.values()),
        "files_with_grids": sum(r["grids"] > 0 for r in results.values()),
        "failures": failures,
        "completed_totals": totals,
    }
    print(json.dumps(summary, indent=2))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({**summary, "files": results}, indent=2) + "\n")
    if failures:
        raise SystemExit(1)
    if baseline:
        regressions = []
        for name, old in baseline["files"].items():
            cur = results[name]
            for metric in ("matched_cells", "matched_rows", "combined_matches", "combined_row_matches"):
                if cur[metric] < old[metric]:
                    regressions.append(f"{name} {metric} dropped from {old[metric]} to {cur[metric]}")
            for count, matches in (("extracted_cells", "matched_cells"), ("combined_cells", "combined_matches")):
                if cur[count] - cur[matches] > old[count] - old[matches]:
                    regressions.append(f"{name} additional unmatched {count}")
        if regressions:
            raise SystemExit("\n".join(regressions))
        print("No per-file regressions against", args.baseline)


if __name__ == "__main__":
    main()
