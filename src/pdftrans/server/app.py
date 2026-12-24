from __future__ import annotations

from contextlib import asynccontextmanager
from importlib.metadata import version
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from pdftrans.runtime.job_manager import Expired, ProfileChanged, WorkerUnavailable
from pdftrans.storage.inputs import UploadTooLarge
from pdftrans.storage.state_db import Conflict

from .auth import Guard
from .deps import Container
from .routes import cache, jobs, profiles, system


def create_app(container: Container | None = None) -> FastAPI:
    services = container or Container()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        services.manager.start(dispatch=services.dispatch)
        try:
            yield
        finally:
            services.manager.close()

    api = FastAPI(title="pdfTrans", version=version("pdftrans"), lifespan=lifespan)
    api.state.container = services
    api.add_middleware(
        Guard,
        auth=services.auth,
        body_limit=services.settings.max_upload_bytes
        + services.settings.max_glossary_bytes
        + (1 << 20),
    )
    _register_error_handlers(api)
    for router in (system.router, jobs.router, profiles.router, cache.router):
        api.include_router(router, prefix="/api/v1")
    static = Path(__file__).parent / "static"
    if (static / "index.html").is_file():
        api.mount("/", StaticFiles(directory=static, html=True), name="web")
    return api


def _register_error_handlers(api: FastAPI) -> None:

    @api.exception_handler(KeyError)
    async def missing(request: Request, exc: KeyError):
        return JSONResponse({"detail": "not_found"}, status_code=404)

    @api.exception_handler(Expired)
    async def expired(request: Request, exc: Expired):
        return JSONResponse({"detail": "expired"}, status_code=410)

    @api.exception_handler(Conflict)
    async def conflict(request: Request, exc: Conflict):
        data: dict = {"detail": str(exc)}
        if isinstance(exc, ProfileChanged):
            data.update(previous=exc.previous, current=exc.current)
        return JSONResponse(data, status_code=409)

    @api.exception_handler(TimeoutError)
    async def timeout(request: Request, exc: TimeoutError):
        return JSONResponse({"detail": "worker_timeout"}, status_code=504)

    @api.exception_handler(WorkerUnavailable)
    async def failed_operation(request: Request, exc: WorkerUnavailable):
        return JSONResponse({"detail": str(exc)}, status_code=503)

    @api.exception_handler(ValueError)
    @api.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: Exception):
        # Pydantic's default response includes the raw input, which can contain secrets.
        code = (
            str(exc)
            if str(exc)
            in {
                "invalid_pdf",
                "empty_upload",
                "invalid_batch_id",
                "invalid_idempotency_key",
                "upload_too_large",
            }
            else "invalid_request"
        )
        return JSONResponse(
            {"detail": code}, status_code=413 if isinstance(exc, UploadTooLarge) else 422
        )
