"""A local, read-only VGI catalog per PDF. Network transports serve only the packaged example."""

from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any

import pyarrow as pa
from vgi import Worker
from vgi.arguments import AnyArrowValue, Arg, Arguments
from vgi.catalog import (
    AttachOpaqueData,
    Catalog,
    CatalogAttachResult,
    ReadOnlyCatalogInterface,
    ScanFunctionResult,
    Schema,
    SchemaInfo,
    SchemaObjectType,
    Table,
    TableInfo,
    TransactionOpaqueData,
)
from vgi.catalog.attach_option import AttachOption, extract_attach_option_specs
from vgi.catalog.catalog_interface import scan_arguments_from
from vgi.invocation import BindResponse
from vgi.schema_path import SchemaPath
from vgi.table_function import (
    BindParams,
    OutputCollector,
    ProcessParams,
    TableFunctionGenerator,
    init_single_worker,
)
from vgi_rpc import ArrowSerializableDataclass

from .citations import VIEWER
from .datasets import Layout, arrow_type
from .document import SAMPLE, Options, document, extracted_name, snapshot
from .extraction import ExtractFields
from .features import ELEMENT, EXAMPLES, FIELDS, FINANCE, FUNCTIONS, LOGICAL, PROFILES, SECTION
from .layouts import HINTS
from .locators import FindTables
from .meta import BOX_EDGES, CATALOG_TAGS, DESCRIPTION, SCHEMA_TAGS, column, tags
from .read_records import SUPPORT, Plan, ReadRecords, discovered_schema, native, record_types
from .read_table import ReadArgs, ReadByName, ReadTable, grid_schema
from .records import discovered
from .search import Search
from .structured import ExtractData

_INT = pa.int32()
_TEXT = pa.string()
_FLOAT = pa.float64()
_PAGE = column("page", _INT, "One-based page number in the PDF.")
_NUM = column("table_no", _INT, "One-based table number on this page.")
_BOX = [column(name, _FLOAT, desc + " edge in points from the top left.") for name, desc in BOX_EDGES.items()]
_FIELDS = {
    "document": [
        column("title", _TEXT, "Embedded title, if present."),
        column("author", _TEXT, "Embedded author, if present."),
        column("page_count", _INT, "Total pages in the PDF."),
        column("word_count", _INT, "Number of extracted words."),
        column("line_count", _INT, "Number of extracted text lines."),
        column("table_count", _INT, "Number of nonempty source grids."),
        column("dataset_count", _INT, "Number of distinct typed tables built from the grids."),
        column("link_count", _INT, "Number of URI annotations."),
        column("pages_without_text", _INT, "Pages with no extracted text, including blank pages."),
        column("sha256", _TEXT, "SHA-256 digest of the file bytes, encoded as hexadecimal."),
    ],
    "lines": [
        _PAGE,
        column("line_no", _INT, "One-based line position within the page."),
        column("text", _TEXT, "Text extracted for this line."),
        *_BOX,
    ],
    "links": [
        _PAGE,
        column("link_no", _INT, "One-based URI annotation position on the page."),
        column("uri", _TEXT, "Link target as embedded, never fetched."),
        *_BOX,
    ],
    "columns": [
        column("data_table", _TEXT, "Name of the combined relation."),
        column("col_no", _INT, "One-based column number in the source grid."),
        column("heading", _TEXT, "Heading from the first grid in this group."),
        column("column_name", _TEXT, "SQL column identifier."),
        column("data_type", _TEXT, "SQL type inferred across all nonblank values."),
        column("row_count", _INT, "Data rows across all matching grids, excluding headers."),
        column("null_count", _INT, "Number of missing or blank values in this column."),
    ],
    "pages": [
        _PAGE,
        column("text", _TEXT, "Available text in reading order, including OCR when enabled."),
        column("text_source", _TEXT, "Origin of page text: embedded, ocr or none."),
        column("has_embedded_text", pa.bool_(), "Whether the PDF had text before OCR."),
        column("width", _FLOAT, "Page width in points."),
        column("height", _FLOAT, "Page height in points."),
        column("rotation", _INT, "Page rotation in degrees."),
        column("has_text", pa.bool_(), "Whether extracted text contains a non-space character."),
    ],
    "words": [
        _PAGE,
        column("word_no", _INT, "Position in extraction order starting at one."),
        column("text", _TEXT, "Word as printed."),
        *_BOX,
    ],
    "tables": [
        _PAGE,
        _NUM,
        column("table_name", _TEXT, "SQL table for the grid using the first row as headings."),
        column("row_count", _INT, "Number of rows including headings."),
        column("column_count", _INT, "Number of columns."),
        column("data_table", _TEXT, "Typed table containing this grid and others with the same headings."),
        column("extracted_name", _TEXT, "Typed table in the extracted schema for this grid."),
        *_BOX,
        column("label", _TEXT, "Optional table title, caption or nearby heading. Use with read_table(page, label)."),
        column(
            "label_source",
            _TEXT,
            "Origin of the label. Tagged title, tagged caption, printed caption or nearby heading.",
        ),
        column("locator", _TEXT, "Path to this grid for read_table(locator) in the current document."),
    ],
    "cells": [
        _PAGE,
        _NUM,
        column("row_no", _INT, "One-based row, including the first row."),
        column("col_no", _INT, "One-based column from the left."),
        column("column_name", _TEXT, "Normalized name from the first row."),
        column("value", _TEXT, "Original cell text, or NULL for a missing cell."),
    ],
    "metadata": [
        column("property", _TEXT, "PDF document property name."),
        column("value", _TEXT, "Document property as text."),
    ],
}
_EXAMPLES = {
    "document": (
        "Inspect the report title and counts before reading the data.",
        "SELECT title, page_count, table_count FROM pdf_extractor.main.document ORDER BY title",
    ),
    "lines": (
        "Read individual lines in page order with their positions.",
        "SELECT page, text FROM pdf_extractor.main.lines WHERE line_no = 1 ORDER BY page",
    ),
    "links": (
        "Count URI annotations without opening the links.",
        "SELECT count(*) AS link_count FROM pdf_extractor.main.links",
    ),
    "columns": (
        "Inspect inferred types and missing values across the report.",
        "SELECT column_name, data_type FROM pdf_extractor.main.columns ORDER BY data_table, col_no",
    ),
    "pages": (
        "Find pages containing embedded text and count their characters.",
        "SELECT page, length(text) AS characters FROM pdf_extractor.main.pages WHERE has_text ORDER BY page",
    ),
    "words": (
        "Find the positions of individual words in the document.",
        "SELECT page, word_no, text FROM pdf_extractor.main.words WHERE text = 'Apples' ORDER BY page, word_no",
    ),
    "tables": (
        "List detected grids and the number of rows in each grid.",
        "SELECT page, table_name, row_count FROM pdf_extractor.main.tables ORDER BY page, table_no",
    ),
    "cells": (
        "Inspect the original cell values in the first table.",
        "SELECT row_no, col_no, value FROM pdf_extractor.main.cells WHERE page=1 AND table_no=1 ORDER BY row_no,col_no",
    ),
    "metadata": (
        "Read the title from the PDF document properties.",
        "SELECT value FROM pdf_extractor.main.metadata WHERE property = 'Title' ORDER BY value",
    ),
}


@dataclass(frozen=True)
class ScanArgs:
    """Private arguments supplied by the catalog for each table."""

    relation: Annotated[str, Arg(0, doc="Name of the PDF relation")]
    headings: Annotated[str, Arg(1, doc="Normalized headings in column order")]


@dataclass(kw_only=True)
class Cursor(ArrowSerializableDataclass):
    """Offset into the immutable document snapshot."""

    offset: int = 0


def fields(name: str, headings: Layout) -> list[pa.Field[Any]]:
    """Build the schema using literal Arrow names, never PDF-derived SQL."""
    if name in _FIELDS:
        return _FIELDS[name]
    return [
        column("_page", _INT, "One-based source page number."),
        *([column("_table", _INT, "One-based source grid number within the page.")] if name.startswith("data") else []),
        column("_row", _INT, "Original one-based row number, counting the header."),
        *[
            column(h, arrow_type(kind), f"Value from column {i} of the source grid.")
            for i, (h, kind) in enumerate(headings, 1)
        ],
    ]


@init_single_worker
class Scan(TableFunctionGenerator[ScanArgs, Cursor]):
    """Scan one table without resolving any unqualified SQL identifiers."""

    class Meta:
        """Private backing function for all tables."""

        name = "scan_pdf_relation"
        description = "Read one relation from the PDF attached to this catalog."

    @classmethod
    def on_bind(cls, params: BindParams[ScanArgs]) -> BindResponse:
        """Derive the columns from the catalog-provided arguments."""
        return BindResponse(output_schema=pa.schema(fields(params.args.relation, json.loads(params.args.headings))))

    @classmethod
    def initial_state(cls, params: ProcessParams[ScanArgs]) -> Cursor:
        """Start at the first row."""
        return Cursor()

    @classmethod
    def process(cls, params: ProcessParams[ScanArgs], state: Cursor, out: OutputCollector) -> None:
        """Emit one bounded batch, with no synthetic row for an empty table."""
        if not params.attach_opaque_data:
            raise ValueError("Missing PDF attachment")
        doc = document(params.attach_opaque_data)
        if params.args.relation in SUPPORT:
            table = record_support(params.attach_opaque_data, params.args.relation)
            part = table.slice(state.offset, 1024)
            if not len(part):
                out.finish()
                return
            batch = part.to_batches()[0]
            out.emit(batch)
            state.offset += len(batch)
            return
        rows = doc.rows[params.args.relation]
        chunk = rows[state.offset : state.offset + 1024]
        if not chunk:
            out.finish()
            return
        if (
            params.args.relation in ("cells", "lines", "elements", "fields", "footnotes")
            or params.args.relation in FINANCE
        ):
            chunk = doc.citations.batch(chunk)
        out.emit(pa.RecordBatch.from_pylist(chunk, schema=params.output_schema))
        state.offset += len(chunk)


def relation(name: str, headings: Layout, description: str, query: str) -> Table:
    """Register a logical table and its documentation."""
    return Table(
        name=name,
        function=Scan,
        arguments=Arguments(positional=(pa.scalar(name), pa.scalar(json.dumps(headings)))),
        comment=description,
        column_comments={f.name: (f.metadata or {})[b"comment"].decode() for f in fields(name, headings)},
        tags=tags("PDF " + name, description, query),
    )


for item in ("pages", "lines", "words"):
    _FIELDS[item].append(
        column("ocr_confidence", _FLOAT, "Tesseract word score or mean score, zero to 100. NULL for native text.")
    )
_FIELDS["tables"].append(
    column("grid_source", _TEXT, "Grid boundaries from PDF drawing commands or OCR image analysis.")
)
for item in ("cells", "lines"):
    _FIELDS[item].append(VIEWER)
_FIELDS.update(FIELDS)
_FIELDS["columns"].extend(PROFILES)
_FIELDS["tables"].extend([ELEMENT, SECTION, LOGICAL])
_FIELDS["tables"].append(
    column(
        "viewer_url", _TEXT, "PDF page and table rectangle. Local file URI or SOURCE_URL. NULL for the built-in sample."
    )
)
_FIELDS["tables"].extend(column(n, _INT if t == "INTEGER" else _TEXT, d) for n, t, d in HINTS)
_EXAMPLES.update(EXAMPLES)
_FIELDS.update(SUPPORT)
_EXAMPLES.update(
    record_types=(
        "Discover table names in records, counts, pages, starting labels and parent kinds. The sample has none.",
        "SELECT count(*)=0 AS no_detected_types FROM pdf_extractor.main.record_types",
    ),
    record_fields=(
        "Verify the bundled sales grid produces zero automatic record fields.",
        "SELECT count(*)=0 AS no_record_fields FROM pdf_extractor.main.record_fields",
    ),
    record_issues=(
        "Verify the bundled report has zero record warnings.",
        "SELECT count(*)=0 AS no_record_warnings FROM pdf_extractor.main.record_issues",
    ),
)
_TABLES = [relation(name, [], *_EXAMPLES[name]) for name in _FIELDS]
_FIELDS.update(FINANCE)
_SCHEMA = Schema(
    path=["main"],
    tables=_TABLES,
    functions=[Search, ExtractFields, ExtractData, ReadRecords, ReadTable, ReadByName, FindTables, *FUNCTIONS],
    comment="Extracted data from the attached document and one SQL table per detected grid.",
    tags={
        **SCHEMA_TAGS,
        "vgi.example_queries": json.dumps([{"description": desc, "sql": sql} for desc, sql in _EXAMPLES.values()]),
    },
)
_EXTRACTED = Schema(
    path=["extracted"],
    comment="One typed table per recognized ruled grid, ordered by physical page and grid number.",
    tags={
        **SCHEMA_TAGS,
        "vgi.title": "Recognized tables",
        "vgi.example_queries": json.dumps(
            [
                {
                    "description": "Inspect the first grid",
                    "sql": "SELECT _row FROM pdf_extractor.extracted.page_001_table_01 ORDER BY _row",
                }
            ]
        ),
    },
)


def extracted_table(key: bytes, page: int, num: int) -> TableInfo:
    """Use the same bound schema and scan as main.read_table(page, num)."""
    name = extracted_name(page, num)
    grid = document(key).matrices[page, num]
    columns = grid_schema(
        grid,
        ReadArgs(
            page=page,
            table_no=AnyArrowValue(num, 1, "table_no"),
            strategy="lines",
            header_row=1,
            last_row=0,
            all_varchar=False,
        ),
    )
    desc = f"Typed grid {num} from page {page} with the first row as headings."
    table = Table(
        name=name,
        columns=columns,
        comment=desc,
        cardinality_estimate=len(grid) - 1,
        column_comments={f.name: (f.metadata or {})[b"comment"].decode() for f in columns},
        tags=tags(f"Page {page}, grid {num}", desc, f"SELECT _row FROM pdf_extractor.extracted.{name} ORDER BY _row"),
    )
    # The backing function is registered in main. Publish only the relation in extracted.
    positional, named = scan_arguments_from(Arguments(positional=(pa.scalar(page), pa.scalar(num))))
    scan = ScanFunctionResult(
        function_name=ReadTable.Meta.name,
        schema_path=["main"],
        positional_arguments=positional,
        named_arguments=named,
        required_extensions=[],
    )
    return replace(table.to_table_info(["extracted"]), scan_function=scan.serialize())


_FINANCIALS = Schema(
    path=["financials"],
    comment="Recognized financial statements with physical locators and printed scales.",
    tags={
        **SCHEMA_TAGS,
        "vgi.title": "Financial statements",
        "vgi.example_queries": json.dumps(
            [
                {
                    "description": "List recognized financial statements",
                    "sql": "SHOW TABLES FROM pdf_extractor.financials",
                }
            ]
        ),
    },
)


def statements(key: bytes) -> list[TableInfo]:
    """Publish only statements that have recognized period and metric pairs."""
    result = []
    for name in FINANCE:
        if document(key).rows.get(name):
            desc = "Recognized statement items before multiplying by the printed scale."
            query = f"SELECT reporting_period FROM pdf_extractor.financials.{name} ORDER BY reporting_period"
            info = relation(name, [], desc, query).to_table_info(["main"])
            result.append(replace(info, schema_path=["financials"]))
    return result


_RECORDS = Schema(
    path=["records"],
    # Explicit reads remain available within this schema even on PDFs with no detected types.
    functions=[ReadRecords],
    comment="Recognized labeled records and linked line items.",
    tags={
        **SCHEMA_TAGS,
        "vgi.title": "Detected records",
        "vgi.example_queries": json.dumps(
            [{"description": "List detected record types", "sql": "SHOW TABLES FROM pdf_extractor.records"}]
        ),
    },
)


@lru_cache(maxsize=2)
def record_support(key: bytes, name: str) -> pa.Table:
    """Expose evidence from exactly the same automatic record selections."""
    if name == "record_types":
        return record_types(key)
    pieces = [native(key, Plan(kind=kind, output=name.removeprefix("record_"))) for kind in discovered(key)]
    return pa.concat_tables(pieces) if pieces else pa.Table.from_batches([], schema=pa.schema(SUPPORT[name]))


def record_tables(key: bytes) -> list[TableInfo]:
    """Expose dynamic tables using the read_records function in main."""
    result = []
    for kind in discovered(key):
        schema = discovered_schema(key, kind)
        desc = "Records with original page and field evidence. Check _validation before aggregating."
        query = f'SELECT _page, _record_id FROM pdf_extractor.records."{kind}" ORDER BY _page, _record_id'
        table = Table(
            name=kind,
            columns=schema,
            comment=desc,
            cardinality_estimate=len(discovered(key)[kind]),
            column_comments={f.name: (f.metadata or {})[b"comment"].decode() for f in schema},
            tags=tags("Detected " + kind, desc, query),
        )
        positional, named = scan_arguments_from(Arguments(named={"kind": pa.scalar(kind)}))
        scan = ScanFunctionResult(
            function_name="read_records",
            schema_path=["main"],
            positional_arguments=positional,
            named_arguments=named,
            required_extensions=[],
        )
        result.append(replace(table.to_table_info(["records"]), scan_function=scan.serialize()))
    return result


_CATALOG = Catalog(
    name="pdf_extractor",
    schemas=[_SCHEMA, _EXTRACTED, _FINANCIALS, _RECORDS],
    comment=DESCRIPTION,
    tags=CATALOG_TAGS,
    source_url="https://query.farm/vgi/",
)


def grid_tables(key: bytes) -> list[TableInfo]:
    """Publish the original grids and the combined typed tables for this attachment."""
    result = []
    doc = document(key)
    for (page, num), names in doc.grids.items():
        name = f"page_{page}_table_{num}"
        desc = f"Grid {num} on page {page}, using the first row as column names."
        query = f"SELECT _row FROM pdf_extractor.main.{name} ORDER BY _row"
        result.append(relation(name, [(h, "VARCHAR") for h in names], desc, query).to_table_info(["main"]))
    for name, layout in doc.datasets.items():
        desc = f"Combined data for {name}, with inferred types and source page, table and row numbers."
        query = f"SELECT _page, count(*) AS rows FROM pdf_extractor.main.{name} GROUP BY _page ORDER BY _page"
        result.append(relation(name, layout, desc, query).to_table_info(["main"]))
    return result


class PdfCatalog(ReadOnlyCatalogInterface):
    """Use a filename for ATTACH, keeping all per-document state out of the shared catalog."""

    catalog = _CATALOG
    local = False
    # The SDK normally shares a frozen catalog inventory across connections.
    # Each PDF has its own grid shapes, even when the same worker serves both.
    catalog_contents_attach_independent = False

    def catalog_version(self, *, attach_opaque_data: AttachOpaqueData, **kwargs: Any) -> int:
        """Identify this immutable document version."""
        return int.from_bytes(hashlib.sha256(attach_opaque_data).digest()[:7]) or 1

    def catalog_attach(self, *, name: str, **kwargs: Any) -> CatalogAttachResult:
        """Validate the selected file and return the snapshot identifier."""
        # Existing SQL and hosted deployments can still use the original demo name.
        if name == "pdf_catalog":
            name = "pdf_extractor"
        if name != "pdf_extractor" and not self.local:
            raise ValueError("File attachments require the local stdio worker")
        raw = {k.lower(): v for k, v in kwargs.get("options", {}).items()}
        filename = raw.get("pdf_path", "")
        if filename and (not self.local or name != "pdf_extractor"):
            raise ValueError("PDF_PATH requires the pdf_extractor name and local stdio worker")
        options = Options(
            **{k: v for k, v in raw.items() if k in ("ocr", "ocr_language", "agent", "vision", "source_url")}
        )
        if not self.local and options != Options():
            raise ValueError("Extraction and source URL options require the local stdio worker")
        path = SAMPLE if name == "pdf_extractor" and not filename else Path(filename or name)
        key = snapshot(path, options)
        document(key)
        result = super().catalog_attach(name="pdf_extractor", **kwargs)
        version = self.catalog_version(attach_opaque_data=AttachOpaqueData(key))
        return replace(
            result, attach_opaque_data=AttachOpaqueData(key), attach_opaque_data_required=True, catalog_version=version
        )

    def schemas(
        self, *, attach_opaque_data: AttachOpaqueData, transaction_opaque_data: TransactionOpaqueData | None
    ) -> list[SchemaInfo]:
        """Report the table count for this document in schema discovery."""
        info = _SCHEMA.to_schema_info(attach_opaque_data)
        counts = dict(info.estimated_object_count or {})
        doc = document(attach_opaque_data)
        counts["table"] = len(_TABLES) + len(doc.grids) + len(doc.datasets)
        extracted = _EXTRACTED.to_schema_info(attach_opaque_data)
        result = [
            replace(info, estimated_object_count=counts),
            replace(extracted, estimated_object_count={"table": len(doc.grids)}),
        ]
        result.append(
            replace(
                _RECORDS.to_schema_info(attach_opaque_data),
                estimated_object_count={"table": len(discovered(attach_opaque_data))},
            )
        )
        if count := len(statements(attach_opaque_data)):
            result.append(
                replace(
                    _FINANCIALS.to_schema_info(attach_opaque_data),
                    estimated_object_count={"table": count},
                )
            )
        return result

    def schema_get(self, *, path: SchemaPath, **kwargs: Any) -> SchemaInfo | None:
        """Keep single-schema discovery consistent with full catalog discovery."""
        return next((info for info in self.schemas(**kwargs) if info.path == [s.lower() for s in path]), None)

    def schema_contents(self, *, attach_opaque_data: AttachOpaqueData, path: SchemaPath, **kwargs: Any) -> Any:
        """Add detected tables for both full snapshots and individual schema requests."""
        entries = super().schema_contents(attach_opaque_data=attach_opaque_data, path=path, **kwargs)
        if SchemaObjectType(kwargs["type"]) == SchemaObjectType.TABLE:
            if [s.lower() for s in path] == ["records"]:
                return record_tables(attach_opaque_data)
            if [s.lower() for s in path] == ["financials"]:
                return statements(attach_opaque_data)
            if [s.lower() for s in path] == ["main"]:
                return [*entries, *grid_tables(attach_opaque_data)]
            if [s.lower() for s in path] == ["extracted"]:
                return [extracted_table(attach_opaque_data, *pair) for pair in document(attach_opaque_data).grids]
        return entries

    def table_get(
        self,
        *,
        attach_opaque_data: AttachOpaqueData,
        transaction_opaque_data: TransactionOpaqueData | None,
        schema_path: SchemaPath,
        name: str,
        **kwargs: Any,
    ) -> TableInfo | None:
        """Resolve a grid on clients that look up tables individually."""
        if [s.lower() for s in schema_path] == ["records"]:
            return next((t for t in record_tables(attach_opaque_data) if t.name == name.lower()), None)
        if [s.lower() for s in schema_path] == ["financials"]:
            return next((t for t in statements(attach_opaque_data) if t.name == name.lower()), None)
        if [s.lower() for s in schema_path] == ["extracted"]:
            for pair in document(attach_opaque_data).grids:
                if extracted_name(*pair) == name.lower():
                    return extracted_table(attach_opaque_data, *pair)
            return None
        if [s.lower() for s in schema_path] == ["main"] and name.lower().startswith(("page_", "data")):
            return next((t for t in grid_tables(attach_opaque_data) if t.name == name.lower()), None)
        return super().table_get(
            attach_opaque_data=attach_opaque_data,
            transaction_opaque_data=transaction_opaque_data,
            schema_path=schema_path,
            name=name,
            **kwargs,
        )


class LocalOptions:
    """Local-only extraction choices for each DuckDB attachment."""

    source_url: Annotated[
        str, AttachOption(desc="Public HTTPS location of this PDF for viewer links only. Never fetched.")
    ] = ""
    pdf_path: Annotated[str, AttachOption(desc="Local PDF filename. Empty selects the built-in sales report.")] = ""
    ocr: Annotated[
        str, AttachOption(desc="Use Tesseract on pages without text (auto), all pages (force) or none (off).")
    ] = "off"
    ocr_language: Annotated[
        str, AttachOption(desc="Installed Tesseract language codes, for example eng or eng+fra.")
    ] = "eng"
    vision: Annotated[str, AttachOption(desc="Image extraction provider: off, ollama, openai or anthropic.")] = "off"
    agent: Annotated[
        str, AttachOption(desc="Allow extract_fields to use a local Ollama model. Values: off or ollama.")
    ] = "off"


class LocalPdfCatalog(PdfCatalog):
    """Accept filesystem paths only in a local subprocess."""

    local = True
    attach_option_specs = extract_attach_option_specs(LocalOptions)


class PdfCatalogWorker(Worker):
    """Serve the packaged example on all transports."""

    catalog = _CATALOG
    catalog_interface = PdfCatalog


class LocalWorker(PdfCatalogWorker):
    """Serve the local PDF named by the DuckDB user."""

    catalog_interface = LocalPdfCatalog


def main() -> None:
    """Keep filename access confined to the no-argument stdio launcher."""
    if len(sys.argv) == 1:
        LocalWorker().run()
    else:
        PdfCatalogWorker.main()


if __name__ == "__main__":
    main()
