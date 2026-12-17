"""Operator policy, retention, concurrency and transport failures."""

import base64
import json
import os
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from pdf_catalog_worker import cache, providers
from pdf_catalog_worker.document import SAMPLE, Options, snapshot
from pdf_catalog_worker.providers import Provider, TransientError
from pdf_catalog_worker.vision import vision_grid


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in list(os.environ):
        if name.startswith("PDF_CATALOG_VISION_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("PDF_CATALOG_VISION_CACHE", str(tmp_path / "store"))
    monkeypatch.setattr(
        providers, "provider", lambda kind: Provider(kind, "test", "https://example.org", token="secret")
    )
    return cache.folder_path()


def test_retention_and_purge(folder: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("PDF_CATALOG_VISION_CACHE_MAX_ENTRIES", "2")
    monkeypatch.setenv("PDF_CATALOG_VISION_CACHE_TTL_SECONDS", "30")
    path = folder / "results.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE results (id TEXT PRIMARY KEY, answer TEXT)")
        db.execute("INSERT INTO results VALUES ('old','unprotected-value')")
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now)
    store = cache.ResultCache(folder)
    secret = {"value": "sensitive text"}
    for k in "abc":
        store.save(k, secret)
    assert store.lookup("a") is None and store.lookup("c") == secret
    assert b"sensitive text" not in path.read_bytes() and b"unprotected-value" not in path.read_bytes()
    now += 30
    assert store.lookup("b") is None
    store.save("d", secret)
    assert cache.budget(folder, reserve=True) == 1
    for action, entries in [("stats", 1), ("purge", 0)]:
        monkeypatch.setattr(sys, "argv", ["vgi-pdf-cache", action])
        cache.main()
        stats = json.loads(capsys.readouterr().out)
        assert stats["entries"] == entries and stats["external_attempts_today_utc"] == 1
        assert "sensitive text" not in json.dumps(stats)
    with pytest.raises(ValueError, match="limit reached"):
        cache.budget(folder, reserve=True)


def test_wrong_key_and_no_storage(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PDF_CATALOG_VISION_CACHE_TTL_SECONDS", "0")
    store = cache.ResultCache(folder)
    store.save("x", {"name": "sensitive"})
    assert store.lookup("x") is None and not list(folder.iterdir())
    monkeypatch.delenv("PDF_CATALOG_VISION_CACHE_TTL_SECONDS")
    monkeypatch.setenv("PDF_CATALOG_VISION_CACHE_KEY", base64.b64encode(os.urandom(32)).decode())
    cache.ResultCache(folder).save("x", {"name": "sensitive"})
    assert not (folder / "cache.key").exists()
    monkeypatch.setenv("PDF_CATALOG_VISION_CACHE_KEY", base64.b64encode(os.urandom(32)).decode())
    with pytest.raises(ValueError, match="authenticate"):
        cache.ResultCache(folder).lookup("x")
    monkeypatch.setenv("PDF_CATALOG_VISION_CACHE_KEY", "invalid")
    with pytest.raises(ValueError, match="Invalid vision cache key"):
        cache.ResultCache(folder)


def reply() -> dict[str, Any]:
    return {"box": [0, 0, 100, 100], "headers": ["Note"], "rows": [["sensitive"]]}


def test_concurrent_workers_coalesce(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key = snapshot(SAMPLE, Options(vision="openai"))
    calls = []

    def invoke(*args: Any) -> dict[str, Any]:
        calls.append(1)
        time.sleep(0.05)
        return reply()

    monkeypatch.setattr(providers, "_invoke", invoke)
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: vision_grid(key, 1, "orders")[0], range(4)))
    assert len(calls) == 1 and cache.budget(folder) == 1 and all(r == results[0] for r in results)


@pytest.mark.parametrize(("after", "attempts", "success"), [(None, 2, True), ("2", 2, True), ("90", 1, False)])
def test_transient_errors(
    folder: Path,
    monkeypatch: pytest.MonkeyPatch,
    after: str | None,
    attempts: int,
    success: bool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PDF_CATALOG_VISION_MAX_CALLS", "2")
    monkeypatch.setenv("PDF_CATALOG_VISION_RETRIES", "1")
    monkeypatch.setenv("PDF_CATALOG_VISION_METRICS", "1")
    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    key = snapshot(SAMPLE, Options(vision="openai"))
    calls = []

    def post(*args: Any) -> dict[str, Any]:
        calls.append(1)
        if len(calls) == 1:
            raise TransientError(429, after)
        return {
            "choices": [{"message": {"content": json.dumps(reply())}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 20, "debug": "secret"},
        }

    monkeypatch.setattr(providers, "_post", post)
    if success:
        for _ in range(2):
            vision_grid(key, 1, "private prompt")
    else:
        with pytest.raises(TransientError):
            vision_grid(key, 1, "private prompt")
    assert len(calls) == cache.budget(folder) == attempts
    log = capsys.readouterr().err
    assert not any(s in log for s in ("sensitive", "secret", "private prompt", "example.org"))
    if success:
        assert '"input_tokens": 120' in log and '"cache_hit"' in log


def test_retry_never_exceeds_budget(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PDF_CATALOG_VISION_RETRIES", "2")
    monkeypatch.setattr(time, "sleep", lambda seconds: None)

    def post(*args: Any) -> dict[str, Any]:
        raise TransientError(503, None)

    monkeypatch.setattr(providers, "_post", post)
    with pytest.raises(ValueError, match="limit reached"):
        vision_grid(snapshot(SAMPLE, Options(vision="openai")), 1, "orders")
    assert cache.budget(folder) == 1


def test_independent_requests_can_proceed(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from threading import Barrier

    monkeypatch.setenv("PDF_CATALOG_VISION_MAX_CALLS", "2")
    key = snapshot(SAMPLE, Options(vision="openai"))
    barrier = Barrier(2, timeout=5)

    def invoke(*args: Any) -> dict[str, Any]:
        barrier.wait()
        return reply()

    monkeypatch.setattr(providers, "_image", lambda *args: "image")
    monkeypatch.setattr(providers, "_invoke", invoke)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda name: vision_grid(key, 1, name)[0], ["products", "prices"]))
    assert cache.budget(folder) == 2 and results[0] == results[1]


def test_network_timeout_is_not_retried_or_logged(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Timeout:
        def __init__(self, host: str, port: int | None, timeout: int) -> None:
            assert timeout == 5

        def request(self, *args: Any) -> None:
            raise TimeoutError("sensitive provider message")

        def close(self) -> None:
            pass

    monkeypatch.setenv("PDF_CATALOG_VISION_TIMEOUT_SECONDS", "5")
    monkeypatch.setenv("PDF_CATALOG_VISION_RETRIES", "2")
    monkeypatch.setattr(providers, "HTTPSConnection", Timeout)
    with pytest.raises(ValueError, match="unavailable") as exc:
        vision_grid(snapshot(SAMPLE, Options(vision="openai")), 1, "orders")
    assert "sensitive" not in str(exc.value) and exc.value.__suppress_context__
    assert cache.budget(folder) == 1


@pytest.mark.parametrize("code", [401, 403, 302, 429, 503])
def test_http_status_and_redaction(code: int, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Failure:
        def __init__(self, *args: Any, **kw: Any) -> None:
            self.status = code

        def request(self, *args: Any) -> None:
            pass

        def getresponse(self) -> Failure:
            return self

        def getheader(self, key: str) -> str:
            assert key == "Retry-After"
            return "60"

        def read(self, *args: Any) -> None:
            pytest.fail("Provider error body should be ignored.")

        def close(self) -> None:
            pass

    monkeypatch.setattr(providers, "HTTPSConnection", Failure)
    with pytest.raises(ValueError, match=f"HTTP {code}") as exc:
        vision_grid(snapshot(SAMPLE, Options(vision="openai")), 1, "orders")
    assert isinstance(exc.value, TransientError) == (code in (429, 503))
    assert cache.budget(folder) == 1
