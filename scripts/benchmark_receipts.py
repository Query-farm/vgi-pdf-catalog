"""Score local page vision against both 100-document CORD v2 evaluation splits."""

import argparse
import hashlib
import io
import json
import os
import re
import time
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pyarrow.parquet as pq
from PIL import Image
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from pdf_catalog_worker.document import Options, document, snapshot
from pdf_catalog_worker.extraction import extract
from pdf_catalog_worker.providers import provider

REVISION = "7f0115a4b758a71d6473b8d085751692da2fef98"
FILES = {
    "test-00000-of-00001-9c204eb3f4e11791.parquet": "51c65f1788faff392abe2a0b55b023eb23e9be551c509138eaa3a832514224e7",
    "validation-00000-of-00001-cc3c5779fe22e8ca.parquet": (
        "0d0f6dac11fdcc549de2746aa9f53136a3bc22a2a1aff2b0b847f7622ad60c15"
    ),
}
QUESTION = "Total price (grand total, amount only, preserve separators)"
ROOT = Path(".tools/cord")


def source(filename: str, digest: str) -> Path:
    """Check pinned Parquet files before opening them."""
    path = ROOT / filename
    if not path.exists():
        url = f"https://huggingface.co/datasets/naver-clova-ix/cord-v2/resolve/{REVISION}/data/{filename}"
        with urllib.request.urlopen(url, timeout=120) as response, path.open("wb") as f:
            while part := response.read(1024 * 1024):
                f.write(part)
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != digest:
            raise ValueError(f"Unexpected checksum for {path}")
    return path


def make_pdf(image: bytes, path: Path) -> None:
    """Standardize a photographed receipt at 720 pixels on the long side for vision."""
    with Image.open(io.BytesIO(image)) as photo:
        photo.thumbnail((1000, 1000))
        scale = 288 / max(photo.size)
        w, h = photo.width * scale, photo.height * scale
        pdf = Canvas(str(path), pagesize=(w, h), invariant=1)
        pdf.drawImage(ImageReader(photo.convert("RGB")), 0, 0, w, h)
        pdf.save()


def discrepancy(expected: str, observed: str, cash: object) -> str:
    """Describe an exact-match failure without treating equal digits as equal monetary amounts."""
    digits = re.sub(r"[^0-9]", "", observed)
    if not digits:
        return "no_digits"
    if digits == re.sub(r"[^0-9]", "", expected):
        return "same_digits"
    cash_values = cash if isinstance(cash, list) else [cash]
    if any(isinstance(value, str) and digits == re.sub(r"[^0-9]", "", value) for value in cash_values):
        return "cash_digits"
    return "other_digits"


def summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Count exact transcriptions and separate unannotated receipts from failed extractions."""
    annotated = [r for r in rows if r["annotated"]]
    groups = {}
    for status in sorted({r["status"] for r in rows}):
        group = [r for r in annotated if r["status"] == status]
        groups[status] = {"annotated": len(group), "exact": sum(r.get("correct", False) for r in group)}
    return {
        "receipts": len(rows),
        "annotated": len(annotated),
        "unannotated": len(rows) - len(annotated),
        "exact": sum(r.get("correct", False) for r in annotated),
        "ocr_contains_reference": sum(r.get("ocr_contains_value", False) for r in annotated),
        "errors": sum(r["status"] == "error" for r in rows),
        "by_evidence": groups,
        "discrepancies": {
            label: sum(r.get("discrepancy") == label for r in annotated)
            for label in ("same_digits", "cash_digits", "other_digits", "no_digits")
        },
    }


def report(config: dict[str, Any], scores: list[dict[str, Any]]) -> dict[str, Any]:
    """Keep enough per-document information to investigate regressions without saving extracted values."""
    totals = {split: summary([r for r in scores if r["split"] == split]) for split in ("test", "validation")}
    return {**config, "summary": summary(scores), "splits": totals, "results": scores}


def main() -> None:
    """Record correctness and coverage by document. Do not publish receipt images or values."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=100, help="Maximum documents per split")
    args = parser.parse_args()
    if not 1 <= args.limit <= 100:
        parser.error("--limit must be between 1 and 100")
    ROOT.mkdir(parents=True, exist_ok=True)
    os.environ["PDF_CATALOG_VISION_CACHE"] = str(ROOT / "local-cache")
    cfg = provider("ollama")
    scores = []
    config = {"revision": REVISION, "model": cfg.model, "model_digest": cfg.revision, "question": QUESTION}
    output = ROOT / "scores.json"
    for filename, digest in FILES.items():
        split = filename.partition("-")[0]
        data = pq.ParquetFile(source(filename, digest))
        assert data.metadata.num_rows == 100
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "receipt.pdf"
            for i, batch in enumerate(data.iter_batches(1)):
                if i >= args.limit:
                    break
                item = batch.to_pylist()[0]
                truth = json.loads(item["ground_truth"])["gt_parse"].get("total", {})
                expected = truth.get("total_price") if isinstance(truth, dict) else None
                row = {"split": split, "index": i, "annotated": bool(isinstance(expected, str) and expected.strip())}
                start = time.monotonic()
                try:
                    make_pdf(item["image"]["bytes"], path)
                    key = snapshot(path, Options(ocr="auto", vision="ollama"))
                    value = extract(key, json.dumps([QUESTION]), 1, "vision")[0]
                    row["status"] = value["status"]
                    if row["annotated"]:
                        ref = "".join(expected.split())
                        result = "".join((value.get("value") or "").split())
                        row["correct"] = ref == result
                        if ref != result:
                            row["discrepancy"] = discrepancy(ref, result, truth.get("cashprice"))
                        row["ocr_contains_value"] = any(
                            re.search(r"(?<!\d)" + re.escape(ref) + r"(?!\d)", "".join(line["text"].split()))
                            for line in document(key).rows["lines"]
                        )
                except Exception as exc:
                    row["error"] = type(exc).__name__
                    row["status"] = "error"
                scores.append(row)
                tmp_output = output.with_suffix(".tmp")
                tmp_output.write_text(json.dumps(report(config, scores), indent=2) + "\n")
                tmp_output.replace(output)
                print(split, i + 1, row["status"], row.get("correct"), round(time.monotonic() - start, 1), flush=True)
    print(json.dumps(summary(scores), indent=2))
    if any(r["status"] == "error" for r in scores):
        raise SystemExit("Some receipts failed. Review .tools/cord/scores.json.")


if __name__ == "__main__":
    main()
