"""Verify direct + sdist wheels and independent installs with no Node executable on PATH."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "pdftrans/server/static/"
UV = shutil.which("uv")


def package_files(package: Path) -> dict[str, bytes]:
    """Compare runtime files across the source, both wheels and actual installations."""
    return {
        p.relative_to(package.parent).as_posix(): hashlib.sha256(p.read_bytes()).digest()
        for p in package.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts and p.suffix not in {".pyc", ".pyo"}
    }


def check_contents(label: Path, wanted: dict[str, bytes], actual: dict[str, bytes]) -> None:
    if actual != wanted:
        changed = sorted(key for key in actual.keys() & wanted.keys() if actual[key] != wanted[key])
        raise AssertionError(
            f"{label}: missing {sorted(wanted.keys() - actual.keys())}, "
            f"unexpected {sorted(actual.keys() - wanted.keys())}, changed {changed}"
        )


def runtime_files() -> dict[str, bytes]:
    files = package_files(ROOT / "src/pdftrans")
    assert "pdftrans/py.typed" in files
    assert PREFIX + "index.html" in files, "Build the UI with npm ci and npm run build first"
    assert any("pdf.worker" in k and k.endswith(".mjs") for k in files)
    for folder in ("cmaps", "standard_fonts", "wasm", "iccs"):
        assert any(k.startswith(PREFIX + f"pdfjs/{folder}/") for k in files), folder
    return files


def verify_wheel(wheel: Path, wanted: dict[str, bytes]):
    with zipfile.ZipFile(wheel) as package:
        names = package.namelist()
        assert len(set(names)) == len(names), f"Duplicate ZIP entries in {wheel}"
        actual = {
            name: hashlib.sha256(package.read(name)).digest()
            for name in names
            if name.startswith("pdftrans/") and not name.endswith("/")
        }
        check_contents(wheel, wanted, actual)
        assert not any("node_modules" in name for name in names)
        print(wheel, len(actual), "runtime files verified")


def run(*args, env=None, **kwargs):
    return subprocess.run(args, check=True, env=env, **kwargs)


def exercise(
    wheel: Path,
    folder: Path,
    env: dict,
    locked: dict[str, set[str]],
    wanted: dict[str, bytes],
    *,
    doctor: bool,
) -> dict:
    run(UV, "venv", "--python", sys.executable, folder, env=env)
    scripts = folder / ("Scripts" if sys.platform == "win32" else "bin")
    python = scripts / ("python.exe" if sys.platform == "win32" else "python")
    cli = scripts / ("pdftrans.exe" if sys.platform == "win32" else "pdftrans")
    run(
        UV,
        "pip",
        "install",
        "--no-config",
        "--python",
        python,
        "--only-binary",
        ":all:",
        wheel,
        env=env,
        cwd=folder,
    )
    run(UV, "pip", "check", "--python", python, env=env)
    with tempfile.TemporaryDirectory() as blank:
        empty = {
            **env,
            "HOME": blank,
            "USERPROFILE": blank,
            "APPDATA": blank,
            "LOCALAPPDATA": blank,
            "XDG_DATA_HOME": blank,
            "XDG_CACHE_HOME": blank,
            "XDG_CONFIG_HOME": blank,
        }
        run(cli, "--help", env=empty, cwd=blank, stdout=subprocess.DEVNULL)
        assert not list(Path(blank).iterdir()), "CLI help modified the user directory"
        probe = run(
            python,
            "-c",
            "import pdftrans,sys,pathlib,json; assert 'babeldoc' not in sys.modules; "
            "path = pathlib.Path(pdftrans.__file__); assert path.is_relative_to(sys.prefix); "
            "print(json.dumps(str(path.parent)))",
            cwd=blank,
            env=empty,
            capture_output=True,
        )
        package = Path(json.loads(probe.stdout))
        check_contents(package, wanted, package_files(package))
        assert not list(Path(blank).iterdir()), "Import modified the user directory"
        run(cli, "profile", "list", env=empty, cwd=blank)
    packages = json.loads(
        run(
            UV, "pip", "list", "--python", python, "--format", "json", env=env, capture_output=True
        ).stdout
    )
    diff = {
        p["name"]: p["version"]
        for p in packages
        if p["version"] not in locked.get(p["name"], set())
    }
    size = sum(
        f.stat().st_size for f in folder.rglob("*") if f.is_file() and "__pycache__" not in f.parts
    )
    info = {
        "wheel": wheel.name,
        "verified_runtime_files": len(wanted),
        "packages": len(packages),
        "venv_bytes_without_pyc": size,
        "lock_differences": diff,
    }
    print(json.dumps(info))
    assert not diff, diff
    info["versions"] = {p["name"]: p["version"] for p in packages}
    if doctor:
        data = json.loads(run(cli, "doctor", env=env, cwd=folder, capture_output=True).stdout)
        assert Path(data["engine_path"]).is_relative_to(folder)
        assert data["versions"]["BabelDOC"] == "0.8.2" and data["capture_stages"]
        assert data["execution_providers"] and data["model_loads"] == 1
        info["doctor"] = data
    return info


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    parser.add_argument(
        "--install", type=Path, help="Fresh environment parent, outside the source tree"
    )
    parser.add_argument(
        "--doctor", action="store_true", help="Load the model in each installed environment"
    )
    parser.add_argument(
        "--report", type=Path, help="Write the static asset and installation checks as JSON"
    )
    args = parser.parse_args()
    if args.doctor and not args.install:
        parser.error("--doctor requires --install and prewarmed model assets")
    assert UV is not None
    wanted = runtime_files()
    out = args.out.resolve()
    out.mkdir(exist_ok=True, parents=True)
    meta = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    report = {
        "static_files": sum(name.startswith(PREFIX) for name in wanted),
        "declared_dependencies": len(meta["dependencies"]),
    }
    name = f"{meta['name']}-{meta['version']}"
    wheel = out / f"{name}-py3-none-any.whl"
    sdist = out / f"{name}.tar.gz"
    rebuilt = out / "rebuilt" / wheel.name
    locked: dict[str, set[str]] = {}
    for package in tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]:
        locked.setdefault(package["name"], set()).add(package["version"])
    with tempfile.TemporaryDirectory() as blank:
        env = {**os.environ, "PATH": blank}
        if sys.platform == "win32":
            env["PATH"] += os.pathsep + os.environ["SYSTEMROOT"] + "\\System32"
        assert shutil.which("node", path=env["PATH"]) is None
        for kind in ("--wheel", "--sdist"):
            run(UV, "build", kind, "--python", sys.executable, "-o", out, ROOT, env=env)
        with tarfile.open(sdist) as archive:
            names = set(archive.getnames())
            assert not any("node_modules/" in member for member in names)
            assert not any(member.endswith(".log") for member in names)
            assert all(f"{name}/src/{file}" in names for file in wanted)
            for required in (
                "scripts/build_hook.py",
                "scripts/windows/launcher.pyw",
                "scripts/windows/launcher.c",
                "docs/api.md",
                "docs/config.example.toml",
                "web/index.html",
                "web/package-lock.json",
                "web/vite.config.ts",
                "web/playwright.config.ts",
                "web/e2e/portable.mjs",
                "web/src/main.tsx",
                "web/public/mark.svg",
                "uv.lock",
            ):
                assert f"{name}/{required}" in names, required
            assert (
                len(
                    [file for file in names if "/tests/fixtures/" in file and file.endswith(".pdf")]
                )
                >= 7
            )
        run(
            UV, "build", "--wheel", "--python", sys.executable, "-o", rebuilt.parent, sdist, env=env
        )
        for artifact in (wheel, rebuilt):
            verify_wheel(artifact, wanted)
            kind = "direct" if artifact == wheel else "rebuilt"
            if args.install:
                report[kind] = exercise(
                    artifact,
                    args.install.resolve() / kind,
                    env,
                    locked,
                    wanted,
                    doctor=args.doctor,
                )
        assert wheel.read_bytes() == rebuilt.read_bytes(), "Wheel rebuild was not reproducible"
    if args.report:
        args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
