"""Resolve the public wheel metadata against binary distributions. This does not run them."""

import argparse
import json
import os
import re
import subprocess
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLATFORMS = [
    ("x86_64-pc-windows-msvc", None),
    ("x86_64-manylinux_2_36", None),
    ("aarch64-manylinux_2_36", None),
    ("aarch64-apple-darwin", "14.0"),
    ("aarch64-apple-darwin", "15.0"),
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    lock: dict[str, set[str]] = {}
    for dependency in tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]:
        lock.setdefault(dependency["name"], set()).add(dependency["version"])
    rows = []
    with tempfile.TemporaryDirectory() as target:
        for python in ("3.12", "3.13", "3.14.11"):
            for platform, mac in PLATFORMS:
                env = os.environ.copy()
                if mac:
                    env["MACOSX_DEPLOYMENT_TARGET"] = mac
                command = [
                    "uv",
                    "pip",
                    "install",
                    "--no-config",
                    "--dry-run",
                    "--no-color",
                    "--target",
                    target,
                    "--python-platform",
                    platform,
                    "--python-version",
                    python,
                    "--only-binary=:all:",
                    args.wheel.resolve(),
                ]
                check = subprocess.run(command, env=env, cwd=target, capture_output=True, text=True)
                if check.returncode:
                    raise RuntimeError(check.stderr)
                packages = dict(
                    re.findall(r"^\s*\+ ([\w-]+)==([^ \n]+)", check.stderr, re.MULTILINE)
                )
                assert packages["babeldoc"] == "0.8.2" and "onnxruntime-directml" not in packages
                assert packages["opencv-python-headless"] == (
                    "5.0.0.93" if mac == "14.0" else "5.1.0.95"
                )
                errors = {k: v for k, v in packages.items() if v not in lock.get(k, set())}
                row = {
                    "python": python,
                    "platform": platform,
                    "macos": mac,
                    "packages": len(packages),
                    "onnxruntime": packages["onnxruntime"],
                    "opencv": packages["opencv-python-headless"],
                    "differences": errors,
                }
                rows.append(row)
                print(row, flush=True)
        if args.report:
            args.report.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
        assert all(not r["differences"] for r in rows), (
            "Public metadata resolved outside the tested lock"
        )


if __name__ == "__main__":
    main()
