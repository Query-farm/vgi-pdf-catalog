"""Reconcile printed sums against detail cells, keeping both amounts for review."""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal, localcontext
from typing import Any

import pyarrow as pa

from .analysis import currencies, number
from .meta import column


def amount(raw: Any) -> Decimal | None:
    """Treat a blank, unreadable cell or percentage as missing evidence, never zero."""
    text = str(raw) if raw is not None else ""
    value = number(text) if "%" not in text else None
    return Decimal(value) if value is not None else None


def compare(printed: Any, details: Iterable[Any]) -> tuple[str, str | None]:
    """Sum exactly, allowing enough digits for every accepted input and the grid size limit."""
    with localcontext() as ctx:
        ctx.prec = 120
        units = currencies(str(printed))
        total = Decimal(0)
        count = 0
        for value in details:
            count += 1
            units.update(currencies(str(value)))
            part = amount(value)
            if part is None or len(units) > 1:
                return "incomplete", None
            total += part
        if not count:
            return "incomplete", None
        result = amount(printed)
        status = "incomplete" if result is None else "matched" if total == result else "mismatch"
        return status, format(total, "f")


def require_match(status: str, location: str, *, strict: bool, totals: bool) -> None:
    """Do not allow an excluded or invalid summary to hide a failed reconciliation."""
    if status != "matched" and (strict or not totals):
        raise ValueError(
            f"Total check {status} at {location}. Inspect with include_totals := true, validation := 'review'."
        )


def audit_fields(names: list[str]) -> list[pa.Field[Any]]:
    """Represent computed amounts as exact decimal text even beyond DuckDB's decimal precision."""
    return [
        column(
            "_total_status", pa.string(), "matched, mismatch, incomplete or possible_total. NULL for ordinary detail."
        ),
        column("_detail_count", pa.int32(), "Number of contributing detail rows or pivot cells."),
        *[
            column("_sum_" + name, pa.string(), f"Exact sum of contributing {name} values as decimal text.")
            for name in names
        ],
    ]


def reconcile(table: pa.Table, columns: str, *, strict: bool, totals: bool) -> pa.Table:
    """Recompute consecutive subtotals and whole-table totals without summing a printed total twice."""
    names = [name.strip().lower() for name in columns.split(",")]
    if len(set(names)) != len(names) or any(n.startswith("_") or n not in table.column_names for n in names):
        raise ValueError("sum_columns needs unique comma-separated data column names. Inspect DESCRIBE first.")
    data = table.select(["_row_type", "_page", "_row", *names]).to_pydict()
    details: list[int] = []
    start = 0
    found = False
    fields = audit_fields(names)
    checks: dict[str, list[Any]] = {f.name: [None] * len(table) for f in fields}
    for i, kind in enumerate(data["_row_type"]):
        candidate = kind == "detail"
        if candidate and (i != len(table) - 1 or len(names) < 2 or len(details) < 2):
            details.append(i)
            continue
        if kind == "grand_total" and i != len(table) - 1:
            raise ValueError("Expected a single grand total at the end. Inspect row_roles before checking sums.")
        group = details[start:] if kind == "subtotal" else details
        count = len(group)
        statuses = []
        for name in names:
            values = data[name]
            status, computed = compare(values[i], (values[j] for j in group))
            statuses.append(status)
            checks["_sum_" + name][i] = computed
        status = "mismatch" if "mismatch" in statuses else "incomplete" if "incomplete" in statuses else "matched"
        if candidate:
            # A coincidental match must never cause us to drop an unlabeled record.
            details.append(i)
            if status != "matched":
                for name in names:
                    checks["_sum_" + name][i] = None
                continue
            status = "possible_total"
        else:
            start = len(details)
        found = True
        checks["_detail_count"][i] = count
        checks["_total_status"][i] = status
        require_match(status, f"page {data['_page'][i]}, row {data['_row'][i]}", strict=strict, totals=totals)
    if not found:
        raise ValueError("No totals found to check. Inspect row labels or omit sum_columns.")
    for field in fields:
        table = table.append_column(field, pa.array(checks[field.name], type=field.type))
    return table if totals else table.take(pa.array(details, type=pa.int64()))
