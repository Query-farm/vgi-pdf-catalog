"""Evidence for repeated sections, compound headings and advisory layout choices."""

from __future__ import annotations

import re
from bisect import bisect_left
from typing import Any

import pyarrow as pa

from .analysis import number, role
from .citations import Box
from .datasets import Rows, arrow_type, infer
from .document import MAX_TEXT, Grid, headers
from .meta import column
from .report import report_rows, ungroup
from .validation import unambiguous

HINTS = [
    ("suggested_layout", "VARCHAR", "Candidate read_table layout. Review the evidence in layout_reason."),
    ("suggested_header_row", "INTEGER", "Suggested last heading row for read_table. Zero keeps the raw grid."),
    ("suggested_row_headers", "INTEGER", "Suggested number of left-side dimensions for pivot layout."),
    ("section_count", "INTEGER", "Count of captioned blocks with identical printed headings."),
    ("layout_reason", "VARCHAR", "Layout evidence or a reason to inspect the original cells."),
]


def label(text: str | None) -> str:
    """Flatten whitespace for heading comparisons only."""
    return " ".join((text or "").split())


def sections(grid: Grid) -> list[int]:
    """Find caption rows followed by the same complete heading and at least one record."""
    if len(grid) < 6 or len(grid[0]) < 2:
        return []
    head = [label(v) for v in grid[1]]
    if not unambiguous(list(head)):
        return []
    starts: list[int] = []
    for i, line in enumerate(grid):
        if not any(label(v) for v in line):
            continue
        if not any(label(v) for v in line[1:]):
            if not label(line[0]) or i + 2 >= len(grid) or [label(v) for v in grid[i + 1]] != head:
                return []
            if starts and i - starts[-1] < 3:
                return []
            starts.append(i)
    return starts if len(starts) > 1 and starts[0] == 0 else []


def section_table(grid: Grid, page: int, num: int, raw: bool, missing: frozenset[str], accounting: bool) -> pa.Table:
    """Stack complete captioned blocks without renumbering the physical source rows."""
    starts = sections(grid)
    if not starts:
        raise ValueError("Sections require repeated caption and column heading pairs. Inspect cells or use grid.")
    indices: list[int] = []
    titles: list[str] = []
    ids: list[int] = []
    size = 0
    for n, start in enumerate(starts, 1):
        end = starts[n] if n < len(starts) else len(grid)
        caption = label(grid[start][0])
        for i in range(start + 2, end):
            if not any(label(v) for v in grid[i]):
                continue
            if grid[i] == grid[1]:
                raise ValueError(f"Repeated section header without a caption at row {i + 1}.")
            size += len(caption)
            if size > MAX_TEXT:
                raise ValueError("Expanded section titles exceed the text limit.")
            indices.append(i)
            titles.append(caption)
            ids.append(n)
        if not ids or ids[-1] != n:
            raise ValueError(f"Empty section at row {start + 1}.")
    fields = [column(k, pa.int32(), f"One-based source {k[1:]}.") for k in ("_page", "_table", "_row", "_section_no")]
    fields.append(column("_section", pa.string(), "Printed caption for this block of rows."))
    data: dict[str, list[Any]] = {
        "_page": [page] * len(ids),
        "_table": [num] * len(ids),
        "_row": [i + 1 for i in indices],
        "_section_no": ids,
        "_section": titles,
    }
    for c, name in enumerate(headers(grid[1])):
        original = [clean(grid[i][c], missing, accounting) for i in indices]
        kind, values = ("VARCHAR", original) if raw else infer(name, [ungroup(v) for v in original])
        data[name] = original if kind == "VARCHAR" else values
        fields.append(column(name, arrow_type(kind), f"Section column {c + 1}."))
    return pa.Table.from_pydict(data, schema=pa.schema(fields))


def _period(labels: list[str]) -> int:
    for width in range(1, len(labels) // 2 + 1):
        if len(labels) % width == 0 and labels == labels[:width] * (len(labels) // width):
            return width
    return 0


def split_headings(grid: Grid, boxes: list[list[Box | None]] | None, words: Rows, depth: int, width: int) -> Grid:
    """Recover several headings in one cell only with matching text, positions and repeated children."""
    if not boxes or depth < 2:
        return grid
    result = [r.copy() for r in grid[:depth]] + grid[depth:]
    ordered = sorted(words, key=lambda w: w["top"] + w["bottom"])
    centers = [(w["top"] + w["bottom"]) / 2 for w in ordered]
    for level in range(depth - 1):
        for left in range(width, len(grid[0])):
            box = boxes[level][left]
            text = label(grid[level][left])
            if not box or " " not in text:
                continue
            right = left + 1
            while right < len(grid[0]) and boxes[level][right] is None:
                right += 1
            leaves = [label(v) for v in grid[level + 1][left:right]]
            step = _period(leaves)
            if not step or not all(leaves):
                continue
            x0, top, x1, bottom = box
            tokens = sorted(
                (
                    w
                    for w in ordered[bisect_left(centers, top) : bisect_left(centers, bottom)]
                    if x0 <= (w["x0"] + w["x1"]) / 2 < x1 and top <= (w["top"] + w["bottom"]) / 2 < bottom
                ),
                key=lambda w: w["x0"],
            )
            if " ".join(w["text"] for w in tokens) != text:
                continue
            parts = []
            for c in range(left, right, step):
                first, last = boxes[level + 1][c], boxes[level + 1][c + step - 1]
                if not first or not last:
                    break
                a, b = first[0], last[2]
                inside = [w for w in tokens if a <= w["x0"] and w["x1"] <= b]
                if not inside or abs((inside[0]["x0"] + inside[-1]["x1"] - a - b) / 2) > 0.2 * (b - a):
                    break
                parts.append(" ".join(w["text"] for w in inside))
            if len(parts) == len(leaves) // step and len(set(parts)) == len(parts) and " ".join(parts) == text:
                for c, part in zip(range(left, right, step), parts, strict=True):
                    result[level][c] = part
    return result


def standalone_columns(boxes: list[list[Box | None]] | None, depth: int, width: int) -> set[int]:
    """Identify headings physically spanning every header row, with no parent group."""
    if not boxes or depth < 2 or depth >= len(boxes):
        return set()
    boundary = min((box[1] for box in boxes[depth] if box), default=float("inf"))
    return {
        i for i, box in enumerate(boxes[0]) if i >= width and box and box[3] >= boundary and boxes[depth - 1][i] is None
    }


def suggest(grid: Grid, boxes: list[list[Box | None]] | None = None) -> dict[str, Any]:
    """Describe likely SQL options without changing raw tables or running a model."""
    starts = sections(grid)

    def hint(layout: str, reason: str, depth: int = 1, width: int = 1) -> dict[str, Any]:
        return {
            "suggested_layout": layout,
            "suggested_header_row": depth,
            "suggested_row_headers": width,
            "section_count": len(starts),
            "layout_reason": reason,
        }

    if starts:
        return hint("sections", "Repeated captions followed by identical column headings.")
    # Only consider a parent that spans several adjacent columns. Stop at the
    # first complete leaf band, even when the body would make nicer headings.
    top = [label(v) for v in grid[0]]
    width = next((i for i in range(1, len(top) - 1) if top[i] and not top[i + 1]), 0)
    if width and len(grid) > 2:
        for depth in range(2, min(8, len(grid) - 1) + 1):
            leaves = [label(v) for v in grid[depth - 1]]
            if not any(leaves[width:]):
                break
            standalone = standalone_columns(boxes, depth, width)
            if not all(
                leaves[i] or i in standalone or role([top[i]], []) in ("subtotal", "grand_total")
                for i in range(width, len(top))
            ):
                if any(number(v) is not None for v in leaves[width:]):
                    break
                continue
            body = [r for r in grid[depth : depth + 6] if any(label(v) for v in r)]
            if not any(label(r[width - 1]) and any(label(v) for v in r[width:]) for r in body):
                break
            if any(label(r[0]) and not any(label(v) for v in r[1:]) and len(label(r[0]).split()) > 8 for r in body):
                break
            return hint(
                "pivot", "Spanning headings above column labels. Verify parent groups before summing.", depth, width
            )
    if not unambiguous(grid[0]):
        try:
            report_rows(grid, False)
        except ValueError:
            return hint("grid", "Incomplete or repeated headings. Inspect the original rows.", 0)
        return hint("report", "Stacked headings above consecutive labeled numeric records.")
    return hint("grid", "Distinct first-row headings. Check the original cells before aggregation.")


def markers(spec: str) -> frozenset[str]:
    """Read explicit literal missing markers. Preserve marker case and punctuation."""
    if not spec:
        return frozenset()
    values = frozenset(part.strip() for part in spec.split("|"))
    if "" in values or len(values) > 64 or any(len(v) > 128 for v in values):
        raise ValueError("Use up to 64 nonempty missing_values separated by |, each at most 128 characters.")
    return values


def clean(value: str | None, missing: frozenset[str], accounting: bool) -> str | None:
    """Normalize requested missing markers and unambiguous accounting negatives."""
    text = (value or "").strip()
    if text in missing:
        return None
    if accounting and text:
        if text[0] in ("△", "▲", "\u2212"):
            text = "-" + text[1:].strip()
        if re.fullmatch(r"(?:[+-]?\d[\d,.]*|\(\d[\d,.]*\))", text):
            return number(text) or value
    return value


def indented_groups(grid: Grid, boxes: list[list[Box | None]] | None, words: Rows, depth: int) -> dict[int, str]:
    """Mark captions only when the next printed row is indented. Stop at the original margin."""
    if not boxes or not any(label(r[0]) and not any(label(v) for v in r[1:]) for r in grid[depth:]):
        return {}

    ordered = sorted(words, key=lambda w: w["top"] + w["bottom"])
    centers = [(w["top"] + w["bottom"]) / 2 for w in ordered]
    starts: list[float | None] = []
    for line in boxes[depth : len(grid)]:
        box = line[0]
        if not box:
            starts.append(None)
            continue
        left, top, right, bottom = box
        local = ordered[bisect_left(centers, top) : bisect_left(centers, bottom)]
        starts.append(min((w["x0"] for w in local if left <= (w["x0"] + w["x1"]) / 2 < right), default=None))
    groups: dict[int, str] = {}
    margin: float | None = None
    title = ""
    for i, x in enumerate(starts):
        r = i + depth
        if x is None or margin is None or x <= margin + 2:
            margin = None
        if x is not None and i + 1 < len(starts) and label(grid[r][0]) and not any(label(v) for v in grid[r][1:]):
            following = starts[i + 1]
            if following is not None and following > x + 2 and any(label(v) for v in grid[r + 1][1:]):
                title = label(grid[r][0])
                margin = x
                groups[r] = ""
                continue
        if margin is not None:
            groups[r] = title
    return groups
