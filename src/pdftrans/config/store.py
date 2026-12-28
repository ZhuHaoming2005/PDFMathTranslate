"""Atomic TOML updates. Only the config file includes raw API keys."""

import os
import tempfile
import threading
import tomllib
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal, Self, TypeGuard

import tomli_w
from pydantic import Field, TypeAdapter, model_validator

from .models import ApiKey, AppConfig, Defaults, Model, Name, ProviderProfile
from .paths import config_path


class KeyUpdate(Model):
    action: Literal["keep", "replace", "clear"] = "keep"
    api_key: ApiKey | None = Field(default=None, exclude=True, repr=False)

    @model_validator(mode="after")
    def check_action(self) -> Self:
        if (self.action == "replace") != (self.api_key is not None):
            raise ValueError("Only replace takes an API key")
        return self


def _is_table(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def load_config(path: Path | None = None) -> AppConfig:
    file = path or config_path()
    if not file.exists():
        return AppConfig()
    with file.open("rb") as stream:
        data = tomllib.load(stream)
    # Keep legacy profiles usable without resolving old variable references.
    profiles = data.get("profiles")
    if _is_table(profiles):
        for profile in profiles.values():
            if _is_table(profile):
                profile.pop("api_key_env", None)
                profile.pop("model_revision", None)
    return AppConfig.model_validate(data)


def save_config(config: AppConfig, path: Path | None = None) -> None:
    file = path or config_path()
    file.parent.mkdir(parents=True, exist_ok=True)
    values = config.model_dump(mode="json", exclude_none=True)
    for name, profile in config.profiles.items():
        if profile.api_key:
            values["profiles"][name]["api_key"] = profile.api_key.get_secret_value()
    data = tomli_w.dumps(values).encode()
    fd, name = tempfile.mkstemp(dir=file.parent, prefix=".pdftrans-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        Path(name).replace(file)
    finally:
        Path(name).unlink(missing_ok=True)


class ProfileManager:
    def __init__(self, path: Path | None = None, config: AppConfig | None = None):
        self.path = path or config_path()
        self.config = config or load_config(self.path)
        self._lock = threading.Lock()

    @contextmanager
    def locked_config(self) -> Generator[AppConfig, None, None]:
        """Keep profile updates from interleaving with a reviewed retry's publication."""
        with self._lock:
            yield self.config

    def put(
        self, name: str, profile: ProviderProfile, key: KeyUpdate, *, default: bool = False
    ) -> None:
        name = TypeAdapter(Name).validate_python(name)
        if profile.api_key is not None:
            raise ValueError("Use a separate key update")
        with self._lock:
            existing = self.config.profiles.get(name)
            secret = existing.api_key if key.action == "keep" and existing else key.api_key
            profiles = {
                **self.config.profiles,
                name: profile.model_copy(update={"api_key": secret}),
            }
            defaults = self.config.defaults
            if default or not defaults.profile:
                defaults = defaults.model_copy(update={"profile": name})
            self._commit(profiles, defaults)

    def delete(self, name: str) -> None:
        with self._lock:
            profiles = self.config.profiles.copy()
            profiles.pop(name)
            defaults = self.config.defaults
            clear = {
                field: None
                for field in ("profile", "term_profile")
                if getattr(defaults, field) == name
            }
            self._commit(profiles, defaults.model_copy(update=clear))

    def _commit(self, profiles: dict[str, ProviderProfile], defaults: Defaults) -> None:
        updated = self.config.model_copy(update={"profiles": profiles, "defaults": defaults})
        save_config(updated, self.path)
        self.config = updated
