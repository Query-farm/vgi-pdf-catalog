"""Vision extraction contracts, external consent, evidence and exact type checks."""

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest
from vgi.arguments import AnyArrowValue

from pdf_catalog_worker import providers
from pdf_catalog_worker.document import SAMPLE, Options, snapshot
from pdf_catalog_worker.extraction import extract
from pdf_catalog_worker.providers import Provider
from pdf_catalog_worker.structured import DataArgs, _cast, layout, typed_rows
from pdf_catalog_worker.vision import bounds, vision_grid
from pdf_catalog_worker.worker import PdfCatalog

SCAN = Path(__file__).parents[1] / "examples" / "scanned-invoice.pdf"


def test_off_and_hosted_modes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PDF_CATALOG_EXTERNAL_PROVIDER", raising=False)
    for engine in ("openai", "anthropic", "ollama"):
        with pytest.raises(ValueError, match="local stdio"):
            PdfCatalog().catalog_attach(
                name="pdf_catalog", options={"vision": engine}, data_version_spec=None, implementation_version=None
            )
    for engine in ("openai", "anthropic"):
        with pytest.raises(ValueError, match="disabled"):
            providers.provider(engine)
    with pytest.raises(ValueError, match="Enable VISION"):
        vision_grid(snapshot(SAMPLE), 1, "table")
    with pytest.raises(ValueError, match="VISION must"):
        Options(vision="https://example.com")


@pytest.mark.parametrize(
    "base", ["http://example.com", "https://key@example.org", "https://example.org?token=value", "file:///tmp/"]
)
def test_invalid_endpoints(base: str) -> None:
    with pytest.raises(ValueError, match="HTTPS"):
        providers._post(base, "/test", {}, {})


def test_cache_and_failed_request_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key = snapshot(SCAN, Options(vision="openai"))
    monkeypatch.setenv("PDF_CATALOG_VISION_CACHE", str(tmp_path / "cache"))
    monkeypatch.setenv("PDF_CATALOG_VISION_MAX_CALLS", "2")
    monkeypatch.setattr(
        providers, "provider", lambda kind: Provider(kind, "test", "https://example.org", token="fixture-secret")
    )
    calls = []

    def respond(*args: Any) -> dict[str, Any]:
        calls.append(1)
        if len(calls) == 1:
            return {"box": [0, 0, 40, 40], "headers": ["Value"], "rows": [["A", "B"]]}
        return {"box": [0, 0, 1000, 1000], "headers": ["Value"], "rows": [["first"]]}

    monkeypatch.setattr(providers, "_invoke", respond)
    with pytest.raises(ValueError, match="rectangular"):
        vision_grid(key, 1, "orders")
    for _ in range(2):
        grid, rows = vision_grid(key, 1, "orders")
        assert grid[1] == ["first"]
        assert rows[0]["_validation"] == "vision_only" and rows[0]["_x1"] == 612
    assert len(calls) == 2
    with pytest.raises(ValueError, match="limit reached"):
        vision_grid(key, 1, "a different table")
    assert len(calls) == 2
    assert b"fixture-secret" not in (tmp_path / "cache" / "results.sqlite3").read_bytes()


def test_field_checks_do_not_overwrite_native_evidence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key = snapshot(SAMPLE, Options(vision="ollama"))
    monkeypatch.setenv("PDF_CATALOG_VISION_CACHE", str(tmp_path / "cache"))
    monkeypatch.setattr(providers, "provider", lambda kind: Provider(kind, "test", "loopback"))

    def respond(*args: Any) -> dict[str, Any]:
        return {
            name: {"value": v, "box": [10, 20, 100, 200]}
            for name, v in [
                ("Report type", "Other"),
                ("Product", "Pears"),
                ("Missing", ""),
                ("Supplier", "Unknown company"),
            ]
        }

    monkeypatch.setattr(providers, "_invoke", respond)
    rows = extract(key, "Report type,Product,Missing,Supplier", 1, "vision")
    assert [r["status"] for r in rows] == ["conflict", "quoted", "missing", "vision_only"]
    assert "Fictional sales example" in rows[0]["evidence"]
    assert rows[0]["value"] == "Other"
    assert extract(key, "Report type", 1)[0]["value"] == "Fictional sales example"
    with pytest.raises(ValueError, match="bounding"):
        bounds([2, 1, 1, 4], {"width": 60, "height": 80})


def test_explicit_types_and_nulls() -> None:
    assert _cast("2026-09-05", pa.date32()) == date(2026, 9, 5)
    assert _cast("false", pa.bool_()) is False
    assert _cast(" ", pa.int64()) is None
    assert _cast("0.10", pa.decimal128(5, 2)) == Decimal("0.10")
    key = snapshot(SAMPLE)
    args = DataArgs(
        request="Q2",
        columns=AnyArrowValue({"product": "VARCHAR", "units": "INTEGER"}, 1, "columns"),
        page=2,
        method="native",
    )
    assert typed_rows(key, args)[0]["units"] == 17
    for schema in [
        {"_page": "INTEGER"},
        {"qty": "INTEGER; SELECT 1"},
        {"n": "DECIMAL(1,3)"},
        {"a": "DATE", "A": "DATE"},
    ]:
        with pytest.raises(ValueError):
            layout(AnyArrowValue(schema, 1, "columns"))


@pytest.mark.parametrize(
    ("value", "kind"),
    [
        ("1.236", pa.decimal128(5, 2)),
        ("1.23", pa.int32()),
        ("2147483648", pa.int32()),
        ("2025-02-29", pa.date32()),
        ("maybe", pa.bool_()),
    ],
)
def test_invalid_values_are_not_silently_coerced(value: str, kind: pa.DataType) -> None:
    with pytest.raises((OverflowError, ValueError)):
        _cast(value, kind)


@pytest.mark.parametrize("raw", ['{"qty":"INTEGER","qty":"VARCHAR"}', '{"qty":NaN}', '{"qty":"DECIMAL(0,0)"}'])
def test_invalid_json_or_precision(raw: str) -> None:
    with pytest.raises(ValueError):
        layout(AnyArrowValue(raw, 1, "columns"))


@pytest.mark.parametrize(
    ("content", "finish"),
    [
        ('{"qty":"12","qty":"45"}', "stop"),
        ('{"f":{"value":"safe","value":"changed"}}', "stop"),
        ('{"qty":"1"}', "length"),
        ('{"qty":"1"}', None),
        ('{"qty":NaN}', "stop"),
        ('{"qty":"1"}', "content_filter"),
        ("truncated-secret", "stop"),
    ],
)
def test_invalid_envelope(monkeypatch: pytest.MonkeyPatch, content: str, finish: str | None) -> None:
    result = {"choices": [{"message": {"content": content}, "finish_reason": finish}]}
    monkeypatch.setattr(providers, "_post", lambda *args: result)
    with pytest.raises(ValueError) as exc:
        providers._invoke(Provider("openai", "test", "loopback"), "image", "request", {})
    assert "truncated-secret" not in str(exc.value)


def test_alternate_openai_token_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    for k, v in {
        "EXTERNAL_PROVIDER": "openai",
        "VISION_BASE_URL": "http://127.0.0.1:1234/v1",
        "VISION_MODEL": "local",
        "VISION_TOKEN_PARAMETER": "max_completion_tokens",
        "VISION_MAX_TOKENS": "250",
    }.items():
        monkeypatch.setenv("PDF_CATALOG_" + k, v)
    monkeypatch.delenv("PDF_CATALOG_VISION_API_KEY", raising=False)

    def post(base: str, path: str, headers: dict[str, str], payload: dict[str, Any]) -> dict[str, Any]:
        assert payload["max_completion_tokens"] == 250 and "max_tokens" not in payload
        return {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]}

    monkeypatch.setattr(providers, "_post", post)
    assert providers._invoke(providers.provider("openai"), "image", "test", {}) == {}


def test_literal_commas_in_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    from pdf_catalog_worker import extraction

    def respond(key: bytes, page: int, names: list[str]) -> list[dict[str, Any]]:
        assert names == ["Total price (grand total, amount only, preserve separators)", "Invoice number"]
        return []

    monkeypatch.setattr(extraction, "vision_fields", respond)
    key = snapshot(SAMPLE, Options(vision="ollama"))
    extract(key, '["Total price (grand total, amount only, preserve separators)","Invoice number"]', 1, "vision")
    for bad in ("[invalid", '["A",null]', '["a"," A "]', "[]", '[["B"]]', '[""]', '["A"]' * 2000):
        with pytest.raises(ValueError):
            extract(key, bad, 1, "vision")
