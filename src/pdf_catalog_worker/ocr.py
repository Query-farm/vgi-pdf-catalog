"""Local OCR of one rendered page with approximate word boxes and simple ruled grids."""

from __future__ import annotations

import io
import math
import os
import re
import subprocess
from bisect import bisect_right
from dataclasses import dataclass
from statistics import mean

from pdfplumber.page import Page
from PIL import Image, ImageDraw

from .datasets import Rows
from .structure import spaced_pair

type Bounds = tuple[float, float, float, float]
type GridResult = tuple[Bounds, list[list[str | None]]]


@dataclass
class Recognition:
    """Transient OCR results, with positions in PDF points."""

    words: Rows
    lines: Rows
    grids: list[GridResult]


def _rules(image: Image.Image, minimum: int) -> list[tuple[int, int, int]]:
    """Collapse adjacent dark runs into horizontal rulings."""
    pattern = re.compile(rb"\x00{" + str(minimum).encode() + rb",}")
    pixels = image.tobytes()
    runs: list[tuple[int, int, int]] = []
    for y in range(image.height):
        for match in pattern.finditer(pixels[y * image.width : (y + 1) * image.width]):
            start, end = match.span()
            if len(runs) > 2048:
                return []
            if runs and y - runs[-1][0] <= 2 and abs(start - runs[-1][1]) <= 4 and abs(end - runs[-1][2]) <= 4:
                runs.pop()
            runs.append((y, start, end))
    return runs


def _rulings(image: Image.Image) -> list[tuple[list[int], list[int]]]:
    """Require at least two rows and columns enclosed by continuous lines."""
    mask = image.point([0 if n < 160 else 255 for n in range(256)])
    horizontal = _rules(mask, max(80, image.width // 6))
    if len(horizontal) < 3:
        return []
    vertical = _rules(mask.transpose(Image.Transpose.TRANSPOSE), max(50, image.height // 25))
    grids = []
    draw = ImageDraw.Draw(image)
    for left, top, bottom in vertical:
        xs = [x for x, a, b in vertical if abs(top - a) <= 6 and abs(bottom - b) <= 6]
        if left != xs[0] or not 3 <= len(xs) <= 257:
            continue
        ys = [y for y, a, b in horizontal if top - 6 <= y <= bottom + 6 and abs(a - left) <= 6 and abs(b - xs[-1]) <= 6]
        if len(ys) < 3 or abs(ys[0] - top) > 6 or abs(ys[-1] - bottom) > 6:
            continue
        if len(xs) * len(ys) > 500000:
            raise ValueError("OCR grid exceeds extraction limits")
        grids.append((xs, ys))
        for x in xs:
            draw.line((x, top - 4, x, bottom + 4), fill=255, width=11)
        for y in ys:
            draw.line((left - 4, y, xs[-1] + 4, y), fill=255, width=11)
    return grids


def _recognize(image: Image.Image, language: str, dpi: int, width: float, height: float) -> Rows:
    """Run Tesseract over pipes and translate the TSV coordinates to PDF points."""
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    try:
        proc = subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", language, "--dpi", str(dpi), "--psm", "6", "tsv"],
            input=stream.getvalue(),
            capture_output=True,
            env={k: v for k, v in os.environ.items() if not k.upper().startswith("PDF_CATALOG_")},
            timeout=45,
            check=False,
        )
    except FileNotFoundError as exc:
        raise ValueError("OCR requires the tesseract executable on PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Tesseract exceeded 45 seconds on a page.") from exc
    if proc.returncode:
        raise ValueError(f"Tesseract failed. Check language '{language}' with tesseract --list-langs.")
    words: Rows = []
    if len(proc.stdout) > 16_000_000:
        raise ValueError("OCR text exceeds the per-page limit")
    for row in proc.stdout.decode("utf-8").splitlines():
        parts = row.split("\t", 11)
        if len(parts) != 12 or parts[0] != "5" or not parts[11].strip():
            continue
        x, y, w, h = map(int, parts[6:10])
        words.append(
            {
                "text": parts[11].strip(),
                "x0": x * width / image.width,
                "x1": (x + w) * width / image.width,
                "top": y * height / image.height,
                "bottom": (y + h) * height / image.height,
                "ocr_confidence": float(parts[10]),
            }
        )
    return words


def _lines(words: Rows, page: int) -> Rows:
    """Merge words on the same baseline, including cells in parallel columns."""
    groups: list[Rows] = []
    for word in sorted(words, key=lambda w: w["top"] + w["bottom"]):
        if not groups or word["top"] >= groups[-1][0]["bottom"] - 1:
            groups.append([])
        groups[-1].append(word)
    lines: Rows = []
    for i, group in enumerate(groups, 1):
        group.sort(key=lambda w: w["x0"])
        top = min(w["top"] for w in group)
        bottom = max(w["bottom"] for w in group)
        lines.append(
            {
                "page": page,
                "line_no": i,
                "text": " ".join(w["text"] for w in group),
                "size": round((bottom - top) * 1.25, 1),
                "x0": group[0]["x0"],
                "x1": group[-1]["x1"],
                "top": top,
                "bottom": bottom,
                "spaced_pair": spaced_pair(group),
                "ocr_confidence": mean(w["ocr_confidence"] for w in group),
            }
        )
    return lines


def scan(sheet: Page, language: str) -> Recognition:
    """Render one bounded image and discard pixels after transcription."""
    width, height = float(sheet.width), float(sheet.height)
    if min(width, height) <= 0 or max(width, height) > 7200:
        raise ValueError("Invalid or oversized page for OCR")
    dpi = min(250, int(72 * math.sqrt(12_000_000 / (width * height))), int(72 * 6400 / max(width, height)))
    if dpi < 72:
        raise ValueError("Oversized page for OCR")
    image = sheet.to_image(resolution=dpi, antialias=True, force_mediabox=True).original.convert("L")
    rules = _rulings(image)
    words = _recognize(image, language, dpi, width, height)
    grids: list[GridResult] = []
    if sum((len(xs) - 1) * (len(ys) - 1) for xs, ys in rules) > 500_000:
        raise ValueError("Combined OCR grids exceed extraction limits")
    for xs, ys in rules:
        columns = [x * width / image.width for x in xs]
        boundaries = [y * height / image.height for y in ys]
        matrix: list[list[str | None]] = [[""] * (len(xs) - 1) for _ in range(len(ys) - 1)]
        for w in words:
            r = bisect_right(boundaries, (w["top"] + w["bottom"]) / 2) - 1
            c = bisect_right(columns, (w["x0"] + w["x1"]) / 2) - 1
            if 0 <= r < len(matrix) and 0 <= c < len(columns) - 1:
                matrix[r][c] = ((matrix[r][c] or "") + " " + w["text"]).strip()
        if sum(sum(bool(cell) for cell in line) >= 2 for line in matrix) >= 2:
            grids.append(((columns[0], boundaries[0], columns[-1], boundaries[-1]), matrix))
    return Recognition(words, _lines(words, sheet.page_number), sorted(grids, key=lambda g: g[0][1]))
