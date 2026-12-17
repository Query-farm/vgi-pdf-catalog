"""Report layout must preserve the meaning and source position of each row."""

from dataclasses import replace
from typing import Any

import pytest
from vgi.arguments import AnyArrowValue

from pdf_catalog_worker.document import SAMPLE, Grid, snapshot
from pdf_catalog_worker.read_table import SelectorArgs, prepared, read_schema
from pdf_catalog_worker.report import report_rows, ungroup

GRID: Grid = [
    [None, "All stations", None, None],
    ["Station", None, None, None],
    [None, "Trips", None, "Trips"],
    [None, "scheduled", None, "completed"],
    ["North", "12,030", None, "11,730"],
    ["South", "1,025", None, "991"],
    ["", "", None, ""],
    ["Total", "13,055", None, "12,721"],
]


def test_reconstruct_and_keep_physical_rows() -> None:
    columns, rows = report_rows(GRID, False)
    assert columns == ["station", "trips_scheduled", "trips_completed"]
    assert rows == [(5, "detail", ["North", "12,030", "11,730"]), (6, "detail", ["South", "1,025", "991"])]
    assert report_rows(GRID, True)[1][-1] == (8, "grand_total", ["Total", "13,055", "12,721"])
    assert len(GRID[4]) == 4 and GRID[4][1] == "12,030"


@pytest.mark.parametrize(
    ("r", "c", "value"), [(3, 3, "scheduled"), (3, 2, "lost"), (5, 1, "1\n2"), (4, 1, "n/a"), (4, 0, None)]
)
def test_ambiguous_headers_and_partial_rows_fail(r: int, c: int, value: str | None) -> None:
    grid = [line.copy() for line in GRID]
    grid[r][c] = value
    with pytest.raises(ValueError, match="Inspect cells"):
        report_rows(grid, True)


@pytest.mark.parametrize(
    ("value", "result"),
    [
        ("12,300", "12300"),
        ("1,234.99", "1234.99"),
        ("1,23", "1,23"),
        ("003,456", "003,456"),
        ("XYZ, inc.", "XYZ, inc."),
        (None, None),
    ],
)
def test_us_grouping(value: str | None, result: str | None) -> None:
    assert ungroup(value) == result


def test_report_layout_via_both_signatures() -> None:
    key = snapshot(SAMPLE)
    args = SelectorArgs(
        selector="Q1",
        page=1,
        header_row=1,
        last_row=0,
        all_varchar=False,
        layout="report",
        validation="strict",
        expected_rows=3,
    ).resolve(key)
    assert read_schema(key, args).names[-3:] == ["product", "units", "unit_price"]
    assert prepared(key, replace(args, table_no=AnyArrowValue(1, 1, "table_no"))).column("units").to_pylist() == [
        12,
        8,
        5,
    ]
    changes: list[dict[str, Any]] = [
        {"header_row": 2},
        {"strategy": "text"},
        {"stitch": True},
        {"method": "vision"},
        {"expected_rows": 4},
        {"normalize_units": True},
    ]
    for update in changes:
        with pytest.raises(ValueError):
            read_schema(key, replace(args, **update))
