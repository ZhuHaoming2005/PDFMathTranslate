"""Loopback test server for the real, packaged SPA with a deterministic provider."""

import os
import shutil
import sys
import tempfile
import threading
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI

from pdftrans.config.models import AppConfig, Defaults, ProviderProfile, ServerSettings
from pdftrans.config.store import ProfileManager
from pdftrans.server.app import create_app
from pdftrans.server.deps import Container
from tests.fixtures.rich_text import fixture_scenario
from tests.mock_server import mock_service


def serve(app, **options):
    if "--parent-pipe" not in sys.argv:
        uvicorn.run(app, **options)
        return

    # The Playwright parent owns stdin. EOF works on Windows too, and lets
    # Uvicorn unwind both app lifespans before the temporary files disappear.
    class FixtureServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            if self.started:
                print("fixture-ready", flush=True)

    server = FixtureServer(uvicorn.Config(app, **options))
    # A worker opening the inherited stdin handle on Windows can block on a
    # pending pipe read. Keep the control channel private to this process.
    control = os.dup(sys.stdin.fileno())
    with Path(os.devnull).open("rb") as empty:
        os.dup2(empty.fileno(), sys.stdin.fileno())

    def stop_on_eof():
        with os.fdopen(control, "rb") as pipe:
            pipe.read(1)
        server.should_exit = True

    threading.Thread(target=stop_on_eof, daemon=True).start()
    server.run()


def main():
    if os.environ.get("PDFTRANS_NODE_FREE"):
        os.environ["PATH"] = str(Path(sys.executable).parent)
        assert not shutil.which("node")
        import pdftrans

        assert Path(pdftrans.__file__).is_relative_to(sys.prefix)
    with tempfile.TemporaryDirectory() as directory, mock_service(fixture_scenario()) as url:
        root = Path(directory)
        services = Container(
            ProfileManager(root / "settings.toml"), workspace=root / "jobs", cache=root / "test.db"
        )
        app = create_app(services)

        # An independent shared workspace, with dispatch paused to exercise queued jobs.
        os.environ["PDFTRANS_TEST_MEMBER"] = "local-example-member"
        team_config = AppConfig(
            app=ServerSettings(shared=True, member_token_env="PDFTRANS_TEST_MEMBER"),
            profiles={"approved": ProviderProfile(endpoint=url, model="test")},
            defaults=Defaults(profile="approved"),
        )
        team = create_app(
            Container(
                ProfileManager(root / "team.toml", team_config),
                workspace=root / "team",
                cache=root / "team.db",
                dispatch=False,
            )
        )

        @asynccontextmanager
        async def lifespan(parent):
            async with app.router.lifespan_context(app), team.router.lifespan_context(team):
                yield

        parent = FastAPI(lifespan=lifespan)

        @parent.get("/fixture")
        def fixture():
            return {"endpoint": url}

        @parent.get("/fixture/mixed")
        def mixed():
            import pymupdf
            from fastapi import Response

            with pymupdf.open() as pdf:
                for number, (width, height) in enumerate(((600, 800), (800, 400), (600, 800)), 1):
                    page = pdf.new_page(width=width, height=height)
                    page.insert_text(
                        (50, 80), f"Example paragraph on page {number} for the reader."
                    )
                pdf.set_toc([[1, "Overview", 1], [2, "Landscape", 2], [1, "Appendix", 3]])
                return Response(pdf.tobytes(), media_type="application/pdf")

        @parent.post("/fixture/large")
        def large():
            from pdftrans.config.store import KeyUpdate
            from tests.fixtures.large import PAGES, generate

            document = root / "observations.pdf"
            generate(document)
            services.profiles.put(
                "observations", ProviderProfile(endpoint=url, model="test"), KeyUpdate()
            )
            options = services.profiles.config.job_options(
                {"profile": "observations", "pages": "1", "output": "mono", "strict": True}
            )
            with document.open("rb") as stream:
                job = services.manager.submit(stream, document.name, options)
            return {"job_id": job.id, "bytes": document.stat().st_size, "pages": PAGES}

        parent.mount("/tools/pdf", app)
        parent.mount("/team", team)
        serve(
            parent,
            host="127.0.0.1",
            port=int(os.getenv("PDFTRANS_TEST_PORT", "7798")),
            proxy_headers=False,
            log_level="warning",
        )


if __name__ == "__main__":
    main()
