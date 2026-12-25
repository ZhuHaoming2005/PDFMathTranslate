"""Run the installed entry point from outside the project, with local mock billing only."""

import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager

import httpx
import pytest

from pdftrans.cli.client import client, remote_error
from tests.conftest import PLAIN

CLI = [sys.executable, "-m", "pdftrans"]


def invoke(cwd, *args, code=0):
    process = subprocess.run(
        [*CLI, *args],
        cwd=cwd,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        timeout=125,
        env={**os.environ, "NO_COLOR": "1", "COLUMNS": "150"},
    )
    output = process.stdout + process.stderr
    assert process.returncode == code, output
    assert "Traceback" not in output
    return output


def test_cli_config_and_no_implicit_probe(tmp_path, backend):
    scenario, url = backend
    file = tmp_path / "choice.toml"
    invoke(
        tmp_path,
        "profile",
        "set",
        "local",
        "--endpoint",
        url,
        "--model",
        "test",
        "--retry-limit",
        "0",
        "--retry-budget-sec",
        "15",
        "--quota-group",
        "demo",
        "-c",
        file,
    )
    import tomllib

    stored = tomllib.loads(file.read_text())["profiles"]["local"]
    assert (stored["retry_limit"], stored["retry_budget_sec"], stored["quota_group"]) == (
        0,
        15,
        "demo",
    )
    assert url in invoke(tmp_path, "profile", "list", "-c", file)
    assert not scenario.calls
    assert '"error": null' in invoke(tmp_path, "profile", "test", "local", "-c", file)
    assert len(scenario.calls) == 1
    invoke(tmp_path, "profile", "delete", "local", "-c", file)
    message = invoke(tmp_path, "run", PLAIN, "-c", file, code=2)
    assert "Choose a configured profile" in message


def test_remote_errors_are_bounded():
    for url in (
        "file:///tmp",
        "http://key@localhost",
        "http://local/?token=secret",
        "http://local/?",
        "http://local/#",
    ):
        with pytest.raises(ValueError), client(url):
            pass
    response = httpx.Response(
        401,
        request=httpx.Request("GET", "https://example.org"),
        json={"detail": "authentication_required", "body": "sensitive"},
    )
    with pytest.raises(httpx.HTTPStatusError) as error:
        response.raise_for_status()
    assert remote_error(error.value) == "Service returned HTTP 401 (authentication_required)"
    streamed = httpx.Response(
        410,
        request=httpx.Request("GET", "http://fixture/artifacts/dual"),
        stream=httpx.ByteStream(b"file no longer available"),
    )
    with pytest.raises(httpx.HTTPStatusError) as error:
        streamed.raise_for_status()
    streamed.close()
    assert remote_error(error.value) == "Service returned HTTP 410"


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (httpx.ConnectError, "Could not reach the pdfTrans service"),
        (httpx.ConnectTimeout, "The pdfTrans service timed out"),
    ],
)
def test_remote_connection_errors(monkeypatch, capsys, error, message):
    from pdftrans.cli.main import main

    # A bound, non-listening port can either refuse the connection or time out.
    def fail_request(self, request):
        raise error("sensitive transport details", request=request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", fail_request)
    monkeypatch.setattr(sys, "argv", ["pdftrans", "cache", "stats", "--server", "http://127.0.0.1"])
    with pytest.raises(SystemExit) as exit_info:
        main()
    assert exit_info.value.code == 2
    output = capsys.readouterr()
    assert not output.out
    assert message in output.err
    assert "sensitive" not in output.err
    assert "Traceback" not in output.err


@pytest.mark.soak
def test_local_multifile_and_partial_exit(tmp_path, backend):
    scenario, url = backend
    settings = tmp_path / "settings.toml"
    invoke(
        tmp_path, "profile", "set", "local", "--endpoint", url, "--model", "test", "-c", settings
    )
    out = tmp_path / "results"
    report = invoke(
        tmp_path,
        "run",
        PLAIN,
        tmp_path / "missing.pdf",
        PLAIN,
        "-o",
        out,
        "--mode",
        "mono",
        "--strict",
        "--no-cache",
        "-c",
        settings,
        code=1,
    )
    assert report.count("completed") == 2 and "File not found" in report
    assert {f.name for f in out.iterdir()} == {PLAIN.stem + ".mono.pdf", PLAIN.stem + "-1.mono.pdf"}
    assert scenario.calls and not list(tmp_path.rglob("state.db"))
    scenario.mode = "partial"
    report = invoke(
        tmp_path, "run", PLAIN, "-o", out, "--mode", "mono", "--no-cache", "-c", settings, code=1
    )
    assert "partial_failure" in report and (out / (PLAIN.stem + "-2.mono.pdf")).is_file()


@contextmanager
def remote_service(tmp_path, url, monkeypatch):
    config = tmp_path / "settings.toml"
    workspace = tmp_path / "queue"
    invoke(tmp_path, "profile", "set", "local", "--endpoint", url, "--model", "test", "-c", config)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = f"http://127.0.0.1:{port}"
    monkeypatch.setenv("PDFTRANS_TOKEN", "demo-member")
    process = subprocess.Popen(
        [
            *CLI,
            "serve",
            "--shared",
            "--member-token-env",
            "PDFTRANS_TOKEN",
            "--port",
            str(port),
            "--workspace",
            workspace,
            "-c",
            config,
        ],
        cwd=tmp_path,
        stdout=subprocess.DEVNULL,
    )
    try:
        with client(server) as api:
            until = time.monotonic() + 75
            while time.monotonic() < until:
                assert process.poll() is None
                try:
                    if api.get("system").raise_for_status().json()["worker"]["ready"]:
                        break
                except httpx.ConnectError:
                    pass
                time.sleep(0.1)
            else:
                raise AssertionError("Server startup timeout")
            yield server, api
    finally:
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            raise


@pytest.mark.soak
def test_cli_submit_and_download_through_authenticated_queue(tmp_path, backend, monkeypatch):
    scenario, url = backend
    with remote_service(tmp_path, url, monkeypatch) as (server, api):
        out = tmp_path / "out"
        report = invoke(
            tmp_path, "run", PLAIN, "--server", server, "-o", out, "--strict", "--no-cache"
        )
        assert url in report and "completed" in report and scenario.calls
        jobs = api.get("jobs").raise_for_status().json()
        assert len(jobs) == 1 and len(jobs[0]["manifest"]) == 2
        root = tmp_path / "queue/artifacts" / jobs[0]["id"] / "1"
        for item in jobs[0]["manifest"]:
            assert (out / (PLAIN.stem + "." + item["filename"])).read_bytes() == (
                root / item["filename"]
            ).read_bytes()
        assert "403" in invoke(tmp_path, "cache", "clear", "--server", server, code=2)


def test_invalid_remote_token_not_in_errors(tmp_path, monkeypatch):
    token = "invalid-token-value "
    monkeypatch.setenv("PDFTRANS_TOKEN", token)
    output = invoke(tmp_path, "cache", "stats", "--server", "http://127.0.0.1:7860", code=2)
    assert "Invalid PDFTRANS_TOKEN" in output
    assert token.strip() not in output


@pytest.mark.parametrize(
    "ending",
    [
        "complete",
        "disconnect",
        "resume",
        "timeout",
        "malformed",
        "invalid_status",
        "invalid_progress",
        "nan_progress",
        "unauthorized",
    ],
)
def test_remote_wait_resumes_sse_and_falls_back_to_snapshot(ending):
    import json

    from pdftrans.cli.client import _wait_for_job

    first = {"id": "a", "seq": 4, "status": "queued", "stage": "", "progress": 0}
    final = {**first, "seq": 6, "status": "completed"}
    requests = []
    seen = []

    def handle(request):
        requests.append(request.url.path)
        assert request.method == "GET"
        if request.url.path == "/jobs/a":
            return httpx.Response(200, json=final)
        assert request.headers["last-event-id"] == ("4" if len(requests) == 1 else "5")
        if ending == "unauthorized":
            return httpx.Response(401)
        event = json.dumps({**first, "seq": 5, "stage": "translate", "progress": 50})
        data = f": ping\n\ndata: {event}\n\n"
        if ending == "timeout" and len(requests) == 1:

            class Interrupted(httpx.SyncByteStream):
                def __iter__(self):
                    yield data.encode()
                    raise httpx.ReadTimeout("idle")

            return httpx.Response(
                200, headers={"Content-Type": "text/event-stream"}, stream=Interrupted()
            )
        if ending == "complete" or (ending in {"resume", "timeout"} and len(requests) == 2):
            # A proxy can replay an older snapshot, including a stale terminal state.
            data += "data: " + json.dumps({**final, "seq": 4, "status": "failed"}) + "\n\n"
            data += "data: " + json.dumps(final) + "\n\n"
        elif ending in {"invalid_status", "invalid_progress", "nan_progress", "malformed"}:
            bad = {
                "invalid_status": json.dumps({**final, "status": []}),
                "invalid_progress": json.dumps({**final, "status": "running", "progress": "bad"}),
                "nan_progress": json.dumps({**final, "progress": float("nan")}),
                "malformed": "not json",
            }
            data += "data: " + bad[ending] + "\n\n"
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=data)

    with httpx.Client(base_url="http://example.org", transport=httpx.MockTransport(handle)) as api:

        def progress(stage, percent):
            seen.append((stage, percent))

        if ending == "unauthorized":
            with pytest.raises(httpx.HTTPStatusError):
                _wait_for_job(api, "jobs/a", first, progress)
        else:
            assert _wait_for_job(api, "jobs/a", first, progress) == final
            assert seen == [("queued", 0), ("translate", 50)]
    assert requests == ["/jobs/a/events"] * (
        2 if ending in {"resume", "timeout", "disconnect"} else 1
    ) + ([] if ending in {"complete", "unauthorized", "resume", "timeout"} else ["/jobs/a"])
