"""Ask macOS whether a file in an iCloud Drive folder has finished uploading."""

from __future__ import annotations

from pathlib import Path


def classify_flags(
    is_ubiquitous: bool,
    is_uploaded: bool,
    is_uploading: bool,
    error: str | None,
) -> str:
    if not is_ubiquitous:
        return "local"
    if error:
        return "error"
    if is_uploaded and not is_uploading:
        return "uploaded"
    if is_uploading:
        return "uploading"
    return "pending"


def path_icloud_state(path: Path) -> str:
    try:
        flags = _read_flags(path)
    except ImportError:
        return "unknown"
    except Exception:
        return "unknown"
    return classify_flags(*flags)


def _read_flags(path: Path) -> tuple[bool, bool, bool, str | None]:
    from Foundation import NSURL

    url = NSURL.fileURLWithPath_(str(path))
    keys = [
        "NSURLIsUbiquitousItemKey",
        "NSURLUbiquitousItemIsUploadedKey",
        "NSURLUbiquitousItemIsUploadingKey",
        "NSURLUbiquitousItemUploadingErrorKey",
    ]
    values, error = url.resourceValuesForKeys_error_(keys, None)
    if values is None:
        message = _describe(error) if error is not None else "unreadable"
        return False, False, False, message
    upload_error = _value(values, "NSURLUbiquitousItemUploadingErrorKey")
    error_text = _describe(upload_error) if upload_error not in (None, False) else None
    return (
        bool(_value(values, "NSURLIsUbiquitousItemKey")),
        bool(_value(values, "NSURLUbiquitousItemIsUploadedKey")),
        bool(_value(values, "NSURLUbiquitousItemIsUploadingKey")),
        error_text,
    )


def _value(values, key: str):
    if hasattr(values, "objectForKey_"):
        return values.objectForKey_(key)
    return values.get(key)


def _describe(error) -> str:
    if error is None:
        return ""
    try:
        return str(error.localizedDescription())
    except Exception:
        return str(error)
