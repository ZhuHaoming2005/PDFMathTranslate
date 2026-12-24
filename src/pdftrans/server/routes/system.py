from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, SecretStr

from pdftrans.server.auth import Principal
from pdftrans.server.deps import Services

router = APIRouter(tags=["system"])


class Login(BaseModel):
    token: SecretStr = SecretStr("")


def _session(actor: Principal, services: Services):
    return {
        "role": actor.role,
        "csrf": actor.csrf,
        "shared": services.auth.shared,
        "requires_login": services.auth.shared or bool(services.auth.admin),
    }


@router.post("/session")
async def login(data: Login, request: Request, response: Response, services: Services):
    identity = services.auth.login(request, response, data.token.get_secret_value())
    return _session(identity, services)


@router.get("/session")
async def session(request: Request, services: Services):
    return _session(request.state.principal, services)


@router.delete("/session", status_code=204)
async def logout(request: Request, response: Response, services: Services):
    services.auth.logout(request, response)


@router.get("/system")
def system(services: Services):
    from pdftrans import __version__

    worker = services.manager.worker
    return {
        "version": __version__,
        "shared": services.auth.shared,
        "defaults": services.profiles.config.defaults,
        "max_upload_bytes": services.settings.max_upload_bytes,
        "max_glossary_bytes": services.settings.max_glossary_bytes,
        "worker": {
            "ready": worker.ready,
            "idle": worker.idle,
            "generation": worker.generation,
            "error": services.manager.worker_error,
            "providers": worker.info.get("execution_providers", []),
            "startup_sec": worker.info.get("startup_sec"),
        },
    }
