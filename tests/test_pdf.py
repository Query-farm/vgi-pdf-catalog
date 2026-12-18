"""PDF-specific parsing, catalog discovery, error handling and attachment isolation."""

from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import pytest
from reportlab.pdfgen.canvas import Canvas
from vgi.catalog import SchemaObjectType

from pdf_catalog_worker.datasets import infer
from pdf_catalog_worker.document import SAMPLE, document, headers, parse, snapshot
from pdf_catalog_worker.worker import LocalPdfCatalog, PdfCatalog


def one_page(*, password: str | None = None, label: str | None = None) -> bytes:
    buf = BytesIO()
    pdf = Canvas(buf, encrypt=password, invariant=1)
    pdf.grid([80, 250, 400], [710, 670, 630])
    if label:
        pdf.drawString(90, 680, label)
        pdf.drawString(270, 680, "Name")
        pdf.drawString(90, 640, "Ada")
        pdf.drawString(270, 640, "36")
    pdf.showPage()
    pdf.save()
    return buf.getvalue()


def test_unique_headings_and_literal_text() -> None:
    assert headers(["Name", "Name", "name_2", None, "10%", "Preço", "City / Town", "'; DROP TABLE t;--"]) == [
        "name",
        "name_2",
        "name_2_2",
        "column_4",
        "c_10",
        "preço",
        "city_town",
        "drop_table_t",
    ]
    doc = parse(one_page(label="Name"))
    assert doc.rows["cells"][1]["value"] == "Name"
    assert doc.rows["page_1_table_1"] == [{"_page": 1, "_row": 2, "name": "Ada", "name_2": "36"}]


def test_no_text_and_empty_boxes() -> None:
    doc = parse(one_page())
    assert doc.rows["pages"][0]["has_text"] is False
    assert doc.rows["pages"][0]["text"] == ""
    assert not doc.datasets and not doc.rows["columns"] and "data" not in doc.rows
    assert not doc.rows["words"] and not doc.rows["cells"] and not doc.grids


def test_unreadable_input(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="local"):
        snapshot(tmp_path / "missing.pdf")
    with pytest.raises(ValueError, match="Expected"):
        parse(b"invalid")
    with pytest.raises(ValueError, match="Password"):
        parse(one_page(password="offline-test"))


def test_two_catalogs_and_version_change(tmp_path: Path) -> None:
    path = tmp_path / "different columns.pdf"
    path.write_bytes(one_page(label="Name"))
    catalog = LocalPdfCatalog()

    def inventory(file: Path) -> set[str]:
        result = catalog.catalog_attach(name=str(file), options={}, data_version_spec=None, implementation_version=None)
        key = result.attach_opaque_data
        assert key is not None
        schema = catalog.catalog_contents(attach_opaque_data=key).schemas[0]
        assert (schema.schema.estimated_object_count or {})["table"] == len(schema.tables)
        direct = catalog.schema_contents(
            attach_opaque_data=key, transaction_opaque_data=None, path=["main"], type=SchemaObjectType.TABLE
        )
        assert [t.name for t in direct] == [t.name for t in schema.tables]
        return {t.name for t in schema.tables}

    assert inventory(SAMPLE) - inventory(path) == {"page_2_table_1"}
    key = snapshot(path)
    path.write_bytes(one_page())
    document.cache_clear()
    with pytest.raises(ValueError, match="changed"):
        document(key)
    assert not document(snapshot(path)).grids


def test_remote_worker_rejects_paths_even_for_valid_pdfs() -> None:
    with pytest.raises(ValueError, match="local stdio"):
        PdfCatalog().catalog_attach(name=str(SAMPLE), options={}, data_version_spec=None, implementation_version=None)


def test_infer_full_column() -> None:
    assert infer("total", ["-1.20", None, "3", " "]) == ("DECIMAL(18,2)", [Decimal("-1.20"), None, Decimal(3), None])
    assert infer("amount", ["999999999999999999.90"])[0] == "DECIMAL(38,2)"
    assert infer("day", ["2024-02-29", ""]) == ("DATE", [date(2024, 2, 29), None])
    assert infer("qty", [str(-(2**63)), "+4"]) == ("BIGINT", [-(2**63), 4])
    assert infer("empty", [None, "  "]) == ("VARCHAR", [None, None])


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("order_id", "1234"),
        ("sku", "1234"),
        ("amount", "0012"),
        ("qty", str(2**63)),
        ("price", "9" * 38 + ".01"),
        ("day", "2026-02-29"),
        ("units", "N/A"),
        ("amount", "$150"),
    ],
)
def test_ambiguous_columns_remain_text(name: str, value: str) -> None:
    assert infer(name, [value]) == ("VARCHAR", [value])


def test_grouping_checks_all_rows_and_keeps_ambiguous_layouts_separate() -> None:
    buf = BytesIO()
    pdf = Canvas(buf, invariant=1)
    for header, value in [("Units", "12"), ("Units", "N/A"), ("Name", "5"), ("Name", "7"), ("", "8"), ("", "9")]:
        pdf.grid([80, 250, 400], [710, 670, 630])
        pdf.drawString(90, 680, "Name")
        pdf.drawString(270, 680, header)
        pdf.drawString(90, 640, "Ada")
        pdf.drawString(270, 640, value)
        pdf.showPage()
    pdf.save()
    doc = parse(buf.getvalue())
    assert [g["data_table"] for g in doc.rows["tables"]] == ["data_1", "data_1", "data_2", "data_3", "data_4", "data_5"]
    assert doc.datasets["data_1"] == [("name", "VARCHAR"), ("units", "VARCHAR")]
    assert [row["units"] for row in doc.rows["data_1"]] == ["12", "N/A"]


def test_schema_lookup_and_empty_inventory(tmp_path: Path) -> None:
    catalog = LocalPdfCatalog()
    path = tmp_path / "blank.pdf"
    path.write_bytes(one_page())
    for filename, count in ((path, 0), (SAMPLE, 2)):
        result = catalog.catalog_attach(
            name=str(filename), options={}, data_version_spec=None, implementation_version=None
        )
        key = result.attach_opaque_data
        assert key is not None
        schemas = catalog.catalog_contents(attach_opaque_data=key).schemas
        assert [s.schema.path for s in schemas] == [["main"], ["extracted"], ["records"]]
        assert not schemas[2].tables
        assert len(schemas[1].tables) == count
        info = catalog.schema_get(path=["EXTRACTED"], attach_opaque_data=key, transaction_opaque_data=None)
        assert info and info.estimated_object_count and info.estimated_object_count["table"] == count
        table = catalog.table_get(
            attach_opaque_data=key, transaction_opaque_data=None, schema_path=["extracted"], name="PAGE_001_TABLE_01"
        )
        assert (table is not None) == bool(count)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_link_rectangles(rotation: int) -> None:
    buf = BytesIO()
    pdf = Canvas(buf, pagesize=(400, 600), invariant=1)
    pdf.setPageRotation(rotation)
    pdf.linkURL("https://query.farm/", (10, 20, 30, 60))
    pdf.showPage()
    pdf.save()
    doc = parse(buf.getvalue())
    (link,) = doc.rows["links"]
    assert link["uri"] == "https://query.farm/"
    assert (link["x0"], link["top"], link["x1"], link["bottom"]) == {
        0: (10, 540, 30, 580),
        90: (20, 10, 60, 30),
        180: (370, 20, 390, 60),
        270: (340, 570, 380, 590),
    }[rotation]


def test_viewer_links_distinguish_tables_and_keep_file_paths_local(tmp_path: Path) -> None:
    path = tmp_path / "Quarter #1 and 2.pdf"
    buf = BytesIO()
    pdf = Canvas(buf, pagesize=(600, 800), invariant=1)
    pdf.grid([20, 60, 120], [750, 730, 710])
    pdf.grid([40, 80, 160], [610, 590, 570])
    pdf.drawString(22, 734, "Year")
    pdf.drawString(42, 594, "Date")
    pdf.showPage()
    pdf.save()
    path.write_bytes(buf.getvalue())

    def links(**options: str) -> list[str]:
        result = LocalPdfCatalog().catalog_attach(
            name=str(path), options=options, data_version_spec=None, implementation_version=None
        )
        assert result.attach_opaque_data
        return [row["viewer_url"] for row in document(result.attach_opaque_data).rows["tables"]]

    urls = links()
    assert urls == [
        path.resolve().as_uri() + suffix
        for suffix in ("#page=1&viewrect=20,50,100,40", "#page=1&viewrect=40,190,120,40")
    ]
    assert "%20%231" in urls[0]
    public = "https://example.org/report.pdf"
    assert links(SOURCE_URL=public) == [url.replace(path.resolve().as_uri(), public) for url in urls]
    assert links() == urls
    assert all(row["viewer_url"] is None for row in document(snapshot(SAMPLE)).rows["tables"])


@pytest.mark.parametrize(
    "url",
    [
        "file:///tmp/doc.pdf",
        "javascript:alert(1)",
        "https://x@y/doc.pdf",
        "https://site/doc#page=1",
        "https://site/doc?secret=a",
        "https:///a",
        "https://s/a b",
        "https://s/\n",
    ],
)
def test_reject_unsafe_source_urls(url: str) -> None:
    with pytest.raises(ValueError, match="SOURCE_URL"):
        LocalPdfCatalog().catalog_attach(
            name=str(SAMPLE), options={"source_url": url}, data_version_spec=None, implementation_version=None
        )
