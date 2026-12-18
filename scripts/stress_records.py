"""Exercise DuckDB against the supported page limit and measure the child worker's RSS."""

import json
import os
import platform
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread

import duckdb
import psutil
from reportlab.pdfgen.canvas import Canvas


def generate(path, pages):
    """Generate 15 employees per page with three observations each."""
    pdf = Canvas(str(path), pagesize=(612, 792), invariant=1)
    for page in range(pages):
        for i in range(15):
            number = page * 15 + i
            y = 758 - i * 49
            pdf.drawString(40, y, f"Employee ID: {number:06d}")
            pdf.drawString(40, y - 14, f"Name: Worker {number}")
            pdf.drawString(40, y - 28, f"Salary: ${50000 + number}")
        pdf.showPage()
    pdf.save()


def exercise(pages, folder):
    """Measure attach, typed scan, all evidence and a repeated scan of one immutable PDF."""
    path = folder / f"{pages}.pdf"
    generate(path, pages)
    expected = 15 * pages
    worker = os.getenv("PDF_TEST_WORKER", ".venv/bin/vgi-pdf-catalog-worker").replace("'", "''")
    done = Event()
    samples = []
    root = psutil.Process()

    def sample():
        while not done.wait(0.1):
            for proc in root.children(recursive=True):
                try:
                    if any("vgi-pdf-catalog-worker" in s for s in proc.cmdline()):
                        samples.append(proc.memory_info().rss)
                except psutil.NoSuchProcess, psutil.AccessDenied:
                    continue

    thread = Thread(target=sample, daemon=True)
    with duckdb.connect() as db:
        db.execute("LOAD vgi")
        thread.start()
        try:
            start = time.perf_counter()
            try:
                db.execute(f"ATTACH '{path}' AS d (TYPE vgi,LOCATION '{worker}')")
            except duckdb.Error as exc:
                if pages == 301 and "Too many pages" in str(exc):
                    return {"pages": pages, "rejected": True}
                raise
            assert pages <= 300
            attached = time.perf_counter()
            sql = f"""SELECT count(*),count(DISTINCT employee_id),sum(salary),count(distinct _record_id) FROM
                d.read_records(kind:='employee',validation:='strict',expected_rows:={expected})"""
            row = db.execute(sql).fetchone()
            assert row == (expected, expected, 50000 * expected + expected * (expected - 1) // 2, expected), row
            scanned = time.perf_counter()
            assert (
                db.execute("""SELECT count(*),count(distinct (_record_id,field_name)),count(viewer_url)
                               FROM d.record_fields""").fetchone()
                == (expected * 3,) * 3
            )
            evidence = time.perf_counter()
            assert db.execute(sql).fetchone() == row
            end = time.perf_counter()
        finally:
            done.set()
            thread.join()
    assert samples, "Did not observe the worker process"
    return {
        "pages": pages,
        "records": expected,
        "fields": expected * 3,
        "attach_s": round(attached - start, 3),
        "scan_s": round(scanned - attached, 3),
        "evidence_s": round(evidence - scanned, 3),
        "repeat_s": round(end - evidence, 3),
        "rss_mib": round(max(samples) / 1048576, 1),
    }


def main():
    """Use a fresh connection per size. Validate duplicate-free scans and an oversized input."""
    with TemporaryDirectory() as tmp, duckdb.connect() as db:
        db.execute("CREATE EXTENSION REPOSITORY IF NOT EXISTS query.farm; INSTALL AND LOAD vgi FROM query.farm")
        results = []
        for pages in (10, 100, 300, 301):
            result = exercise(pages, Path(tmp))
            results.append(result)
            print(result, flush=True)
        report = {
            "system": platform.system(),
            "arch": platform.machine(),
            "duckdb": duckdb.__version__,
            "runs": results,
        }
        Path(".tools/stress-records.json").write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
