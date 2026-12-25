"""Measure ten real documents through the minimal native runner with one injected model."""

import argparse
import contextlib
import json
import multiprocessing as mp
import shutil
import sys
import tempfile
import time
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.mock_server import Scenario, mock_service  # noqa: E402


def worker(link, url, working: Path):
    from pdftrans.engine.babeldoc._baseline import run
    from pdftrans.engine.babeldoc.assets import load_model, model_loads
    from pdftrans.runtime.process_tree import configure_pdf_helpers

    configure_pdf_helpers(worker=True)
    model = load_model()
    link.send(model_loads())
    import pymupdf

    while (source := link.recv()) is not None:
        work = working / "work"
        output = working / "output"
        work.mkdir()
        output.mkdir()
        result = run(source, url, output, model=model, work=work)
        with pymupdf.open(result.mono_pdf_path) as doc:
            count = doc.page_count
            translated = any("译" in page.get_text() for page in doc)
        with pymupdf.open(result.dual_pdf_path) as doc:
            assert doc.page_count == count and translated
        shutil.rmtree(work)
        shutil.rmtree(output)
        link.send((model_loads(), count))


def memory(process):
    total = 0
    for child in [process, *process.children(recursive=True)]:
        with contextlib.suppress(psutil.NoSuchProcess):
            total += child.memory_info().rss
    return total


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    files = sorted(args.directory.resolve().glob("*.pdf"))
    assert len(files) == 10
    scenario = Scenario(delay=0.025)
    context = mp.get_context("spawn")
    with tempfile.TemporaryDirectory() as temp, mock_service(scenario) as url:
        working = Path(temp)
        parent, child = context.Pipe()
        process = context.Process(target=worker, args=(child, url, working))
        start = time.monotonic()
        process.start()
        child.close()
        try:
            proc = psutil.Process(process.pid)
            assert parent.poll(90) and parent.recv() == 1
            report = {
                "startup": round(time.monotonic() - start, 3),
                "idle_rss": memory(proc),
                "jobs": [],
            }
            for file in files:
                scenario.calls.clear()
                peak = disk = 0
                start = time.monotonic()
                parent.send(file)
                while not parent.poll(0.05):
                    if time.monotonic() - start > 300:
                        raise TimeoutError(str(file))
                    peak = max(peak, memory(proc))
                    try:
                        size = sum(f.stat().st_size for f in working.rglob("*") if f.is_file())
                        disk = max(disk, size)
                    except FileNotFoundError:
                        pass
                loads, pages = parent.recv()
                assert loads == 1 and not list(working.iterdir())
                row = {
                    "file": file.name,
                    "elapsed": round(time.monotonic() - start, 3),
                    "peak_rss": peak,
                    "idle_rss": memory(proc),
                    "peak_temp": disk,
                    "pages": pages,
                    "mock_calls": len(scenario.calls),
                }
                report["model_loads"] = loads
                report["jobs"].append(row)
                args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
                print(row, flush=True)
            parent.send(None)
            process.join(30)
            assert process.exitcode == 0
        finally:
            if process.is_alive():
                process.kill()
                process.join()
            parent.close()


if __name__ == "__main__":
    main()
