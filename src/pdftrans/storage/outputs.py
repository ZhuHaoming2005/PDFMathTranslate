"""Publish a local set of outputs without overwriting a previous translation."""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from pathlib import Path

from pdftrans.engine.models import Artifact


def artifact_filename(stem: str, kind: str, number: int = 0) -> str:
    """Reserve the longest extension in the set, including the collision suffix."""
    suffix = f"-{number}" if number else ""
    # A valid UTF-8 source name can exceed the 255-byte component limit after
    # adding ".glossary.csv". Drop only an incomplete trailing code point.
    limit = 255 - len(suffix + ".glossary.csv")
    prefix = stem.encode("utf-8")[:limit].decode("utf-8", errors="ignore")
    extension = "csv" if kind == "glossary" else "pdf"
    return f"{prefix}{suffix}.{kind}.{extension}"


def _copy_exclusive(source: Path, target: Path) -> None:
    try:
        os.link(source, target)
    except FileExistsError:
        raise
    except OSError:  # Filesystems without hard-link support.
        destination = target.open("xb")
        try:
            with destination, source.open("rb") as stream:
                shutil.copyfileobj(stream, destination)
        except BaseException:
            target.unlink(missing_ok=True)
            raise


def _validate_outputs(files: list[tuple[Artifact, Path]]) -> None:
    if not files or len({item.kind for item, _ in files}) != len(files):
        raise ValueError("Missing or duplicate output artifacts")
    for item, path in files:
        if item.size <= 0 or path.stat().st_size != item.size:
            raise ValueError("Incomplete output")


def publish_outputs(
    files: list[tuple[Artifact, Path]],
    output_dir: Path,
    stem: str,
    *,
    check: Callable[[], None] | None = None,
) -> list[Artifact]:
    """Use the same collision suffix for every artifact and roll back only our own files."""
    _validate_outputs(files)
    output_dir.mkdir(parents=True, exist_ok=True)
    number = 0
    while True:
        published: list[Artifact] = []
        try:
            for item, source in files:
                if check:
                    check()
                target = output_dir / artifact_filename(stem, item.kind, number)
                _copy_exclusive(source, target)
                published.append(item.model_copy(update={"filename": target.name}))
            if check:
                check()
            return published
        except BaseException as exc:
            for previous in published:
                (output_dir / previous.filename).unlink(missing_ok=True)
            if not isinstance(exc, FileExistsError):
                raise
            number += 1
