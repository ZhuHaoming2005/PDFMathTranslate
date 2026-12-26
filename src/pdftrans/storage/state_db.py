"""JobManager is the sole writer. A committed event is a replayable snapshot."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from itertools import batched
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from pdftrans.config.models import JobOptions
from pdftrans.engine.models import Artifact, JobWarning, PageMapping, ParagraphSummary, Status
from pdftrans.translators.types import UsageBreakdown


class InputFile(BaseModel):
    filename: Literal["source.pdf", "terms.csv"]
    size: int = Field(gt=0)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class JobInfo(BaseModel):
    """The persisted fields needed for file leases and list projections."""

    id: str
    filename: str
    options: JobOptions
    profiles: dict[str, dict[str, str | None]]
    status: Status = "queued"
    attempt: int = 1
    generation: int = 0
    seq: int = 1
    created_at: float = Field(default_factory=time.time)
    updated_at: float = Field(default_factory=time.time)
    expires_at: float | None = None
    expired: bool = False
    batch_id: str | None = None
    retry_of: str | None = None
    has_glossary: bool = False
    input_manifest: list[InputFile] = Field(default_factory=list[InputFile])
    error: str | None = None
    progress: float = 0.0
    stage: str = ""
    manifest: list[Artifact] = Field(default_factory=list[Artifact])
    warnings: list[JobWarning] = Field(default_factory=list[JobWarning])
    usage: UsageBreakdown = Field(default_factory=UsageBreakdown)
    summary: ParagraphSummary = Field(default_factory=ParagraphSummary)
    artifacts_missing: bool = False

    @property
    def collect_at(self) -> float | None:
        return None if self.expired else self.expires_at

    def compact_json(self) -> bytes:
        """Revalidation supplies empty defaults for the detail-only arrays."""
        return self.model_dump_json(
            exclude={
                "page_map": True,
                "warnings": {"__all__": {"paragraphs", "pages"}},
                "summary": {
                    "failed_ids",
                    "unchanged_ids",
                    "style_issues",
                    "formula_issues",
                    "number_issues",
                    "number_reviews",
                },
            }
        ).encode()


class Job(JobInfo):
    page_map: list[PageMapping] = Field(default_factory=list[PageMapping])


class Conflict(Exception):
    pass


SCHEMA_VERSION = 4
_COMPACT_LIMIT = 512
_COMPACT_BYTES = 4 * 1024 * 1024
type _Key = tuple[str, int]


class StateDB:
    def __init__(self, path: Path):
        # A restored or reopened workspace must invalidate prior client validators.
        self.instance_id = uuid.uuid4().hex
        self._lock = threading.RLock()
        self._compact: OrderedDict[_Key, bytes] = OrderedDict()
        self._compact_bytes = 0
        self._revision = 0
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            self.db.close()
            raise ValueError("Unsupported state.db schema")
        if version == 0:
            self.db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE jobs(
                    id TEXT PRIMARY KEY, status TEXT NOT NULL, seq INTEGER NOT NULL,
                    created REAL NOT NULL, scope TEXT NOT NULL, idem TEXT, digest TEXT NOT NULL,
                    snapshot TEXT NOT NULL, UNIQUE(scope,idem));
                CREATE INDEX queue ON jobs(status,created);
                CREATE TABLE events(
                    job_id TEXT REFERENCES jobs(id) ON DELETE CASCADE, seq INTEGER NOT NULL,
                    snapshot TEXT NOT NULL, PRIMARY KEY(job_id,seq));
                PRAGMA user_version=1;
                COMMIT;
            """)
        if version < 2:
            # Keep batch lookup independent of SQLite's optional JSON extension.
            with self._write() as db:
                db.execute("ALTER TABLE jobs ADD COLUMN batch_id TEXT")
                rows = db.execute("SELECT id,snapshot FROM jobs")
                db.executemany(
                    "UPDATE jobs SET batch_id=? WHERE id=?",
                    ((json.loads(row["snapshot"]).get("batch_id"), row["id"]) for row in rows),
                )
                db.execute(
                    "CREATE INDEX batches ON jobs(batch_id,created) WHERE batch_id IS NOT NULL"
                )
                db.execute("PRAGMA user_version=2")
        if version < 3:
            # Finished jobs stay in history indefinitely. Never parse the entire
            # history (including large page maps) on the supervision thread for GC.
            with self._write() as db:
                db.execute("ALTER TABLE jobs ADD COLUMN collect_at REAL")
                rows = db.execute("SELECT id,snapshot FROM jobs")
                for row in rows:
                    snapshot = json.loads(row["snapshot"])
                    if not snapshot.get("expired") and snapshot.get("expires_at") is not None:
                        db.execute(
                            "UPDATE jobs SET collect_at=? WHERE id=?",
                            (snapshot["expires_at"], row["id"]),
                        )
                db.execute("CREATE INDEX expiring ON jobs(collect_at) WHERE collect_at IS NOT NULL")
                db.execute("CREATE INDEX history ON jobs(created,id)")
                db.execute("PRAGMA user_version=3")
        if version < 4:
            # A null collection time can mean a queued job, an expired job or a
            # legacy job without a TTL. Only an explicit expiry releases its files.
            with self._write() as db:
                db.execute("ALTER TABLE jobs ADD COLUMN expired INTEGER NOT NULL DEFAULT 0")
                rows = db.execute("SELECT id,snapshot FROM jobs WHERE collect_at IS NULL")
                db.executemany(
                    "UPDATE jobs SET expired=1 WHERE id=?",
                    ((row["id"],) for row in rows if json.loads(row["snapshot"]).get("expired")),
                )
                db.execute("CREATE INDEX retained ON jobs(id) WHERE expired=0")
                db.execute("PRAGMA user_version=4")

    @contextmanager
    def _write(self) -> Generator[sqlite3.Connection]:
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield self.db
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise

    def close(self):
        with self._lock:
            self._revision += 1
            self._compact.clear()
            self._compact_bytes = 0
            self.db.close()

    def by_key(self, scope: str, key: str | None, digest: str) -> Job | None:
        if not key:
            return None
        with self._lock:
            row = self.db.execute(
                "SELECT digest,snapshot FROM jobs WHERE scope=? AND idem=?", (scope, key)
            ).fetchone()
        if not row:
            return None
        if row["digest"] != digest:
            raise Conflict("idempotency_conflict")
        return Job.model_validate_json(row["snapshot"])

    def insert(self, job: Job, scope: str, key: str | None, digest: str):
        snapshot = job.model_dump_json()
        with self._write() as db:
            db.execute(
                "INSERT INTO jobs(id,status,seq,created,scope,idem,digest,snapshot,"
                "batch_id,collect_at,expired) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    job.id,
                    job.status,
                    job.seq,
                    job.created_at,
                    scope,
                    key,
                    digest,
                    snapshot,
                    job.batch_id,
                    job.collect_at,
                    job.expired,
                ),
            )
            db.execute("INSERT INTO events VALUES(?,?,?)", (job.id, job.seq, snapshot))

    def update(self, old: Job, **changes: object) -> Job:
        job = old.model_copy(update={**changes, "seq": old.seq + 1, "updated_at": time.time()})
        snapshot = job.model_dump_json()
        with self._write() as db:
            changed = db.execute(
                "UPDATE jobs SET status=?,seq=?,snapshot=?,collect_at=?,expired=? "
                "WHERE id=? AND status=? AND seq=?",
                (
                    job.status,
                    job.seq,
                    snapshot,
                    job.collect_at,
                    job.expired,
                    old.id,
                    old.status,
                    old.seq,
                ),
            )
            if changed.rowcount != 1:
                raise Conflict("stale_job")
            db.execute("INSERT INTO events VALUES(?,?,?)", (old.id, job.seq, snapshot))
            self._forget(old)
        return job

    def delete(self, job: Job) -> None:
        """Remove the snapshot, idempotency binding and cascading event journal."""
        with self._write() as db:
            deleted = db.execute("DELETE FROM jobs WHERE id=? AND seq=?", (job.id, job.seq))
            if deleted.rowcount != 1:
                raise Conflict("stale_job")
            self._forget(job)

    def _snapshot(self, job_id: str) -> str:
        with self._lock:
            row = self.db.execute("SELECT snapshot FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not row:
            raise KeyError(job_id)
        return row[0]

    def get(self, job_id: str) -> Job:
        return Job.model_validate_json(self._snapshot(job_id))

    def job_version(self, job_id: str) -> _Key:
        with self._lock:
            row = self.db.execute("SELECT seq FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not row:
            raise KeyError(job_id)
        return job_id, row[0]

    def file_info(self, job_id: str) -> JobInfo:
        # Always authorize downloads against the live row. Pydantic skips
        # building the potentially large mapping graph for every HTTP Range.
        return JobInfo.model_validate_json(self._snapshot(job_id))

    def due(self, now: float) -> list[str]:
        with self._lock:
            return [
                row[0] for row in self.db.execute("SELECT id FROM jobs WHERE collect_at<=?", (now,))
            ]

    def retained_jobs(self) -> Iterator[Job]:
        """Page by immutable ID during recovery. Never hold a cursor across a write."""
        after = ""
        while True:
            with self._lock:
                rows = self.db.execute(
                    "SELECT id,snapshot FROM jobs WHERE expired=0 AND id>? ORDER BY id LIMIT 64",
                    (after,),
                ).fetchall()
            if not rows:
                return
            after = rows[-1]["id"]
            for row in rows:
                yield Job.model_validate_json(row["snapshot"])

    def _forget(self, job: Job) -> None:
        self._revision += 1
        self._compact_bytes -= len(self._compact.pop((job.id, job.seq), b""))

    def _remember(self, key: _Key, data: bytes) -> None:
        if key in self._compact or len(data) > _COMPACT_BYTES:
            return
        self._compact[key] = data
        self._compact_bytes += len(data)
        while len(self._compact) > _COMPACT_LIMIT or self._compact_bytes > _COMPACT_BYTES:
            self._compact_bytes -= len(self._compact.popitem(last=False)[1])

    def _compact_jobs(self, query: str, args: list[str | int | float]) -> list[Job]:
        # Never cache mutable Job instances. Read the ordered keys and any
        # missing snapshots under the same lock used by the sole writer.
        with self._lock:
            revision = self._revision
            keys: list[_Key] = [
                (r[0], r[1]) for r in self.db.execute("SELECT id,seq" + query, args)
            ]
            data: dict[_Key, bytes] = {}
            missing: dict[_Key, str] = {}
            pending: list[str] = []
            for key in keys:
                if key in self._compact:
                    self._compact.move_to_end(key)
                    data[key] = self._compact[key]
                else:
                    pending.append(key[0])
            for ids in batched(pending, 500):
                sql = "SELECT id,seq,snapshot FROM jobs WHERE id IN ("
                sql += ",".join("?" for _ in ids) + ")"
                for row in self.db.execute(sql, ids):
                    missing[row[0], row[1]] = row[2]
        # Large page maps are validated outside the publication lock. A
        # concurrent update or deletion must not repopulate an evicted entry.
        if missing:
            for key, snapshot in missing.items():
                data[key] = JobInfo.model_validate_json(snapshot).compact_json()
            with self._lock:
                if revision == self._revision:
                    for key in missing:
                        self._remember(key, data[key])
        return [Job.model_validate_json(data[key]) for key in keys]

    @staticmethod
    def _job_query(
        status: str | None,
        limit: int | None,
        batch_id: str | None,
        before_id: str | None,
        before_created_at: float | None,
    ) -> tuple[str, list[str | int | float]]:
        sql = " FROM jobs"
        args: list[str | int | float] = []
        filters: list[str] = []
        if status:
            filters.append("status=?")
            args.append(status)
        if batch_id is not None:
            filters.append("batch_id=?")
            args.append(batch_id)
        if before_id is not None and before_created_at is not None:
            # The boundary row can disappear between requests.
            filters.append("(created,id) < (?,?)")
            args.extend((before_created_at, before_id))
        elif before_id is not None:
            filters.append("(created,id) < (SELECT created,id FROM jobs WHERE id=?)")
            args.append(before_id)
        if filters:
            sql += " WHERE " + " AND ".join(filters)
        sql += " ORDER BY created,id" if status else " ORDER BY created DESC,id DESC"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(limit)
        return sql, args

    def job_versions(
        self,
        limit: int,
        batch_id: str | None,
        before_id: str | None,
        before_created_at: float | None,
    ) -> list[_Key]:
        sql, args = self._job_query(None, limit, batch_id, before_id, before_created_at)
        with self._lock:
            return [(row[0], row[1]) for row in self.db.execute("SELECT id,seq" + sql, args)]

    def jobs(
        self,
        status: str | None = None,
        *,
        limit: int | None = None,
        batch_id: str | None = None,
        before_id: str | None = None,
        before_created_at: float | None = None,
        compact: bool = False,
    ) -> list[Job]:
        sql, args = self._job_query(status, limit, batch_id, before_id, before_created_at)
        if compact:
            return self._compact_jobs(sql, args)
        with self._lock:
            rows = self.db.execute("SELECT snapshot" + sql, args).fetchall()
        return [Job.model_validate_json(row[0]) for row in rows]

    def since(self, job_id: str, seq: int, limit: int = 64) -> list[dict[str, Any]]:
        with self._lock:
            # One indexed read distinguishes an idle stream (NULL) from a deleted job.
            rows = self.db.execute(
                "SELECT e.snapshot FROM jobs j LEFT JOIN events e "
                "ON j.id=e.job_id AND e.seq>? WHERE j.id=? ORDER BY e.seq LIMIT ?",
                (seq, job_id, limit),
            ).fetchall()
            if not rows:
                raise KeyError(job_id)
            if rows[0][0] is None:
                return []
        return [json.loads(row[0]) for row in rows]
