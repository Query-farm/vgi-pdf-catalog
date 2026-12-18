"""Extract one immutable, bounded PDF snapshot. Optional local OCR."""

from __future__ import annotations

import hashlib
import io
import json
import math
import re
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cached_property, lru_cache
from pathlib import Path
from statistics import mean
from typing import Any
from urllib.parse import urlsplit

import pdfplumber
from pdfminer.pdfdocument import PDFPasswordIncorrect
from pdfplumber.page import Page
from pdfplumber.table import TableFinder

from .analysis import analyze
from .citations import Box, Citations, region
from .datasets import GridKey, Layout, combine
from .labels import label_grids
from .ocr import scan
from .structure import decorate, heading_tags, issue, organize, outlines, spaced_pair
from .structure import resolve as _resolve

SAMPLE = Path(__file__).with_name("sales.pdf")
MAX_BYTES = 32 * 1024 * 1024
MAX_PAGES = 300
MAX_ITEMS = 500_000
MAX_TEXT = 16_000_000
MAX_GRIDS = 2048
MAX_PAGE_CHARS = 250_000
MAX_PAGE_EDGES = 250_000
MAX_EDGE_PAIRS = 2_000_000

type Grid = list[list[str | None]]


@dataclass(frozen=True)
class Document:
    """Rows for the stable tables and column names for each detected grid."""

    rows: dict[str, list[dict[str, Any]]]
    grids: dict[GridKey, list[str]]
    datasets: dict[str, Layout]
    matrices: dict[GridKey, Grid]
    agent: str = "off"
    vision: str = "off"
    source_url: str | None = None

    @cached_property
    def citations(self) -> Citations:
        """Build link indexes only when a result requests them."""
        return Citations(self)


def extracted_name(page: int, table_no: int) -> str:
    """Produce stable table identifiers with numeric page ordering."""
    return f"page_{page:03d}_table_{table_no:02d}"


def headers(raw: list[str | None]) -> list[str]:
    """Turn untrusted headings into unique, predictable SQL identifiers."""
    result = []
    used = {"_row", "_page"}
    for index, cell in enumerate(raw, 1):
        base = re.sub(r"[\W_]+", "_", (cell or "").lower()).strip("_")[:60] or f"column_{index}"
        if base[0].isdigit():
            base = "c_" + base
        name = base
        suffix = 2
        while name in used:
            name = f"{base}_{suffix}"
            suffix += 1
        used.add(name)
        result.append(name)
    return result


def uri_annotations(sheet: Page) -> Iterator[dict[str, Any]]:
    """Read only URI and rectangle fields. Internal page destinations can link back to the same page."""
    annotations = _resolve(sheet.page_obj.annots)
    if not isinstance(annotations, (list, tuple)):
        return
    for ref in annotations:
        annotation = _resolve(ref)
        if not isinstance(annotation, dict):
            continue
        action = _resolve(annotation.get("A"))
        if not isinstance(action, dict):
            continue
        uri = _resolve(action.get("URI"))
        if isinstance(uri, bytes):
            encoding = "utf-16" if uri.startswith((b"\\xfe\\xff", b"\\xff\\xfe")) else "utf-8"
            uri = uri.decode(encoding, errors="replace")
        if not isinstance(uri, str) or not uri:
            continue
        rect = _resolve(annotation.get("Rect"))
        link: dict[str, Any] = {"uri": uri}
        if isinstance(rect, (list, tuple)) and len(rect) == 4:
            coords = [_resolve(c) for c in rect]
            if all(isinstance(c, (int, float)) for c in coords):
                x0, y0, x1, y1 = coords
                # Map the PDF's bottom-left origin to the rotated page's top-left origin.
                width, height = (
                    (sheet.width, sheet.height) if sheet.rotation in (90, 270) else (sheet.height, sheet.width)
                )
                for _ in range((sheet.rotation or 0) // 90):
                    x0, y0, x1, y1 = y0, height - x0, y1, height - x1
                    width, height = height, width
                link.update(
                    x0=min(x0, x1), x1=max(x0, x1), top=sheet.height - max(y0, y1), bottom=sheet.height - min(y0, y1)
                )
        yield link


@dataclass(frozen=True)
class Options:
    """Only explicit per-attachment settings can activate optional engines."""

    ocr: str = "off"
    ocr_language: str = "eng"
    agent: str = "off"
    vision: str = "off"
    source_url: str = ""

    def __post_init__(self) -> None:
        """Reject unsupported modes and non-language command arguments."""
        if self.source_url:
            url = urlsplit(self.source_url)
            if (
                len(self.source_url) > 4096
                or url.scheme != "https"
                or not url.hostname
                or url.username is not None
                or url.port == 0
                or re.search(r"[\s\x00-\x1f\x7f\\?#]", self.source_url)
            ):
                raise ValueError("SOURCE_URL must be a public HTTPS URL without credentials, query or fragment")
        if self.ocr not in ("auto", "force", "off"):
            raise ValueError("OCR must be off, auto or force")
        if self.vision not in ("off", "ollama", "openai", "anthropic"):
            raise ValueError("VISION must be off, ollama, openai or anthropic")
        if self.agent not in ("off", "ollama"):
            raise ValueError("AGENT must be off or ollama")
        if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{1,30}(?:\+[a-zA-Z][a-zA-Z0-9_]{1,30}){0,3}", self.ocr_language):
            raise ValueError("OCR_LANGUAGE must contain installed language codes, for example eng or eng+fra")


DEFAULT_OPTIONS = Options()


class BoundedFinder(TableFinder):
    """Bound the intersection search after pdfplumber merges paths and filters decorative graphics."""

    def get_edges(self) -> list[dict[str, Any]]:
        """Check work before the cross product of vertical and horizontal candidates."""
        edges = super().get_edges()
        vertical = sum(e["orientation"] == "v" for e in edges)
        if vertical * (len(edges) - vertical) > MAX_EDGE_PAIRS:
            raise ValueError("Too many potential table line intersections on one page")
        return edges


def ruled_grids(sheet: Page) -> Iterator[tuple[Box, Grid, list[list[Box | None]] | None]]:
    """Limit sparse grid dimensions before allocating the dense matrix."""
    for table in BoundedFinder(sheet).tables:
        width = len({cell[0] for cell in table.cells})
        height = len({cell[1] for cell in table.cells})
        if width > 256:
            raise ValueError("Extracted table exceeds 256 columns")
        if width * height > MAX_ITEMS:
            raise ValueError("Too many extracted words and cells")
        yield table.bbox, table.extract(), [row.cells for row in table.rows]


def parse(data: bytes, options: Options = DEFAULT_OPTIONS, *, file_url: str | None = None) -> Document:
    """Extract text, word boxes and ruled tables in one pass, using one-based coordinates."""
    rows: dict[str, list[dict[str, Any]]] = {
        k: []
        for k in (
            "document",
            "metadata",
            "pages",
            "lines",
            "words",
            "links",
            "tables",
            "cells",
            "columns",
            "_marks",
            "_images",
            "sections",
            "fields",
            "footnotes",
            "extraction_issues",
            "elements",
            "row_roles",
        )
    }
    source_url = options.source_url or file_url
    grids: dict[GridKey, list[str]] = {}
    matrices: dict[GridKey, Grid] = {}
    if len(data) > MAX_BYTES:
        raise ValueError("PDF exceeds the 32 MiB file limit")
    if b"%PDF-" not in data[:1024]:
        raise ValueError("Expected a PDF file")
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            if len(pdf.pages) > MAX_PAGES:
                raise ValueError(f"Too many pages (limit {MAX_PAGES})")
            if not pdf.pages:
                raise ValueError("PDF has no pages")
            text_size = 0
            for key, value in sorted(pdf.metadata.items()):
                text_size += len(str(value))
                if text_size > MAX_TEXT:
                    raise ValueError("PDF metadata exceeds the text limit")
                rows["metadata"].append({"property": key, "value": str(value)})
            bookmarks = outlines(pdf)
            for page, sheet in enumerate(pdf.pages, 1):
                start_line = len(rows["lines"])
                start_grid = len(rows["tables"])
                if not all(math.isfinite(v) and v > 0 for v in (sheet.width, sheet.height)):
                    raise ValueError("Invalid PDF page dimensions")
                if len(sheet.chars) > MAX_PAGE_CHARS or len(sheet.edges) > MAX_PAGE_EDGES:
                    raise ValueError("PDF page exceeds the character or line complexity limit")
                text = sheet.extract_text()
                embedded = bool(text.strip())
                use_ocr = options.ocr == "force" or (options.ocr == "auto" and not embedded)
                recognized = scan(sheet, options.ocr_language) if use_ocr else None
                if recognized:
                    rows["lines"].extend(recognized.lines)
                    text = "\n".join(line["text"] for line in recognized.lines)
                    low = sum(word["ocr_confidence"] < 60 for word in recognized.words)
                    if low:
                        issue(
                            rows,
                            {"page": page},
                            "ocr_confidence",
                            f"{low} words scored below 60. Compare with the scan.",
                        )
                    if recognized.grids:
                        issue(
                            rows,
                            {"page": page},
                            "ocr_grid",
                            "Check OCR grid boundaries and amounts against the image.",
                            "medium",
                        )
                text_size += len(text)
                if text_size > MAX_TEXT:
                    raise ValueError("PDF exceeds the extracted text limit")
                rows["pages"].append(
                    {
                        "page": page,
                        "text": text,
                        "_cropbox": sheet.cropbox,
                        "width": float(sheet.width),
                        "height": float(sheet.height),
                        "rotation": sheet.rotation or 0,
                        "has_text": bool(text.strip()),
                        "has_embedded_text": embedded,
                        "text_source": "ocr" if recognized else ("embedded" if embedded else "none"),
                        "ocr_confidence": mean(w["ocr_confidence"] for w in recognized.words)
                        if recognized and recognized.words
                        else None,
                    }
                )
                tags = {} if recognized else heading_tags(sheet)
                for n, line in enumerate([] if recognized else sheet.extract_text_lines(return_chars=True), 1):
                    chars = line["chars"]
                    first = chars[0] if chars else {}
                    rows["lines"].append(
                        {
                            "page": page,
                            "line_no": n,
                            "spaced_pair": spaced_pair(chars),
                            "tag_level": next((tags[c["mcid"]] for c in chars if c.get("mcid") in tags), None),
                            "size": round(first.get("size", 12), 1),
                            "bold": "bold" in first.get("fontname", "").lower(),
                            **{k: line[k] for k in ("text", "x0", "top", "x1", "bottom")},
                        }
                    )
                for n, link in enumerate(uri_annotations(sheet), 1):
                    rows["links"].append(
                        {
                            "page": page,
                            "link_no": n,
                            "uri": link["uri"],
                            **{k: link.get(k) for k in ("x0", "top", "x1", "bottom")},
                        }
                    )
                for n, word in enumerate(recognized.words if recognized else sheet.extract_words(), 1):
                    if len(rows["words"]) + len(rows["cells"]) >= MAX_ITEMS:
                        raise ValueError("Too many extracted words and cells")
                    rows["words"].append(
                        {
                            "page": page,
                            "word_no": n,
                            "ocr_confidence": word.get("ocr_confidence"),
                            "text": word["text"],
                            "x0": word["x0"],
                            "top": word["top"],
                            "x1": word["x1"],
                            "bottom": word["bottom"],
                        }
                    )
                num = 0
                detected = ((b, g, None) for b, g in recognized.grids) if recognized else ruled_grids(sheet)
                for bounds, grid, boxes in detected:
                    # Borders around callouts and empty form boxes can look like ruled tables.
                    if not any((value or "").strip() for line in grid for value in line):
                        continue
                    num += 1
                    if len(grid[0]) > 256:
                        raise ValueError("Extracted table exceeds 256 columns")
                    if len(grids) >= MAX_GRIDS:
                        raise ValueError("Too many detected tables")
                    if len(rows["words"]) + len(rows["cells"]) + len(grid) * len(grid[0]) > MAX_ITEMS:
                        raise ValueError("Too many extracted words and cells")
                    if any(len(row) != len(grid[0]) for row in grid):
                        raise ValueError("Detected a nonrectangular grid")
                    names = headers(grid[0])
                    grids[page, num] = names
                    matrices[page, num] = grid
                    rows["tables"].append(
                        {
                            "page": page,
                            "table_no": num,
                            "table_name": f"page_{page}_table_{num}",
                            "_boxes": boxes,
                            "viewer_url": f"{source_url}#page={page}{region(bounds, sheet.cropbox)}"
                            if source_url
                            else None,
                            "grid_source": "ocr" if recognized else "pdf",
                            "extracted_name": extracted_name(page, num),
                            "locator": f"/document/page[{page}]/table[{num}]",
                            **dict(zip(("x0", "top", "x1", "bottom"), bounds, strict=True)),
                            "row_count": len(grid),
                            "column_count": len(names),
                        }
                    )
                    # Retain both the original cells and the convenient first-row-as-headers projection.
                    rows[f"page_{page}_table_{num}"] = [
                        {"_page": page, "_row": index, **dict(zip(names, values, strict=True))}
                        for index, values in enumerate(grid[1:], 2)
                    ]
                    for r, row in enumerate(grid, 1):
                        for c, cell in enumerate(row, 1):
                            rows["cells"].append(
                                {
                                    "page": page,
                                    "table_no": num,
                                    "row_no": r,
                                    "col_no": c,
                                    "column_name": names[c - 1],
                                    "value": cell,
                                }
                            )
                label_grids(sheet, rows["tables"][start_grid:], rows["lines"][start_line:])
                decorate(sheet, rows, rows["lines"][start_line:], rows["tables"][start_grid:], bookmarks.get(page, []))
                sheet.close()

    except ValueError:
        raise
    except Exception as exc:
        # pdfplumber wraps pdfminer errors on newer releases.
        if isinstance(exc, PDFPasswordIncorrect) or isinstance(exc.__context__, PDFPasswordIncorrect):
            raise ValueError("Password-protected PDF. Supply a decrypted copy.") from exc
        raise ValueError("Could not parse PDF structure") from exc
    datasets = combine(rows, grids, {key: grid[0] for key, grid in matrices.items()})
    organize(rows)
    analyze(rows, matrices)
    from .pivot import recommend

    by_page: dict[int, list[dict[str, Any]]] = {}
    for word_row in rows["words"]:
        by_page.setdefault(word_row["page"], []).append(word_row)
    for g in rows["tables"]:
        g.update(recommend(matrices[g["page"], g["table_no"]], g["_boxes"], by_page.get(g["page"], [])))
    metadata = {row["property"]: row["value"] for row in rows["metadata"]}
    rows["document"].append(
        {
            "title": metadata.get("Title"),
            "author": metadata.get("Author"),
            "page_count": len(rows["pages"]),
            "word_count": len(rows["words"]),
            "line_count": len(rows["lines"]),
            "table_count": len(grids),
            "dataset_count": len(datasets),
            "link_count": len(rows["links"]),
            "pages_without_text": sum(not page["has_embedded_text"] for page in rows["pages"]),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
    )
    return Document(rows, grids, datasets, matrices, options.agent, options.vision, source_url)


def _read(path: Path) -> bytes:
    if not path.is_file() or path.suffix.lower() != ".pdf":
        raise ValueError("Expected a local .pdf file")
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("PDF exceeds the 32 MiB file limit")
    return data


def snapshot(path: Path, options: Options = DEFAULT_OPTIONS) -> bytes:
    """Identify this file version independently of the process handling the next scan."""
    path = path.resolve()
    return json.dumps(
        [
            str(path),
            hashlib.sha256(_read(path)).hexdigest(),
            options.ocr,
            options.ocr_language,
            options.agent,
            options.vision,
            options.source_url,
        ]
    ).encode()


def original(key: bytes) -> bytes:
    """Recheck the PDF digest before rendering or extracting a snapshot."""
    filename, digest, *_ = json.loads(key)
    data = _read(Path(filename))
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("PDF changed. Detach it and attach the new version.")
    return data


@lru_cache(maxsize=3)
def document(key: bytes) -> Document:
    """Reuse extraction across joins and queries. Never mix versions after cache eviction."""
    filename, _, *args = json.loads(key)
    path = Path(filename)
    # Never disclose the server's package directory through the built-in example.
    file_url = None if path == SAMPLE.resolve() else path.as_uri()
    return parse(original(key), Options(*args), file_url=file_url)
