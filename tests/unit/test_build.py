"""Check package integrity and portable archive structure without downloading binaries."""

import hashlib
import json
import zipfile
from importlib.metadata import version
from types import SimpleNamespace

import pytest
from scripts import windows_portable
from scripts.build_hook import WebAssetsHook


@pytest.mark.parametrize("target", ["sdist", "wheel"])
def test_missing_or_changed_static_asset_is_detected(tmp_path, target):
    builder = SimpleNamespace(root=str(tmp_path), target_name=target)
    WebAssetsHook.initialize(builder, "editable", {})
    with pytest.raises(RuntimeError, match="Missing web resources"):
        WebAssetsHook.initialize(builder, "standard", {})
    static = tmp_path / "src/pdftrans/server/static"
    expected = {}
    for name in (
        "index.html",
        "THIRD_PARTY_LICENSES.md",
        "mark.svg",
        "assets/index-main.js",
        "assets/index-main.css",
        "assets/Reader-pdf.js",
        "assets/pdf.worker.min.mjs",
        "pdfjs/LICENSE",
        "pdfjs/cmaps/fixture-1.bcmap",
        "pdfjs/cmaps/fixture-2.bcmap",
        "pdfjs/standard_fonts/fixture.ttf",
        "pdfjs/wasm/decode.wasm",
        "pdfjs/iccs/profile.icc",
    ):
        file = static / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(name.encode())
        expected[name] = hashlib.sha256(name.encode()).hexdigest()
    (static / "static-files.json").write_text(json.dumps(expected), encoding="utf-8")
    WebAssetsHook.initialize(builder, "standard", {})
    removed = static / "pdfjs/cmaps/fixture-1.bcmap"
    removed.unlink()
    with pytest.raises(RuntimeError, match="Changed or missing"):
        WebAssetsHook.initialize(builder, "standard", {})
    removed.write_bytes(b"damaged")
    with pytest.raises(RuntimeError, match="Changed or missing"):
        WebAssetsHook.initialize(builder, "standard", {})


def test_windows_archive_name_matches_its_root_and_release_version(tmp_path, monkeypatch):
    monkeypatch.setattr(windows_portable, "embed_runtime", lambda *_: None)
    monkeypatch.setattr(windows_portable, "install_packages", lambda *_: None)

    def launchers(folder):
        for action in ("Start", "Stop"):
            (folder / f"{action} pdfTrans.exe").write_bytes(b"MZ")

    monkeypatch.setattr(windows_portable, "build_launchers", launchers)
    archive = windows_portable.build(tmp_path, None)
    expected = f"pdftrans-{version('pdftrans')}-win-x64"
    assert archive == tmp_path / f"{expected}.zip"
    assert list(tmp_path.iterdir()) == [archive]
    with zipfile.ZipFile(archive) as package:
        assert all(name.startswith(expected + "/") for name in package.namelist())
        assert not any(
            "/measurements/" in name or name.endswith(".vbs") for name in package.namelist()
        )
        assert b"](docs/measurements/" not in package.read(f"{expected}/README.md")
        assert b"](measurements/" not in package.read(f"{expected}/docs/validation.md")
        for member in (
            "runtime/launcher.pyw",
            "pdftrans.cmd",
            "Start pdfTrans.exe",
            "Stop pdfTrans.exe",
            "tests/fixtures/academic.pdf",
            "tests/fixtures/terms.csv",
            "docs/deployment.md",
        ):
            assert package.read(f"{expected}/{member}")


@pytest.mark.parametrize("machine, subsystem", [(0x8664, 3), (0x14C, 2), (0x8664, 2)])
def test_windows_gui_subsystem_and_architecture(tmp_path, machine, subsystem):
    import struct

    data = bytearray(256)
    struct.pack_into("<I", data, 60, 80)
    struct.pack_into("<4sH", data, 80, b"PE\0\0", machine)
    struct.pack_into("<H", data, 80 + 24 + 68, subsystem)
    path = tmp_path / "launcher.exe"
    path.write_bytes(data)
    if (machine, subsystem) == (0x8664, 2):
        windows_portable.verify_launcher(path)
    else:
        with pytest.raises(ValueError, match="x64 GUI"):
            windows_portable.verify_launcher(path)
