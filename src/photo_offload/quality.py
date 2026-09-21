"""Read image dimensions so a short download can be described."""

from __future__ import annotations

import struct
import subprocess
import zlib
from pathlib import Path

VIDEO_EXTENSIONS = {".mov", ".mp4", ".m4v", ".avi", ".3gp"}


def image_dimensions(path: Path) -> tuple[int, int] | None:
    if path.suffix.lower() in VIDEO_EXTENSIONS:
        return None
    try:
        output = subprocess.check_output(
            ["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)],
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        return None
    width = height = None
    for line in output.splitlines():
        token = line.split()[-1] if line.split() else ""
        if not token.isdigit():
            continue
        if "pixelWidth" in line:
            width = int(token)
        elif "pixelHeight" in line:
            height = int(token)
    if width and height:
        return width, height
    return None


def dimension_suffix(path: Path, width: int, height: int) -> str:
    dims = image_dimensions(path)
    if dims is None or width <= 0 or height <= 0:
        return ""
    return f" ({dims[0]}x{dims[1]}, original {width}x{height})"


def tiny_png(width: int, height: int, rgb: tuple[int, int, int] = (255, 0, 0)) -> bytes:
    """Build a valid RGB PNG. Used by tests."""

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )
