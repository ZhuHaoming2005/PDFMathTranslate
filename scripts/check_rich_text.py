"""Translate the same five styled phrases through every adapter, using loopback only."""

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

import pymupdf

from pdftrans import AppConfig, DirectRunner, ProviderProfile
from pdftrans.runtime.process_tree import configure_pdf_helpers
from pdftrans.translators.registry import ADAPTERS

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.fixtures.rich_text import localize_styles, verify_localized  # noqa: E402
from tests.mock_server import Scenario, mock_service  # noqa: E402


class _RichTextService(Scenario):
    provider = ""

    def respond(self, payload):
        if self.provider in {"azure_mt", "bing", "google", "tencent_mt"}:
            self.calls.append(("mt", 200))
            if self.provider == "google":
                text = self.translate(payload["q"])
                return 200, {"data": {"translations": [{"translatedText": text}]}}
            if self.provider == "tencent_mt":
                text = self.translate(payload["SourceText"])
                return 200, {"Response": {"TargetText": text}}
            text = self.translate(payload[0]["Text"])
            return 200, [{"translations": [{"text": text}]}]
        status, response = super().respond(payload)
        if self.provider == "anthropic":
            text = response["choices"][0]["message"]["content"]
            return status, {"content": [{"type": "text", "text": text}], "stop_reason": "end_turn"}
        return status, response


def check():
    configure_pdf_helpers()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    source = ROOT / "tests/fixtures/styles.pdf"
    service = _RichTextService()
    service.translate = localize_styles
    os.environ["PDFTRANS_FIXTURE_KEY"] = "example:fake"
    rows = []
    with mock_service(service) as url, tempfile.TemporaryDirectory() as tmp:
        profiles = {
            name: ProviderProfile(
                provider=name,
                model="demo",
                endpoint=url,
                api_key_env="PDFTRANS_FIXTURE_KEY",
                qps=100,
            )
            for name in ADAPTERS
        }
        folder = Path(tmp)
        config = AppConfig(profiles=profiles)
        with DirectRunner(config, cache_file=folder / "cache.db", release_memory=True) as runner:
            for name in profiles:
                service.provider = name
                service.calls.clear()
                result = runner.run(
                    source,
                    output_dir=folder / name,
                    options={"profile": name, "strict": True, "output": "mono", "no_cache": True},
                )
                assert result.status == "completed" and not result.warnings, (name, result)
                assert result.summary.verified and result.summary.translated == 7
                assert len(result.manifest) == 1
                calls = result.usage.main.calls + result.usage.fallback.calls
                assert calls == len(service.calls) > 0
                with pymupdf.open(folder / name / result.manifest[0].filename) as pdf:
                    assert len(pdf) == 1
                    phrases = verify_localized(pdf[0])
                row = {
                    "provider": name,
                    "mock_calls": calls,
                    "translated": result.summary.translated,
                    "styled_phrases": phrases,
                }
                print(row, flush=True)
                rows.append(row)
        assert not list(folder.rglob(".pdftrans-*"))
    args.report.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    check()
