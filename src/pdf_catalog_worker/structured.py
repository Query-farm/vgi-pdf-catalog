"""Validated typed extraction with a bind-time schema and page-level provenance."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Annotated, Any

import pyarrow as pa
from vgi.arguments import AnyArrowValue, Arg
from vgi.invocation import BindResponse
from vgi.metadata import FunctionExample
from vgi.table_function import BindParams, OutputCollector, ProcessParams, TableFunctionGenerator, init_single_worker

from .citations import LINK_ARG, data_schema, link_batch, link_schema
from .document import document
from .features import Offset
from .locators import locate
from .meta import BOX_EDGES, column, tags
from .validation import check_rows, check_source, parse_object
from .vision import vision_grid

PROVENANCE = [
    column("_page", pa.int32(), "Selected physical page."),
    column("_table", pa.int32(), "Grid with matching headers when a unique match exists."),
    column("_row", pa.int32(), "One-based row in the returned grid, including the header."),
    column("_source", pa.string(), "Extraction provider or native grid source."),
    column("_model", pa.string(), "Selected model, if used."),
    column("_validation", pa.string(), "Matched, conflict, vision_only or native."),
    column("_reference", pa.string(), "Comparison source, either pdf or ocr, if available."),
    *[column("_" + k, pa.float64(), v + " edge of the table in PDF points.") for k, v in BOX_EDGES.items()],
]
_TYPES: dict[str, pa.DataType] = {
    "VARCHAR": pa.string(),
    "INTEGER": pa.int32(),
    "BIGINT": pa.int64(),
    "BOOLEAN": pa.bool_(),
    "DATE": pa.date32(),
}


def _type(kind: str) -> pa.DataType:
    if kind in _TYPES:
        return _TYPES[kind]
    if m := re.fullmatch(r"DECIMAL\((\d{1,2}),\s*(\d{1,2})\)", kind):
        p, s = int(m[1]), int(m[2])
        if 1 <= p <= 38 and 0 <= s <= p:
            return pa.decimal128(p, s)
    raise ValueError("Use VARCHAR, INTEGER, BIGINT, BOOLEAN, DATE or DECIMAL(p,s) up to precision 38.")


def _cast(raw: str | None, kind: pa.DataType) -> Any:
    if raw is None or not raw.strip():
        return None
    s = raw.strip()
    if pa.types.is_string(kind):
        return raw
    if pa.types.is_boolean(kind) and s.lower() in ("true", "false"):
        return s.lower() == "true"
    if pa.types.is_date(kind) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return date.fromisoformat(s)
    if pa.types.is_integer(kind) and re.fullmatch(r"[+-]?\d{1,19}", s):
        return pa.scalar(int(s), type=kind).as_py()
    if pa.types.is_decimal(kind) and re.fullmatch(r"[+-]?\d{1,38}(?:\.\d{1,38})?", s):
        return pa.scalar(Decimal(s), type=kind).as_py()
    raise ValueError("Type mismatch")


def layout(value: AnyArrowValue) -> dict[str, pa.DataType]:
    """Only accept a small explicit type vocabulary, never SQL expressions."""
    raw = value.value if isinstance(value, AnyArrowValue) else value
    if isinstance(raw, str):
        raw = parse_object(raw)
    if not isinstance(raw, dict) or not 1 <= len(raw) <= 64:
        raise ValueError("Provide columns as a nonempty struct of up to 64 column types.")
    result = {}
    for name, kind in raw.items():
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,62}", name)
            or not isinstance(kind, str)
            or name.lower() in result
        ):
            raise ValueError("Use distinct column identifiers starting with a letter and SQL type strings.")
        result[name.lower()] = _type(kind.upper().strip())
    return result


@dataclass(frozen=True, kw_only=True)
class DataArgs:
    """Describe a page and the desired relation."""

    request: Annotated[
        str, Arg(0, doc="Describe the table to transcribe, or name a detected table for native projection.")
    ]
    columns: Annotated[AnyArrowValue, Arg("columns", doc="Struct or JSON object of SQL column names and types.")]
    page: Annotated[int, Arg("page", default=1, ge=1, doc="One-based physical page to process.")]
    method: Annotated[
        str,
        Arg(
            "method",
            default="auto",
            choices=["auto", "native", "vision"],
            doc="Auto uses local vision if selected. External vision requires method vision.",
        ),
    ]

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

    include_links: Annotated[bool, LINK_ARG] = False
    source_columns: Annotated[
        str,
        Arg("source_columns", default="{}", doc="JSON map of output names to source SQL headings for evidence checks."),
    ] = "{}"


def source_names(args: DataArgs, types: dict[str, pa.DataType]) -> list[str]:
    """Resolve explicitly declared aliases without inferring column meanings from cell values."""
    mapping = parse_object(args.source_columns)
    if (
        not isinstance(mapping, dict)
        or not set(mapping).issubset(types)
        or not all(isinstance(v, str) and v for v in mapping.values())
    ):
        raise ValueError("source_columns must map requested names to source SQL column names.")
    names = [mapping.get(k, k) for k in types]
    if len(set(names)) != len(names):
        raise ValueError("Each source column may appear only once.")
    if any(k != v and k in types and k in names for k, v in mapping.items()):
        raise ValueError("source_columns cannot swap requested column identities.")
    return names


def typed_rows(key: bytes, args: DataArgs, *, offset: int = 0) -> list[dict[str, Any]]:
    """Validate the full projection on the first batch. Recast only the requested slice on continuation."""
    doc = document(key)
    types = layout(args.columns)
    wanted = source_names(args, types)
    if args.method == "auto" and doc.vision in ("openai", "anthropic"):
        raise ValueError("Choose method := 'vision' explicitly for external requests or method := 'native'.")
    if args.method == "vision" or (args.method == "auto" and doc.vision == "ollama"):
        grid, rows = vision_grid(key, args.page, args.request, list(types), source=wanted)
        indices = list(range(len(types)))
    else:
        page, num = locate(doc, args.request, args.page)
        g = next(g for g in doc.rows["tables"] if (g["page"], g["table_no"]) == (page, num))
        grid = doc.matrices[page, num]
        if offset:
            # The first batch already checked all casts, counts, duplicates and evidence on this immutable snapshot.
            grid = [grid[0], *grid[offset + 1 : offset + 1025]]
        names = doc.grids[page, num]
        if not set(wanted).issubset(names):
            raise ValueError("Unknown native columns. Use the source heading names or enable VISION.")
        indices = [names.index(k) for k in wanted]
        rows = [
            {
                "_page": page,
                "_row": r + offset,
                "_table": num,
                "_source": g["grid_source"],
                "_validation": "native",
                **{"_" + k: g[k] for k in BOX_EDGES},
            }
            for r in range(2, len(grid) + 1)
        ]
    for row, source in zip(rows, grid[1:], strict=True):
        for (name, kind), index in zip(types.items(), indices, strict=True):
            try:
                row[name] = _cast(source[index], kind)
            except (ValueError, OverflowError, ArithmeticError) as exc:
                raise ValueError(
                    f"Cannot cast row {row['_row']} column {name} to {kind} without loss. Request VARCHAR to review."
                ) from exc
    if offset:
        return rows
    if args.validation == "strict" and rows and rows[0]["_table"]:
        check_source(
            doc, next(g for g in doc.rows["tables"] if g["page"] == args.page and g["table_no"] == rows[0]["_table"])
        )
    check_rows(
        ([row[k] for k in types] for row in rows),
        args.validation,
        args.expected_rows,
        evidence=rows,
        require_evidence=args.require_evidence,
    )
    return rows


_QUERY = (
    "SELECT product, units FROM pdf_extractor.main.extract_data('Q2', page := 2, "
    "columns := {'product':'VARCHAR','units':'INTEGER'}) ORDER BY product"
)
_DESC = (
    "Read a detected table or describe a table to a vision model on one page. "
    "Supply a struct of column names and types. Blanks become NULL and invalid casts fail. "
    "External providers require explicit method vision. Use method native for a local grid projection."
)


@init_single_worker
class ExtractData(TableFunctionGenerator[DataArgs, Offset]):
    """Project page data into an explicit DuckDB schema."""

    class Meta:
        """Expose a deterministic offline example."""

        name = "extract_data"
        description = _DESC
        tags = {
            **tags("Extract typed rows", _DESC, _QUERY),
            "vgi.result_dynamic_columns_md": """Requested columns follow the source coordinates. For the example:

| Name | Type | Description |
| --- | --- | --- |
| _page | INTEGER | One-based physical page |
| _table | INTEGER | Matching detected grid if available |
| _row | INTEGER | Row in the resulting grid including the header |
| _row_url | VARCHAR | Optional row citation with include_links |
| _table_url | VARCHAR | Optional physical grid citation with include_links |
| _source | VARCHAR | Provider or grid source |
| _model | VARCHAR | Vision model if used |
| _validation | VARCHAR | Comparison with an independent source |
| _reference | VARCHAR | Type of comparison grid |
| _x0 | DOUBLE | Left side of the table in points |
| _top | DOUBLE | Top of the table in points |
| _x1 | DOUBLE | Right side of the table in points |
| _bottom | DOUBLE | Bottom of the table in points |
| product | VARCHAR | Product name |
| units | INTEGER | Number of units sold |
""",
            "vgi.executable_examples": json.dumps(
                [
                    {
                        "description": "Get typed second-quarter quantities",
                        "sql": _QUERY,
                        "expected_result": [["Apples", 17], ["Pears", 9], ["Plums", 6]],
                    }
                ]
            ),
        }
        examples = [FunctionExample(sql=_QUERY, description="Project typed quantities on page two")]

    @classmethod
    def on_bind(cls, params: BindParams[DataArgs]) -> BindResponse:
        """Validate the requested schema without calling the model."""
        source_names(params.args, layout(params.args.columns))
        return BindResponse(
            output_schema=link_schema(
                pa.schema(
                    [
                        *PROVENANCE,
                        *[column(n, t, "Requested source value.") for n, t in layout(params.args.columns).items()],
                    ]
                ),
                params.args.include_links,
            )
        )

    @classmethod
    def initial_state(cls, params: ProcessParams[DataArgs]) -> Offset:
        """Start at the first data row."""
        return Offset()

    @classmethod
    def process(cls, params: ProcessParams[DataArgs], state: Offset, out: OutputCollector) -> None:
        """Emit validated batches."""
        if not params.attach_opaque_data:
            raise ValueError("Missing PDF attachment")
        if state.offset and (
            params.args.method == "vision"
            or (params.args.method == "auto" and document(params.attach_opaque_data).vision == "ollama")
        ):
            out.finish()
            return
        part = typed_rows(params.attach_opaque_data, params.args, offset=state.offset)[:1024]
        if not part:
            out.finish()
            return
        schema = data_schema(params.output_schema, params.args.include_links)
        batch = pa.RecordBatch.from_pylist(part, schema=schema)
        if params.args.include_links:
            batch = link_batch(document(params.attach_opaque_data), batch)
        out.emit(batch)
        state.offset += len(part)
