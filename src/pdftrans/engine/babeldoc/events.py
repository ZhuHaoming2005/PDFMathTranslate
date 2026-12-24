from pdftrans.engine.models import JobEvent


def progress_event(event: dict) -> JobEvent | None:
    if event.get("type") not in {"progress_start", "progress_update", "progress_end"}:
        return None
    return JobEvent(
        type="progress",
        stage=event.get("stage", ""),
        progress=max(0.0, min(99.9, float(event.get("overall_progress", 0)))),
    )
