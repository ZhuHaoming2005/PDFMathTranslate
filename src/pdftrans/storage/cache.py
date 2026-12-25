"""A process-local bounded LRU backed by a generation-checked SQLite cache."""

import hashlib
import json
import shutil
import sqlite3
import threading
import time
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path

from pdftrans.config.models import ProviderProfile
from pdftrans.translators.types import Payload, TranslateRequest


def cache_key(profile: ProviderProfile, request: TranslateRequest, payload: Payload) -> bytes:
    # Payload is captured before any request headers are authenticated.
    material = {
        "version": 2,  # Do not replay translations admitted before rich-text validation.
        "provider": profile.identity(),
        "path": request.path,
        "languages": (request.lang_in, request.lang_out),
        "text": request.text,
        "glossary": request.glossary_digest,
        "payload": asdict(payload),
    }
    canonical = json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).digest()


@dataclass
class _Writer:
    done: threading.Event = field(default_factory=threading.Event)
    completed: bool = False


class TwoTierCache:
    def __init__(
        self,
        path: Path,
        target_bytes: int = 512 << 20,
        *,
        l1_size: int = 512,
        item_limit: int = 256 << 10,
        min_free_bytes: int = 64 << 20,
    ):
        self.path = path
        self.target = target_bytes
        self.l1_size = l1_size
        self.item_limit = item_limit
        self.min_free = min_free_bytes
        self._lock = threading.RLock()
        self._lru: OrderedDict[bytes, str] = OrderedDict()
        # The same key can acquire another translation before the next flush.
        self._hits: Counter[tuple[bytes, str]] = Counter()
        self._pending: dict[tuple[int, bytes], _Writer] = {}
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=10)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS metadata (
                id INTEGER PRIMARY KEY CHECK (id=1), cache_epoch INTEGER NOT NULL,
                size INTEGER NOT NULL, last_vacuum INTEGER NOT NULL);
            INSERT OR IGNORE INTO metadata VALUES (1,0,0,0);
            CREATE TABLE IF NOT EXISTS translations (
                key BLOB PRIMARY KEY CHECK(length(key)=32), value TEXT NOT NULL,
                bytes INTEGER NOT NULL, hits INTEGER NOT NULL DEFAULT 0, touched INTEGER NOT NULL
            ) WITHOUT ROWID;
            CREATE INDEX IF NOT EXISTS eviction ON translations(touched,hits);
            CREATE TRIGGER IF NOT EXISTS account_insert AFTER INSERT ON translations BEGIN
                UPDATE metadata SET size=size+new.bytes;
            END;
            CREATE TRIGGER IF NOT EXISTS account_delete AFTER DELETE ON translations BEGIN
                UPDATE metadata SET size=size-old.bytes;
            END;
        """)
        self._version = self._data_version()
        self._epoch = self._read_epoch()

    def _data_version(self) -> int:
        """SQLite changes this connection-local counter on commits by other connections."""
        return self._db.execute("PRAGMA data_version").fetchone()[0]

    def _read_epoch(self) -> int:
        return self._db.execute("SELECT cache_epoch FROM metadata").fetchone()[0]

    def _sync(self, current: int | None = None) -> int:
        if current is None:
            current = self._read_epoch()
        if self._epoch != current:
            self._epoch = current
            self._lru.clear()
            self._hits.clear()
        return current

    @contextmanager
    def _transaction(self) -> Iterator[int]:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._sync()
                self._db.commit()
            except BaseException:
                self._db.rollback()
                self._lru.clear()
                raise

    def _remember(self, key: bytes, value: str) -> None:
        self._lru[key] = value
        self._lru.move_to_end(key)
        while len(self._lru) > self.l1_size:
            self._lru.popitem(last=False)

    def lookup(
        self, key: bytes, *, accept: Callable[[str], bool] | None = None
    ) -> tuple[int, str | None]:
        with self._lock:
            value = self._lru.get(key)
            if value is not None:
                # Only an L1 hit needs a freshness probe. A CLI replacement or
                # eviction changes data_version without advancing cache_epoch.
                version = self._data_version()
                if version != self._version:
                    self._lru.clear()
                    self._version = version
                    value = None
            if value is None:
                # Read both values from one SQLite snapshot, including on a miss.
                epoch, value = self._db.execute(
                    "SELECT cache_epoch,(SELECT value FROM translations WHERE key=?) FROM metadata",
                    (key,),
                ).fetchone()
                self._sync(epoch)
                if value is None:
                    return epoch, None
            else:
                epoch = self._epoch
            if accept is not None and not accept(value):
                return epoch, None
            self._remember(key, value)
            self._hits[key, value] += 1
            if self._hits.total() >= 64:
                try:
                    self.flush_hits()
                except sqlite3.Error:
                    # Accounting is optional. Do not turn a valid read into a paid
                    # request or retain an unbounded backlog when writes fail.
                    self._hits.clear()
            return epoch, value

    @contextmanager
    def reserve(
        self,
        key: bytes,
        wait: Callable[[threading.Event], None],
        *,
        accept: Callable[[str], bool] | None = None,
    ) -> Iterator[tuple[int, str | None]]:
        """Elect one writer per cold key. Waiters only consume committed translations."""
        owner = None
        completed_epoch = None
        while True:
            with self._lock:
                epoch, value = self.lookup(key, accept=accept)
                if value is not None or completed_epoch == epoch:
                    break
                slot = (epoch, key)
                pending = self._pending.get(slot)
                if pending is None:
                    owner = self._pending[slot] = _Writer()
                    break
            wait(pending.done)
            # Elect another writer on failure, cancellation or generation
            # change. A successful writer without a committed value means
            # storage declined the result. Do not serialize all such calls.
            if pending.completed:
                completed_epoch = epoch
        try:
            yield epoch, value
            if owner:
                owner.completed = True
        finally:
            if owner:
                with self._lock:
                    self._pending.pop((epoch, key)).done.set()

    def put(self, key: bytes, value: str, epoch: int) -> bool:
        size = len(value.encode()) + len(key)
        if (
            not value.strip()
            or size > min(self.item_limit, self.target)
            or (shutil.disk_usage(self.path.parent).free < self.min_free + size)
        ):
            return False
        with self._transaction() as current:
            if current != epoch:
                return False
            self._db.execute("DELETE FROM translations WHERE key=?", (key,))
            self._db.execute(
                "INSERT INTO translations(key,value,bytes,touched) VALUES(?,?,?,?)",
                (key, value, size, time.time_ns()),
            )
            self._remember(key, value)
            self._evict(key, size)
            return True

    def _evict(self, inserted_key: bytes, inserted_bytes: int) -> None:
        total = self._db.execute("SELECT size FROM metadata").fetchone()[0]
        if total <= self.target:
            return
        low = max(inserted_bytes, int(self.target * 0.85))
        while total > low:
            rows = self._db.execute(
                "SELECT key,bytes FROM translations WHERE key<>? ORDER BY touched,hits LIMIT 256",
                (inserted_key,),
            ).fetchall()
            if not rows:
                break
            for key, size in rows:
                self._db.execute("DELETE FROM translations WHERE key=?", (key,))
                self._lru.pop(key, None)
                total -= size
                if total <= low:
                    break

    def flush_hits(self) -> None:
        with self._lock:
            if not self._hits:
                return
            with self._transaction():
                # _sync discarded every pending hit if another process cleared the cache.
                now = time.time_ns()
                self._db.executemany(
                    "UPDATE translations SET hits=hits+?,touched=? WHERE key=? AND value=?",
                    ((count, now, key, value) for (key, value), count in self._hits.items()),
                )
                self._hits.clear()

    def invalidate(self) -> int:
        with self._lock:
            self._lru.clear()
            self._hits.clear()
            return self._sync()

    def clear(self) -> int:
        with self._transaction():
            self._db.execute("DELETE FROM translations")
            self._db.execute("UPDATE metadata SET cache_epoch=cache_epoch+1")
            return self._sync()

    def stats(self) -> dict[str, int]:
        with self._lock:
            self.flush_hits()
            epoch, size, count, hits = self._db.execute(
                "SELECT cache_epoch,size,entries,hits FROM metadata CROSS JOIN "
                "(SELECT count(*) AS entries,coalesce(sum(hits),0) AS hits FROM translations)"
            ).fetchone()
            return {
                "cache_epoch": epoch,
                "bytes": size,
                "entries": count,
                "hits": hits,
                "target_bytes": self.target,
                "file_bytes": self.path.stat().st_size,
            }

    def maintain(self, *, vacuum: bool = False) -> None:
        with self._lock:
            self.flush_hits()
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            last = self._db.execute("SELECT last_vacuum FROM metadata").fetchone()[0]
            free_pages = self._db.execute("PRAGMA freelist_count").fetchone()[0]
            if vacuum or (time.time() - last > 86400 and free_pages > 1024):
                if (
                    shutil.disk_usage(self.path.parent).free
                    > self.min_free + self.path.stat().st_size
                ):
                    self._db.execute("VACUUM")
                    self._db.execute("UPDATE metadata SET last_vacuum=?", (int(time.time()),))

    def close(self) -> None:
        with self._lock:
            try:
                self.flush_hits()
            finally:
                self._db.close()
