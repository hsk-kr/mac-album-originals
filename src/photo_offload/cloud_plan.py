"""Pure helpers for moving an iCloud Photos album into an iCloud Drive folder."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal, Mapping

PART_KINDS = ("original", "original_video")
PartKind = Literal["original", "original_video"]

_VIDEO_FALLBACK_EXT = ".MOV"
_ID_SUFFIX_LEN = 8


@dataclass(frozen=True)
class PartSpec:
    """One original file of an asset: the photo, or the video half of a Live Photo."""

    kind: PartKind
    name: str
    size: int


@dataclass(frozen=True)
class MoveRecord:
    """What happened to one asset. Field names match the older move log."""

    uploaded: bool
    deleted: bool
    name: str
    size: int
    files: tuple[str, ...] = ()


def parts_for(asset_name: str, versions: Mapping[str, Mapping[str, object]]) -> tuple[PartSpec, ...]:
    """Original-quality parts to copy. Previews (medium, thumb) are never included."""
    parts: list[PartSpec] = []
    for kind in PART_KINDS:
        version = versions.get(kind)
        if version is None:
            continue
        size = version.get("size")
        if not isinstance(size, int) or size <= 0:
            raise ValueError(f"{asset_name}: {kind} has no size")
        parts.append(PartSpec(kind, _part_name(asset_name, kind, version.get("filename")), size))
    if not parts or parts[0].kind != "original":
        raise ValueError(f"{asset_name}: no original version")
    return tuple(parts)


def _part_name(asset_name: str, kind: PartKind, filename: object) -> str:
    if isinstance(filename, str) and filename:
        return filename
    if kind == "original":
        return asset_name
    return Path(asset_name).stem + _VIDEO_FALLBACK_EXT


def assign_names(parts: tuple[PartSpec, ...], asset_id: str, taken: set[str]) -> tuple[str, ...]:
    """Folder names for the parts. On any clash, every part gets the same id suffix."""
    taken_lower = {name.lower() for name in taken}
    names = tuple(p.name for p in parts)
    if not any(name.lower() in taken_lower for name in names):
        return names
    suffix = "_" + asset_id.replace("-", "")[:_ID_SUFFIX_LEN]
    return tuple(_with_suffix(name, suffix) for name in names)


def _with_suffix(name: str, suffix: str) -> str:
    stem, ext = os.path.splitext(name)
    return f"{stem}{suffix}{ext}"


def all_present(files: tuple[str, ...], sizes: tuple[int, ...], listing: Mapping[str, int | None]) -> bool:
    """True when the Drive listing shows every uploaded part at its original size."""
    return len(files) == len(sizes) and all(listing.get(f) == s for f, s in zip(files, sizes))


def load_records(path: Path) -> dict[str, MoveRecord]:
    if not path.exists():
        return {}
    raw = json.loads(path.read_text())
    return {asset_id: _record_from(entry) for asset_id, entry in raw.get("done", {}).items()}


def _record_from(entry: Mapping[str, object]) -> MoveRecord:
    files = entry.get("files") or (entry.get("name"),)
    return MoveRecord(
        uploaded=bool(entry.get("uploaded")),
        deleted=bool(entry.get("deleted")),
        name=str(entry.get("name", "")),
        size=int(entry.get("size", 0)),
        files=tuple(str(f) for f in files),
    )


def with_record(records: Mapping[str, MoveRecord], asset_id: str, record: MoveRecord) -> dict[str, MoveRecord]:
    return {**records, asset_id: record}


def save_records(path: Path, records: Mapping[str, MoveRecord]) -> None:
    """Write atomically so an interrupted run never leaves a half-written log."""
    body = {"done": {k: {**asdict(v), "files": list(v.files)} for k, v in records.items()}}
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(body))
    os.replace(tmp, path)
