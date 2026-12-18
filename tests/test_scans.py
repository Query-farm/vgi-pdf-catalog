"""OCR, page isolation, optional agent invocation and evidence checks."""

from io import BytesIO
from pathlib import Path
from shutil import which
from typing import Any

import pytest
from reportlab.pdfgen.canvas import Canvas

from pdf_catalog_worker.document import SAMPLE, Options, document, parse, snapshot
from pdf_catalog_worker.extraction import _evidence, extract
from pdf_catalog_worker.ocr import Recognition
from pdf_catalog_worker.worker import PdfCatalog

SCAN = Path(__file__).parents[1] / "examples" / "scanned-invoice.pdf"


def test_default_no_external_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected(*args: Any) -> None:
        pytest.fail("Unexpected OCR or local agent request")

    monkeypatch.setattr("pdf_catalog_worker.document.scan", unexpected)
    monkeypatch.setattr("pdf_catalog_worker.extraction._request", unexpected)
    key = snapshot(SCAN)
    assert document(key).rows["pages"][0]["text_source"] == "none"
    assert extract(key, "Supplier", 1)[0]["status"] == "no_text"
    assert extract(snapshot(SAMPLE), "Supplier", 1)[0]["status"] == "missing"
    assert extract(snapshot(SAMPLE, Options(agent="ollama")), "Report type", 1)[0]["status"] == "exact"
    assert snapshot(SCAN, Options(ocr="auto")) != key
    for invalid in ["field,FIELD", "", "a,,b"]:
        with pytest.raises(ValueError, match="distinct"):
            extract(key, invalid, 1)
    with pytest.raises(ValueError, match="outside"):
        extract(key, "Supplier", 2)


def test_auto_preserves_embedded_text_and_force_replaces_it(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = BytesIO()
    pdf = Canvas(stream, invariant=1)
    pdf.drawString(55, 650, "Keep this text.")
    pdf.showPage()
    pdf.showPage()
    pdf.save()
    calls = []

    def fake(sheet: Any, language: str) -> Recognition:
        calls.append((sheet.page_number, language))
        return Recognition([], [], [])

    monkeypatch.setattr("pdf_catalog_worker.document.scan", fake)
    auto = parse(stream.getvalue(), Options(ocr="auto", ocr_language="eng+fra"))
    assert calls == [(2, "eng+fra")]
    assert auto.rows["pages"][0]["text"] == "Keep this text."
    assert auto.rows["pages"][1]["text_source"] == "ocr"
    assert auto.rows["extraction_issues"][0]["issue"] == "no_text"
    forced = parse(stream.getvalue(), Options(ocr="force"))
    assert calls[-2:] == [(1, "eng"), (2, "eng")]
    assert forced.rows["pages"][0]["has_embedded_text"] and not forced.rows["lines"]


@pytest.mark.parametrize("options", [{"ocr": "auto"}, {"agent": "ollama"}, {"pdf_path": str(SCAN)}])
def test_hosted_catalog_stays_offline(options: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="local stdio"):
        PdfCatalog().catalog_attach(
            name="pdf_catalog", options=options, data_version_spec=None, implementation_version=None
        )


def test_bad_config_and_missing_ocr(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="OCR_LANGUAGE"):
        Options(ocr_language="--help")
    with pytest.raises(ValueError, match="OCR must"):
        Options(ocr="enabled")
    with pytest.raises(ValueError, match="AGENT"):
        Options(agent="https://example.com")
    monkeypatch.setenv("PATH", "")
    with pytest.raises(ValueError, match="tesseract executable"):
        parse(SCAN.read_bytes(), Options(ocr="auto"))


@pytest.mark.skipif(not which("tesseract"), reason="Install Tesseract with English language data for real OCR")
def test_real_scanned_invoice() -> None:
    doc = parse(SCAN.read_bytes(), Options(ocr="auto"), file_url=SCAN.as_uri())
    page_link = SCAN.as_uri() + "#page=1"
    assert doc.citations.cell(1, 1, 2, 1) == page_link
    row_url, table_url = doc.citations.row_links(1, 1, 2)
    assert row_url == page_link
    assert table_url and table_url.startswith(page_link + "&viewrect=")
    assert all("search=" not in item["viewer_url"] for item in doc.citations.batch(doc.rows["fields"]))
    page = doc.rows["pages"][0]
    assert page["text_source"] == "ocr" and page["has_text"] and not page["has_embedded_text"]
    assert 0 < page["ocr_confidence"] <= 100
    assert doc.rows["document"][0]["pages_without_text"] == 1
    assert doc.rows["tables"][0]["grid_source"] == "ocr"
    assert doc.matrices[1, 1][0] == ["Product", "Units", "Price"]
    assert [line["units"] for line in doc.rows["data"]] == [12, 8, 6]
    assert ("Amount due", "$105.50") in {(f["name"], f["value"]) for f in doc.rows["fields"]}
    assert all(0 <= w["x0"] < w["x1"] <= 612 and 0 <= w["top"] < w["bottom"] <= 792 for w in doc.rows["words"])


def test_agent_only_gets_selected_page_and_unmatched_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    key = snapshot(SAMPLE, Options(agent="ollama"))
    monkeypatch.setattr("pdf_catalog_worker.extraction._installed", lambda: "local")

    def propose(model: str, names: list[str], lines: list[dict[str, Any]]) -> dict[str, Any]:
        assert model == "local"
        assert names == ["Policy", "Author", "Quantity", "Office"]
        assert {line["page"] for line in lines} == {2}
        return {
            "Policy": {"line": 7, "value": "Returns are excluded"},
            "Author": {"line": 1, "value": "Fabricated"},
            "Quantity": {"line": 999, "value": "17"},
            "Office": {"line": 0, "value": ""},
        }

    monkeypatch.setattr("pdf_catalog_worker.extraction._propose", propose)
    fields = extract(key, "Report type,Policy,Author,Quantity,Office", 2)
    assert [f["status"] for f in fields] == ["exact", "quoted", "unverified", "unverified", "missing"]
    assert fields[1]["line_no"] == 7 and fields[1]["evidence"].startswith(fields[1]["value"])
    assert all(not item.get("value") for item in fields[2:])


@pytest.mark.parametrize("value", ["05.50", "105", "50", "1", "$105.51", ""])
def test_partial_or_invented_amounts_are_rejected(value: str) -> None:
    assert _evidence({"line": 1, "value": value}, {1: {"text": "Amount due: $105.50"}}) == {"status": "unverified"}
