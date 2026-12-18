"""Compare record reads against manually transcribed public examples. No external inference."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import urllib.request
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import duckdb

ROOT = Path(".tools/record-inputs")
MANIFEST = Path("benchmarks/record-cases.json")


def inputs(data):
    """Download once and pin the original bytes, including before separating pages."""
    ROOT.mkdir(exist_ok=True, parents=True)
    result = {}
    for source, (url, digest) in data["sources"].items():
        path = ROOT / (source + (".pdf" if url.endswith(".pdf") else ".zip"))
        if not path.is_file():
            with urllib.request.urlopen(url, timeout=90) as stream:
                blob = stream.read(32 * 1024 * 1024 + 1)
            if hashlib.sha256(blob).hexdigest() != digest:
                raise ValueError(f"Download changed for {source}. Review the annotations before re-pinning.")
            path.write_bytes(blob)
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"Unexpected checksum for {source}")
        result[source] = path
    return result


def prepare(sources, case, folder):
    """Select only explicitly annotated PDFs and pages."""
    source = case["source"]
    path = sources[source]
    if "file" in case:
        with ZipFile(path) as archive:
            (name,) = [n for n in archive.namelist() if Path(n).name == case["file"]]
            path = folder / Path(name).name
            path.write_bytes(archive.read(name))
    if "page" in case:
        num = str(case["page"])
        subprocess.run(
            ["pdfseparate", "-f", num, "-l", num, str(path), str(folder / (source + "-%d.pdf"))],
            check=True,
            capture_output=True,
        )
        path = folder / f"{source}-{num}.pdf"
    return path


def norm(value):
    """Ignore whitespace only. Preserve case, symbols, punctuation and leading zeroes."""
    return "".join(str(value or "").split())


def score(expected, actual, strict):
    """Pair by printed identifier, once per occurrence. Score complete records and individual values."""
    pending = list(expected)
    counts = Counter(
        expected=len(expected),
        returned=len(actual),
        fields=sum(map(len, expected)),
        exact=0,
        matched_fields=0,
        missing=0,
        extra=0,
        silent=0,
        wrong_strict=0,
        strict_pass=int(strict),
    )
    for values, status in actual:
        ref = next((r for r in pending if norm(r[0]) == norm(values[0])), None)
        if ref is None:
            counts["extra"] += 1
            correct = False
        else:
            pending.remove(ref)
            matches = sum(norm(v) == norm(r) for v, r in zip(values, ref, strict=True))
            counts["matched_fields"] += matches
            correct = matches == len(ref)
            counts["exact"] += int(correct)
        if not correct and status in ("native", "matched"):
            counts["silent"] += 1
    counts["missing"] = len(pending)
    counts["wrong_strict"] = int(strict and (counts["exact"] != len(expected) or counts["extra"] > 0))
    return counts


def literal(value):
    """Quote a SQL literal from the pinned manifest."""
    return "'" + str(value).replace("'", "''") + "'"


def measure(db, worker, path, case, method):
    """Exercise the real SQL binder, scanner, and strict import checks."""
    vision = "VISION 'ollama'," if method == "vision" else ""
    db.execute(f"ATTACH 'pdf_extractor' AS doc (TYPE vgi,{vision} PDF_PATH {literal(path)},LOCATION {literal(worker)})")
    try:
        labels = case["fields"]
        columns = json.dumps(dict.fromkeys(labels, "VARCHAR"))
        args = f"starts_with:={literal(labels[0])},page:=1,columns:={literal(columns)},method:={literal(method)}"
        sql = "SELECT * FROM doc.read_records(" + args
        rows = db.execute(sql + ")").fetchall()
        names = [col[0] for col in db.description]
        actual = [(row[-len(labels) :], row[names.index("_validation")]) for row in rows]
        try:
            db.execute(sql + f",expected_rows:={len(case['rows'])},validation:='strict')").fetchall()
            strict = True
        except duckdb.Error as exc:
            if not any(msg in str(exc) for msg in ("Strict record validation failed", "data rows", "No records found")):
                raise
            strict = False
        return score(case["rows"], actual, strict)
    finally:
        db.execute("DETACH doc")


def main():
    """Run the same declared schemas in both modes, keeping model responses local."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--vision", action="store_true")
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--extra-layouts", action="store_true", help="Run additional telephone and wrapped-line cases")
    parser.add_argument("--cache", type=Path, help="Optional private cache to replay a local model run")
    parser.add_argument("--output", type=Path, default=Path(".tools/records.json"))
    args = parser.parse_args()
    data = json.loads(MANIFEST.read_text())
    if args.extra_layouts:
        data["cases"] = json.loads(Path("benchmarks/record-layouts.json").read_text())
        data["sources"] = {"directory": data["sources"]["directory"]}
    sources = inputs(data)
    worker = os.environ.get("PDF_TEST_WORKER", ".venv/bin/vgi-pdf-extractor-worker")
    method = "vision" if args.vision else "native"
    results = {
        "method": method,
        "manifest": hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest(),
        "cases": {},
    }
    if args.vision:
        results["model"] = os.getenv("PDF_CATALOG_OLLAMA_VISION_MODEL", "qwen3-vl:4b-instruct")
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=10) as stream:
            models = json.load(stream)["models"]
        name = results["model"]
        results["revision"] = next(m["digest"] for m in models if m["name"] in (name, name + ":latest"))
    total = Counter()
    with TemporaryDirectory() as tmp, duckdb.connect() as db:
        folder = Path(tmp)
        os.environ["PDF_CATALOG_VISION_CACHE"] = str(args.cache.resolve() if args.cache else folder / "cache")
        db.execute("CREATE EXTENSION REPOSITORY IF NOT EXISTS query.farm; INSTALL AND LOAD vgi FROM query.farm")
        for case in data["cases"]:
            path = prepare(sources, case, folder)
            try:
                result = measure(db, worker, path, case, method)
            except duckdb.Error as exc:
                if not args.vision:
                    raise
                print(path.name, str(exc).splitlines()[0][:165], file=sys.stderr)
                result = score(case["rows"], [], False)
                if "Invalid vision bounding box" in str(exc) or "Vision omitted every" in str(exc):
                    result["model_rejections"] = 1
                else:
                    result["errors"] = 1
            results["cases"][path.name] = dict(result)
            total.update(result)
            print(
                path.name,
                result["matched_fields"],
                "/",
                result["fields"],
                "silent",
                result["silent"],
                "strict",
                result["strict_pass"],
                flush=True,
            )
    results["total"] = dict(total)
    args.output.write_text(json.dumps(results, indent=2, sort_keys=True) + "\n")
    print(dict(total))
    if total["silent"] or total["wrong_strict"] or total["errors"]:
        raise SystemExit("Unexpected acceptance or worker failure. Inspect the per-case scores.")
    if args.baseline and results != json.loads(args.baseline.read_text()):
        raise SystemExit("Per-case scores changed. Inspect the comparison before revising the baseline.")


if __name__ == "__main__":
    main()
