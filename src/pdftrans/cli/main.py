"""Thin Typer interface. Keep help and version independent of the engine and user data."""

from __future__ import annotations

import json
import multiprocessing
import uuid
from contextlib import ExitStack
from pathlib import Path
from typing import Annotated

import typer

app = typer.Typer(
    name="pdftrans",
    no_args_is_help=True,
    pretty_exceptions_enable=False,
    help="pdfTrans · Translate PDFs locally or use a trusted team's queue.",
)
profiles = typer.Typer(no_args_is_help=True)
assets = typer.Typer(no_args_is_help=True)
cache = typer.Typer(no_args_is_help=True)
app.add_typer(
    profiles, name="profile", help="Configure translation endpoints and test them explicitly."
)
app.add_typer(assets, name="assets", help="Prepare or transfer offline BabelDOC assets.")
app.add_typer(cache, name="cache", help="Inspect or maintain the translation cache.")

ConfigPath = Annotated[Path | None, typer.Option("--config", "-c", envvar="PDFTRANS_CONFIG")]
Server = Annotated[
    str | None,
    typer.Option(
        "--server",
        help="Use this service and its shared quota. Set PDFTRANS_TOKEN for authentication.",
    ),
]


def _version(enabled: bool):
    if enabled:
        from importlib.metadata import version

        typer.echo(version("pdftrans"))
        raise typer.Exit()


@app.callback()
def root(version: bool = typer.Option(False, "--version", callback=_version, is_eager=True)):
    pass


@app.command()
def run(
    files: Annotated[list[Path], typer.Argument(help="One or more PDF files.")],
    output: Annotated[Path, typer.Option("--output", "-o")] = Path(),
    profile: Annotated[str | None, typer.Option("--profile", "-p")] = None,
    lang_in: str | None = None,
    lang_out: str | None = None,
    pages: str | None = None,
    only_selected: bool = False,
    mode: Annotated[str, typer.Option(help="both, mono or dual")] = "both",
    dual_layout: Annotated[str, typer.Option(help="side_by_side or alternating")] = "side_by_side",
    translation_first: bool = False,
    ocr: Annotated[
        str, typer.Option(help="off, auto or on. The on mode disables rich-text translation.")
    ] = "auto",
    glossary: Path | None = None,
    extract_terms: bool = False,
    term_profile: str | None = None,
    strict: bool = False,
    no_cache: bool = False,
    pages_per_part: int | None = None,
    min_text_length: int = 5,
    server: Server = None,
    config: ConfigPath = None,
):
    """Run locally with independent quota, or submit to a service with --server."""
    import httpx
    from rich.console import Console

    from pdftrans.config.store import load_config
    from pdftrans.sdk import DirectRunner

    from .client import client, endpoint_notice, remote_error, run_remote
    from .console import summary

    console = Console()
    values = dict(
        profile=profile,
        term_profile=term_profile,
        lang_in=lang_in,
        lang_out=lang_out,
        pages=pages,
        only_selected=only_selected,
        output=mode,
        dual_layout=dual_layout,
        translation_first=translation_first,
        ocr=ocr,
        extract_terms=extract_terms,
        strict=strict,
        no_cache=no_cache,
        pages_per_part=pages_per_part,
        min_text_length=min_text_length,
    )
    options = {k: v for k, v in values.items() if v is not None}
    batch = uuid.uuid4().hex
    failures = 0
    with ExitStack() as stack:
        api = stack.enter_context(client(server)) if server else None
        if api is None:
            from pdftrans.runtime.process_tree import configure_pdf_helpers

            configure_pdf_helpers()
            settings = load_config(config)
            main_profile, term = settings.resolve(settings.job_options(options))
            console.print(f"Sending document text to {main_profile.base_url}", markup=False)
            if extract_terms and term != main_profile:
                console.print(f"Sending terms to {term.base_url}", markup=False)
            runner = stack.enter_context(DirectRunner(settings, release_memory=len(files) > 1))
        else:
            runner = api
            for notice in endpoint_notice(api, options):
                console.print(notice, markup=False)
        for file in files:
            try:
                if not file.is_file():
                    raise ValueError("File not found")
                with console.status("Preparing…") as status:

                    def show(stage, pct, current=status, name=file.name):
                        current.update(f"{name}  {stage}  {pct:.0f}%")

                    if isinstance(runner, httpx.Client):
                        result = run_remote(runner, file, options, output, glossary, batch, show)
                    else:
                        result = runner.run(
                            file,
                            output_dir=output,
                            options=options,
                            glossary=glossary,
                            on_event=lambda event: show(event.stage, event.progress),
                        )
                summary(console, file, output, result)
                failures += int(result.status != "completed" or bool(result.summary.failed_ids))
            except (OSError, ValueError, RuntimeError, httpx.HTTPError) as exc:
                failures += 1
                message = remote_error(exc) if isinstance(exc, httpx.HTTPError) else str(exc)
                console.print(f"{file.name}  {message}", style="red", markup=False)
    if failures:
        raise typer.Exit(1)


@app.command()
def serve(
    host: str | None = None,
    port: int | None = None,
    shared: bool | None = None,
    public_origin: str | None = None,
    member_token_env: str | None = None,
    admin_token_env: str | None = None,
    workspace: Path | None = None,
    config: ConfigPath = None,
):
    """Serve the local UI and REST API. Non-loopback binds require --shared and authentication."""
    import uvicorn

    from pdftrans.config.models import ServerSettings
    from pdftrans.config.store import ProfileManager
    from pdftrans.server.app import create_app
    from pdftrans.server.deps import Container

    manager = ProfileManager(config)
    overrides = dict(
        host=host,
        port=port,
        shared=shared,
        public_origin=public_origin,
        member_token_env=member_token_env,
        admin_token_env=admin_token_env,
    )
    settings = ServerSettings.model_validate(
        {
            **manager.config.app.model_dump(),
            **{k: v for k, v in overrides.items() if v is not None},
        }
    )
    application = create_app(Container(manager, workspace=workspace, settings=settings))
    if settings.shared and not settings.admin_token_env:
        typer.echo(
            "Member-only mode. Configure --admin-token-env for local administration.", err=True
        )
    uvicorn.run(application, host=settings.host, port=settings.port, workers=1, proxy_headers=False)


@profiles.command("list")
def list_profiles(config: ConfigPath = None):
    from pdftrans.config.paths import config_path
    from pdftrans.config.store import load_config

    settings = load_config(config)
    if not settings.profiles:
        typer.echo(f"No profiles in {config or config_path()}. Run 'pdftrans profile set --help'.")
    for name, profile in settings.profiles.items():
        typer.echo(
            f"{'*' if name == settings.defaults.profile else ' '} {name}  {profile.base_url}  {profile.model_id}"
        )


@profiles.command("set")
def set_profile(
    name: str,
    provider: str = "openai_compatible",
    preset: str | None = None,
    model: str = "",
    endpoint: str | None = None,
    prompt_key: bool = False,
    clear_key: bool = False,
    default: bool = False,
    qps: float = 4,
    concurrency: int = 4,
    timeout_sec: float = 60,
    quota_group: str | None = None,
    retry_limit: int = 2,
    retry_budget_sec: float = 180,
    options: str = "{}",
    config: ConfigPath = None,
):
    """Save a profile. --prompt-key reads a hidden API key. The first profile is the default."""
    from pdftrans.config.models import ProviderProfile
    from pdftrans.config.store import KeyUpdate, ProfileManager

    profile = ProviderProfile.model_validate(
        dict(
            provider=provider,
            preset=preset,
            model=model,
            endpoint=endpoint,
            qps=qps,
            concurrency=concurrency,
            timeout_sec=timeout_sec,
            quota_group=quota_group,
            retry_limit=retry_limit,
            retry_budget_sec=retry_budget_sec,
            options=json.loads(options),
        )
    )
    if clear_key and prompt_key:
        raise typer.BadParameter("Choose either --prompt-key or --clear-key")
    key = KeyUpdate(
        action="clear" if clear_key else "replace" if prompt_key else "keep",
        api_key=typer.prompt("API Key", hide_input=True) if prompt_key else None,
    )
    manager = ProfileManager(config)
    manager.put(name, profile, key, default=default)
    typer.echo(f"Saved {name}. Document text will be sent to {profile.base_url}.")


@profiles.command("delete")
def delete_profile(name: str, config: ConfigPath = None):
    from pdftrans.config.store import ProfileManager

    ProfileManager(config).delete(name)


@profiles.command("test")
def profile_test(name: str, config: ConfigPath = None, server: Server = None):
    """Send one short test sentence. This can incur provider charges."""
    if server:
        from .client import client

        with client(server) as api:
            result = api.post(f"profiles/{name}/test", timeout=240).raise_for_status().json()
    else:
        from pdftrans.config.paths import cache_path
        from pdftrans.config.store import load_config
        from pdftrans.translators.pipeline import Resources, test_profile

        resources = Resources(cache_path())
        try:
            result = test_profile(load_config(config).profiles[name], resources)
        finally:
            resources.close()
    typer.echo(json.dumps(result))
    if result.get("error"):
        raise typer.Exit(1)


@assets.command("warmup")
def warmup():
    from pdftrans.engine.babeldoc.assets import warmup as initialize

    initialize()


@assets.command("export")
def export_assets(directory: Path):
    from pdftrans.engine.babeldoc.assets import export_assets as export

    typer.echo(str(export(directory)))


@assets.command("import")
def import_assets(path: Path):
    from pdftrans.engine.babeldoc.assets import import_assets as restore

    restore(path)
    typer.echo("Verified and restored offline assets.")


@app.command()
def doctor():
    """Inspect the installed engine, versions, and actual model providers."""
    from pdftrans.engine.babeldoc.assets import diagnostics, load_model

    typer.echo(json.dumps(diagnostics(model=load_model()), indent=2))


def _cache(command: str, server: str | None, config: Path | None):
    if server:
        from .client import client

        with client(server) as api:
            response = api.get("cache") if command == "stats" else api.post("cache/" + command)
            typer.echo(response.raise_for_status().text)
        return
    from pdftrans.config.paths import cache_path
    from pdftrans.config.store import load_config
    from pdftrans.storage.cache import TwoTierCache

    store = TwoTierCache(cache_path(), load_config(config).app.cache_target_bytes)
    try:
        if command == "clear":
            store.clear()
        if command == "vacuum":
            store.maintain(vacuum=True)
        typer.echo(json.dumps(store.stats()))
    finally:
        store.close()


@cache.command("stats")
def cache_stats(server: Server = None, config: ConfigPath = None):
    _cache("stats", server, config)


@cache.command("clear")
def cache_clear(server: Server = None, config: ConfigPath = None):
    _cache("clear", server, config)


@cache.command("vacuum")
def cache_vacuum(server: Server = None, config: ConfigPath = None):
    _cache("vacuum", server, config)


def main():
    multiprocessing.freeze_support()
    try:
        app()
    except (ValueError, KeyError, OSError, RuntimeError) as exc:
        typer.echo(str(exc), err=True)
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
