from fastapi import APIRouter, Depends
from pydantic import Field, field_validator

from pdftrans.config.models import Model, Name, ProviderProfile
from pdftrans.config.store import KeyUpdate
from pdftrans.server.deps import Services, admin
from pdftrans.translators.registry import provider_schema

router = APIRouter(tags=["profiles"])


class ProfileUpdate(Model):
    profile: ProviderProfile
    key: KeyUpdate = Field(default_factory=KeyUpdate)
    default: bool = False

    @field_validator("profile")
    @classmethod
    def separate_key(cls, profile: ProviderProfile) -> ProviderProfile:
        if profile.api_key is not None:
            raise ValueError("Use a separate key update")
        return profile


@router.get("/providers")
def providers(include_schema: bool = True):
    return provider_schema(include_schema=include_schema)


@router.get("/profiles")
def profiles(services: Services):
    return {name: profile.public() for name, profile in services.profiles.config.profiles.items()}


@router.put("/profiles/{name}", dependencies=[Depends(admin)])
def update(name: Name, data: ProfileUpdate, services: Services):
    services.profiles.put(name, data.profile, data.key, default=data.default)
    return services.profiles.config.profiles[name].public()


@router.delete("/profiles/{name}", status_code=204, dependencies=[Depends(admin)])
def remove(name: Name, services: Services):
    services.profiles.delete(name)


@router.post("/profiles/{name}/test", dependencies=[Depends(admin)])
def test_connection(name: Name, services: Services):
    profile = services.profiles.config.profiles[name]
    return services.manager.operation("test", profile, timeout=profile.retry_budget_sec + 5)
