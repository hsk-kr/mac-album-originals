"""Decide which album files still need an original-quality copy."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from photo_offload.errors import UserError

_INVALID = re.compile(r"[\x00/:]")


@dataclass(frozen=True)
class Planned:
    uuid: str
    action: str
    dest_name: str
    reason: str
    record_existing: bool = False


def sanitize_filename(name: str) -> str:
    cleaned = _INVALID.sub("_", name).strip().strip(".")
    if cleaned in {"", ".."}:
        return ""
    if len(cleaned) > 240:
        suffix = Path(cleaned).suffix[:20]
        stem = Path(cleaned).stem[: 240 - len(suffix)]
        cleaned = f"{stem}{suffix}"
    return cleaned


def preferred_name(filename: str, uuid: str) -> str:
    return sanitize_filename(filename) or uuid


def fresh_name(dest: Path, preferred: str, reserved: set[str]) -> str:
    if preferred not in reserved and not (dest / preferred).exists():
        reserved.add(preferred)
        return preferred
    stem = Path(preferred).stem or "photo"
    suffix = Path(preferred).suffix
    for number in range(2, 10001):
        candidate = f"{stem} {number}{suffix}"
        if candidate not in reserved and not (dest / candidate).exists():
            reserved.add(candidate)
            return candidate
    raise UserError(f"Could not find a free file name for {preferred}.")


def plan_transfers(assets: list, dest: Path, done: dict[str, str]) -> list[Planned]:
    """Plan a resume-safe copy.

    `done` maps a photo id to the file name already recorded for this folder.
    A file already in the folder is reused when its size is the original size.
    A different file that happens to share the name is left alone.
    """
    names = [preferred_name(asset.filename, asset.uuid) for asset in assets]
    counts = Counter(names)
    reserved: set[str] = set()
    plans: list[Planned] = []
    for asset, preferred in zip(assets, names):
        recorded = done.get(asset.uuid)
        if recorded:
            reserved.add(recorded)
            if _good(dest / recorded, asset.size):
                plans.append(Planned(asset.uuid, "skip", recorded, "already saved"))
            else:
                plans.append(
                    Planned(asset.uuid, "fetch", recorded, "saved copy is incomplete")
                )
            continue
        existing = dest / preferred
        if counts[preferred] == 1 and preferred not in reserved and _good(existing, asset.size):
            reserved.add(preferred)
            plans.append(
                Planned(
                    asset.uuid,
                    "skip",
                    preferred,
                    "matching file already in the folder",
                    record_existing=True,
                )
            )
            continue
        name = fresh_name(dest, preferred, reserved)
        reason = "needs original"
        if existing.is_file() and asset.size > 0 and existing.stat().st_size != asset.size:
            reason = (
                "needs original; kept the existing different file "
                "and will save this one under a new name"
            )
        plans.append(Planned(asset.uuid, "fetch", name, reason))
    return plans


def _good(path: Path, size: int) -> bool:
    return size > 0 and path.is_file() and path.stat().st_size == size


def bytes_to_fetch(assets: list, plans: list[Planned]) -> int:
    by_id = {asset.uuid: asset for asset in assets}
    return sum(by_id[plan.uuid].size for plan in plans if plan.action == "fetch")


def space_shortfall(needed: int, free: int, cushion: int = 2 * 1024**3) -> int:
    """Bytes still required before the copy fits with a cushion. Zero when it fits."""
    return max(0, needed + cushion - free)


def status_counts(plans: list[Planned], dest: Path, cloud_state) -> dict[str, int]:
    counts = {
        "total": len(plans),
        "present": 0,
        "missing": 0,
        "uploaded": 0,
        "uploading": 0,
        "pending": 0,
        "local": 0,
        "error": 0,
        "unknown": 0,
    }
    for plan in plans:
        if plan.action != "skip":
            counts["missing"] += 1
            continue
        counts["present"] += 1
        state = cloud_state(dest / plan.dest_name)
        counts[state if state in counts else "unknown"] += 1
    return counts
