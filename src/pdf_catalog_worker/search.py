"""Literal, BM25 and local vector search of a PDF."""

from __future__ import annotations

import json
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

from .citations import VIEWER_DOC
from .datasets import Rows
from .document import document
from .meta import BOX_EDGES, column, tags
from .ranking import rank


@dataclass(frozen=True, kw_only=True)
class SearchArgs:
    """Match one literal phrase, optionally restricting the search to a page."""

    mode: Annotated[
        str,
        Arg(
            "mode",
            default="literal",
            choices=["literal", "ranked", "semantic"],
            doc="Literal lines, BM25 ranked passages, or local semantic embeddings.",
        ),
    ] = "literal"
    phrase: Annotated[str, Arg(0, doc="Nonempty text to find within one line. Matching ignores case.")]
    page: Annotated[int, Arg("page", default=0, ge=0, doc="One-based page number, or zero for all pages.")]
    context: Annotated[
        int, Arg("context", default=0, ge=0, le=10, doc="Extra lines on each side of a match, on the same page.")
    ]


@dataclass(kw_only=True)
class SearchCursor(ArrowSerializableDataclass):
    """Next source line to inspect."""

    offset: int = 0


_TYPES: dict[str, pa.DataType] = {"INTEGER": pa.int32(), "VARCHAR": pa.string(), "DOUBLE": pa.float64()}
_RESULTS = [
    ("page", "INTEGER", "One-based PDF page number."),
    ("line_no", "INTEGER", "One-based line number on the page, matching lines.line_no."),
    ("text", "VARCHAR", "The matching line, retaining original spelling."),
    ("excerpt", "VARCHAR", "Matching text and requested neighboring lines, separated by newlines."),
    ("score", "DOUBLE", "BM25 or cosine score. NULL for literal search."),
    ("section", "VARCHAR", "Enclosing section title when known."),
    ("paragraph", "VARCHAR", "Text of the containing passage."),
    ("element_id", "INTEGER", "Link to the originating element."),
    *(
        (name, "DOUBLE", edge + " edge of the matching line in points from the top left.")
        for name, edge in BOX_EDGES.items()
    ),
    ("viewer_url", "VARCHAR", VIEWER_DOC),
]
_QUERY = "SELECT page, line_no FROM pdf_extractor.main.search('returns') ORDER BY page, line_no"
_DESCRIPTION = "Find literal lines or rank passages by BM25 or local embeddings. Context stays on one page."


@init_single_worker
@bind_fixed_schema
class Search(TableFunctionGenerator[SearchArgs, SearchCursor]):
    """Return one row per matching line with page-local context."""

    FIXED_SCHEMA: ClassVar[pa.Schema] = pa.schema([column(name, _TYPES[kind], desc) for name, kind, desc in _RESULTS])

    class Meta:
        """Publish a deterministic example for the included report."""

        name = "search"
        description = _DESCRIPTION
        tags = {
            **tags("Search document lines", _DESCRIPTION, _QUERY),
            "vgi.result_columns_schema": json.dumps([{"name": n, "type": t, "description": d} for n, t, d in _RESULTS]),
            "vgi.executable_examples": json.dumps(
                [
                    {
                        "description": "Locate both returns notes in the sample report",
                        "sql": _QUERY,
                        "expected_result": [[1, 7], [2, 7]],
                    }
                ]
            ),
        }
        examples = [FunctionExample(sql=_QUERY, description="Locate the two returns notes in the report")]

    @classmethod
    def initial_state(cls, params: ProcessParams[SearchArgs]) -> SearchCursor:
        """Validate input before the first batch."""
        if not params.args.phrase.strip():
            raise ValueError("Enter a nonempty search phrase")
        return SearchCursor()

    @classmethod
    def process(cls, params: ProcessParams[SearchArgs], state: SearchCursor, out: OutputCollector) -> None:
        """Scan forward once. Never carry neighboring text across page boundaries."""
        if not params.attach_opaque_data:
            raise ValueError("Missing PDF attachment")
        doc = document(params.attach_opaque_data)
        if params.args.mode != "literal":
            matches = rank(
                params.attach_opaque_data, params.args.phrase, params.args.mode, params.args.page, params.args.context
            )
            chunk = matches[state.offset : state.offset + 512]
            if not chunk:
                out.finish()
                return
            out.emit(pa.RecordBatch.from_pylist(doc.citations.batch(chunk), schema=params.output_schema))
            state.offset += len(chunk)
            return
        rows = doc.rows
        lines = rows["lines"]
        phrase = params.args.phrase.casefold()
        radius = params.args.context
        hits: Rows = []
        while state.offset < len(lines) and len(hits) < 512:
            i = state.offset
            state.offset += 1
            line = lines[i]
            if params.args.page and params.args.page != line["page"]:
                continue
            if phrase not in line["text"].casefold():
                continue
            excerpt = "\n".join(
                x["text"] for x in lines[max(0, i - radius) : i + radius + 1] if x["page"] == line["page"]
            )
            sid = line.get("section_id")
            elem = line.get("element_id")
            hits.append(
                {
                    **line,
                    "excerpt": excerpt,
                    "section": rows["sections"][sid - 1]["title"] if sid else None,
                    "paragraph": (rows["elements"][elem - 1]["text"] or line["text"]) if elem else line["text"],
                }
            )
        if hits:
            out.emit(pa.RecordBatch.from_pylist(doc.citations.batch(hits), schema=params.output_schema))
        else:
            out.finish()
