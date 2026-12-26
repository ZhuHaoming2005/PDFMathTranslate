import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from pdftrans.config.models import JobOptions
from pdftrans.engine.models import JobWarning, PageMapping, ParagraphSummary
from pdftrans.storage import state_db
from pdftrans.storage.state_db import Job, JobInfo, StateDB


@pytest.fixture
def db(tmp_path):
    db = StateDB(tmp_path / "state.db")
    try:
        yield db
    finally:
        db.close()


def _add(db, key, batch="batch"):
    job = Job(
        id=key,
        filename=f"{key}.pdf",
        created_at=1,
        batch_id=batch,
        options=JobOptions(),
        profiles={},
        page_map=[PageMapping(source_page=1, artifact_kind="mono", artifact_page=1, side="full")],
        summary=ParagraphSummary(number_issues=["0:1:10"], number_reviews=["0:1:11"]),
        warnings=[JobWarning(code="number_changed", paragraphs=["0:1:10"])],
    )
    db.insert(job, "local", None, key)
    return job


def test_compact_history_stays_current_and_isolated_from_edits(db):
    a, b, c = _add(db, "a"), _add(db, "b", "other"), _add(db, "c")
    jobs = db.jobs(compact=True)
    assert [j.id for j in jobs] == ["c", "b", "a"]
    assert all(not j.page_map and not j.warnings[0].paragraphs for j in jobs)
    jobs[0].warnings.clear()
    jobs[0].profiles["main"] = {"model": "edited"}
    fresh = db.jobs(compact=True, limit=1)[0]
    assert fresh.warnings and fresh.profiles == c.profiles
    assert [j.id for j in db.jobs(compact=True, batch_id="batch")] == ["c", "a"]
    assert db.jobs(compact=True, before_id="c", limit=1)[0].id == "b"
    db.update(a, status="completed", expired=True)
    assert db.jobs(compact=True)[-1].expired
    assert db.file_info("a").expired
    assert db.get("a").page_map and db.get("a").warnings[0].paragraphs
    assert db.since("a", 0)[-1]["summary"]["number_issues"] == ["0:1:10"]
    db.delete(b)
    with pytest.raises(KeyError):
        db.file_info("b")
    entries = db.jobs(compact=True, before_id="b", before_created_at=1)
    assert len(entries) == 1 and entries[0].id == "a"
    _add(db, "b", "replacement")
    assert db.jobs(compact=True)[1].batch_id == "replacement"


def test_delete_during_projection_cannot_repopulate_cached_snapshot(db, monkeypatch):
    job = _add(db, "before")
    started, release = threading.Event(), threading.Event()
    original = JobInfo.compact_json

    def blocked(self):
        started.set()
        assert release.wait(5)
        return original(self)

    monkeypatch.setattr(JobInfo, "compact_json", blocked)
    with ThreadPoolExecutor(1) as pool:
        query = pool.submit(db.jobs, compact=True)
        assert started.wait(5)
        try:
            db.delete(job)
        finally:
            release.set()
        assert query.result()[0].id == job.id
    assert not db.jobs(compact=True)
    _add(db, job.id, "replacement")
    assert db.jobs(compact=True)[0].batch_id == "replacement"


def test_projection_cache_has_row_and_byte_limits(db, monkeypatch):
    projected = []
    original = JobInfo.compact_json

    def project(job):
        projected.append(job.id)
        return original(job)

    monkeypatch.setattr(JobInfo, "compact_json", project)
    monkeypatch.setattr(state_db, "_COMPACT_LIMIT", 2)
    a = _add(db, "a")
    _add(db, "b")
    assert len(db.jobs(compact=True)) == 2
    db.update(a, expired=True)
    projected.clear()
    db.jobs(compact=True)
    assert projected == ["a"]

    _add(db, "c")
    assert len(db.jobs(compact=True)) == 3
    projected.clear()
    db.jobs(compact=True)
    assert len(projected) == 1

    monkeypatch.setattr(state_db, "_COMPACT_BYTES", 1)
    _add(db, "d")
    projected.clear()
    for _ in range(2):
        assert db.jobs(compact=True, limit=1)[0].filename == "d.pdf"
    assert projected == ["d", "d"]


@pytest.mark.parametrize(
    "code, prefix",
    [
        ("sparse_text", ""),
        ("untranslated_scans", ""),
        ("links_incomplete", "dual: "),
        ("artifact_unverified", "mono: "),
    ],
)
def test_page_warning_detail_is_bounded_in_history_and_details(db, code, prefix):
    pages = list(range(1, 1001))
    legacy = prefix + ",".join(str(n) for n in pages)
    job = _add(db, "pages")
    # Simulate a persisted pre-upgrade snapshot with the old verbose detail.
    data = job.model_dump()
    data["warnings"] = [{"code": code, "detail": legacy, "pages": pages}]
    db.db.execute("UPDATE jobs SET snapshot=? WHERE id=?", (json.dumps(data), job.id))
    full = db.get(job.id).warnings[0]
    summary = db.jobs(compact=True)[0].warnings[0]
    assert full.pages == pages and summary.pages == []
    assert summary.detail == full.detail == prefix + "1–1000"
    assert summary.page_count == full.page_count == 1000
    assert summary.page_ranges == full.page_ranges == [(1, 1000)]


def test_warning_preview_truncates_sparse_ranges_and_preserves_custom_details():
    sparse = JobWarning(code="sparse_text", pages=list(range(1, 1001, 2)))
    assert sparse.page_ranges == [(1, 1), (3, 3), (5, 5), (7, 7)]
    assert sparse.detail == "1,3,5,7,…"
    assert sparse.page_count == 500
    assert JobWarning(code="sparse_text", pages=[2, 3]).detail == "2,3"
    assert JobWarning(code="custom", detail="note", pages=[1, 2]).detail == "note"
