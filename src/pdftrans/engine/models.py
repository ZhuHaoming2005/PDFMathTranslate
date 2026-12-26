from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, Field, model_validator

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
    number_issues: list[str] = Field(default_factory=list)
    number_reviews: list[str] = Field(default_factory=list)
    style_issues: list[str] = Field(default_factory=list)
    verified: bool = False


def _page_ranges(pages: list[int]) -> list[tuple[int, int]]:
    """At most four inclusive runs. Keep all exact source page numbers in pages."""
    runs = []
    i = 0
    while i < len(pages) and len(runs) < 4:
        start = end = pages[i]
        i += 1
        while i < len(pages) and pages[i] == end + 1:
            end = pages[i]
            i += 1
        runs.append((start, end))
    return runs


def _page_preview(ranges: list[tuple[int, int]], count: int) -> str:
    parts = []
    for start, end in ranges:
        separator = "," if end == start + 1 else "–"
        parts.append(str(start) if start == end else f"{start}{separator}{end}")
    if sum(end - start + 1 for start, end in ranges) < count:
        parts.append("…")
    return ",".join(parts)


class JobWarning(BaseModel):
    code: str
    detail: str = ""
    paragraphs: list[str] = Field(default_factory=list)
    pages: list[int] = Field(default_factory=list)
    page_count: int = Field(default=0, ge=0, exclude_if=lambda count: not count)
    page_ranges: list[tuple[int, int]] = Field(
        default_factory=list, max_length=4, exclude_if=lambda ranges: not ranges
    )

    @model_validator(mode="after")
    def summarize_pages(self) -> Self:
        if not self.pages:
            return self  # Compact responses already carry the count and preview.
        self.page_count = len(self.pages)
        self.page_ranges = _page_ranges(self.pages)
        if self.code in {
            "untranslated_scans",
            "sparse_text",
            "links_incomplete",
            "artifact_unverified",
        }:
            # Older snapshots repeated all numbers in detail. Retain the artifact kind.
            kind = self.detail.partition(":")[0]
            prefix = f"{kind}: " if kind in {"mono", "dual"} else ""
            self.detail = prefix + _page_preview(self.page_ranges, self.page_count)
        return self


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
