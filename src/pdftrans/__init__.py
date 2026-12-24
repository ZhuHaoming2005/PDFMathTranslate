"""pdfTrans public SDK. Importing this module does not initialize the engine."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    __version__: str
    from .config.models import AppConfig, JobOptions, ProviderProfile
    from .sdk import DirectRunner, translate, translate_stream

__all__ = [
    "AppConfig",
    "DirectRunner",
    "JobOptions",
    "ProviderProfile",
    "__version__",
    "translate",
    "translate_stream",
]


def __getattr__(name: str):
    if name == "__version__":
        from importlib.metadata import version

        return version("pdftrans")
    if name in {"AppConfig", "JobOptions", "ProviderProfile"}:
        from .config import models

        return getattr(models, name)
    if name in {"DirectRunner", "translate", "translate_stream"}:
        from . import sdk

        return getattr(sdk, name)
    raise AttributeError(name)
