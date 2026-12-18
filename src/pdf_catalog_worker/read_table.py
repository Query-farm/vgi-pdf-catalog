"""Bind the schema of one selected PDF grid at query time."""

from __future__ import annotations

import json
import math
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import lru_cache
from itertools import pairwise
from typing import Annotated, Any

import pyarrow as pa
import pyarrow.compute as pc
from pdfplumber.table import words_to_edges_v
from pdfplumber.utils.clustering import cluster_objects
from vgi.arguments import AnyArrowValue, Arg
from vgi.invocation import BindResponse
from vgi.metadata import FunctionExample
from vgi.table_function import BindParams, OutputCollector, ProcessParams, TableFunctionGenerator, init_single_worker
from vgi_rpc import ArrowSerializableDataclass

from .analysis import number
from .citations import LINK_ARG, data_schema, link_batch, link_schema
from .datasets import Rows, arrow_type, infer
from .document import MAX_ITEMS, Grid, document, headers
from .labels import lookup
from .layouts import clean, markers, section_table
from .locators import locate, match_tables
from .meta import column, tags
from .pivot import pivot_table
from .report import report_rows, ungroup
from .structured import PROVENANCE, _cast
from .totals import reconcile
from .validation import check_count, check_rows, check_source, unambiguous
from .vision import vision_grid


@dataclass(frozen=True, kw_only=True)
class ReadArgs:
    """Select a grid and override how to interpret its first rows."""

    page: Annotated[int, Arg(0, ge=1, doc="One-based physical page from tables.page.")]
    table_no: Annotated[AnyArrowValue, Arg(1, doc="One-based grid number or words from the table label on this page.")]
    strategy: Annotated[
        str,
        Arg(
            "strategy",
            default="lines",
            choices=["lines", "text"],
            doc="Use ruled grids or infer a single borderless grid from word positions on this page.",
        ),
    ]
    header_row: Annotated[
        int,
        Arg("header_row", default=1, ge=0, doc="Heading row to use. Zero keeps every row and generates column names."),
    ]
    last_row: Annotated[
        int,
        Arg(
            "last_row",
            default=0,
            ge=0,
            doc="Last source row to include, counting from one. Zero reads through the end.",
        ),
    ]
    x0: Annotated[float, Arg("x0", default=0.0, ge=0, doc="Text region left edge in PDF points from the left.")] = 0.0
    top: Annotated[float, Arg("top", default=0.0, ge=0, doc="Text region top edge in PDF points from the top.")] = 0.0
    x1: Annotated[
        float, Arg("x1", default=0.0, ge=0, doc="Right edge in PDF points. Zero leaves the right side open.")
    ] = 0.0
    bottom: Annotated[
        float, Arg("bottom", default=0.0, ge=0, doc="Bottom edge in PDF points from the top. Zero leaves it open.")
    ] = 0.0
    all_varchar: Annotated[
        bool,
        Arg("all_varchar", default=False, doc="Keep original text including empty strings and skip type inference."),
    ]

    method: Annotated[
        str,
        Arg(
            "method",
            default="native",
            choices=["native", "vision"],
            doc="Native grid extraction or a direct page-image request to the configured vision model.",
        ),
    ] = "native"

    validation: Annotated[
        str,
        Arg(
            "validation",
            default="review",
            choices=["review", "strict"],
            doc="Strict requires complete and unambiguous source evidence.",
        ),
    ] = "review"
    require_evidence: Annotated[
        bool,
        Arg("require_evidence", default=False, doc="Fail on missing or conflicting evidence before returning results."),
    ] = False
    expected_rows: Annotated[
        int, Arg("expected_rows", default=0, ge=0, doc="Expected data row count. Zero disables this extra check.")
    ] = 0
    layout: Annotated[
        str,
        Arg(
            "layout",
            default="grid",
            choices=["grid", "report", "pivot", "sections"],
            doc="Report joins headings. Pivot returns cells. Sections stack captioned blocks.",
        ),
    ] = "grid"
    row_headers: Annotated[
        int,
        Arg("row_headers", default=1, ge=1, doc="Pivot row dimensions on the left, including the leaf label."),
    ] = 1
    missing_values: Annotated[
        str, Arg("missing_values", default="", doc="Exact missing values separated by |, for example ..|N/A.")
    ] = ""
    accounting: Annotated[
        bool,
        Arg("accounting", default=False, doc="Parse grouped numbers, parentheses and Japanese triangle negatives."),
    ] = False
    sum_columns: Annotated[
        str,
        Arg(
            "sum_columns",
            default="",
            doc="Check sums of comma-separated columns. For pivot use value to check both axes.",
        ),
    ] = ""
    stitch: Annotated[
        bool, Arg("stitch", default=False, doc="Combine detected continuations. Return detail rows with provenance.")
    ] = False
    include_totals: Annotated[
        bool,
        Arg(
            "include_totals",
            default=False,
            doc="Return printed summary rows and any pivot summary columns alongside details.",
        ),
    ] = False
    include_links: Annotated[bool, LINK_ARG] = False
    normalize_units: Annotated[
        bool, Arg("normalize_units", default=False, doc="Expand stated scales and convert percentages to ratios.")
    ] = False


@dataclass(kw_only=True)
class ReadCursor(ArrowSerializableDataclass):
    """Zero-based index in the original grid."""

    offset: int = 0


def text_grid(words: Rows) -> Grid:
    """Estimate a single grid from repeated word alignments without splitting individual words."""
    # Use pdfplumber's text strategy for proposed column edges. Do not split words that
    # straddle an inferred boundary. Require repeated whitespace gaps to reduce spurious columns.
    edges = words_to_edges_v(words)
    if len(edges) < 3:
        return []
    lines = [sorted(line, key=lambda w: w["x0"]) for line in cluster_objects(words, "top", 2)]
    gaps: list[tuple[float, float]] = []
    for line in lines:
        gaps.extend((a["x1"], b["x0"]) for a, b in pairwise(line) if b["x0"] - a["x1"] >= 5)
    lefts = sorted(x for x, _ in gaps)
    rights = sorted(x for _, x in gaps)
    boundaries: list[float] = []
    for edge in edges[1:-1]:
        x = edge["x0"] - 1
        if bisect_right(lefts, x) - bisect_left(rights, x) >= 3 and (not boundaries or x - boundaries[-1] > 3):
            boundaries.append(x)
    if not boundaries:
        return []
    if len(boundaries) >= 256 or len(lines) * (len(boundaries) + 1) > MAX_ITEMS:
        raise ValueError("Text grid exceeds extraction limits")
    grid: Grid = []
    for line in lines:
        parts: list[list[str]] = [[] for _ in range(len(boundaries) + 1)]
        for word in line:
            pos = bisect_right(boundaries, (word["x0"] + word["x1"]) / 2)
            parts[pos].append(word["text"])
        grid.append([" ".join(part) for part in parts])
    if sum(sum(bool(cell) for cell in row) >= 2 for row in grid) < 3:
        return []
    return grid


@lru_cache(maxsize=3)
def page_text_grid(key: bytes, page: int, x0: float, top: float, x1: float, bottom: float) -> Grid:
    """Reuse the word alignment across binding and successive batches of this snapshot."""
    if not all(math.isfinite(v) and v >= 0 for v in (x0, top, x1, bottom)):
        raise ValueError("Text region edges must be finite nonnegative coordinates")
    if (x1 and x1 <= x0) or (bottom and bottom <= top):
        raise ValueError("Text region must have positive width and height")
    words = [word for word in document(key).rows["words"] if word["page"] == page]
    if any((x0, top, x1, bottom)):
        words = [
            word
            for word in words
            if x0 <= (word["x0"] + word["x1"]) / 2 <= (x1 or math.inf)
            and top <= (word["top"] + word["bottom"]) / 2 <= (bottom or math.inf)
        ]
    return text_grid(words)


def table_number(key: bytes | None, args: ReadArgs) -> int:
    """Resolve a literal selector while retaining the physical grid number."""
    selector = args.table_no.value if isinstance(args.table_no, AnyArrowValue) else args.table_no
    if isinstance(selector, str):
        if args.strategy != "lines":
            raise ValueError("Label selection requires a detected grid. Use table number 1 for text mode.")
        if not key:
            raise ValueError("Missing PDF attachment")
        return lookup(document(key).rows["tables"], args.page, selector)
    if isinstance(selector, bool) or not isinstance(selector, int) or selector < 1:
        raise ValueError("Use a positive table number or a label from tables")
    return selector


@lru_cache(maxsize=3)
def selected(key: bytes | None, args: ReadArgs) -> Grid:
    """Validate coordinates against this attachment, including header-only tables."""
    if not key:
        raise ValueError("Missing PDF attachment")
    doc = document(key)
    num = table_number(key, args)
    if args.strategy == "text":
        if num != 1:
            raise ValueError("The text strategy estimates one grid per page. Use table number 1.")
        if not 1 <= args.page <= len(doc.rows["pages"]):
            raise ValueError("Page outside the attached document")
        grid = page_text_grid(key, args.page, args.x0, args.top, args.x1, args.bottom)
        if not grid:
            raise ValueError("No aligned text grid found on this page")
    else:
        if any((args.x0, args.top, args.x1, args.bottom)):
            raise ValueError("Region coordinates require strategy := 'text'")
        grid = doc.matrices.get((args.page, num), [])
    if not grid:
        raise ValueError(f"No table {num} on page {args.page}. Check page and table_no in tables.")
    if args.last_row:
        if not args.header_row <= args.last_row <= len(grid):
            raise ValueError("last_row must fall between the heading and the end of the grid")
        grid = grid[: args.last_row]
    if not 0 <= args.header_row <= len(grid):
        raise ValueError(f"header_row must be between 0 and {len(grid)} for this table")
    if args.layout == "grid" and (args.missing_values or args.accounting):
        missing = markers(args.missing_values)
        return grid[: args.header_row] + [
            [clean(v, missing, args.accounting) for v in line] for line in grid[args.header_row :]
        ]
    return grid


def grid_schema(grid: Grid, args: ReadArgs) -> pa.Schema:
    """Choose column names and types using only the selected grid's data rows."""
    labels = headers(grid[args.header_row - 1] if args.header_row else [None] * len(grid[0]))
    fields = [
        column("_page", pa.int32(), "One-based physical page number."),
        column("_table", pa.int32(), "One-based grid number on the page."),
        column("_row", pa.int32(), "One-based row number in the original grid."),
    ]
    for i, name in enumerate(labels):
        kind = "VARCHAR"
        if not args.all_varchar:
            kind, _ = infer(name, [row[i] for row in grid[args.header_row :]])
        fields.append(column(name, arrow_type(kind), f"Extracted column {i + 1} of this grid."))
    return pa.schema(fields)


def convert(value: str | None, kind: pa.DataType, raw: bool) -> Any:
    """Use the type chosen at bind time even for a batch containing only blanks."""
    if raw:
        return value
    if not value or not value.strip():
        return None
    if pa.types.is_integer(kind):
        return int(value)
    if pa.types.is_decimal(kind):
        return Decimal(value.strip())
    if pa.types.is_date(kind):
        return date.fromisoformat(value.strip())
    return value


def vision_plan(key: bytes | None, args: ReadArgs) -> tuple[pa.Schema, int | None, str]:
    """Bind using only local evidence. Unknown headings stay in a pair of string lists."""
    if not key:
        raise ValueError("Missing PDF attachment")
    doc = document(key)
    if doc.vision == "off":
        raise ValueError("Enable VISION on a local pdf_extractor attachment before using method := 'vision'.")
    if not 1 <= args.page <= len(doc.rows["pages"]):
        raise ValueError("Vision requires a valid page number")
    if args.normalize_units or args.stitch or args.include_totals:
        raise ValueError("Vision reads a single page in printed units. Omit stitching and normalization.")
    value = args.table_no.value if isinstance(args.table_no, AnyArrowValue) else args.table_no
    target: int | None
    if type(value) is int and value > 0:
        target = value if (args.page, value) in doc.matrices else None
        selector = f"table number {value}, counting tables in reading order from 1"
    elif isinstance(value, str) and value.strip() and len(value) <= 800:
        selector = value
        matches = match_tables(doc, value, args.page, prefer_exact=True)
        if len(matches) > 1:
            raise ValueError("Ambiguous vision selector. Specify a page and table number.")
        target = matches[0]["table_no"] if matches else None
    else:
        raise ValueError("Use a table description or positive ordinal.")
    if target is not None:
        data = list(grid_schema(doc.matrices[args.page, target], args))[3:]
    else:
        if args.validation == "strict" or args.require_evidence:
            raise ValueError("No detected grid to validate. Inspect tables before using vision.")
        data = [
            column("_headers", pa.list_(pa.string()), "Printed model headings in order."),
            column("_values", pa.list_(pa.string()), "Transcribed row values in heading order."),
        ]
    return pa.schema([*PROVENANCE, *data]), target, selector


def vision_result(key: bytes, args: ReadArgs, schema: pa.Schema) -> pa.Table:
    """Check the entire transcription against the bound schema before returning any rows."""
    _, target, selector = vision_plan(key, args)
    grid, rows = vision_grid(key, args.page, selector, target=target or 0)
    fields = list(schema)[len(PROVENANCE) :]
    if target is not None:
        if not unambiguous(grid[0]) or headers(grid[0]) != [f.name for f in fields]:
            raise ValueError("Vision headings differ from the detected columns. Use extract_data for a custom schema.")
        if args.validation == "strict":
            doc = document(key)
            check_source(doc, next(g for g in doc.rows["tables"] if (g["page"], g["table_no"]) == (args.page, target)))
    check_rows(grid[1:], args.validation, args.expected_rows, evidence=rows, require_evidence=args.require_evidence)
    for row, line in zip(rows, grid[1:], strict=True):
        if target is None:
            row.update(_headers=grid[0], _values=line)
        else:
            for field, value in zip(fields, line, strict=True):
                row[field.name] = value if args.all_varchar else _cast(value, field.type)
    return pa.Table.from_pylist(rows, schema=schema)


def read_schema(key: bytes | None, args: ReadArgs) -> pa.Schema:
    """Bind opt-in transformations without consulting providers."""
    return link_schema(_base_schema(key, args), args.include_links, pivot=args.layout == "pivot")


def _base_schema(key: bytes | None, args: ReadArgs) -> pa.Schema:
    if not key:
        raise ValueError("Missing PDF attachment")
    if args.missing_values or args.accounting:
        markers(args.missing_values)
        if args.method != "native" or args.normalize_units or args.all_varchar or args.stitch:
            raise ValueError(
                "Missing values and accounting require a native read without raw text, scaling or stitching."
            )
    if args.layout == "sections" and (
        args.stitch or args.normalize_units or args.method != "native" or args.include_totals or args.sum_columns
    ):
        raise ValueError("Sections stack native blocks as printed. Omit stitching, normalization and total options.")
    if args.layout == "report" and (args.stitch or args.normalize_units or args.method != "native"):
        raise ValueError("Report layout reads one native grid without stitching or unit scaling.")
    if args.sum_columns and not args.sum_columns.strip():
        raise ValueError("Specify at least one data column in sum_columns.")
    if args.layout == "pivot":
        if args.stitch or args.normalize_units or args.method != "native" or args.strategy != "lines":
            raise ValueError("Pivot layout requires a single native ruled grid without unit scaling.")
        if args.sum_columns.strip().lower() not in ("", "value"):
            raise ValueError("Pivot sums require sum_columns := 'value'.")
    elif args.row_headers != 1:
        raise ValueError("row_headers requires pivot layout.")
    if (args.include_totals or args.sum_columns) and not args.stitch and args.layout == "grid":
        raise ValueError("include_totals requires stitch := true, report or pivot layout, as does sum_columns.")
    if (args.stitch or args.normalize_units or args.method == "vision" or args.layout in ("report", "sections")) and (
        args.strategy != "lines"
        or args.header_row != 1
        or args.last_row
        or any((args.x0, args.top, args.x1, args.bottom))
    ):
        raise ValueError("Use default row and region settings with ruled grids for this layout.")
    if args.method == "vision":
        return vision_plan(key, args)[0]
    if args.validation == "strict" or args.require_evidence:
        if args.strategy != "lines":
            raise ValueError("Text estimates cannot establish grid evidence.")
        selected(key, args)
        doc = document(key)
        num = table_number(key, args)
        anchor = next(g for g in doc.rows["tables"] if (g["page"], g["table_no"]) == (args.page, num))
        if args.validation == "strict":
            for g in doc.rows["tables"]:
                if (args.stitch and g["root"] == anchor["root"]) or (not args.stitch and g is anchor):
                    check_source(doc, g, args.header_row, reconstructed=args.layout != "grid")
    if args.stitch or args.normalize_units or args.layout != "grid":
        table = prepared(key, args)
        if args.validation == "strict" or args.expected_rows or args.require_evidence:
            expected = args.expected_rows
            if args.include_totals and (args.sum_columns or args.layout == "pivot"):
                # Printed margins may have intentionally blank dimensions or ranks.
                check_count(len(table), expected)
                mask = pc.equal(table.column("_row_type"), pa.scalar("detail"))
                if args.layout == "pivot":
                    mask = pc.and_(mask, pc.equal(table.column("_column_type"), pa.scalar("detail")))
                table = table.filter(mask)
                expected = 0
            dimensions = [n for n in table.column_names if not n.startswith("_")]
            if "_section_no" in table.column_names:
                dimensions.append("_section_no")
            if "_row_group" in table.column_names:
                dimensions.append("_row_group")
            data = table.select(dimensions)
            check_rows(
                ([v if k != "_row_group" or v is not None else 0 for k, v in r.items()] for r in data.to_pylist()),
                args.validation,
                expected,
                require_evidence=args.require_evidence,
            )
        return table.schema
    grid = selected(key, args)
    check_rows(grid[args.header_row :], args.validation, args.expected_rows, require_evidence=args.require_evidence)
    return grid_schema(grid, args)


@lru_cache(maxsize=3)
def prepared(key: bytes | None, args: ReadArgs) -> pa.Table:
    """Compute the complete interpreted relation once across binding and successive batches."""
    if not key:
        raise ValueError("Missing PDF attachment")
    num = table_number(key, args)
    strict = args.validation == "strict"
    missing = markers(args.missing_values)
    if args.layout == "sections":
        return section_table(selected(key, args), args.page, num, args.all_varchar, missing, args.accounting)
    if args.layout == "pivot":
        grid = selected(key, args)
        doc = document(key)
        boxes = next(g["_boxes"] for g in doc.rows["tables"] if (g["page"], g["table_no"]) == (args.page, num))
        words = [w for w in doc.rows["words"] if w["page"] == args.page]
        return pivot_table(
            grid,
            args.page,
            num,
            args.header_row,
            args.row_headers,
            totals=args.include_totals,
            raw=args.all_varchar,
            check=bool(args.sum_columns),
            boxes=boxes,
            words=words,
            missing=missing,
            accounting=args.accounting,
            strict=strict,
        )
    if args.normalize_units and args.all_varchar:
        raise ValueError("Choose either normalize_units or all_varchar")
    include = args.include_totals or bool(args.sum_columns)
    table = (
        report_table(key, args.page, num, include, args.all_varchar, missing, args.accounting)
        if args.layout == "report"
        else interpreted(
            key, args.page, num, args.stitch, include, args.normalize_units, args.all_varchar, args.sum_columns
        )
    )
    if args.sum_columns:
        return reconcile(table, args.sum_columns, strict=strict, totals=args.include_totals)
    return table


def report_table(
    key: bytes, page: int, num: int, totals: bool, raw: bool, missing: frozenset[str], accounting: bool
) -> pa.Table:
    """Preserve coordinates while inferring types across the reconstructed columns."""
    grid = document(key).matrices.get((page, num))
    if not grid:
        raise ValueError("No matching grid. Check tables for available pages.")
    if accounting:
        grid = [
            [row[0], *[v if (v or "").strip() in missing else clean(v, frozenset(), True) for v in row[1:]]]
            for row in grid
        ]
    names, records = report_rows(grid, totals, missing)
    fields = [column(n, pa.int32(), "Physical source " + n[1:] + ".") for n in ("_page", "_table", "_row")]
    fields.append(column("_row_type", pa.string(), "Detail, subtotal or grand_total."))
    data: dict[str, list[Any]] = {
        "_page": [page] * len(records),
        "_table": [num] * len(records),
        "_row": [r for r, _, _ in records],
        "_row_type": [kind for _, kind, _ in records],
    }
    for i, name in enumerate(names):
        original = [row[i] for _, _, row in records]
        kind, values = ("VARCHAR", original) if raw else infer(name, [ungroup(v) for v in original])
        data[name] = original if kind == "VARCHAR" else values
        fields.append(column(name, arrow_type(kind), f"Reconstructed report column {i + 1}."))
    return pa.Table.from_pydict(data, schema=pa.schema(fields))


def interpreted(
    key: bytes, page: int, num: int, stitch: bool, totals: bool, normalize: bool, raw: bool, sums: str = ""
) -> pa.Table:
    """Keep physical coordinates even when the first row continues a previous grid."""
    doc = document(key)
    anchor = next((g for g in doc.rows["tables"] if (g["page"], g["table_no"]) == (page, num)), None)
    if anchor is None:
        raise ValueError("No matching grid. Check tables for available pages.")
    if not stitch and anchor["head"] != doc.matrices[page, num][0]:
        raise ValueError("Headerless continuation. Use stitch := true to normalize the full table.")
    members = [g for g in doc.rows["tables"] if g["root"] == anchor["root"]] if stitch else [anchor]
    keys = doc.grids[anchor["root"] if stitch else (page, num)]
    additive = {name.strip().lower() for name in sums.split(",")}
    output: Rows = []
    for g in members:
        for r, (line, kind) in enumerate(zip(doc.matrices[g["page"], g["table_no"]], g["roles"], strict=True), 1):
            if stitch:
                if kind != "detail" and not (totals and kind in ("subtotal", "grand_total")):
                    continue
            elif r == 1:
                continue
            output.append(
                dict(
                    _page=g["page"], _table=g["table_no"], _row=r, _row_type=kind, **dict(zip(keys, line, strict=True))
                )
            )
    fields = [column(k, pa.int32(), "One-based source " + k[1:] + ".") for k in ("_page", "_table", "_row")]
    if stitch:
        fields.append(column("_row_type", pa.string(), "Detail, subtotal or grand_total."))
    for i, k in enumerate(keys):
        values = [row[k] for row in output]
        if normalize or stitch:
            profiles = {g["profiles"][i] for g in members}
            if len(profiles) > 1:
                raise ValueError(f"Incompatible units or types across pages in {k}. Inspect columns and cells.")
            semantic, _unit, scale = next(iter(profiles))
            if k in additive and semantic == "percentage":
                raise ValueError(f"Cannot add percentages in {k}. Select only additive measures for sum_columns.")
            if normalize and semantic in ("currency", "number", "percentage"):
                converted = [number(v, scale, semantic == "percentage") for v in values]
                if any(v and v.strip() and n is None for v, n in zip(values, converted, strict=True)):
                    raise ValueError(f"Cannot normalize every value of {k}. Inspect the source cells.")
                values = converted
                if any(v is not None for v in values) and infer(k, values)[0] == "VARCHAR":
                    raise ValueError(f"Normalized values of {k} exceed exact numeric limits.")
            elif normalize and semantic == "mixed":
                raise ValueError(f"Mixed units or values in {k}. Inspect columns and cells.")
        sql_type, typed = ("VARCHAR", values) if raw else infer(k, values)
        fields.append(column(k, arrow_type(sql_type), f"Source column {i + 1}."))
        for row, value in zip(output, typed, strict=True):
            row[k] = value
    return pa.Table.from_pylist(output, schema=pa.schema(fields))


_SQL = "SELECT product, units FROM pdf_extractor.main.read_table(2, 1) ORDER BY product"
_DESC = (
    "Sections return _section, _section_no and shared data columns. Pivot header_row is the last heading row. "
    "Deeper groups use column_group_2 and so on. Indented records may carry _row_group. "
    "Pivot returns one cell per row with _col, row dimensions, column_label, optional column_group and value. "
    "Use sum_columns with include_totals for _total_status, _detail_count and exact _sum_ columns. "
    "Report layout combines stacked headings on labeled numeric rows and adds _row_type. "
    "Vision runs only during execution. Undetected tables expose _headers and _values lists. "
    "Read one grid by page and table number or label. Inspect tables.label and label_source first. "
    "Labels ignore case and punctuation. An exact label wins, otherwise a phrase must match one grid on that page. "
    "For borderless text try strategy := 'text' with table number 1. Verify the estimated columns before use. "
    "Rows before and including header_row are skipped. Zero supplies column_1, column_2 and keeps all rows. "
    "Use x0, top, x1, bottom to restrict text mode to one area before finding columns. "
    "Use last_row to omit footnotes before inferring types. "
    "Types are inferred within this grid. Blank values become NULL unless all_varchar is true."
)
_DYNAMIC = """The chosen grid determines the columns at bind time. For read_table(2, 1) on the sample:

| Name | Type | Description |
| --- | --- | --- |
| _page | INTEGER | One-based physical page number |
| _table | INTEGER | One-based grid number on that page |
| _row | INTEGER | One-based row in the original grid |
| product | VARCHAR | Product name |
| units | BIGINT | Number of units sold |
| unit_price | DECIMAL(18,2) | Price per unit in dollars |
"""


@init_single_worker
class ReadTable(TableFunctionGenerator[ReadArgs, ReadCursor]):
    """Return a selected table as ordinary DuckDB columns with source coordinates."""

    class Meta:
        """Publish the signature and a concrete result schema for the sample."""

        name = "read_table"
        description = _DESC
        tags = {
            **tags("Extract one PDF grid", _DESC, _SQL),
            "vgi.result_dynamic_columns_md": _DYNAMIC,
            "vgi.executable_examples": json.dumps(
                [
                    {
                        "description": "Read second-quarter unit counts",
                        "sql": _SQL,
                        "expected_result": [["Apples", 17], ["Pears", 9], ["Plums", 6]],
                    }
                ]
            ),
        }
        examples = [FunctionExample(sql=_SQL, description="Read product quantities on page two")]

    @classmethod
    def on_bind(cls, params: BindParams[ReadArgs]) -> BindResponse:
        """Resolve column names and types before DuckDB plans the rest of the query."""
        return BindResponse(output_schema=read_schema(params.attach_opaque_data, params.args))

    @classmethod
    def initial_state(cls, params: ProcessParams[ReadArgs]) -> ReadCursor:
        """Skip through the selected header, retaining original row numbers."""
        return ReadCursor(offset=params.args.header_row)

    @classmethod
    def process(cls, params: ProcessParams[ReadArgs], state: ReadCursor, out: OutputCollector) -> None:
        """Send only the selected grid and cap each Arrow batch at 1024 rows."""
        emit_batch(params.attach_opaque_data, params.args, params.output_schema, state, out)


def emit_batch(key: bytes | None, args: ReadArgs, schema: pa.Schema, state: ReadCursor, out: OutputCollector) -> None:
    """Emit up to 1024 rows for either spelling of read_table."""
    if not key:
        raise ValueError("Missing PDF attachment")
    schema = data_schema(schema, args.include_links, pivot=args.layout == "pivot")

    def emit(batch: pa.RecordBatch) -> None:
        if args.include_links:
            batch = link_batch(document(key), batch, inferred=args.strategy == "text", pivot=args.layout == "pivot")
        out.emit(batch)

    if args.stitch or args.normalize_units or args.method == "vision" or args.layout != "grid":
        if args.method == "vision":
            if state.offset > args.header_row:
                out.finish()
                return
            if not key:
                raise ValueError("Missing PDF attachment")
            table = vision_result(key, args, schema)
        else:
            table = prepared(key, args)
        part = table.slice(state.offset - args.header_row, 1024)
        if not len(part):
            out.finish()
            return
        emit(part.to_batches()[0])
        state.offset += len(part)
        return
    grid = selected(key, args)
    chunk = grid[state.offset : state.offset + 1024]
    if not chunk:
        out.finish()
        return
    values = [
        [args.page] * len(chunk),
        [table_number(key, args)] * len(chunk),
        list(range(state.offset + 1, state.offset + 1 + len(chunk))),
    ]
    for i in range(len(grid[0])):
        kind = schema.field(i + 3).type
        values.append([convert(row[i], kind, args.all_varchar) for row in chunk])
    emit(
        pa.RecordBatch.from_arrays(
            [pa.array(v, type=f.type) for f, v in zip(schema, values, strict=True)], schema=schema
        )
    )
    state.offset += len(chunk)


@dataclass(frozen=True, kw_only=True)
class SelectorArgs:
    """Look up one grid without requiring its page or table number."""

    selector: Annotated[str, Arg(0, doc="A label, unique phrase, or a path from tables.locator.")]
    page: Annotated[int, Arg("page", default=0, ge=0, doc="Optional physical page. Zero searches the document.")]
    header_row: Annotated[int, Arg("header_row", default=1, ge=0, doc="Heading row, or zero to keep all rows.")]
    last_row: Annotated[int, Arg("last_row", default=0, ge=0, doc="Inclusive last row, or zero for the end.")]
    all_varchar: Annotated[bool, Arg("all_varchar", default=False, doc="Read original cell text without inference.")]

    method: Annotated[
        str,
        Arg(
            "method",
            default="native",
            choices=["native", "vision"],
            doc="Native grid extraction or a direct page-image request to the configured vision model.",
        ),
    ] = "native"

    validation: Annotated[
        str,
        Arg(
            "validation",
            default="review",
            choices=["review", "strict"],
            doc="Strict requires complete and unambiguous source evidence.",
        ),
    ] = "review"
    require_evidence: Annotated[
        bool,
        Arg("require_evidence", default=False, doc="Fail on missing or conflicting evidence before returning results."),
    ] = False
    expected_rows: Annotated[
        int, Arg("expected_rows", default=0, ge=0, doc="Expected data row count. Zero disables this extra check.")
    ] = 0
    layout: Annotated[
        str,
        Arg(
            "layout",
            default="grid",
            choices=["grid", "report", "pivot", "sections"],
            doc="Report joins headings. Pivot returns cells. Sections stack captioned blocks.",
        ),
    ] = "grid"
    row_headers: Annotated[
        int,
        Arg("row_headers", default=1, ge=1, doc="Pivot row dimensions on the left, including the leaf label."),
    ] = 1
    missing_values: Annotated[
        str, Arg("missing_values", default="", doc="Exact missing values separated by |, for example ..|N/A.")
    ] = ""
    accounting: Annotated[
        bool,
        Arg("accounting", default=False, doc="Parse grouped numbers, parentheses and Japanese triangle negatives."),
    ] = False
    sum_columns: Annotated[
        str,
        Arg(
            "sum_columns",
            default="",
            doc="Check sums of comma-separated columns. For pivot use value to check both axes.",
        ),
    ] = ""
    stitch: Annotated[
        bool, Arg("stitch", default=False, doc="Combine detected continuations. Return detail rows with provenance.")
    ] = False
    include_totals: Annotated[
        bool,
        Arg(
            "include_totals",
            default=False,
            doc="Return printed summary rows and any pivot summary columns alongside details.",
        ),
    ] = False
    include_links: Annotated[bool, LINK_ARG] = False
    normalize_units: Annotated[
        bool, Arg("normalize_units", default=False, doc="Expand stated scales and convert percentages to ratios.")
    ] = False

    def resolve(self, key: bytes | None) -> ReadArgs:
        """Translate a unique match into the same physical scan used by the two-argument form."""
        if not key:
            raise ValueError("Missing PDF attachment")
        page = self.page
        num: str | int
        if self.method == "vision" and not self.selector.startswith("/"):
            if not page:
                doc = document(key)
                page = 1 if len(doc.rows["pages"]) == 1 else locate(doc, self.selector)[0]
            num = self.selector
        else:
            page, num = locate(document(key), self.selector, self.page, stitch=self.stitch)
        return ReadArgs(
            page=page,
            table_no=AnyArrowValue(num, 1, "table_no"),
            strategy="lines",
            header_row=self.header_row,
            last_row=self.last_row,
            all_varchar=self.all_varchar,
            method=self.method,
            validation=self.validation,
            require_evidence=self.require_evidence,
            expected_rows=self.expected_rows,
            stitch=self.stitch,
            layout=self.layout,
            row_headers=self.row_headers,
            sum_columns=self.sum_columns,
            missing_values=self.missing_values,
            accounting=self.accounting,
            include_totals=self.include_totals,
            normalize_units=self.normalize_units,
            include_links=self.include_links,
        )


_BY_NAME = "SELECT product, units FROM pdf_extractor.main.read_table('Q2') ORDER BY product"
_LOCATOR_DOC = (
    "Sections return _section, _section_no and shared data columns. Pivot header_row is the last heading row. "
    "Deeper groups use column_group_2 and so on. Indented records may carry _row_group. "
    "Pivot returns one cell per row with _col, row dimensions, column_label, optional column_group and value. "
    "Use sum_columns with include_totals for _total_status, _detail_count and exact _sum_ columns. "
    "Report layout combines stacked headings on labeled numeric rows and adds _row_type. "
    "Vision runs only during execution. Undetected tables expose _headers and _values lists. "
    "Read a single detected grid by a document-wide label or an XPath-style table locator. "
    "Use page to narrow a search. Inspect tables.locator for the physical paths. "
    'Examples include /document/page[2]/table[1] and //table[contains(@label, "Q2")]. '
    "A missing or ambiguous match raises an error. The result has the same columns as read_table(page, table_no)."
)


@init_single_worker
class ReadByName(TableFunctionGenerator[SelectorArgs, ReadCursor]):
    """Read one detected grid using a document-wide label or path."""

    class Meta:
        """Describe the single-selector overload."""

        name = "read_table"
        description = _LOCATOR_DOC
        tags = {
            **tags("Select a PDF table by name or path", _LOCATOR_DOC, _BY_NAME),
            "vgi.result_dynamic_columns_md": _DYNAMIC,
            "vgi.executable_examples": json.dumps(
                [
                    {
                        "description": "Read the Q2 table by heading",
                        "sql": _BY_NAME,
                        "expected_result": [["Apples", 17], ["Pears", 9], ["Plums", 6]],
                    }
                ]
            ),
        }
        examples = [FunctionExample(sql=_BY_NAME, description="Select Q2 by heading")]

    @classmethod
    def on_bind(cls, params: BindParams[SelectorArgs]) -> BindResponse:
        """Bind against the selected grid's actual columns."""
        args = params.args.resolve(params.attach_opaque_data)
        return BindResponse(output_schema=read_schema(params.attach_opaque_data, args))

    @classmethod
    def initial_state(cls, params: ProcessParams[SelectorArgs]) -> ReadCursor:
        """Start after the configured heading row."""
        return ReadCursor(offset=params.args.header_row)

    @classmethod
    def process(cls, params: ProcessParams[SelectorArgs], state: ReadCursor, out: OutputCollector) -> None:
        """Emit the table with its original source coordinates."""
        args = params.args.resolve(params.attach_opaque_data)
        emit_batch(params.attach_opaque_data, args, params.output_schema, state, out)
