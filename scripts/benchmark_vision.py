"""Compare three extraction methods on the same annotated ICDAR pages with local inference only."""

import hashlib
import json
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree
from zipfile import ZipFile

from benchmark_icdar import SHA256, normalize

from pdf_catalog_worker.document import Options, document, snapshot
from pdf_catalog_worker.vision import vision_grid


def run() -> None:
    """Use the first two single-region cases per region with at most 60 annotated cells."""
    archive = Path(".tools/icdar-tabula.zip")
    if not archive.exists() or hashlib.sha256(archive.read_bytes()).hexdigest() != SHA256:
        raise ValueError("Run make benchmark-icdar first to populate the pinned fixture archive.")
    results = []
    with ZipFile(archive) as z, TemporaryDirectory() as tmp:
        for prefix in ("eu-", "us-"):
            count = 0
            for name in sorted(z.namelist()):
                if not (
                    "/icdar2013-dataset/" in name and name.endswith("-str.xml") and Path(name).name.startswith(prefix)
                ):
                    continue
                regions = ElementTree.fromstring(z.read(name)).findall("table/region")
                if len(regions) != 1 or len(regions[0].findall("cell")) > 60:
                    continue
                region = regions[0]
                page = int(region.attrib["page"])
                pdf = name.removesuffix("-str.xml") + ".pdf"
                path = Path(tmp) / Path(pdf).name
                path.write_bytes(z.read(pdf))
                truth = Counter(normalize(c.findtext("content")) for c in region.findall("cell"))
                truth.pop("", None)
                result = {"file": path.name, "page": page, "reference": truth.total()}
                for mode in ("native", "ocr", "vision"):
                    key = snapshot(
                        path,
                        Options(
                            ocr="force" if mode == "ocr" else "off", vision="ollama" if mode == "vision" else "off"
                        ),
                    )
                    try:
                        if mode == "vision":
                            grid, rows = vision_grid(key, page, "the main table on this page")
                            result["model"] = rows[0]["_model"] if rows else None
                            cells = Counter(normalize(v) for row in grid for v in row)
                        else:
                            cells = Counter(
                                normalize(c["value"]) for c in document(key).rows["cells"] if c["page"] == page
                            )
                        cells.pop("", None)
                        result[mode] = {"matched": (truth & cells).total(), "returned": cells.total()}
                    except ValueError as exc:
                        result[mode] = {"error": str(exc), "matched": 0, "returned": 0}
                print(result, flush=True)
                results.append(result)
                count += 1
                if count == 2:
                    break
    if len(results) != 4:
        raise ValueError("Unexpected fixture selection")
    Path(".tools/vision-results.json").write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    run()
