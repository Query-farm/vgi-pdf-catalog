"""Run both external vision protocols against a disposable local HTTP fixture via stock DuckDB."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread


class Fixture(BaseHTTPRequestHandler):
    """Accept synthetic invoice requests only."""

    calls: list[str] = []

    def do_POST(self) -> None:
        """Check authentication, image framing and token cap for both adapters."""
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert request["model"] == "fixture" and request["max_tokens"] == 512
        user = request["messages"][-1]["content"]
        if self.path == "/v1/messages":
            assert self.headers["x-api-key"] == "fixture-key"
            assert self.headers["anthropic-version"] == "2023-06-01"
            data = user[0]["source"]["data"]
            prompt = user[1]["text"]
        else:
            assert self.path == "/v1/chat/completions"
            assert self.headers["authorization"] == "Bearer fixture-key"
            prompt = user[0]["text"]
            data = user[1]["image_url"]["url"].removeprefix("data:image/png;base64,")
        assert base64.b64decode(data, validate=True).startswith(b"\x89PNG")
        assert "scanned-invoice.pdf" not in prompt
        self.calls.append(self.path)
        box = [80, 300, 900, 540]
        if "Transcribe repeated labeled records" in prompt:
            obj = {
                "records": [
                    {"invoice_number": {"value": "48217", "box": box}, "amount_due": {"value": "$105.50", "box": box}}
                ]
            }
        elif "Invoice number" in prompt:
            obj = {
                "Invoice number": {"value": "48217", "box": box},
                "Amount due": {"value": "$105.50", "box": box},
                "Supplier": {"value": "Orchard Farm Supplies", "box": box},
                "Purchase order": {"value": "", "box": [0, 0, 0, 0]},
            }
        elif "description" in prompt:
            obj = {"box": box, "rows": [{"description": "Apples", "quantity": "12", "unit_price": "3.50"}]}
        else:
            obj = {
                "box": box,
                "headers": ["Product", "Units", "Price"],
                "rows": [["Apples", "12", "3.50"], ["Pears", "8", "4.00"], ["Plums", "60", "5.25"]],
            }
        text = json.dumps(obj)
        body = json.dumps(
            {"content": [{"type": "text", "text": text}], "stop_reason": "end_turn"}
            if self.path.endswith("messages")
            else {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def run(sql: str) -> None:
    """Exercise the same worker with new processes and verify evidence status."""
    import duckdb

    with duckdb.connect() as db:
        results = []
        statements = db.extract_statements(sql)
        record_sql = """SELECT invoice_number, amount_due, _validation FROM invoice.read_records(
            method:='vision',page:=1,starts_with:='Invoice number',
            columns:={'Invoice number':'VARCHAR','Amount due':'DECIMAL(10,2)'})"""
        if sys.argv[1] == "plan":
            for stmt in statements[:-3]:
                db.execute(stmt)
            for stmt in [*statements[-3:], *db.extract_statements(record_sql)]:
                for prefix in ("DESCRIBE ", "EXPLAIN "):
                    db.execute(prefix + stmt.query).fetchall()
                db.execute(stmt.query.rstrip().rstrip(";") + " LIMIT 0").fetchall()
            return
        for statement in statements:
            results.append(db.execute(statement).fetchall())
        fields, grid, typed = results[-3:]
        answer = db.execute(record_sql).fetchall()
        assert len(answer) == 1 and answer[0][::2] == ("48217", "matched") and str(answer[0][1]) == "105.50", answer
        assert (
            db.execute("""SELECT name,value,status,evidence FROM invoice.extract_fields(
        '["Invoice number","Amount due","Supplier","Purchase order"]',method:='vision') ORDER BY name""").fetchall()
            == fields
        )
        assert fields[0][1:3] == ("$105.50", "matched"), fields
        assert [row[3] for row in grid] == ["matched", "matched", "conflict"], grid
        assert typed[0][3] == "conflict", typed
        try:
            db.execute(
                "SELECT * FROM invoice.read_table('Produce orders',method:='vision',validation:='strict') LIMIT 1"
            ).fetchall()
        except duckdb.Error as exc:
            assert "Row validation failed" in str(exc), exc
        else:
            raise AssertionError("A conflicting last row was accepted")
        for sql_check, reason in [
            (
                "SELECT * FROM invoice.extract_fields('Invoice number,Amount due,Supplier,Purchase order',"
                "method:='vision',validation:='strict') LIMIT 1",
                "Field validation",
            ),
            (
                "SELECT * FROM invoice.extract_data('Extract every invoice line item',"
                "columns:={'description':'VARCHAR','quantity':'INTEGER','unit_price':'DECIMAL(18,2)'},"
                "method:='vision',require_evidence:=true) LIMIT 1",
                "Row validation",
            ),
            ("SELECT * FROM invoice.extract_data('orders',columns:={'units':'INTEGER'})", "explicitly"),
        ]:
            try:
                db.execute(sql_check).fetchall()
            except duckdb.Error as exc:
                assert reason in str(exc), exc
            else:
                raise AssertionError("Weak evidence or implicit external inference was accepted")
        db.execute("DETACH invoice")
        db.execute(statements[-4].query.replace("OCR 'auto',", ""))
        assert db.execute(record_sql).fetchone()[2] == "vision_only"
        unknown = db.execute(
            "SELECT _headers,_values,_validation FROM invoice.read_table(1,'Produce orders',"
            "method:='vision') ORDER BY _row"
        ).fetchall()
        assert unknown[0] == (["Product", "Units", "Price"], ["Apples", "12", "3.50"], "vision_only"), unknown
        assert typed[0][:2] == ("Apples", 12) and str(typed[0][2]) == "3.50"


def main() -> None:
    """Check uncached requests, cross-process cache hits and the daily request cap."""
    if len(sys.argv) > 1:
        run(sys.stdin.read())
        return
    with TemporaryDirectory() as tmp, HTTPServer(("127.0.0.1", 0), Fixture) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        for kind in ("openai", "anthropic"):
            sql = Path("examples/vision.sql").read_text().replace("VISION 'ollama'", f"VISION '{kind}'")
            if worker := os.getenv("PDF_TEST_WORKER"):
                sql = sql.replace(".venv/bin/vgi-pdf-extractor-worker", worker.replace("'", "''"))
            env = {
                **{key: value for key, value in os.environ.items() if not key.startswith("PDF_CATALOG_")},
                "PDF_CATALOG_EXTERNAL_PROVIDER": kind,
                "PDF_CATALOG_VISION_MODEL": "fixture",
                "PDF_CATALOG_VISION_API_KEY": "fixture-key",
                "PDF_CATALOG_VISION_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
                "PDF_CATALOG_VISION_CACHE": str(Path(tmp) / kind),
                "PDF_CATALOG_VISION_MAX_CALLS": "4",
                "PDF_CATALOG_VISION_MAX_TOKENS": "512",
            }
            Fixture.calls.clear()
            subprocess.run([sys.executable, __file__, "plan"], env=env, text=True, input=sql, check=True, timeout=60)
            assert not Fixture.calls, Fixture.calls
            for _ in range(2):
                subprocess.run(
                    [sys.executable, __file__, "query"], env=env, text=True, input=sql, check=True, timeout=60
                )
                assert len(Fixture.calls) == 4
            capped = subprocess.run(
                [sys.executable, __file__, "query"],
                env=env,
                text=True,
                input=sql.replace("Produce orders", "orders"),
                capture_output=True,
                timeout=60,
            )
            assert capped.returncode and "Daily external vision request limit reached" in capped.stderr, capped.stderr
            assert len(Fixture.calls) == 4
            print(kind, "passed all four SQL functions, cache reuse and budget refusal.")
        server.shutdown()
        thread.join()


if __name__ == "__main__":
    main()
