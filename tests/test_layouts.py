"""Cover the logic behind the five externally pinned irregular-table examples offline."""

from dataclasses import replace
from typing import Any

import pytest

from pdf_catalog_worker.citations import Box
from pdf_catalog_worker.document import SAMPLE, Grid, document, snapshot
from pdf_catalog_worker.layouts import clean, markers, section_table, sections, split_headings, suggest
from pdf_catalog_worker.pivot import pivot_table, recommend
from pdf_catalog_worker.read_table import SelectorArgs, prepared, read_schema
from pdf_catalog_worker.report import report_rows

BLOCKS: Grid = [
    ["Baseline", None, None],
    ["Site", "2024", "2025"],
    ["A", "1,000", "2"],
    ["B", "3", "4"],
    ["Expansion", None, None],
    ["Site", "2024", "2025"],
    ["A", "1,000", "2"],
    ["B", "5", "6"],
]


def test_sections_preserve_identical_records_and_source_rows() -> None:
    assert suggest(BLOCKS)["section_count"] == 2
    assert suggest(BLOCKS)["suggested_layout"] == "sections"
    rows = section_table(BLOCKS, 5, 3, False, frozenset(), False).to_pylist()
    assert [r["_row"] for r in rows] == [3, 4, 7, 8]
    assert [r["_section_no"] for r in rows] == [1, 1, 2, 2]
    assert rows[2]["_section"] == "Expansion"
    assert rows[2]["c_2024"] == 1000
    assert section_table(BLOCKS, 5, 3, True, frozenset(), False)["c_2024"][2].as_py() == "1,000"


@pytest.mark.parametrize(
    ("row", "value"), [(4, ["A", "2", "3"]), (5, ["Site", "2024", "2026"]), (1, ["Site", "2024", "2024"])]
)
def test_inconsistent_blocks_refused(row: int, value: list[str | None]) -> None:
    grid = [r.copy() for r in BLOCKS]
    grid[row] = value
    assert not sections(grid)
    with pytest.raises(ValueError, match="Sections require"):
        section_table(grid, 1, 1, False, frozenset(), False)


def test_only_split_repeated_children_with_geometric_evidence() -> None:
    grid: Grid = [
        ["Name", "Jan Feb", None, None, None],
        [None, "Count", "Rate", "Count", "Rate"],
        ["A", "1", "1", "2", "3"],
    ]
    boxes: list[list[Box | None]] = [
        [None, (0, 0, 80, 10), None, None, None],
        [None, (0, 10, 20, 20), (20, 10, 40, 20), (40, 10, 60, 20), (60, 10, 80, 20)],
    ]
    words: list[dict[str, Any]] = [
        {"text": "Jan", "x0": 13, "x1": 27, "top": 0, "bottom": 10},
        {"text": "Feb", "x0": 53, "x1": 67, "top": 0, "bottom": 10},
    ]
    assert split_headings(grid, boxes, words, 2, 1)[0] == ["Name", "Jan", None, "Feb", None]
    assert grid[0][1] == "Jan Feb"
    assert recommend(grid, boxes, words)["suggested_layout"] == "pivot"
    fallback = recommend(grid, boxes, [])
    assert (fallback["suggested_layout"], fallback["suggested_header_row"]) == ("grid", 0)
    assert "Duplicate pivot column" in fallback["layout_reason"]
    for ambiguous in [[], words[:1], [words[0], {**words[1], "x0": 39}], [words[0], {**words[1], "text": "Mar"}]]:
        assert split_headings(grid, boxes, ambiguous, 2, 1) == grid
    with pytest.raises(ValueError, match="Duplicate pivot column"):
        pivot_table(grid, 1, 1, 2, 1, totals=False, raw=False, check=False, strict=False)


def test_nested_row_and_column_groups_and_subtotals() -> None:
    grid: Grid = [
        ["Region", "City", "Product", "2025", None, None, None, "Grand total"],
        [None, None, None, "H1", None, "H2", None, None],
        [None, None, None, "Q1", "Q2", "Q3", "Q4", None],
        ["East", "A", "Pears", "1", "2", "3", "4", "10"],
        [None, None, "Apples", "5", "6", "7", "8", "26"],
        [None, None, "Subtotal", "6", "8", "10", "12", "36"],
        [None, "B", "Pears", "1", "1", "1", "1", "4"],
        ["East total", None, None, "7", "9", "11", "13", "40"],
        ["West", "A", "Pears", "2", "2", "2", "2", "8"],
        ["Grand total", None, None, "9", "11", "13", "15", "48"],
    ]
    hint = suggest(grid)
    assert (hint["suggested_layout"], hint["suggested_header_row"], hint["suggested_row_headers"]) == ("pivot", 3, 3)
    rows = pivot_table(grid, 1, 1, 3, 3, totals=True, raw=False, check=True, strict=True).to_pylist()
    assert (rows[3]["column_group"], rows[3]["column_group_2"], rows[3]["column_label"]) == ("2025", "H2", "Q4")
    assert (rows[5]["region"], rows[5]["city"], rows[5]["product"]) == ("East", "A", "Apples")
    assert rows[14]["_detail_count"] == 8
    assert (rows[24]["city"], rows[24]["_detail_count"], rows[24]["_sum_value"]) == (None, 12, "40")
    assert rows[-1]["_sum_value"] == "48" and rows[-1]["_detail_count"] == 16
    grid[8][1] = None
    with pytest.raises(ValueError, match="Missing pivot label"):
        pivot_table(grid, 1, 1, 3, 3, totals=False, raw=False, check=False, strict=False)


@pytest.mark.parametrize(
    ("token", "result"),
    [
        ("△1,210", "-1210"),
        ("▲ 8", "-8"),
        ("(17.50)", "-17.50"),
        ("\u22124", "-4"),
        ("007", "007"),
        ("△abc", "△abc"),
        ("1,23", "1,23"),
        ("8%", "8%"),
        ("△0", "-0"),
    ],
)
def test_accounting_is_explicit(token: str, result: str) -> None:
    assert clean(token, frozenset(), False) == token
    assert clean(token, frozenset(), True) == result


def test_custom_nulls_do_not_erase_source_positions() -> None:
    missing = markers("..| N/A |―")
    assert clean("..", missing, True) is None
    assert clean("n/a", missing, True) == "n/a"
    assert clean("0", missing, True) == "0"
    with pytest.raises(ValueError, match="nonempty"):
        markers("..||N/A")
    report: Grid = [["Site", "Count", "Orders"], ["A", "1", ".."], ["B", "3", "2"]]
    assert report_rows(report, False, missing)[1][0][2] == ["A", "1", None]
    key = snapshot(SAMPLE)
    args = SelectorArgs(
        selector="Q1", page=0, header_row=1, last_row=0, all_varchar=False, layout="pivot", missing_values="12"
    ).resolve(key)
    assert prepared(key, args)["value"][0].as_py() is None
    assert document(key).matrices[1, 1][1][1] == "12"
    with pytest.raises(ValueError, match="blank cell"):
        read_schema(key, replace(args, validation="strict"))
    with pytest.raises(ValueError, match="native read"):
        read_schema(key, replace(args, all_varchar=True))
