"""Associate optional PDF titles and visible captions with detected grids."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from typing import Any

from pdfplumber.page import Page
from pdfplumber.structure import PDFStructTree
from pdfplumber.utils.text import extract_text

from .datasets import Rows
from .structure import UNIT_LINE

_NUMBERED = re.compile(r"^(?:table|tab\.|schedule|exhibit)\s+(?:\d+|[A-Z]\b|[IVXLCDM]+\b)", re.I)


def _inside(char: dict[str, Any], grid: dict[str, Any]) -> bool:
    return bool(
        grid["x0"] <= (char["x0"] + char["x1"]) / 2 <= grid["x1"]
        and grid["top"] <= (char["top"] + char["bottom"]) / 2 <= grid["bottom"]
    )


def _tagged(sheet: Page, grids: Rows) -> dict[int, tuple[str, str]]:
    """Link a Table to one grid through the positions of its marked content, excluding the caption."""
    if "StructTreeRoot" not in sheet.pdf.doc.catalog:
        return {}
    chars: dict[int, Rows] = defaultdict(list)
    for char in sheet.chars:
        if isinstance(char.get("mcid"), int):
            chars[char["mcid"]].append(char)
    if not chars:
        return {}
    candidates: dict[int, list[tuple[str, str]]] = defaultdict(list)
    for table in PDFStructTree(sheet.pdf, sheet).find_all("Table"):
        captions = [child for child in table.children if child.type == "Caption"]
        ids = {i for caption in captions for _, i in caption.all_mcids()}
        title = " ".join((table.title or "").split())
        if title:
            label, source = title, "tagged_title"
        elif ids:
            caption_chars = [c for i in sorted(ids) for c in chars.get(i, [])]
            label, source = " ".join(extract_text(caption_chars).split()), "tagged_caption"
        else:
            continue
        if not label:
            continue
        body = [c for _, i in table.all_mcids() if i not in ids for c in chars.get(i, [])]
        if body:
            matches = [g for g in grids if sum(_inside(c, g) for c in body) > len(body) / 2]
            if len(matches) == 1:
                candidates[matches[0]["table_no"]].append((label, source))
    return {n: labels[0] for n, labels in candidates.items() if len(labels) == 1}


def _nearby(grid: dict[str, Any], grids: Rows, lines: Rows) -> tuple[str | None, str | None]:
    """Prefer an explicit caption, then a short aligned heading. Avoid using another table's cells."""
    options: list[tuple[int, float, str, str]] = []
    for line in lines:
        above = grid["top"] - line["bottom"]
        below = line["top"] - grid["bottom"]
        text = " ".join(line["text"].split())
        if UNIT_LINE.match(text) or not text or len(text) > 180 or not any(c.isalpha() for c in text):
            continue
        if not (0 <= above <= 110 or 0 <= below <= 36):
            continue
        if not grid["x0"] - 10 <= (line["x0"] + line["x1"]) / 2 <= grid["x1"] + 10:
            continue
        if any(_inside(line, other) for other in grids):
            continue
        if any(
            other["bottom"] <= grid["top"]
            and line["bottom"] <= other["top"]
            and other["x0"] < grid["x1"]
            and other["x1"] > grid["x0"]
            for other in grids
        ):
            continue
        # A caption in the gap between two grids normally introduces the lower one.
        if below >= 0 and any(
            0 <= other["top"] - line["bottom"] <= 60 and other["x0"] <= (line["x0"] + line["x1"]) / 2 <= other["x1"]
            for other in grids
        ):
            continue
        if _NUMBERED.match(text) and (0 <= above <= 60 or 0 <= below <= 36):
            options.append((0, max(above, below), text, "printed_caption"))
        elif (
            above >= 0
            and len(text) <= 90
            and len(text.split()) <= 12
            and sum(char.isdigit() for char in text) <= 4
            and not re.search(r"\d+\s+[-+]?\d", text)
            and text.count("%") < 2
            and not text.endswith((".", "?", "!"))
            and (above <= 32 or line["bottom"] - line["top"] >= 15)
        ):
            options.append((1, above, text, "nearby_heading"))
    if not options:
        return None, None
    _, _, label, source = min(options)
    return label, source


def label_grids(sheet: Page, grids: Rows, lines: Rows) -> None:
    """Retain physical identifiers even if the PDF has no usable structural information."""
    if not grids:
        return
    try:
        tags = _tagged(sheet, grids)
    except ValueError, TypeError, IndexError, KeyError, AttributeError, StopIteration, RecursionError, AssertionError:
        # Optional structure trees are sometimes incomplete even in readable documents.
        tags = {}
    for grid in grids:
        label = tags.get(grid["table_no"]) or _nearby(grid, grids, lines)
        grid["label"], grid["label_source"] = label


def _words(value: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", value).casefold()))


def matching_labels(grids: Rows, phrase: str, *, prefer_exact: bool) -> Rows:
    """Match normalized whole words, optionally ranking exact labels ahead of longer ones."""
    needle = _words(phrase)
    if not needle:
        raise ValueError("Enter a table label containing letters or digits")
    candidates = [(g, _words(g["label"])) for g in grids if g["label"]]
    if prefer_exact:
        exact = [g for g, label in candidates if needle == label]
        if exact:
            return exact
    return [g for g, label in candidates if f" {needle} " in f" {label} "]


def lookup(grids: Rows, page: int, phrase: str) -> int:
    """Prefer a complete name, then require a unique contiguous phrase on the requested page."""
    scope = [g for g in grids if g["page"] == page]
    matches = [g["table_no"] for g in matching_labels(scope, phrase, prefer_exact=True)]
    if len(matches) == 1:
        return int(matches[0])
    if not matches:
        raise ValueError(f"No matching table label on page {page}. Check label and table_no in tables.")
    raise ValueError(f"Ambiguous label on page {page}. Specify a table number from {matches}.")
