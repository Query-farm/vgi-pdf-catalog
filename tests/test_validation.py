"""Regression cases for SQL planning, validation and false evidence."""

import json
from dataclasses import replace
from typing import Any

import pytest
from vgi.arguments import AnyArrowValue

from pdf_catalog_worker import vision
from pdf_catalog_worker.document import SAMPLE, Grid, Options, document, snapshot
from pdf_catalog_worker.providers import Provider
from pdf_catalog_worker.read_table import ReadArgs, read_schema, vision_result
from pdf_catalog_worker.structured import DataArgs, typed_rows
from pdf_catalog_worker.validation import check_fields, check_rows, unambiguous


def args(method: str = "native") -> ReadArgs:
    return ReadArgs(
        page=1,
        table_no=AnyArrowValue(1, 1, "table_no"),
        strategy="lines",
        header_row=1,
        last_row=0,
        all_varchar=False,
        method=method,
    )


def test_swapped_quantities_never_match(monkeypatch: pytest.MonkeyPatch) -> None:
    key = snapshot(SAMPLE, Options(vision="openai"))
    body = document(key).matrices[1, 1][1:]
    names = ["product", "unit_price", "units"]
    request = DataArgs(
        request="sales",
        page=1,
        method="vision",
        columns=AnyArrowValue(
            dict(zip(names, ["VARCHAR", "DECIMAL(18,2)", "DECIMAL(18,2)"], strict=True)), 1, "columns"
        ),
    )

    def answer(*args: Any) -> tuple[Provider, dict[str, Any]]:
        return Provider("openai", "test", "fixture"), {
            "box": [1, 2, 3, 4],
            "rows": [dict(zip(names, row, strict=True)) for row in body],
        }

    monkeypatch.setattr(vision, "ask", answer)
    assert all(r["_validation"] == "conflict" for r in typed_rows(key, request))
    for refused in (replace(request, validation="strict"), replace(request, require_evidence=True)):
        with pytest.raises(ValueError, match="Row validation"):
            typed_rows(key, refused)
    with pytest.raises(ValueError, match="explicitly"):
        typed_rows(key, replace(request, method="auto"))
    with pytest.raises(ValueError, match="swap"):
        typed_rows(key, replace(request, source_columns='{"unit_price":"units","units":"unit_price"}'))
    aliases = ["description", "quantity", "price"]
    names[:] = aliases
    aliased = replace(request, columns=AnyArrowValue(dict.fromkeys(aliases, "VARCHAR"), 1, "columns"))
    assert all(r["_validation"] == "vision_only" for r in typed_rows(key, aliased))
    mapped = replace(
        aliased,
        source_columns=json.dumps(dict(zip(aliases, document(key).grids[1, 1], strict=True))),
        validation="strict",
    )
    assert all(r["_validation"] == "matched" for r in typed_rows(key, mapped))


def test_plan_unknown_table(monkeypatch: pytest.MonkeyPatch) -> None:
    key = snapshot(SAMPLE, Options(vision="ollama"))
    req = replace(args("vision"), table_no=AnyArrowValue("Unlisted grid", 1, "table_no"))
    schema = read_schema(key, req)
    assert schema.names[-2:] == ["_headers", "_values"]
    with pytest.raises(ValueError, match="No detected"):
        read_schema(key, replace(req, validation="strict"))
    reply = {"box": [1, 2, 3, 4], "headers": ["Product", "Units"], "rows": [["Apples", "12"]]}
    monkeypatch.setattr(vision, "ask", lambda *a: (Provider("ollama", "test", "local"), reply))
    result = vision_result(key, req, schema).to_pylist()[0]
    assert result["_values"] == ["Apples", "12"] and result["_validation"] == "vision_only"
    with pytest.raises(ValueError, match="headings differ"):
        vision_result(key, args("vision"), read_schema(key, args("vision")))


@pytest.mark.parametrize(
    ("rows", "reason"), [([], "No data"), ([["x"], ["x"]], "duplicate"), ([[" "]], "blank"), ([[None]], "blank")]
)
def test_missing_duplicate_or_empty(rows: list[list[str | None]], reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        check_rows(rows, "strict", 0)


def test_native_validation() -> None:
    key = snapshot(SAMPLE)
    req = replace(args(), validation="strict", expected_rows=3)
    assert read_schema(key, req).names[-2:] == ["units", "unit_price"]
    with pytest.raises(ValueError, match="Expected 2"):
        read_schema(key, replace(req, expected_rows=2))
    with pytest.raises(ValueError, match="printed headings"):
        read_schema(key, replace(req, header_row=0))
    for labels in (["Qty", "QTY"], ["Unit price", "Unit-price"], ["Qty", None]):
        assert not unambiguous([*labels])


@pytest.mark.parametrize(
    "status", ["quoted", "missing", "conflict", "unverified", "vision_only", "ambiguous", "no_text"]
)
def test_weak_fields(status: str) -> None:
    row: dict[str, Any] = {"status": status, "page": 1, "value": "10"}
    with pytest.raises(ValueError, match="Field validation"):
        check_fields([row], "strict", False)
    if status == "quoted":
        check_fields([row], "review", True)
    else:
        with pytest.raises(ValueError, match="Field validation"):
            check_fields([row], "review", True)
    with pytest.raises(ValueError, match="low OCR"):
        check_fields([{**row, "status": "matched", "ocr_confidence": 59}], "strict", False)


@pytest.mark.parametrize(
    ("setting", "reason"),
    [
        ("MAX_ITEMS", "words and cells"),
        ("MAX_TEXT", "text limit"),
        ("MAX_PAGE_CHARS", "complexity"),
        ("MAX_PAGE_EDGES", "complexity"),
        ("MAX_EDGE_PAIRS", "intersections"),
        ("MAX_GRIDS", "detected tables"),
        ("MAX_BYTES", "file limit"),
    ],
)
def test_limits_apply_before_catalog_publication(monkeypatch: pytest.MonkeyPatch, setting: str, reason: str) -> None:
    from pdf_catalog_worker.document import parse

    monkeypatch.setattr("pdf_catalog_worker.document." + setting, 0)
    with pytest.raises(ValueError, match=reason):
        parse(SAMPLE.read_bytes())


def test_long_typed_scan_and_late_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    from pdf_catalog_worker import structured

    key = snapshot(SAMPLE)
    original = document(key)
    grid: Grid = [[str(i), "1", "3.50"] for i in range(2050)]
    updated = replace(original, matrices={**original.matrices, (1, 1): [original.matrices[1, 1][0], *grid]})
    monkeypatch.setattr(structured, "document", lambda _: updated)
    req = DataArgs(
        request="Q1",
        page=1,
        method="native",
        validation="strict",
        expected_rows=2050,
        columns=AnyArrowValue({"product": "VARCHAR", "units": "INTEGER"}, 1, "columns"),
    )
    assert len(typed_rows(key, req)) == 2050
    second = typed_rows(key, req, offset=1024)
    assert len(second) == 1024 and second[0]["_row"] == 1026 and second[0]["product"] == "1024"
    assert len(typed_rows(key, req, offset=2048)) == 2
    assert typed_rows(key, req, offset=2050) == []
    grid[-1][1] = "invalid"
    with pytest.raises(ValueError, match="Cannot cast row 2051"):
        typed_rows(key, req)
