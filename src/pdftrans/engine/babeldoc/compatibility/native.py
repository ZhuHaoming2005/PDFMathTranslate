"""Lazy probes and hooks for the pinned native stage and split-part APIs."""

from functools import cache
from importlib import import_module
from importlib.metadata import version

from pdftrans.translators.types import TranslationError


def supports_captures() -> bool:
    if version("BabelDOC") != "0.8.2":
        raise TranslationError("unsupported_engine_version")
    try:
        _rust_il = import_module("babeldoc._rust_il")

        return bool(_rust_il.stage_capture_enabled())
    except (AttributeError, ImportError):
        return False


@cache
def capture_config():
    """Load the engine lazily and retain only the subclass between jobs."""
    from babeldoc.format.pdf.translation_config import TranslationConfig

    class RequiredStages(TranslationConfig):
        def get_stage_capture_file_path(self, stage: str):
            # These are the only stages read by style hints, verification and
            # typesetting. Translation tracking and term evidence are separate.
            if stage in {"parser", "scan", "layout", "paragraph"}:
                return None
            return super().get_stage_capture_file_path(stage)

    return RequiredStages


@cache
def tracked_config():
    config = capture_config()
    if not callable(getattr(config, "cleanup_part_working_dir", None)):
        # No reliable per-part evidence. Never synthesize missing cache records.
        return config

    class TrackedParts(config):
        # BabelDOC 0.8.2 discards each part before returning the final PDF.
        # Inspect the evidence in place and preserve its normal cleanup.
        def cleanup_part_working_dir(self, part_index: int):
            try:
                work = getattr(self, "_part_working_dirs", {}).get(part_index)
                batches = getattr(self.translator, "accepted", None)
                if work is not None and batches is not None:
                    batches.finish_part(work)
            finally:
                super().cleanup_part_working_dir(part_index)

    return TrackedParts
