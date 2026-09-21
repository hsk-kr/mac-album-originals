"""Download one original from iCloud Photos through PhotoKit."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from photo_offload.errors import AuthorizationError, DownloadError
from photo_offload.files import PARTIAL_SUFFIX
from photo_offload.library import Asset
from photo_offload.resources import (
    TYPE_NAMES,
    ResourceInfo,
    candidate_order,
    is_known_preview,
)
from photo_offload.text import fmt_bytes
from photo_offload.transfer import Progress

_FULL_ACCESS = (
    "Turn on Full Access for the terminal running this command in "
    "System Settings → Privacy & Security → Photos, then run it again."
)


def authorization_label() -> str:
    try:
        import Photos
    except ImportError as exc:
        return f"PhotoKit is not installed ({exc})."
    try:
        status = _read_status(Photos)
    except Exception as exc:
        return f"Could not read Photos permission ({exc})."
    labels = {
        0: "not requested yet. The first copy will ask for Full Access.",
        1: "restricted.",
        2: f"denied. {_FULL_ACCESS}",
        3: "full access.",
        4: f"limited. {_FULL_ACCESS} Limited access leaves albums incomplete.",
    }
    return labels.get(int(status), f"status {status}.")


class PhotoKitSource:
    """Fetch original photo and video bytes with network access allowed."""

    def __init__(self, stall_seconds: float = 180, min_timeout: float = 180):
        self.stall_seconds = stall_seconds
        self.min_timeout = min_timeout
        self._ready = False

    def ensure_authorized(self) -> None:
        if self._ready:
            return
        import Photos

        status = _read_status(Photos)
        if int(status) == _not_determined(Photos):
            print(
                "Photos access is needed. Approve Full Access in the dialog.",
                flush=True,
            )
            status = _request_access(Photos)
        if int(status) == _limited(Photos):
            raise AuthorizationError(f"Photos access is limited. {_FULL_ACCESS}")
        if int(status) != _authorized(Photos):
            raise AuthorizationError(f"Photos access is not available. {_FULL_ACCESS}")
        self._ready = True

    def download(self, asset: Asset, dest: Path, progress: Progress | None) -> None:
        import Photos

        self.ensure_authorized()
        phasset = _fetch_asset(Photos, asset.uuid)
        if phasset is None:
            raise DownloadError(
                f"Could not find {asset.filename} in Photos. {_FULL_ACCESS}"
            )
        infos, resources = _resource_infos(Photos, phasset)
        order = candidate_order(asset.kind, infos, asset.size)
        if not order:
            raise DownloadError(f"Photos has no original for {asset.filename}.")
        seen: list[str] = []
        downloaded_any = False
        for index in order:
            info = infos[index]
            if is_known_preview(info, asset.size):
                seen.append(f"{TYPE_NAMES.get(info.type, 'resource')} {fmt_bytes(info.size)}")
                continue
            downloaded_any = True
            partial = dest.with_name(dest.name + PARTIAL_SUFFIX)
            try:
                _write_resource(
                    Photos,
                    resources.objectAtIndex_(index),
                    partial,
                    _timeout_for(info.size or asset.size, self.min_timeout),
                    self.stall_seconds,
                    progress,
                )
            except DownloadError as exc:
                partial.unlink(missing_ok=True)
                seen.append(str(exc))
                continue
            actual = partial.stat().st_size if partial.is_file() else 0
            if asset.size > 0 and actual != asset.size:
                partial.unlink(missing_ok=True)
                label = TYPE_NAMES.get(info.type, "resource")
                seen.append(f"{label} {fmt_bytes(actual)}")
                continue
            if actual <= 0:
                partial.unlink(missing_ok=True)
                seen.append("empty file")
                continue
            os.replace(partial, dest)
            return
        detail = ", ".join(seen) if seen else "no candidate"
        # A resource list made only of previews will look the same on the next try.
        raise DownloadError(
            f"{asset.filename}: iCloud did not return the original ({detail}).",
            retryable=downloaded_any,
        )


def _write_resource(Photos, resource, dest: Path, timeout: float, stall: float, progress: Progress | None) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    handle = dest.open("wb")
    lock = threading.Lock()
    done = threading.Event()
    box: dict[str, str] = {}
    written = {"n": 0, "t": time.monotonic()}
    started = time.monotonic()

    def on_data(data) -> None:
        if data is None:
            return
        raw = bytes(data)
        with lock:
            if handle.closed:
                return
            handle.write(raw)
            written["n"] += len(raw)
            written["t"] = time.monotonic()
        if progress is not None:
            progress(None, written["n"])

    def on_progress(fraction) -> None:
        written["t"] = time.monotonic()
        if progress is not None:
            progress(float(fraction), written["n"])

    def on_done(error) -> None:
        with lock:
            if error is not None:
                box["error"] = _describe(error)
            done.set()

    # PhotoKit calls these later, from another queue. Keep them alive until it does.
    retained = (on_data, on_progress, on_done)
    options = Photos.PHAssetResourceRequestOptions.alloc().init()
    options.setNetworkAccessAllowed_(True)
    try:
        options.setProgressHandler_(on_progress)
    except Exception:
        pass
    manager = Photos.PHAssetResourceManager.defaultManager()
    request_id = manager.requestDataForAssetResource_options_dataReceivedHandler_completionHandler_(
        resource,
        options,
        on_data,
        on_done,
    )
    from Foundation import NSDate, NSRunLoop

    loop = NSRunLoop.currentRunLoop()
    while not done.is_set():
        loop.runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.25))
        if done.is_set():
            break
        now = time.monotonic()
        if now - started > timeout:
            _cancel(manager, request_id)
            box["error"] = f"timed out after {timeout:.0f}s"
            _wait_a_moment(loop, done)
            break
        if now - written["t"] > stall:
            _cancel(manager, request_id)
            box["error"] = f"stalled for {stall:.0f}s"
            _wait_a_moment(loop, done)
            break
    del retained
    with lock:
        if not handle.closed:
            handle.flush()
            os.fsync(handle.fileno())
            handle.close()
    if box.get("error"):
        dest.unlink(missing_ok=True)
        raise DownloadError(box["error"])


def _wait_a_moment(loop, done: threading.Event) -> None:
    from Foundation import NSDate

    deadline = time.monotonic() + 10
    while not done.is_set() and time.monotonic() < deadline:
        loop.runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.2))


def _cancel(manager, request_id) -> None:
    if request_id is None:
        return
    try:
        manager.cancelDataRequest_(request_id)
    except Exception:
        return


def _timeout_for(size: int, minimum: float) -> float:
    if size <= 0:
        return max(minimum, 300)
    # Allow a slow link. 100 KB/s, with a floor and a two-hour ceiling.
    estimate = size / (100 * 1024) * 1.5
    return min(7200, max(minimum, estimate))


def _fetch_asset(Photos, uuid: str):
    for identifier in (f"{uuid}/L0/001", uuid):
        result = Photos.PHAsset.fetchAssetsWithLocalIdentifiers_options_([identifier], None)
        if result is not None and int(result.count()) > 0:
            return result.objectAtIndex_(0)
    return None


def _resource_infos(Photos, phasset) -> tuple[list[ResourceInfo], object]:
    resources = Photos.PHAssetResource.assetResourcesForAsset_(phasset)
    infos: list[ResourceInfo] = []
    count = 0 if resources is None else int(resources.count())
    for index in range(count):
        resource = resources.objectAtIndex_(index)
        size = 0
        try:
            raw = resource.valueForKey_("fileSize")
            if raw is not None:
                size = int(raw)
        except Exception:
            size = 0
        name = ""
        try:
            name = str(resource.originalFilename() or "")
        except Exception:
            name = ""
        infos.append(ResourceInfo(type=int(resource.type()), size=size, name=name))
    return infos, resources


def _read_status(Photos) -> int:
    if hasattr(Photos.PHPhotoLibrary, "authorizationStatusForAccessLevel_"):
        return int(
            Photos.PHPhotoLibrary.authorizationStatusForAccessLevel_(_read_write(Photos))
        )
    return int(Photos.PHPhotoLibrary.authorizationStatus())


def _request_access(Photos) -> int:
    from Foundation import NSDate, NSRunLoop

    done = threading.Event()
    result = {"status": _not_determined(Photos)}

    def handler(status) -> None:
        result["status"] = int(status)
        done.set()

    if hasattr(Photos.PHPhotoLibrary, "requestAuthorizationForAccessLevel_handler_"):
        Photos.PHPhotoLibrary.requestAuthorizationForAccessLevel_handler_(
            _read_write(Photos),
            handler,
        )
    else:
        Photos.PHPhotoLibrary.requestAuthorization_(handler)
    loop = NSRunLoop.currentRunLoop()
    deadline = time.monotonic() + 180
    while not done.is_set() and time.monotonic() < deadline:
        loop.runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.2))
    if not done.is_set():
        raise AuthorizationError(
            "Waiting for Photos access timed out. Run the command again and approve the dialog."
        )
    return int(result["status"])


def _read_write(Photos) -> int:
    return int(getattr(Photos, "PHAccessLevelReadWrite", 2))


def _authorized(Photos) -> int:
    return int(getattr(Photos, "PHAuthorizationStatusAuthorized", 3))


def _limited(Photos) -> int:
    return int(getattr(Photos, "PHAuthorizationStatusLimited", 4))


def _not_determined(Photos) -> int:
    return int(getattr(Photos, "PHAuthorizationStatusNotDetermined", 0))


def _describe(error) -> str:
    try:
        return str(error.localizedDescription())
    except Exception:
        return str(error)
