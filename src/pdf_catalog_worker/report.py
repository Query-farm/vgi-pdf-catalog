"""Interpret stacked headings in one ruled statistical table without changing its raw cells."""

from __future__ import annotations

import re

from .analysis import role
from .document import Grid, headers
from .validation import unambiguous

_AMOUNT = re.compile(r"[+-]?(?:[0-9]+|[1-9][0-9]{0,2}(?:,[0-9]{3})+)(?:\.[0-9]+)?")
_HINT = "Inspect cells or use the default layout with header_row and last_row."


def _record(line: list[str | None], missing: frozenset[str]) -> bool:
    measures = [(v or "").strip() for v in line[1:]]
    return bool((line[0] or "").strip()) and sum(v in missing or bool(_AMOUNT.fullmatch(v)) for v in measures) >= 2


def report_rows(
    grid: Grid, totals: bool, missing: frozenset[str] = frozenset()
) -> tuple[list[str], list[tuple[int, str, list[str | None]]]]:
    """Combine stacked headings, drop empty spacers and preserve physical source row numbers."""
    lines = [(r, line) for r, line in enumerate(grid, 1) if any((v or "").strip() for v in line)]
    start = next((i for i, (_, line) in enumerate(lines) if _record(line, missing)), 0)
    if not start or start + 1 >= len(lines) or not _record(lines[start + 1][1], missing):
        raise ValueError("Report layout requires a heading and two consecutive labeled numeric rows. " + _HINT)
    # A spanning caption can occupy a single cell above the column headings.
    head = lines[:start]
    while len(head) > 1 and not (head[0][1][0] or "").strip() and sum(bool((s or "").strip()) for s in head[0][1]) == 1:
        head = head[1:]
    if any(_AMOUNT.fullmatch((v or "").strip()) for _, line in head for v in line[1:]):
        raise ValueError("Ambiguous numbers in report headings. " + _HINT)
    cols = [i for i in range(len(grid[0])) if any((line[i] or "").strip() for _, line in lines[start:])]
    raw = [" ".join(word for _, line in head for word in (line[i] or "").split()) for i in range(len(grid[0]))]
    if any(s and i not in cols for i, s in enumerate(raw)):
        raise ValueError("A labeled report column has no values. " + _HINT)
    labels: list[str | None] = [raw[i] for i in cols]
    if not unambiguous(labels):
        raise ValueError("Report columns need complete and unique headings. " + _HINT)
    result = []
    for r, line in lines[start:]:
        kind = role(line, [])
        if not _record(line, missing) or kind not in ("detail", "subtotal", "grand_total"):
            raise ValueError(f"Unrecognized report row {r}. " + _HINT)
        if any("\n" in (v or "").strip() for v in line[1:]):
            raise ValueError(f"Multiple values in report row {r}. " + _HINT)
        if totals or kind == "detail":
            result.append((r, kind, [None if i and (line[i] or "").strip() in missing else line[i] for i in cols]))
    if not result:
        raise ValueError("Report has no detail rows. " + _HINT)
    return headers(labels), result


def ungroup(value: str | None) -> str | None:
    """Remove only well-formed US digit grouping for type inference."""
    if value and "," in value and _AMOUNT.fullmatch(value.strip()):
        return value.replace(",", "")
    return value
