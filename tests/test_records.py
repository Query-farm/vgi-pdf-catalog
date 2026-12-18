"""Regression tests for repeatable records, ambiguity, malformed values and independent evidence."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from reportlab.pdfgen.canvas import Canvas
from vgi.arguments import AnyArrowValue

from pdf_catalog_worker import providers
from pdf_catalog_worker.document import SAMPLE, Options, document, snapshot
from pdf_catalog_worker.providers import Provider
from pdf_catalog_worker.read_records import Plan, RecordArgs, native, plan, record_types, render
from pdf_catalog_worker.record_vision import vision_records
from pdf_catalog_worker.records import discovered, group
from scripts.make_record_examples import invoices

DIRECTORY = Path("examples/directory.pdf")
BILLS = Path("examples/invoices.pdf")


def text_pdf(tmp_path: Path, lines: list[str]) -> bytes:
    """Render user-authored field blocks into a local PDF."""
    filename = tmp_path / "example.pdf"
    pdf = Canvas(str(filename), invariant=1)
    for i, line in enumerate(lines):
        pdf.drawString(45, 750 - i * 25, line)
    pdf.save()
    return snapshot(filename)


def test_directory_keeps_identity_across_projection_and_pages() -> None:
    key = snapshot(DIRECTORY)
    base = Plan(kind="employee", strict=True, expected=3)
    people = native(key, base).to_pylist()
    assert [(r["employee_id"], r["_page"], r["_end_page"]) for r in people] == [
        ("00102", 1, 1),
        ("00103", 1, 2),
        ("00104", 2, 2),
    ]
    assert people[1]["department"] == "Finance"
    assert people[1]["annual_salary"] == Decimal("118000")
    selected = native(key, Plan(start="employee_id", end="annual_salary", page=1, strict=True)).to_pylist()
    assert [r["_record_id"] for r in selected] == [r["_record_id"] for r in people[:2]]
    fields = native(key, replace(base, output="fields")).to_pylist()
    assert len(fields) == 12
    assert fields[7]["page"] == 2 and fields[7]["value"] == "$118,000"
    assert fields[7]["viewer_url"].startswith(DIRECTORY.resolve().as_uri() + "#page=2")
    assert fields[7]["x0"] == 55 and fields[7]["line_no"] > 0
    assert fields[7]["_record_id"] == people[1]["_record_id"]
    assert len(document(key).rows["fields"]) > len(fields)
    assert "_row" not in selected[0]
    assert native(key, replace(base, output="issues")).num_rows == 0


def test_nested_labels_link_and_isolate_children(tmp_path: Path) -> None:
    key = text_pdf(
        tmp_path,
        [
            "Package ID: orphan",
            "Weight: 1",
            "Shipment ID: A",
            "To: West",
            "Package ID: P1",
            "Weight: 2",
            "Package ID: P2",
            "Weight: 3",
            "Shipment ID: B",
            "To: East",
            "Package ID: P1",
            "Weight: 4",
        ],
    )
    parents = native(key, Plan(start="shipment_id", end="to", strict=True)).to_pylist()
    spec = plan(
        key,
        RecordArgs(
            starts_with="Package ID",
            parent_starts_with="Shipment ID",
            ends_with="Weight",
            columns=AnyArrowValue({"Package ID": "VARCHAR", "Weight": "INTEGER"}, "columns", "columns"),
        ),
    )
    rows = native(key, spec).to_pylist()
    assert [r["weight"] for r in rows] == [1, 2, 3, 4]
    assert [r["_parent_id"] for r in rows] == [
        None,
        parents[0]["_record_id"],
        parents[0]["_record_id"],
        parents[1]["_record_id"],
    ]
    assert rows[0]["_validation"] == "review"
    with pytest.raises(ValueError, match="missing_parent"):
        native(key, replace(spec, strict=True))


def test_unknown_domain_explicit_and_discovered(tmp_path: Path) -> None:
    key = text_pdf(tmp_path, ["Ticket ID: 005", "Status: Open", "Ticket ID: 006", "Status: Closed"])
    assert "ticket" in discovered(key)
    assert native(key, Plan(kind="ticket"))["ticket_id"].to_pylist() == ["005", "006"]
    assert not discovered(snapshot(SAMPLE))


def test_same_line_adjacent_pairs_and_ambiguous_line(tmp_path: Path) -> None:
    path = tmp_path / "adjacent.pdf"
    pdf = Canvas(str(path), invariant=1)
    pdf.drawString(40, 755, "Employee ID: A")
    pdf.drawString(320, 755, "Name: Taylor")
    pdf.drawString(40, 720, "Employee ID: B Name: Sam")
    pdf.save()
    key = snapshot(path)
    result = native(key, Plan(kind="employee")).to_pylist()
    assert result[0]["employee_id"] == "A" and result[0]["name"] == "Taylor"
    assert result[1]["_validation"] == "review" and result[1]["name"] is None
    with pytest.raises(ValueError, match="possible_merged_fields"):
        native(key, Plan(kind="employee", strict=True))


def test_form_fields(tmp_path: Path) -> None:
    path = tmp_path / "form.pdf"
    pdf = Canvas(str(path), invariant=1)
    for i, (name, value) in enumerate(
        [("first.Employee ID", "A01"), ("first.Name", "Jo"), ("second.Employee ID", "A02"), ("second.Name", "Lee")]
    ):
        pdf.acroForm.textfield(name=name, value=value, x=45, y=700 - i * 55, width=150, height=25)
    pdf.showPage()
    pdf.save()
    key = snapshot(path)
    rows = native(key, Plan(kind="employee", strict=True)).to_pylist()
    assert [(r["employee_id"], r["name"], r["_method"]) for r in rows] == [
        ("A01", "Jo", "acroform"),
        ("A02", "Lee", "acroform"),
    ]
    assert "&viewrect=" in rows[0]["_record_url"]


def test_missing_conflicting_and_required_values(tmp_path: Path) -> None:
    key = text_pdf(
        tmp_path,
        [
            "Employee ID: 001",
            "Name: Ada",
            "Name: Anne",
            "Employee ID: 002",
            "Department: Finance",
            "Employee ID: 002",
            "Name: Leo",
            "Department: Shipping",
        ],
    )
    spec = Plan(kind="employee")
    rows = native(key, spec).to_pylist()
    assert rows[0]["name"] is None and rows[0]["department"] is None and rows[1]["name"] is None
    assert len({r["_record_id"] for r in rows}) == 3
    assert set(native(key, replace(spec, output="issues"))["issue"].to_pylist()) == {
        "duplicate_field",
        "duplicate_identifier",
        "missing_field",
    }
    observations = native(key, replace(spec, output="fields")).to_pylist()
    assert len(observations) == 8
    assert [f["value"] for f in observations[1:3]] == ["Ada", "Anne"]
    assert all(f["_validation"] == "review" and f["_confidence"] == "low" for f in observations)
    with pytest.raises(ValueError, match="duplicate_field"):
        native(key, replace(spec, strict=True))
    with pytest.raises(ValueError, match="Required field"):
        native(key, replace(spec, required=("name",)))
    with pytest.raises(ValueError, match="missing_end"):
        native(key, Plan(start="employee_id", end="department", strict=True))


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"kind": "invoice", "starts_with": "Name"},
        {"starts_with": "Name", "ends_with": "Name"},
        {"kind": "employee", "reconcile": True},
        {"kind": "invoice", "parent_starts_with": "X"},
        {"starts_with": "Name", "page": 3},
        {"starts_with": "Name", "method": "vision"},
        {"starts_with": "Name", "columns": AnyArrowValue({"Full Name": "DATE", "full_name": "DATE"}, 1, "columns")},
        {"starts_with": "Name", "columns": AnyArrowValue({"x": "SQL()"}, 1, "columns")},
        {"starts_with": "Name", "columns": AnyArrowValue('{"a":"DATE","a":"VARCHAR"}', 1, "columns")},
    ],
)
def test_invalid_options(options: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        plan(snapshot(SAMPLE), RecordArgs(**options))


def test_decimal_casting_fails_without_rounding(tmp_path: Path) -> None:
    key = text_pdf(tmp_path, ["Product ID: A", "Price: 1.234", "Product ID: B", "Price: 100.00"])
    spec = Plan(kind="product", columns=(("price", "DECIMAL(4,2)"),))
    assert native(key, spec)["price"].to_pylist() == [None, None]
    with pytest.raises(ValueError, match="invalid_type"):
        native(key, replace(spec, strict=True))


def test_cross_currency_rejected(tmp_path: Path) -> None:
    key = text_pdf(tmp_path, ["Product ID: A", "Price: $5.00", "Product ID: B", "Price: £3.00"])
    with pytest.raises(ValueError, match="invalid_type_or_units"):
        native(key, Plan(kind="product", strict=True))


def test_invoice_total_and_link_coordinates(tmp_path: Path) -> None:
    key = snapshot(BILLS)
    headers = native(key, Plan(kind="invoice", strict=True, reconcile=True)).to_pylist()
    assert [r["_computed_total"] for r in headers] == ["23.50", "9.00", "36.00"]
    lines = native(key, Plan(kind="line_item", strict=True)).to_pylist()
    assert len(lines) == 5 and lines[-1]["_page"] == 3 and lines[-1]["_parent_id"] == headers[-1]["_record_id"]
    assert lines[-1]["_record_url"] == document(key).citations.cell(3, 1, 2, 1)
    incorrect = tmp_path / "bad.pdf"
    invoices(incorrect, bad_total=True)
    bad = snapshot(incorrect)
    assert native(bad, Plan(kind="invoice"))["_total_status"].to_pylist() == ["matched", "matched", "mismatch"]
    issue = native(bad, Plan(kind="invoice", output="issues")).to_pylist()[0]
    assert (issue["field_name"], issue["page"]) == ("invoice_total", 3)
    assert "#page=3" in issue["viewer_url"]
    with pytest.raises(ValueError, match="reconciliation failed"):
        native(bad, Plan(kind="invoice", reconcile=True))
    with pytest.raises(ValueError, match="total_mismatch"):
        native(bad, Plan(kind="invoice", strict=True))


def test_low_ocr_is_a_record_error(tmp_path: Path) -> None:
    key = text_pdf(tmp_path, ["Employee ID: A", "Name: Jo"])
    doc = document(key)
    doc.rows["lines"][0]["ocr_confidence"] = 12
    try:
        with pytest.raises(ValueError, match="low_ocr"):
            render(key, Plan(strict=True), group(doc))
    finally:
        doc.rows["lines"][0]["ocr_confidence"] = None


def test_vision_conflicts_fail_before_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PDF_CATALOG_VISION_CACHE", str(tmp_path))
    monkeypatch.setattr(
        providers, "provider", lambda kind: Provider(kind, "test", "https://example.org", token="fixture")
    )
    key = snapshot(DIRECTORY, Options(vision="openai"))
    spec = Plan(start="employee_id", page=1, columns=(("employee_id", "VARCHAR"), ("name", "VARCHAR")), vision=True)

    def respond(*args: Any) -> dict[str, Any]:
        return {
            "records": [
                {k: {"box": [1, 1, 300, 200], "value": v} for k, v in [("employee_id", i), ("name", n)]}
                for i, n in [("00102", "Alice Johnson"), ("00103", "Wrong name")]
            ]
        }

    monkeypatch.setattr(providers, "_invoke", respond)
    records = vision_records(key, spec)
    assert render(key, spec, records)["_validation"].to_pylist() == ["matched", "conflict"]
    with pytest.raises(ValueError, match="conflict"):
        render(key, replace(spec, strict=True), records)


def test_empty_anchor_does_not_merge_blocks(tmp_path: Path) -> None:
    key = text_pdf(tmp_path, ["Employee ID: A", "Name: Jo", "Employee ID:", "Department: Research"])
    rows = native(key, Plan(kind="employee")).to_pylist()
    assert len(rows) == 2 and rows[0]["department"] is None
    assert rows[1]["employee_id"] is None and rows[1]["department"] == "Research"
    assert "missing_identifier" in native(key, Plan(kind="employee", output="issues"))["issue"].to_pylist()


def test_invoice_hash_labels(tmp_path: Path) -> None:
    key = text_pdf(tmp_path, ["Invoice # 0031", "Total: $2", "Invoice #: 0032", "Total: $4"])
    spec = plan(key, RecordArgs(starts_with="Invoice #", validation="strict"))
    assert native(key, spec)["invoice_number"].to_pylist() == ["0031", "0032"]
    assert native(key, Plan(kind="invoice"))["_record_id"].equals(native(key, spec)["_record_id"])


def test_parallel_columns_require_review(tmp_path: Path) -> None:
    path = tmp_path / "parallel.pdf"
    pdf = Canvas(str(path), invariant=1)
    for x, person in [(40, "A"), (320, "B")]:
        pdf.drawString(x, 755, "Employee ID: " + person)
        pdf.drawString(x, 725, "Name: " + person)
    pdf.save()
    key = snapshot(path)
    with pytest.raises(ValueError, match="ambiguous_columns"):
        native(key, Plan(kind="employee", strict=True))


def test_empty_vision_reply_cannot_hide_local_records(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PDF_CATALOG_VISION_CACHE", str(tmp_path))
    monkeypatch.setattr(
        providers, "provider", lambda kind: Provider(kind, "test", "https://example.org", token="fixture")
    )
    monkeypatch.setattr(providers, "_invoke", lambda *args: {"records": []})
    key = snapshot(DIRECTORY, Options(vision="openai"))
    spec = Plan(start="employee_id", page=1, columns=(("employee_id", "VARCHAR"),), vision=True)
    with pytest.raises(ValueError, match="omitted every"):
        vision_records(key, spec)


def test_type_discovery_empty_and_wrong_name() -> None:
    blank = snapshot(SAMPLE)
    assert record_types(blank).num_rows == 0
    with pytest.raises(ValueError, match=r"No record types detected.*fields.*starts_with"):
        native(blank, Plan(kind="employee"))
    with pytest.raises(ValueError, match=r"Unknown record kind 'invoices'.*'invoice', 'line_item'.*record_types"):
        native(snapshot(BILLS), Plan(kind="invoices"))


def test_record_types_separate_page_ranges_and_mixed_labels(tmp_path: Path) -> None:
    path = tmp_path / "variants.pdf"
    pdf = Canvas(str(path), invariant=1)
    for label in ["Employee ID: 001", "Department: Finance", "Invoice number: 123", "Employee number: 002"]:
        pdf.drawString(45, 710, label)
        pdf.showPage()
    pdf.save()
    rows = record_types(snapshot(path)).to_pylist()
    assert rows[0] == {
        "kind": "employee",
        "records": 2,
        "pages": "1\u20132, 4",
        "starts_with": None,
        "parent_kind": None,
    }
    assert rows[1] == {
        "kind": "invoice",
        "records": 1,
        "pages": "3",
        "starts_with": "Invoice number",
        "parent_kind": None,
    }


@pytest.mark.parametrize(
    "changed", ["Shipment number", "Shipment No.", "Shipment #", "Tracking number", "Shipment reference"]
)
def test_parent_drift_clears_link_and_rejects_strict(tmp_path: Path, changed: str) -> None:
    key = text_pdf(
        tmp_path,
        [
            "Shipment ID: S1",
            "Package ID: A",
            "Weight kg: 1",
            f"{changed}: S2",
            "Package ID: B",
            "Weight kg: 2",
            "Shipment ID: S3",
            "Package ID: C",
            "Weight kg: 3",
        ],
    )
    spec = Plan(start="package_id", parent_start="shipment_id", end="weight_kg", expected=3)
    rows = native(key, spec).to_pylist()
    assert rows[1]["_parent_id"] is None and rows[1]["_validation"] == "review"
    assert rows[0]["_parent_id"] and rows[2]["_parent_id"] and rows[0]["_parent_id"] != rows[2]["_parent_id"]
    with pytest.raises(ValueError, match="parent_label_changed"):
        native(key, replace(spec, strict=True))


def test_custom_boundary_drift_and_ambiguous_parent(tmp_path: Path) -> None:
    key = text_pdf(tmp_path, ["Batch ID: A", "Package ID: 1", "Batch number: B", "Package ID: 2"])
    with pytest.raises(ValueError, match="parent_label_changed"):
        native(key, Plan(start="package_id", parent_start="batch_id", strict=True))
    with pytest.raises(ValueError, match="start_label_changed"):
        native(key, Plan(start="batch_id", columns=(("package_id", "VARCHAR"),), strict=True))
    key = text_pdf(tmp_path, ["Shipment ID: A", "Package ID: 1", "Shipment ID: A", "Package ID: 2"])
    spec = Plan(start="package_id", parent_start="shipment_id")
    assert native(key, spec)["_parent_id"].null_count == 2
    with pytest.raises(ValueError, match="duplicate_parent"):
        native(key, replace(spec, strict=True))


def test_stacked_headings_and_adjacent_text(tmp_path: Path) -> None:
    filename = tmp_path / "stacked.pdf"
    pdf = Canvas(str(filename), invariant=1)
    pdf.drawString(40, 750, "Invoice INV/2025/034")
    pdf.drawString(40, 710, "Invoice Date:")
    pdf.drawString(230, 710, "Due Date:")
    pdf.drawString(40, 694, "2025-01-03")
    pdf.drawString(230, 694, "2025-02-01")
    pdf.drawString(40, 650, "Telephone: (123) 456-")
    pdf.drawString(295, 650, "Neighboring column")
    pdf.drawString(40, 634, "7890")
    pdf.drawString(295, 634, "More text")
    pdf.save()
    key = snapshot(filename)
    spec = Plan(kind="invoice", strict=True)
    row = native(key, spec).to_pylist()[0]
    assert row["invoice_number"] == "INV/2025/034"
    assert row["invoice_date"] == "2025-01-03" and row["due_date"] == "2025-02-01"
    assert row["telephone"] == "(123) 456-7890"
    field = native(key, replace(spec, output="fields")).to_pylist()[-1]
    assert field["x1"] < 295 and field["bottom"] - field["top"] > 20


@pytest.mark.parametrize("value", ["(123) 456-7890 or (123) 456-0987", "(123) 456-", "(123) 456-7890 extra text"])
def test_ambiguous_number_remains_reviewable(tmp_path: Path, value: str) -> None:
    key = text_pdf(tmp_path, ["Employee ID: 1", "Telephone: " + value])
    assert native(key, Plan(kind="employee"))["telephone"].to_pylist() == [value]
    with pytest.raises(ValueError, match="ambiguous_value"):
        native(key, Plan(kind="employee", strict=True))


def test_repeated_heading_needs_explicit_continuation(tmp_path: Path) -> None:
    path = tmp_path / "continued.pdf"
    pdf = Canvas(str(path), invariant=1)
    for ident, info in [
        ("001", "Name: A"),
        ("001 (continued)", "Annual salary: $200"),
        ("002", "Name: B"),
        ("002", "Annual salary: $300"),
    ]:
        pdf.drawString(45, 750, "Employee ID: " + ident)
        pdf.drawString(45, 710, info)
        pdf.showPage()
    pdf.save()
    key = snapshot(path)
    rows = native(key, Plan(kind="employee")).to_pylist()
    assert len(rows) == 3
    assert rows[0]["_end_page"] == 2 and rows[0]["annual_salary"] == 200 and rows[0]["_validation"] == "native"
    assert all(row["_validation"] == "review" for row in rows[1:])


def test_staggered_parent_columns_do_not_establish_parent(tmp_path: Path) -> None:
    filename = tmp_path / "staggered.pdf"
    pdf = Canvas(str(filename), invariant=1)
    pdf.drawString(45, 750, "Shipment ID: A")
    pdf.drawString(300, 744, "Shipment ID: B")
    pdf.drawString(45, 710, "Package ID: P1")
    pdf.save()
    key = snapshot(filename)
    spec = Plan(start="package_id", parent_start="shipment_id")
    assert native(key, spec)["_parent_id"].null_count == 1
    with pytest.raises(ValueError, match="ambiguous_columns"):
        native(key, replace(spec, strict=True))
