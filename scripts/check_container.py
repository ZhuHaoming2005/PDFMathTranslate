"""Run inside the network-disabled, non-root runtime image with a local provider."""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

import httpx
import pymupdf
from tests.fixtures.rich_text import fixture_scenario, verify_localized
from tests.mock_server import mock_service

FIXTURES = Path("tests/fixtures")
API = "/api/v1"
SERVER = "http://127.0.0.1:7860"


def check_reaping() -> str:
    """A short-lived parent exits before its helper, as in a forced worker restart."""
    init = Path("/proc/1/comm").read_text().strip()
    assert init == "tini", init
    parent = """
import os, time
pid = os.fork()
if pid == 0:
    time.sleep(0.1)
    os._exit(0)
print(pid, flush=True)
os._exit(0)
"""
    pid = int(subprocess.check_output([sys.executable, "-c", parent]))
    deadline = time.monotonic() + 5
    while Path(f"/proc/{pid}").exists():
        assert time.monotonic() < deadline, "Exited orphan still in the process table"
        time.sleep(0.05)
    return init


def exercise(http: httpx.Client, sample: str) -> dict:
    with (FIXTURES / sample).open("rb") as source:
        job = (
            http.post(
                API + "/jobs",
                files={"file": source},
                data={"options": '{"strict":true,"no_cache":true}', "batch_id": "smoke"},
            )
            .raise_for_status()
            .json()
        )
    route = API + "/jobs/" + job["id"]
    last_id = 0
    with http.stream("GET", route + "/events") as response:
        response.raise_for_status()
        for line in response.iter_lines():
            if line.startswith("data:"):
                job = json.loads(line.partition(":")[2])
                assert job["seq"] > last_id
                last_id = job["seq"]
    assert job["status"] == "completed" and job["summary"]["verified"], job
    assert job["summary"]["translated"] and job["summary"]["failed"] == 0
    mono = route + "/artifacts/mono"
    partial = http.get(mono, headers={"Range": "bytes=0-4"})
    assert partial.status_code == 206 and partial.content == b"%PDF-"
    with pymupdf.open(stream=http.get(mono).raise_for_status().content, filetype="pdf") as doc:
        # OCR output can draw each character across several lines before the
        # next character. Read in page order to verify the entire mock marker.
        if sample == "styles.pdf":
            markers = verify_localized(doc[0])
        else:
            markers = sum("".join(page.get_text(sort=True).split()).count("译文") for page in doc)
        assert markers > 0, f"No translation marker on {sample}"
    return {
        "input": sample,
        "seq": last_id,
        "translated": job["summary"]["translated"],
        "markers": markers,
    }


def check_service(directory: Path, url: str) -> list[dict]:
    config = directory / "settings.toml"
    workspace = directory / "workspace"
    subprocess.run(
        ["pdftrans", "profile", "set", "test", "--model", "test", "--endpoint", url, "-c", config],
        check=True,
    )
    command = [
        "pdftrans",
        "serve",
        "--host",
        "0.0.0.0",
        "--shared",
        "--member-token-env",
        "MOCK_MEMBER",
        "-c",
        config,
        "--workspace",
        workspace,
    ]
    process = subprocess.Popen(
        command,
        env={**os.environ, "MOCK_MEMBER": "offline-smoke-test"},
        stdout=subprocess.DEVNULL,
    )
    try:
        with httpx.Client(base_url=SERVER, trust_env=False, timeout=120) as http:
            end = time.monotonic() + 120
            while time.monotonic() < end:
                assert process.poll() is None
                try:
                    if http.get("/").raise_for_status().content:
                        break
                except httpx.ConnectError:
                    pass
                time.sleep(0.1)
            else:
                raise TimeoutError("The web server did not start")
            assert http.get(API + "/system").status_code == 401
            http.headers["Authorization"] = "Bearer offline-smoke-test"
            assert http.post(API + "/cache/clear").status_code == 403
            rows = [
                exercise(http, sample)
                for sample in ("translate.cli.plain.text.pdf", "scan.pdf", "styles.pdf")
            ]
            summary = http.get(API + "/batches/smoke").raise_for_status().json()
            assert summary["available"] == len(rows)
            zipped = http.get(API + "/batches/smoke/archive").raise_for_status().content
            with zipfile.ZipFile(io.BytesIO(zipped)) as output:
                assert len(output.namelist()) == 2 * len(rows) and output.testzip() is None
            end = time.monotonic() + 15
            while not http.get(API + "/system").raise_for_status().json()["worker"]["idle"]:
                assert time.monotonic() < end
                time.sleep(0.1)
            for folder in ("work", "captures", "staging"):
                assert not list((workspace / folder).iterdir())
            return rows
    finally:
        process.terminate()
        try:
            process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            raise


def main():
    assert os.getuid() == os.getgid() == 10001
    assert not shutil.which("node")
    init = check_reaping()
    subprocess.run(["pdftrans", "--help"], stdout=subprocess.DEVNULL, check=True)
    subprocess.run(["pdftrans", "assets", "import", "."], check=True)
    info = json.loads(subprocess.check_output(["pdftrans", "doctor"]))
    assert info["python"] == "3.14.11" and info["capture_stages"]
    assert info["execution_providers"] == ["CPUExecutionProvider"]
    with tempfile.TemporaryDirectory() as tmp, mock_service(fixture_scenario()) as url:
        results = check_service(Path(tmp), url)
    report = {
        "uid": os.getuid(),
        "init": init,
        "orphan_reaped": True,
        "doctor": info,
        "jobs": results,
    }
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
