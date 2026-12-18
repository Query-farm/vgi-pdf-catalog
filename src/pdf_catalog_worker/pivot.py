"""Read a ruled cross-tabulation as observations with physical cell coordinates."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pyarrow as pa

from .analysis import role
from .citations import Box
from .datasets import Rows, arrow_type, infer
from .document import MAX_ITEMS, MAX_TEXT, Grid, headers
from .layouts import clean, indented_groups, label, split_headings, standalone_columns, suggest
from .meta import column
from .report import ungroup
from .totals import audit_fields, compare, require_match
from .validation import unambiguous


@dataclass(frozen=True)
class Position:
    """One visible label and the underlying detail positions represented by it."""

    index: int
    labels: tuple[str, ...]
    kind: str
    sources: tuple[int, ...]


def _axis(
    grid: Grid,
    depth: int,
    skip: int,
    axis: str,
    groups: dict[int, str] | None = None,
    standalone: set[int] | None = None,
) -> list[Position]:
    parents = [""] * (depth - 1)
    starts = [0] * max(1, depth - 1)
    details: list[int] = []
    had_subtotal = False
    seen: set[tuple[str, ...]] = set()
    result: list[Position] = []
    for i in range(skip, len(grid)):
        line = grid[i]
        path = [label(v) for v in line[:depth]]
        empty = not any(label(v) for v in line[depth:])
        if (not any(path) and empty) or (groups and groups.get(i) == ""):
            continue
        if result and result[-1].kind == "grand_total":
            raise ValueError(f"Unexpected pivot {axis} {i + 1} after grand total. Inspect cells.")
        index = next((k for k in reversed(range(depth)) if path[k]), depth - 1)
        leaf = path[index]
        kind = role([leaf], [])
        if (
            kind == "grand_total"
            and leaf.lower() == "total"
            and index == depth - 1
            and (any(path[:-1]) or (any(parents) and (i + 1 < len(grid) or had_subtotal)))
        ):
            kind = "subtotal"
        if kind in ("subtotal", "grand_total"):
            level = min(index, max(0, depth - 2))
            if kind == "subtotal" and any(path[k] and path[k] != parents[k] for k in range(index)):
                raise ValueError(f"Conflicting pivot group at {axis} {i + 1}.")
            had_subtotal |= kind == "subtotal"
            sources = tuple(details[starts[level] :] if kind == "subtotal" else details)
            retained = parents[: level + 1] if kind == "subtotal" else []
            labels = (*retained, *([""] * (len(parents) - len(retained))), leaf)
            for k in range(level, len(starts)):
                starts[k] = len(details)
                if k < len(parents):
                    parents[k] = ""
        else:
            single = bool(standalone and i in standalone and path[0])
            if single:
                parents = [""] * (depth - 1)
                path = [*parents, path[0]]
            for k, part in enumerate(path[:-1]):
                if part and part != parents[k]:
                    # All child labels must be supplied again when an ancestor changes.
                    parents[k:] = path[k:-1]
                    starts[k:] = [len(details)] * (len(starts) - k)
                    break
            if any(path[:-1]) and not path[-1] and empty and axis == "row":
                continue
            if not path[-1] or (not single and not all(parents)):
                raise ValueError(f"Missing pivot label at {axis} {i + 1}. Inspect header_row and row_headers.")
            labels = (*parents, path[-1])
            identity = (groups.get(i, ""), *labels) if groups else labels
            if identity in seen:
                raise ValueError(f"Duplicate pivot {axis} labels at {i + 1}. Inspect cells.")
            seen.add(identity)
            sources = (i,)
            details.append(i)
            kind = "detail"
        result.append(Position(i, labels, kind, sources))
    if not details:
        raise ValueError(f"No detail positions on the pivot {axis} axis.")
    return result


def pivot_axes(
    grid: Grid, depth: int, width: int, strict: bool, boxes: list[list[Box | None]] | None, words: Rows
) -> tuple[list[str], list[Position], list[Position], dict[int, str]]:
    """Validate dimension paths without materializing a cross product or casting any values."""
    if depth < 1 or width < 1 or depth >= len(grid) or width >= len(grid[0]):
        raise ValueError("Pivot layout requires positive heading dimensions and at least one data cell.")
    if (len(grid) - depth) * (len(grid[0]) - width) * (depth + width) > 8 * MAX_ITEMS:
        raise ValueError("Expanded pivot exceeds the dimension limit. Read cells directly.")
    headings = [next((label(r[c]) for r in reversed(grid[:depth]) if label(r[c])), "") for c in range(width)]
    if not strict:
        defaults = ["row_group" if i == 1 else f"row_group_{i}" for i in range(1, width)] + ["row_label"]
        headings = [name or fallback for name, fallback in zip(headings, defaults, strict=True)]
    if not unambiguous(list(headings)):
        raise ValueError("Pivot row headings must be present and unique.")
    names = headers(list(headings))
    column_names = ["column_group" if i == 1 else f"column_group_{i}" for i in range(1, depth)] + ["column_label"]
    if set(names) & {*column_names, "value"}:
        raise ValueError("Pivot row heading conflicts with column_group, column_label or value.")
    groups = indented_groups(grid, boxes, words, depth) if width == 1 else {}
    grid = split_headings(grid, boxes, words, depth, width)
    standalone = standalone_columns(boxes, depth, width)
    rows = _axis(grid, width, depth, "row", groups)
    cols = _axis([list(col) for col in zip(*grid, strict=True)], depth, width, "column", standalone=standalone)
    # The same long header can be carried into many cells during expansion.
    label_size = sum(len(s) for row in rows for s in row.labels) * len(cols)
    label_size += sum(len(s) for col in cols for s in col.labels) * len(rows)
    if groups:
        label_size += sum(len(v) for v in groups.values()) * len(cols)
    if label_size > MAX_TEXT:
        raise ValueError("Expanded pivot labels exceed the text limit. Read cells directly.")
    return [*names, *column_names], rows, cols, groups


def recommend(grid: Grid, boxes: list[list[Box | None]] | None, words: Rows) -> dict[str, Any]:
    """Recommend a pivot only after the normal binder accepts both axes."""
    result = suggest(grid, boxes)
    if result["suggested_layout"] == "pivot":
        try:
            pivot_axes(grid, result["suggested_header_row"], result["suggested_row_headers"], False, boxes, words)
        except ValueError as error:
            result.update(
                suggested_layout="grid",
                suggested_header_row=0,
                suggested_row_headers=1,
                layout_reason=f"Inspect the raw grid. {error}",
            )
    return result


def pivot_table(
    grid: Grid,
    page: int,
    num: int,
    depth: int,
    width: int,
    *,
    totals: bool,
    raw: bool,
    check: bool,
    strict: bool,
    boxes: list[list[Box | None]] | None = None,
    words: Rows | None = None,
    missing: frozenset[str] = frozenset(),
    accounting: bool = False,
) -> pa.Table:
    """Unpivot nested headings on both axes, optionally checking both margins."""
    names, rows, cols, groups = pivot_axes(grid, depth, width, strict, boxes, words or [])
    if missing or accounting:
        grid = grid[:depth] + [r[:width] + [clean(v, missing, accounting) for v in r[width:]] for r in grid[depth:]]
    if check and all(p.kind == "detail" for p in rows + cols):
        raise ValueError("No pivot totals found to check. Inspect cells or omit sum_columns.")
    fields = [column(k, pa.int32(), f"One-based physical {k[1:]}.") for k in ("_page", "_table", "_row", "_col")]
    fields.extend(column(k, pa.string(), "Detail, subtotal or grand_total.") for k in ("_row_type", "_column_type"))
    if groups:
        fields.append(column("_row_group", pa.string(), "Printed caption above indented rows."))
    fields.extend(column(k, pa.string(), "Printed pivot dimension label.") for k in names)
    if check:
        fields.extend(audit_fields(["value"]))
    data: dict[str, list[Any]] = {f.name: [] for f in fields}
    values: list[str | None] = []
    for row in rows:
        for col in cols:
            summary = row.kind != "detail" or col.kind != "detail"
            cell = grid[row.index][col.index]
            status = computed = count = None
            if check and summary:
                count = len(row.sources) * len(col.sources)
                status, computed = compare(cell, (grid[r][c] for r in row.sources for c in col.sources))
                require_match(status, f"row {row.index + 1}, column {col.index + 1}", strict=strict, totals=totals)
            if summary and not totals:
                continue
            record: tuple[Any, ...] = (
                page,
                num,
                row.index + 1,
                col.index + 1,
                row.kind,
                col.kind,
                *((groups.get(row.index),) if groups else ()),
                *row.labels,
                *col.labels,
            )
            if check:
                record += (status, count, computed)
            for key, item in zip(data, record, strict=True):
                data[key].append(None if item == "" else item)
            values.append(cell)
    kind, typed = ("VARCHAR", values) if raw else infer("value", [ungroup(v) for v in values])
    fields.append(column("value", arrow_type(kind), "Value at the original row and column."))
    data["value"] = values if raw else typed
    return pa.Table.from_pydict(data, schema=pa.schema(fields))
