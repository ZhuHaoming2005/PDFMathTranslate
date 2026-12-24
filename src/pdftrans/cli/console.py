from pathlib import Path

from rich.console import Console
from rich.table import Table

from pdftrans.engine.models import Result


def summary(console: Console, file: Path, output: Path, result: Result):
    stats = result.summary
    failures = str(stats.failed) if stats.failed is not None else "unverified"
    console.print(f"{file.name}  {result.status}  {result.error or ''}", markup=False)
    console.print(f"Translated {stats.translated}   Skipped {stats.skipped}   Failed {failures}")
    table = Table("Usage", "Calls", "Input", "Output", "Cached", "Total", "Characters")
    for category, usage in result.usage.categories():
        table.add_row(
            category,
            *(
                str(n)
                for n in (
                    usage.calls,
                    usage.prompt_tokens,
                    usage.completion_tokens,
                    usage.cached_tokens,
                    usage.total_tokens,
                    usage.characters,
                )
            ),
        )
    console.print(table)
    console.print(
        f"Cache hits {result.usage.cache_hits}   Unconfirmed calls {result.usage.unknown_usage}"
    )
    for warning in result.warnings:
        console.print(
            f"Warning  {warning.code}  {warning.detail}  {' '.join(warning.paragraphs)}",
            style="yellow",
            markup=False,
        )
    for item in result.manifest:
        console.print(str(output / item.filename), markup=False)
