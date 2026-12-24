from __future__ import annotations

import json
import re
import tempfile
import zipfile
from collections.abc import AsyncIterator
from functools import partial
from pathlib import Path
from typing import Annotated, BinaryIO

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel
from starlette.types import Receive, Scope, Send

from pdftrans.engine.models import Status
from pdftrans.server.deps import Services, admin
from pdftrans.storage.outputs import artifact_filename
from pdftrans.storage.state_db import Job
from pdftrans.translators.types import UsageBreakdown

router = APIRouter(tags=["jobs"])


@router.post("/jobs", status_code=202)
async def submit(
    request: Request,
    services: Services,
    file: Annotated[UploadFile, File()],
    options: Annotated[str, Form()] = "{}",
    glossary: Annotated[UploadFile | None, File()] = None,
    batch_id: Annotated[str | None, Form()] = None,
    idempotency_key: Annotated[str | None, Header()] = None,
) -> Job:
    form = await request.form()
    if any(name not in {"file", "options", "glossary", "batch_id"} for name in form) or any(
        len(form.getlist(name)) > 1 for name in form
    ):
        raise HTTPException(422, "one_pdf_per_job")
    values = json.loads(options)
    if not isinstance(values, dict):
        raise HTTPException(422, "invalid_options")
    selected = services.profiles.config.job_options(values)
    return await run_in_threadpool(
        services.manager.submit,
        file.file,
        file.filename or "document.pdf",
        selected,
        glossary.file if glossary else None,
        batch_id=batch_id,
        scope=request.state.principal.role,
        key=idempotency_key,
    )


@router.get("/jobs")
def jobs(
    services: Services,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    batch_id: str | None = None,
    before_id: str | None = None,
) -> list[Job]:
    return services.manager.db.jobs(limit=limit, batch_id=batch_id, before_id=before_id)


@router.get("/jobs/{job_id}")
def job(job_id: str, services: Services) -> Job:
    return services.manager.db.get(job_id)


@router.post("/jobs/{job_id}/cancel", dependencies=[Depends(admin)])
def cancel(job_id: str, services: Services) -> Job:
    return services.manager.cancel(job_id)


@router.post("/jobs/{job_id}/retry", status_code=202, dependencies=[Depends(admin)])
def retry(
    job_id: str,
    request: Request,
    services: Services,
    confirm_change: bool = False,
    idempotency_key: Annotated[str | None, Header()] = None,
) -> Job:
    return services.manager.retry(
        job_id,
        confirm_change=confirm_change,
        scope=request.state.principal.role,
        key=idempotency_key,
    )


@router.get(
    "/jobs/{job_id}/events", response_class=EventSourceResponse, dependencies=[Depends(job)]
)
async def events(
    job_id: str, services: Services, last_event_id: Annotated[int | None, Header(ge=0)] = None
) -> AsyncIterator[ServerSentEvent]:
    async for snapshot in services.manager.events.stream(job_id, last_event_id):
        yield ServerSentEvent(id=str(snapshot["seq"]), data=snapshot)


class LeasedFile(FileResponse):
    def __init__(self, path: Path, release, *, filename: str, inline: bool):
        self.release = release
        super().__init__(
            path,
            filename=filename,
            media_type="application/pdf" if path.suffix == ".pdf" else "text/csv",
            content_disposition_type="inline" if inline else "attachment",
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.release()


def _name(job: Job, kind: str) -> str:
    stem = re.sub(r"[^\w .()-]", "_", Path(job.filename).stem).strip(". ") or "document"
    return artifact_filename(stem, kind)


@router.head("/jobs/{job_id}/artifacts/{kind}", response_class=FileResponse)
@router.get("/jobs/{job_id}/artifacts/{kind}", response_class=FileResponse)
def download(job_id: str, kind: str, services: Services, inline: bool = False):
    manager = services.manager
    name = _name(manager.db.get(job_id), kind)
    file = manager.download(job_id, kind)
    return LeasedFile(
        file,
        lambda: manager.workspace.release(job_id),
        filename=name,
        inline=inline and kind != "glossary",
    )


class BatchSummary(BaseModel):
    batch_id: str
    total: int
    statuses: dict[Status, int]
    available: int
    with_warnings: int
    usage: UsageBreakdown


@router.get("/batches/{batch_id}")
def batch(batch_id: str, services: Services) -> BatchSummary:
    manager = services.manager
    jobs = manager.db.jobs(batch_id=batch_id)
    if not jobs:
        raise KeyError(batch_id)
    statuses: dict[Status, int] = {}
    usage = UsageBreakdown()
    for entry in jobs:
        statuses[entry.status] = statuses.get(entry.status, 0) + 1
        usage.add(entry.usage)
    return BatchSummary(
        batch_id=batch_id,
        total=len(jobs),
        statuses=statuses,
        available=sum(map(manager.available, jobs)),
        with_warnings=sum(bool(entry.warnings) for entry in jobs),
        usage=usage,
    )


class _ArchiveResponse(StreamingResponse):
    def __init__(self, stream: BinaryIO):
        self.stream = stream
        super().__init__(
            iter(partial(stream.read, 1 << 20), b""),
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="pdftrans.zip"'},
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # A disconnect can precede the first iteration of the body generator.
        with self.stream:
            await super().__call__(scope, receive, send)


@router.get("/batches/{batch_id}/archive", response_class=StreamingResponse)
def archive(batch_id: str, services: Services):
    manager = services.manager
    jobs = [j for j in manager.db.jobs(batch_id=batch_id) if manager.available(j)]
    if not jobs:
        raise KeyError(batch_id)
    spool = tempfile.TemporaryFile()
    try:
        with zipfile.ZipFile(spool, "w", allowZip64=True) as bundle:
            for entry in jobs:
                for artifact in entry.manifest:
                    file = manager.download(entry.id, artifact.kind)
                    try:
                        bundle.write(file, f"{entry.id}/{_name(entry, artifact.kind)}")
                    finally:
                        manager.workspace.release(entry.id)
        spool.seek(0)
        return _ArchiveResponse(spool)
    except BaseException:
        spool.close()
        raise
