"""Check merged headings, physical evidence and arithmetic before SQL projection."""

from dataclasses import replace
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest

from pdf_catalog_worker.document import Grid, snapshot
from pdf_catalog_worker.pivot import pivot_table
from pdf_catalog_worker.read_table import SelectorArgs, prepared, read_schema
from pdf_catalog_worker.totals import compare, reconcile

GRID: Grid = [
    ["Region", "Product", "2024", None, None, "2025", None, "Grand total"],
    [None, None, "Q1", "Q2", "Total", "Q1", "Q2", None],
    ["North", None, None, None, None, None, None, None],
    ["", "Apples", "10", "12", "22", "14", "16", "52"],
    [None, "Pears", "5", "6", "11", "7", "8", "26"],
    ["", "Subtotal", "15", "18", "33", "21", "24", "78"],
    ["South", "Apples", "20", "22", "42", "24", "26", "92"],
    ["Grand total", "", "35", "40", "75", "45", "50", "170"],
]


def test_pivot_crossed_subtotals() -> None:
    result = pivot_table(GRID, 2, 1, 2, 2, totals=True, raw=False, check=True, strict=True).to_pylist()
    assert len(result) == 30
    assert sum(r["_total_status"] == "matched" for r in result) == 18
    cross = next(r for r in result if r["_row"] == 6 and r["_col"] == 5)
    assert (cross["region"], cross["column_group"], cross["_detail_count"], cross["_sum_value"]) == (
        "North",
        "2024",
        4,
        "33",
    )
    assert result[-1]["_detail_count"] == 12
    assert result[-1]["_sum_value"] == "170"
    details = pivot_table(GRID, 2, 1, 2, 2, totals=False, raw=True, check=True, strict=False)
    assert len(details) == 12
    assert details["value"].to_pylist()[:4] == ["10", "12", "14", "16"]


@pytest.mark.parametrize(
    ("r", "c", "new", "status"), [(7, 7, "169", "mismatch"), (4, 2, None, "incomplete"), (3, 4, "20", "mismatch")]
)
def test_pivot_bad_margin(r: int, c: int, new: str | None, status: str) -> None:
    grid = [row.copy() for row in GRID]
    grid[r][c] = new
    for strict, totals in [(True, True), (False, False)]:
        with pytest.raises(ValueError, match=status):
            pivot_table(grid, 1, 1, 2, 2, totals=totals, raw=False, check=True, strict=strict)
    review = pivot_table(grid, 1, 1, 2, 2, totals=True, raw=False, check=True, strict=False)
    assert status in review["_total_status"].to_pylist()
    if (r, c) == (7, 7):
        assert review["_sum_value"][-1].as_py() == "170"
        assert review["value"][-1].as_py() == 169


@pytest.mark.parametrize(
    ("r", "c", "new"), [(0, 2, None), (1, 3, "Q1"), (2, 0, None), (6, 0, None), (0, 0, "Value"), (3, 1, None)]
)
def test_missing_ambiguous_or_reserved_headings(r: int, c: int, new: str | None) -> None:
    grid = [row.copy() for row in GRID]
    grid[r][c] = new
    with pytest.raises(ValueError):
        pivot_table(grid, 1, 1, 2, 2, totals=False, raw=False, check=False, strict=False)


def test_pivot_pdf() -> None:
    key = snapshot(Path("examples/pivot.pdf"))
    args = SelectorArgs(
        selector="Quarterly shipments",
        page=0,
        header_row=2,
        row_headers=2,
        last_row=0,
        layout="pivot",
        all_varchar=False,
        validation="strict",
        sum_columns="value",
        expected_rows=16,
    ).resolve(key)
    assert "column_group" in read_schema(key, args).names
    assert sum(r["value"] for r in prepared(key, args).to_pylist()) == 208
    assert (
        "_cell_url" in read_schema(key, replace(args, include_totals=True, include_links=True, expected_rows=35)).names
    )
    changes: list[dict[str, Any]] = [
        {"header_row": 0},
        {"header_row": 3},
        {"row_headers": 1},
        {"sum_columns": "product"},
        {"stitch": True},
        {"normalize_units": True},
        {"strategy": "text"},
        {"method": "vision"},
        {"expected_rows": 15},
        {"include_totals": True},
        {"layout": "grid"},
    ]
    for change in changes:
        with pytest.raises(ValueError):
            read_schema(key, replace(args, **change))


def test_stitched_payroll_sums() -> None:
    key = snapshot(Path("examples/annual.pdf"))
    args = SelectorArgs(
        selector="Employee Compensation",
        page=0,
        header_row=1,
        last_row=0,
        stitch=True,
        all_varchar=False,
        validation="strict",
        sum_columns="wages",
        include_totals=True,
    ).resolve(key)
    read_schema(key, args)
    checks = [r for r in prepared(key, args).to_pylist() if r["_total_status"]]
    assert [(r["_page"], r["_detail_count"], r["_sum_wages"]) for r in checks] == [
        (1, 1, "1200"),
        (2, 1, "350"),
        (3, 3, "2000"),
    ]
    assert len(prepared(key, replace(args, include_totals=False))) == 3
    for name in ("wages,wages", "bad", "_row", "bonus_rate"):
        with pytest.raises(ValueError):
            read_schema(key, replace(args, sum_columns=name))


def test_unlabeled_final_sum_is_only_a_candidate() -> None:
    table = pa.table(
        {"_row_type": ["detail"] * 3, "_page": [1] * 3, "_row": [2, 3, 4], "a": [2, 3, 5], "b": [5, 6, 11]}
    )
    result = reconcile(table, "a, b", totals=True, strict=False)
    assert result["_row_type"].to_pylist() == ["detail"] * 3
    assert result["_total_status"].to_pylist() == [None, None, "possible_total"]
    assert result["_detail_count"].to_pylist() == [None, None, 2]
    for totals, strict in [(False, False), (True, True)]:
        with pytest.raises(ValueError, match="possible_total"):
            reconcile(table, "a,b", totals=totals, strict=strict)
    with pytest.raises(ValueError, match="No totals"):
        reconcile(table, "a", totals=True, strict=False)


def test_decimal_sums_and_missing_evidence() -> None:
    assert compare("$1,000.10", ["$1,000.20", "(0.10)"]) == ("matched", "1000.10")
    assert compare("0.3", ["0.1", "0.2"]) == ("matched", "0.3")
    assert compare("0", []) == ("incomplete", None)
    assert compare(None, ["0"]) == ("incomplete", "0")
    for value in [None, "", "10%", "£1.20", "\u2013", "n/a"]:
        assert compare("$1.20", [value]) == ("incomplete", None)


def test_blank_corner_and_trailing_total() -> None:
    grid: Grid = [
        [None, "2024", None, "2025", None, None],
        [None, "H1", "H2", "H1", "H2", "Total"],
        ["East", "4", "1", "2", "3", "10"],
    ]
    result = pivot_table(grid, 1, 1, 2, 1, totals=True, raw=False, check=True, strict=False).to_pylist()
    assert result[-1]["row_label"] == "East"
    assert result[-1]["_column_type"] == "grand_total"
    assert result[-1]["_sum_value"] == "10"
    with pytest.raises(ValueError, match="headings"):
        pivot_table(grid, 1, 1, 2, 1, totals=False, raw=False, check=True, strict=True)


def test_expanded_labels_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("pdf_catalog_worker.pivot.MAX_TEXT", 100)
    with pytest.raises(ValueError, match="text limit"):
        pivot_table(GRID, 1, 1, 2, 2, totals=False, raw=False, check=False, strict=False)


def test_repeated_group_totals_cover_only_their_own_year() -> None:
    grid: Grid = [
        ["Market", "2024", None, None, "2025", None, None],
        [None, "Q1", "Q2", "Total", "Q1", "Q2", "Total"],
        ["East", "4", "1", "5", "2", "3", "5"],
    ]
    result = pivot_table(grid, 1, 1, 2, 1, totals=True, raw=False, check=True, strict=True).to_pylist()
    assert [r["_detail_count"] for r in result if r["_column_type"] == "subtotal"] == [2, 2]
