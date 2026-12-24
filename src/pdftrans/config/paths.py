from pathlib import Path
from sys import platform

from platformdirs import user_cache_path, user_config_path, user_data_path


def config_path() -> Path:
    if platform == "darwin":
        # Keep the same XDG config location for Unix command-line installations.
        from platformdirs.unix import Unix

        return Unix("pdftrans").user_config_path / "config.toml"
    return user_config_path("pdftrans", appauthor=False, roaming=True) / "config.toml"


def workspace_path() -> Path:
    return user_data_path("pdftrans", appauthor=False) / "workspace"


def cache_path() -> Path:
    return user_cache_path("pdftrans", appauthor=False) / "translations.db"
