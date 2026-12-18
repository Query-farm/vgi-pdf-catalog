"""Explicit one-page transcription with independent, ordered field comparisons."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from .document import document
from .providers import ask
from .records import KNOWN, Record, _id, group
from .structure import Row
from .vision import bounds

if TYPE_CHECKING:
    from .read_records import Plan


def vision_records(key: bytes, spec: Plan) -> list[Record]:
    """Use the configured provider only during execution. Never trust a model-supplied identity or link."""
    doc = document(key)
    page = spec.page
    info = doc.rows["pages"][page - 1]
    names = [name for name, _ in spec.columns]
    item = {
        "type": "object",
        "properties": {
            "value": {"type": "string"},
            "box": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4},
        },
        "required": ["value", "box"],
        "additionalProperties": False,
    }
    row = {"type": "object", "properties": dict.fromkeys(names, item), "required": names, "additionalProperties": False}
    schema = {
        "type": "object",
        "properties": {"records": {"type": "array", "items": row}},
        "required": ["records"],
        "additionalProperties": False,
    }
    prompt = (
        "Transcribe repeated labeled records in reading order. Each record starts at the label "
        + json.dumps(spec.start)
        + ". Labels use underscores for spaces. Extract "
        + json.dumps(names)
        + ". Preserve original values and punctuation. Give the box of each visible field. "
        "Use an empty string and [0,0,0,0] for a missing field. Never copy a value across records. "
        "Return an empty records array if none are present."
    )

    def validate(reply: Row) -> None:
        blocks = reply.get("records")
        if (
            set(reply) != {"records"}
            or not isinstance(blocks, list)
            or len(blocks) > 100
            or len(blocks) * len(names) > 1024
        ):
            raise ValueError("Invalid or oversized vision record response.")
        for block in blocks:
            if not isinstance(block, dict) or set(block) != set(names):
                raise ValueError("Vision record labels differ from requested columns.")
            for name, entry in block.items():
                if (
                    not isinstance(entry, dict)
                    or set(entry) != {"value", "box"}
                    or not isinstance(entry["value"], str)
                    or len(entry["value"]) > 2048
                ):
                    raise ValueError("Invalid vision record field.")
                if entry["value"].strip():
                    bounds(entry["box"], info)
                elif name == spec.start or entry["box"] != [0, 0, 0, 0]:
                    raise ValueError("Missing record identifier or invalid box for an empty field.")

    reference = [r for r in group(doc, spec.start) if not r.parent and r.page == page]
    cfg, reply = ask(key, page, prompt, schema, validate)
    if reference and not reply["records"]:
        raise ValueError("Vision omitted every locally detected record on this page. Inspect native fields.")
    result = []
    for i, block in enumerate(reply["records"]):
        anchor = reference[i] if i < len(reference) else None
        matched = bool(anchor and len(reference) == len(reply["records"]) and not anchor.issues and anchor.end == page)
        cells = []
        for name in [spec.start, *(n for n in names if n != spec.start)]:
            entry = block[name]
            value = entry["value"].strip()
            existing = [e for e in anchor.cells if e["key"] == name and e["page"] == page] if anchor else []
            source: Row = {}
            if len(existing) == 1 and value and value == str(existing[0]["value"]).strip():
                source = existing[0]
            else:
                matched = False
            cells.append(
                {
                    **(source or (bounds(entry["box"], info) if value else {})),
                    "name": source.get("name", name),
                    "key": name,
                    "value": value,
                    "page": page,
                    "method": cfg.kind,
                    "status": "matched" if source else "unverified",
                }
            )
        identifier = anchor.id if matched and anchor else _id(doc, f"vision:{page}:{spec.start}:{i}")
        record = Record(KNOWN.get(spec.start, "entry"), identifier, cells, model=cfg.model)
        if not matched:
            record.warn("conflict" if reference else "vision_only")
        result.append(record)
    return result
