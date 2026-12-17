"""Exercise tagged PDF names, untagged layout hints and page-local resolution."""

from io import BytesIO

import pytest
from reportlab.pdfbase.pdfdoc import PDFArray, PDFDictionary, PDFName, PDFString
from reportlab.pdfgen.canvas import Canvas

from pdf_catalog_worker.document import parse
from pdf_catalog_worker.labels import lookup


def tagged_pdf(title: str | None) -> bytes:
    """Create a small PDF with real marked-content references for a caption and grid."""
    stream = BytesIO()
    pdf = Canvas(stream, invariant=1)
    doc = pdf._doc  # type: ignore[attr-defined]  # ReportLab has no public structure-tree builder.
    page = doc.thisPageRef()
    root = PDFDictionary({"Type": PDFName("StructTreeRoot")})
    parent = doc.Reference(root)
    table = PDFDictionary({"Type": PDFName("StructElem"), "S": PDFName("Table"), "Pg": page, "P": parent})
    table_ref = doc.Reference(table)
    if title:
        table["T"] = PDFString(title)
    caption = PDFDictionary(
        {"Type": PDFName("StructElem"), "S": PDFName("Caption"), "Pg": page, "K": 0, "P": table_ref}
    )
    row = PDFDictionary({"Type": PDFName("StructElem"), "S": PDFName("TR"), "Pg": page, "K": 1, "P": table_ref})
    table["K"] = PDFArray([doc.Reference(caption), doc.Reference(row)])
    root["K"] = PDFArray([table_ref])
    doc.Catalog.StructTreeRoot = root
    pdf.addLiteral("/Caption <</MCID 0>> BDC")
    pdf.drawString(50, 735, "Table 7. Weekly wages")
    pdf.addLiteral("EMC")
    pdf.grid([50, 200, 350], [700, 670, 640])
    pdf.addLiteral("/TR <</MCID 1>> BDC")
    pdf.drawString(60, 680, "Department")
    pdf.drawString(210, 680, "USD")
    pdf.drawString(60, 650, "Sales")
    pdf.drawString(210, 650, "900")
    pdf.addLiteral("EMC")
    pdf.save()
    return stream.getvalue()


@pytest.mark.parametrize(
    ("title", "expected", "source"),
    [("Wages by department", "Wages by department", "tagged_title"), (None, "Table 7. Weekly wages", "tagged_caption")],
)
def test_tagged_table_label(title: str | None, expected: str, source: str) -> None:
    grids = parse(tagged_pdf(title)).rows["tables"]
    assert (grids[0]["label"], grids[0]["label_source"]) == (expected, source)
    assert lookup(grids, 1, "WAGES") == 1


def test_multiple_labels() -> None:
    stream = BytesIO()
    pdf = Canvas(stream, invariant=1)
    for y, label in [(740, "Table 1. Hourly wages"), (510, "Table 2. Weekly wages"), (290, "")]:
        pdf.drawString(50, y, label)
        pdf.grid([50, 200, 350], [y - 20, y - 50, y - 80])
        pdf.drawString(60, y - 40, "Department")
        pdf.drawString(210, y - 40, "USD")
        pdf.drawString(60, y - 70, "Sales")
        pdf.drawString(210, y - 70, "900")
    pdf.save()
    grids = parse(stream.getvalue()).rows["tables"]
    assert [g["label_source"] for g in grids] == ["printed_caption", "printed_caption", None]
    assert lookup(grids, 1, "weekly WAGES") == 2
    assert lookup(grids, 1, "table 1: hourly wages") == 1
    with pytest.raises(ValueError, match="Ambiguous"):
        lookup(grids, 1, "wages")
    for bad in ("wage", "sales", "department"):
        with pytest.raises(ValueError, match="No matching"):
            lookup(grids, 1, bad)
