"""Verify the irregular layout walkthrough on five pinned original PDFs using stock DuckDB."""

from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

import duckdb
from benchmark_icdar import SHA256, URL, normalize
from check_corpus import CACHE, fetch

ROOT = CACHE / "table-examples"


def main() -> None:
    """Compare every recovered loan observation and its column hierarchy to the original ICDAR annotations."""
    ROOT.mkdir(exist_ok=True, parents=True)
    with ZipFile(fetch(URL, CACHE / "icdar-tabula.zip", SHA256)) as archive:
        for name in ("us-004", "eu-004", "eu-025", "spanning_cells", "twotables"):
            (entry,) = [
                path
                for path in archive.namelist()
                if path.endswith(f"/{name}.pdf") and ("/icdar2013-dataset/" in path) == ("-" in name)
            ]
            (ROOT / f"{name}.pdf").write_bytes(archive.read(entry))
            if name == "us-004":
                xml = ElementTree.fromstring(archive.read(entry[:-4] + "-str.xml"))
    ref = {
        (int(c.attrib["start-row"]) + 1, int(c.attrib["start-col"]) + 1): normalize(c.findtext("content"))
        for c in xml.findall("table/region[@page='2']/cell")
    }
    with duckdb.connect() as db:
        results = []
        for query in db.extract_statements(Path("examples/irregular.sql").read_text()):
            cur = db.execute(query)
            if query.type == duckdb.StatementType.SELECT:
                results.append(cur.fetchall())
        hint, mortgage, servers, retail, equity, survey = results
        assert hint[0][:5] == (2, 1, "pivot", 2, 1)
        assert [(r[2], r[3]) for r in mortgage] == [
            ("12/31/2009", 4151000),
            ("12/31/2010", 4090000),
            ("6/30/2011", 3925000),
        ]
        assert [(r[2], r[3]) for r in servers] == [(5, 8461), (5, 6810), (5, 7289)]
        assert sum(r[2] for r in retail) == 43 and sum(r[3] for r in retail) == 13
        assert equity[3] == ("自己株式", "△747", -747)
        assert [r[2] for r in survey] == [36, 102, 16, 33, 270, 32]
        assert db.execute("""SELECT _row FROM servers.read_table(1,1,layout:='sections',include_links:=true)
                            WHERE _section_no=2 AND _row_url IS NOT NULL ORDER BY 1""").fetchall() == [
            (n,) for n in range(10, 15)
        ]
        for catalog, page, table, layout, depth, width, sections in [
            ("equity", 1, 1, "pivot", 2, 1, 0),
            ("equity", 1, 2, "pivot", 2, 1, 0),
            ("retail", 9, 1, "pivot", 2, 1, 0),
            ("servers", 1, 1, "sections", 1, 1, 3),
            ("survey", 2, 1, "pivot", 2, 1, 0),
        ]:
            assert db.execute(f"""SELECT suggested_layout,suggested_header_row,suggested_row_headers,section_count
                              FROM {catalog}.tables WHERE page={page} AND table_no={table}""").fetchone() == (
                layout,
                depth,
                width,
                sections,
            )
        assert db.execute("""SELECT column_label,count(*) FROM equity.read_table(1,2,layout:='pivot',header_row:=2)
                              WHERE column_group IS NULL GROUP BY _col,column_label ORDER BY _col""").fetchall() == [
            ("少数株主持分", 8),
            ("純資産合計", 8),
        ]
        rows = db.execute("""SELECT _row,_col,_row_group,loan_type,column_group,column_label,value,
                                  _cell_url=c.viewer_url
                           FROM loans.read_table('/document/page[2]/table[1]',layout:='pivot',
                              header_row:=2,include_totals:=true,include_links:=true,validation:='strict') p
                           JOIN (SELECT row_no,col_no,viewer_url FROM loans.cells) c
                           ON p._row=c.row_no AND p._col=c.col_no""").fetchall()
        assert {(row[0], row[1]) for row in rows} == {(r, c) for r, c in ref if r > 2 and c > 1}
        for r, c, group, loan, period, measure, value, linked in rows:
            expected_group = ref[3, 1] if 4 <= r <= 7 else ref[11, 1] if 12 <= r <= 14 else None
            assert group == expected_group
            assert (loan, period, measure) == (ref[r, 1], ref[1, c - c % 2], ref[2, c])
            assert value == Decimal(ref[r, c].replace(",", "")) and linked
        print(f"Five original PDFs passed. Verified {len(rows)} loan cells with headings, groups and citations.")


if __name__ == "__main__":
    main()
