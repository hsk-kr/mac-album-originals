"""Place one original in the destination, from the library or from iCloud."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Protocol

from photo_offload.errors import DownloadError
from photo_offload.files import publish_file
from photo_offload.library import Asset, local_original
from photo_offload.quality import dimension_suffix

Progress = Callable[[float | None, int], None]


class Downloader(Protocol):
    def ensure_authorized(self) -> None: ...

    def download(self, asset: Asset, dest: Path, progress: Progress | None) -> None: ...


def transfer_asset(
    asset: Asset,
    dest: Path,
    library: Path,
    source: Downloader | None,
    staging: Path,
    progress: Progress | None = None,
) -> str:
    """Copy one original into `dest`. Return `local` or `icloud` for where it came from."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    local = local_original(library, asset)
    if local is not None:
        publish_file(local, dest)
        return "local"
    if source is None:
        raise DownloadError(f"No original is available for {asset.filename}.")
    staging.parent.mkdir(parents=True, exist_ok=True)
    if staging.exists():
        staging.unlink()
    try:
        source.download(asset, staging, progress)
        if not staging.is_file():
            raise DownloadError(f"Download for {asset.filename} produced no file.")
        actual = staging.stat().st_size
        if actual <= 0:
            raise DownloadError(f"Download for {asset.filename} was empty.")
        if asset.size > 0 and actual != asset.size:
            detail = dimension_suffix(staging, asset.width, asset.height)
            raise DownloadError(
                f"got {actual} bytes{detail}; original is {asset.size} bytes"
            )
        publish_file(staging, dest)
        return "icloud"
    finally:
        if staging.exists():
            staging.unlink()
