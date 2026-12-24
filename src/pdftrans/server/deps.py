from pathlib import Path
from typing import Annotated

from fastapi import Depends, HTTPException, Request

from pdftrans.config.models import ServerSettings
from pdftrans.config.paths import cache_path, workspace_path
from pdftrans.config.store import ProfileManager
from pdftrans.runtime.job_manager import JobManager
from pdftrans.storage.workspace import WorkspaceStore

from .auth import Auth


class Container:
    def __init__(
        self,
        profiles: ProfileManager | None = None,
        *,
        workspace: Path | None = None,
        cache: Path | None = None,
        settings: ServerSettings | None = None,
        dispatch: bool = True,
    ):
        self.profiles = profiles or ProfileManager()
        self.settings = settings or self.profiles.config.app
        self.auth = Auth(self.settings)
        self.manager = JobManager(
            self.profiles, WorkspaceStore(workspace or workspace_path()), cache or cache_path()
        )
        self.dispatch = dispatch


def get_container(request: Request) -> Container:
    return request.app.state.container


def admin(request: Request):
    if request.state.principal.role != "admin":
        raise HTTPException(403, "admin_required")


Services = Annotated[Container, Depends(get_container)]
