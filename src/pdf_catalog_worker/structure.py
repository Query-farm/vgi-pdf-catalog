"""Build the reading order and keep evidence for section, field and note detection."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any

from pdfminer.pdftypes import PDFObjRef
from pdfminer.psparser import PSLiteral
from pdfminer.utils import decode_text
from pdfplumber.page import Page
from pdfplumber.pdf import PDF
from pdfplumber.structure import PDFStructTree

from .datasets import Rows, infer

type Row = dict[str, Any]
type Inventory = dict[str, Rows]
BOX = ("x0", "top", "x1", "bottom")
NOTE = re.compile(
    r"^(?:(source|notes?|footnotes?)\s*[:.]\s*|(\*{1,3}|[†‡¹²³⁴⁵⁶⁷⁸⁹⁰]+|\[\d+\]|\(\d+\)|\d+[.)])\s+)(.+)", re.I
)
NUMBERED = re.compile(r"^(?:chapter\s+|section\s+)?(\d{1,3}(?:\.\d{1,3})*)\.?\s+[A-Z]", re.I)
CAPTION = re.compile(r"^(?:table|figure|exhibit|chart|fig\.)\s+[A-Z0-9]", re.I)
PRINTED = re.compile(r"^([^:\n]{1,60}?)\s*[:\uff1a]\s*(?!//)(.+)$")
UNIT_LINE = re.compile(r"^(?:\(?amounts?\b|\(?(?:in|expressed in) (?:thousands|millions|billions)|\(?\$ in )", re.I)


def resolve(value: Any) -> Any:
    """Resolve bounded chains of indirect references without walking document graphs."""
    for _ in range(8):
        if not isinstance(value, PDFObjRef):
            return value
        value = value.resolve()
    return None


def box(item: Row) -> Row:
    """Copy the public coordinates without retaining any parser objects."""
    return {k: item.get(k) for k in BOX}


def issue(rows: Inventory, item: Row, kind: str, evidence: str, confidence: str = "low") -> None:
    """Record a reviewable warning with a link to the source when possible."""
    rows["extraction_issues"].append(
        {
            "page": item.get("page"),
            "table_no": item.get("table_no"),
            "element_id": item.get("element_id"),
            "issue": kind,
            "evidence": evidence[:400],
            "confidence": confidence,
            "severity": "info" if confidence == "medium" else "warning",
        }
    )


def outlines(pdf: PDF) -> dict[int, Rows]:
    """Resolve bookmark destinations to physical pages where possible."""
    result: dict[int, Rows] = defaultdict(list)
    pages = {p.page_obj.pageid: p.page_number for p in pdf.pages}
    if "Outlines" not in pdf.doc.catalog:
        return result
    try:
        for i, (level, title, dest, action, _) in enumerate(pdf.doc.get_outlines()):
            if i >= 10000:
                break
            if dest is None and isinstance(a := resolve(action), dict) and getattr(a.get("S"), "name", "") == "GoTo":
                dest = a.get("D")
            target = resolve(dest)
            if isinstance(target, (bytes, PSLiteral)):
                target = resolve(
                    pdf.doc.get_dest(
                        target
                        if isinstance(target, bytes)
                        else target.name.encode()
                        if isinstance(target.name, str)
                        else target.name
                    )
                )
            if isinstance(target, dict):
                target = resolve(target.get("D"))
            if isinstance(target, list) and target and (page := pages.get(getattr(target[0], "objid", None))):
                result[page].append({"text": title, "level": level})
    except Exception:
        # Outlines are optional and independent of the text layer.
        pass
    return result


def heading_tags(sheet: Page) -> dict[int, int]:
    """Map marked content to heading depth using the page's structure tree."""
    if "StructTreeRoot" not in sheet.pdf.doc.catalog:
        return {}
    try:
        return {
            mid: int(node.type[1:] or "1")
            for node in PDFStructTree(sheet.pdf, sheet).find_all(re.compile("^H[1-6]?$"))
            for _, mid in node.all_mcids()
        }
    except Exception:
        return {}


def field_value(value: Any) -> str | None:
    """Decode form strings and named button states, excluding complex objects."""
    value = resolve(value)
    if isinstance(value, bytes):
        return decode_text(value)
    if isinstance(value, PSLiteral):
        return str(value.name)
    return str(value) if isinstance(value, (str, int, float)) else None


def add_field(rows: Inventory, item: Row, name: str, value: str | None, source: str) -> None:
    """Keep the original value even when its type is recognizable."""
    label = re.sub(r"\W+", "_", name.casefold()).strip("_")
    kind = infer(label, [value])[0]
    if re.search(r"(?:^|_)(?:id|number|no|ref|code|zip|sku)$", label):
        kind = "identifier"
    elif (
        value
        and re.fullmatch(r"\(?[-+]?[$€£]?\d[\d,]*(?:\.\d+)?\)?", value)
        and (value[0] in "$€£(" or re.search(r"amount|total|price|balance", label))
    ):
        kind = "amount"
    rows["fields"].append(
        dict(
            page=item["page"],
            line_no=item.get("line_no"),
            name=name,
            value=value,
            inferred_type=kind.lower(),
            source=source,
            confidence="high" if source == "acroform" else "medium",
            **box(item),
        )
    )


def widgets(sheet: Page, rows: Inventory) -> None:
    """Read inherited widget names and values without running PDF actions."""
    refs = resolve(sheet.page_obj.annots)
    if not isinstance(refs, list):
        return
    for ref in refs:
        node = resolve(ref)
        if not isinstance(node, dict) or getattr(node.get("Subtype"), "name", "") != "Widget":
            continue
        parts: list[str] = []
        props: Row = {}
        for _ in range(16):
            if not isinstance(node, dict):
                break
            if name := field_value(node.get("T")):
                parts.insert(0, name)
            for k in ("Ff", "V", "Rect", "FT"):
                if k in node:
                    props.setdefault(k, resolve(node[k]))
            node = resolve(node.get("Parent"))
        if (
            not parts
            or (isinstance(flags := props.get("Ff"), int) and flags & 8192)
            or field_value(props.get("FT")) == "Sig"
        ):
            continue
        item: Row = {"page": sheet.page_number}
        rect = props.get("Rect")
        if (
            not sheet.rotation
            and isinstance(rect, list)
            and len(rect) == 4
            and all(isinstance(i, (int, float)) for i in rect)
        ):
            item.update(x0=rect[0], top=sheet.height - rect[3], x1=rect[2], bottom=sheet.height - rect[1])
        value = props.get("V")
        values = value if isinstance(value, list) else [value]
        for v in values:
            add_field(rows, item, ".".join(parts), field_value(v), "acroform")


def spaced_pair(chars: Rows) -> tuple[str, str] | None:
    """Recognize a separated label and numeric value outside ruled grids."""
    gaps = [i for i in range(1, len(chars)) if chars[i]["x0"] - chars[i - 1]["x1"] >= 22]
    if len(gaps) != 1:
        return None
    i = gaps[0]
    name = "".join(c["text"] for c in chars[:i]).strip().rstrip(":")
    value = "".join(c["text"] for c in chars[i:]).strip()
    if 1 <= len(name) <= 50 and name[0].isalpha() and re.fullmatch(r"[-($€£+]?[$€£]?[0-9][0-9.,/ -]*[%)]?", value):
        return name, value
    return None


def decorate(sheet: Page, rows: Inventory, lines: Rows, grids: Rows, marks: Rows) -> None:
    """Retain only small hints about typography, bookmarks and grid membership."""
    try:
        widgets(sheet, rows)
    except Exception:
        issue(rows, {"page": sheet.page_number}, "form", "Could not decode all form fields.")
    index = {source_line["text"].casefold(): source_line for source_line in lines}
    for mark in marks:
        match = index.get(mark["text"].casefold())
        if match is None:
            match = dict(page=sheet.page_number, top=0, bottom=0, synthetic=True, **mark)
            rows["_marks"].append(match)
        match["bookmark"] = mark["level"]
    for line in lines:
        for g in grids:
            if (
                g["top"] <= (line["top"] + line["bottom"]) / 2 <= g["bottom"]
                and g["x0"] <= (line["x0"] + line["x1"]) / 2 <= g["x1"]
            ):
                line["table_no"] = g["table_no"]
                line["in_grid"] = True
                break
    for image in sheet.images:
        rows["_images"].append(dict(page=sheet.page_number, **box(image)))


def heading(line: Row, body: float, sizes: list[float]) -> tuple[int, str] | None:
    """Prefer author-supplied structure over inferred heading levels."""
    if line.get("spaced_pair"):
        return None
    if line.get("bookmark"):
        return line["bookmark"], "bookmark"
    if line.get("tag_level"):
        return line["tag_level"], "tag"
    text = line["text"]
    if (
        not text
        or len(text) > 140
        or text.endswith((".", "?", "!"))
        or CAPTION.match(text)
        or UNIT_LINE.match(text)
        or PRINTED.match(text)
    ):
        return None
    if m := NUMBERED.match(text):
        return 1 + m[1].count("."), "numbering"
    size = line.get("size", 0)
    if size >= body * 1.18 or (line.get("bold") and size >= body and len(text.split()) <= 10):
        return min(6, 1 + sum(x > size for x in sizes)), "typography"
    return None


def organize(rows: Inventory) -> None:
    """Index section ancestry, paragraph spans, printed fields, illustrations and notes."""
    sizes = Counter(source_line["size"] for source_line in rows["lines"] if not source_line.get("table_no"))
    body = sizes.most_common(1)[0][0] if sizes else 12
    levels = sorted(x for x in sizes if x >= body * 1.18)
    elements = rows["elements"]
    elements.append({"element_id": 1, "element_type": "document", "confidence": "high", "source": "pdf"})
    stack: Rows = []
    by_page: dict[int, Rows] = defaultdict(list)
    for kind, items in [
        ("text", rows["lines"]),
        ("text", rows.pop("_marks")),
        ("table", rows["tables"]),
        ("figure", rows.pop("_images")),
    ]:
        for obj in items:
            if kind != "text" or not obj.get("table_no"):
                obj["kind"] = kind
                by_page[obj["page"]].append(obj)
    for p in rows["pages"]:
        page = p["page"]
        if not p["has_text"]:
            issue(
                rows,
                p,
                "no_text",
                "OCR produced no words. Check page quality and language."
                if p.get("text_source") == "ocr"
                else "No embedded text. Check for a scan or blank page.",
            )
        previous: Row = {}
        last_table: Row = {}
        for obj in sorted(by_page[page], key=lambda x: x["top"]):
            text = obj.get("text", "").strip()
            kind = obj["kind"]
            label = obj.get("label")
            source = obj.get("label_source") or "layout"
            confidence = "medium"
            if kind == "text":
                note = NOTE.match(text)
                title = heading(obj, body, levels)
                if title and not (note and note[2] and last_table and obj.get("size", 0) <= body):
                    level, source = title
                    while stack and stack[-1]["level"] >= level:
                        prior = stack.pop()
                        prior["end_page"] = max(prior["start_page"], page - int(not previous))
                    confidence = "high" if source in ("bookmark", "tag") else "medium"
                    section = {
                        "section_id": len(rows["sections"]) + 1,
                        "title": text,
                        "level": level,
                        "start_page": page,
                        "end_page": len(rows["pages"]),
                        "parent_id": stack[-1]["section_id"] if stack else None,
                        "source": source,
                        "confidence": confidence,
                        "element_id": len(elements) + 1,
                    }
                    elements.append(
                        dict(
                            element_id=section["element_id"],
                            element_type="section",
                            parent_id=stack[-1]["element_id"] if stack else 1,
                            section_id=section["section_id"],
                            label=text,
                            page=page,
                            source=source,
                            confidence=confidence,
                            **box(obj),
                        )
                    )
                    rows["sections"].append(section)
                    stack.append(section)
                    kind, label = "heading", text
                    last_table = {}
                elif note or (
                    last_table
                    and 0 <= obj["top"] - last_table["bottom"] <= 60
                    and re.search(r"\b(?:excluded|included|excludes|includes)\b", text, re.I)
                ):
                    kind = "footnote"
                    marker = note[2] if note else None
                    near = last_table if last_table and 0 <= obj["top"] - last_table["bottom"] <= 150 else {}
                    obj.update(
                        marker=marker,
                        table_no=near.get("table_no"),
                        note_type="source" if note and (note[1] or "").lower() == "source" else "note",
                    )
                elif CAPTION.match(text):
                    kind = "figure" if re.match(r"(?:fig|chart)", text, re.I) else "caption"
                    label = text
                elif (pair := PRINTED.match(text)) and any(c.isalpha() for c in pair[1]):
                    kind = "field"
                    add_field(rows, obj, pair[1].strip(), pair[2].strip(), "printed")
                elif obj.get("spaced_pair"):
                    kind = "field"
                    add_field(rows, obj, obj["spaced_pair"][0], obj["spaced_pair"][1], "spacing")
                else:
                    kind = "paragraph"
                    if (
                        previous.get("element_type") == kind
                        and 0 <= obj["top"] - previous["bottom"] <= body * 0.65
                        and abs(obj["x0"] - previous["x0"]) <= 24
                    ):
                        previous.update(
                            text=previous["text"] + " " + text,
                            x1=max(previous["x1"], obj["x1"]),
                            x0=min(previous["x0"], obj["x0"]),
                            bottom=obj["bottom"],
                            last_line=obj["line_no"],
                        )
                        obj.update(element_id=previous["element_id"], section_id=previous["section_id"])
                        continue
            if kind == "table":
                last_table = obj
                if not label:
                    issue(
                        rows,
                        {**obj, "element_id": len(elements) + 1},
                        "missing_label",
                        "No reliable table caption. Use the physical locator.",
                    )
                    confidence = "low"
                elif source.startswith("tagged"):
                    confidence = "high"
            element = dict(
                element_id=len(elements) + 1,
                element_type=kind,
                parent_id=stack[-1]["element_id"] if stack else 1,
                section_id=stack[-1]["section_id"] if stack else None,
                page=page,
                line_no=obj.get("line_no"),
                last_line=obj.get("line_no"),
                table_no=obj.get("table_no"),
                text=text or None,
                label=label,
                source=source,
                confidence=confidence,
                **box(obj),
            )
            elements.append(element)
            obj.update(element_id=element["element_id"], section_id=element["section_id"])
            if kind == "footnote":
                rows["footnotes"].append({**element, "marker": obj["marker"], "note_type": obj["note_type"]})
            previous = element
    tables = {(g["page"], g["table_no"]): g for g in rows["tables"]}
    for line in rows["lines"]:
        if line.get("in_grid"):
            grid = tables[line["page"], line["table_no"]]
            line.update(section_id=grid["section_id"], element_id=grid["element_id"])


def descendants(rows: Inventory, name: str, *, unique: bool = False) -> set[int]:
    """Find the transitive section scope in one forward pass."""
    matches = {s["section_id"] for s in rows["sections"] if s["title"].casefold() == name.strip().casefold()}
    if unique and len(matches) != 1:
        raise ValueError("Expected one section title. Check sections for missing or ambiguous names.")
    for s in rows["sections"]:
        if s["parent_id"] in matches:
            matches.add(s["section_id"])
    return matches


SCOPE = re.compile(r"""//section\[@(?:name|title)=(?:"([^"]+)"|'([^']+)')\]""")


def select_elements(rows: Inventory, query: str) -> Rows:
    """Evaluate only the documented element and section path grammar."""
    scope = SCOPE.match(query)
    candidates = rows["elements"]
    if scope:
        ids = descendants(rows, scope[1] or scope[2])
        candidates = [e for e in candidates if e.get("section_id") in ids]
        if scope.end() == len(query):
            return [
                e
                for e in candidates
                if e["element_type"] == "section" and e["label"].casefold() == (scope[1] or scope[2]).casefold()
            ]
        query = query[scope.end() :]
    m = re.fullmatch(
        r"//(document|section|paragraph|heading|table|figure|caption|field|footnote)(?:\[([1-9]\d{0,7})\])?", query
    )
    if not m:
        raise ValueError('Invalid element path. Try //heading or //section[@name="Employment"]//paragraph')
    matches = [e for e in candidates if e["element_type"] == m[1]]
    return matches[int(m[2]) - 1 : int(m[2])] if m[2] else matches
