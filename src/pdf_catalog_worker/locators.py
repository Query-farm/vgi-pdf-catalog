"""Select detected PDF grids by label or a small, explicit set of XPath-style paths."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Annotated, ClassVar

import pyarrow as pa
from vgi.arguments import Arg
from vgi.metadata import FunctionExample
from vgi.table_function import (
    OutputCollector,
    ProcessParams,
    TableFunctionGenerator,
    bind_fixed_schema,
    init_single_worker,
)
from vgi_rpc import ArrowSerializableDataclass

from .datasets import GridKey, Rows
from .document import Document, document
from .labels import matching_labels
from .layouts import HINTS
from .meta import column, tags
from .structure import SCOPE, descendants

# A path describes the catalog's physical inventory, independent of any PDF tag tree.
_ROOT = re.compile(r"(?:(?:/document/|//|/)page\[([1-9][0-9]{0,8})\]/|//)table(?:\[([1-9][0-9]{0,8})\])?")
_NUMBER = re.compile(r"\[\s*@(page|table_no)\s*=\s*([1-9][0-9]{0,8})\s*\]")
_STRING = r"""(?:"([^"]+)"|'([^']+)')"""
_EQUALS = re.compile(r"\[\s*(@label|@name|column/@name)\s*=\s*" + _STRING + r"\s*\]")
_CONTAINS = re.compile(r"\[\s*contains\(\s*@(label|name)\s*,\s*" + _STRING + r"\s*\)\s*\]")
_INVALID = 'Invalid table path. Try /document/page[3]/table[1] or //table[contains(@label,"wages")].'


def match_tables(doc: Document, selector: str, page: int = 0, *, prefer_exact: bool = False) -> Rows:
    """Return matching inventory rows in page order. Only the documented grammar is accepted."""
    query = selector.strip()
    grids = [g for g in doc.rows["tables"] if not page or g["page"] == page]
    if not query.startswith("/"):
        return matching_labels(grids, query, prefer_exact=prefer_exact)
    if scope := SCOPE.match(query):
        ids = descendants(doc.rows, scope[1] or scope[2])
        grids = [g for g in grids if g["section_id"] in ids]
        tail = query[scope.end() :]
        if pos := re.fullmatch(r"//table\[([1-9]\d{0,7})\]", tail):
            return grids[int(pos[1]) - 1 : int(pos[1])]
        if not tail.startswith("//table"):
            raise ValueError(_INVALID)
        query = tail
    root = _ROOT.match(query)
    if not root:
        raise ValueError(_INVALID)
    for key, value in zip(("page", "table_no"), root.groups(), strict=True):
        if value:
            grids = [g for g in grids if g[key] == int(value)]
    offset = root.end()
    while offset < len(query):
        if number := _NUMBER.match(query, offset):
            key, value = number.groups()
            grids = [g for g in grids if g[key] == int(value)]
            offset = number.end()
        elif equals := _EQUALS.match(query, offset):
            field, double, single = equals.groups()
            needle = (double or single).casefold()
            if field == "column/@name":
                grids = [g for g in grids if needle in doc.grids[g["page"], g["table_no"]]]
            else:
                grids = [g for g in grids if g["label"] and g["label"].casefold() == needle]
            offset = equals.end()
        elif contains := _CONTAINS.match(query, offset):
            _, double, single = contains.groups()
            needle = (double or single).casefold()
            grids = [g for g in grids if g["label"] and needle in g["label"].casefold()]
            offset = contains.end()
        else:
            raise ValueError(_INVALID)
    return grids


def locate(doc: Document, selector: str, page: int = 0, *, stitch: bool = False) -> GridKey:
    """Require exactly one result before binding a typed SQL relation."""
    matches = match_tables(doc, selector, page, prefer_exact=True)
    if not matches:
        raise ValueError("No matching table. Check label and locator in tables or use find_tables().")
    if stitch and len(roots := {g["root"] for g in matches}) == 1:
        page, num = next(iter(roots))
        return page, num
    if len(matches) > 1:
        paths = ", ".join(g["locator"] for g in matches[:4])
        raise ValueError(
            f"Ambiguous table selector ({len(matches)} matches). Use find_tables() or specify a path such as {paths}"
        )
    return matches[0]["page"], matches[0]["table_no"]


@dataclass(frozen=True, kw_only=True)
class FindArgs:
    """List candidates without assuming they have the same columns."""

    selector: Annotated[str, Arg(0, doc="Whole words from a label or a table path. Use //table to list all grids.")]
    page: Annotated[
        int, Arg("page", default=0, ge=0, doc="Restrict matches to this physical page. Zero means all pages.")
    ]


@dataclass(kw_only=True)
class FindCursor(ArrowSerializableDataclass):
    """Offset into the matching inventory rows."""

    offset: int = 0


_FIELDS = [
    ("page", "INTEGER", "One-based physical page number."),
    ("table_no", "INTEGER", "One-based table number within this page."),
    ("label", "VARCHAR", "Title, caption or heading of the grid, when available."),
    ("label_source", "VARCHAR", "How this label was obtained, if present."),
    ("locator", "VARCHAR", "Unambiguous path for read_table within this document."),
    ("extracted_name", "VARCHAR", "Corresponding table in the extracted schema."),
    ("row_count", "INTEGER", "Number of source rows including the header."),
    ("column_count", "INTEGER", "Number of source columns."),
    ("viewer_url", "VARCHAR", "Open the PDF at this page and table rectangle. NULL for the built-in sample."),
    *HINTS,
]
_QUERY = "SELECT page, locator FROM pdf_extractor.main.find_tables('sales') ORDER BY page, table_no"
_DESCRIPTION = (
    "List all grids matching a label phrase or XPath-style path. Inspect locator and pass one path to read_table. "
    'Use //table for every grid, //table[column/@name="units"] to filter by SQL column, '
    'or //table[contains(@label,"sales")] to match part of a label.'
)


@init_single_worker
@bind_fixed_schema
class FindTables(TableFunctionGenerator[FindArgs, FindCursor]):
    """Discover every matching table with its label and physical path."""

    FIXED_SCHEMA: ClassVar[pa.Schema] = pa.schema(
        [column(name, pa.int32() if kind == "INTEGER" else pa.string(), desc) for name, kind, desc in _FIELDS]
    )

    class Meta:
        """Publish a reproducible lookup on both pages of the packaged report."""

        name = "find_tables"
        description = _DESCRIPTION
        tags = {
            **tags("Find tables by label or path", _DESCRIPTION, _QUERY),
            "vgi.result_columns_schema": json.dumps([{"name": n, "type": t, "description": d} for n, t, d in _FIELDS]),
            "vgi.executable_examples": json.dumps(
                [
                    {
                        "description": "Find both sales tables",
                        "sql": _QUERY,
                        "expected_result": [[1, "/document/page[1]/table[1]"], [2, "/document/page[2]/table[1]"]],
                    }
                ]
            ),
        }
        examples = [FunctionExample(sql=_QUERY, description="Find both sales tables")]

    @classmethod
    def initial_state(cls, params: ProcessParams[FindArgs]) -> FindCursor:
        """Start at the first match."""
        return FindCursor()

    @classmethod
    def process(cls, params: ProcessParams[FindArgs], state: FindCursor, out: OutputCollector) -> None:
        """Return inventory rows without reading or combining individual table bodies."""
        if not params.attach_opaque_data:
            raise ValueError("Missing PDF attachment")
        matches = match_tables(document(params.attach_opaque_data), params.args.selector, params.args.page)
        chunk = matches[state.offset : state.offset + 1024]
        if not chunk:
            out.finish()
            return
        out.emit(pa.RecordBatch.from_pylist(chunk, schema=params.output_schema))
        state.offset += len(chunk)
