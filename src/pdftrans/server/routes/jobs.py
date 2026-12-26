from __future__ import annotations

import hashlib
import json
import re
import zipfile
from collections.abc import AsyncIterator, Generator, Iterator
from contextlib import ExitStack, closing
from pathlib import Path
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel
from starlette.types import Receive, Scope, Send

from pdftrans.engine.models import Status
from pdftrans.runtime.job_manager import Expired
from pdftrans.server.deps import Services, admin
from pdftrans.storage.outputs import artifact_filename
from pdftrans.storage.state_db import Job, JobInfo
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
    values: dict[str, object] | None = json.loads(options)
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


def _validators(
    request: Request, services: Services, versions: list[tuple[str, int]]
) -> dict[str, str]:
    identity = (
        services.manager.db.instance_id,
        request.state.principal.role,
        request.url.path,
        request.url.query,
        versions,
    )
    digest = hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()
    return {"ETag": f'W/"{digest}"', "Vary": "Authorization, Cookie"}


def _unchanged(request: Request, headers: dict[str, str]) -> bool:
    tag = headers["ETag"].removeprefix("W/")
    return any(
        item.strip().removeprefix("W/") in {"*", tag}
        for item in request.headers["if-none-match"].split(",")
    )


@router.get("/jobs", response_model=list[Job], responses={304: {"description": "Unchanged"}})
def jobs(
    request: Request,
    response: Response,
    services: Services,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    batch_id: str | None = None,
    before_id: str | None = None,
    before_created_at: Annotated[float | None, Query(allow_inf_nan=False)] = None,
    compact: bool = False,
) -> list[Job] | Response:
    if before_created_at is not None and before_id is None:
        raise HTTPException(422, "missing_before_id")
    db = services.manager.db
    if "if-none-match" in request.headers:
        versions = db.job_versions(limit, batch_id, before_id, before_created_at)
        headers = _validators(request, services, versions)
        if _unchanged(request, headers):
            return Response(status_code=304, headers=headers)
    entries = db.jobs(
        limit=limit,
        batch_id=batch_id,
        before_id=before_id,
        before_created_at=before_created_at,
        compact=compact,
    )
    # A writer may have advanced since the conditional read. Tag exactly what we serve.
    response.headers.update(_validators(request, services, [(row.id, row.seq) for row in entries]))
    return entries


@router.get("/jobs/{job_id}", response_model=Job, responses={304: {"description": "Unchanged"}})
def job(job_id: str, request: Request, response: Response, services: Services) -> Job | Response:
    db = services.manager.db
    if "if-none-match" in request.headers:
        headers = _validators(request, services, [db.job_version(job_id)])
        if _unchanged(request, headers):
            return Response(status_code=304, headers=headers)
    entry = db.get(job_id)
    response.headers.update(_validators(request, services, [(entry.id, entry.seq)]))
    return entry


def _require_job(job_id: str, services: Services) -> None:
    services.manager.db.job_version(job_id)


@router.delete(
    "/jobs/{job_id}",
    status_code=204,
    dependencies=[Depends(admin)],
    responses={202: {"description": "Workspace cleanup pending"}},
)
def delete(job_id: str, services: Services) -> Response:
    if services.manager.delete(job_id):
        return Response(status_code=204)
    return JSONResponse({"cleanup_pending": True}, status_code=202)


@router.post("/jobs/{job_id}/cancel", dependencies=[Depends(admin)])
def cancel(job_id: str, services: Services) -> Job:
    return services.manager.cancel(job_id)


@router.post("/jobs/{job_id}/retry", status_code=202, dependencies=[Depends(admin)])
def retry(
    job_id: str,
    request: Request,
    services: Services,
    confirm_change: bool = False,
    expected_profile_revision: str | None = None,
    idempotency_key: Annotated[str | None, Header()] = None,
) -> Job:
    return services.manager.retry(
        job_id,
        confirm_change=confirm_change,
        expected_profile_revision=expected_profile_revision,
        scope=request.state.principal.role,
        key=idempotency_key,
    )


@router.get(
    "/jobs/{job_id}/events",
    response_class=EventSourceResponse,
    dependencies=[Depends(_require_job)],
)
async def events(
    job_id: str, services: Services, last_event_id: Annotated[int | None, Header(ge=0)] = None
) -> AsyncIterator[ServerSentEvent]:
    async for snapshot in services.manager.events.stream(job_id, last_event_id):
        yield ServerSentEvent(id=str(snapshot["seq"]), data=snapshot)


def _leased_artifact(job_id: str, kind: str, services: Services) -> Iterator[tuple[JobInfo, Path]]:
    manager = services.manager
    artifact = manager.lease_artifact(job_id, kind)
    try:
        yield artifact
    finally:
        manager.workspace.release(job_id)


def _name(job: JobInfo, kind: str) -> str:
    stem = re.sub(r"[^\w .()-]", "_", Path(job.filename).stem).strip(". ") or "document"
    return artifact_filename(stem, kind)


@router.head("/jobs/{job_id}/artifacts/{kind}", response_class=FileResponse)
@router.get("/jobs/{job_id}/artifacts/{kind}", response_class=FileResponse)
def download(
    kind: str,
    artifact: Annotated[tuple[JobInfo, Path], Depends(_leased_artifact, scope="request")],
    inline: bool = False,
):
    # The dependency owns the lease through construction, transfer and disconnect.
    job, file = artifact
    return FileResponse(
        file,
        filename=_name(job, kind),
        media_type="application/pdf" if file.suffix == ".pdf" else "text/csv",
        content_disposition_type="inline" if inline and kind != "glossary" else "attachment",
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
    jobs = manager.db.jobs(batch_id=batch_id, compact=True)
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


class _ZipBuffer:
    """Non-seekable output lets zipfile emit data descriptors after each file."""

    def __init__(self):
        self.data = bytearray()

    def write(self, data: bytes) -> int:
        self.data.extend(data)
        return len(data)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.data.clear()

    def drain(self) -> bytes:
        data = bytes(self.data)
        self.data.clear()
        return data


type _Entry = tuple[ExitStack, list[tuple[Path, str]]]


def _zip_chunks(entries: list[_Entry]) -> Generator[bytes]:
    buffer = _ZipBuffer()
    with zipfile.ZipFile(buffer, "w", allowZip64=True) as bundle:
        for leases, files in entries:
            with leases:
                for path, name in files:
                    info = zipfile.ZipInfo.from_file(path, name)
                    with path.open("rb") as source, bundle.open(info, "w") as target:
                        yield buffer.drain()
                        while chunk := source.read(1 << 20):
                            target.write(chunk)
                            yield buffer.drain()
                    yield buffer.drain()
    yield buffer.drain()


class _ArchiveResponse(StreamingResponse):
    def __init__(self, entries: list[_Entry], leases: ExitStack):
        self.chunks = _zip_chunks(entries)
        super().__init__(
            self.chunks,
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="pdftrans.zip"'},
        )

        self.leases = leases.pop_all()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # The first send may fail before the generator is entered.
        with self.leases, closing(self.chunks):
            await super().__call__(scope, receive, send)


@router.get("/batches/{batch_id}/archive", response_class=StreamingResponse)
def archive(batch_id: str, services: Services):
    manager = services.manager
    entries: list[_Entry] = []
    with ExitStack() as leases:
        for job in manager.db.jobs(batch_id=batch_id, compact=True):
            if not manager.available(job):
                continue
            # Validate a whole job before sending headers. Release its leases as
            # soon as its last chunk is consumed, even on a slow connection.
            with ExitStack() as group:
                files: list[tuple[Path, str]] = []
                try:
                    for artifact in job.manifest:
                        path = manager.download(job.id, artifact.kind)
                        group.callback(manager.workspace.release, job.id)
                        files.append((path, f"{job.id}/{_name(job, artifact.kind)}"))
                except (Expired, KeyError, FileNotFoundError):
                    continue
                entries.append((leases.enter_context(group.pop_all()), files))
        if not entries:
            raise KeyError(batch_id)
        return _ArchiveResponse(entries, leases)
