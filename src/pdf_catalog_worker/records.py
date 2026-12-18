"""Group printed evidence into bounded records without consulting a model."""

from __future__ import annotations

import hashlib
import itertools
import re
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
from functools import lru_cache

from .analysis import currencies, number
from .datasets import Rows
from .document import MAX_ITEMS, Document, document
from .structure import Row, box

ANCHORS = {
    "invoice": ("invoice_number", "invoice_no", "invoice_id"),
    "employee": ("employee_id", "employee_number", "employee_no"),
    "permit": ("permit_number", "permit_no", "permit_id"),
    "product": ("sku", "product_code", "product_id"),
    "claim": ("claim_number", "claim_no", "claim_id"),
    "statement": ("statement_id", "statement_number"),
    "shipment": ("shipment_number", "shipment_id", "tracking_number"),
    "case_file": ("case_tracking_number", "case_number", "case_id"),
    "application": ("application_number", "application_id"),
    "policy": ("policy_number", "policy_id"),
    "account": ("account_number", "account_id"),
}
KNOWN = {name: kind for kind, names in ANCHORS.items() for name in names}
TOTALS = ("invoice_total", "grand_total", "total", "amount_due", "total_due")
MEASURES = {*TOTALS, "annual_salary", "salary", "price", "amount", "quantity", "unit_price", "line_total"}
MAX_FIELDS = 64


def slug(name: str) -> str:
    """Normalize whitespace, punctuation and case while preserving identifiers as strings."""
    name = re.sub(r"#\s*$", " number", name) if name.strip() != "#" else name
    key = re.sub(r"[\W_]+", "_", name.casefold()).strip("_")
    return "c_" + key if key[:1].isdigit() else key


@dataclass
class Record:
    """One anchor and the original, possibly conflicting, observations in its scope."""

    kind: str
    id: str
    cells: Rows
    parent: str | None = None
    issues: list[tuple[str, str]] = field(default_factory=list)
    status: str | None = None
    computed: str | None = None
    model: str | None = None
    last_child_page: int = 0

    @property
    def page(self) -> int:
        """First physical source page."""
        return int(self.cells[0]["page"])

    @property
    def end(self) -> int:
        """Last page with evidence, including attached child tables."""
        return max(self.last_child_page, max(int(v["page"]) for v in self.cells))

    def warn(self, reason: str, name: str = "") -> None:
        """Retain distinct per-record diagnostics without copying sensitive field values."""
        if (reason, name) not in self.issues:
            self.issues.append((reason, name))


_CONTACT = re.compile(r"^(?:\+?1[ .-]?)?(?:\([0-9]{3}\)|[0-9]{3})[ .-]?[0-9]{3}[ .-][0-9]{4}(?=\s|$)")
_DATE = re.compile(r"^(?:[0-9]{4}[-/][0-9]{1,2}[-/][0-9]{1,2}|[0-9]{1,2}[-/][0-9]{1,2}[-/][0-9]{4})(?=\s|$)")
_INVOICE_TITLE = re.compile(r"^(Invoice)\s+(INV[-/][A-Z0-9./_-]*[0-9])$", re.I)


_WRAPPED = re.compile(r"^(\(\d{3}\)\s*\d{3}-)(?:\s|$)")


def _wrapped_phone(item: Row, words: Rows, below: Rows, prefix: str) -> Row:
    """Join a wrapped number only when the local column and all ten digits are unambiguous."""
    unknown = {**item, "uncertain_value": True}
    if not below or not re.fullmatch(r"[0-9]{4}", below[0]["text"]) or abs(below[0]["x0"] - item["x0"]) > 5:
        return unknown
    if len(below) > 1 and below[1]["x0"] - below[0]["x1"] < 22:
        return unknown
    for i, word in enumerate(words):
        if word["text"].endswith("-") and "".join(w["text"] for w in words[: i + 1]) == "".join(
            f"{item['name']}:{prefix}".split()
        ):
            if i + 1 < len(words) and words[i + 1]["x0"] - word["x1"] < 22:
                return unknown
            return {**item, "value": prefix + below[0]["text"], "x1": word["x1"], "bottom": below[0]["bottom"]}
    return unknown


def _separate_value(item: Row, words: Rows, below: Rows) -> Row:
    """Accept a complete phone/date prefix only when the next text starts across a column gap."""
    key = slug(item["name"])
    value = item["value"] or ""
    if key in ("phone", "telephone", "fax", "tel", "phone_number", "fax_number"):
        if wrap := _WRAPPED.match(value):
            return _wrapped_phone(item, words, below, wrap[1])
        match = _CONTACT.match(value)
    elif key.endswith("_date") or key == "date":
        match = _DATE.match(value)
    else:
        return item
    if not match or match.end() == len(value):
        return item
    suffix = value[match.end() :].strip()
    if re.match(r"^(?:ext\.?|extension|x)\s*\d+$", suffix, re.I):
        return item
    uncertain = {**item, "uncertain_value": True}
    if not suffix or not suffix[0].isalpha() or re.search(r"\d", suffix):
        return uncertain
    # A conjunction may introduce an alternative value. Require independent evidence
    # of the same column break on the following line before separating it.
    conjunction = re.match(r"^(?:and|or|to|through|thru|until|at|ext|extension)\b", suffix, re.I)
    prefix = "".join(f"{item['name']}:{match[0]}".split())
    actual = "".join(w["text"] for w in words)
    if actual != prefix + "".join(suffix.split()):
        return uncertain
    offset = 0
    for w, nxt in itertools.pairwise(words):
        offset += len(w["text"])
        if offset == len(prefix) and nxt["x0"] - w["x1"] >= max(10, 0.55 * (w["bottom"] - w["top"])):
            if conjunction and not any(
                abs(right["x0"] - nxt["x0"]) <= 4 and right["x0"] - left["x1"] >= 22
                for left, right in itertools.pairwise(below)
            ):
                return uncertain
            return {**item, "value": match[0], "x1": w["x1"]}
    return uncertain


def _stacked(item: Row, words: Rows, below: Rows) -> Rows:
    """Read one row of aligned values under two or more labels ending with colons."""
    if not below or not words or not words[-1]["text"].endswith(":"):
        return []
    labels: Rows = []
    start = 0
    for i, w in enumerate(words):
        if w["text"].endswith(":"):
            if start and words[start]["x0"] - words[start - 1]["x1"] < 16:
                return []
            text = " ".join(v["text"] for v in words[start : i + 1])[:-1].strip()
            if not text or len(text) > 60 or not text[0].isalpha():
                return []
            labels.append({"name": text, "x0": words[start]["x0"], "x1": w["x1"]})
            start = i + 1
    if not 2 <= len(labels) <= 8 or any(":" in w["text"] for w in below):
        return []
    parts = []
    pos = 0
    for i, label in enumerate(labels):
        if pos >= len(below) or abs(below[pos]["x0"] - label["x0"]) > 5:
            return []
        begin = pos
        limit = labels[i + 1]["x0"] - 5 if i + 1 < len(labels) else float("inf")
        while pos < len(below) and below[pos]["x1"] < limit:
            pos += 1
        if begin == pos:
            return []
        segment = below[begin:pos]
        parts.append(
            {
                **item,
                **label,
                "value": " ".join(w["text"] for w in segment),
                "x1": max(label["x1"], segment[-1]["x1"]),
                "bottom": max(w["bottom"] for w in segment),
            }
        )
    return parts if pos == len(below) else []


def _split_pairs(item: Row, words: Rows) -> Rows:
    """Separate pairs sharing a line only at a wide gap before a complete new label."""
    parts: list[Rows] = []
    start = 0
    for i, word in enumerate(words):
        if i and word["x0"] - words[i - 1]["x1"] >= min(22, max(12, 1.3 * (word["bottom"] - word["top"]))):
            segment = words[start:i]
            following = words[i : i + 6]
            if any(w["text"].endswith(":") for w in segment[:-1]) and any(w["text"].endswith(":") for w in following):
                parts.append(segment)
                start = i
    if not parts:
        return [item]
    parts.append(words[start:])
    original = f"{item['name']}:{item['value']}"
    if "".join(original.split()) != "".join(w["text"] for w in words):
        return [item]
    result = []
    for segment in parts:
        text = " ".join(w["text"] for w in segment)
        name, sep, value = text.partition(":")
        if not sep or not value.strip() or not name.strip() or len(name) > 60 or not any(c.isalpha() for c in name):
            return [item]
        result.append(
            {**item, "name": name.strip(), "value": value.strip(), "x0": segment[0]["x0"], "x1": segment[-1]["x1"]}
        )
    return result


def _boundary_lines(doc: Document, labels: set[str]) -> Rows:
    """Keep unfilled anchor lines so their following fields cannot enter the preceding record."""
    seen = {(f["page"], f["line_no"]) for f in doc.rows["fields"]}
    extras = []
    for line in doc.rows["lines"]:
        if line.get("in_grid") or (line["page"], line["line_no"]) in seen:
            continue
        text = line["text"].strip()
        if (title := _INVOICE_TITLE.fullmatch(text)) and "invoice_number" in labels:
            label, value = title.groups()
        elif text.endswith((":", "\uff1a")) and len(text) <= 61:
            label, value = text[:-1].strip(), ""
        elif "#" in text and (m := re.fullmatch(r"([^:#]{1,58}#)\s*([A-Za-z0-9][-A-Za-z0-9./_]{0,62})", text)):
            label, value = m.groups()
        else:
            continue
        if title or slug(label) in labels:
            extras.append(
                {
                    **box(line),
                    "page": line["page"],
                    "line_no": line["line_no"],
                    "source": "printed",
                    "name": label,
                    "title_id": bool(title),
                    "value": value,
                }
            )
    return extras


def _events(doc: Document, labels: set[str]) -> Rows:
    scores = {(r["page"], r["line_no"]): r.get("ocr_confidence") for r in doc.rows["lines"]}
    # A repeated footer with a page number often looks like a spaced numeric field.
    footers: dict[str, set[int]] = defaultdict(set)
    for item in doc.rows["fields"]:
        page = item["page"]
        if (
            item["source"] == "spacing"
            and (item["top"] or 0) > 0.9 * doc.rows["pages"][page - 1]["height"]
            and item["value"] == str(page)
        ):
            footers[item["name"]].add(page)
    result = []
    lines = {(r["page"], r["line_no"]): r for r in doc.rows["lines"]}
    by_page: dict[int, tuple[list[float], Rows]] = {}
    page_words: dict[int, Rows] = defaultdict(list)
    for word in doc.rows["words"]:
        page_words[word["page"]].append(word)
    for i, item in enumerate(itertools.chain(doc.rows["fields"], _boundary_lines(doc, labels))):
        name = item["name"]
        if (
            len(footers.get(name, ())) >= 2
            and item["source"] == "spacing"
            and item["page"] in footers[name]
            and item["value"] == str(item["page"])
            and item["top"] > 0.9 * doc.rows["pages"][item["page"] - 1]["height"]
        ):
            continue
        if item["source"] == "acroform":
            name = name.rsplit(".", 1)[-1]
        page = item["page"]
        method = (
            "ocr"
            if item["source"] != "acroform" and doc.rows["pages"][page - 1]["text_source"] == "ocr"
            else item["source"]
        )
        pieces = [item]
        if item["source"] == "printed" and item.get("top") is not None:
            if page not in by_page:
                words = sorted(page_words[page], key=lambda w: w["top"] + w["bottom"])
                by_page[page] = ([(w["top"] + w["bottom"]) / 2 for w in words], words)
            centers, words = by_page[page]
            nearby = words[bisect_left(centers, item["top"]) : bisect_left(centers, item["bottom"])]
            ordered = sorted(nearby, key=lambda w: w["x0"])
            text = str(item.get("value") or "")
            below: Rows = []
            if text.endswith(":") or _WRAPPED.match(text) or _CONTACT.match(text):
                next_line = lines.get((page, item["line_no"] + 1))
                if (
                    method == "printed"
                    and next_line
                    and not next_line.get("in_grid")
                    and 0 <= next_line["top"] - item["bottom"] <= item["bottom"] - item["top"]
                ):
                    adjacent = words[bisect_left(centers, next_line["top"]) : bisect_left(centers, next_line["bottom"])]
                    below = sorted(adjacent, key=lambda w: w["x0"])
            if ":" in text:
                pieces = _split_pairs(item, ordered)
                if (
                    text.endswith(":")
                    and len(pieces) == 1
                    and "".join(f"{name}:{text}".split()) == "".join(w["text"] for w in ordered)
                ):
                    pieces = _stacked(item, ordered, below) or pieces
            elif not item.get("title_id"):
                pieces = [_separate_value(item, ordered, below)]
        for j, piece in enumerate(pieces):
            field_key = "invoice_number" if item.get("title_id") else slug(piece["name"] if len(pieces) > 1 else name)
            result.append(
                {
                    **piece,
                    "key": field_key,
                    "index": f"line:{page}:{piece['line_no']}:{j}" if piece["line_no"] is not None else f"widget:{i}",
                    "method": method,
                    "score": scores.get((page, item["line_no"])),
                }
            )
    for g in doc.rows["tables"]:
        result.append({"page": g["page"], "top": g["top"], "x0": g["x0"], "grid": g, "key": ""})
    return sorted(result, key=lambda e: (e["page"], e.get("top") or 0, e.get("x0") or 0))


def _anchors(events: Rows) -> dict[str, str]:
    """Discover known identifiers, then repeated unfamiliar labels with a recurring companion."""
    fields = [e for e in events if e["key"]]
    counts = Counter(e["key"] for e in fields)
    # A product code or account number inside an invoice is often a field of that invoice.
    found = {k: KNOWN[k] for k in counts if k in KNOWN}
    if found:
        if "invoice" in found.values():
            found = {k: t for k, t in found.items() if t not in ("product", "account")}
        return found
    pairs = Counter(
        (first["key"], second["key"])
        for first, second in itertools.pairwise(fields)
        if first["key"] != second["key"] and len(first["key"]) <= 60
    )
    for (key, _), count in pairs.items():
        if count >= 2:
            kind = re.sub(r"_(id|number|no|code)$", "", key)
            return {
                key: kind if kind != key and re.fullmatch("[a-z][a-z0-9_]*", kind) and kind != "line_item" else "entry"
            }
    return {}


def _id(doc: Document, token: str) -> str:
    return hashlib.sha256((doc.rows["document"][0]["sha256"] + ":" + token).encode()).hexdigest()[:32]


def _items(doc: Document, g: Row, parent: Record) -> list[Record]:
    page, num = g["page"], g["table_no"]
    mapping = {
        "description": ("description", "item", "product", "service", "item_description"),
        "quantity": ("qty", "quantity", "units"),
        "unit_price": ("unit_price", "price", "rate", "unit_cost"),
        "line_total": ("amount", "line_total", "extended_price", "total"),
    }
    head = [slug(s or "") for s in g["head"]]
    matches = {k: [i for i, v in enumerate(head) if v in aliases] for k, aliases in mapping.items()}
    if not all(matches[k] for k in ("description", "quantity", "unit_price")):
        return []
    if any(len(indices) > 1 for indices in matches.values()):
        parent.warn("ambiguous_line_columns")
        return []
    low_ocr = False
    if g["grid_source"] == "ocr":
        scores = [
            w["ocr_confidence"]
            for w in doc.rows["words"]
            if w["page"] == page and g["x0"] <= w["x0"] <= g["x1"] and g["top"] <= w["top"] <= g["bottom"]
        ]
        low_ocr = not scores or min(scores) < 60
    result = []
    for row, (line, role) in enumerate(zip(doc.matrices[page, num], g["roles"], strict=True), 1):
        if role in ("header", "blank", "subtotal", "grand_total"):
            continue
        if role != "detail":
            parent.warn("uncertain_line_boundary")
            continue
        cells = []
        for name, indices in matches.items():
            if not indices:
                continue
            col = indices[0]
            bounds = g["_boxes"][row - 1][col] if g["_boxes"] else None
            cell: Row = {
                "key": name,
                "name": g["head"][col],
                "value": line[col],
                "page": page,
                "table_no": num,
                "row_no": row,
                "col_no": col + 1,
                "method": g["grid_source"],
            }
            if bounds:
                cell.update(zip(("x0", "top", "x1", "bottom"), bounds, strict=True))
            cells.append(cell)
        rec = Record("line_item", _id(doc, f"cell:{page}:{num}:{row}"), cells, parent.id)
        if low_ocr:
            rec.warn("low_ocr")
        result.append(rec)
    return result


def numeric(value: str | None) -> Decimal | None:
    """Accept exact printed amounts without interpreting percentages as money."""
    text = (value or "").strip()
    if text.startswith(("△", "▲")):
        text = "-" + text[1:].strip()
    normalized = number(text) if "%" not in text else None
    return Decimal(normalized) if normalized is not None else None


def _reconcile(parent: Record, children: list[Record]) -> None:
    totals = [e for e in parent.cells if e["key"] in TOTALS]
    amounts = [e["value"] for e in totals]
    printed = numeric(amounts[0]) if len(amounts) == 1 else None
    units = currencies(str(amounts[0])) if printed is not None else set()
    with localcontext() as ctx:
        ctx.prec = 128
        total = Decimal(0)
        complete = bool(children)
        for child in children:
            raw = {c["key"]: c["value"] for c in child.cells}
            qty, price = numeric(raw["quantity"]), numeric(raw["unit_price"])
            units.update(currencies(str(raw["unit_price"])))
            if not (raw["description"] or "").strip():
                child.warn("missing_description", "description")
            if qty is None or price is None or currencies(str(raw["quantity"])):
                child.warn("incomplete_line")
            else:
                value = qty * price
                if "line_total" in raw:
                    units.update(currencies(str(raw["line_total"])))
                    if numeric(raw["line_total"]) != value:
                        child.warn("line_total_mismatch", "line_total")
                total += value
            if child.issues:
                complete = False
        if complete and len(units) <= 1:
            parent.computed = format(total, "f")
        if parent.computed is None or printed is None or parent.issues:
            parent.status = "incomplete"
        else:
            parent.status = "matched" if printed == total else "mismatch"
        if parent.status != "matched":
            parent.warn("total_" + parent.status, totals[0]["key"] if len(totals) == 1 else "")


def _boundaries(label: str) -> set[str]:
    """Recognize alternative identifiers as fences, without treating them as requested values."""
    if not label:
        return set()
    names = set(ANCHORS[KNOWN[label]]) if label in KNOWN else {label}
    suffixes = ("id", "number", "no", "code", "ref", "reference", "identifier")
    stem, _, suffix = label.rpartition("_")
    if stem and suffix in suffixes:
        names.update(f"{stem}_{s}" for s in suffixes)
    return names


def _parent_issue(item: Row, expected: str, counts: Counter[str]) -> str:
    """Only an exact, usable, unique parent anchor can establish a foreign key."""
    if item["key"] != expected:
        return "parent_label_changed"
    identifier = str(item["value"] or "").strip()
    if (
        not identifier
        or item.get("uncertain_value")
        or (item.get("score") is not None and item["score"] < 60)
        or re.search(r"\s[\w ]{1,40}:\s+", identifier)
    ):
        return "invalid_parent"
    if counts[identifier] > 1:
        return "duplicate_parent"
    return ""


def _parallel_anchors(events: Rows, labels: set[str]) -> set[str]:
    """Identify overlapping or staggered starts in competing horizontal columns."""
    result: set[str] = set()
    previous = None
    for e in events:
        if e["key"] not in labels or e.get("top") is None or e.get("x0") is None:
            continue
        if previous and e["page"] == previous["page"]:
            dy = e["top"] - previous["top"]
            if dy <= 2 or (
                abs(e["x0"] - previous["x0"]) >= 80 and dy < max(20, 1.5 * (previous["bottom"] - previous["top"]))
            ):
                result.update((e["index"], previous["index"]))
        previous = e
    return result


def _continuation(rec: Record, item: Row) -> bool:
    """Only merge a page heading that explicitly repeats this ID with a continuation marker."""
    original = rec.cells[0]
    if (
        original["key"] != item["key"]
        or item["page"] != rec.cells[-1]["page"] + 1
        or item["method"] != "printed"
        or original["method"] != "printed"
        or not original["value"]
    ):
        return False
    suffix = re.fullmatch(r"(.+?)\s+\(continued\)", str(item["value"] or ""), re.I)
    return bool(suffix and suffix[1] == original["value"])


def group(doc: Document, start: str = "", end: str = "", parent_start: str = "") -> list[Record]:
    """Segment in physical reading order, crossing pages only within the same anchor scope."""
    starts, parents = _boundaries(start), _boundaries(parent_start)
    if starts & parents or end in starts | parents:
        raise ValueError("Use distinct field families for starts_with, parent_starts_with and ends_with.")
    events = _events(doc, (set(KNOWN) | starts | parents | {end}) - {""})
    anchors = {name: KNOWN.get(start, "entry") for name in starts} if start else _anchors(events)
    if not anchors:
        return []
    records: list[Record] = []
    current: Record | None = None
    children: dict[str, list[Record]] = defaultdict(list)
    keys: dict[tuple[str, str], list[Record]] = defaultdict(list)
    parallel = _parallel_anchors(events, set(anchors) | parents)
    parent_id = None
    parent_problem = "missing_parent" if parent_start else ""
    parent_counts = Counter(str(e["value"] or "").strip() for e in events if e["key"] in parents)
    for e in events:
        key = e["key"]
        if key in parents:
            if current and end:
                current.warn("missing_end", end)
            current = None
            parent_problem = (
                "ambiguous_columns" if e["index"] in parallel else _parent_issue(e, parent_start, parent_counts)
            )
            parent_id = None if parent_problem else _id(doc, f"field:{e['index']}")
            continue
        if key in anchors:
            if current and e["index"] not in parallel and _continuation(current, e):
                current.last_child_page = e["page"]
                continue
            if current and end:
                current.warn("missing_end", end)
            current = Record(anchors[key], _id(doc, f"field:{e['index']}"), [], parent_id)
            if parent_problem:
                current.warn(parent_problem, parent_start)
            if start and key != start:
                current.warn("start_label_changed", key)
            if e["index"] in parallel:
                current.warn("ambiguous_columns", key)
                current.parent = None
            records.append(current)
            identifier = str(e["value"] or "").strip()
            if identifier and (current.kind != "entry" or re.search(r"_(id|number|no|code)$", key)):
                keys[parent_id or current.kind, identifier].append(current)
            if not identifier:
                current.warn("missing_identifier", key)
        if not current:
            continue
        if "grid" in e:
            if current.kind == "invoice":
                items = _items(doc, e["grid"], current)
                if items:
                    current.last_child_page = e["page"]
                children[current.id].extend(items)
                records.extend(items)
            continue
        if not key:
            continue
        if current.cells and e["page"] > max(current.last_child_page, current.cells[-1]["page"]) + 1:
            current.warn("page_gap")
        if len(records) > MAX_ITEMS:
            raise ValueError("Record count exceeds the document limit.")
        if len(current.cells) >= 256:
            if start:
                raise ValueError("Record extraction limit exceeded. Choose a more frequent starts_with label.")
            current.warn("oversized_record")
            continue
        current.cells.append(e)
        if e.get("score") is not None and e["score"] < 60:
            current.warn("low_ocr", key)
        if e.get("uncertain_value"):
            current.warn("ambiguous_value", key)
        if re.search(r"\s[\w ]{1,40}:(?:\s+|$)", str(e["value"] or "")):
            current.warn("possible_merged_fields", key)
        if key == end:
            current = None
    if current and end:
        current.warn("missing_end", end)
    for duplicates in keys.values():
        if len(duplicates) > 1:
            for rec in duplicates:
                rec.warn("duplicate_identifier")
    for rec in records:
        for key, count in Counter(v["key"] for v in rec.cells).items():
            if count > 1:
                rec.warn("duplicate_field", key)
        if rec.kind == "invoice" and children[rec.id]:
            _reconcile(rec, children[rec.id])
        if rec.kind == "entry" and not start:
            rec.warn("inferred_boundary", rec.cells[0]["key"])
    return records


@lru_cache(maxsize=3)
def discovered(key: bytes) -> dict[str, list[Record]]:
    """Partition a snapshot's records by kind. No provider is contacted at discovery."""
    result: dict[str, list[Record]] = defaultdict(list)
    for rec in group(document(key)):
        result[rec.kind].append(rec)
    return dict(result)


def evidence(doc: Document, cell: Row) -> Row:
    """Return source coordinates and a viewer link for one observation."""
    if cell.get("table_no"):
        url = doc.citations.cell(cell["page"], cell["table_no"], cell["row_no"], cell["col_no"])
    else:
        url = doc.citations.cite(cell)["viewer_url"]
    return dict(
        page=cell["page"],
        line_no=cell.get("line_no"),
        table_no=cell.get("table_no"),
        row_no=cell.get("row_no"),
        col_no=cell.get("col_no"),
        source=cell["method"],
        field_name=cell["key"],
        printed_label=cell["name"],
        value=cell["value"],
        viewer_url=url,
        ocr_confidence=cell.get("score"),
        **box(cell),
    )
