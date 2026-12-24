"""Filesystem adapter for capture data, images and reports."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

MAX_IMAGE = 8 * 1024 * 1024


def write_atomic(path: Path, data: bytes) -> None:
    """Replace a file atomically and remove the temporary file on failure."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(data)
        os.replace(temporary, path)
    except OSError:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        raise


def image_type(data: bytes) -> str:
    """Identify a supported image format from its signature."""
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "webp"
    if data[4:12] in (b"ftypavif", b"ftypavis"):
        return "avif"
    raise ValueError("unsupported_image")


def store_image(root: Path, folder: str, data: bytes) -> tuple[str, str]:
    """Store image bytes by content and return the relative path and digest."""
    suffix = image_type(data)
    digest = hashlib.sha256(data).hexdigest()
    relative = f"{folder}/{digest}.{suffix}"
    if not (root / relative).is_file():
        write_atomic(root / relative, data)
    return relative, digest


def publish_capture(path: Path) -> None:
    """Move a staged snapshot into place, tolerating concurrent publication."""
    try:
        os.replace(path.with_suffix(".pending"), path)
    except FileNotFoundError:
        if not path.is_file():
            raise


def store_local_image(root: Path, folder: str, path: Path) -> tuple[str, str]:
    """Import a bounded file into the content-addressed image archive."""
    with path.open("rb") as stream:
        raw = stream.read(MAX_IMAGE + 1)
    if len(raw) > MAX_IMAGE:
        raise ValueError("Размер изображения превышает 8 МиБ.")
    return store_image(root, folder, raw)
