"""Build a Windows x64 ZIP from a verified CPython distribution, locked wheels and the SPA."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import tomllib
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON = "3.14.11"
EMBED = f"python-{PYTHON}-embed-amd64.zip"
SHA256 = "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"


def build_launchers(folder: Path) -> None:
    source = ROOT / "scripts/windows/launcher.c"
    for label in ("Start", "Stop"):
        output = folder / f"{label} pdfTrans.exe"
        flags = ["-DSTOP_SERVER"] if label == "Stop" else []
        if sys.platform == "win32":
            # A Visual Studio developer shell may have MSVC without LLVM.
            cmd = [
                "clang-cl" if shutil.which("clang-cl") else "cl.exe",
                "/O1",
                "/MT",
                *flags,
                str(source),
                "/link",
                "/SUBSYSTEM:WINDOWS",
                "/MACHINE:X64",
                "user32.lib",
                f"/OUT:{output}",
            ]
        else:
            cmd = [
                "zig",
                "build-exe",
                "-target",
                "x86_64-windows-gnu",
                "-O",
                "ReleaseSmall",
                "-lc",
                "-luser32",
                "--subsystem",
                "windows",
                f"-femit-bin={output}",
                "-cflags",
                *flags,
                "--",
                str(source),
            ]
        subprocess.run(cmd, cwd=folder.parent, check=True)
        verify_launcher(output)


def verify_launcher(path: Path) -> None:
    # A console binary can launch pythonw correctly but still flash a window.
    data = path.read_bytes()
    pe = struct.unpack_from("<I", data, 60)[0]
    signature, machine = struct.unpack_from("<4sH", data, pe)
    subsystem = struct.unpack_from("<H", data, pe + 24 + 68)[0]
    if signature != b"PE\0\0" or machine != 0x8664 or subsystem != 2:
        raise ValueError(f"Expected a Windows x64 GUI executable: {path.name}")


def copy_docs(folder: Path) -> None:
    docs = folder / "docs"
    shutil.copytree(ROOT / "docs", docs, ignore=shutil.ignore_patterns("measurements"))
    revision = os.environ.get("GITHUB_SHA", "work")
    base = f"https://github.com/ZhuHaoming2005/PDFMathTranslate/blob/{revision}/docs/measurements/"
    for path in [folder / "README.md", *docs.rglob("*.md")]:
        text = path.read_text(encoding="utf-8")
        relative = "docs/measurements/" if path.parent == folder else "measurements/"
        path.write_text(text.replace("](" + relative, "](" + base), encoding="utf-8")


def embed_runtime(runtime: Path, archive: Path | None):
    if archive is None:
        url = f"https://www.python.org/ftp/python/{PYTHON}/{EMBED}"
        with urllib.request.urlopen(url, timeout=90) as response:
            data = response.read()
    else:
        data = archive.read_bytes()
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise ValueError("Unexpected digest for " + EMBED)
    with zipfile.ZipFile(io.BytesIO(data)) as embedded:
        embedded.extractall(runtime)
    (runtime / "python314._pth").write_text(
        "python314.zip\n.\nLib\\site-packages\nimport site\n", encoding="ascii", newline="\r\n"
    )


def install_packages(destination: Path, wheel: Path, tmp: Path):
    requirements = tmp / "requirements.txt"
    subprocess.run(
        [
            "uv",
            "export",
            "--locked",
            "--no-dev",
            "--no-emit-project",
            "--output-file",
            requirements,
            "--quiet",
        ],
        cwd=ROOT,
        check=True,
    )
    subprocess.run(
        [
            "uv",
            "pip",
            "install",
            "--target",
            destination,
            "--python-version",
            PYTHON,
            "--python-platform",
            "x86_64-pc-windows-msvc",
            "--only-binary=:all:",
            "--require-hashes",
            "-r",
            requirements,
        ],
        cwd=ROOT,
        check=True,
    )
    with zipfile.ZipFile(wheel) as package:
        if "pdftrans/server/static/index.html" not in package.namelist():
            raise ValueError("Build a complete wheel with scripts/check_dist.py first")
        package.extractall(destination)
    required = ["babeldoc/_rust_il.pyd", "onnxruntime/capi/onnxruntime.dll", "pdftrans/__main__.py"]
    for file in required:
        if not (destination / file).is_file():
            raise ValueError(f"Missing required file {file}")
    if any(destination.glob("onnxruntime_directml*")):
        raise ValueError("Expected CPU runtime")
    static = destination / "pdftrans/server/static"
    manifest = json.loads((static / "static-files.json").read_text(encoding="utf-8"))
    for name, digest in manifest.items():
        if hashlib.sha256((static / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"Invalid web asset {name}")


def build(out: Path, embed: Path | None) -> Path:
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]
    wheel = out / f"pdftrans-{version}-py3-none-any.whl"
    with tempfile.TemporaryDirectory(dir=out) as directory:
        tmp = Path(directory)
        folder = tmp / f"pdftrans-{version}-win-x64"
        runtime = folder / "runtime"
        runtime.mkdir(parents=True)
        embed_runtime(runtime, embed)
        install_packages(runtime / "Lib/site-packages", wheel, tmp)
        shutil.copyfile(ROOT / "scripts/windows/launcher.pyw", runtime / "launcher.pyw")
        for file in ("LICENSE", "README.md"):
            shutil.copyfile(ROOT / file, folder / file)
        copy_docs(folder)
        examples = folder / "tests/fixtures"
        examples.mkdir(parents=True)
        for sample in ("academic.pdf", "styles.pdf", "terms.csv"):
            shutil.copyfile(ROOT / "tests/fixtures" / sample, examples / sample)
        build_launchers(folder)
        (folder / "pdftrans.cmd").write_text(
            '@echo off\n"%~dp0runtime\\python.exe" -m pdftrans %*\nexit /b %errorlevel%\n',
            encoding="ascii",
            newline="\r\n",
        )
        package = tmp / f"{folder.name}.zip"
        with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as target:
            for f in sorted(folder.rglob("*")):
                if f.is_file() and "__pycache__" not in f.parts:
                    target.write(f, f.relative_to(tmp).as_posix())
        with zipfile.ZipFile(package) as z:
            if corrupt := z.testzip():
                raise RuntimeError(f"Damaged file in ZIP {corrupt}")
        target_path = out / package.name
        package.replace(target_path)
        return target_path


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    parser.add_argument("--embed", type=Path, help="Existing verified embeddable ZIP")
    args = parser.parse_args()
    artifact = build(args.out.resolve(), args.embed)
    print(artifact, artifact.stat().st_size, "bytes")
