"""Compare full history decoding with indexed startup recovery on the same synthetic DB."""

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import psutil

from pdftrans.config.models import JobOptions
from pdftrans.storage.state_db import Job, StateDB


def measure(db_path: Path, indexed: bool) -> dict:
    import resource

    db = StateDB(db_path)
    try:
        process = psutil.Process()
        before = process.memory_info().rss
        high = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        start = time.perf_counter()
        rows = db.retained_jobs() if indexed else db.jobs()
        retained = sum(not job.expired for job in rows)
        elapsed = time.perf_counter() - start
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return {
            "retained": retained,
            "seconds": round(elapsed, 6),
            "rss_before": before,
            "rss_after": process.memory_info().rss,
            "peak_rss_increase": (peak - high) * 1024,
        }
    finally:
        db.close()


def benchmark() -> dict:
    expired, retained = 10_000, 20
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "state.db"
        db = StateDB(path)
        try:
            now = time.time()
            sample = Job(
                id="sample",
                filename="document.pdf",
                options=JobOptions(),
                profiles={},
                status="cancelled",
            )
            for i in range(expired + retained):
                job = sample.model_copy(
                    update={
                        "id": f"{i:032x}",
                        "expired": i < expired,
                        "expires_at": now + (-86400 if i < expired else 86400),
                    }
                )
                db.insert(job, "local", None, "")
        finally:
            db.close()
        result = {"expired": expired, "retained": retained}
        for mode in ("full", "indexed"):
            report = json.loads(subprocess.check_output([sys.executable, __file__, path, mode]))
            assert report["retained"] == retained
            result[mode] = report
        return result


if __name__ == "__main__":
    if sys.platform != "linux":
        raise SystemExit("Use Linux for the ru_maxrss measurement in KiB")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("mode", nargs="?", choices=["full", "indexed"], help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.mode:
        print(json.dumps(measure(args.path, args.mode == "indexed")))
    else:
        args.path.write_text(json.dumps(benchmark(), indent=2) + "\n", encoding="utf-8")
