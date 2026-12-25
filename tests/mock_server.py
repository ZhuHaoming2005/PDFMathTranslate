"""Deterministic loopback-only OpenAI and DeepL test double, with per-request billing."""

from __future__ import annotations

import json
import re
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def translated(text: str) -> str:
    return "译文 " + text


class Scenario:
    def __init__(self, mode: str = "success", delay: float = 0.0):
        self.mode = mode
        self.delay = delay
        self.translate = translated
        self.calls: list[tuple[str, int]] = []
        self.prompts: list[str] = []
        self.started = threading.Event()
        self.release = threading.Event()

    def respond(self, payload):
        if "text" in payload:
            self.calls.append(("mt", 200))
            original = payload["text"][0]
            if self.delay:
                time.sleep(self.delay)
            return 200, {
                "translations": [
                    {"text": self.translate(original), "billed_characters": len(original)}
                ]
            }
        prompt = payload["messages"][-1]["content"]
        self.prompts.append(prompt)
        kind, text, status = self._completion(prompt)
        if self.mode == "401":
            status = 401
        if self.mode == "429":
            status = 429
        self.calls.append((kind, status))
        self.started.set()
        if self.mode == "blocked":
            self.release.wait(60)
        if self.delay:
            time.sleep(self.delay)
        data = {
            "id": "local-test",
            "model": "local",
            "object": "chat.completion",
            "created": 1,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": text},
                }
            ],
            "usage": {
                "prompt_tokens": 7,
                "completion_tokens": 3,
                "total_tokens": 10,
                "prompt_tokens_details": {"cached_tokens": 2},
            },
        }
        if status != 200:
            data["error"] = {"message": "mock failure", "code": str(status)}
        return status, data

    def _batch(self, prompt):
        inputs = json.loads(prompt.rsplit("## Here is the input:", 1)[-1])
        outputs = [{"id": row["id"], "output": self.translate(row["input"])} for row in inputs]
        if self.mode in {"missing_tag", "strip_styles"}:
            for row in outputs:
                row["output"] = re.sub(r"</?style[^>]*>", "", row["output"])
        if self.mode == "one_missing_tag" and len(outputs) > 1:
            for row in outputs:
                if "<style" in row["output"]:
                    row["output"] = re.sub(r"</?style[^>]*>", "", row["output"])
                    break
        if self.mode == "short":
            outputs = [{**row, "output": "x"} for row in outputs]
        return {
            "invalid": "{",
            "malformed": '{"bad":1}',
            "partial": "{}",
            "all_failed": "{}",
        }.get(self.mode, json.dumps(outputs, ensure_ascii=False))

    def _completion(self, prompt):
        status = 200
        if "terminologist" in prompt:
            kind = "term"
            text = {
                "term_invalid": "broken",
                "term_malformed": '[{"wrong":1}]',
                "term_valid": '[{"src":"Essay","tgt":"文章"}]',
            }.get(self.mode, "[]")
            if self.mode == "term_401":
                status = 401
        elif "## Here is the input:" in prompt:
            kind = "batch"
            text = self._batch(prompt)
        else:
            kind = "single"
            source = prompt.rsplit("Now translate the following text:", 1)[-1].strip()
            if self.mode == "all_failed" or (self.mode == "partial" and len(source) > 150):
                status = 503
            text = self.translate(source)
            if self.mode == "strip_styles":
                text = re.sub(r"</?style[^>]*>", "", text)
        return kind, text, status


@contextmanager
def mock_service(scenario: Scenario):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            status, reply = scenario.respond(body)
            raw = json.dumps(reply, ensure_ascii=False).encode()
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                if status == 429:
                    self.send_header("Retry-After", "20")
                self.end_headers()
                self.wfile.write(raw)
            except (ConnectionError, OSError):
                pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1"
        finally:
            scenario.release.set()
            server.shutdown()
            thread.join()
