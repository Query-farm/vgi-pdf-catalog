"""Table selectors over a document with duplicate, missing and distinct labels."""

import pytest

from pdf_catalog_worker.datasets import Rows
from pdf_catalog_worker.document import SAMPLE, Document, document, snapshot
from pdf_catalog_worker.locators import locate, match_tables


@pytest.fixture
def report() -> Document:
    """Supply independent inventory rows, including two tables on the same page."""
    rows: Rows = [
        {"page": p, "table_no": t, "label": name, "locator": f"/document/page[{p}]/table[{t}]"}
        for p, t, name in [
            (1, 1, "Weekly wages"),
            (1, 2, "Daily Wages"),
            (2, 1, None),
            (3, 1, "Wages"),
            (3, 2, "L'équipe / Q3"),
        ]
    ]
    return Document(
        rows={"tables": rows},
        grids={(r["page"], r["table_no"]): ["usd", "weekly_total"] for r in rows},
        datasets={},
        matrices={},
    )


def test_exact_label_has_priority_but_discovery_lists_every_match(report: Document) -> None:
    assert locate(report, "WAGES") == (3, 1)
    assert locate(report, "weekly WAGES") == (1, 1)
    assert locate(report, "L\u2019ÉQUIPE Q3") == (3, 2)
    assert len(match_tables(report, "wages")) == 3
    assert len(match_tables(report, "wages", 1)) == 2
    with pytest.raises(ValueError, match=r"Ambiguous.*page\[1\]/table\[2\]"):
        locate(report, "wages", 1)
    with pytest.raises(ValueError, match="No matching"):
        locate(report, "wage")


def test_copyable_paths_and_unlabeled_grids(report: Document) -> None:
    for row in report.rows["tables"]:
        assert locate(report, row["locator"]) == (row["page"], row["table_no"])
    assert len(match_tables(report, "//table[1]")) == 3
    assert locate(report, "//page[2]/table[1]") == (2, 1)
    assert locate(report, "//table[@page=3][@table_no=2]") == (3, 2)
    assert locate(report, "/page[1]/table[@name='weekly wages']") == (1, 1)
    assert locate(report, '//table[contains(@label, "DAILY")]') == (1, 2)
    assert locate(report, '//table[column/@name="weekly_total"]', 2) == (2, 1)
    assert match_tables(report, '//table[@label="weekly"]') == []
    assert match_tables(report, "/document/page[1]/table[1]", page=2) == []
    assert match_tables(report, '//table[@label="unknown"]') == []
    assert match_tables(report, '//table[@label="L\'équipe / Q3"]')[0]["page"] == 3


@pytest.mark.parametrize(
    "path",
    [
        "/document/page[0]/table[1]",
        "//table[-1]",
        "//table[0]",
        "//table[1]/rows",
        "//table[@label]",
        "//table[foo()]",
        "//table[@page=3] trailing",
        "//table | //page",
        "//book",
        "/",
    ],
)
def test_unsupported_path_is_an_error(report: Document, path: str) -> None:
    with pytest.raises(ValueError, match="Invalid table path"):
        match_tables(report, path)


def test_document_grid_inventory() -> None:
    doc = document(snapshot(SAMPLE))
    assert locate(doc, '//table[@page=2][column/@name="units"][contains(@label,"Sales")]') == (2, 1)
    with pytest.raises(ValueError, match="Ambiguous"):
        locate(doc, "sales")
