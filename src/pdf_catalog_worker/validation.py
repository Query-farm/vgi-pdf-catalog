"""Fail closed on insufficient source evidence before any SQL batch is visible."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import Any

from .datasets import Rows
from .document import Document, Grid, headers
from .structure import Row


def parse_object(raw: str | bytes) -> Row:
    """Reject repeated keys at any depth instead of silently taking the last answer."""

    def unique(pairs: list[tuple[str, Any]]) -> Row:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate JSON object key.")
        return result

    def reject(token: str) -> None:
        raise ValueError("Non-finite JSON number.")

    try:
        obj = json.loads(raw, object_pairs_hook=unique, parse_constant=reject)
    except json.JSONDecodeError, RecursionError, UnicodeError:
        raise ValueError("Expected valid JSON.") from None
    if not isinstance(obj, dict):
        raise ValueError("Expected a JSON object.")
    return obj


def unambiguous(head: list[str | None]) -> bool:
    """Reject empty, repeated and truncated names as proof of column identity."""
    names = [re.sub(r"[\W_]+", "_", (v or "").lower()).strip("_") for v in head]
    return (
        all(0 < len(n) <= 60 for n in names)
        and len(set(names)) == len(names)
        and len({headers([v])[0] for v in head}) == len(head)
    )


def reference_grid(
    doc: Document, page: int, grid: Grid, requested: list[str] | None, source: list[str] | None, target: int | None
) -> tuple[Row | None, Grid]:
    """Align each result column to an unambiguous source heading, never by body similarity."""
    if not unambiguous(grid[0]):
        return None, []
    matches: list[tuple[Row, Grid]] = []
    for g in doc.rows["tables"]:
        if g["page"] != page or (target is not None and g["table_no"] != target):
            continue
        original = doc.matrices[page, g["table_no"]]
        if not unambiguous(original[0]):
            continue
        if requested is None:
            if [str(x).casefold().split() for x in original[0]] == [str(x).casefold().split() for x in grid[0]]:
                matches.append((g, original))
            continue
        names = doc.grids[page, g["table_no"]]
        wanted = source or requested
        if len(set(wanted)) != len(wanted) or not set(wanted).issubset(names):
            continue
        order = [names.index(k) for k in wanted]
        matches.append((g, [[line[i] for i in order] for line in original]))
    return matches[0] if len(matches) == 1 else (None, [])


def check_fields(rows: Rows, validation: str, require_evidence: bool) -> None:
    """Require a confirmed label in strict mode and allow quotations only for review."""
    if validation != "strict" and not require_evidence:
        return
    for row in rows:
        accepted = {"exact", "matched"}
        if validation != "strict":
            accepted.add("quoted")
        value = row.get("value")
        if row["status"] not in accepted or not isinstance(value, str) or not value.strip():
            raise ValueError(
                f"Field validation failed on page {row['page']} ({row['status']}). Inspect fields and evidence."
            )
        if validation == "strict" and row.get("ocr_confidence") is not None and row["ocr_confidence"] < 60:
            raise ValueError("Field validation failed: low OCR confidence.")


def check_rows(
    values: Iterable[Iterable[Any]],
    validation: str,
    expected_rows: int,
    *,
    evidence: Rows | None = None,
    require_evidence: bool = False,
) -> None:
    """Check the complete result, including multiplicity, before projection, LIMIT or filtering."""
    strict = validation == "strict"
    if not (strict or require_evidence or expected_rows):
        return
    seen: set[tuple[Any, ...]] = set()
    count = 0
    for count, raw in enumerate(values, 1):
        if (
            evidence is not None
            and (strict or require_evidence)
            and evidence[count - 1].get("_validation") not in ("matched", "native")
        ):
            raise ValueError(f"Row validation failed at data row {count}: missing or conflicting evidence.")
        if strict:
            line = tuple(v.strip() if isinstance(v, str) else v for v in raw)
            if any(v is None or v == "" for v in line):
                raise ValueError(f"Strict validation failed: blank cell at data row {count}.")
            if line in seen:
                raise ValueError(f"Strict validation failed: duplicate data row {count}.")
            seen.add(line)
    if not count and (strict or require_evidence):
        raise ValueError("No data rows to validate.")
    check_count(count, expected_rows)


def check_count(count: int, expected_rows: int) -> None:
    """Check the size of the returned relation, including any requested summary rows."""
    if expected_rows and count != expected_rows:
        raise ValueError(f"Expected {expected_rows} data rows but extracted {count}.")


def check_source(doc: Document, g: Row, header_row: int = 1, *, reconstructed: bool = False) -> None:
    """Require trustworthy physical column identifiers and legible OCR in strict mode."""
    if not reconstructed and (
        not header_row or not unambiguous(doc.matrices[g["page"], g["table_no"]][header_row - 1])
    ):
        raise ValueError("Strict validation requires complete, unique printed headings.")
    if g["grid_source"] == "ocr":
        for w in doc.rows["words"]:
            if (
                w["page"] == g["page"]
                and g["x0"] <= w["x0"] <= g["x1"]
                and g["top"] <= w["top"] <= g["bottom"]
                and w["ocr_confidence"] < 60
            ):
                raise ValueError("Strict validation failed: low OCR confidence inside the table.")
