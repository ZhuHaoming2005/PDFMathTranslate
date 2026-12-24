"""Compare populated and empty validated single-request caches with the same warm model."""

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

from pdftrans import AppConfig, DirectRunner, ProviderProfile
from pdftrans.runtime.process_tree import configure_pdf_helpers

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.mock_server import Scenario, mock_service  # noqa: E402


def benchmark():
    configure_pdf_helpers()
    parser = argparse.ArgumentParser()
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    source = ROOT / "tests/fixtures/translate.cli.text.with.figure.pdf"
    scenario = Scenario(delay=0.25)
    results = {"source": source.name, "delay_sec": scenario.delay, "jobs": []}
    with mock_service(scenario) as url, tempfile.TemporaryDirectory() as tmp:
        cache = Path(tmp) / "cache.db"
        profile = ProviderProfile(provider="deepl", endpoint=url, qps=100, concurrency=1)
        config = AppConfig(profiles={"demo": profile})
        with DirectRunner(config, cache_file=cache) as direct:
            opts = {"profile": "demo", "strict": True}
            warmup = direct.run(
                source.with_name("translate.cli.plain.text.pdf"),
                output_dir=tmp,
                options={**opts, "no_cache": True},
            )
            assert warmup.status == "completed", warmup
            for mode in ("empty", "populated", "bypass"):
                scenario.calls.clear()
                start = time.monotonic()
                result = direct.run(
                    source, output_dir=tmp, options={**opts, "no_cache": mode == "bypass"}
                )
                row = {
                    "mode": mode,
                    "elapsed": round(time.monotonic() - start, 3),
                    "requests": len(scenario.calls),
                    "hits": result.usage.cache_hits,
                    "translated": result.summary.translated,
                    "characters": result.usage.main.characters,
                }
                print(row, flush=True)
                assert result.status == "completed" and result.summary.verified, result
                results["jobs"].append(row)
            empty, populated, bypass = results["jobs"]
            assert empty["requests"] == bypass["requests"] > 0 and bypass["hits"] == 0
            assert populated["hits"] > 0 and populated["requests"] == 0
    args.report.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    benchmark()
