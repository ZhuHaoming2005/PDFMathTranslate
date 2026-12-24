"""Measure cold CLI latency, inclusive RSS and elapsed import time against a local provider."""

import argparse
import json
import math
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.mock_server import Scenario, mock_service  # noqa: E402


def measure(args, out, log):
    start = time.monotonic()
    peak = 0
    with (
        log.open("wb") as stream,
        subprocess.Popen(args, stdout=stream, stderr=stream, cwd=out) as child,
    ):
        process = psutil.Process(child.pid)
        while child.poll() is None:
            try:
                rss = 0
                for sub in [process, *process.children(recursive=True)]:
                    try:
                        rss += sub.memory_info().rss
                    except psutil.NoSuchProcess:
                        pass
                peak = max(peak, rss)
            except psutil.NoSuchProcess:
                pass
            if time.monotonic() - start > 180:
                child.kill()
                raise TimeoutError(str(log))
            time.sleep(0.05)
        elapsed = time.monotonic() - start
        if child.returncode != 0:
            raise RuntimeError(f"Failed process, see {log}")
    return {"elapsed": round(elapsed, 4), "peak_rss": peak}


def benchmark():
    parser = argparse.ArgumentParser()
    parser.add_argument("report", type=Path)
    parser.add_argument("--repeats", type=int, default=30)
    parser.add_argument(
        "--legacy-command",
        type=Path,
        help="Optional JSON argv with {url}, {source}, {output} placeholders",
    )
    parser.add_argument("--legacy-python", type=Path)
    args = parser.parse_args()
    scenario = Scenario(delay=0.025)
    report = {"runs": [], "imports": {}}
    report_file = args.report.resolve()
    report_file.parent.mkdir(exist_ok=True, parents=True)
    with (
        mock_service(scenario) as url,
        tempfile.TemporaryDirectory(dir=report_file.parent) as directory,
    ):
        out = Path(directory)
        source = ROOT / "tests/fixtures/translate.cli.plain.text.pdf"
        config = out / "config.toml"
        config.write_text(
            f'[defaults]\nprofile="bench"\n[profiles.bench]\nendpoint="{url}"\nmodel="test"\nqps=10\n'
        )
        commands = {
            "minimal": [
                sys.executable,
                "-m",
                "pdftrans.engine.babeldoc._baseline",
                str(source),
                url,
                str(out),
            ],
            "v3": [
                sys.executable,
                "-m",
                "pdftrans",
                "run",
                str(source),
                "-o",
                str(out),
                "--no-cache",
                "-c",
                str(config),
            ],
        }
        modules = {
            "minimal": (sys.executable, "pdftrans.engine.babeldoc._baseline"),
            "v3": (sys.executable, "pdftrans"),
            "v3_cli": (sys.executable, "pdftrans.cli.main"),
            "v3_sdk": (sys.executable, "pdftrans.sdk"),
        }
        if args.legacy_command and args.legacy_python:
            commands["v2"] = [
                arg.format(source=source, url=url, output=out)
                for arg in json.loads(args.legacy_command.read_text())
            ]
            modules["v2"] = (str(args.legacy_python), "pdf2zh_next")
        for name, (exe, module) in modules.items():
            timings = []
            for _ in range(max(5, args.repeats)):
                proc = subprocess.check_output(
                    [
                        exe,
                        "-c",
                        f"import time;t=time.perf_counter();import {module};print(time.perf_counter()-t)",
                    ],
                    cwd=out,
                )
                timings.append(round(float(proc.splitlines()[-1]), 6))
            report["imports"][name] = timings
        report_file.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        if args.repeats == 0:
            return
        for i in range(args.repeats):
            order = list(commands)
            shift = i % len(order)
            for name in order[shift:] + order[:shift]:
                scenario.calls.clear()
                row = measure(commands[name], out, report_file.with_suffix(f".{name}.log"))
                if len(list(out.glob("*.pdf"))) < 2 or not scenario.calls:
                    raise RuntimeError(f"{name} did not translate")
                for path in out.glob("*.pdf"):
                    path.unlink()
                row.update(name=name, calls=len(scenario.calls))
                report["runs"].append(row)
                report_file.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
                print(i, name, row, flush=True)
        for name in commands:
            runs = sorted(r["elapsed"] for r in report["runs"] if r["name"] == name)
            print(
                name,
                "median",
                statistics.median(runs),
                "p95",
                runs[math.ceil(0.95 * len(runs)) - 1],
            )


if __name__ == "__main__":
    benchmark()
