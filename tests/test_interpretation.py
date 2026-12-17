"""Exercise the evidence and failure paths behind the public SQL examples."""

from decimal import Decimal
from io import BytesIO
from pathlib import Path

import pytest
from reportlab.pdfbase.pdfdoc import PDFArray, PDFDictionary, PDFName
from reportlab.pdfgen.canvas import Canvas

from pdf_catalog_worker.analysis import number, profile, role
from pdf_catalog_worker.document import SAMPLE, document, parse, snapshot
from pdf_catalog_worker.locators import locate
from pdf_catalog_worker.ranking import rank
from pdf_catalog_worker.read_table import interpreted
from pdf_catalog_worker.structure import select_elements

ANNUAL = Path(__file__).parents[1] / "examples" / "annual.pdf"


def test_document_tree_and_evidence() -> None:
    doc = document(snapshot(ANNUAL))
    sections = doc.rows["sections"]
    assert (sections[0]["title"], sections[0]["end_page"], sections[0]["source"]) == ("Employment", 3, "bookmark")
    assert sections[1]["parent_id"] == sections[0]["section_id"]
    assert len(select_elements(doc.rows, '//section[@name="Employment"]')) == 1
    assert len(select_elements(doc.rows, '//section[@name="Employment"]//table')) == 3
    assert select_elements(doc.rows, "//figure")[0]["page"] == 5
    assert locate(doc, '//section[@name="Employment"]//table[2]') == (2, 1)
    with pytest.raises(ValueError, match="Invalid element"):
        select_elements(doc.rows, "//paragraph[false()]")
    note, source = doc.rows["footnotes"]
    assert (note["marker"], note["row_no"], note["col_no"], note["source"]) == ("*", 1, 2, "cell_marker")
    assert source["note_type"] == "source"
    values = {r["name"]: r for r in doc.rows["fields"]}
    assert values["Author"]["source"] == "acroform"
    assert values["Report ID"]["value"] == "00017"
    assert values["Report ID"]["inferred_type"] == "identifier"
    assert values["Filed"]["inferred_type"] == "date"


def test_tagged_heading_overrides_body_size() -> None:
    stream = BytesIO()
    pdf = Canvas(stream, invariant=1)
    doc = pdf._doc  # type: ignore[attr-defined]
    root = PDFDictionary({"Type": PDFName("StructTreeRoot")})
    parent = doc.Reference(root)
    node = PDFDictionary(
        {"Type": PDFName("StructElem"), "S": PDFName("H2"), "Pg": doc.thisPageRef(), "K": 0, "P": parent}
    )
    root["K"] = PDFArray([doc.Reference(node)])
    doc.Catalog.StructTreeRoot = root
    pdf.addLiteral("/H2 <</MCID 0>> BDC")
    pdf.drawString(50, 720, "Staffing levels")
    pdf.addLiteral("EMC")
    pdf.drawString(50, 700, "Full-time and seasonal staff.")
    pdf.save()
    section = parse(stream.getvalue()).rows["sections"][0]
    assert (section["source"], section["level"]) == ("tag", 2)


def test_numbering_paragraphs_spacing_and_marker() -> None:
    stream = BytesIO()
    pdf = Canvas(stream, invariant=1)
    pdf.drawString(50, 740, "1 Employment")
    pdf.drawString(50, 710, "1.1 Payroll")
    pdf.drawString(50, 680, "The report includes")
    pdf.drawString(50, 666, "seasonal employees.")
    pdf.drawString(50, 625, "Total")
    pdf.drawString(240, 625, "$123.40")
    pdf.grid([50, 200, 350], [580, 550, 520])
    for x, y, value in [(60, 560, "Name"), (210, 560, "Wages¹"), (60, 530, "Sales"), (210, 530, "40")]:
        pdf.drawString(x, y, value)
    pdf.drawString(50, 490, "1. Includes overtime.")
    pdf.save()
    rows = parse(stream.getvalue()).rows
    assert rows["sections"][1]["parent_id"] == 1
    assert (
        select_elements(rows, '//section[@name="1 Employment"]//paragraph')[0]["text"]
        == "The report includes seasonal employees."
    )
    assert rows["fields"][0]["inferred_type"] == "amount"
    assert rows["footnotes"][0]["col_no"] == 2


def test_exact_normalization_and_continuation() -> None:
    key = snapshot(ANNUAL)
    doc = document(key)
    assert locate(doc, "Employee Compensation (continued)", stitch=True) == (1, 1)
    parsed = interpreted(key, 2, 1, True, False, True, False).to_pylist()
    assert [row["_row"] for row in parsed] == [2, 2, 1]
    assert sum(row["wages"] for row in parsed) == 2000000
    assert parsed[0]["bonus_rate"] == Decimal("0.10")
    assert doc.matrices[1, 1][1][1] == "$1,200"
    assert interpreted(key, 1, 1, True, True, False, True).num_rows == 6
    with pytest.raises(ValueError, match="Headerless"):
        interpreted(key, 3, 1, False, False, True, False)
    assert role(["* Excludes refunds", None], ["Product", "Count"]) == "footnote"
    assert number("($2,451.32)", 1000) == "-2451320.00"
    assert number("1,2") is None
    assert number("0003") is None
    assert profile("Share", ["20%", "0.2"], "")[0] == "mixed"
    assert profile("Wages", ["$45", "€25"], "")[0] == "mixed"
    assert profile("Earnings per share", ["1.2"], "Amounts in millions of US dollars") == ("currency", "USD", 1)


def test_conflicting_units_are_visible(tmp_path: Path) -> None:
    file = tmp_path / "conflict.pdf"
    pdf = Canvas(str(file), invariant=1)
    for scale in ["thousands", "millions"]:
        pdf.setFont("Helvetica-Bold", 16)
        pdf.drawString(50, 740, "Payroll")
        pdf.setFont("Helvetica", 11)
        pdf.drawString(50, 720, f"Amounts in {scale} of US dollars")
        pdf.grid([50, 200, 350], [700, 670, 640])
        for x, y, value in [(60, 680, "Name"), (210, 680, "Wages"), (60, 650, "Sales"), (210, 650, "40")]:
            pdf.drawString(x, y, value)
        pdf.showPage()
    pdf.save()
    key = snapshot(file)
    rows = document(key).rows
    assert rows["columns"][1]["scale"] is None
    assert "conflicting_units" in {i["issue"] for i in rows["extraction_issues"]}
    with pytest.raises(ValueError, match="Incompatible units"):
        interpreted(key, 1, 1, True, False, True, False)


def test_search_grid_provenance_and_separate_quarters() -> None:
    key = snapshot(SAMPLE)
    matches = rank(key, "apples", "ranked", 2, 1)
    assert len(matches) == 1 and matches[0]["section"] == "Orchard sales / Q2"
    assert matches[0]["score"] > 0 and "Pears" in matches[0]["excerpt"]
    assert interpreted(key, 1, 1, True, False, True, False).num_rows == 3
    with pytest.raises(ValueError, match="Ambiguous"):
        locate(document(key), "sales", stitch=True)
