"""Filesystem policy for the service. User-supplied names never form service paths."""

from __future__ import annotations

import contextlib
import os
import shutil
import threading
import time
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import BinaryIO

from pdftrans.engine.models import Artifact, AttemptPaths


class WorkspaceBusy(RuntimeError):
    pass


def remove_attempt(paths: AttemptPaths):
    for path in (paths.work, paths.captures, paths.staging):
        if path.exists():
            shutil.rmtree(path)
        with contextlib.suppress(OSError):
            path.parent.rmdir()


class WorkspaceStore:
    SUBDIRS = ("inputs", "work", "captures", "staging", "artifacts")

    def __init__(self, root: Path):
        self.root = root.resolve()
        self._file: BinaryIO | None = None
        self._lock = threading.Lock()
        self._leases: Counter[str] = Counter()
        self._expiry: dict[str, float] = {}

    def acquire(self) -> None:
        if self._file is not None:
            raise WorkspaceBusy("Workspace already locked")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        stream = (self.root / ".lock").open("a+b")
        try:
            if os.name == "nt":
                import msvcrt

                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            stream.close()
            raise WorkspaceBusy("Another service owns this workspace") from exc
        try:
            for directory in self.SUBDIRS:
                (self.root / directory).mkdir(exist_ok=True)
        except BaseException:
            stream.close()
            raise
        self._file = stream

    def close(self):
        if self._file:
            self._file.close()
            self._file = None

    def inputs(self, job_id: str) -> Path:
        return self.root / "inputs" / job_id

    def paths(self, job_id: str, attempt: int = 1) -> AttemptPaths:
        return AttemptPaths(
            *(self.root / name / job_id / str(attempt) for name in ("work", "captures", "staging"))
        )

    def artifacts(self, job_id: str, version: int = 1) -> Path:
        return self.root / "artifacts" / job_id / str(version)

    def validate_manifest(self, directory: Path, artifacts: Iterable[Artifact]) -> bool:
        if directory.is_symlink() or directory.parent.is_symlink():
            return False
        names: set[str] = set()
        for artifact in artifacts:
            name = artifact.filename
            if (
                name in names
                or name
                != {"mono": "mono.pdf", "dual": "dual.pdf", "glossary": "glossary.csv"}[
                    artifact.kind
                ]
            ):
                return False
            names.add(name)
            file = directory / name
            if (
                not file.is_file()
                or file.is_symlink()
                or file.stat().st_size != artifact.size
                or file.stat().st_size == 0
            ):
                return False
        return bool(names & {"mono.pdf", "dual.pdf"})

    def publish(self, job_id: str, attempt: int, manifest: list[Artifact]) -> Path:
        staging = self.paths(job_id, attempt).staging
        if not self.validate_manifest(staging, manifest):
            raise ValueError("invalid_manifest")
        allowed = {a.filename for a in manifest}
        for file in staging.iterdir():
            if file.name not in allowed:
                if file.is_dir():
                    shutil.rmtree(file)
                else:
                    file.unlink()
        target = self.artifacts(job_id, attempt)
        target.parent.mkdir(parents=True, exist_ok=True)
        staging.rename(target)
        return target

    def reconcile(self, inputs: set[str], committed: set[Path]) -> None:
        for name in ("work", "captures", "staging", "inputs", "artifacts"):
            for path in (self.root / name).iterdir():
                if not path.is_dir() or path.is_symlink():
                    path.unlink()
                elif name == "inputs" and path.name in inputs:
                    continue
                elif name == "artifacts":
                    for version in path.iterdir():
                        if version not in committed:
                            if version.is_dir() and not version.is_symlink():
                                shutil.rmtree(version)
                            else:
                                version.unlink()
                    with contextlib.suppress(OSError):
                        path.rmdir()
                else:
                    shutil.rmtree(path)

    def lease(self, job_id: str) -> None:
        with self._lock:
            self._leases[job_id] += 1

    def release(self, job_id: str, grace_sec: float = 30.0):
        with self._lock:
            self._leases[job_id] -= 1
            if not self._leases[job_id]:
                del self._leases[job_id]
            # Finishing a retry copy (no grace) must not cut short an overlapping
            # reader's renewal window between HTTP Range requests.
            if grace_sec:
                self._expiry[job_id] = max(
                    self._expiry.get(job_id, 0), time.monotonic() + grace_sec
                )

    def busy(self, job_id: str) -> bool:
        with self._lock:
            return bool(self._leases[job_id] or self._expiry.get(job_id, 0) > time.monotonic())

    def delete(self, job_id: str):
        with self._lock:
            self._expiry.pop(job_id, None)
        for directory in self.SUBDIRS:
            path = self.root / directory / job_id
            if path.is_dir():
                shutil.rmtree(path)
