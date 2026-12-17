"""Check the DOT walkthrough in stock DuckDB and assemble the verified offline data bundle."""

import hashlib
import json
import os
import re
import urllib.request
import zipfile
from pathlib import Path

import duckdb

SOURCES = {
    "january": (84113, "07c491235289470531c79e40f51bd7dc00605ce2ee9882b2dd35bce7b0a28411"),
    "december": (82026, "64ed6608b102c543b82e4a4c4e0addb32794abb74fdf2027e6acaaca5d889610"),
}
ROOT = Path(".tools/flights")
DEMO = Path("examples/flights")


def download(month: str) -> Path:
    """Use the archived original, rejecting unexpected file changes."""
    ident, checksum = SOURCES[month]
    path = ROOT / f"{month}.pdf"
    if not path.is_file():
        url = f"https://rosap.ntl.bts.gov/view/dot/{ident}/dot_{ident}_DS1.pdf"
        with urllib.request.urlopen(url, timeout=90) as stream:
            data = stream.read(4_000_000)
        if hashlib.sha256(data).hexdigest() != checksum:
            raise ValueError(f"Unexpected response for {month}")
        path.write_bytes(data)
    if hashlib.sha256(path.read_bytes()).hexdigest() != checksum:
        raise ValueError(f"Unexpected checksum for {path}")
    return path


def main() -> None:
    """Verify both layouts, printed totals, comparison keys, source cells and the final ranking."""
    ROOT.mkdir(exist_ok=True, parents=True)
    files = [download(month) for month in SOURCES]
    sql = (DEMO / "flights.sql").read_text()
    path = Path(os.getenv("PDF_TEST_WORKER", ".venv/bin/vgi-pdf-catalog-worker")).resolve()
    local = re.sub(r"LOCATION 'uvx [^']+'", lambda _: "LOCATION '" + str(path).replace("'", "''") + "'", sql)
    for pdf in files:
        local = local.replace("'" + pdf.name + "'", "'" + pdf.as_posix() + "'")
    with duckdb.connect() as db:
        results = []
        for statement in db.extract_statements(local):
            cur = db.execute(statement)
            results.append({"columns": [d[0] for d in cur.description], "rows": cur.fetchall()})
        assert [r[:2] for r in results[3]["rows"]] == [(26, 1), (27, 1)]
        assert results[5]["rows"] == [(14, 539747, 16312, 3.02)]
        assert results[6]["rows"][0] == ("SOUTHWEST AIRLINES", 105307, 3016)
        assert results[7]["rows"][0] == ("PSA AIRLINES", 21094, 1899, 9.0)
        assert results[8]["rows"] == [(1, "PSA AIRLINES"), (2, "94"), (4, "21094"), (6, "1899"), (8, "9.0"), (9, "14")]
        assert results[-2]["rows"] == [("ENDEAVOR AIR", 1, 0)]
        assert results[-1]["rows"][0] == ("PSA AIRLINES", 1.10, 9.00, 7.90)
        for name, month, page, scheduled, cancelled in [
            ("jan", "january", 27, 539747, 16312),
            ("dec_flights", "december", 29, 590581, 4151),
        ]:
            assert db.execute(f"SELECT sum(scheduled),sum(cancelled) FROM {name}").fetchall() == [
                (scheduled, cancelled)
            ]
            assert db.execute(f"""SELECT flight_operations_scheduled,flight_operations_cancelled
                FROM {month}.read_table({page},1,layout:='report',include_totals:=true)
                WHERE _row_type!='detail'""").fetchall() == [(scheduled, cancelled)]
            snapshot = db.execute(f"FROM {name} ORDER BY _row")
            (ROOT / f"{name}.json").write_text(
                json.dumps(
                    [dict(zip([d[0] for d in snapshot.description], row, strict=True)) for row in snapshot.fetchall()],
                    indent=2,
                )
                + "\n"
            )
        (ROOT / "results.json").write_text(json.dumps(results, default=str, indent=2) + "\n")
    with zipfile.ZipFile(ROOT / "flight-cancellations.zip", "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for asset in [*files, DEMO / "README.md", DEMO / "flights.sql"]:
            bundle.write(asset, asset.name)
    print("Verified both DOT reports and all queries. Bundle in .tools/flights/flight-cancellations.zip")


if __name__ == "__main__":
    main()
