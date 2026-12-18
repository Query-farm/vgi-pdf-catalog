"""Bind and execute typed, evidence-preserving PDF record reads."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from typing import Annotated, Any

import pyarrow as pa
from vgi.arguments import AnyArrowValue, Arg
from vgi.invocation import BindResponse
from vgi.metadata import FunctionExample
from vgi.table_function import BindParams, OutputCollector, ProcessParams, TableFunctionGenerator, init_single_worker

from .analysis import currencies
from .datasets import Rows
from .document import MAX_ITEMS, document
from .features import Offset
from .meta import BOX_EDGES, column, tags
from .records import ANCHORS, MAX_FIELDS, MEASURES, Record, discovered, evidence, group, numeric, slug
from .structure import Row
from .structured import _cast, _type
from .validation import check_count, parse_object

_TEXT = pa.string()
_INT = pa.int32()
_IDS = [
    column("_record_id", _TEXT, "Stable identifier of this physical record in this PDF snapshot."),
    column("_parent_id", _TEXT, "Parent identifier for linked records, otherwise NULL."),
    column("_kind", _TEXT, "Recognized record type or explicit entry."),
]
_PROVENANCE = [
    *_IDS,
    column("_page", _INT, "First physical page with evidence, counting from 1."),
    column("_end_page", _INT, "Last physical page with evidence, counting from 1."),
    column("_path", _TEXT, "Record path within this document."),
    column("_method", _TEXT, "Evidence source or selected vision provider."),
    column("_model", _TEXT, "Vision model when requested."),
    column("_confidence", _TEXT, "Rule-based evidence level, not a probability."),
    column("_validation", _TEXT, "Native, matched, review, conflict or vision_only."),
    column("_total_status", _TEXT, "Invoice line reconciliation result when available."),
    column("_computed_total", _TEXT, "Exact decimal sum of line quantities times prices before taxes and adjustments."),
    column("_record_url", _TEXT, "Viewer link to the starting evidence, when available."),
]
FIELD_COLUMNS = [
    *_IDS,
    column("_validation", _TEXT, "Validation status of the entire enclosing record."),
    column("_confidence", _TEXT, "Rule-based evidence level of the enclosing record."),
    column("_model", _TEXT, "Vision model when requested."),
    column("page", _INT, "Physical page number starting at 1."),
    column("line_no", _INT, "Original line number on the page, when available."),
    column("table_no", _INT, "Physical table number for a line item."),
    column("row_no", _INT, "Original table row number including headers."),
    column("col_no", _INT, "Original table column number."),
    column("field_name", _TEXT, "Normalized field name."),
    column("printed_label", _TEXT, "Source field label or requested vision label."),
    column("value", _TEXT, "Source value before type conversion."),
    column("source", _TEXT, "Source of this observation."),
    column("ocr_confidence", pa.float64(), "Tesseract score from 0 to 100 when available."),
    *[column(k, pa.float64(), v + " edge in page points.") for k, v in BOX_EDGES.items()],
    column("viewer_url", _TEXT, "Link to this observation in the PDF."),
]
ISSUE_COLUMNS = [
    *_IDS,
    column("page", _INT, "Affected field page, falling back to the start of the record."),
    column("field_name", _TEXT, "Affected record field, if known."),
    column("issue", _TEXT, "Code identifying the failed check."),
    column("severity", _TEXT, "Review priority for this observation."),
    column("viewer_url", _TEXT, "Link to the affected field or the start of the record."),
]
TYPE_COLUMNS = [
    column("kind", _TEXT, "Table name in the records schema. Use the same name for read_records(kind := ...)."),
    column("records", _INT, "Number of detected records, including candidates that need review."),
    column("pages", _TEXT, "Physical page ranges covered by these records, including continuation pages."),
    column("starts_with", _TEXT, "Common starting field label, or NULL for mixed labels and table rows."),
    column("parent_kind", _TEXT, "Parent record type for linked rows, otherwise NULL."),
]
SUPPORT = {"record_types": TYPE_COLUMNS, "record_fields": FIELD_COLUMNS, "record_issues": ISSUE_COLUMNS}


def _page_ranges(records: list[Record]) -> str:
    """Merge overlapping and adjacent intervals in physical reading order, keeping gaps visible."""
    spans: list[tuple[int, int]] = []
    for rec in records:
        first, last = rec.page, rec.end
        if spans and first <= spans[-1][1] + 1:
            spans[-1] = (spans[-1][0], max(spans[-1][1], last))
        else:
            spans.append((first, last))
    return ", ".join(str(a) if a == b else f"{a}\u2013{b}" for a, b in spans)


def record_types(key: bytes) -> pa.Table:
    """Summarize the same detected groups as the records schema without rendering field values."""
    rows = []
    for kind, records in sorted(discovered(key).items()):
        label = None
        if kind != "line_item":
            anchor = records[0].cells[0]
            if all(r.cells[0]["key"] == anchor["key"] for r in records):
                label = anchor["name"].rsplit(".", 1)[-1] if anchor["method"] == "acroform" else anchor["name"]
                if anchor.get("title_id"):
                    label = "Invoice number"
        rows.append(
            {
                "kind": kind,
                "records": len(records),
                "pages": _page_ranges(records),
                "starts_with": label,
                "parent_kind": "invoice" if kind == "line_item" else None,
            }
        )
    return pa.Table.from_pylist(rows, schema=pa.schema(TYPE_COLUMNS))


@dataclass(frozen=True, kw_only=True)
class RecordArgs:
    """Select a discovered type or provide a literal boundary and typed projection."""

    kind: Annotated[
        str,
        Arg(
            "kind",
            default="",
            doc="Use a kind from record_types, for example invoice. It is also a table name under records.",
        ),
    ] = ""
    starts_with: Annotated[
        str, Arg("starts_with", default="", doc="Exact normalized field label beginning each block.")
    ] = ""
    parent_starts_with: Annotated[
        str, Arg("parent_starts_with", default="", doc="Label starting the enclosing parent of each explicit block.")
    ] = ""
    ends_with: Annotated[
        str, Arg("ends_with", default="", doc="Optional inclusive final field label for explicit blocks.")
    ] = ""
    columns: Annotated[
        AnyArrowValue | None,
        Arg("columns", default=None, doc="Optional struct or JSON mapping printed labels to SQL types."),
    ] = None
    required_fields: Annotated[
        str, Arg("required_fields", default="", doc="Comma-separated labels that must have one usable value.")
    ] = ""
    page: Annotated[int, Arg("page", default=0, ge=0, doc="Starting page filter. Zero selects all native records.")] = 0
    expected_rows: Annotated[
        int,
        Arg("expected_rows", default=0, ge=0, doc="Expected record count before SQL filtering. Zero skips the check."),
    ] = 0
    validation: Annotated[
        str,
        Arg(
            "validation",
            default="review",
            choices=["review", "strict"],
            doc="Strict rejects incomplete or conflicting records.",
        ),
    ] = "review"
    reconcile: Annotated[
        bool,
        Arg("reconcile", default=False, doc="Require invoice totals to equal the sum of printed quantity times price."),
    ] = False
    method: Annotated[
        str,
        Arg(
            "method",
            default="native",
            choices=["native", "vision"],
            doc="Use detected fields or explicitly request one page from the configured image provider.",
        ),
    ] = "native"
    output: Annotated[
        str,
        Arg(
            "output",
            default="records",
            choices=["records", "fields", "issues"],
            doc="Return typed records, original field evidence or validation diagnostics.",
        ),
    ] = "records"


@dataclass(frozen=True)
class Plan:
    """Canonical, hashable options shared across binding and streaming batches."""

    kind: str = ""
    start: str = ""
    end: str = ""
    columns: tuple[tuple[str, str], ...] = ()
    required: tuple[str, ...] = ()
    page: int = 0
    expected: int = 0
    strict: bool = False
    reconcile: bool = False
    vision: bool = False
    output: str = "records"
    parent_start: str = ""


def plan(key: bytes | None, args: RecordArgs) -> Plan:
    """Reject incompatible options and unsupported types before any model request."""
    if not key:
        raise ValueError("Missing PDF attachment")
    start, end, kind = map(slug, (args.starts_with, args.ends_with, args.kind))
    if bool(start) == bool(kind) or (args.ends_with and (not start or not end or start == end)):
        raise ValueError(
            "Choose a kind from record_types or a starts_with label from fields. "
            "Use ends_with only with a different starts_with label."
        )
    parent = slug(args.parent_starts_with)
    if args.parent_starts_with and (not parent or not start or parent in (start, end) or args.method != "native"):
        raise ValueError("Use a separate parent_starts_with label with native starts_with.")
    if args.page > len(document(key).rows["pages"]):
        raise ValueError("Record page outside the attached document.")
    raw = args.columns.value if isinstance(args.columns, AnyArrowValue) else args.columns
    if raw is None:
        raw = {}
    if isinstance(raw, str):
        raw = parse_object(raw) if raw else {}
    if not isinstance(raw, dict) or len(raw) > MAX_FIELDS:
        raise ValueError("Use a struct or JSON object with at most 64 column types.")
    columns: dict[str, str] = {}
    for name, sql in raw.items():
        if (
            not isinstance(name, str)
            or not isinstance(sql, str)
            or not 1 <= len(slug(name)) <= 63
            or slug(name) in columns
        ):
            raise ValueError("Record columns need unique normalized labels and SQL type names.")
        _type(sql.strip().upper())
        columns[slug(name)] = sql.strip().upper()
    required = tuple(slug(v) for v in args.required_fields.split(",")) if args.required_fields else ()
    if "" in required or (columns and not set(required) <= columns.keys()):
        raise ValueError("List nonempty required_fields included in the requested columns.")
    if args.reconcile and (args.method != "native" or (kind != "invoice" and start not in ANCHORS["invoice"])):
        raise ValueError("reconcile requires native invoice records.")
    if args.method == "vision" and (
        document(key).vision == "off" or not args.page or not start or end or start not in columns
    ):
        raise ValueError("Vision requires VISION, page, starts_with and columns including that label. Omit ends_with.")
    return Plan(
        kind=kind,
        start=start,
        end=end,
        columns=tuple(columns.items()),
        required=required,
        page=args.page,
        expected=args.expected_rows,
        strict=args.validation == "strict",
        reconcile=args.reconcile,
        vision=args.method == "vision",
        output=args.output,
        parent_start=parent,
    )


def _infer(records: list[Record]) -> dict[str, pa.DataType]:
    values: dict[str, list[str]] = defaultdict(list)
    for rec in records:
        for f in rec.cells:
            name = f["key"]
            if name and len(name) <= 63 and (name in values or len(values) < MAX_FIELDS):
                values[name].append(f["value"] or "")
    result: dict[str, pa.DataType] = {}
    for name, raw in values.items():
        result[name] = _TEXT
        if name not in MEASURES:
            continue
        numbers = [numeric(v) for v in raw if v.strip()]
        if numbers and all(v is not None for v in numbers):
            scale = max(max(0, -int(v.as_tuple().exponent)) for v in numbers if v is not None)
            if scale <= 38 and all(v is not None and (not v or v.adjusted() + 1 <= 38 - scale) for v in numbers):
                result[name] = pa.decimal128(38, scale)
    return result


def _cast_value(value: str | None, kind: pa.DataType) -> Any:
    if value and pa.types.is_decimal(kind):
        n = numeric(value)
        if n is None:
            raise ValueError("Invalid decimal")
        return pa.scalar(n, type=kind).as_py()
    return _cast(value, kind)


def _schema(layout: dict[str, pa.DataType], output: str) -> pa.Schema:
    if output != "records":
        return pa.schema(SUPPORT["record_" + output])
    return pa.schema(
        [*_PROVENANCE, *[column(n, t, "Value from the corresponding labeled field.") for n, t in layout.items()]]
    )


def discovered_schema(key: bytes, kind: str) -> pa.Schema:
    """Describe discovered columns without creating result batches or building evidence URLs."""
    return _schema(_infer(discovered(key)[kind]), "records")


def render(key: bytes, spec: Plan, records: list[Record]) -> pa.Table:
    """Check the entire extraction before any projection, LIMIT or batch is applied."""
    doc = document(key)
    layout = {n: _type(t) for n, t in spec.columns} if spec.columns else _infer(records)
    if spec.page:
        records = [r for r in records if r.page == spec.page]
    if not set(spec.required) <= layout.keys():
        raise ValueError("Required field is absent from the record schema.")
    check_count(len(records), spec.expected)
    if not records and (spec.strict or spec.reconcile or spec.required):
        raise ValueError("No records found to validate.")
    if len(records) * len(layout) > MAX_ITEMS and spec.output != "fields":
        raise ValueError("Record projection exceeds the cell limit. Select a page or fewer columns.")
    schema = _schema(layout, spec.output)
    batches: list[pa.RecordBatch] = []
    rows: Rows = []
    units: dict[str, set[str]] = {name: set() for name, t in layout.items() if pa.types.is_decimal(t)}
    for rec in records:
        for f in rec.cells:
            if f["key"] in units:
                units[f["key"]].update(currencies(f["value"] or ""))
    for rec in records:
        ids = {"_record_id": rec.id, "_parent_id": rec.parent, "_kind": rec.kind}
        fields: dict[str, Rows] = defaultdict(list)
        problems = rec.issues.copy()
        for cell in rec.cells:
            fields[cell["key"]].append(cell)
        if not spec.columns and fields.keys() - layout.keys():
            problems.append(("unmapped_fields", ""))
        data: Row = {}
        for name, t in layout.items():
            matches = fields.get(name, [])
            value = None
            if len(matches) == 1:
                try:
                    if len(units.get(name, ())) > 1:
                        raise ValueError("Mixed currencies")
                    value = _cast_value(matches[0]["value"], t)
                except ValueError, OverflowError, ArithmeticError:
                    problems.append(("invalid_type_or_units", name))
            if not matches or (len(matches) == 1 and not str(matches[0]["value"] or "").strip()):
                problems.append(("missing_field", name))
            data[name] = value
        if spec.reconcile and rec.status != "matched":
            raise ValueError(f"Invoice reconciliation failed at page {rec.page}. Inspect record_issues and line items.")
        if spec.strict and problems:
            reason, name = problems[0]
            raise ValueError(
                f"Strict record validation failed on page {rec.page}: {reason} {name}. Inspect field evidence."
            )
        if any(data[n] is None for n in spec.required):
            raise ValueError(f"Required field missing or invalid on page {rec.page}. Inspect record fields.")
        method = rec.cells[0]["method"]
        status = "review" if problems else "native"
        if rec.model:
            status = (
                "matched"
                if not problems
                else next((code for code, _ in problems if code in ("conflict", "vision_only")), "review")
            )
        details = dict(
            **ids,
            _model=rec.model,
            _validation=status,
            _confidence="low" if problems else "high" if method == "acroform" else "medium",
        )
        if spec.output == "fields":
            rows.extend({**details, **evidence(doc, f)} for f in rec.cells)
        elif spec.output == "issues":
            for reason, name in problems:
                target = fields[name][-1] if fields.get(name) else rec.cells[0]
                rows.append(
                    dict(
                        **ids,
                        page=target["page"],
                        field_name=name or None,
                        issue=reason,
                        severity="warning",
                        viewer_url=evidence(doc, target)["viewer_url"],
                    )
                )
        else:
            rows.append(
                dict(
                    **details,
                    _page=rec.page,
                    _end_page=rec.end,
                    _path=f"/records/{rec.kind}/{rec.id}",
                    _method=method,
                    _record_url=evidence(doc, rec.cells[0])["viewer_url"],
                    _computed_total=rec.computed,
                    _total_status=rec.status,
                    **data,
                )
            )
        # Keep Python dictionaries bounded even while validating the entire snapshot.
        if len(rows) >= 1024:
            batches.append(pa.RecordBatch.from_pylist(rows, schema=schema))
            rows.clear()
    if rows:
        batches.append(pa.RecordBatch.from_pylist(rows, schema=schema))
    return pa.Table.from_batches(batches, schema=schema)


@lru_cache(maxsize=4)
def native(key: bytes, spec: Plan) -> pa.Table:
    """Materialize one checked native relation per snapshot and request."""
    if spec.kind:
        groups = discovered(key)
        if spec.kind not in groups:
            if not groups:
                raise ValueError(
                    "No record types detected in this PDF. Inspect fields for a starts_with label or lines for text."
                )
            choices = ", ".join(repr(name) for name in sorted(groups))
            raise ValueError(
                f"Unknown record kind {spec.kind!r}. Available kinds: {choices}. "
                "Query record_types to explore detected records."
            )
        records = groups[spec.kind]
    else:
        records = group(document(key), spec.start, spec.end, spec.parent_start)
        records = [r for r in records if r.kind != "line_item"]
    if not records and not spec.columns:
        raise ValueError("No records found for that label. Inspect fields or specify columns for an empty result.")
    return render(key, spec, records)


_QUERY = "SELECT _page, report_type FROM pdf_extractor.main.read_records(starts_with := 'Report type') ORDER BY _page"
_DESC = (
    "Query record_types for available kinds. Read records.<kind> directly or use kind for validation. "
    "Use starts_with to group repeated labels yourself. "
    "Inspect record_fields for source values and record_issues for warnings. Strict checks the whole selection. "
    "Vision sends one page only on explicit execution. Native discovery never uses a model."
)


@init_single_worker
class ReadRecords(TableFunctionGenerator[RecordArgs, Offset]):
    """Read labeled blocks, typed values or their evidence."""

    class Meta:
        """Publish an executable example against the built-in report."""

        name = "read_records"
        description = _DESC
        tags = {
            **tags("Read labeled records", _DESC, _QUERY),
            "vgi.example_queries": json.dumps(
                [
                    {"description": "Read repeated labels with their source pages", "sql": _QUERY},
                    {
                        "description": "Count labeled blocks from the records schema",
                        "sql": "SELECT count(*) FROM pdf_extractor.records.read_records(starts_with := 'Report type')",
                    },
                ]
            ),
            "vgi.result_dynamic_columns_md": """Each normalized label adds a typed column.

| Name | Type | Description |
| --- | --- | --- |
| _record_id | VARCHAR | Identifier within the document |
| _parent_id | VARCHAR | Parent identifier for linked records |
| _kind | VARCHAR | Record type |
| _page | INTEGER | First physical page |
| _end_page | INTEGER | Last physical page |
| _path | VARCHAR | Record location |
| _method | VARCHAR | Source of evidence |
| _model | VARCHAR | Requested vision model |
| _confidence | VARCHAR | Rule-based confidence |
| _validation | VARCHAR | Review status |
| _total_status | VARCHAR | Invoice comparison status |
| _computed_total | VARCHAR | Exact sum of line amounts |
| _record_url | VARCHAR | Link to the first field |
| report_type | VARCHAR | Example field on the bundled PDF |
""",
            "vgi.executable_examples": json.dumps(
                [
                    {
                        "description": "Read both report labels",
                        "sql": _QUERY,
                        "expected_result": [[1, "Fictional sales example"], [2, "Fictional sales example"]],
                    }
                ]
            ),
        }
        examples = [FunctionExample(sql=_QUERY, description="Read each report type with its source page")]

    @classmethod
    def on_bind(cls, params: BindParams[RecordArgs]) -> BindResponse:
        """Never transmit a page while resolving a schema."""
        key = params.attach_opaque_data
        spec = plan(key, params.args)
        assert key
        schema = (
            _schema({n: _type(t) for n, t in spec.columns}, spec.output) if spec.vision else native(key, spec).schema
        )
        return BindResponse(output_schema=schema)

    @classmethod
    def initial_state(cls, params: ProcessParams[RecordArgs]) -> Offset:
        """Start at the first record."""
        return Offset()

    @classmethod
    def process(cls, params: ProcessParams[RecordArgs], state: Offset, out: OutputCollector) -> None:
        """Emit bounded batches from the same validated selection."""
        key = params.attach_opaque_data
        spec = plan(key, params.args)
        assert key
        if spec.vision:
            if state.offset:
                out.finish()
                return
            from .record_vision import vision_records

            table = render(key, spec, vision_records(key, spec))
            if len(table) > 1024:
                raise ValueError("Vision output exceeds one page of records.")
        else:
            table = native(key, spec)
        part = table.slice(state.offset, 1024)
        if not len(part):
            out.finish()
            return
        batch = part.to_batches()[0]
        out.emit(batch)
        state.offset += len(batch)
