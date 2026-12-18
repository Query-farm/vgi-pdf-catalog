"""Run stock DuckDB against Tabula, pdfplumber and a pinned sample of PubTables-1M test PDFs."""

import csv
import hashlib
import io
import json
import tarfile
import urllib.request
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import duckdb
from benchmark_icdar import SHA256, URL, compare, normalize, record

CACHE = Path(".tools")
PLUMBER = "https://codeload.github.com/jsvine/pdfplumber/zip/af4c1b149d736e876197c345a6b0378d17b3d189"
PREFIX = (
    "https://huggingface.co/datasets/bsmock/pubtables-1m/resolve/"
    "35b1c097807e0b07ec5313879b85956b7b3890db/PubTables-1M-PDF_Annotations.tar.gz"
)
# The pdfplumber fuzz collection includes deliberately broken syntax and invalid page trees.
REJECT = {
    "encrypted.pdf": "Password-protected",
    "password-example.pdf": "Password-protected",
    "empty.pdf": "Expected a PDF",
    "issue-297-example.pdf": "PDF has no pages",
    "6085913544818688.pdf": "Expected a PDF",
    "6400141380878336.pdf": "Expected a PDF",
    **{
        n + ".pdf": "Could not parse PDF structure"
        for n in (
            "4646567755972608",
            "4691742750474240",
            "4736668896133120",
            "5177159198507008",
            "5809779695484928",
            "6013812888633344",
            "6515565732102144",
        )
    },
}


def fetch(url: str, target: Path, digest: str, size: int | None = None) -> Path:
    """Pin all input bytes. Limit the large annotations archive to the reproducible prefix."""
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        request = urllib.request.Request(url, headers={"Range": f"bytes=0-{size - 1}"} if size else {})
        with urllib.request.urlopen(request, timeout=60) as source:
            data = source.read(size or 32 * 1024 * 1024)
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Unexpected download for {target.name}")
        target.write_bytes(data)
    if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
        raise ValueError(f"Checksum mismatch for {target}")
    return target


def check_pdf(db: duckdb.DuckDBPyConnection, path: Path, archive: ZipFile) -> dict:
    """Check schema discovery, every grid, and targeted expectations from upstream fixtures."""
    name = path.name
    try:
        db.execute(f"""ATTACH '{str(path).replace("'", "''")}' AS pdf
                   (TYPE vgi, LOCATION '.venv/bin/vgi-pdf-extractor-worker')""")
    except duckdb.Error as error:
        if name in REJECT and REJECT[name] in str(error):
            return {"rejected": REJECT[name]}
        raise
    try:
        if name in REJECT:
            raise ValueError("Unexpectedly opened an input previously classified as unreadable")
        pages, words, grids, links = db.execute(
            "SELECT page_count,word_count,table_count,link_count FROM pdf.document"
        ).fetchone()
        assert pages == db.execute("SELECT count(*) FROM pdf.pages").fetchone()[0]
        assert links == db.execute("SELECT count(*) FROM pdf.links").fetchone()[0]
        assert words == db.execute("SELECT count(*) FROM pdf.words").fetchone()[0]
        listing = db.execute("SHOW TABLES FROM pdf.extracted").fetchall()
        info = db.execute(
            "SELECT page,table_no,extracted_name,row_count,column_count FROM pdf.tables ORDER BY 1,2"
        ).fetchall()
        assert grids == len(info) == len(listing)
        assert sorted(listing) == sorted((row[2],) for row in info)
        paths = {
            (p, t): loc
            for p, t, loc in db.execute("SELECT page, table_no, locator FROM pdf.find_tables('//table')").fetchall()
        }
        assert len(paths) == grids
        for page, num, relation, height, width in info:
            result = db.execute(f'SELECT * FROM pdf.extracted."{relation}" ORDER BY _row')
            columns = result.description
            rows = result.fetchall()
            dynamic = db.execute(f"SELECT * FROM pdf.read_table({page},{num}) ORDER BY _row")
            assert dynamic.description == columns and dynamic.fetchall() == rows
            located = db.execute("FROM pdf.read_table(?) ORDER BY _row", [paths[page, num]])
            assert located.description == columns and located.fetchall() == rows
            assert len(rows) == height - 1 and len(columns) == width + 3
        if name in {"spanning_cells.pdf", "frx_2012_disclosure.pdf"}:
            csv_name = next(p for p in archive.namelist() if p.endswith(f"/csv/{path.stem}.csv"))
            reference = list(csv.reader(io.StringIO(archive.read(csv_name).decode("utf8"))))
            cells = db.execute(
                "SELECT list(value ORDER BY col_no) FROM pdf.cells "
                "GROUP BY page,table_no,row_no ORDER BY page,table_no,row_no"
            ).fetchall()

            def clean(row: list) -> list[str]:
                return ["".join((s or "").split()) for s in row]

            assert [clean(r[0]) for r in cells] == [clean(r) for r in reference]
        # Check field boundaries without storing or printing any of the form contents.
        if name in {"150109DSP-Milw-505-90D.pdf", "issue-13-151201DSP-Fond-581-90D.pdf"}:
            assert db.execute("""SELECT count(*), count(agency),count(case_tracking_number),
                                  countif(contains(case_tracking_number, 'Agency:'))
                                  FROM pdf.records.case_file""").fetchone() == (1, 1, 1, 0)
            assert db.execute("""SELECT count(*) FROM pdf.record_fields a JOIN pdf.record_fields b
                                  USING (_record_id,page,line_no)
                                  WHERE a.field_name='case_tracking_number' AND b.field_name='agency'
                                  AND a.x1 < b.x0""").fetchone() == (1,)
        if name == "sydney_disclosure_contract.pdf":
            assert db.execute("""SELECT count(*),count(address),count(effective_date)
                                  FROM pdf.read_records(starts_with:='Name',ends_with:='Duration',
                                  expected_rows:=1,validation:='strict')""").fetchone() == (1, 1, 1)
        if name == "federal-register-2020-17221.pdf":
            assert (pages, links) == (15, 35)
        if name == "issue-336-example.pdf":
            assert [r[3] for r in info] == [8, 11, 2]
        if name == "table-curves-example.pdf":
            assert db.execute("SELECT count(*) FROM pdf.cells WHERE value='Uncommon'").fetchone()[0] > 0
        return {"pages": pages, "grids": grids, "links": links, "words": words}
    finally:
        db.execute("DETACH pdf")


def pubtables(db: duckdb.DuckDBPyConnection) -> dict:
    """Match the 11 test-split annotations in a fixed prefix to the original PMC PDFs."""
    source = fetch(
        PREFIX,
        CACHE / "pubtables-prefix.gz",
        "3712e4db69fc8d506a864c35aeaf050d4a8bf66f2b7c125e953b50f2a5be5ead",
        1024000,
    )
    files = json.loads(Path("benchmarks/pmc-sha256.json").read_text())
    results = {}
    with tarfile.open(source, "r|gz") as archive:
        for item in archive:
            pmc = item.name.removesuffix("_tables.json")
            if pmc not in files:
                continue
            tables = json.load(archive.extractfile(item))
            assert all(t["split"] == "test" and t["pmc_id"] == pmc for t in tables)
            path = fetch(
                f"https://pmc-oa-opendata.s3.amazonaws.com/{pmc}.1/{pmc}.1.pdf",
                CACHE / "pmc" / f"{pmc}.pdf",
                files[pmc],
            )
            cells, rows = Counter(), Counter()
            for table in tables:
                by_row = {}
                for cell in table["cells"]:
                    by_row.setdefault(min(cell["row_nums"]), {})[min(cell["column_nums"])] = cell["pdf_text_content"]
                for row in by_row.values():
                    record(table["pdf_page_index"] + 1, [row[i] for i in sorted(row)], cells, rows)
            results[pmc] = compare(db, path, cells, rows, len(tables))
            # Separately measure extraction given known table boundaries. This is not automatic detection.
            db.execute(f"ATTACH '{path}' AS article (TYPE vgi, LOCATION '.venv/bin/vgi-pdf-extractor-worker')")
            region_matches = region_cells = region_rows = 0
            try:
                for table in tables:
                    page = table["pdf_page_index"] + 1
                    x0, top, x1, bottom = map(float, table["pdf_table_bbox"])
                    query = f"""SELECT * EXCLUDE(_page,_table,_row) FROM article.read_table(
                         {page}, 1, strategy := 'text', header_row := 0, all_varchar := true,
                         x0 := {x0}, top := {top}, x1 := {x1}, bottom := {bottom}) ORDER BY _row"""
                    region = db.execute(query).fetchall()
                    expected = Counter(
                        normalize(c["pdf_text_content"]) for c in table["cells"] if normalize(c["pdf_text_content"])
                    )
                    detected = Counter(normalize(c) for row in region for c in row if normalize(c))
                    region_cells += detected.total()
                    region_matches += (expected & detected).total()
                    region_rows += len(region)
            finally:
                db.execute("DETACH article")
            results[pmc].update(region_matches=region_matches, region_cells=region_cells, region_rows=region_rows)
            print(pmc, results[pmc]["combined_matches"], "/", cells.total(), flush=True)
            if len(results) == len(files):
                break
    assert results.keys() == files.keys()
    return results


def main() -> None:
    """Report failures per fixture without concealing them in a total file count."""
    suites = {
        "tabula": fetch(URL, CACHE / "icdar-tabula.zip", SHA256),
        "pdfplumber": fetch(
            PLUMBER, CACHE / "pdfplumber.zip", "26f10a4f1b3a428459b171a13422e71acb3402407207461fb661ddc24f5942b8"
        ),
    }
    results = {}
    failures = {}
    with TemporaryDirectory() as tmp, duckdb.connect() as db:
        db.execute("CREATE EXTENSION REPOSITORY IF NOT EXISTS query.farm; INSTALL AND LOAD vgi FROM query.farm;")
        for suite, source in suites.items():
            with ZipFile(source) as archive:
                for entry in archive.namelist():
                    if not entry.endswith(".pdf") or "icdar2013-dataset" in entry:
                        continue
                    path = Path(tmp) / Path(entry).name
                    path.write_bytes(archive.read(entry))
                    key = f"{suite}/{path.name}"
                    print(key, flush=True)
                    try:
                        results[key] = check_pdf(db, path, archive)
                    except Exception as exc:
                        failures[key] = repr(exc)[:300]
                        print("FAIL", key, failures[key], flush=True)
        pts = pubtables(db)
    report = {"fixtures": results, "failures": failures, "pubtables": pts}
    (CACHE / "wide-results.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(
        len(results),
        "fixtures,",
        sum("rejected" in v for v in results.values()),
        "expected rejections,",
        len(pts),
        "PubTables PDFs",
    )
    print("PubTables", sum((Counter(r) for r in pts.values()), Counter()))
    baseline = json.loads(Path("benchmarks/wide.json").read_text())
    for group in ("fixtures", "pubtables"):
        for name, measurements in baseline[group].items():
            if report[group].get(name) != measurements:
                failures.setdefault(
                    f"{group}/{name}", "Results changed. Compare .tools/wide-results.json with benchmarks/wide.json."
                )
    if failures or len(results) != 122:
        raise SystemExit(failures or "Incorrect fixture count")


if __name__ == "__main__":
    main()
