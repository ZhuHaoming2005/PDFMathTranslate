import asyncio
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO

import pytest

from pdftrans.config.models import ProviderProfile
from pdftrans.config.store import KeyUpdate
from pdftrans.engine.models import TERMINAL, Artifact, JobWarning, Result
from pdftrans.runtime.job_manager import Expired, ProfileChanged
from pdftrans.runtime.worker_pool import Message
from pdftrans.storage.state_db import SCHEMA_VERSION, Conflict
from pdftrans.storage.workspace import WorkspaceBusy, WorkspaceStore

from .test_api import PAYLOAD, services, staged


@pytest.fixture
def manager(tmp_path):
    instance = services(tmp_path).manager
    instance.start(dispatch=False)
    try:
        yield instance
    finally:
        instance.close()


def submit(manager, key=None, scope="member"):
    return manager.submit(
        BytesIO(PAYLOAD), "test.pdf", manager.profiles.config.job_options(), key=key, scope=scope
    )


def test_one_writer_and_concurrent_idempotency(manager):
    with pytest.raises(WorkspaceBusy):
        WorkspaceStore(manager.workspace.root).acquire()
    with ThreadPoolExecutor(10) as pool:
        jobs = list(pool.map(lambda _: submit(manager, "same"), range(20)))
    assert len({j.id for j in jobs}) == 1
    assert submit(manager, "same", scope="admin").id != jobs[0].id
    assert manager.db.db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    assert manager.db.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_concurrent_retries_reuse_one_copy_but_an_explicit_new_command_still_runs(manager):
    source = manager.cancel(submit(manager).id)
    with ThreadPoolExecutor(8) as pool:
        jobs = list(pool.map(lambda _: manager.retry(source.id, key="one"), range(16)))
    assert len({j.id for j in jobs}) == 1
    assert len(list((manager.workspace.root / "inputs").iterdir())) == 2
    assert manager.retry(source.id, key="two").id != jobs[0].id
    assert manager.retry(source.id).id != jobs[0].id


@pytest.mark.parametrize("filename", ["source.pdf", "terms.csv"])
def test_worker_rechecks_queued_inputs_before_translation(manager, monkeypatch, filename):
    from pdftrans.runtime.progress import ProgressBuffer
    from pdftrans.runtime.worker_pool import _run_job
    from pdftrans.translators.tracker import JobExecutionTracker

    job = manager.submit(
        BytesIO(PAYLOAD),
        "file.pdf",
        manager.profiles.config.job_options(),
        glossary=BytesIO(b"source,target\nred,blue"),
    )
    path = manager.workspace.inputs(job.id) / filename
    with path.open("r+b") as stream:
        stream.write(b"X")
    sent = []
    monkeypatch.setattr(manager.worker, "send", lambda kind, key, attempt, data: sent.append(data))
    manager.worker.ready = manager.worker.idle = True
    manager._dispatch()
    result = _run_job(sent[0], None, None, JobExecutionTracker(), ProgressBuffer())
    assert result.status == "failed" and result.error == "inputs_missing"
    assert not sent[0].paths.work.exists()


def test_short_stream_reads_preserve_the_header_and_submission_digest(manager):
    class Fragments(BytesIO):
        def read(self, size=-1):
            return super().read(min(2, size))

    options = manager.profiles.config.job_options()
    job = manager.submit(Fragments(PAYLOAD), "fragmented.pdf", options, key="same", scope="member")
    assert submit(manager, key="same").id == job.id
    assert (manager.workspace.inputs(job.id) / "source.pdf").read_bytes() == PAYLOAD
    with pytest.raises(ValueError, match="invalid_pdf"):
        manager.submit(Fragments(b"x" * 1024 + PAYLOAD), "invalid.pdf", options)
    assert len(list((manager.workspace.root / "inputs").iterdir())) == 1


def test_rename_then_db_failure_directory_rolled_back(manager, monkeypatch):
    job = manager._change(submit(manager), status="running")
    result = staged(manager, job.id)
    target = manager.workspace.artifacts(job.id)

    def fail(old, **changes):
        assert target.is_dir() and changes["status"] == "completed"
        with pytest.raises(KeyError):
            manager.download(job.id, "mono")
        raise RuntimeError("disk full")

    monkeypatch.setattr(manager.db, "update", fail)
    with pytest.raises(RuntimeError, match="disk full"):
        manager._finish(job, result)
    assert not target.exists() and not manager.db.get(job.id).manifest
    assert len(manager.db.since(job.id, 0)) == 2


def test_commit_then_lost_wakeup_is_replayable(manager, monkeypatch):
    job = manager._change(submit(manager), status="running")

    def disconnect(_):
        raise OSError("lost notification")

    monkeypatch.setattr(manager.events, "publish", disconnect)
    with pytest.raises(OSError):
        manager._finish(job, staged(manager, job.id))
    assert manager.db.get(job.id).status == "completed"
    assert manager.download(job.id, "mono").read_bytes() == PAYLOAD

    async def replay():
        return [item async for item in manager.events.stream(job.id, job.seq)]

    assert [row["seq"] for row in asyncio.run(replay())] == [3]


def test_publication_error_keeps_paid_work_and_diagnostics_without_exposing_files(
    manager, monkeypatch
):
    job = manager._change(submit(manager), status="running")
    manager._active = job.id
    result = staged(manager, job.id)
    result.summary.translated = 5
    result.usage.main.total_tokens = 272
    result.warnings = [JobWarning(code="style_lost", paragraphs=["0:1:3"])]
    sent = []

    def fail(*_):
        raise OSError("cannot publish")

    monkeypatch.setattr(manager.worker, "send", lambda *args: sent.append(args))
    monkeypatch.setattr(manager.workspace, "publish", fail)
    manager._message(Message(job.generation, "result", job.id, job.attempt, result))
    failed = manager.db.get(job.id)
    assert failed.status == "failed" and failed.error == "publication_failed"
    assert failed.summary == result.summary and failed.warnings == result.warnings
    assert failed.usage == result.usage
    assert not failed.manifest and not manager.available(failed)
    assert sent == [("release", job.id, job.attempt)]


def test_interrupted_on_real_reopen_both_directions(tmp_path):
    service = services(tmp_path).manager
    service.start(dispatch=False)
    running = service._change(submit(service), status="running")
    cancelling = service._change(submit(service), status="cancelling")
    good = submit(service)
    changed = submit(service)
    (service.workspace.inputs(changed.id) / "source.pdf").write_bytes(b"x" * len(PAYLOAD))
    invalid = submit(service)
    (service.workspace.inputs(invalid.id) / "source.pdf").unlink()
    completed = service._change(submit(service), status="running")
    service._finish(completed, staged(service, completed.id))
    (service.workspace.artifacts(completed.id) / "mono.pdf").unlink()
    result = staged(service, running.id)
    uncommitted = service.workspace.publish(running.id, 1, result.manifest)
    service.workspace.paths(cancelling.id).create()
    service.close()
    restored = services(tmp_path).manager
    restored.start(dispatch=False)
    try:
        assert not uncommitted.exists()
        for directory in ["work", "captures", "staging"]:
            assert not list((restored.workspace.root / directory).iterdir())
        for job in [running, cancelling]:
            assert restored.db.get(job.id).status == "interrupted"
        assert restored.db.get(completed.id).artifacts_missing
        assert restored.db.get(invalid.id).error == "inputs_missing"
        assert restored.db.get(changed.id).error == "inputs_missing"
        assert [j.id for j in restored.db.jobs("queued")] == [good.id]
    finally:
        restored.close()


def test_cancel_wins_and_stale_attempt_rejected(manager):
    job = manager._change(submit(manager), status="running")
    manager._active = job.id
    result = staged(manager, job.id)
    manager._message(Message(999, "result", job.id, job.attempt, result))
    manager._message(Message(job.generation, "result", job.id, 999, result))
    assert manager.db.get(job.id).status == "running"
    cancelling = manager.cancel(job.id)
    manager._finish(cancelling, result)
    assert manager.db.get(job.id).status == "cancelled"
    assert not manager.workspace.artifacts(job.id).exists()
    with pytest.raises(Conflict):
        manager.db.update(job, status="completed")
    assert sum(e["status"] in TERMINAL for e in manager.db.since(job.id, 0)) == 1


def test_fatal_wins_over_user_cancellation(manager):
    job = manager._change(submit(manager), status="running")
    manager._fatal = "401"
    manager._finish(manager.cancel(job.id), Result(status="cancelled"))
    assert manager.db.get(job.id).error == "401"
    assert manager.db.get(job.id).status == "failed"


def test_malicious_or_missing_manifest_never_exposed(manager):
    running = manager._change(submit(manager), status="running")
    result = staged(manager, running.id)
    result.manifest.append(Artifact(kind="dual", filename="../source.pdf", size=1))
    with pytest.raises(ValueError, match="invalid_manifest"):
        manager._finish(running, result)
    with pytest.raises(KeyError):
        manager.download(running.id, "mono")


def test_endpoint_change_requires_review_and_does_not_read_old_secret(manager):
    original = manager.cancel(submit(manager).id)
    new = ProviderProfile(endpoint="https://other.example", model="changed")
    manager.profiles.put("a", new, KeyUpdate(action="replace", api_key_env="NEW_ENV"))
    with pytest.raises(ProfileChanged) as raised:
        manager.retry(original.id)
    assert raised.value.current["main"]["endpoint"] == new.endpoint
    retry = manager.retry(
        original.id, confirm_change=True, expected_profile_revision=raised.value.revision
    )
    assert retry.profiles["main"]["model"] == "changed"
    assert retry.warnings[0].code == "profile_changed"
    assert "NEW_ENV" not in retry.model_dump_json()


@pytest.mark.parametrize(
    "setting",
    [
        {"temperature": 0.6},
        {"max_tokens": 128},
        {"context_tokens": 256},
        {"compact_json": True},
        {"json_mode": True},
        {"thinking_mode": "enabled", "reasoning_effort": "high"},
        {"api_version": "new"},
        {"region": "other"},
    ],
)
def test_model_options_cannot_change_silently_in_queue_or_retry(manager, setting, monkeypatch):
    original = submit(manager)
    manager.profiles.put("a", ProviderProfile(preset="deepseek", options=setting), KeyUpdate())
    monkeypatch.setattr(manager.worker, "idle", True)
    monkeypatch.setattr(
        manager.worker, "send", lambda *args: pytest.fail("changed request dispatched")
    )
    manager._dispatch()
    assert manager.db.get(original.id).error == "profile_changed"
    with pytest.raises(ProfileChanged) as raised:
        manager.retry(original.id)
    retry = manager.retry(
        original.id, confirm_change=True, expected_profile_revision=raised.value.revision
    )
    assert retry.profiles != original.profiles
    assert "FIXTURE_KEY" not in retry.model_dump_json()


def test_legacy_queued_job_requires_confirmed_retry(manager, monkeypatch):
    job = submit(manager)
    legacy = manager.db.update(
        job, profiles={"main": ProviderProfile(preset="deepseek").identity()}
    )
    monkeypatch.setattr(manager.worker, "idle", True)
    monkeypatch.setattr(manager.worker, "send", lambda *args: pytest.fail("unbound job dispatched"))
    manager._dispatch()
    assert manager.db.get(legacy.id).error == "profile_changed"
    with pytest.raises(ProfileChanged) as raised:
        manager.retry(legacy.id)
    assert (
        manager.retry(
            legacy.id, confirm_change=True, expected_profile_revision=raised.value.revision
        ).profiles
        == job.profiles
    )


def test_term_snapshot_ignores_transport_but_requires_review_for_generation(manager):
    manager.profiles.put("b", ProviderProfile(preset="ollama"), KeyUpdate())
    options = manager.profiles.config.job_options({"extract_terms": True, "term_profile": "b"})
    original = manager.cancel(manager.submit(BytesIO(PAYLOAD), "paper.pdf", options).id)
    changed = ProviderProfile(preset="ollama", qps=1, concurrency=1, options={"http2": False})
    manager.profiles.put("b", changed, KeyUpdate(action="replace", api_key_env="ROTATED"))
    assert manager.retry(original.id).profiles == original.profiles
    manager.profiles.put(
        "b", ProviderProfile(preset="ollama", options={"temperature": 0.1}), KeyUpdate()
    )
    with pytest.raises(ProfileChanged) as error:
        manager.retry(original.id)
    assert error.value.previous["term"] != error.value.current["term"]
    assert error.value.previous["main"] == error.value.current["main"]
    manager.profiles.put(
        "b", ProviderProfile(preset="ollama", options={"temperature": 0.4}), KeyUpdate()
    )
    with pytest.raises(ProfileChanged):
        manager.retry(
            original.id, confirm_change=True, expected_profile_revision=error.value.revision
        )


def test_retry_rechecks_profiles_after_copying_input(manager, monkeypatch):
    from pdftrans.runtime import job_manager

    original = manager.cancel(submit(manager).id)
    save = job_manager.save_inputs

    def copy_then_change(*args, **kwargs):
        result = save(*args, **kwargs)
        manager.profiles.put("a", ProviderProfile(preset="ollama"), KeyUpdate())
        return result

    monkeypatch.setattr(job_manager, "save_inputs", copy_then_change)
    with pytest.raises(ProfileChanged):
        manager.retry(original.id)
    assert len(manager.db.jobs()) == 1


def test_retry_rejects_same_size_content_change_and_keeps_reader_lease(manager):
    original = manager.cancel(submit(manager).id)
    path = manager.workspace.inputs(original.id) / "source.pdf"
    path.write_bytes(PAYLOAD[:-1] + bytes([PAYLOAD[-1] ^ 1]))
    manager.workspace.lease(original.id)
    manager.workspace.release(original.id)
    with pytest.raises(Expired):
        manager.retry(original.id)
    assert manager.workspace.busy(original.id)
    assert len(manager.db.jobs()) == 1
    assert list(path.parent.parent.iterdir()) == [path.parent]


def test_gc_retries_file_removal_and_replay_includes_expiry(manager, monkeypatch):
    original = submit(manager)
    current = manager._change(original, status="running")
    manager._finish(current, staged(manager, original.id))
    manager._change(manager.db.get(original.id), expires_at=1.0)
    delete = manager.workspace.delete
    calls = []

    def busy_once(job_id):
        calls.append(job_id)
        if len(calls) == 1:
            raise PermissionError("temporarily busy")
        delete(job_id)

    monkeypatch.setattr(manager.workspace, "delete", busy_once)
    assert manager.db.due(2) == [original.id]
    manager.collect()
    assert manager.db.due(2) == []
    assert manager.workspace.artifacts(original.id).exists()
    with pytest.raises(Expired):
        manager.download(original.id, "mono")
    manager.collect()
    assert calls == [original.id, original.id]
    assert not manager.workspace.artifacts(original.id).exists()

    async def replay():
        return [event async for event in manager.events.stream(original.id, current.seq)]

    events = asyncio.run(replay())
    assert [event["seq"] for event in events] == [3, 4, 5]
    assert events[-1]["expired"] and not events[-1]["manifest"]


def test_sse_disconnect_does_not_cancel_or_lose_events(manager):
    job = submit(manager)

    async def scenario():
        stream = manager.events.stream(job.id)
        initial = await anext(stream)
        assert initial["status"] == "queued"
        current = manager._change(job, status="running")
        assert (await anext(stream))["seq"] == current.seq
        await stream.aclose()
        assert manager.db.get(job.id).status == "running"
        assert not manager.events._listeners
        manager._finish(current, staged(manager, current.id))
        data = [e async for e in manager.events.stream(job.id, initial["seq"])]
        assert [e["status"] for e in data] == ["running", "completed"]

    asyncio.run(scenario())


def test_state_schema_migration_preserves_batch_and_event_history(tmp_path):
    import sqlite3

    from pdftrans.config.models import JobOptions
    from pdftrans.storage.state_db import Job, StateDB

    file = tmp_path / "state.db"
    db = StateDB(file)
    for n in range(4):
        db.insert(
            Job(
                id=str(n),
                filename="a.pdf",
                profiles={},
                options=JobOptions(),
                batch_id=f"b{n % 2}",
                status="cancelled",
                expires_at=n + 1,
                expired=n == 0,
            ),
            "local",
            None,
            "",
        )
    db.close()
    with sqlite3.connect(file) as old:
        old.executescript("""
            DROP INDEX batches;
            CREATE TABLE previous AS SELECT id,status,seq,created,scope,idem,digest,snapshot FROM jobs;
            DROP TABLE jobs;
            ALTER TABLE previous RENAME TO jobs;
            PRAGMA user_version=1;
        """)
    old.close()
    db = StateDB(file)
    try:
        assert {job.id for job in db.jobs(batch_id="b1")} == {"1", "3"}
        assert db.since("0", 0)[0]["batch_id"] == "b0"
        assert db.db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert set(db.due(3)) == {"1", "2"}
        assert {job.id for job in db.retained_jobs()} == {"1", "2", "3"}
    finally:
        db.close()


def test_recovery_ignores_expired_history_but_keeps_unexpired_inputs(manager, monkeypatch):
    from pdftrans.storage.state_db import Job

    old = manager.cancel(submit(manager, key="old").id)
    manager._change(old, expires_at=1)
    manager.collect()
    queued = submit(manager)
    current = manager.cancel(submit(manager).id)
    permanent = manager._change(manager.cancel(submit(manager).id), expires_at=None)
    expected = {queued.id, current.id, permanent.id}
    assert {job.id for job in manager.db.retained_jobs()} == expected
    # Simulate files left behind by a crash between expiry and removal.
    orphan = manager.workspace.inputs(old.id)
    orphan.mkdir()
    validated = []
    validate = Job.model_validate_json

    def record(data):
        job = validate(data)
        validated.append(job.id)
        return job

    with monkeypatch.context() as patch:
        patch.setattr(Job, "model_validate_json", staticmethod(record))
        manager._recover()
    assert set(validated) == expected
    assert not orphan.exists()
    assert all(manager.workspace.inputs(job_id).is_dir() for job_id in expected)
    assert manager.db.get(old.id).expired
    assert submit(manager, key="old").id == old.id


def test_recovery_pages_remain_stable_during_transitions(manager):
    from pdftrans.storage.state_db import Job

    for i in range(140):
        job = Job(
            id=f"{i:032x}",
            filename="paper.pdf",
            options=manager.profiles.config.job_options(),
            profiles={},
            status="running",
        )
        manager.db.insert(job, "local", None, "")
    manager._recover()
    assert len(manager.db.jobs("interrupted")) == 140
    assert all(job.seq == 2 for job in manager.db.retained_jobs())


def test_idle_vacuum_waits_for_late_ack_even_if_caller_times_out(manager, monkeypatch):
    sent = []

    def send(kind, request_id, **kwargs):
        sent.append((kind, request_id))

    manager.worker.ready = manager.worker.idle = True
    monkeypatch.setattr(manager.worker, "send", send)
    with pytest.raises(TimeoutError):
        manager.operation("vacuum", timeout=0)
    assert not manager.worker.idle and not manager._calls
    with pytest.raises(Conflict, match="worker_busy"):
        manager.operation("vacuum", timeout=0)
    job = submit(manager)
    manager._dispatch()
    assert manager.db.get(job.id).status == "queued"
    request = sent[0][1]
    manager._message(Message(999, "reply", request))
    assert not manager.worker.idle
    manager._message(Message(manager.worker.generation, "reply", request))
    assert manager.worker.idle and manager._vacuum_id is None


def test_no_restart_or_repeated_teardown_during_model_backoff(manager, monkeypatch):
    worker = manager.worker
    queued = submit(manager)
    manager._message(Message(worker.generation, "startup_failed", data="ValueError"))
    assert manager.db.get(queued.id).error == "model_unavailable"
    worker.started = 1.0
    calls = []
    monkeypatch.setattr(worker, "start", lambda: calls.append("start"))
    monkeypatch.setattr(manager, "_lost", lambda reason: calls.append(reason))
    for _ in range(5):
        manager._tick()
    assert calls == ["worker_lost"]
    assert not worker.started
    manager._restart_after = 0
    manager._tick()
    assert calls.count("start") == 1


def test_failing_wakeup_cannot_strand_a_running_job_or_block_other_listeners(manager):
    job = submit(manager)
    notified = []

    class BrokenLoop:
        def call_soon_threadsafe(self, callback):
            raise OSError("notification could not be delivered")

    class LiveLoop:
        def call_soon_threadsafe(self, callback):
            notified.append(callback)

    listener = asyncio.Event()
    manager.events._listeners[job.id].update(
        [(BrokenLoop(), asyncio.Event()), (LiveLoop(), listener)]
    )
    updated = manager._change(job, status="running")
    assert updated.status == manager.db.get(job.id).status == "running"
    assert notified == [listener.set]


def test_lost_worker_does_not_leave_queue_stalled_on_temporary_file_error(manager, monkeypatch):
    import pdftrans.runtime.job_manager as coordinator

    job = manager._change(submit(manager), status="running")
    manager._active = job.id
    paths = manager.workspace.paths(job.id)
    paths.create()

    def busy(_):
        raise PermissionError("PDF file still in use")

    with monkeypatch.context() as m:
        m.setattr(coordinator, "remove_attempt", busy)
        manager._lost("worker_lost")
        assert manager.db.get(job.id).status == "interrupted"
        assert manager._active is None and manager._pending_attempts
    manager.collect()
    assert not manager._pending_attempts and not paths.staging.exists()


@pytest.mark.parametrize("timeout", [True, False])
def test_release_recovery_keeps_published_artifacts(manager, monkeypatch, timeout):
    job = manager._change(submit(manager), status="running")
    manager._active = job.id
    worker = manager.worker
    monkeypatch.setattr(worker, "send", lambda *_: None)
    worker.ready = True
    worker.started = 1.0
    manager._message(
        Message(job.generation, "result", job.id, job.attempt, staged(manager, job.id))
    )
    assert manager._release_until and not worker.idle
    if timeout:
        monkeypatch.setattr(type(worker), "alive", property(lambda _: True))
        manager._release_until = 0
        manager._tick()
        assert not worker.started
    else:
        manager._message(Message(job.generation, "idle", job.id, job.attempt, (1, True)))
        assert worker.idle and (job.id, job.attempt) in manager._pending_attempts
        manager.collect()
        assert not manager._pending_attempts
    assert manager._active is None and manager._release_until is None
    assert manager.db.get(job.id).status == "completed"
    assert manager.download(job.id, "mono").read_bytes() == PAYLOAD


def test_manual_delete_ends_open_replay_and_preserves_retry(manager):
    job = submit(manager)

    async def scenario():
        stream = manager.events.stream(job.id)
        assert (await anext(stream))["status"] == "queued"
        manager.cancel(job.id)
        retry = manager.retry(job.id)
        assert manager.delete(job.id)
        assert await asyncio.wait_for(anext(stream, None), 2) is None
        assert not manager.events._listeners
        assert manager.db.get(retry.id).retry_of == job.id
        assert (manager.workspace.inputs(retry.id) / "source.pdf").read_bytes() == PAYLOAD

    asyncio.run(scenario())


def test_delete_cannot_race_with_range_renewal(manager):
    job = manager._change(submit(manager), status="running")
    manager._finish(job, staged(manager, job.id))
    manager.download(job.id, "mono")
    manager.workspace.release(job.id)
    with pytest.raises(Conflict, match="job_busy"):
        manager.delete(job.id)
    assert manager.db.get(job.id).status == "completed"
    manager.workspace._expiry.clear()
    assert manager.delete(job.id)
