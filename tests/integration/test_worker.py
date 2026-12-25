import contextlib
import json
import os
import sys
import time
from pathlib import Path

import psutil
import pytest

from pdftrans.config.models import AppConfig, Defaults, ProviderProfile
from pdftrans.config.store import ProfileManager
from pdftrans.engine.models import TERMINAL
from pdftrans.runtime.job_manager import JobManager
from pdftrans.storage.workspace import WorkspaceStore
from tests.conftest import FIXTURES, PLAIN


def wait_for(predicate, timeout=75):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError(f"Timeout waiting for {predicate}")


def service(folder, url, *, qps=100):
    profile = ProviderProfile(endpoint=url, model="test", qps=qps, concurrency=3, timeout_sec=30)
    settings = AppConfig(profiles={"local": profile}, defaults=Defaults(profile="local"))
    profiles = ProfileManager(folder / "config.toml", settings)
    return JobManager(profiles, WorkspaceStore(folder / "workspace"), folder / "cache.db")


def submit(manager, path=PLAIN, **options):
    with path.open("rb") as stream:
        return manager.submit(stream, path.name, manager.profiles.config.job_options(options))


def check_clean(manager):
    for directory in ("work", "captures", "staging"):
        assert not list((manager.workspace.root / directory).iterdir())


def memory(process):
    total = 0
    for child in [process, *process.children(recursive=True)]:
        with contextlib.suppress(psutil.NoSuchProcess):
            total += child.memory_info().rss
    return total


def samples(tmp_path):
    """Three historical sources plus seven distinct synthetic articles/layouts."""
    import pymupdf

    if external := os.getenv("PDFTRANS_PAPERS"):
        papers = sorted(Path(external).glob("*.pdf"))
        assert len(papers) == 10
        yield from papers
        return
    yield from sorted(FIXTURES.glob("translate.*.pdf"))
    for index, title in enumerate(
        ["Fluid motion", "Waves", "Heat", "Magnetism", "Sound", "Light", "Gravity"]
    ):
        path = tmp_path / f"{title}.pdf"
        with pymupdf.open(FIXTURES / "academic.pdf") as doc:
            doc.select([index % 3])
            page = doc[0]
            page.insert_textbox(
                (42, 400, 425, 565),
                f"{title} is the subject of article {index + 1}. "
                f"The independent variable is sampled {17 + index * 3} times at regular intervals. "
                f"We estimate the characteristic time for {title.lower()} from the measured response.",
                fontsize=12 + 0.25 * index,
                fontname="tiro",
            )
            doc.save(path)
        yield path


@pytest.mark.soak
def test_ten_documents_one_worker(tmp_path, backend):
    scenario, url = backend
    scenario.delay = 0.025
    manager = service(tmp_path, url)
    manager.start()
    report = {"jobs": []}
    try:
        wait_for(lambda: manager.worker.ready)
        info = manager.worker.info
        process = psutil.Process(info["pid"])
        report.update(
            startup=info["startup_sec"],
            idle_rss=memory(process),
            providers=info["execution_providers"],
        )
        for file in samples(tmp_path):
            scenario.calls.clear()
            start = time.monotonic()
            job = submit(manager, file, strict=True, no_cache=True)
            peak = disk = 0
            while manager.db.get(job.id).status not in TERMINAL:
                assert time.monotonic() - start < 300
                peak = max(peak, memory(process))
                paths = manager.workspace.paths(job.id)
                try:
                    size = sum(
                        p.stat().st_size
                        for d in (paths.work, paths.captures, paths.staging)
                        for p in d.rglob("*")
                        if p.is_file()
                    )
                    disk = max(disk, size)
                except FileNotFoundError:
                    pass
                time.sleep(0.05)
            done = manager.db.get(job.id)
            assert done.status == "completed", done
            wait_for(lambda: manager.worker.idle)
            check_clean(manager)
            assert manager.worker.generation == 1 and manager.worker.info["pid"] == process.pid
            assert manager.worker.info["model_loads"] == 1
            report["model_loads"] = manager.worker.info["model_loads"]
            row = {
                "file": file.name,
                "elapsed": round(time.monotonic() - start, 3),
                "peak_rss": peak,
                "idle_rss": memory(process),
                "peak_temp": disk,
                "translated": done.summary.translated,
                "skipped": done.summary.skipped,
                "failed": done.summary.failed,
                "pages": done.manifest[0].pages,
                "warnings": [w.code for w in done.warnings],
                "mock_calls": len(scenario.calls),
            }
            report["jobs"].append(row)
            if target := os.getenv("PDFTRANS_SOAK_REPORT"):
                Path(target).write_text(json.dumps(report, indent=2) + "\n")
            print(row, flush=True)
        assert len(report["jobs"]) == 10

    finally:
        manager.close()


@pytest.mark.soak
def test_worker_replacement_and_cancel(tmp_path, backend):
    scenario, url = backend
    manager = service(tmp_path, url)
    manager.start()
    try:
        scenario.mode = "blocked"
        first = submit(manager)
        wait_for(scenario.started.is_set)
        wait_for(lambda: manager._usage.unknown_usage > 0)
        pid = manager.worker.info["pid"]
        queued = submit(manager)
        assert manager.cancel(queued.id).status == "cancelled"
        start = time.monotonic()
        assert manager.cancel(first.id).status == "cancelling"
        wait_for(lambda: manager.db.get(first.id).status == "cancelled", 12)
        killed = time.monotonic()
        assert not psutil.pid_exists(pid)
        assert manager.db.get(first.id).usage.unknown_usage > 0
        scenario.mode = "success"
        scenario.release.set()
        wait_for(lambda: manager.worker.ready and manager.worker.generation == 2)
        print("cancel", killed - start, "ready", time.monotonic() - killed, flush=True)
        next_job = submit(manager)
        wait_for(lambda: manager.db.get(next_job.id).status in TERMINAL)
        assert manager.db.get(next_job.id).status == "completed"
        wait_for(lambda: manager.worker.idle)
        check_clean(manager)
        assert manager.operation("clear")["cache_epoch"] == 1
        assert manager.operation("stats")["entries"] == 0
        assert manager.operation("test", manager.profiles.config.profiles["local"])["error"] is None
    finally:
        manager.close()


@pytest.mark.soak
@pytest.mark.parametrize("mode", ["quota", "429"])
def test_cancel_while_waiting_for_permit(tmp_path, backend, mode):
    """One admitted request, with the next attempt waiting on quota or Retry-After."""
    from pdftrans.config.store import KeyUpdate

    scenario, url = backend
    manager = service(tmp_path, url, qps=0.1 if mode == "quota" else 100)
    scenario.mode = mode
    manager.start()
    try:
        first = submit(manager)
        wait_for(lambda: manager._usage.main.calls >= 1)
        assert len(scenario.calls) == 1
        start = time.monotonic()
        manager.cancel(first.id)
        wait_for(lambda: manager.db.get(first.id).status in TERMINAL, 8)
        done = manager.db.get(first.id)
        assert done.status == "cancelled" and not done.manifest
        assert len(scenario.calls) == 1
        assert not manager.workspace.artifacts(first.id).exists()
        wait_for(lambda: manager.worker.ready and manager.worker.idle)
        check_clean(manager)
        print(mode, "cancel and ready", round(time.monotonic() - start, 3), flush=True)

        # A different account does not inherit the preceding account's Retry-After.
        scenario.mode = "success"
        other = ProviderProfile(endpoint=url, model="test", quota_group="different", qps=100)
        manager.profiles.put("other", other, KeyUpdate())
        next_job = submit(manager, profile="other")
        wait_for(lambda: manager.db.get(next_job.id).status in TERMINAL)
        assert manager.db.get(next_job.id).status == "completed"
        wait_for(lambda: manager.worker.idle)
        check_clean(manager)
    finally:
        manager.close()


def alive(process):
    try:
        return process.is_running() and process.status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


@pytest.mark.soak
def test_fail_during_pdf_writer_recovers_process_tree(tmp_path, backend):
    _, url = backend
    manager = service(tmp_path, url)
    manager.start()
    stages = set()
    try:
        wait_for(lambda: manager.worker.ready)
        first = submit(manager)
        process = psutil.Process(manager.worker.info["pid"])
        children = []
        deadline = time.monotonic() + 70
        while time.monotonic() < deadline:
            job = manager.db.get(first.id)
            stages.add(job.stage)
            if job.status in TERMINAL:
                break
            if job.stage in {"Subset font", "Save PDF"}:
                children = process.children(recursive=True)
                # Linux's fork server itself is a separate helper.
                if children and (
                    not sys.platform.startswith("linux")
                    or any(c.ppid() != process.pid for c in children)
                ):
                    break
                children = []
            time.sleep(0.01)
        assert children, stages
        print("crash during", job.stage, "with", len(children), "descendants", flush=True)
        process.kill()
        wait_for(lambda: manager.db.get(first.id).status in TERMINAL)
        result = manager.db.get(first.id)
        assert result.status == "interrupted" and not result.manifest
        assert not manager.workspace.artifacts(first.id).exists()
        wait_for(lambda: all(not alive(p) for p in [process, *children]), 10)
        wait_for(lambda: manager.worker.ready and manager.worker.generation == 2)
        check_clean(manager)
        fresh = submit(manager)
        wait_for(lambda: manager.db.get(fresh.id).status in TERMINAL)
        assert manager.db.get(fresh.id).status == "completed"
        wait_for(lambda: manager.worker.idle)
        check_clean(manager)
    finally:
        manager.close()


@pytest.mark.soak
def test_real_worker_auth_failure_does_not_cancel_or_poison_next_document(tmp_path, backend):
    scenario, url = backend
    manager = service(tmp_path, url)
    manager.start()
    try:
        scenario.mode = "401"
        first = submit(manager)
        wait_for(lambda: manager.db.get(first.id).status in TERMINAL)
        failed = manager.db.get(first.id)
        assert failed.status == "failed" and failed.error == "401"
        assert not failed.manifest and not manager.workspace.artifacts(first.id).exists()
        assert failed.usage.total_tokens == 10 and len(scenario.calls) == 1
        wait_for(lambda: manager.worker.ready and manager.worker.idle)
        check_clean(manager)
        scenario.mode = "success"
        second = submit(manager, strict=True)
        wait_for(lambda: manager.db.get(second.id).status in TERMINAL)
        done = manager.db.get(second.id)
        assert done.status == "completed" and done.summary.verified and done.manifest
        assert done.usage.total_tokens == 10 * (len(scenario.calls) - 1)
        wait_for(lambda: manager.worker.idle)
        check_clean(manager)
    finally:
        manager.close()


def _isolated_with_helper(channel):
    import subprocess

    from pdftrans.runtime.process_tree import isolate_worker

    isolate_worker()
    helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(45)"])
    channel.send((os.getpid(), helper.pid))
    channel.close()
    helper.wait(timeout=50)


def _crashing_service(channel):
    import multiprocessing

    worker = multiprocessing.get_context("spawn").Process(
        target=_isolated_with_helper, args=(channel,)
    )
    worker.start()
    channel.close()
    worker.join(timeout=55)


def test_worker_and_its_helper_exit_if_supervisor_crashes():
    import multiprocessing

    ctx = multiprocessing.get_context("spawn")
    receive, send = ctx.Pipe(duplex=False)
    server = ctx.Process(target=_crashing_service, args=(send,))
    server.start()
    send.close()
    descendants = []
    try:
        assert receive.poll(30)
        descendants = [psutil.Process(pid) for pid in receive.recv()]
        assert all(alive(p) for p in descendants)
        server.kill()
        server.join(timeout=10)
        wait_for(lambda: all(not alive(p) for p in descendants), timeout=10)
    finally:
        receive.close()
        for process in reversed(descendants):
            if alive(process):
                process.kill()
        if server.is_alive():
            server.kill()
        server.join(timeout=10)
        server.close()
