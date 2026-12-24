"""Measure the actual Uvicorn process tree with dispatch paused vs. one ready worker."""

import argparse
import json
import socket
import tempfile
import threading
import time
from pathlib import Path

import httpx
import psutil
import uvicorn

from pdftrans.config.store import ProfileManager
from pdftrans.server.app import create_app
from pdftrans.server.deps import Container


def measure(dispatch: bool) -> dict:
    with tempfile.TemporaryDirectory() as folder, socket.socket() as sock:
        root = Path(folder)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        services = Container(
            ProfileManager(root / "config.toml"),
            workspace=root / "jobs",
            cache=root / "cache.db",
            dispatch=dispatch,
        )
        server = uvicorn.Server(
            uvicorn.Config(create_app(services), log_level="warning", proxy_headers=False)
        )
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]})
        thread.start()
        deadline = time.monotonic() + 100
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as http:
                while time.monotonic() < deadline:
                    if not thread.is_alive():
                        raise RuntimeError("Service stopped before it was ready")
                    if server.started:
                        worker = http.get("/api/v1/system").raise_for_status().json()["worker"]
                        if worker["ready"] == dispatch:
                            break
                    time.sleep(0.05)
                else:
                    raise TimeoutError("Engine did not reach target state")
                time.sleep(0.5)
                parent = psutil.Process()
                parent_rss = parent.memory_info().rss
                children = {c.pid: c.memory_info().rss for c in parent.children(recursive=True)}
                layout = services.manager.worker.info.get("pid")
                return {
                    "parent_rss": parent_rss,
                    "worker_rss": children.get(layout, 0),
                    "tree_rss": parent_rss + sum(children.values()),
                    "child_count": len(children),
                    "startup_sec": worker["startup_sec"],
                    "providers": worker["providers"],
                }
        finally:
            server.should_exit = True
            thread.join(20)
            assert not thread.is_alive()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    before = measure(False)
    after = measure(True)
    result = {
        "dispatch_paused": before,
        "one_ready_worker": after,
        "incremental_rss": after["tree_rss"] - before["tree_rss"],
    }
    assert after["worker_rss"] > 0 and not before["worker_rss"]
    data = json.dumps(result, indent=2)
    print(data)
    args.report.write_text(data + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
