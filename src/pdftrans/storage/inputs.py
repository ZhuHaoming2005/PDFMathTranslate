"""Persist and verify the private inputs of one job. Never use a client filename as a path."""

import hashlib
import json
from pathlib import Path
from typing import BinaryIO, Literal

from pdftrans.config.models import JobOptions, ServerSettings

from .state_db import InputFile, Job


class UploadTooLarge(ValueError):
    pass


def _copy(
    source: BinaryIO, folder: Path, filename: Literal["source.pdf", "terms.csv"], limit: int
) -> InputFile:
    digest = hashlib.sha256()
    size = 0
    header = bytearray()
    with (folder / filename).open("xb") as stream:
        while chunk := source.read(1 << 20):
            size += len(chunk)
            if size > limit:
                raise UploadTooLarge("upload_too_large")
            if filename == "source.pdf" and len(header) < 1024:
                header.extend(chunk[: 1024 - len(header)])
                if len(header) == 1024 and b"%PDF-" not in header:
                    raise ValueError("invalid_pdf")
            digest.update(chunk)
            stream.write(chunk)
    if not size:
        raise ValueError("empty_upload")
    if filename == "source.pdf" and b"%PDF-" not in header:
        raise ValueError("invalid_pdf")
    return InputFile(filename=filename, size=size, sha256=digest.hexdigest())


def save_inputs(
    folder: Path,
    source: BinaryIO,
    glossary: BinaryIO | None,
    settings: ServerSettings,
    options: JobOptions,
) -> tuple[list[InputFile], str]:
    """The caller owns the new directory and rolls it back unless the job commits."""
    content = _copy(source, folder, "source.pdf", settings.max_upload_bytes)
    terms = (
        _copy(glossary, folder, "terms.csv", settings.max_glossary_bytes)
        if glossary is not None
        else None
    )
    canonical = json.dumps(
        [content.sha256, terms.sha256 if terms else None, options.model_dump(mode="json")],
        sort_keys=True,
    )
    return [content, terms] if terms else [content], hashlib.sha256(canonical.encode()).hexdigest()


def valid_inputs(folder: Path, job: Job, *, verify_hash: bool = False) -> bool:
    expected = ["source.pdf", "terms.csv"] if job.has_glossary else ["source.pdf"]
    if folder.is_symlink() or [item.filename for item in job.input_manifest] != expected:
        return False
    try:
        for item in job.input_manifest:
            path = folder / item.filename
            if path.is_symlink() or not path.is_file() or path.stat().st_size != item.size:
                return False
            if verify_hash:
                with path.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != item.sha256:
                        return False
    except OSError:
        return False
    return True
