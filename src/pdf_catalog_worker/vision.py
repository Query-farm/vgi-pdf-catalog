"""Image extraction contracts and independent comparisons against PDF or OCR evidence."""

from __future__ import annotations

import json
import re
from typing import Any

from .datasets import Rows
from .document import Grid, document
from .providers import ask
from .structure import BOX, Row, box
from .validation import reference_grid

_BOX = {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4}
_STRINGS = {"type": "array", "items": {"type": "string"}}
_TABLE = {
    "type": "object",
    "properties": {"box": _BOX, "headers": _STRINGS, "rows": {"type": "array", "items": _STRINGS}},
    "required": ["box", "headers", "rows"],
    "additionalProperties": False,
}


def bounds(value: Any, info: Row) -> Row:
    """Convert normalized model coordinates into top-left page points."""
    if (
        not isinstance(value, list)
        or len(value) != 4
        or not all(type(n) is int and 0 <= n <= 1000 for n in value)
        or value[0] >= value[2]
        or value[1] >= value[3]
    ):
        raise ValueError("Invalid vision bounding box.")
    return {
        name: v * info[axis] / 1000
        for name, v, axis in zip(BOX, value, ("width", "height", "width", "height"), strict=True)
    }


def _same(a: str | None, b: str | None) -> bool:
    return " ".join((a or "").split()) == " ".join((b or "").split())


def vision_fields(key: bytes, page: int, names: list[str]) -> Rows:
    """Ask for exact visible values and report corroboration separately from the model's answer."""
    doc = document(key)
    info = doc.rows["pages"][page - 1]
    item = {
        "type": "object",
        "properties": {"value": {"type": "string"}, "box": _BOX},
        "required": ["value", "box"],
        "additionalProperties": False,
    }
    schema = {
        "type": "object",
        "properties": dict.fromkeys(names, item),
        "required": names,
        "additionalProperties": False,
    }
    task = (
        "Find these named fields in the image: "
        + json.dumps(names)
        + ". Return the exact visible value and its box for each field. "
        "If missing, return an empty string and [0,0,0,0]. Preserve punctuation and symbols."
    )

    def check(reply: Row) -> None:
        if set(reply) != set(names):
            raise ValueError("Vision response fields differ from the request.")
        for entry in reply.values():
            if (
                not isinstance(entry, dict)
                or set(entry) != {"value", "box"}
                or not isinstance(entry.get("value"), str)
                or len(entry["value"]) > 2048
            ):
                raise ValueError("Invalid field value in vision response.")
            if entry["value"].strip() or entry["box"] != [0, 0, 0, 0]:
                bounds(entry.get("box"), info)

    cfg, reply = ask(key, page, task, schema, check)
    results: Rows = []
    lines = [line for line in doc.rows["lines"] if line["page"] == page]
    for name in names:
        answer = reply[name]
        value = answer["value"].strip()
        result: Row = {
            "page": page,
            "name": name,
            "source": cfg.kind,
            "model": cfg.model,
            "text_source": info["text_source"],
            "status": "missing",
        }
        if value:
            result.update(value=value, status="vision_only", **bounds(answer["box"], info))
            exact = [f for f in doc.rows["fields"] if f["page"] == page and f["name"].casefold() == name.casefold()]
            if exact:
                match = exact[0]
                result.update(
                    status="matched" if all(_same(f["value"], value) for f in exact) else "conflict",
                    evidence=match["value"],
                    line_no=match["line_no"],
                )
            else:
                pattern = r"(?<!\w)(?<!\d[.,/-])" + re.escape(value) + r"(?!\w|[.,/-]\d)"
                hits = [line for line in lines if re.search(pattern, line["text"])]
                if len(hits) == 1:
                    result.update(status="quoted", line_no=hits[0]["line_no"])
            if result.get("line_no"):
                line = lines[result["line_no"] - 1]
                result.update(evidence=line["text"], ocr_confidence=line.get("ocr_confidence"))
                if result["status"] in ("matched", "quoted"):
                    result.update(**box(line))
        results.append(result)
    return results


def vision_grid(
    key: bytes,
    page: int,
    selector: str,
    requested: list[str] | None = None,
    *,
    source: list[str] | None = None,
    target: int | None = None,
) -> tuple[Grid, Rows]:
    """Transcribe one visible table and preserve the distinction between predicted and detected rows."""
    doc = document(key)
    if not 1 <= page <= len(doc.rows["pages"]):
        raise ValueError("Vision requires a valid page number")
    info = doc.rows["pages"][page - 1]
    if not selector.strip() or len(selector) > 800:
        raise ValueError("Provide a nonempty extraction request up to 800 characters.")
    task = (
        "Transcribe one table matching "
        + json.dumps(selector)
        + ". Include every data row in original order, excluding the header. "
        "Return the bounding box of the entire table, headers and rows of strings. "
        "Use an empty string for each missing cell. "
        "Preserve exact cell text. If no matching table exists, return empty headers and rows."
    )
    schema = _TABLE
    if requested:
        task = (
            "Read the page image and fulfill this request: "
            + json.dumps(selector)
            + ". Produce one object per data row using the specified keys in this order: "
            + json.dumps(requested)
            + ". Transcribe the exact visible values as strings. Omit headings and totals. "
            "Leave missing values empty. Return a box for the entire table and rows."
        )
        item = {
            "type": "object",
            "properties": {name: {"type": "string"} for name in requested},
            "required": requested,
            "additionalProperties": False,
        }
        schema = {
            "type": "object",
            "properties": {"box": _BOX, "rows": {"type": "array", "items": item}},
            "required": ["box", "rows"],
            "additionalProperties": False,
        }

    def matrix(reply: Row) -> Grid:
        if set(reply) != ({"box", "rows"} if requested else {"box", "rows", "headers"}):
            raise ValueError("Unexpected vision table response keys.")
        head = requested or reply.get("headers")
        body = reply.get("rows")
        if not isinstance(head, list) or not 1 <= len(head) <= 128 or not isinstance(body, list) or len(body) > 1000:
            raise ValueError("No usable vision table or size limit exceeded.")
        if requested:
            if any(not isinstance(entry, dict) or set(entry) != set(requested) for entry in body):
                raise ValueError("Vision columns differ from the requested schema.")
            body = [[item[k] for k in requested] for item in body]
        if any(
            not isinstance(row, list)
            or len(row) != len(head)
            or any(not isinstance(v, str) or len(v) > 4096 for v in row)
            for row in [head, *body]
        ):
            raise ValueError("Expected a rectangular table of strings from vision.")
        bounds(reply.get("box"), info)

        return [[*head], *body]

    def check(reply: Row) -> None:
        matrix(reply)

    cfg, reply = ask(key, page, task, schema, check)
    grid = matrix(reply)
    g, reference = reference_grid(doc, page, grid, requested, source, target)
    coordinates = bounds(reply["box"], info)
    rows: Rows = []
    for r, line in enumerate(grid[1:], 2):
        status = "vision_only"
        if g:
            same = r <= len(reference) and all(_same(a, b) for a, b in zip(line, reference[r - 1], strict=True))
            status = "matched" if same and len(grid) == len(reference) else "conflict"
        rows.append(
            {
                "_page": page,
                "_table": g["table_no"] if g else None,
                "_row": r,
                "_source": cfg.kind,
                "_model": cfg.model,
                "_validation": status,
                "_reference": g["grid_source"] if g else None,
                **{"_" + k: v for k, v in coordinates.items()},
            }
        )
    return grid, rows
