"""Private bounded storage for validated extractions and persistent external request counts."""

from __future__ import annotations

import argparse
import base64
import json
import os
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from filelock import FileLock

from .structure import Row


def limit(name: str, default: int, minimum: int, maximum: int) -> int:
    """Read a bounded operator setting before sending any requests."""
    raw = os.getenv("PDF_CATALOG_VISION_" + name, str(default))
    if len(raw) > 10 or not raw.isdecimal() or not minimum <= int(raw) <= maximum:
        raise ValueError(f"PDF_CATALOG_VISION_{name} must be {minimum} through {maximum}")
    return int(raw)


def folder_path() -> Path:
    """Keep results, counters, locks and the default key in an owner-only directory."""
    folder = Path(os.getenv("PDF_CATALOG_VISION_CACHE", str(Path.home() / ".cache" / "vgi-pdf-catalog" / "vision")))
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.is_symlink() or (
        os.name == "posix" and (folder.stat().st_mode & 0o077 or folder.stat().st_uid != os.getuid())
    ):
        raise ValueError("Vision cache directory must be private (mode 0700).")
    return folder


def _cipher(folder: Path) -> AESGCM:
    secret = os.getenv("PDF_CATALOG_VISION_CACHE_KEY")
    if secret is not None:
        try:
            key = base64.b64decode(secret, validate=True)
        except ValueError:
            key = b""
    else:
        path = folder / "cache.key"
        with FileLock(folder / "key.lock", timeout=10):
            if not path.exists():
                with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
                    f.write(AESGCM.generate_key(bit_length=256))
            if path.is_symlink() or (os.name == "posix" and path.stat().st_mode & 0o077):
                raise ValueError("Vision cache key must be private (mode 0600).")
            key = path.read_bytes()
    if len(key) != 32:
        raise ValueError("Invalid vision cache key. Provide 32 random bytes encoded as standard base64.")
    return AESGCM(key)


@contextmanager
def _database(folder: Path, ttl: int) -> Iterator[sqlite3.Connection]:
    """Expire stale entries and discard obsolete plaintext caches without touching budgets."""
    with closing(sqlite3.connect(folder / "results.sqlite3", timeout=15)) as db, db:
        db.execute("PRAGMA secure_delete=ON")
        db.execute("BEGIN IMMEDIATE")
        db.execute("DROP TABLE IF EXISTS results")
        db.execute(
            "CREATE TABLE IF NOT EXISTS encrypted (id TEXT PRIMARY KEY, created INTEGER, expires INTEGER, answer BLOB)"
        )
        now = int(time.time())
        db.execute("DELETE FROM encrypted WHERE expires<=? OR created<=?", (now, now - ttl))
        yield db


class ResultCache:
    """Share results across workers without keeping a database lock during network calls."""

    def __init__(self, folder: Path) -> None:
        """Initialize policy and encryption before incurring provider charges."""
        self.folder = folder
        self.ttl = limit("CACHE_TTL_SECONDS", 86400, 0, 2592000)
        self.capacity = limit("CACHE_MAX_ENTRIES", 512, 1, 10000)
        self.cipher = _cipher(folder) if self.ttl else None

    def lock(self, digest: str) -> FileLock:
        """Coalesce same-request misses using a bounded pool of process locks."""
        return FileLock(self.folder / f"request-{digest[:2]}.lock", timeout=190)

    def lookup(self, digest: str) -> Row | None:
        """Authenticate the cached response and its association with this request."""
        if not self.cipher:
            return None
        with _database(self.folder, self.ttl) as db:
            row = db.execute("SELECT answer FROM encrypted WHERE id=?", (digest,)).fetchone()
        if not row:
            return None
        data = row[0]
        try:
            clear = self.cipher.decrypt(data[:12], data[12:], digest.encode())
        except InvalidTag, ValueError:
            raise ValueError(
                "Cannot authenticate cached answer. Check the cache key or run vgi-pdf-cache purge."
            ) from None
        answer: Row = json.loads(clear)
        return answer

    def save(self, digest: str, answer: Row) -> None:
        """Evict the oldest results first. Never write plaintext payloads to SQLite."""
        if not self.cipher:
            return
        nonce = os.urandom(12)
        data = nonce + self.cipher.encrypt(nonce, json.dumps(answer).encode(), digest.encode())
        now = int(time.time())
        with _database(self.folder, self.ttl) as db:
            db.execute("INSERT OR REPLACE INTO encrypted VALUES (?,?,?,?)", (digest, now, now + self.ttl, data))
            db.execute(
                "DELETE FROM encrypted WHERE rowid IN (SELECT rowid FROM encrypted "
                "ORDER BY created DESC,rowid DESC LIMIT -1 OFFSET ?)",
                (self.capacity,),
            )


def budget(folder: Path, *, reserve: bool = False) -> int:
    """Share a UTC daily attempt counter across providers and survive purges and restarts."""
    maximum = limit("MAX_CALLS", 1, 0, 10000)
    with closing(sqlite3.connect(folder / "budget.sqlite3", timeout=15)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS budget (day TEXT PRIMARY KEY, n INTEGER)")
        today = datetime.now(UTC).date().isoformat()
        db.execute("INSERT OR IGNORE INTO budget VALUES (?,0)", (today,))
        if reserve and not db.execute("UPDATE budget SET n=n+1 WHERE day=? AND n<?", (today, maximum)).rowcount:
            raise ValueError("Daily external vision request limit reached. Review PDF_CATALOG_VISION_MAX_CALLS.")
        return int(db.execute("SELECT n FROM budget WHERE day=?", (today,)).fetchone()[0])


def main() -> None:
    """Inspect or clear answers without exposing values, prompts, credentials or paths."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("stats", "purge"))
    args = parser.parse_args()
    folder = folder_path()
    ttl = limit("CACHE_TTL_SECONDS", 86400, 0, 2592000)
    with _database(folder, ttl) as db:
        if args.action == "purge":
            db.execute("DELETE FROM encrypted")
        count, size = db.execute("SELECT count(*),coalesce(sum(length(answer)),0) FROM encrypted").fetchone()
    print(json.dumps({"entries": count, "bytes": size, "external_attempts_today_utc": budget(folder)}))
