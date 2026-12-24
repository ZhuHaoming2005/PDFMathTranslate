from fastapi import APIRouter, Depends

from pdftrans.server.deps import Services, admin

router = APIRouter(prefix="/cache", tags=["cache"], dependencies=[Depends(admin)])


@router.get("")
def stats(services: Services):
    return services.manager.operation("stats")


@router.post("/clear")
def clear(services: Services):
    return services.manager.operation("clear")


@router.post("/vacuum")
def compact(services: Services):
    return services.manager.operation("vacuum")
