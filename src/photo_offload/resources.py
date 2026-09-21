"""Pick the Photos resource that is the original, not a preview."""

from __future__ import annotations

from dataclasses import dataclass

# PHAssetResourceType values from PhotoKit.
PHOTO = 1
VIDEO = 2
ALTERNATE = 4
FULL_PHOTO = 5
FULL_VIDEO = 6

TYPE_NAMES = {
    PHOTO: "photo",
    VIDEO: "video",
    ALTERNATE: "alternate",
    FULL_PHOTO: "full-size photo",
    FULL_VIDEO: "full-size video",
}

_PHOTO_TYPES = {PHOTO, ALTERNATE, FULL_PHOTO}
_VIDEO_TYPES = {VIDEO, FULL_VIDEO}
_RANK = {PHOTO: 0, VIDEO: 0, ALTERNATE: 1, FULL_PHOTO: 2, FULL_VIDEO: 2}


@dataclass(frozen=True)
class ResourceInfo:
    type: int
    size: int
    name: str = ""


def candidate_order(kind: str, infos: list[ResourceInfo], expected_size: int) -> list[int]:
    """Indexes to try, best original first.

    An exact file-size match comes first. A resource whose size is still
    unknown comes next, because PhotoKit often reports 0 until the download
    starts. Known smaller previews come last.
    """
    allowed = _VIDEO_TYPES if kind == "video" else _PHOTO_TYPES
    indexed = [(index, info) for index, info in enumerate(infos) if info.type in allowed]
    indexed.sort(key=lambda pair: _sort_key(pair[1], expected_size))
    return [index for index, _info in indexed]


def _sort_key(info: ResourceInfo, expected_size: int) -> tuple[int, int, int]:
    if expected_size and info.size == expected_size:
        size_rank = 0
    elif info.size <= 0:
        size_rank = 1
    elif expected_size and info.size >= int(expected_size * 0.8):
        size_rank = 2
    else:
        size_rank = 3
    return (size_rank, _RANK.get(info.type, 9), -info.size)


def is_known_preview(info: ResourceInfo, expected_size: int) -> bool:
    """True when PhotoKit already told us this resource is much smaller than the original."""
    if expected_size <= 0 or info.size <= 0:
        return False
    return info.size != expected_size and info.size < int(expected_size * 0.8)
