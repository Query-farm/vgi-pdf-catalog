"""Exercise text fragment encoding, ambiguity and conservative page fallbacks."""

from io import BytesIO
from pathlib import Path

import pyarrow as pa
from reportlab.pdfgen.canvas import Canvas

from pdf_catalog_worker.citations import link_batch, region
from pdf_catalog_worker.document import SAMPLE, Document, Options, document, parse, snapshot

PUBLIC = "https://example.org/sales.pdf"


def report() -> Document:
    buffer = BytesIO()
    pdf = Canvas(buffer, pagesize=(640, 800), invariant=1)
    for first, second in [("North", "Total"), ("South", "Cost")]:
        pdf.grid([20, 340, 590], [750, 710, 670, 630, 590])
        for y, label, amount in [
            (720, "Product", "Units"),
            (680, first, "1899"),
            (640, second, "22"),
            (600, "Météo & C#-1, 50% + ?a=b", "22"),
        ]:
            pdf.drawString(25, y, label)
            pdf.drawString(345, y, amount)
        pdf.showPage()
    pdf.save()
    return parse(buffer.getvalue(), Options(source_url=PUBLIC))


def test_duplicate_and_escaped_values() -> None:
    links = report().citations
    assert links.cell(1, 1, 2, 2) == (
        PUBLIC + "#page=1&search=1899&phrase=true&viewrect=340,90,250,40:~:text=north-,1899,-total"
    )
    assert links.cell(2, 1, 2, 2) == (
        PUBLIC + "#page=2&search=1899&phrase=true&viewrect=340,90,250,40:~:text=south-,1899,-cost"
    )
    assert links.cell(1, 1, 3, 2) == PUBLIC + "#page=1&viewrect=340,130,250,40"
    assert links.cell(1, 1, 4, 2) == PUBLIC + "#page=1&viewrect=340,170,250,40"
    assert links.row_links(1, 1, 4)[0] == PUBLIC + "#page=1&viewrect=20,170,570,40"
    encoded = links.link(1, "North 1899", (0, 10, 440, 120))
    assert encoded and encoded.endswith(":~:text=North%201899")
    # A unique phrase containing URL syntax cannot inject a second directive.
    text = "Total 22 Météo & C#-1, 50% + ?a=b"
    url = links.link(1, text, (0, 10, 440, 120))
    assert url and url.count("#") == 1 and url.count("text=") == 1
    assert url.endswith(":~:text=Total%2022%20M%C3%A9t%C3%A9o%20%26%20C%23%2D1%2C%2050%25%20%2B%20%3Fa%3Db")


def test_links_require_real_evidence() -> None:
    doc = report()
    links = doc.citations
    assert links.link(None) is None
    assert links.link(1, "absent", (1, 2, 4, 6)) == PUBLIC + "#page=1&viewrect=1,2,3,4"
    assert links.link(1, "North", None) == PUBLIC + "#page=1"
    assert links.link(1, "x" * 4000, (1, 2, 4, 6)) == PUBLIC + "#page=1&viewrect=1,2,3,4"
    assert region((4.2, 12.8, 23.7, 40.5), (10, 10, 35, 36)) == "&viewrect=0,2,14,24"
    assert not region((1, 2, 4, 6), (9, 10, 24, 26))
    assert document(snapshot(SAMPLE)).citations.row_links(1, 1, 2) == (None, None)
    for status in ("conflict", "vision_only", "missing", "unverified"):
        field = {"page": 1, "value": "North", "status": status, "x0": 20, "top": 90, "x1": 340, "bottom": 130}
        assert links.cite(field)["viewer_url"] == PUBLIC + "#page=1"
        assert "viewer_url" not in field


def test_batch_preserves_source_and_validation() -> None:
    doc = report()
    batch = pa.record_batch(
        {
            "_page": [1, 2, 2, 1],
            "_table": [1, 1, None, 1],
            "_row": [2, 2, 800, 2],
            "_validation": ["native", "matched", "vision_only", "conflict"],
        }
    )
    linked = link_batch(doc, batch)
    assert linked.schema.names[-2:] == ["_row_url", "_table_url"]
    rows = linked.to_pylist()
    assert "North%201899" in rows[0]["_row_url"]
    assert "South%201899" in rows[1]["_row_url"]
    for item in rows[2:]:
        assert item["_row_url"] == item["_table_url"] == PUBLIC + f"#page={item['_page']}"
    assert link_batch(doc, batch.slice(0, 0)).num_rows == 0
    assert link_batch(doc, batch, inferred=True).column("_table_url")[0].as_py() == PUBLIC + "#page=1"


def test_financial_links_keep_source_format_and_missing_metrics() -> None:
    doc = document(snapshot(Path(__file__).parents[1] / "examples/annual.pdf"))
    row = next(x for x in doc.rows["income_statement"] if x["reporting_period"] == "2024")
    linked = doc.citations.cite(row)
    assert "search=%2820%29&" in linked["net_income_url"]
    assert "net_income_url" not in row
    assert "net_income_url" not in doc.citations.cite({**row, "_metric_cells": {}, "net_income": None})
