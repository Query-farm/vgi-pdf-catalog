"""Combine repeated PDF grids and infer lossless types across complete columns."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from typing import Any

import pyarrow as pa


def arrow_type(sql_type: str) -> pa.DataType:
    """Map the inferred SQL types to the exact Arrow types used for transport."""
    if sql_type.startswith("DECIMAL("):
        precision, scale = sql_type[8:-1].split(",")
        return pa.decimal128(int(precision), int(scale))
    scalar_types: dict[str, pa.DataType] = {"BIGINT": pa.int64(), "DATE": pa.date32(), "VARCHAR": pa.string()}
    return scalar_types[sql_type]


type Rows = list[dict[str, Any]]
type GridKey = tuple[int, int]
type Layout = list[tuple[str, str]]

_IDENTIFIER = re.compile(r"(?:^|_)(?:id|ids|code|sku|zip|postal|phone|account|isbn|upc|ean|ref|serial|number|no)$")
_NUMBER = re.compile(r"[+-]?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")
_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def infer(name: str, raw: list[str | None]) -> tuple[str, list[Any]]:
    """Use one SQL type per column. A single ambiguous value keeps the column textual."""
    original = [s if s and s.strip() else None for s in raw]
    values = [s.strip() if s else None for s in original]
    present = [s for s in values if s is not None]
    if not present or _IDENTIFIER.search(name):
        return "VARCHAR", original
    if all(_ISO_DATE.fullmatch(s) for s in present):
        try:
            return "DATE", [date.fromisoformat(s) if s else None for s in values]
        except ValueError:
            pass
    if all(_NUMBER.fullmatch(s) for s in present):
        scale = max(len(s.partition(".")[2]) for s in present)
        whole = max(len(s.lstrip("+-").partition(".")[0]) for s in present)
        if scale == 0 and whole <= 19 and all(-(2**63) <= int(s) < 2**63 for s in present):
            return "BIGINT", [int(s) if s else None for s in values]
        if scale and whole + scale <= 38:
            precision = 18 if whole + scale <= 18 else 38
            return f"DECIMAL({precision},{scale})", [Decimal(s) if s else None for s in values]
    return "VARCHAR", original


def combine(
    rows: dict[str, Rows], grids: dict[GridKey, list[str]], headings: dict[GridKey, list[str | None]]
) -> dict[str, Layout]:
    """Group matching, unambiguous header rows in document order while keeping source coordinates."""
    groups: dict[tuple[str, ...] | GridKey, list[dict[str, Any]]] = {}
    for grid in rows["tables"]:
        key = (grid["page"], grid["table_no"])
        labels = tuple(" ".join((h or "").split()) for h in headings[key])
        # Missing or repeated labels give too little evidence that columns line up.
        group = labels if all(labels) and len(set(labels)) == len(labels) else key
        groups.setdefault(group, []).append(grid)
    layouts: dict[str, Layout] = {}
    for index, members in enumerate(groups.values(), 1):
        name = "data" if len(groups) == 1 else f"data_{index}"
        first = members[0]
        first_key = (first["page"], first["table_no"])
        source: Rows = []
        output: Rows = []
        for grid in members:
            grid["data_table"] = name
            for row in rows[grid["table_name"]]:
                source.append(row)
                output.append({"_page": row["_page"], "_table": grid["table_no"], "_row": row["_row"]})
        layout: Layout = []
        for col_no, label in enumerate(grids[first_key], 1):
            sql_type, values = infer(label, [row[label] for row in source])
            for target, value in zip(output, values, strict=True):
                target[label] = value
            layout.append((label, sql_type))
            rows["columns"].append(
                {
                    "data_table": name,
                    "col_no": col_no,
                    "heading": headings[first_key][col_no - 1],
                    "column_name": label,
                    "data_type": sql_type,
                    "row_count": len(values),
                    "null_count": values.count(None),
                }
            )
        rows[name] = output
        layouts[name] = layout
    return layouts
