#!/usr/bin/env python3
"""Build an AstrBot plugin ZIP in the repository's dist directory."""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

RUNTIME_FILES = (
    "__init__.py",
    "main.py",
    "provider_probe.py",
    "probe_chain.py",
    "request_stats.py",
    "serializer.py",
    "storage.py",
    "metadata.yaml",
    "_conf_schema.json",
    "README.md",
    "CHANGELOG.md",
    "pages/inspector/app.js",
    "pages/inspector/index.html",
    "pages/inspector/style.css",
)


def metadata_value(metadata: str, key: str) -> str:
    """Read a top-level metadata scalar without requiring PyYAML."""
    match = re.search(rf"^{key}:\s*['\"]?([^'\"\s#]+)", metadata, re.MULTILINE)
    if match is None:
        raise ValueError(f"metadata.yaml is missing {key}")
    return match.group(1)


def build_package(root: Path) -> Path:
    """Package runtime files from the working tree, including local changes."""
    metadata = (root / "metadata.yaml").read_text(encoding="utf-8")
    name = metadata_value(metadata, "name")
    version = metadata_value(metadata, "version").removeprefix("v")
    files = [root / filename for filename in RUNTIME_FILES]
    missing = [path.relative_to(root).as_posix() for path in files if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"Missing runtime files: {', '.join(missing)}")

    output = root / "dist" / f"{name}-v{version}.zip"
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted(files):
            archive.write(path, f"{name}/{path.relative_to(root).as_posix()}")

    print(f"Built: {output}")
    print(f"Files: {len(files)}; size: {output.stat().st_size:,} bytes")
    return output


if __name__ == "__main__":
    build_package(Path(__file__).resolve().parents[1])
