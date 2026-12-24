"""Fail at build time if a release would ship with an incomplete offline interface."""

import hashlib
import json
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class WebAssetsHook(BuildHookInterface):
    def initialize(self, version: str, build_data: dict) -> None:
        if version == "editable" or self.target_name not in {"sdist", "wheel"}:
            return
        static = Path(self.root) / "src/pdftrans/server/static"
        required = [
            "index.html",
            "static-files.json",
            "THIRD_PARTY_LICENSES.md",
            "mark.svg",
            "assets/index-*.js",
            "assets/index-*.css",
            "assets/Reader-*.js",
            "assets/pdf.worker*.mjs",
            "pdfjs/LICENSE",
            "pdfjs/cmaps/*.bcmap",
            "pdfjs/standard_fonts/*.ttf",
            "pdfjs/wasm/*.wasm",
            "pdfjs/iccs/*.icc",
        ]
        missing = [
            name
            for name in required
            if not any(p.is_file() and p.stat().st_size for p in static.glob(name))
        ]
        if missing:
            raise RuntimeError(
                f"Missing web resources ({', '.join(missing)}). "
                "Run npm ci and npm run build in web/ before building the distribution."
            )
        manifest = static / "static-files.json"
        expected = json.loads(manifest.read_text(encoding="utf-8"))
        actual = {
            file.relative_to(static).as_posix(): hashlib.sha256(file.read_bytes()).hexdigest()
            for file in static.rglob("*")
            if file.is_file() and file != manifest
        }
        if actual != expected:
            raise RuntimeError(
                "Changed or missing web assets. Rebuild the web app before packaging."
            )
