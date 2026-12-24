"""All imports which can initialize BabelDOC, its cache or ONNX live behind calls."""

from pathlib import Path

_MODEL_LOADS = 0


def load_model():
    from babeldoc.docvision.doclayout import DocLayoutModel

    global _MODEL_LOADS
    model = DocLayoutModel.load_available()
    _MODEL_LOADS += 1
    return model


def model_loads() -> int:
    """Number of successful model constructions in this OS process."""
    return _MODEL_LOADS


def release_document_memory() -> None:
    """Release the process's document buffers between jobs. Keep the layout model warm."""
    import gc
    import sys

    import pymupdf

    gc.collect()
    pymupdf.TOOLS.store_shrink(100)
    if sys.platform.startswith("linux"):
        # glibc can retain a full document's worth of freed image buffers in arenas.
        import ctypes

        trim = getattr(ctypes.CDLL(None), "malloc_trim", None)
        if trim is not None:
            trim(0)


def supports_captures() -> bool:
    try:
        from importlib import import_module

        _rust_il = import_module("babeldoc._rust_il")

        return bool(_rust_il.stage_capture_enabled())
    except (AttributeError, ImportError):
        return False


def warmup() -> None:
    from babeldoc.assets.assets import warmup as initialize

    initialize()


def export_assets(directory: Path) -> Path:
    from babeldoc.assets.assets import generate_offline_assets_package, get_offline_assets_tag

    generate_offline_assets_package(directory)
    return directory / f"offline_assets_{get_offline_assets_tag()}.zip"


def import_assets(path: Path) -> None:
    import hashlib
    import zipfile

    from babeldoc.assets.assets import (
        generate_all_assets_file_list,
        get_offline_assets_tag,
        restore_offline_assets_package,
    )

    expected = f"offline_assets_{get_offline_assets_tag()}.zip"
    archive = path / expected if path.is_dir() else path
    if archive.name != expected or not archive.is_file():
        raise ValueError(f"Expected {expected}")
    # The native importer skips cached files and writes before checking hashes.
    # Preflight every expected member, even on an already-warm machine.
    try:
        with zipfile.ZipFile(archive) as bundle:
            for category, members in generate_all_assets_file_list().items():
                for item in members:
                    name = f"{category}/{item['name']}"
                    digest = hashlib.sha3_256()
                    with bundle.open(name) as stream:
                        while chunk := stream.read(1 << 20):
                            digest.update(chunk)
                    if digest.hexdigest() != item["sha3_256"]:
                        raise ValueError(f"Corrupt offline asset: {name}")
    except (KeyError, RuntimeError, zipfile.BadZipFile, EOFError) as exc:
        raise ValueError("Invalid or incomplete offline assets archive") from exc
    restore_offline_assets_package(archive)


def diagnostics(*, model=None) -> dict:
    import importlib.metadata
    import platform
    import sys

    import babeldoc
    import onnxruntime
    from babeldoc.const import CACHE_FOLDER

    packages = ("pdftrans", "BabelDOC", "pymupdf", "onnxruntime", "fastapi", "starlette")
    return {
        "python": platform.python_version(),
        "executable": sys.executable,
        "platform": platform.platform(),
        "engine_path": babeldoc.__file__,
        "versions": {p: importlib.metadata.version(p) for p in packages},
        "capture_stages": supports_captures(),
        "model_loads": model_loads(),
        "assets": str(CACHE_FOLDER),
        "available_providers": onnxruntime.get_available_providers(),
        "execution_providers": model.model.get_providers() if model is not None else None,
    }
