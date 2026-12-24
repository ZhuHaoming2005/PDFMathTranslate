"""Local, in-process translation. No server workspace, job DB, or service quota."""

from __future__ import annotations

import asyncio
import tempfile
import threading
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

from pdftrans.config.models import AppConfig, JobOptions
from pdftrans.config.paths import cache_path
from pdftrans.config.store import load_config
from pdftrans.engine.babeldoc import assets, runner
from pdftrans.engine.models import AttemptPaths, Execution, JobEvent, Result
from pdftrans.runtime.progress import ProgressBuffer
from pdftrans.storage.outputs import publish_outputs
from pdftrans.translators.pipeline import Resources
from pdftrans.translators.tracker import JobExecutionTracker
from pdftrans.translators.types import Cancelled


class DirectRunner:
    """Reuse one model and connection pool for sequential translations."""

    def __init__(
        self,
        config: AppConfig | None = None,
        *,
        cache_file: Path | None = None,
        release_memory: bool = False,
    ):
        self.config = config or load_config()
        self.resources = Resources(cache_file or cache_path(), self.config.app.cache_target_bytes)
        self._release_memory = release_memory
        self._model: Any = None
        self._lock = threading.Lock()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        with self._lock:
            self.resources.close()
            self._model = None

    def run(
        self,
        source: str | Path,
        *,
        output_dir: str | Path = ".",
        options: JobOptions | dict | None = None,
        glossary: str | Path | None = None,
        on_event: Callable[[JobEvent], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> Result:
        source, output = Path(source).resolve(), Path(output_dir).resolve()
        selected = self.config.job_options(options)
        main, term = self.config.resolve(selected)
        tracker = JobExecutionTracker(cancel_event)
        emit = on_event or (lambda _: None)
        with self._lock:
            output.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".pdftrans-", dir=output) as tmp:
                root = Path(tmp)
                paths = AttemptPaths(root / "work", root / "captures", root / "staging")
                job = Execution(
                    source,
                    Path(glossary).resolve() if glossary else None,
                    paths,
                    selected,
                    main,
                    term,
                )
                if self._model is None and not tracker.cancel_event.is_set():
                    emit(JobEvent(type="progress", stage="Loading layout model"))
                    self._model = assets.load_model()
                result = runner.execute(job, self._model, self.resources, tracker, emit)
                try:
                    if result.status == "completed":
                        result.manifest = publish_outputs(
                            [(item, paths.staging / item.filename) for item in result.manifest],
                            output,
                            source.stem,
                            check=tracker.check,
                        )
                    return result
                except Cancelled:
                    return Result(status="cancelled", usage=result.usage)
                finally:
                    self.resources.idle()
                    # PyMuPDF's image cache is process-wide. Opt in only when
                    # the calling program owns that cache (e.g. multi-file CLI).
                    if self._release_memory and self._model is not None:
                        assets.release_document_memory()


def translate(
    source: str | Path,
    *,
    output_dir: str | Path = ".",
    options: JobOptions | dict | None = None,
    glossary: str | Path | None = None,
    config: AppConfig | None = None,
    on_event: Callable[[JobEvent], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> Result:
    """Translate synchronously. Artifact filenames are relative to output_dir."""
    with DirectRunner(config) as direct:
        return direct.run(
            source,
            output_dir=output_dir,
            options=options,
            glossary=glossary,
            on_event=on_event,
            cancel_event=cancel_event,
        )


async def translate_stream(
    source: str | Path,
    *,
    output_dir: str | Path = ".",
    options: JobOptions | dict | None = None,
    glossary: str | Path | None = None,
    config: AppConfig | None = None,
) -> AsyncIterator[JobEvent]:
    """Closing this generator requests cooperative cancellation and joins the local job."""
    loop = asyncio.get_running_loop()
    stopped = threading.Event()
    ready = asyncio.Event()
    events = ProgressBuffer(lambda: loop.call_soon_threadsafe(ready.set))

    task = asyncio.create_task(
        asyncio.to_thread(
            translate,
            source,
            output_dir=output_dir,
            options=options,
            glossary=glossary,
            config=config,
            on_event=events.put,
            cancel_event=stopped,
        )
    )
    task.add_done_callback(lambda _: ready.set())
    try:
        while True:
            await ready.wait()
            ready.clear()
            finished = task.done()
            for event in events.drain():
                yield event
            if finished:
                break
        result = await asyncio.shield(task)
        yield JobEvent(
            type="result", result=result, progress=100 if result.status == "completed" else 0
        )
    finally:
        stopped.set()
        if not task.done():
            await asyncio.shield(task)
