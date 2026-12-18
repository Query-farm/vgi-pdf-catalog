"""Public VGI schemas and accessors for evidence and interpretation."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Annotated, Any, ClassVar

import pyarrow as pa
from vgi.arguments import Arg
from vgi.function import Function
from vgi.metadata import FunctionExample
from vgi.scalar_function import BindParameters, BindResult, ScalarFunctionGenerator
from vgi.table_function import (
    OutputCollector,
    ProcessParams,
    TableFunctionGenerator,
    bind_fixed_schema,
    init_single_worker,
)
from vgi_rpc import ArrowSerializableDataclass

from .analysis import STATEMENTS
from .citations import VIEWER
from .document import document
from .locators import locate
from .meta import BOX_EDGES, column, tags
from .structure import descendants, select_elements

INT = pa.int32()
TEXT = pa.string()
PAGE = column("page", INT, "One-based physical page.")
NUM = column("table_no", INT, "Grid number on the page, when known.")
LINE = column("line_no", INT, "First source line on this page.")
BOX = [column(n, pa.float64(), d + " edge in PDF points from the top left.") for n, d in BOX_EDGES.items()]
ELEMENT = column("element_id", INT, "Document element identifier in reading order.")
SECTION = column("section_id", INT, "Identifier of the enclosing section.")
CONF = column("confidence", TEXT, "Rule-based evidence level: high, medium or low.")
SOURCE = column("source", TEXT, "Evidence used to identify this item.")
SCALE = column("scale", INT, "Multiplier for printed amounts before normalization.")
LOGICAL = column("logical_locator", TEXT, "Physical locator of the first grid in this continuation group.")
PROFILES = [
    column("semantic_type", TEXT, "Inferred meaning or mixed when inconsistent."),
    column("unit", TEXT, "Printed or inferred unit, when unambiguous."),
    SCALE,
]
FIELDS = {
    "sections": [
        SECTION,
        column("parent_id", INT, "Parent section identifier."),
        ELEMENT,
        column("title", TEXT, "Section heading or outline title."),
        column("level", INT, "One-based heading depth."),
        column("start_page", INT, "First page of the section."),
        column("end_page", INT, "Last page including subsections."),
        SOURCE,
        CONF,
    ],
    "elements": [
        ELEMENT,
        column("parent_id", INT, "Parent element identifier."),
        SECTION,
        column("element_type", TEXT, "Structural role such as paragraph or table."),
        PAGE,
        LINE,
        column("last_line", INT, "Last line of this element."),
        NUM,
        column("label", TEXT, "Heading or caption if available."),
        column("text", TEXT, "Original or joined text."),
        SOURCE,
        CONF,
        *BOX,
    ],
    "fields": [
        PAGE,
        LINE,
        column("name", TEXT, "Printed label or hierarchical widget name."),
        column("value", TEXT, "Original value before SQL casts."),
        column("inferred_type", TEXT, "Value type suggested by format and label."),
        SOURCE,
        CONF,
        *BOX,
    ],
    "footnotes": [
        ELEMENT,
        PAGE,
        LINE,
        NUM,
        column("row_no", INT, "Row containing a matched marker."),
        column("col_no", INT, "Column containing a matched marker."),
        column("marker", TEXT, "Visible reference symbol."),
        column("note_type", TEXT, "Source attribution or note."),
        column("text", TEXT, "Printed note text."),
        SOURCE,
        CONF,
        *BOX,
    ],
    "row_roles": [
        PAGE,
        NUM,
        column("row_no", INT, "One-based physical grid row."),
        column("row_type", TEXT, "Header, detail, heading, subtotal, grand_total, footnote or blank."),
        LOGICAL,
    ],
    "extraction_issues": [
        PAGE,
        NUM,
        ELEMENT,
        column("issue", TEXT, "Rule that flagged this item."),
        column("severity", TEXT, "Review priority, warning or info."),
        column("evidence", TEXT, "Observation behind the warning."),
        CONF,
    ],
}
for relation in ("fields", "elements", "footnotes"):
    FIELDS[relation].append(VIEWER)
FINANCE = {
    name: [
        column("reporting_period", TEXT, "Year or period printed in the statement."),
        column("currency", TEXT, "Reported currency when known."),
        SCALE,
        PAGE,
        NUM,
        column("locator", TEXT, "Physical source grid."),
        *[
            column(key, pa.decimal128(38, 6), "Printed " + key.replace("_", " ") + " before applying scale.")
            for key in metrics
        ],
        VIEWER,
        *[
            column(key + "_url", TEXT, "Source cell for " + key.replace("_", " ") + " before scaling.")
            for key in metrics
        ],
    ]
    for name, (_, metrics) in STATEMENTS.items()
}
EXAMPLES = {
    "sections": (
        "List detected section headings with page ranges.",
        "SELECT title,start_page,end_page FROM pdf_extractor.main.sections ORDER BY section_id",
    ),
    "elements": (
        "Read headings and their source pages in document order.",
        "SELECT page,label FROM pdf_extractor.main.elements WHERE element_type='heading' ORDER BY element_id",
    ),
    "fields": (
        "Inspect named fields before casting values.",
        "SELECT page,name,value FROM pdf_extractor.main.fields ORDER BY page,name",
    ),
    "footnotes": (
        "Check notes attached to source grids.",
        "SELECT page,table_no,text FROM pdf_extractor.main.footnotes ORDER BY element_id",
    ),
    "row_roles": (
        "Check the number of detail rows before summing a measure.",
        "SELECT count(*) FROM pdf_extractor.main.row_roles WHERE row_type='detail'",
    ),
    "extraction_issues": (
        "Verify that the example has zero extraction warnings.",
        "SELECT count(*)=0 AS no_warnings FROM pdf_extractor.main.extraction_issues WHERE severity='warning'",
    ),
}


@dataclass(frozen=True, kw_only=True)
class LookupArgs:
    """Select content by a literal title, supported path or table label."""

    selector: Annotated[str, Arg(0, doc="Section title, element path or table selector appropriate to the function.")]


@dataclass(kw_only=True)
class Offset(ArrowSerializableDataclass):
    """Resume a bounded scan over matching rows."""

    offset: int = 0


def lookup_function(
    sql_name: str, relation: str, description: str, argument: str, expected: int
) -> type[TableFunctionGenerator[LookupArgs, Offset]]:
    """Register a fixed-schema lookup over the same rows exposed by a relation."""
    schema = pa.schema(FIELDS[relation])
    query = f"SELECT count(*) FROM pdf_extractor.main.{sql_name}('{argument}')"
    types: dict[pa.DataType, str] = {INT: "INTEGER", TEXT: "VARCHAR", pa.float64(): "DOUBLE"}
    docs = [
        {"name": f.name, "type": types[f.type], "description": (f.metadata or {})[b"comment"].decode()} for f in schema
    ]
    summary = description

    @init_single_worker
    @bind_fixed_schema
    class Lookup(TableFunctionGenerator[LookupArgs, Offset]):
        """Expose one subset of the document with source coordinates."""

        FIXED_SCHEMA: ClassVar[pa.Schema] = schema

        class Meta:
            """Publish SQL discovery examples."""

            name = sql_name
            description = summary
            tags = {
                **tags(sql_name.replace("_", " ").title(), summary, query),
                "vgi.result_columns_schema": json.dumps(docs),
                "vgi.executable_examples": json.dumps(
                    [{"description": summary, "sql": query, "expected_result": [[expected]]}]
                ),
            }
            examples = [FunctionExample(sql=query, description=summary)]

        @classmethod
        def initial_state(cls, params: ProcessParams[LookupArgs]) -> Offset:
            """Start at the first matching row."""
            return Offset()

        @classmethod
        def process(cls, params: ProcessParams[LookupArgs], state: Offset, out: OutputCollector) -> None:
            """Resolve each lookup inside its own attachment."""
            if not params.attach_opaque_data:
                raise ValueError("Missing PDF attachment")
            doc = document(params.attach_opaque_data)
            query = params.args.selector.strip()
            if sql_name == "select_elements":
                matches = select_elements(doc.rows, query)
            elif sql_name == "read_section":
                ids = descendants(doc.rows, query, unique=True)
                matches = [e for e in doc.rows["elements"] if e.get("section_id") in ids and e.get("text")]
            else:
                key = locate(doc, query)
                matches = [n for n in doc.rows["footnotes"] if (n["page"], n["table_no"]) == key]
            chunk = matches[state.offset : state.offset + 1024]
            if not chunk:
                out.finish()
                return
            out.emit(pa.RecordBatch.from_pylist(doc.citations.batch(chunk), schema=schema))
            state.offset += len(chunk)

    return Lookup


@dataclass(kw_only=True)
class FieldValues(ArrowSerializableDataclass):
    """Carry only field values from the bound attachment into scalar execution."""

    payload: str


_FIELD_QUERY = "SELECT pdf_extractor.main.field('Report type') AS report_type"
_FIELD_DESC = (
    "Return a named field as text. Missing names yield NULL. Conflicting values require filtering fields by page."
)


class Field(ScalarFunctionGenerator):
    """Look up an unambiguous printed or embedded form value."""

    class Meta:
        """Describe the scalar lookup."""

        name = "field"
        description = _FIELD_DESC
        tags = {
            **tags("Read a named field", _FIELD_DESC, _FIELD_QUERY),
            "vgi.executable_examples": json.dumps(
                [{"description": _FIELD_DESC, "sql": _FIELD_QUERY, "expected_result": [["Fictional sales example"]]}]
            ),
        }
        examples = [FunctionExample(sql=_FIELD_QUERY, description=_FIELD_DESC)]

    _compute_params: ClassVar[dict[str, Arg[Any]]] = {
        "name": Arg(0, arrow_type=TEXT, doc="Case-insensitive field name.")
    }
    _const_params: ClassVar[dict[str, Arg[Any]]] = {}

    @classmethod
    def output_type(cls, params: BindParameters) -> pa.DataType:
        """Keep field values textual to preserve identifiers."""
        return TEXT

    @classmethod
    def catalog_output_schema(cls) -> pa.Schema:
        """Declare a static text result."""
        return pa.schema([pa.field("result", TEXT)])

    @classmethod
    def on_bind(cls, params: BindParameters) -> BindResult:
        """Snapshot the small lookup dictionary for this attachment."""
        if not params.attach_opaque_data:
            raise ValueError("Missing PDF attachment")
        values: dict[str, list[str | None]] = {}
        for row in document(params.attach_opaque_data).rows["fields"]:
            bucket = values.setdefault(row["name"].casefold(), [])
            if len(bucket) < 2 and row["value"] not in bucket:
                bucket.append(row["value"])
        return BindResult(output_type=TEXT, opaque_data=FieldValues(payload=json.dumps(values)))

    @classmethod
    def process(cls, *, batch: pa.RecordBatch, init_call: Any, **kwargs: Any) -> pa.RecordBatch:
        """Fail on ambiguity instead of returning the first occurrence."""
        values = json.loads(FieldValues.deserialize_from_bytes(init_call.bind_opaque_data).payload)
        result = []
        for name in batch.column(0).to_pylist():
            bucket = values.get(name.strip().casefold() if name else "", [None])
            if len(bucket) > 1:
                raise ValueError("Ambiguous field. Filter fields by page and name.")
            result.append(bucket[0])
        return pa.RecordBatch.from_arrays([pa.array(result, type=TEXT)], names=["result"])


FUNCTIONS: list[type[Function]] = [
    lookup_function(
        "read_section", "elements", "Read a unique section and nested text by its full title.", "Orchard sales / Q1", 4
    ),
    lookup_function(
        "select_elements",
        "elements",
        "Find document elements using paths such as //heading or //figure.",
        "//heading",
        2,
    ),
    lookup_function("table_notes", "footnotes", "Find notes by a unique table label or physical locator.", "Q2", 1),
    Field,
]
