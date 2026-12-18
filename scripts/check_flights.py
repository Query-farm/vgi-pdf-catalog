"""Check the DOT walkthrough in stock DuckDB and assemble the verified offline data bundle."""

import hashlib
import json
import os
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
    path = Path(os.getenv("PDF_TEST_WORKER", ".venv/bin/vgi-pdf-extractor-worker")).resolve()
    location = "github-auto://Query-farm/vgi-pdf-extractor@v0.2.4"
    assert sql.count(location) == 2
    local = sql.replace(location, str(path).replace("'", "''"))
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
        for name, catalog, file, page, scheduled, cancelled in [
            ("jan_flights", "flight_report", files[0], 27, 539747, 16312),
            ("dec_flights", "prior_report", files[1], 29, 590581, 4151),
        ]:
            link = db.execute(f"""SELECT viewer_url FROM {catalog}.find_tables('flight cancellations')
                WHERE page = {page}""").fetchone()
            assert link and link[0].startswith(f"{file.resolve().as_uri()}#page={page}&viewrect=")
            assert db.execute(f"SELECT sum(scheduled),sum(cancelled) FROM {name}").fetchall() == [
                (scheduled, cancelled)
            ]
            assert db.execute(f"""SELECT flight_operations_scheduled,flight_operations_cancelled
                FROM {catalog}.read_table({page},1,layout:='report',include_totals:=true)
                WHERE _row_type!='detail'""").fetchall() == [(scheduled, cancelled)]
            assert db.execute(f"""SELECT _total_status, _detail_count,
                        _sum_flight_operations_scheduled, _sum_flight_operations_cancelled
                FROM {catalog}.read_table({page},1,layout:='report',include_totals:=true,
                  sum_columns:='flight_operations_scheduled,flight_operations_cancelled',validation:='strict')
                WHERE _row_type!='detail'""").fetchall() == [
                ("matched", 14 if page == 27 else 15, str(scheduled), str(cancelled))
            ]
            snapshot = db.execute(f"FROM {name} ORDER BY _row")
            (ROOT / f"{name}.json").write_text(
                json.dumps(
                    [dict(zip([d[0] for d in snapshot.description], row, strict=True)) for row in snapshot.fetchall()],
                    indent=2,
                )
                + "\n"
            )
        # A public citation should preserve the same rectangle without exposing the local path.
        url = "https://rosap.ntl.bts.gov/view/dot/84113/dot_84113_DS1.pdf"
        location = str(path).replace("'", "''")
        db.execute(f"""ATTACH 'pdf_extractor' AS published (
            TYPE vgi, LOCATION '{location}', PDF_PATH '{files[0].as_posix()}', SOURCE_URL '{url}'
        )""")
        assert db.execute("""SELECT t.viewer_url, f.viewer_url
            FROM published.tables t JOIN published.find_tables('flight cancellations') f USING (page, table_no)
            WHERE t.page = 27 AND t.table_no = 1""").fetchall() == [(url + "#page=27&viewrect=70,92,652,286",) * 2]
        linked = db.execute("""SELECT carrier1, flight_operations_cancelled, _row_url, _table_url
            FROM published.read_table('Table 6A',layout:='report',validation:='strict',include_links:=true)
            WHERE _row=26""").fetchone()
        assert linked and linked[:2] == ("PSA AIRLINES", 1899)
        phrase = "PSA%20AIRLINES%2094%2021094%201899%209.0%2014"
        assert linked[2] == f"{url}#page=27&search={phrase}&phrase=true&viewrect=70,330,652,13:~:text={phrase}"
        assert linked[3] == url + "#page=27&viewrect=70,92,652,286"
        cell = db.execute("""SELECT value, viewer_url FROM published.cells
            WHERE page=27 AND table_no=1 AND row_no=26 AND col_no=6""").fetchone()
        assert cell == ("1899", url + "#page=27&search=1899&phrase=true&viewrect=428,330,95,13:~:text=21094-,1899,-9.0")
        (ROOT / "results.json").write_text(json.dumps(results, default=str, indent=2) + "\n")
    with zipfile.ZipFile(ROOT / "flight-cancellations.zip", "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for asset in [*files, DEMO / "README.md", DEMO / "flights.sql"]:
            bundle.write(asset, asset.name)
    print("Verified both DOT reports and all queries. Bundle in .tools/flights/flight-cancellations.zip")


if __name__ == "__main__":
    main()
