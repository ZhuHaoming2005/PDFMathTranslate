"""Native smoke test for the unpacked, hidden Windows server and its spawned PDF helpers."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import zipfile
from importlib.metadata import version
from pathlib import Path

import httpx
import psutil
import pymupdf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.fixtures.rich_text import fixture_scenario, verify_localized  # noqa: E402
from tests.mock_server import mock_service  # noqa: E402


def check(package: Path):
    if sys.platform != "win32":
        raise SystemExit("Run this test on Windows x64")
    with tempfile.TemporaryDirectory() as tmp, mock_service(fixture_scenario()) as url:
        folder = Path(tmp) / "pdfTrans test"
        with zipfile.ZipFile(package) as archive:
            archive.extractall(folder)
        directory = folder / package.stem
        runtime = directory / "runtime"
        assert (directory / "docs/deployment.md").is_file()
        assert (directory / "Start pdfTrans.vbs").is_file()
        assert (directory / "Stop pdfTrans.vbs").is_file()
        gui = runtime / "pythonw.exe"
        cli = [runtime / "python.exe", "-m", "pdftrans"]
        subprocess.run([*cli, "--help"], cwd=directory, check=True)
        info = json.loads(subprocess.check_output([*cli, "doctor"], cwd=directory))
        print(info)
        assert info["python"] == "3.14.11" and info["capture_stages"]
        assert info["execution_providers"] == ["CPUExecutionProvider"]
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        profile = folder / "config.toml"
        profile.write_text(
            f'[app]\nport={port}\n[defaults]\nprofile="test"\n'
            f'[profiles.test]\nmodel="test"\nendpoint="{url}"\n',
            encoding="utf-8",
        )
        env = dict(os.environ, PDFTRANS_CONFIG=str(profile), PDFTRANS_NO_BROWSER="1")
        console_children = set()
        process = subprocess.Popen([gui, runtime / "launcher.pyw"], cwd=directory, env=env)
        try:
            server = psutil.Process(process.pid)
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as http:
                end = time.monotonic() + 120
                while time.monotonic() < end:
                    assert process.poll() is None
                    try:
                        worker = http.get("/api/v1/system").raise_for_status().json()["worker"]
                        if worker["ready"]:
                            assert worker["generation"] == 1
                            break
                    except httpx.ConnectError:
                        pass
                    time.sleep(0.25)
                else:
                    raise TimeoutError("Hidden server never became ready")
                assert http.get("/").status_code == 200
                for name in ("academic.pdf", "styles.pdf"):
                    with (directory / "tests/fixtures" / name).open("rb") as file:
                        job = (
                            http.post(
                                "/api/v1/jobs",
                                files={"file": file},
                                data={"options": '{"strict":true}'},
                            )
                            .raise_for_status()
                            .json()
                        )
                    path = "/api/v1/jobs/" + job["id"]
                    end = time.monotonic() + 120
                    while job["status"] in ("queued", "running"):
                        assert time.monotonic() < end and process.poll() is None
                        for child in server.children(recursive=True):
                            try:
                                name = child.name().lower()
                                if name in {"python.exe", "cmd.exe", "conhost.exe"}:
                                    console_children.add(name)
                            except psutil.NoSuchProcess:
                                pass
                        time.sleep(0.075)
                        job = http.get(path).raise_for_status().json()
                    assert job["status"] == "completed" and job["summary"]["verified"], job
                    content = http.get(path + "/artifacts/mono").raise_for_status().content
                    with pymupdf.open(stream=content, filetype="pdf") as doc:
                        if name == "styles.pdf":
                            verify_localized(doc[0])
                        else:
                            assert len(doc) == 3 and "译文" in doc[0].get_text()
                assert not console_children, console_children
        finally:
            subprocess.run(
                [gui, runtime / "launcher.pyw", "stop"],
                env=env,
                cwd=directory,
                check=True,
                timeout=30,
            )
            try:
                assert process.wait(timeout=30) == 0
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                raise


if __name__ == "__main__":
    check(ROOT / "dist" / f"pdftrans-{version('pdftrans')}-win-x64.zip")
