"""Safe file placement. Finished files appear in the destination in one rename."""

from __future__ import annotations

import fcntl
import os
import shutil
from contextlib import contextmanager
from pathlib import Path

from photo_offload.errors import UserError

PARTIAL_SUFFIX = ".photo-offload-partial"


def assert_dest_outside_library(dest: Path, library: Path) -> None:
    destination = dest.resolve()
    root = library.resolve()
    if destination == root or root in destination.parents:
        raise UserError(
            f"The folder {destination} is inside the Photos library. "
            "Choose a folder outside it."
        )


def publish_file(src: Path, dest: Path) -> None:
    """Copy a finished file into place.

    The bytes land in a side file first and replace the destination only
    after they are on disk. iCloud Drive then sees the complete file.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + PARTIAL_SUFFIX)
    shutil.copyfile(src, partial)
    with partial.open("rb+") as handle:
        os.fsync(handle.fileno())
    os.replace(partial, dest)


def clean_partials(directory: Path) -> None:
    if not directory.is_dir():
        return
    for path in directory.glob(f"*{PARTIAL_SUFFIX}"):
        if path.is_file():
            path.unlink()


def clean_staging(directory: Path) -> None:
    if not directory.is_dir():
        return
    for pattern in (f"*{PARTIAL_SUFFIX}", "*.bin"):
        for path in directory.glob(pattern):
            if path.is_file():
                path.unlink()


@contextmanager
def exclusive_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        handle.close()
        raise UserError("Another photo-offload run is already copying photos.") from exc
    try:
        yield
    finally:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()
