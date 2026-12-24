from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from pdftrans.config.models import JobOptions, ProviderProfile
from pdftrans.translators.types import UsageBreakdown

Status = Literal[
    "queued", "running", "cancelling", "cancelled", "failed", "completed", "interrupted"
]
TERMINAL = frozenset({"completed", "failed", "interrupted", "cancelled"})
ArtifactKind = Literal["mono", "dual", "glossary"]


class Artifact(BaseModel):
    kind: ArtifactKind
    filename: str
    size: int
    pages: int | None = None


class PageMapping(BaseModel):
    source_page: int = Field(ge=1)
    artifact_kind: Literal["mono", "dual"]
    artifact_page: int = Field(ge=1)
    side: Literal["left", "right", "full"]


class ParagraphSummary(BaseModel):
    translated: int = 0
    failed: int | None = None
    skipped: int = 0
    unknown: int = 0
    failed_ids: list[str] = Field(default_factory=list)
    unchanged_ids: list[str] = Field(default_factory=list)
    formula_issues: list[str] = Field(default_factory=list)
    style_issues: list[str] = Field(default_factory=list)
    verified: bool = False


class JobWarning(BaseModel):
    code: str
    detail: str = ""
    paragraphs: list[str] = Field(default_factory=list)


class Result(BaseModel):
    status: Literal["completed", "failed", "cancelled"]
    error: str | None = None
    warnings: list[JobWarning] = Field(default_factory=list)
    summary: ParagraphSummary = Field(default_factory=ParagraphSummary)
    usage: UsageBreakdown = Field(default_factory=UsageBreakdown)
    manifest: list[Artifact] = Field(default_factory=list)
    page_map: list[PageMapping] = Field(default_factory=list)


class JobEvent(BaseModel):
    type: Literal["progress", "result"]
    stage: str = ""
    progress: float = 0
    result: Result | None = None


@dataclass(frozen=True)
class AttemptPaths:
    work: Path
    captures: Path
    staging: Path

    def create(self):
        for path in (self.work, self.captures, self.staging):
            path.mkdir(parents=True, exist_ok=True)


@dataclass(frozen=True)
class Execution:
    source: Path
    glossary: Path | None
    paths: AttemptPaths
    options: JobOptions
    main: ProviderProfile
    term: ProviderProfile
    input_hashes: tuple[str, ...] = ()
