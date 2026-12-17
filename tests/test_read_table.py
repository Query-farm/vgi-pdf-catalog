"""Test per-grid typing, row selection and a real borderless PDF."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pytest
from reportlab.pdfgen.canvas import Canvas
from vgi.arguments import AnyArrowValue

from pdf_catalog_worker.document import SAMPLE, document, snapshot
from pdf_catalog_worker.read_table import ReadArgs, convert, grid_schema, selected, text_grid


def test_grid_types_and_footers(tmp_path: Path) -> None:
    path = tmp_path / "borderless.pdf"
    pdf = Canvas(str(path), invariant=1)
    for i, row in enumerate(
        [
            ("Monthly report", "", ""),
            ("SKU", "Day", "Amount"),
            ("0041", "2026-04-01", "10.50"),
            ("0042", "2026-04-02", "11"),
            ("0043", "2026-04-03", "12.75"),
            ("", "", "Provisional"),
        ]
    ):
        for j, value in enumerate(row):
            pdf.drawString(50 + 150 * j, 720 - 20 * i, value)
    pdf.save()
    key = snapshot(path)
    assert not document(key).grids
    args = ReadArgs(
        page=1, table_no=AnyArrowValue(1, 1, "table_no"), strategy="text", header_row=2, last_row=5, all_varchar=False
    )
    grid = selected(key, args)
    assert grid[2] == ["0041", "2026-04-01", "10.50"]
    assert len(grid) == 5
    schema = grid_schema(grid, args)
    assert schema.names == ["_page", "_table", "_row", "sku", "day", "amount"]
    assert schema.types[3:] == [pa.string(), pa.date32(), pa.decimal128(18, 2)]
    assert convert(grid[2][1], schema.field("day").type, False) == date(2026, 4, 1)
    assert convert(grid[2][2], schema.field("amount").type, False) == Decimal("10.50")


def test_no_aligned_columns() -> None:
    assert text_grid([]) == []
    assert not text_grid(
        [{"x0": 50, "x1": 80, "top": i * 15, "bottom": i * 15 + 10, "text": "Hello"} for i in range(6)]
    )


def test_raw_grid_includes_header_and_blanks() -> None:
    args = ReadArgs(
        page=1, table_no=AnyArrowValue(1, 1, "table_no"), strategy="lines", header_row=0, last_row=0, all_varchar=True
    )
    grid = selected(snapshot(SAMPLE), args)
    schema = grid_schema(grid, args)
    assert schema.names[3:] == ["column_1", "column_2", "column_3"]
    assert grid[0] == ["Product", "Units", "Unit price"]
    assert convert("", pa.string(), True) == ""
    assert convert("", pa.string(), False) is None
    assert convert(None, pa.string(), True) is None


@pytest.mark.parametrize(("page", "number", "strategy"), [(1, 2, "lines"), (2, 2, "text"), (3, 1, "text")])
def test_invalid_grid(page: int, number: int, strategy: str) -> None:
    args = ReadArgs(
        page=page,
        table_no=AnyArrowValue(number, 1, "table_no"),
        strategy=strategy,
        header_row=1,
        last_row=0,
        all_varchar=False,
    )
    with pytest.raises(ValueError):
        selected(snapshot(SAMPLE), args)


def test_text_region_uses_word_centers_before_inference() -> None:
    key = snapshot(SAMPLE)
    args = ReadArgs(
        page=2,
        table_no=AnyArrowValue(1, 1, "table_no"),
        strategy="text",
        header_row=1,
        last_row=0,
        all_varchar=False,
        x0=60,
        top=176,
        x1=514,
        bottom=320,
    )
    assert selected(key, args) == document(key).matrices[2, 1]
    assert grid_schema(selected(key, args), args).names == ["_page", "_table", "_row", "product", "units", "unit_price"]


@pytest.mark.parametrize(
    ("strategy", "top", "bottom"), [("lines", 10, 20), ("text", 20, 10), ("text", float("nan"), 20)]
)
def test_invalid_region(strategy: str, top: float, bottom: float) -> None:
    args = ReadArgs(
        page=1,
        table_no=AnyArrowValue(1, 1, "table_no"),
        strategy=strategy,
        header_row=0,
        last_row=0,
        all_varchar=True,
        top=top,
        bottom=bottom,
    )
    with pytest.raises(ValueError, match=r"[Rr]egion"):
        selected(snapshot(SAMPLE), args)
