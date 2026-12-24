"""Remote CLI. Credentials for the service are separate from provider credentials."""

import json
import os
import re
import sys
import tempfile
import time
import uuid
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

import httpx

from pdftrans.config.models import http_base_url, valid_header_token
from pdftrans.engine.models import TERMINAL, Result
from pdftrans.storage.outputs import publish_outputs


def remote_error(exc: httpx.HTTPError) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        try:
            code = exc.response.json()["detail"]
        except (httpx.ResponseNotRead, ValueError, KeyError, TypeError, RecursionError):
            # Streaming downloads can fail before a single byte is read.
            code = ""
        if isinstance(code, str) and re.fullmatch("[a-z_]{1,64}", code):
            return f"Service returned HTTP {status} ({code})"
        return f"Service returned HTTP {status}"
    if isinstance(exc, httpx.TimeoutException):
        return "The pdfTrans service timed out. Check the queue before submitting again."
    return "Could not reach the pdfTrans service. Check --server and the network connection."


@contextmanager
def client(server: str) -> Iterator[httpx.Client]:
    root = http_base_url(server)
    token = os.getenv("PDFTRANS_TOKEN")
    if token and not valid_header_token(token):
        raise ValueError("Invalid PDFTRANS_TOKEN. Use a printable ASCII token without padding.")
    headers = {"Authorization": f"Bearer {token}"} if token else {"X-PDFTrans-Client": "cli"}
    try:
        with httpx.Client(base_url=root + "/api/v1/", headers=headers, timeout=90) as api:
            yield api
    except httpx.HTTPError as exc:
        raise ValueError(remote_error(exc)) from None
    except httpx.InvalidURL:
        raise ValueError("Invalid pdfTrans service URL") from None


def endpoint_notice(api: httpx.Client, options: dict) -> list[str]:
    defaults = api.get("system").raise_for_status().json()["defaults"]
    profiles = api.get("profiles").raise_for_status().json()
    selected = {**defaults, **options}
    name = selected.get("profile")
    if not name or name not in profiles:
        raise ValueError("Select an available server profile with --profile")
    notices = ["Sending document text to " + profiles[name]["endpoint"]]
    term = selected.get("term_profile") or name
    if selected.get("extract_terms") and term != name:
        if term not in profiles:
            raise ValueError("Choose a configured term profile")
        notices.append("Sending terms to " + profiles[term]["endpoint"])
    return notices


def run_remote(
    api: httpx.Client,
    source: Path,
    options: dict,
    output: Path,
    glossary: Path | None,
    batch_id: str,
    progress,
) -> Result:
    with ExitStack() as stack:
        files = {"file": (source.name, stack.enter_context(source.open("rb")), "application/pdf")}
        if glossary:
            files["glossary"] = (
                glossary.name,
                stack.enter_context(glossary.open("rb")),
                "text/csv",
            )
        job = (
            api.post(
                "jobs",
                files=files,
                data={"options": json.dumps(options), "batch_id": batch_id},
                headers={"Idempotency-Key": uuid.uuid4().hex},
            )
            .raise_for_status()
            .json()
        )
    path = f"jobs/{job['id']}"
    try:
        while job["status"] not in TERMINAL:
            progress(job["stage"] or job["status"], job["progress"])
            time.sleep(0.4)
            job = api.get(path).raise_for_status().json()
    except KeyboardInterrupt:
        try:
            api.post(f"{path}/cancel").raise_for_status()
        except httpx.HTTPError as exc:
            print(
                f"Cancellation not confirmed for job {job['id']}. {remote_error(exc)}",
                file=sys.stderr,
            )
        raise
    output.mkdir(parents=True, exist_ok=True)
    result = Result.model_validate(
        {k: v for k, v in job.items() if k in Result.model_fields}
        | {"status": "failed" if job["status"] == "interrupted" else job["status"]}
    )
    if result.status != "completed":
        return result
    files_to_publish = []
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        for item in result.manifest:
            staged = Path(tmp) / item.kind
            with (
                api.stream("GET", f"{path}/artifacts/{item.kind}") as response,
                staged.open("wb") as stream,
            ):
                response.raise_for_status()
                for chunk in response.iter_bytes():
                    stream.write(chunk)
            files_to_publish.append((item, staged))
        result.manifest = publish_outputs(files_to_publish, output, source.stem)
    return result
