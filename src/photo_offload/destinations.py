"""Where finished originals go, including the iCloud Drive folder when it exists."""

from __future__ import annotations

import json
import os
from pathlib import Path

from photo_offload.errors import UserError
from photo_offload.planning import sanitize_filename


def icloud_candidates(home: Path | None = None) -> list[Path]:
    home = home or Path.home()
    paths = [home / "Library" / "Mobile Documents" / "com~apple~CloudDocs"]
    cloud = home / "Library" / "CloudStorage"
    if cloud.is_dir():
        for child in sorted(cloud.iterdir()):
            if "iCloud" in child.name:
                paths.append(child)
    return paths


def find_icloud_root(home: Path | None = None) -> Path | None:
    for path in icloud_candidates(home):
        if path.is_dir() and os.access(path, os.W_OK | os.X_OK):
            return path
    return None


def app_support() -> Path:
    override = os.environ.get("PHOTO_OFFLOAD_SUPPORT")
    if override:
        return Path(override).expanduser()
    return Path.home() / "Library" / "Application Support" / "photo-offload"


def config_path() -> Path:
    return app_support() / "config.json"


def load_dest(path: Path) -> Path | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError as exc:
        raise UserError(f"Could not read {path}: {exc}") from exc
    raw = data.get("dest") if isinstance(data, dict) else None
    if not raw:
        return None
    return Path(str(raw)).expanduser()


def save_dest(path: Path, dest: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"dest": str(dest)}, indent=2) + "\n")


def resolve_dest(
    explicit: str | None,
    config_file: Path,
    icloud_root: Path | None,
    album_title: str,
) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    configured = load_dest(config_file)
    if configured is not None:
        return configured
    if icloud_root is not None:
        folder = sanitize_filename(album_title) or "Album"
        return icloud_root / "Photo Offload" / folder
    raise UserError(
        "Choose the folder with --dest, or save one with "
        "`photo-offload config --dest <folder>`.\n"
        "iCloud Drive is turned off on this Mac, so there is no iCloud folder yet. "
        "Turn it on in System Settings → Apple Account → iCloud → iCloud Drive. "
        "Keep iCloud Drive off on the iPhone so the full-size files stay off the phone."
    )
