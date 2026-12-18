"""Build viewer links only from the attached PDF's evidence, never from a model's prose."""

from __future__ import annotations

import math
from functools import cached_property
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import quote

import pyarrow as pa
from vgi.arguments import Arg

from .datasets import Rows
from .meta import column

if TYPE_CHECKING:
    from .document import Document

type Box = tuple[float, float, float, float]
type Row = dict[str, Any]

VIEWER_DOC = "Link to source text, region or physical page. NULL when no document URL is available."
VIEWER = column("viewer_url", pa.string(), VIEWER_DOC)
CELL_LINK = column("_cell_url", pa.string(), "Original pivot cell in the PDF viewer.")
LINK_FIELDS = [
    column("_row_url", pa.string(), "Original printed row, or the physical page if unverified."),
    column("_table_url", pa.string(), "Original physical table, or the page if there is no verified grid."),
]
LINK_ARG: Arg[bool] = Arg(
    "include_links", default=False, doc="Append _row_url and _table_url. Links can contain printed text."
)


def region(bounds: Box | None, cropbox: Box) -> str:
    """Round the visible area outwards in PDF points from the top left."""
    if not bounds:
        return ""
    x0, top, x1, bottom = bounds
    left, upper, right, lower = cropbox
    x = math.floor(max(x0 - left, 0))
    y = math.floor(max(top - upper, 0))
    width = math.ceil(min(x1, right) - left) - x
    height = math.ceil(min(bottom, lower) - upper) - y
    if width <= 0 or height <= 0:
        return ""
    return f"&viewrect={x},{y},{width},{height}"


def _encode(text: str) -> str:
    return quote(text, safe="").replace("-", "%2D").replace("~", "%7E")


class Citations:
    """Reuse page text and source coordinates for one immutable attachment."""

    def __init__(self, doc: Document) -> None:
        """Reuse source grids without duplicating their contents."""
        self.source = doc.source_url
        self.pages = doc.rows["pages"]
        self.tables = {(g["page"], g["table_no"]): g for g in doc.rows["tables"]}
        self.matrices = doc.matrices

    @cached_property
    def _index(self) -> tuple[dict[int, list[str]], dict[str, list[tuple[int, int]]]]:
        """Index embedded words once, bounding lookups even on pages full of repeated numbers."""
        words = {}
        positions: dict[str, list[tuple[int, int]]] = {}
        for page in self.pages:
            if page["text_source"] != "embedded":
                continue
            number = page["page"]
            words[number] = tokens = page["text"].casefold().split()
            for i, token in enumerate(tokens):
                offsets = positions.setdefault(token, [])
                if len(offsets) <= 32:
                    offsets.append((number, i))
        return words, positions

    def _directive(self, page: int, text: str, encoded: str) -> str | None:
        """Search only for verified text. Disambiguate a repeated value using its immediate neighbors."""
        pages, positions = self._index
        words = text.casefold().split()
        pivot = min(range(len(words)), key=lambda i: len(positions.get(words[i], [])))
        offsets = positions.get(words[pivot], [])
        if len(offsets) > 32:
            return None
        matches = [
            (p, i - pivot) for p, i in offsets if i >= pivot and pages[p][i - pivot : i - pivot + len(words)] == words
        ]
        here = [i for p, i in matches if p == page]
        if len(here) != 1:
            return None
        if len(matches) == 1:
            return encoded

        def context(p: int, i: int) -> tuple[str, str]:
            end = i + len(words)
            return pages[p][i - 1] if i else "", pages[p][end] if end < len(pages[p]) else ""

        before, after = context(page, here[0])
        if not before or not after or len(before) + len(after) > 64:
            return None
        if any(context(p, i) == (before, after) for p, i in matches if p != page):
            return None
        return f"{_encode(before)}-,{encoded},-{_encode(after)}"

    def link(self, page: int | None, text: str | None = None, box: Box | None = None) -> str | None:
        """Prefer a verifiable text highlight, then a region, then a physical page."""
        if not self.source or not page:
            return None
        base = f"{self.source}#page={page}"
        info = self.pages[page - 1]
        rect = region(box, info["_cropbox"])
        if not text or len(text) > 512 or info["text_source"] != "embedded" or not rect:
            return base + rect
        phrase = " ".join(text.split())
        if not phrase or not any(c.isalnum() for c in phrase):
            return base + rect
        encoded = _encode(phrase)
        if len(encoded) <= 768 and (directive := self._directive(page, phrase, encoded)):
            # PDF.js uses search/phrase. Chromium uses the trailing text fragment.
            return f"{base}&search={encoded}&phrase=true{rect}:~:text={directive}"
        return base + rect

    def cell(self, page: int, num: int, row: int, col: int) -> str | None:
        """Cite a physical cell, preserving printed numbers and punctuation."""
        boxes = self.tables[page, num]["_boxes"]
        box = boxes[row - 1][col - 1] if boxes else None
        return self.link(page, self.matrices[page, num][row - 1][col - 1], box)

    def row_links(self, page: int, num: int | None, row: int, verified: bool = True) -> tuple[str | None, str | None]:
        """Resolve physical rows after filtering, stitching, or report heading reconstruction."""
        if not self.source or not verified or not num or (page, num) not in self.tables:
            url = self.link(page)
            return url, url
        grid = self.tables[page, num]
        boxes = grid["_boxes"]
        row_box = None
        if boxes:
            bounds = [b for b in boxes[row - 1] if b]
            if bounds:
                row_box = (
                    min(b[0] for b in bounds),
                    min(b[1] for b in bounds),
                    max(b[2] for b in bounds),
                    max(b[3] for b in bounds),
                )
        text = " ".join(x for x in self.matrices[page, num][row - 1] if x)
        return self.link(page, text, row_box), grid["viewer_url"]

    def cite(self, item: Row) -> Row:
        """Return a copy without mutating shared inventory or provider results."""
        page = item.get("page")
        if "_metric_cells" in item:
            grid = self.tables[item["page"], item["table_no"]]
            metrics = {
                k + "_url": self.cell(item["page"], item["table_no"], r, c)
                for k, (r, c) in item["_metric_cells"].items()
            }
            return {**item, **metrics, "viewer_url": grid["viewer_url"]}
        if "col_no" in item and "column_name" in item:
            url = self.cell(item["page"], item["table_no"], item["row_no"], item["col_no"])
        elif item.get("element_type") == "table":
            url = self.tables[page, item["table_no"]]["viewer_url"]
        elif item.get("status") not in (None, "matched", "quoted", "exact"):
            url = self.link(page)
        else:
            coords = [item.get(k) for k in ("x0", "top", "x1", "bottom")]
            box = cast(Box, tuple(coords)) if None not in coords else None
            text = item.get("text") or item.get("evidence") or item.get("value")
            if item.get("source") == "acroform":
                # Widget values need not occur in the printed text layer.
                text = None
            url = self.link(page, text, box)
        return {**item, "viewer_url": url}

    def batch(self, rows: Rows) -> Rows:
        """Cite a bounded Arrow output batch."""
        return [self.cite(item) for item in rows] if self.source else rows


def link_schema(schema: pa.Schema, enabled: bool, *, pivot: bool = False) -> pa.Schema:
    """Keep default table projections unchanged and append link columns on request."""
    extras = [*LINK_FIELDS, CELL_LINK] if pivot else LINK_FIELDS
    return pa.schema([*schema, *extras]) if enabled else schema


def data_schema(schema: pa.Schema, enabled: bool, *, pivot: bool = False) -> pa.Schema:
    """Separate optional citation columns before casting source values."""
    return pa.schema(list(schema)[: -len(LINK_FIELDS) - int(pivot)]) if enabled else schema


def link_batch(doc: Document, batch: pa.RecordBatch, *, inferred: bool = False, pivot: bool = False) -> pa.RecordBatch:
    """Resolve at most one batch, using original row numbers even for stitched grids."""
    pages = cast(list[int], batch.column("_page").to_pylist())
    numbers: list[int | None] = batch.column("_table").to_pylist()
    rows = cast(list[int], batch.column("_row").to_pylist())
    states = batch.column("_validation").to_pylist() if "_validation" in batch.schema.names else ["native"] * len(batch)
    links = [
        doc.citations.row_links(page, num, row, not inferred and status in ("native", "matched"))
        for page, num, row, status in zip(pages, numbers, rows, states, strict=True)
    ]
    for index, field in enumerate(LINK_FIELDS):
        batch = batch.append_column(field, pa.array([pair[index] for pair in links], type=field.type))
    if pivot:
        cols = cast(list[int], batch.column("_col").to_pylist())
        cells = [
            doc.citations.cell(page, num, row, col) if num else None
            for page, num, row, col in zip(pages, numbers, rows, cols, strict=True)
        ]
        batch = batch.append_column(CELL_LINK, pa.array(cells, type=CELL_LINK.type))
    return batch
