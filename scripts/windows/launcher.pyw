"""Hidden Windows entry point. Only the parent is allowed to run Uvicorn or open a browser."""

from __future__ import annotations

import multiprocessing
import os
import sys
import threading
import time
from pathlib import Path


def main() -> None:
    import uvicorn
    from platformdirs import user_runtime_path

    from pdftrans.config.store import ProfileManager
    from pdftrans.server.app import create_app
    from pdftrans.server.deps import Container

    control = user_runtime_path("pdftrans", appauthor=False, ensure_exists=True) / "stop"
    if sys.argv[1:] == ["stop"]:
        control.touch()
        return

    path = os.getenv("PDFTRANS_CONFIG")
    services = Container(profiles=ProfileManager(Path(path) if path else None))
    port = services.settings.port
    host = services.settings.host
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(services),
            host=host,
            port=port,
            proxy_headers=False,
            access_log=False,
            log_level="warning",
        )
    )
    control.unlink(missing_ok=True)

    def watch():
        while not server.started:
            time.sleep(0.1)
        if not os.getenv("PDFTRANS_NO_BROWSER"):
            import webbrowser

            address = "[::1]" if ":" in host else "127.0.0.1"
            webbrowser.open(f"http://{address}:{port}/")
        while not server.should_exit:
            if control.exists():
                control.unlink(missing_ok=True)
                server.should_exit = True
                break
            time.sleep(0.25)

    threading.Thread(target=watch, daemon=True).start()
    server.run()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    # pythonw.exe has no standard streams. Uvicorn's log formatter expects isatty().
    from platformdirs import user_log_path

    log = user_log_path("pdftrans", appauthor=False, ensure_exists=True) / "service.log"
    if sys.stderr is None:
        sys.stderr = log.open("a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = sys.stderr
    main()
